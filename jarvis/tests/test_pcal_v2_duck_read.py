# PLAN-QUESTION: The Due correction bound counts invoice and schedule ranges separately.
# It charges the full ranges when the correction runs, even if the live filters drop rows.
# PLAN-QUESTION: R1b's key tests hard-code the old allowlist and builder arguments.
# PLAN-QUESTION: The live correction helpers can load Frappe format defaults on a cache miss.
# The current seam does not let D5 pass the precision that the gate already read and charged.
"""D5 reader, live parity, and restore tests."""

import json
import os
import subprocess
import sys
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Barrier, Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4

import frappe
from erpnext.stock.doctype.item import item
from frappe.installer import update_site_config
from frappe.model import naming
from frappe.utils import now_datetime
from redis.exceptions import ConnectionError

from jarvis.payment_calendar import read_log, redis_slots
from jarvis.payment_calendar.duck import build, changes, constants, content, files, gate, jobs, read, source
from jarvis.payment_calendar.duck.lock import duck_lock
from jarvis.payment_calendar.duck.meter import RowMeter
from jarvis.payment_calendar.open_index import metrics, purge, state, voucher_build
from jarvis.payment_calendar.open_index.constants import INVOICE_DOCTYPE, SIDES, STATE_TABLE
from jarvis.payment_calendar.v2 import (
	book_sources,
	calendar,
	due_book,
	formats,
	keys,
	month_book,
	overview,
	snapshot,
)
from jarvis.payment_calendar.v2.constants import DUCK_MISS_CODES, SYNC_ROWS_MAX
from jarvis.payment_calendar.v2.overview import note_metrics
from jarvis.tests import pcal_v2_fixtures
from jarvis.tests._duckdb import close_default_connection
from jarvis.tests._frappe_local import patch_local
from jarvis.tests.payment_calendar_fixtures import is_calendar_test_site, require_calendar_test_site
from jarvis.tests.payment_calendar_test_keys import use_test_key
from jarvis.tests.pcal_v2_due_fixtures import DueFixtures
from jarvis.tests.pcal_v2_open_fixtures import freeze_site_time
from jarvis.tests.test_pcal_v2_index_oracle import Scenarios

POSTED = date(2037, 9, 10)
DUE = date(2037, 10, 10)
MONTHS = ["2037-09", "2037-10"]
START, END = date(2037, 9, 1), date(2037, 11, 1)
WM = datetime(2037, 9, 30, 12)
EXACT = Decimal("100000001.123456789")
BASIS = ("posting", "due")
SIDE, PEER_SIDE = SIDES
COMPANY = "_JPC2_read"
HOST = "pcal-d5-reader"
NAME = "a" * 32 + ".duckdb"
NONCE = "b" * 32
IDENTITY = gate.Identity("pcal-test", "token", "settings", 2, "test-digest")
SAMPLE = month_book.BookSums(1, EXACT, EXACT, EXACT)

tearDownModule = close_default_connection


def _row(**overrides):
	return state.IndexState(
		**{
			"company": COMPANY,
			"build_version": 1,
			"window_set": 1,
			"lmin_receivable": -30,
			"lmax_receivable": 450,
			"lmin_payable": -30,
			"lmax_payable": 450,
			"cache_token": IDENTITY.token,
			"duck_pair_status": "ready",
			"duck_active": "a",
			"duck_file_a": NAME,
			"duck_nonce_a": NONCE,
			"duck_wm_a": WM,
			"duck_format": IDENTITY.format,
			"duck_token": IDENTITY.token,
			"duck_settings_fp": IDENTITY.settings_fp,
			"duck_p": IDENTITY.p,
			**overrides,
		}
	)


def _meta(row):
	return {
		"file_id": row.duck_file_a,
		"nonce": row.duck_nonce_a,
		"wm": row.duck_wm_a.isoformat(timespec="microseconds"),
		"format": row.duck_format,
		"token": row.duck_token,
		"settings_fp": row.duck_settings_fp,
		"p": str(row.duck_p),
		"company_digest": read_log.company_digest(row.company),
		"state": "clean",
	}


def _snap(row):
	return SimpleNamespace(company=row.company, state=row, build_version=row.build_version)


def _reset_cache():
	if not hasattr(frappe.local, "request_cache"):
		frappe.local.request_cache = defaultdict(dict)
	frappe.local.request_cache.clear()
	gate.clear()


def _restore_stop_key(value):
	update_site_config(constants.DISABLE_KEY, "None" if value is None else value)


class TestDuckRead(TestCase):
	def setUp(self):
		_reset_cache()
		self.addCleanup(_reset_cache)
		self.stack = ExitStack()
		self.addCleanup(self.stack.close)
		self.row = _row()
		self.mock(read_log, "company_digest", return_value=IDENTITY.company_digest)
		self.stop = self.mock(gate, "stopped", return_value=False)
		self.site = self.mock(gate, "site_ok", return_value=(True, None))
		self.ok = self.mock(gate, "usable", return_value=gate.Usable(True, None, None))
		self.changed = self.mock(changes, "changed_set", return_value=frozenset())
		self.take = self.mock(redis_slots, "take_slot", return_value=b"lease")
		self.release = self.mock(redis_slots, "release")
		self.mock(read, "_host", return_value=HOST)
		self.mock(read, "now_datetime", return_value=WM)
		self.conn = Mock()
		self.opened = False
		self.connect = self.mock(files, "connect", side_effect=self.connection)
		self.meta = self.mock(files, "read_meta", return_value=_meta(self.row))
		self.aggregate = self.mock(
			read, "file_sums", return_value=read.Block({(SIDE, "posting"): {POSTED: SAMPLE}})
		)
		self.alert = self.mock(metrics, "queue_alert")
		self.restore = self.mock(jobs, "enqueue_restore")
		self.mark = self.mock(gate, "mark_unreadable")

	def mock(self, module, name, **kwargs):
		return self.stack.enter_context(patch.object(module, name, **kwargs))

	@contextmanager
	def connection(self, name, *, writer):
		self.assertFalse(writer)
		self.opened = True
		try:
			yield self.conn
		finally:
			self.opened = False

	def answer(self, *, side=SIDE, basis="posting", budget=SYNC_ROWS_MAX, months=MONTHS, **fields):
		return book_sources._duck(COMPANY, side, basis, months, _snap(_row(**fields)), budget)

	def assert_miss(self, code, spent=0, **kwargs):
		self.assertEqual(
			self.answer(**kwargs),
			{MONTHS[0]: book_sources.DuckMiss(code, spent), MONTHS[1]: book_sources.DuckMiss(code)},
		)

	def test_budget_below_floor_replace_cap_zero_rows_cold_caches(self):
		formats.clear()
		with patch.object(frappe, "db", Mock()) as db:
			for budget in (0, constants.MIN_DUCK_BUDGET - 1):
				self.assert_miss("replace_cap", budget=budget)
			db.sql.assert_not_called()
		self.site.assert_not_called()
		self.ok.assert_not_called()

	def test_budget_at_floor_cold_caches_never_raises(self):
		formats.clear()
		self.ok.side_effect = lambda company, row, now, host, meter: (
			meter.try_charge(constants.UNCOUNTED_READS_MAX) and gate.Usable(True, None, None)
		)
		answers = self.answer(budget=constants.MIN_DUCK_BUDGET)
		self.assertLessEqual(book_sources.rows_spent(answers.values()), constants.MIN_DUCK_BUDGET)
		self.assertIsInstance(answers[MONTHS[0]], book_sources.BookAnswer)

	def test_stored_block_miss_skips_c_and_count_pass(self):
		self.changed.return_value = frozenset({(SIDE, "v"), (PEER_SIDE, "v")})
		count = self.mock(month_book, "_select", return_value=[(1,)])
		self.connect.side_effect = RuntimeError("Could not set lock on file")
		self.assert_miss("lock_error", spent=1)
		self.assert_miss("lock_error", side=PEER_SIDE, basis="due")
		count.assert_called_once()
		self.changed.assert_called_once()
		self.take.assert_called_once()

	def test_one_lease_one_open_one_query_per_request_four_calls(self):
		for side in SIDES:
			for basis in BASIS:
				self.assertTrue(
					all(answer.source == "duck" for answer in self.answer(side=side, basis=basis).values())
				)
		self.take.assert_called_once()
		self.release.assert_called_once()
		self.connect.assert_called_once_with(NAME, writer=False)
		self.aggregate.assert_called_once()
		self.assertEqual(set(self.aggregate.call_args.kwargs["sides"]), set(SIDES))
		self.assertEqual(set(self.aggregate.call_args.kwargs["bases"]), set(BASIS))

	def test_c_shared_across_sides_and_bases(self):
		for side in SIDES:
			for basis in BASIS:
				self.answer(side=side, basis=basis)
		self.changed.assert_called_once()
		self.assertEqual(self.changed.call_args.args, (COMPANY, WM - read.OVERLAP, constants.REPLACE_MAX))
		self.assertEqual(self.changed.call_args.kwargs["scan_cap"], constants.C_SCAN_ROWS_MAX)

	def test_other_month_range_opens_again(self):
		self.answer()
		self.answer(months=[MONTHS[0]])
		self.assertEqual(self.connect.call_count, 2)
		self.changed.assert_called_once()

	def test_r1b_state_not_ready_returns_empty_no_statement(self):
		for fields in (
			{"build_version": 0},
			{"lmin_receivable": 1, "lmax_receivable": 0},
			{"window_set": 0},
		):
			with self.subTest(fields=fields), patch.object(due_book, "side_is_empty") as empty:
				self.assertEqual(self.answer(basis="due", **fields), {})
				empty.assert_not_called()
		self.site.assert_not_called()

	def test_check_order_stop_pair_readiness_site_usable(self):
		with patch.object(gate, "pair_ready", wraps=gate.pair_ready) as pair:
			self.stop.return_value = True
			self.assert_miss("disabled")
			pair.assert_not_called()
			self.stop.return_value = False
			self.assert_miss("not_built", duck_pair_status=None)
		self.assertEqual(self.answer(build_version=0), {})
		self.site.assert_not_called()
		self.site.return_value = False, "site_not_ok"
		self.assert_miss("site_not_ok")
		self.ok.assert_not_called()
		self.changed.assert_not_called()

	def test_hit_carries_rows_spent_on_first_month(self):
		self.changed.side_effect = self._charge_c
		answers = self.answer(months=list(reversed(MONTHS)))
		self.assertEqual(answers[MONTHS[1]].rows_spent, 12)
		self.assertEqual(answers[MONTHS[0]].rows_spent, 0)
		self.assertEqual(answers[MONTHS[0]].sums, {POSTED: SAMPLE})

	def test_count_pass_at_remaining_budget_replace_cap_with_rows_spent(self):
		self.changed.side_effect = self._charge_c
		self.changed.return_value = frozenset({(SIDE, "v")})
		count = self.mock(month_book, "_select", side_effect=lambda sql, p: [(p["limit"],)])
		budget = constants.MIN_DUCK_BUDGET
		self.assert_miss("replace_cap", spent=12 + (budget - 12) // 2, budget=budget)
		self.assertEqual(count.call_args.args[1]["limit"], (budget - 12) // 2)
		self.take.assert_not_called()

	def test_due_count_reserves_read_budget_for_headers_before_counting_terms(self):
		self.changed.return_value = frozenset({(SIDE, "v")})
		self.mock(due_book.sql_hints, "index_for", return_value=" FORCE INDEX (parent) ")
		budget = constants.MIN_DUCK_BUDGET
		headers = budget // 2 - 1
		count = self.mock(month_book, "_select", side_effect=[[(headers,)], [(1,)]])
		self.assert_miss("replace_cap", spent=headers + 1, budget=budget, basis="due")
		self.assertEqual(count.call_args.args[1]["limit"], 1)
		self.take.assert_not_called()

	def test_shared_c_charged_once_to_reading_call(self):
		self.changed.side_effect = self._charge_c
		first = self.answer()
		second = self.answer(side=PEER_SIDE, basis="due")
		self.assertEqual(book_sources.rows_spent(first.values()), 12)
		self.assertEqual(book_sources.rows_spent(second.values()), 0)

	def test_summed_worst_case_duck_miss_then_live_within_sync_rows_max(self):
		def charge_scan(company, run_from, cap, *, meter, scan_cap):
			meter.try_charge(2 * (scan_cap - 1))
			return frozenset((side, "named") for side in SIDES)

		self.changed.side_effect = charge_scan
		cap = constants.CORRECTION_ROWS_MAX
		self.mock(due_book.sql_hints, "index_for", return_value=" FORCE INDEX (parent) ")
		live_budgets = []

		def live(company, side, basis, ym, snap, left):
			live_budgets.append(left)
			return book_sources.BookAnswer("live", {}, "ready", rows_spent=left)

		with (
			patch.object(
				month_book,
				"_select",
				side_effect=[[(cap - 1,)], [(1,)], [(cap - 2,)], [(cap - 1,)], [(1,)], [(cap - 1,)]],
			),
			patch.object(month_book, "posting_days", return_value={}),
			patch.object(due_book, "due_days", return_value={}),
			patch.object(book_sources, "MONTH_CHAIN", (live,)),
		):
			pairs = [(side, basis) for side in SIDES for basis in BASIS]
			result = book_sources.read_months(COMPANY, pairs, MONTHS, _snap(self.row), SYNC_ROWS_MAX)
		self.assertEqual(
			book_sources.rows_spent(a for answers in result.values() for a in answers.values()), SYNC_ROWS_MAX
		)
		self.assertGreater(live_budgets[0], 0)
		self.assertEqual(result[pairs[-1]][MONTHS[0]].duck_miss, "replace_cap")

	def test_replace_set_over_bound_live_alert(self):
		for keys_or_overflow in (
			changes.Overflow(),
			frozenset({(SIDE, "v\x1e1")}),
			frozenset({(SIDE, "v\x1f1")}),
		):
			with self.subTest(result=type(keys_or_overflow)):
				_reset_cache()
				self.changed.return_value = keys_or_overflow
				self.assert_miss("replace_cap")
		self.assertIn("duck_replace_cap", {call.args[0] for call in self.alert.call_args_list})
		self.take.assert_not_called()

	def test_small_c_many_terms_and_dense_ple_bound(self):
		self.changed.return_value = frozenset({(SIDE, "v")})
		self.mock(due_book.sql_hints, "index_for", return_value=" FORCE INDEX (parent) ")
		count = self.mock(month_book, "_select", side_effect=[[(1,)], [(constants.CORRECTION_ROWS_MAX - 1,)]])
		self.assert_miss("replace_cap", spent=constants.CORRECTION_ROWS_MAX, basis="due")
		self.assertIn("tabPayment Schedule", count.call_args.args[0])
		_reset_cache()
		self.changed.return_value = changes.Overflow()
		self.assert_miss("replace_cap", basis="due")
		self.assertEqual(count.call_count, 2)
		self.take.assert_not_called()

	def test_old_restored_file_live_and_one_restore(self):
		for field in ("file_id", "nonce", "wm", "token", "format", "settings_fp", "p", "company_digest"):
			with self.subTest(field=field):
				_reset_cache()
				self.restore.reset_mock()
				self.mark.reset_mock()
				self.meta.return_value = {**_meta(self.row), field: "old"}
				self.assert_miss("unreadable")
				self.assert_miss("unreadable", basis="due")
				self.restore.assert_called_once_with(COMPANY, NONCE, HOST)
				self.mark.assert_called_once_with(COMPANY, NONCE, HOST)

	def test_partly_built_file_live(self):
		self.meta.return_value["state"] = "dirty"
		self.assert_miss("unreadable")
		self.aggregate.assert_not_called()

	def test_failure_after_meta_check_live_no_restore(self):
		self.aggregate.side_effect = ValueError("private customer text")
		with patch.object(frappe, "logger") as logger:
			self.assert_miss("unreadable")
		self.assertNotIn("private customer text", str(logger.mock_calls))
		self.restore.assert_not_called()
		self.release.assert_called_once()
		self.assertFalse(self.opened)

	def test_change_query_error_leaves_live_path_available(self):
		self.changed.side_effect = ValueError("private customer text")
		with patch.object(frappe, "logger") as logger:
			self.assert_miss("unreadable")
		self.assertNotIn("private customer text", str(logger.mock_calls))
		self.take.assert_not_called()
		self.restore.assert_not_called()

	def test_query_oom_live_no_restore(self):
		import duckdb

		self.aggregate.side_effect = duckdb.OutOfMemoryException("memory")
		self.assert_miss("unreadable")
		self.restore.assert_not_called()

	def test_absent_active_file_live_and_restore(self):
		self.connect.side_effect = files.MissingFile("absent")
		self.assert_miss("unreadable")
		self.restore.assert_called_once_with(COMPANY, NONCE, HOST)

	def test_lock_error_live_no_restore(self):
		import duckdb

		self.connect.side_effect = duckdb.IOException("Could not set lock on file")
		self.assert_miss("lock_error")
		self.restore.assert_not_called()
		self.release.assert_called_once()

	def test_different_configuration_open_is_lock_error_no_restore(self):
		import duckdb

		self.connect.side_effect = duckdb.ConnectionException(
			"another connection has a different configuration"
		)
		self.assert_miss("lock_error")
		self.restore.assert_not_called()

	def test_unsafe_path_before_open_site_not_ok_no_restore(self):
		for error in (files.UnsafePath("path"), OSError("directory")):
			_reset_cache()
			self.connect.side_effect = error
			self.assert_miss("site_not_ok")
		self.restore.assert_not_called()
		self.assertIn("duck_read_error", {call.args[0] for call in self.alert.call_args_list})

	def test_file_block_returns_block_or_duckmiss(self):
		self.answer()
		self.assertIsInstance(read.file_block(COMPANY, NONCE, START, END), read.Block)
		_reset_cache()
		self.take.return_value = None
		self.answer()
		self.assertEqual(read.file_block(COMPANY, NONCE, START, END), book_sources.DuckMiss("lease_full"))

	def test_usable_action_performed_by_read(self):
		self.ok.return_value = gate.Usable(False, "not_built", gate.Action("identity_rebuild", "fp"))
		with patch.object(jobs, "enqueue_identity_rebuild") as enqueue:
			self.assert_miss("not_built")
			enqueue.assert_called_once_with(COMPANY, "fp")
		self.ok.return_value = gate.Usable(False, "stale", gate.Action("alert", "duck_stale"))
		self.assert_miss("stale")
		self.assertIn("duck_stale", {call.args[0] for call in self.alert.call_args_list})

	def test_lease_full_serves_live_through_chain(self):
		for result in (None, ConnectionError()):
			_reset_cache()
			self.take.side_effect = None if result is None else result
			self.take.return_value = None
			with patch.object(
				book_sources, "MONTH_CHAIN", (lambda *a: book_sources.BookAnswer("live", {}, "ready"),)
			):
				answers = book_sources.month_sums(
					COMPANY, SIDE, "posting", MONTHS, _snap(self.row), SYNC_ROWS_MAX
				)
			self.assertEqual({(a.source, a.duck_miss) for a in answers.values()}, {("live", "lease_full")})
		self.connect.assert_not_called()

	def test_lease_key_has_host_name(self):
		first = read.reader_keys(HOST)
		self.assertTrue(all(HOST in key and key.startswith("jpcal2:duck_reader:") for key in first))
		self.assertTrue(set(first).isdisjoint(read.reader_keys(HOST + "-other")))

	def test_hold_cap_interrupts_and_timer_cancelled_before_close(self):
		import duckdb

		interrupted = Event()
		aggregating = Event()
		self.conn.interrupt.side_effect = interrupted.set
		timers = []

		def aggregate(*args, **kwargs):
			aggregating.set()
			self.assertTrue(interrupted.wait(5))
			raise duckdb.InterruptException("interrupted")

		@contextmanager
		def connection(name, *, writer):
			yield self.conn
			timers[0].join.assert_called_once()
			timers[0].cancel.assert_called_once()

		real_timer = read.Timer

		def timer(delay, interrupt):
			def when_aggregating():
				if aggregating.wait(5):
					interrupt()

			spy = Mock(wraps=real_timer(delay, when_aggregating))
			timers.append(spy)
			return spy

		self.aggregate.side_effect = aggregate
		self.connect.side_effect = connection
		with patch.object(read, "WEB_HOLD_S", 0), patch.object(read, "Timer", side_effect=timer):
			self.assert_miss("hold_timeout")
		self.aggregate.assert_called_once()
		self.restore.assert_not_called()

	def test_mariadb_correction_after_close(self):
		self.changed.return_value = frozenset({(SIDE, "v")})
		self.mock(month_book, "_select", return_value=[(1,)])

		def corrected(*args, **kwargs):
			self.assertFalse(self.opened)
			self.release.assert_called_once()
			return {POSTED: SAMPLE}

		self.mock(month_book, "posting_days", side_effect=corrected)
		result = self.answer()
		self.assertEqual(result[MONTHS[0]].sums[POSTED].count, 2)
		self.assertEqual(result[MONTHS[0]].rows_spent, 2)

	def test_every_miss_code_reaches_metrics_line(self):
		with patch_local("pcal_v2_metrics", {}):
			for code in DUCK_MISS_CODES:
				with (
					self.subTest(code=code),
					patch.object(
						book_sources, "_duck", return_value={MONTHS[0]: book_sources.DuckMiss(code)}
					),
					patch.object(
						book_sources,
						"MONTH_CHAIN",
						(lambda *a: book_sources.BookAnswer("live", {}, "ready"),),
					),
				):
					answers = book_sources.read_months(
						COMPANY, [(SIDE, "posting")], MONTHS[:1], _snap(self.row), 0
					)
					snap = SimpleNamespace(updating=None)
					note_metrics(snap, **book_sources.call_sources(answers))
					self.assertEqual(
						frappe.local.pcal_v2_metrics["duck_miss"], (f"{MONTHS[0]}:posting:{code}",)
					)

	def test_restricted_user_never_reaches_duck(self):
		access = SimpleNamespace(company=COMPANY)
		with (
			patch.object(overview.snapshot, "stamp", return_value=(0, 1, WM)),
			patch.object(overview.pcal_gate, "unrestricted", return_value=(False, ("user_permission",))),
			patch.object(overview.restricted, "answer", return_value={"restricted": True}),
			patch.object(book_sources, "_duck") as duck,
		):
			self.assertEqual(calendar.build_calendar(access, "posting", MONTHS[0]), {"restricted": True})
		duck.assert_not_called()

	def test_outstanding_never_from_duck(self):
		hit = self.answer()[MONTHS[0]]
		outstanding = {POSTED: object()}
		snap = _snap(self.row)
		with patch.object(calendar.open_reads, "open_by_day", return_value=outstanding) as live:
			figures = calendar._read_side(COMPANY, snap, SIDE, "posting", MONTHS[0], hit.sums)
		self.assertTrue(any(value is outstanding for value in vars(figures).values()))
		live.assert_called_once()

	def _charge_c(self, *args, meter, **kwargs):
		meter.try_charge(12)
		return self.changed.return_value


class TestDuckFileSums(TestCase):
	def setUp(self):
		import duckdb

		_reset_cache()
		self.addCleanup(_reset_cache)
		self.conn = duckdb.connect(":memory:")
		self.addCleanup(self.conn.close)
		self.conn.execute(files._SCHEMA)
		for side, flags in ((SIDE, False), (PEER_SIDE, True)):
			amounts = (EXACT, EXACT, EXACT)
			self.conn.execute(
				"INSERT INTO posting VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
				(side, "same", POSTED, *amounts, flags, False),
			)
			self.conn.execute(
				"INSERT INTO due VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
				(side, "same", POSTED, DUE, 1, *amounts, flags, False),
			)

	def test_decimal_parity_last_digit(self):
		block = self.sums()
		self.assertEqual(block[SIDE, "posting"], {POSTED: SAMPLE})
		self.assertEqual(block[SIDE, "due"], {DUE: SAMPLE})
		self.assertEqual(block[PEER_SIDE, "posting"], {})
		self.assertEqual(block[PEER_SIDE, "due"], {DUE: SAMPLE})

	def test_round_p_bound_as_parameter_p_zero(self):
		conn = Mock(wraps=self.conn)
		read.file_sums(conn, START, END, (), 0, sides=SIDES, bases=BASIS)
		conn.execute.assert_called_once()
		sql, parameters = conn.execute.call_args.args
		self.assertIn("ROUND(n, ?)", sql)
		self.assertIn(0, parameters)

	def test_due_basis_anti_join_c(self):
		block = self.sums(c_keys={(SIDE, "same")})
		self.assertEqual(block[SIDE, "posting"], {})
		self.assertEqual(block[SIDE, "due"], {})
		self.assertEqual(block[PEER_SIDE, "due"], {DUE: SAMPLE})

	def sums(self, c_keys=()):
		return read.file_sums(self.conn, START, END, c_keys, 2, sides=SIDES, bases=BASIS)


class TestDuckReaderIntegration(TestCase):
	@classmethod
	def setUpClass(cls):
		if not is_calendar_test_site():
			raise AssertionError("DuckDB read tests require the disposable local or CI test site.")
		cls.company = f"_JPC2_{uuid4().hex[:12]}"
		cls.blank_company = f"{cls.company}_blank"
		cls.addClassCleanup(cls._delete_state)
		frappe.db.sql(
			f"INSERT INTO `{STATE_TABLE}` (name, company, build_version, cache_token) "
			"VALUES (%s, %s, %s, %s), (%s, %s, %s, %s)",
			(
				cls.company,
				cls.company,
				1,
				IDENTITY.token,
				cls.blank_company,
				cls.blank_company,
				1,
				IDENTITY.token,
			),
		)
		frappe.db.commit()

	@classmethod
	def _delete_state(cls):
		frappe.db.rollback()
		frappe.db.sql("DELETE FROM `tabSales Invoice` WHERE name = %s", (cls.company,))
		frappe.db.sql(f"DELETE FROM `{STATE_TABLE}` WHERE name IN %s", ((cls.company, cls.blank_company),))
		frappe.db.commit()

	def setUp(self):
		use_test_key(self)
		_reset_cache()
		self.addCleanup(_reset_cache)
		self.stack = ExitStack()
		self.addCleanup(self.stack.close)
		self.host = f"{HOST}-{uuid4().hex}"
		self.stack.enter_context(patch.object(read, "_host", return_value=self.host))
		lease_keys = read.reader_keys(self.host)
		self.addCleanup(frappe.cache.delete, *lease_keys, gate.host_split_key(self.host))
		self.enqueue = self.stack.enter_context(patch.object(frappe, "enqueue", return_value=object()))
		self.alert = self.stack.enter_context(patch.object(metrics, "queue_alert"))
		self.stack.enter_context(patch.object(metrics, "flush_alerts"))
		self.stack.enter_context(patch.object(gate, "site_ok", return_value=(True, None)))
		self.now = now_datetime()
		self.stack.enter_context(freeze_site_time(self.now, build, jobs, read, state))

	def test_never_built_no_import_no_extra_query(self):
		value = json.loads(Path(frappe.get_site_path("site_config.json")).read_text()).get(
			constants.DISABLE_KEY
		)
		self.addCleanup(_restore_stop_key, value)
		script = """
import sys
from unittest.mock import patch
from types import SimpleNamespace
import frappe
from frappe.installer import update_site_config

site, sites_path, company = sys.argv[1:]
frappe.init(site, sites_path=sites_path)
frappe.connect()
try:
    from jarvis.payment_calendar.open_index import state
    from jarvis.payment_calendar.duck.constants import DISABLE_KEY
    from jarvis.payment_calendar.v2 import book_sources
    assert "duckdb" not in sys.modules
    sql = frappe.db.sql
    months = ["2037-09", "2037-10"]

    def run():
        row = state.get(company)
        assert row.duck_pair_status is None
        return book_sources._duck(company, "Receivable", "posting", months,
                                  SimpleNamespace(state=row, build_version=row.build_version), 200000)

    with patch.object(frappe.db, "sql", wraps=sql) as calls:
        real = book_sources._duck
        with patch.object(book_sources, "_duck", return_value={}):
            assert run() == {}
            baseline = calls.call_count
        for stop, reason in ((1, "disabled"), (0, "not_built")):
            update_site_config(DISABLE_KEY, stop)
            calls.reset_mock()
            assert book_sources._duck == real
            assert run() == dict.fromkeys(months, book_sources.DuckMiss(reason))
            assert calls.call_count == baseline
            assert "duckdb" not in sys.modules
finally:
    frappe.destroy()
"""
		sites = Path(frappe.get_site_path()).resolve().parent
		root = Path(__file__).resolve().parents[2]
		env = dict(os.environ)
		env["PYTHONPATH"] = os.pathsep.join(filter(None, (str(root), env.get("PYTHONPATH"))))
		result = subprocess.run(
			[sys.executable, "-c", script, frappe.local.site, str(sites), self.blank_company],
			env=env,
			cwd=sites,
			capture_output=True,
			text=True,
			timeout=10,
			check=False,
		)
		self.assertEqual(result.returncode, 0, result.stderr)

	def test_closed_and_tmp_dir_removed_in_finally(self):
		row = self.ready_pair()
		tmp = files.directory() / constants.TMP_DIR
		before = set(tmp.iterdir())
		with (
			patch.object(changes, "changed_set", return_value=frozenset()),
			patch.object(gate, "usable", return_value=gate.Usable(True, None, None)),
			patch.object(read, "file_sums", side_effect=ValueError("test error")),
		):
			result = read.month_sums(self.company, SIDE, "posting", MONTHS, _snap(row), SYNC_ROWS_MAX)
		self.assertEqual(result[MONTHS[0]], book_sources.DuckMiss("unreadable"))
		self.assertEqual(set(tmp.iterdir()), before)
		self.assertTrue(all(frappe.cache.get(key) is None for key in read.reader_keys(self.host)))

	def test_invoice_commit_between_c_and_aggregation(self):
		row = self.ready_pair(make_file=False)
		frappe.db.sql(
			"""INSERT INTO `tabSales Invoice`
			(name, company, posting_date, docstatus, is_opening, grand_total, base_net_total, base_grand_total)
			VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
			(self.company, self.company, POSTED, 1, "No", "20.00", "20.00", "20.00"),
		)
		frappe.db.commit()
		self.addCleanup(snapshot.clear)
		with (
			self.separate_connection(),
			patch.object(
				gate,
				"site_ok",
				side_effect=lambda: (True, None) if snapshot.isolation_ok() else (False, "site_not_ok"),
			),
			patch.object(gate, "usable", return_value=gate.Usable(True, None, None)),
			patch.object(voucher_build, "precisions", return_value=(2, 2)),
			patch.object(changes, "changed_set") as discover,
			patch.object(read, "_leased_block", side_effect=self.commit_changed_invoice),
		):
			frappe.db.sql("SET SESSION TRANSACTION ISOLATION LEVEL READ COMMITTED")
			snapshot.clear()
			answer = read.month_sums(self.company, SIDE, "posting", MONTHS, _snap(row), SYNC_ROWS_MAX)
			self.assertEqual(answer[MONTHS[0]], book_sources.DuckMiss("site_not_ok"))
			discover.assert_not_called()

			frappe.db.rollback()
			frappe.db.sql("SET SESSION TRANSACTION ISOLATION LEVEL REPEATABLE READ")
			snapshot.clear()
			frappe.db.sql("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
			discover.return_value = frozenset({(SIDE, self.company)})
			answer = read.month_sums(self.company, SIDE, "posting", MONTHS, _snap(row), SYNC_ROWS_MAX)
			self.assertEqual(
				answer[MONTHS[0]].sums[POSTED], month_book.BookSums(1, *([Decimal("20.00")] * 3))
			)
			frappe.db.rollback()
			self.assertEqual(
				month_book.posting_days(self.company, SIDE, START, END)[POSTED].net, Decimal("21.00")
			)

	def commit_changed_invoice(self, *args):
		with self.separate_connection():
			frappe.db.sql(
				"UPDATE `tabSales Invoice` SET base_net_total = %s WHERE name = %s", ("21.00", self.company)
			)
			frappe.db.commit()
		return read.Block()

	@staticmethod
	@contextmanager
	def separate_connection():
		original = frappe.local.db
		frappe.connect(set_admin_as_user=False)
		connection = frappe.local.db
		try:
			yield
		finally:
			frappe.local.db = original
			connection.close()

	def test_restore_on_other_host_sets_split_flag_no_rebuild(self):
		other = f"{self.host}-other"
		self.addCleanup(frappe.cache.delete, gate.host_split_key(other))
		for attempt in range(3):
			row = self.ready_pair()
			with patch.object(build, "start_build") as start:
				expected = "unreadable_once" if attempt == 0 else "host_split"
				self.assertEqual(jobs.restore(self.company, row.duck_nonce_a, other), expected)
				start.assert_not_called()
			self.assertEqual(bool(frappe.cache.get(gate.host_split_key(other))), attempt > 0)
			self.assertIsNone(frappe.cache.get(gate.host_split_key(self.host)))

	def test_restore_same_host_pass_sets_flag_one_alert(self):
		row = self.ready_pair()
		with patch.object(build, "start_build") as start:
			self.assertEqual(jobs.restore(self.company, row.duck_nonce_a, self.host), "unreadable_once")
			self.assertIsNone(frappe.cache.get(gate.host_split_key(self.host)))
			self.alert.assert_not_called()
			self.assertEqual(jobs.restore(self.company, row.duck_nonce_a, self.host), "host_split")
			start.assert_not_called()
		self.assertTrue(frappe.cache.get(gate.host_split_key(self.host)))
		self.assertEqual([call.args[0] for call in self.alert.call_args_list], ["duck_host_split"])

	def test_restore_busy_slot_then_recovery_same_nonce(self):
		row = self.ready_pair(make_file=False)
		with patch.object(build, "start_build", side_effect=["busy", "started"]) as start:
			self.assertEqual(jobs.restore(self.company, row.duck_nonce_a, self.host), "busy")
			self.assertEqual(jobs.restore(self.company, row.duck_nonce_a, self.host), "started")
		self.assertEqual(start.call_count, 2)
		self.assertEqual(start.call_args.kwargs["restore_nonce"], row.duck_nonce_a)
		self.assertEqual([call.args[0] for call in self.alert.call_args_list], ["duck_restore_rebuild"])

	def test_restore_capped_by_daily_auto_cap(self):
		row = self.ready_pair(make_file=False)
		frappe.db.sql(
			f"UPDATE `{STATE_TABLE}` SET duck_auto_day = %s, duck_auto_count = %s WHERE name = %s",
			(self.now.date(), constants.AUTO_REBUILDS_PER_DAY, self.company),
		)
		frappe.db.commit()
		self.assertEqual(jobs.restore(self.company, row.duck_nonce_a, self.host), "capped")
		self.assertEqual(state.get(self.company).duck_pair_status, "unusable")
		self.assertEqual([call.args[0] for call in self.alert.call_args_list], ["duck_rebuild_cap"])

	def test_restore_job_noop_when_nonce_moved_or_build_fresh(self):
		row = self.ready_pair(make_file=False)
		with patch.object(files, "connect") as connect:
			self.assertEqual(jobs.restore(self.company, "old", self.host), "superseded")
			frappe.db.sql(
				f"UPDATE `{STATE_TABLE}` SET duck_build_status = %s, duck_build_heartbeat = %s WHERE name = %s",
				("building", self.now, self.company),
			)
			frappe.db.commit()
			self.assertEqual(jobs.restore(self.company, row.duck_nonce_a, self.host), "superseded")
			connect.assert_not_called()

	def test_restore_metrics_line(self):
		row = self.ready_pair(make_file=False)
		with (
			patch.object(build, "start_build", return_value="started"),
			patch.object(metrics, "metrics_line") as line,
		):
			jobs.restore(self.company, row.duck_nonce_a, self.host)
		self.assertEqual(line.call_args.args, ("duck_restore", self.company))
		self.assertEqual(line.call_args.kwargs["outcome"], "started")
		self.assertGreaterEqual(line.call_args.kwargs["ms"], 0)

	def test_enqueues_at_most_once_per_company_and_kind_in_memo_window(self):
		row = self.ready_pair(make_file=False)
		with patch.object(jobs.index_jobs, "_check_backlog"):
			for _ in range(2):
				jobs.enqueue_restore(self.company, row.duck_nonce_a, self.host)
				jobs.enqueue_identity_rebuild(self.company, "fp")
		self.assertEqual(self.enqueue.call_count, 2)
		for call in self.enqueue.call_args_list:
			self.assertEqual(call.kwargs["queue"], "default")
			self.assertNotIn(self.company, call.kwargs["job_id"])
		self.addCleanup(purge.purge_redis, self.company)

	def test_identity_rebuild_checks_current_identity(self):
		self.ready_pair(make_file=False)
		current = gate.Identity("changed", IDENTITY.token, IDENTITY.settings_fp, 2, "digest")
		with (
			patch.object(gate, "identity", return_value=current),
			patch.object(build, "start_build") as start,
		):
			jobs.identity_rebuild(self.company, "old")
			start.assert_not_called()
			jobs.identity_rebuild(self.company, current.fp)
			start.assert_called_once_with(self.company, "identity", rebuild_fp=current.fp)

	def test_reader_lease_cap_20_threads_4_granted(self):
		keys = read.reader_keys(self.host)
		cache = frappe.cache
		barrier = Barrier(20)

		def claim(number):
			# The Redis keys are already made. No Frappe site local is needed in the threads.
			barrier.wait(timeout=10)
			for key in keys:
				if cache.execute_command("SET", key, str(number), "NX", "EX", constants.READER_LEASE_TTL_S):
					return key
			return None

		with ThreadPoolExecutor(max_workers=20) as pool:
			granted = [key for key in pool.map(claim, range(20)) if key is not None]
		self.assertEqual(len(granted), constants.READERS_PER_HOST)
		self.assertEqual(set(granted), set(keys))

	def test_leases_survive_other_company_purge(self):
		non_company = dict(keys.NON_COMPANY_KEYS)
		leases = non_company["duck_reader_lease"](self.host)
		split = non_company["duck_host_split"](self.host)
		for key in (*leases, split):
			redis_slots.claim(key, "held", constants.READER_LEASE_TTL_S)
		purge.purge_redis(self.company)
		self.assertEqual([frappe.cache.get(key) for key in (*leases, split)], [b"held"] * (len(leases) + 1))

	def ready_pair(self, *, make_file=True):
		name = files.new_name()
		nonce = uuid4().hex
		frappe.db.sql(
			f"""UPDATE `{STATE_TABLE}`
			SET duck_pair_status = %s, duck_active = %s, duck_file_a = %s, duck_nonce_a = %s, duck_wm_a = %s,
			    duck_format = %s, duck_token = %s, duck_settings_fp = %s, duck_p = %s,
			    duck_build_status = NULL, duck_build_heartbeat = NULL, duck_auto_day = NULL, duck_auto_count = 0,
			    duck_caught_up_at = %s, window_set = 1, lmin_receivable = 0, lmax_receivable = 90
			WHERE name = %s""",
			(
				"ready",
				"a",
				name,
				nonce,
				WM,
				IDENTITY.format,
				IDENTITY.token,
				IDENTITY.settings_fp,
				2,
				self.now,
				self.company,
			),
		)
		frappe.db.commit()
		row = state.get(self.company)
		if make_file:
			self.addCleanup(self.delete_file, name)
			with duck_lock(name):
				files.create(name, _meta(row))
				with files.connect(name, writer=True) as conn:
					files.write_meta(conn, {"state": "clean"})
		return row

	@staticmethod
	def delete_file(name):
		with duck_lock(name):
			files.delete_family(name)


class TestDuckLiveParity(TestCase):
	@classmethod
	def setUpClass(cls):
		require_calendar_test_site()
		cls.enterClassContext(freeze_site_time(WM, frappe.utils, naming, pcal_v2_fixtures, read, item))
		cls.addClassCleanup(frappe.set_user, frappe.session.user)
		frappe.set_user("Administrator")
		frappe.db.savepoint("pcal_duck_live_class")
		cls.addClassCleanup(frappe.db.rollback, save_point="pcal_duck_live_class")
		cls.fx = DueFixtures(f"_JPC2_{uuid4().hex[:12]}")

	def setUp(self):
		import duckdb

		use_test_key(self)
		_reset_cache()
		self.addCleanup(_reset_cache)
		frappe.db.savepoint("pcal_duck_live_test")
		self.addCleanup(frappe.db.rollback, save_point="pcal_duck_live_test")
		self.stack = ExitStack()
		self.addCleanup(self.stack.close)
		self.stack.enter_context(patch.object(frappe, "enqueue"))
		self.precisions = self.stack.enter_context(
			patch.object(voucher_build, "precisions", return_value=(2, 2))
		)
		self.stack.enter_context(patch.object(metrics, "queue_alert"))
		self.stack.enter_context(patch.object(gate, "stopped", return_value=False))
		self.stack.enter_context(patch.object(gate, "usable", return_value=gate.Usable(True, None, None)))
		self.stack.enter_context(patch.object(redis_slots, "take_slot", return_value=b"lease"))
		self.stack.enter_context(patch.object(redis_slots, "release"))
		self.stack.enter_context(patch.object(read, "_host", return_value=HOST))
		self.conn = duckdb.connect(":memory:")
		self.addCleanup(self.conn.close)
		self.conn.execute(files._SCHEMA)
		self.stack.enter_context(patch.object(files, "connect", side_effect=self.connection))
		self.row = _row(company=self.fx.company, invoice_wm=WM)
		files.write_meta(self.conn, _meta(self.row))

	@contextmanager
	def connection(self, *args, **kwargs):
		yield self.conn

	def test_duck_equals_live_every_fixture(self):
		scenarios = Scenarios(self.fx)
		scenarios.build()
		self.assertEqual(set(scenarios.errors), set())
		cases = {}
		for side in SIDES:
			invoice = self.fx.inclusive_tax_invoice(side=side, posting_date=POSTED)
			note = self.fx.credit_note(invoice)
			self.fx.legacy_return_schedule(note, DUE)
			opening = self.fx.opening_invoice(side=side)
			cases[side] = [
				invoice,
				note,
				opening,
				*self.fx.k48_invoices(side=side).values(),
				*(
					doc
					for docs in scenarios.docs.values()
					for doc in docs
					if doc.doctype == INVOICE_DOCTYPE[side]
				),
			]
			self.assertEqual([row.due_date for row in self.seed(side, [note.name])], [note.posting_date])
			self.conn.execute("DELETE FROM due WHERE side = ? AND voucher = ?", (side, note.name))
			self.conn.execute("DELETE FROM posting WHERE side = ? AND voucher = ?", (side, note.name))

		invoice = self.fx.with_due_dates(DUE, DUE + timedelta(days=1), posting_date=POSTED)
		frappe.db.sql(
			"UPDATE `tabSales Invoice` SET is_opening = NULL, base_net_total = %s WHERE name = %s",
			(EXACT, invoice.name),
		)
		cases[SIDE].append(invoice)
		for weight, portion in ((0, 0), (0, 50)):
			invoice = self.fx.with_due_dates(DUE, END, posting_date=POSTED, amount=Decimal("100.01"))
			frappe.db.sql(
				"UPDATE `tabPayment Schedule` SET base_payment_amount = %s, invoice_portion = %s WHERE parent = %s",
				(weight, portion, invoice.name),
			)
			cases[SIDE].append(invoice)

		# The first read caches sums for both sides, so load the whole file first.
		for side, invoices in cases.items():
			self.seed(side, [invoice.name for invoice in invoices])
		with (
			patch.object(gate, "site_ok", return_value=(True, None)),
			patch.object(changes, "changed_set", return_value=frozenset()),
		):
			for side in SIDES:
				self.assert_live_parity(side)

	def test_insert_and_cancel_since_file_wm_exact(self):
		removed = self.fx.invoice(posting_date=POSTED, terms=0)
		self.seed(SIDE, [removed.name])
		new = self.fx.with_due_dates(DUE, posting_date=POSTED)
		frappe.db.sql("UPDATE `tabSales Invoice` SET docstatus = %s WHERE name = %s", (2, removed.name))
		for invoice in (removed, new):
			self.fx.set_invoice_change(invoice, WM)
		with (
			patch.object(gate, "site_ok", return_value=(True, None)),
			patch.object(changes, "changed_set", wraps=changes.changed_set) as discover,
		):
			self.assert_live_parity(SIDE)
			discover.assert_called_once()
			self.assertIn((SIDE, new.name), read._request_c(self.fx.company, NONCE, WM).keys)

	def test_duck_equals_live_at_precision_zero_and_three(self):
		for p, net, first_share in (
			(0, Decimal("1"), Decimal("1")),
			(3, Decimal("1.001"), Decimal("0.501")),
		):
			with self.subTest(p=p):
				frappe.db.savepoint("pcal_duck_precision")
				try:
					self._assert_precision_parity(p, net, first_share)
				finally:
					frappe.db.rollback(save_point="pcal_duck_precision")
					self.conn.execute("DELETE FROM due")
					self.conn.execute("DELETE FROM posting")

	def _assert_precision_parity(self, p, net, first_share):
		self.precisions.return_value = (2, p)
		self.row = _row(company=self.fx.company, invoice_wm=WM, duck_p=p)
		files.write_meta(self.conn, _meta(self.row))
		_reset_cache()
		for side in SIDES:
			invoice = self.fx.with_due_dates(DUE, DUE + timedelta(days=1), side=side, posting_date=POSTED)
			frappe.db.sql(
				f"UPDATE `tab{invoice.doctype}` SET base_net_total = %s, base_grand_total = %s, "
				"base_rounded_total = %s, base_rounding_adjustment = %s WHERE name = %s",
				(net, 3 * net, 5 * net, 2 * net, invoice.name),
			)
			frappe.db.sql(
				"UPDATE `tabPayment Schedule` SET base_payment_amount = %s WHERE parent = %s",
				(Decimal("1"), invoice.name),
			)
			due_rows = self.seed(side, [invoice.name])
			self.assertEqual([row.n for row in due_rows if row.due_date == DUE], [first_share])
		with (
			patch.object(gate, "site_ok", return_value=(True, None)),
			patch.object(changes, "changed_set", return_value=frozenset()),
		):
			for side in SIDES:
				self.assert_live_parity(side)

	def seed(self, side, names):
		all_due = []
		for header, terms in source.invoices(self.fx.company, side, names, meter=RowMeter(None)):
			due_rows, posting = content.invoice_rows(header, terms, self.row.duck_p)
			all_due.extend(due_rows)
			self.conn.execute("INSERT INTO posting VALUES (?, ?, ?, ?, ?, ?, ?, ?)", posting)
			self.conn.executemany("INSERT INTO due VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", due_rows)
		return all_due

	def assert_live_parity(self, side):
		for basis in BASIS:
			with self.subTest(side=side, basis=basis):
				snap = _snap(self.row)
				answers = read.month_sums(self.fx.company, side, basis, MONTHS, snap, SYNC_ROWS_MAX)
				self.assertEqual(list(answers), MONTHS)
				expected = book_sources.compute_days(
					self.fx.company,
					side,
					basis,
					START,
					END,
					snap,
					book_sources.book_window(snap, side, basis),
				)
				self.assertTrue(all(answer.source == "duck" for answer in answers.values()))
				self.assertEqual(
					{day: sums for answer in answers.values() for day, sums in answer.sums.items()}, expected
				)
