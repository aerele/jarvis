# PLAN-QUESTION: D1's read-only file API uses WEB settings. Use its hardened reader until it accepts JOB settings.
# PLAN-QUESTION: The Due sample pool is unspecified. Sample the live posting span and known book months.
# PLAN-QUESTION: For a NULL duck_parity_at, use the company weekday and queue it before dated checks.
"""R1c-AC65. Parity, compaction and janitor checks on the disposable calendar test site."""

import os
from contextlib import ExitStack, contextmanager, nullcontext
from datetime import date, datetime, timedelta
from decimal import Decimal
from functools import partial
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import Mock, call, patch
from uuid import uuid4

import frappe
from frappe.installer import update_site_config

from jarvis.payment_calendar import read_log, redis_slots
from jarvis.payment_calendar.duck import build, changes, constants, files, gate, jobs, parity, read, source
from jarvis.payment_calendar.duck.lock import duck_lock
from jarvis.payment_calendar.open_index import (
	bench_slots,
	change_sources,
	keys,
	metrics,
	state,
	voucher_build,
)
from jarvis.payment_calendar.open_index.constants import STATE_TABLE
from jarvis.payment_calendar.open_index.jobs import company_hash
from jarvis.payment_calendar.open_index.lock import WriterBusy
<<<<<<< HEAD
from jarvis.payment_calendar.v2 import month_book
from jarvis.tests._duckdb import close_default_connection
=======
from jarvis.payment_calendar.v2 import month_book, switches
>>>>>>> 60205b3 (fix(payment-calendar): stop v2 job chains while the site is in maintenance mode)
from jarvis.tests.payment_calendar_fixtures import is_calendar_test_site
from jarvis.tests.pcal_v2_jobs_in_test import JobsInTest
from jarvis.tests.pcal_v2_open_fixtures import freeze_site_time

NOW = datetime(2026, 12, 6, 12)
TODAY = NOW.date()
MONTH = TODAY.replace(day=1)
SI = "Sales Invoice"
PI = "Purchase Invoice"
RAL = "Repost Accounting Ledger"
ITEMS = "Repost Accounting Ledger Items"
AR = "Receivable"
AP = "Payable"
AMOUNT = Decimal("100000001.123456789")
GRAND = AMOUNT + Decimal("2")
TOTAL = AMOUNT + Decimal("3")

tearDownModule = close_default_connection


class TestParitySelection(TestCase):
	def test_seed_stable_value_and_months(self):
		with patch.object(read_log, "company_digest", return_value="fixed-digest"):
			pool = {date(2026, month, 1) for month in range(8, 13)}
			self.assertEqual(parity.seed("test", TODAY), 0x2399372534AAD4CB)
			self.assertEqual(
				parity._due_months("test", TODAY, pool),
				(date(2026, 9, 1), date(2026, 11, 1), MONTH),
			)

	def test_weekly_uses_active_company_selection(self):
		with (
			patch.object(frappe, "db", Mock(sql=Mock(return_value=[]))),
			patch.object(gate, "stopped", return_value=False),
			patch.object(build, "_job_transaction", side_effect=nullcontext),
			patch.object(parity, "now_datetime", return_value=NOW),
			patch.object(jobs, "_active_companies", return_value=[]) as active_companies,
		):
			parity.weekly()
			active_companies.assert_called_once_with(NOW, parity_due=NOW - timedelta(days=6))
			frappe.db.sql.assert_not_called()


class TestDuckParity(JobsInTest, TestCase):
	@classmethod
	def setUpClass(cls):
		if not is_calendar_test_site():
			raise AssertionError("DuckDB parity requires the disposable calendar test site.")
		prefix = f"_JPC2_{uuid4().hex[:12]}"
		cls.company, cls.peer = f"{prefix}_a", f"{prefix}_b"
		cls.names = tuple(f"{prefix}_{name}" for name in ("live", "dead", "old", "closed", "draft", "peer"))
		cls.invoice = f"{prefix}_invoice"
		cls.addClassCleanup(cls._delete_fixtures)
		for company in (cls.company, cls.peer):
			frappe.db.sql(
				f"INSERT INTO `{STATE_TABLE}` (name, company, cache_token, build_version, window_set, "
				"lmin_receivable, lmax_receivable, lmin_payable, lmax_payable) "
				"VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
				(company, company, "token", 1, 1, 0, 0, 0, 0),
			)
		for doctype in (SI, PI):
			frappe.db.sql(
				f"INSERT INTO `tab{doctype}` "
				"(name, company, docstatus, posting_date, due_date, is_opening, grand_total, "
				"base_net_total, base_grand_total, base_rounded_total, base_rounding_adjustment) "
				"VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
				(cls.invoice, cls.company, 1, TODAY, TODAY, "No", GRAND, AMOUNT, GRAND, TOTAL, TOTAL - GRAND),
			)
		for index, (status, age, docstatus, company) in enumerate(
			(
				("In Progress", timedelta(minutes=5), 1, cls.company),
				("Queued", timedelta(hours=1), 1, cls.company),
				("In Progress", timedelta(hours=3), 1, cls.company),
				("Completed", timedelta(minutes=5), 1, cls.company),
				("Queued", timedelta(minutes=5), 0, cls.company),
				("Queued", timedelta(minutes=5), 1, cls.peer),
			)
		):
			name = cls.names[index]
			frappe.db.sql(
				f"INSERT INTO `tab{RAL}` (name, company, docstatus, status, modified) "
				"VALUES (%s, %s, %s, %s, %s)",
				(name, company, docstatus, status, NOW - age),
			)
			for doctype in (SI, PI, "Journal Entry"):
				frappe.db.sql(
					f"INSERT INTO `tab{ITEMS}` (name, parent, parenttype, parentfield, voucher_type, voucher_no) "
					"VALUES (%s, %s, %s, %s, %s, %s)",
					(
						cls._item_name(name, doctype),
						name,
						RAL,
						"vouchers",
						doctype,
						cls._item_name(name, doctype),
					),
				)
		frappe.db.commit()
		row = state.get(cls.company)
		cls.defaults = {
			column: getattr(row, column) for column in state.STATE_COLUMNS if column.startswith("duck_")
		}

	@classmethod
	def _delete_fixtures(cls):
		frappe.db.rollback()
		frappe.db.sql(
			f"DELETE FROM `tab{ITEMS}` WHERE name IN %s",
			(
				tuple(
					cls._item_name(name, doctype)
					for name in cls.names
					for doctype in (SI, PI, "Journal Entry")
				),
			),
		)
		frappe.db.sql(f"DELETE FROM `tab{RAL}` WHERE name IN %s", (cls.names,))
		for doctype in (SI, PI):
			frappe.db.sql(f"DELETE FROM `tab{doctype}` WHERE name = %s", (cls.invoice,))
		frappe.db.sql(f"DELETE FROM `{STATE_TABLE}` WHERE name IN %s", ((cls.company, cls.peer),))
		frappe.db.commit()

	def setUp(self):
		super().setUp()
		prefix = f"jarvis:pcal2:bench_build:test:{uuid4().hex}:"
		self.enterContext(patch.object(bench_slots, "_SLOT_PREFIX", prefix))
		self.enterContext(patch.object(bench_slots.constants, "BENCH_BUILD_SLOTS", 1))
		self.addCleanup(frappe.cache.execute_command, "DEL", frappe.cache.make_key(prefix + "0", shared=True))
		frappe.db.rollback()
		gate.clear()
		self.assertFalse(gate.stopped(), "The DuckDB stop key must be clear on the test site.")
		self.addCleanup(self._reset)
		base = files.directory()
		area = self.enterContext(TemporaryDirectory(prefix="_JPC2_", dir=base))
		self.root = Path(area) / constants.DIR_NAME
		get_path = frappe.get_site_path
		self.enterContext(
			patch.object(
				frappe,
				"get_site_path",
				lambda *parts: (
					str(self.root) if parts == ("private", constants.DIR_NAME) else get_path(*parts)
				),
			)
		)
		self.enterContext(patch.object(gate, "site_ok", return_value=(True, None)))
		self.enterContext(patch.object(files, "free_ok", return_value=True))
		self.enterContext(patch.object(read_log, "company_digest", side_effect=company_hash))
		self.enterContext(patch.object(gate, "identity", side_effect=self._identity))
		self.enterContext(patch.object(voucher_build, "precisions", return_value=(2, 2)))
		self.enterContext(freeze_site_time(NOW, parity, build, state, change_sources))
		self.enqueue = self.enterContext(patch.object(frappe, "enqueue", return_value="job"))
		self.enterContext(patch.object(jobs.index_jobs, "_check_backlog"))
		self.changed = self.enterContext(patch.object(changes, "changed_set", return_value=frozenset()))
		self.enqueued_reposts = self.enterContext(patch.object(parity, "is_job_enqueued", return_value=False))
		self.alert = self.enterContext(patch.object(metrics, "queue_alert"))
		self.enterContext(patch.object(metrics, "flush_alerts"))
		self.created = []
		new_name = files.new_name
		self.enterContext(patch.object(files, "new_name", side_effect=lambda: self._remember(new_name())))
		self.addCleanup(self._remove_files)

	def test_difference_marks_unusable_at_once(self):
		check = self._target("active", amount=AMOUNT + 1)
		with patch.object(build, "start_build", return_value="started") as start:
			self.assertEqual(check(), "fail")
		self.assertEqual(self._row().duck_pair_status, "unusable")
		self.assertEqual(self._alerts("duck_parity"), 1)
		start.assert_called_once_with(self.company, "parity")

	def test_each_parity_difference_fails_for_both_bases_and_targets(self):
		for target in ("active", "candidate"):
			for basis in ("posting", "due"):
				for column in ("n", "g", "t", "count"):
					with self.subTest(target=target, basis=basis, column=column):
						check = self._target(target, basis=basis, column=column)
						with patch.object(build, "start_build", return_value="started"):
							self.assertEqual(check(), "fail")

	def test_active_fail_unusable_committed_before_start_build(self):
		check = self._target("active", amount=AMOUNT + 1)

		def start(company, reason):
			self.assertEqual(frappe.db.transaction_writes, 0)
			frappe.db.rollback()
			self.assertEqual(state.get(company).duck_pair_status, "unusable")

		with patch.object(build, "start_build", side_effect=start) as mocked:
			self.assertEqual(check(), "fail")
		mocked.assert_called_once_with(self.company, "parity")

	def test_candidate_checked_by_exact_file_beside_healthy_active(self):
		active = self._target("active")
		candidate = self._target("candidate", amount=AMOUNT + 1)
		self.assertEqual(active(), "pass")
		self.assertEqual(candidate(), "fail")
		self.assertEqual(self._row().duck_build_status, "failed")
		self.enqueue.assert_not_called()

	def test_candidate_identity_changed_stale_target_no_failed_at(self):
		check = self._target("candidate")
		self._set(duck_build_settings_fp="old")
		with patch.object(read, "file_sums") as sums, patch.object(build, "start_build"):
			self.assertEqual(check(), "stale_target")
		sums.assert_not_called()
		self.assertIsNone(self._row().duck_build_failed_at)
		self.assertEqual(self._alerts("duck_parity"), 0)
		self.assertEqual(self._row().duck_reason, "identity_changed")
		self.enqueue.assert_not_called()

	def test_identity_change_while_verifying_restarts_without_failed_at(self):
		check = self._target("candidate")
		previous = self._row()
		self._set(duck_build_settings_fp="old")
		with patch.object(build, "start_build", wraps=build.start_build) as start:
			self.assertEqual(check(), "stale_target")
		start.assert_called_once_with(
			self.company, "identity_changed", rebuild_fp=self._identity(self.company, self._row()).fp
		)
		row = self._row()
		self.assertEqual(row.duck_build_status, "building")
		self.assertNotEqual(row.duck_build_id, previous.duck_build_id)
		self.assertEqual(self.enqueue.call_args.args[0], jobs.METHODS["build_slice"])
		self.assertIsNone(row.duck_build_failed_at)
		self.assertEqual(self._alerts("duck_build_failed"), 0)

	def test_identity_flap_refuses_unchecked_publish(self):
		check = self._target("candidate")
		row = self._row()
		with patch.object(build, "start_build"), patch.object(read, "file_sums") as sums:
			self._set(cache_token="changed")
			self.assertEqual(check(), "stale_target")
			self._set(cache_token=row.cache_token)
		sums.assert_not_called()
		self.assertEqual(build.publish(self.company, row.duck_build_id, row.duck_build_nonce), "superseded")
		self.assertEqual(self._row().duck_build_status, "failed")
		self.assertFalse((self.root / row.duck_build_file2).exists())
		self.enqueue.assert_not_called()

	def test_identity_flap_during_writer_wait_still_fails_candidate(self):
		check = self._target("candidate")
		row = self._row()
		with patch.object(build, "start_build"), patch.object(read, "file_sums") as sums:
			self._set(cache_token="changed")
			with patch.object(parity, "writer_lock", side_effect=WriterBusy()), patch.object(build, "sleep"):
				self.assertEqual(check(), "retry")
			self._set(cache_token=row.cache_token)
			method = self.enqueue.call_args
			self.assertEqual(method.args[0], jobs.METHODS["parity"])
			retry = {
				key: method.kwargs[key]
				for key in (
					"company",
					"target",
					"name",
					"nonce",
					"build_id",
					"attempt",
					"delay_s",
					"retry_until",
					"identity_changed",
				)
			}
			with patch.object(jobs, "sleep"):
				self.assertEqual(frappe.get_attr(method.args[0])(**retry), "stale_target")
		sums.assert_not_called()
		self.assertEqual(self._row().duck_reason, "identity_changed")
		self.assertEqual(build.publish(self.company, row.duck_build_id, row.duck_build_nonce), "superseded")

	def test_candidate_published_only_after_pass(self):
		check = self._target("candidate")
		before = self._row()
		self.assertEqual(check(), "pass")
		self.assertEqual(self._row().duck_build_status, "verifying")
		self.assertFalse((self.root / before.duck_build_file2).exists())
		self.assertEqual(self.enqueue.call_count, 1)
		self.assertEqual(self.enqueue.call_args.args[0], jobs.METHODS["publish"])
		self.assertEqual(self.enqueue.call_args.kwargs["checked_nonce"], before.duck_build_nonce)

	def test_candidate_result_retries_writer_save_before_publish(self):
		check = self._target("candidate")
		writer_lock = parity.writer_lock
		with (
			patch.object(parity, "writer_lock", side_effect=[WriterBusy(), writer_lock(self.company)]),
			patch.object(build, "sleep") as pause,
			patch.object(parity, "_compare", wraps=parity._compare) as compare,
		):
			self.assertEqual(check(), "pass")
		pause.assert_called_once_with(constants.FLIP_BACKOFF_S[0])
		compare.assert_called_once()
		self.assertEqual(self.enqueue.call_args.args[0], jobs.METHODS["publish"])

	def test_candidate_writer_wait_requeues_same_attempt_without_stale_recovery(self):
		check = self._target("candidate")
		build_id = self._row().duck_build_id
		pending_key = keys.key(self.company, "duck_pending", build_id)
		self._set(duck_build_recoveries=constants.BUILD_RECOVERIES_MAX)
		retry_uuid = uuid4()
		with (
			patch.object(parity, "writer_lock", side_effect=WriterBusy()) as writer,
			patch.object(build, "sleep") as pause,
			patch.object(jobs, "uuid4", return_value=retry_uuid),
		):
			self.assertEqual(check(attempt=1), "retry")
		self.assertEqual(writer.call_count, 1 + len(constants.FLIP_BACKOFF_S))
		self.assertEqual([entry.args[0] for entry in pause.call_args_list], list(constants.FLIP_BACKOFF_S))
		method = self.enqueue.call_args
		self.assertEqual(method.args[0], jobs.METHODS["parity"])
		kwargs = method.kwargs
		self.assertEqual(kwargs["attempt"], 1)
		self.assertGreater(kwargs["delay_s"], 0)
		# C-7: A fresh job ID avoids a collision, and duck_pending keeps the build visible while queued.
		job_id = f"pcal2:duck_parity:{company_hash(self.company)}:{retry_uuid.hex}"
		self.assertEqual(kwargs["job_id"], job_id)
		self.assertEqual(frappe.cache.execute_command("GET", pending_key), job_id.encode())
		self.assertEqual(jobs.pending_build_job_id(self.company, build_id), job_id)
		self._set(duck_build_heartbeat=NOW - 2 * constants.BUILD_STALE)
		with patch.object(jobs.index_jobs, "chain_job_status", return_value="queued") as status:
			self.assertEqual(build.recover_if_stale(self.company, self._row()), "running")
		status.assert_called_once_with(job_id)
		self.assertEqual(self._row().duck_build_recoveries, constants.BUILD_RECOVERIES_MAX)
		self.assertIsNone(self._row().duck_build_failed_at)
		with patch.object(jobs, "sleep") as pause:
			retry = {
				key: kwargs[key] for key in ("name", "nonce", "build_id", "attempt", "delay_s", "retry_until")
			}
			self.assertEqual(frappe.get_attr(method.args[0])(self.company, "candidate", **retry), "pass")
		pause.assert_called_once_with(kwargs["delay_s"])
		self.assertEqual(self.enqueue.call_args.args[0], jobs.METHODS["publish"])

	def test_parity_writer_retry_stops_after_deadline(self):
		for target in ("active", "candidate"):
			with self.subTest(target=target):
				self._assert_parity_writer_retry_stops_after_deadline(target)

	def _assert_parity_writer_retry_stops_after_deadline(self, target):
		self.enqueue.reset_mock()
		self.alert.reset_mock()
		check = self._target(target)
		build_id = check.keywords.get("build_id")
		clock = Mock(return_value=1000)
		with (
			patch.object(parity, "time", clock),
			patch.object(parity, "writer_lock", side_effect=WriterBusy()),
			patch.object(build, "sleep"),
			patch.object(jobs, "sleep"),
		):
			self.assertEqual(check(), "retry")
			first = self.enqueue.call_args
			retry = {
				key: first.kwargs[key]
				for key in (
					"company",
					"target",
					"name",
					"nonce",
					"build_id",
					"attempt",
					"delay_s",
					"retry_until",
				)
			}
			self.assertEqual(retry["retry_until"], 2800)
			run = frappe.get_attr(first.args[0])
			clock.return_value = 2000
			self.assertEqual(run(**retry), "retry")
			second = self.enqueue.call_args
			self.assertEqual(second.kwargs["retry_until"], retry["retry_until"])
			if target == "candidate":
				self.assertNotEqual(first.kwargs["job_id"], second.kwargs["job_id"])
				self.assertEqual(jobs.pending_build_job_id(self.company, build_id), second.kwargs["job_id"])
			else:
				self.assertNotIn("job_id", first.kwargs)
				self.assertNotIn("job_id", second.kwargs)
			clock.side_effect = (2799, 2801)
			self.assertEqual(run(**retry), "retry_expired")
		self.assertEqual(self.enqueue.call_count, 2)
		# The shared invoices have more decimal places than the configured precision.
		retry_alerts = [entry for entry in self.alert.call_args_list if entry.args[0] != "precision_excess"]
		self.assertEqual(
			retry_alerts, [call("duck_parity_retry_expired", self.company, "parity writer retry expired")]
		)
		self.alert.reset_mock()
		with (
			patch.object(parity, "time", return_value=2800),
			patch.object(jobs, "sleep"),
			patch.object(parity, "_compare") as compare,
			patch.object(metrics, "metrics_line") as metrics_line,
		):
			self.assertEqual(run(**retry), "retry_expired")
		compare.assert_not_called()
		metrics_line.assert_called_once()
		self.assertEqual(metrics_line.call_args.kwargs["outcome"], "retry_expired")
		self.assertEqual(self.enqueue.call_count, 2)
		self.alert.assert_called_once_with(
			"duck_parity_retry_expired", self.company, "parity writer retry expired"
		)
		if target == "candidate":
			self._set(duck_build_heartbeat=NOW - 2 * constants.BUILD_STALE)
			with patch.object(jobs.index_jobs, "chain_job_status", return_value="finished"):
				self.assertEqual(build.recover_if_stale(self.company, self._row()), "resumed")

	def test_candidate_fail_keeps_old_pair(self):
		self._target("active")
		check = self._target("candidate", amount=AMOUNT + 1)
		old = self._row()
		self.assertEqual(check(), "fail")
		row = self._row()
		self.assertEqual(
			(row.duck_pair_status, row.duck_pair_id, row.duck_file_a),
			("ready", old.duck_pair_id, old.duck_file_a),
		)
		self.assertIsNotNone(row.duck_build_failed_at)
		self.assertEqual((row.duck_build_file, row.duck_build_file2), (None, None))
		self.assertEqual(self._alerts("duck_build_failed"), 1)
		self.enqueue.assert_not_called()

	def test_late_result_discarded_after_replacement(self):
		check = self._target("active", amount=AMOUNT + 1)
		real = parity._compare

		def replace_pair(*args, **kwargs):
			result = real(*args, **kwargs)
			frappe.db.rollback()
			self._set(duck_pair_id="replacement")
			return result

		with patch.object(parity, "_compare", side_effect=replace_pair):
			self.assertEqual(check(), "stale_target")
		self.assertEqual(self._row().duck_pair_status, "ready")
		self.assertEqual(self._alerts("duck_parity"), 0)
		self.enqueue.assert_not_called()

	def test_nonce_change_during_check_incomplete(self):
		check = self._target("active")
		name = self._row().duck_file_a
		self._change_meta(name, nonce="changed")
		self.assertEqual(check(), "incomplete")
		self.assertIsNone(self._row().duck_parity_at)
		self.enqueue.assert_not_called()

	def test_parity_liveness_keeps_verifying_fresh(self):
		check = self._target("candidate")
		slot = bench_slots.claim(self.company, "duck")
		alive_key = keys.key(self.company, "duck_parity_alive")
		build_id = self._row().duck_build_id
		later = NOW + constants.BUILD_STALE + timedelta(seconds=1)
		renewed, done = Event(), Event()
		renew_lease = redis_slots.renew

		def renew(key, token, ttl):
			ok = renew_lease(key, token, ttl)
			if key == alive_key and ok:
				renewed.set()
			return ok

		clock = Mock(
			wait=Mock(side_effect=lambda timeout: renewed.is_set() and done.wait(timeout)), set=done.set
		)

		def during_snapshot(*args, **kwargs):
			self.assertTrue(renewed.wait(2))
			row = state.get(self.company)
			self.assertEqual(row.duck_build_heartbeat, NOW)
			self.assertEqual(frappe.cache.execute_command("GET", alive_key), build_id.encode())
			self.assertTrue(build.alive(self.company, row, later))
			return frozenset()

		self.changed.side_effect = during_snapshot
		with (
			patch.object(parity, "Event", return_value=clock),
			patch.object(redis_slots, "renew", side_effect=renew) as renewals,
			patch.object(build, "alive", wraps=build.alive) as alive,
		):
			self.assertEqual(check(), "pass")
		self.assertEqual([entry.args[2] for entry in alive.call_args_list], [NOW, later, NOW])
		calls = renewals.call_args_list
		parity_beat = calls.index(call(alive_key, build_id, 2 * constants.HEARTBEAT_EVERY_S))
		self.assertEqual(
			calls[parity_beat - 1], call(slot.key, slot.token, bench_slots.constants.BENCH_SLOT_TTL_S)
		)
		self.assertIsNone(frappe.cache.execute_command("GET", alive_key))
		self.assertFalse(build.alive(self.company, self._row(), later))

	def test_candidate_failed_heartbeat_renewal_is_busy_and_resumable(self):
		check = self._target("candidate")
		row = self._row()
		slot = bench_slots.claim(self.company, "duck")
		self.assertIsNotNone(slot)

		def take_slot_during_compare(*args):
			slot.release()
			self.assertIsNotNone(bench_slots.claim(self.peer, "index"))
			return "pass"

		with patch.object(parity, "_compare", side_effect=take_slot_during_compare):
			self.assertEqual(check(), "busy")
		self.assertEqual(self._row().duck_build_id, row.duck_build_id)
		self.assertEqual(self._row().duck_build_status, "verifying")
		self.assertIsNone(frappe.cache.execute_command("GET", keys.key(self.company, "duck_parity_alive")))
		self.assertTrue(bench_slots.renew(self.peer, "index"))
		self.enqueue.assert_not_called()
		self.alert.assert_not_called()
		bench_slots.release(self.peer, "index")
		self.assertEqual(check(), "pass")

	def test_parity_enqueued_on_long(self):
		jobs.enqueue_parity(self.company, "candidate", name="candidate", nonce="nonce", build_id="build")
		self.assertEqual(self.enqueue.call_args.kwargs["queue"], "long")
		self.assertFalse(self.enqueue.call_args.kwargs["enqueue_after_commit"])
		self.assertNotIn(self.company, self.enqueue.call_args.kwargs["job_id"])

	def test_parity_recovery_job_id_differs_from_dead_run(self):
		check = self._target("candidate")
		target = check.keywords
		jobs.enqueue_parity(self.company, "candidate", **target)
		self._set(duck_build_heartbeat=NOW - 2 * constants.BUILD_STALE)
		self.assertEqual(build.recover_if_stale(self.company, self._row()), "resumed")
		first, recovered = self.enqueue.call_args_list
		self.assertNotEqual(first.kwargs["job_id"], recovered.kwargs["job_id"])
		self.assertEqual(first.kwargs["build_id"], recovered.kwargs["build_id"])

	def test_parity_releases_file_before_live_compare(self):
		check = self._target("active")
		name = self._row().duck_file_a
		original_open, original_posting, original_reposts = (
			files.connect,
			month_book.posting_days,
			parity._repost_keys,
		)
		events = []
		self.changed.side_effect = lambda *a, **kw: events.append("c") or frozenset()

		def reposts(*args):
			events.append("r")
			return original_reposts(*args)

		@contextmanager
		def opened(*args, **kwargs):
			self.assertEqual(events, ["c", "r"])
			events.append("open")
			with original_open(*args, **kwargs) as conn:
				yield conn
			events.append("close")

		def live(*args, **kwargs):
			self.assertEqual(events[-1], "close")
			with duck_lock(name), original_open(name, writer=True):
				pass
			return original_posting(*args, **kwargs)

		with (
			patch.object(parity, "_repost_keys", side_effect=reposts),
			patch.object(parity, "_month_pool", return_value={date(2026, 11, 1), MONTH}),
			patch.object(files, "connect", opened),
			patch.object(read, "file_sums", wraps=read.file_sums) as sums,
			patch.object(month_book, "posting_days", side_effect=live) as compared,
		):
			self.assertEqual(check(), "pass")
		sums.assert_called_once()
		self.assertTrue(compared.called)

	def test_parity_replaces_changed_vouchers_and_excludes_reposts_on_both_bases(self):
		check = self._target("candidate", amount=AMOUNT + 1)
		self.changed.return_value = frozenset(((AR, self.invoice), (AP, self.invoice)))
		with patch.object(parity, "_repost_keys", return_value=frozenset(((AP, self.invoice),))):
			self.assertEqual(check(), "pass")
		self.assertEqual(self.enqueue.call_args.args[0], jobs.METHODS["publish"])

	def test_same_month_raw_schedule_move_fails_due_parity(self):
		june = date(2026, 6, 1)
		first, second = june.replace(day=10), june.replace(day=20)
		schedule = f"{self.invoice}_schedule"
		frappe.db.sql(
			"INSERT INTO `tabPayment Schedule` "
			"(name, parent, parenttype, parentfield, idx, due_date, base_payment_amount) "
			"VALUES (%s, %s, %s, %s, %s, %s, %s)",
			(schedule, self.invoice, SI, "payment_schedule", 1, first, GRAND),
		)
		self.addCleanup(self._delete_schedule, schedule)
		self._set(lmin_receivable=-200)
		check = self._target("active")
		name = self._row().duck_file_a
		with duck_lock(name), files.connect(name, writer=True) as conn:
			conn.execute("UPDATE due SET due_date = ? WHERE side = ?", (first, AR))
			conn.execute("INSERT INTO due SELECT * FROM due WHERE side = ?", (AP,))
		with (
			patch.object(parity, "_due_months", return_value=(june,)),
			patch.object(build, "start_build"),
		):
			self.assertEqual(check(), "pass")
			frappe.db.sql(
				"UPDATE `tabPayment Schedule` SET due_date = %s WHERE name = %s", (second, schedule)
			)
			frappe.db.commit()
			self.assertEqual(check(), "fail")

	def _delete_schedule(self, name):
		frappe.db.sql("DELETE FROM `tabPayment Schedule` WHERE name = %s", (name,))
		frappe.db.commit()

	def test_old_month_present_only_in_file_fails_posting_parity(self):
		check = self._target("active")
		name = self._row().duck_file_a
		with duck_lock(name), files.connect(name, writer=True) as conn:
			conn.execute(
				"INSERT INTO posting VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
				(AR, self.invoice, date(2000, 1, 1), AMOUNT, AMOUNT, AMOUNT, False, False),
			)
		with patch.object(build, "start_build", return_value="started"):
			self.assertEqual(check(), "fail")

	def test_candidate_incomplete_requeues_under_own_bound(self):
		check = self._target("candidate")
		self._set(duck_build_recoveries=1)
		self.changed.return_value = changes.Overflow()
		heartbeats = []

		def enqueue(method, **kwargs):
			self.assertEqual(method, jobs.METHODS["parity"])
			frappe.db.rollback()
			row = state.get(self.company)
			heartbeats.append(row.duck_build_heartbeat)
			self.assertEqual(row.duck_build_recoveries, 1)
			frappe.db.rollback()
			return "job"

		self.enqueue.side_effect = enqueue
		for attempt in range(constants.PARITY_TRIES_MAX):
			with freeze_site_time(NOW + timedelta(minutes=attempt), parity, state):
				self.assertEqual(check(attempt=attempt), "incomplete")
		self.assertEqual(heartbeats, [NOW, NOW + timedelta(minutes=1)])
		self.assertEqual([entry.kwargs["attempt"] for entry in self.enqueue.call_args_list], [1, 2])
		first, second = [entry.kwargs.get("delay_s", 0) for entry in self.enqueue.call_args_list]
		self.assertGreater(first, 0)
		self.assertGreater(second, first)
		self.assertEqual(len({entry.kwargs["job_id"] for entry in self.enqueue.call_args_list}), 2)
		row = self._row()
		self.assertEqual((row.duck_build_status, row.duck_reason), ("failed", "parity_incomplete"))
		self.assertEqual(row.duck_build_recoveries, 1)
		self.assertIsNotNone(row.duck_build_failed_at)
		self.assertEqual(self._alerts("duck_build_failed"), 1)

	def test_weekly_error_in_one_company_next_enqueued(self):
		for company in (self.company, self.peer):
			self._target("active", company=company)
			self._set(company, last_opened=NOW, duck_parity_at=NOW - timedelta(days=8))

		def fail_first(company, *args, **kwargs):
			if company == self.company:
				raise RuntimeError(self.company)
			return "job"

		with (
			patch.object(jobs, "enqueue_parity", side_effect=fail_first) as enqueue,
			patch.object(frappe, "log_error") as log,
		):
			parity.weekly()
		self.assertEqual([entry.args[0] for entry in enqueue.call_args_list], [self.company, self.peer])
		self.assertTrue(log.call_args.kwargs["defer_insert"])
		self.assertNotIn(self.company, str(log.call_args))

	def test_parity_due_on_company_weekday(self):
		for company in (self.company, self.peer):
			self._target("active", company=company)
		digest = sha256((frappe.local.site + self.company).encode()).hexdigest()
		today = NOW + timedelta(days=(int(digest, 16) % 7 - NOW.weekday()) % 7)
		self._set(
			self.company, last_opened=today - timedelta(days=1), duck_parity_at=today - timedelta(days=7)
		)
		with patch.object(parity, "now_datetime", return_value=today - timedelta(days=1)):
			parity.weekly()
		self.enqueue.assert_not_called()
		self._set(self.company, duck_parity_at=today - timedelta(days=6))
		with patch.object(parity, "now_datetime", return_value=today):
			parity.weekly()
		self.assertEqual([entry.kwargs["company"] for entry in self.enqueue.call_args_list], [self.company])

	def test_parity_due_any_day_after_8_days(self):
		for company in (self.company, self.peer):
			self._target("active", company=company)
		peer_digest = sha256((frappe.local.site + self.peer).encode()).hexdigest()
		today = NOW + timedelta(days=(int(peer_digest, 16) % 7 - NOW.weekday()) % 7)
		digest = sha256((frappe.local.site + self.company).encode()).hexdigest()
		off_day = today + timedelta(days=int(digest, 16) % 7 == today.weekday())
		self._set(self.company, last_opened=off_day, duck_parity_at=off_day - timedelta(days=8))
		with patch.object(parity, "now_datetime", return_value=off_day):
			parity.weekly()
		self.assertEqual([entry.kwargs["company"] for entry in self.enqueue.call_args_list], [self.company])
		self.enqueue.reset_mock()
		self._set(self.peer, last_opened=today)
		self._set(self.company, last_opened=today, duck_parity_at=today - timedelta(days=8))
		with patch.object(parity, "now_datetime", return_value=today):
			parity.weekly()
		self.assertEqual(
			[entry.kwargs["company"] for entry in self.enqueue.call_args_list], [self.peer, self.company]
		)

	def test_repost_window_both_sides_live_status(self):
		live_parent = self.names[0]
		self.enqueued_reposts.side_effect = lambda job_id: job_id == constants.REPOST_JOB_PREFIX + live_parent
		self.assertEqual(parity._repost_keys(self.company, NOW), self._repost_pair(live_parent))

	def test_repost_window_old_release_2h(self):
		with patch.object(frappe, "get_meta", return_value=Mock(has_field=Mock(return_value=False))):
			self.assertEqual(
				parity._repost_keys(self.company, NOW),
				frozenset().union(*(self._repost_pair(self.names[index]) for index in (0, 1, 3))),
			)
		self.enqueued_reposts.assert_not_called()

	def test_dead_worker_stale_status_not_counted(self):
		self.assertEqual(parity._repost_keys(self.company, NOW), frozenset())
		self.assertIn(call(constants.REPOST_JOB_PREFIX + self.names[1]), self.enqueued_reposts.call_args_list)
		self.assertNotIn(
			call(constants.REPOST_JOB_PREFIX + self.names[2]), self.enqueued_reposts.call_args_list
		)

	def test_compaction_rebuild_old_pair_serves(self):
		self._target("active")
		self._set(duck_bytes=200, duck_published_bytes=100)
		active = self._row().duck_file_a
		with patch.object(build, "start_build", wraps=build.start_build) as start:
			parity.compact_if_needed(self.company)
			start.assert_not_called()
			self._set(duck_bytes=201)
			parity.compact_if_needed(self.company)
		start.assert_called_once_with(self.company, "compact")
		row = self._row()
		self.assertEqual((row.duck_pair_status, row.duck_file_a), ("ready", active))
		self.assertEqual(row.duck_build_status, "building")

	def test_weekly_stop_key_first_active_ready_only(self):
		self._target("active")
		self._set(last_opened=NOW, duck_parity_at=NOW - timedelta(days=8))
		self._target("active", company=self.peer)
		self._set(self.peer, last_opened=NOW - 2 * constants.ACTIVE_FOR)
		with self._stopped_site():
			with patch.object(frappe.db, "sql", wraps=frappe.db.sql) as sql:
				parity.weekly()
			sql.assert_not_called()
		self.enqueue.assert_not_called()
		parity.weekly()
		self.assertEqual([entry.kwargs["company"] for entry in self.enqueue.call_args_list], [self.company])
		self.enqueue.reset_mock()
		gate.site_ok.reset_mock()
		self._set(duck_pair_status="unusable")
		self._set(self.peer, build_version=0, last_opened=NOW)
		parity.weekly()
		self.enqueue.assert_not_called()
		frappe.db.rollback()
		self._set(last_opened=NOW - 2 * constants.ACTIVE_FOR)
		gate.site_ok.reset_mock()
		parity.weekly()
		gate.site_ok.assert_not_called()

	def test_parity_metrics_line(self):
		check = self._target("active")
		with patch.object(metrics, "metrics_line") as log:
			self.assertEqual(check(), "pass")
		self.assertEqual(log.call_args.args, ("duck_parity", self.company))
		fields = log.call_args.kwargs
		self.assertEqual((fields["target"], fields["outcome"]), ("active", "pass"))
		self.assertGreater(fields["months"], 0)
		self.assertIn("rows", fields)
		self.assertIn("ms", fields)

	def test_janitor_skips_named_young_locked_and_links(self):
		self._target("active")
		named = self.root / self._row().duck_file_a
		self._age(named)
		young, locked, dead = (self._dummy_file() for _ in range(3))
		for path in (locked, dead):
			self._age(path)
		wal = dead.with_name(dead.name + ".wal")
		wal.touch()
		protected = self.root / "protected"
		protected.touch()
		self._age(protected)
		link = self.root / files.new_name()
		link.symlink_to(protected)
		self.addCleanup(link.unlink, missing_ok=True)
		with duck_lock(locked.name):
			parity.janitor()
		self.assertTrue(all(path.exists() for path in (named, young, locked, protected)))
		self.assertTrue(link.is_symlink())
		self.assertFalse(dead.exists())
		self.assertFalse(wal.exists())

	def test_janitor_skips_both_build_names(self):
		self._target("candidate")
		row = self._row()
		first, second = (self.root / name for name in (row.duck_build_file, row.duck_build_file2))
		second.touch()
		for path in (first, second):
			self._age(path)
		parity.janitor()
		self.assertTrue(first.exists())
		self.assertTrue(second.exists())

	def test_janitor_reaps_old_lone_sidecar_under_family_lock(self):
		base = files.new_name()
		partial = files.directory() / (base + ".tmp")
		partial.touch()
		parity.janitor()
		self.assertTrue(partial.exists())
		self._age(partial)
		with duck_lock(base):
			parity.janitor()
		self.assertTrue(partial.exists())
		parity.janitor()
		self.assertFalse(partial.exists())

	def test_janitor_reaps_stale_tmp_dirs_only(self):
		root = files.directory() / constants.TMP_DIR
		old, young, recent_child = (root / f"1-{idx:016x}" for idx in range(3))
		for path in (old, young, recent_child):
			path.mkdir(mode=0o700)
			(path / "duckdb_temp").touch()
		self._age(old / "duckdb_temp")
		self._age(old)
		self._age(recent_child)
		link = root / "1-aaaaaaaaaaaaaaaa"
		link.symlink_to(young, target_is_directory=True)
		parity.janitor()
		self.assertFalse(old.exists())
		self.assertTrue(young.exists())
		self.assertTrue(recent_child.exists())
		self.assertTrue(link.is_symlink())

	def test_maintenance_stops_candidate_parity_before_any_step(self):
		check = self._target("candidate")
		build_id = self._row().duck_build_id
		self.addCleanup(switches.consume_chain_stopped, self.company, "duck", build_id)
		with (
			patch.object(switches, "maintenance_on", return_value=True),
			patch.object(parity, "_compare") as compare,
			patch.object(parity, "_save_result") as save,
		):
			self.assertEqual(check(attempt=1), "stopped")
		compare.assert_not_called()
		save.assert_not_called()
		self.enqueue.assert_not_called()
		self.assertTrue(switches.chain_stopped(self.company, "duck", build_id))
		self.assertEqual(self._row().duck_build_status, "verifying")
		self.assertIsNone(self._row().duck_build_failed_at)

	def test_maintenance_during_compare_stops_before_apply(self):
		for target in ("candidate", "active"):
			with self.subTest(target=target):
				check = self._target(target, amount=AMOUNT + 1)
				build_id = self._row().duck_build_id if target == "candidate" else None
				self.addCleanup(switches.consume_chain_stopped, self.company, "duck", build_id)
				on = {"value": False}
				file_sums = read.file_sums

				def turn_on(*args, file_sums=file_sums, on=on, **kwargs):
					on["value"] = True
					return file_sums(*args, **kwargs)

				with (
					patch.object(switches, "maintenance_on", side_effect=lambda on=on: on["value"]),
					patch.object(read, "file_sums", side_effect=turn_on),
					patch.object(parity, "_matches_live") as matches,
					patch.object(parity, "_apply") as apply,
					patch.object(parity, "_save_result") as save,
					patch.object(build, "start_build") as start,
				):
					self.assertEqual(check(attempt=1), "stopped")
				# The compare loop stops between steps, before it reads another month.
				matches.assert_not_called()
				apply.assert_not_called()
				save.assert_not_called()
				start.assert_not_called()
				self.enqueue.assert_not_called()
				self.assertNotEqual(self._row().duck_pair_status, "unusable")
				self.assertNotEqual(self._row().duck_build_status, "failed")
				self.assertEqual(self._alerts("duck_parity"), 0)

	def test_maintenance_stops_between_posting_and_due_months_in_compare(self):
		check = self._target("candidate")
		build_id = self._row().duck_build_id
		self.addCleanup(switches.consume_chain_stopped, self.company, "duck", build_id)
		on = {"value": False}
		matches_live = parity._matches_live

		def posting_then_maintenance(*args, matches_live=matches_live, on=on, **kwargs):
			result = matches_live(*args, **kwargs)
			on["value"] = True
			return result

		with (
			patch.object(switches, "maintenance_on", side_effect=lambda: on["value"]),
			patch.object(parity, "_matches_live", side_effect=posting_then_maintenance) as matches,
			patch.object(parity, "_apply") as apply,
			patch.object(parity, "_save_result") as save,
		):
			self.assertEqual(check(attempt=1), "stopped")
		# Only the posting check for the first side ran; the due-months loop never started.
		self.assertEqual(matches.call_count, 1)
		apply.assert_not_called()
		save.assert_not_called()
		self.enqueue.assert_not_called()
		self.assertTrue(switches.chain_stopped(self.company, "duck", build_id))

	def test_maintenance_after_compare_stops_before_apply(self):
		check = self._target("candidate")
		build_id = self._row().duck_build_id
		self.addCleanup(switches.consume_chain_stopped, self.company, "duck", build_id)
		on = {"value": False}
		compare = parity._compare

		def compare_then_maintenance(*args):
			outcome = compare(*args)
			on["value"] = True
			return outcome

		with (
			patch.object(switches, "maintenance_on", side_effect=lambda: on["value"]),
			patch.object(parity, "_compare", side_effect=compare_then_maintenance),
			patch.object(parity, "_save_result") as save,
		):
			self.assertEqual(check(), "stopped")
		save.assert_not_called()
		self.assertEqual(self._row().duck_build_status, "verifying")
		self.enqueue.assert_not_called()
		self.assertTrue(switches.chain_stopped(self.company, "duck", build_id))

	def test_maintenance_off_candidate_parity_unchanged(self):
		check = self._target("candidate")
		with patch.object(switches, "maintenance_on", return_value=False):
			self.assertEqual(check(), "pass")

	def _identity(self, company, row):
		return gate.Identity(
			files.format_id(), row.cache_token, "settings", 2, read_log.company_digest(company)
		)

	def _target(self, target, *, company=None, amount=AMOUNT, basis=None, column=None):
		company = company or self.company
		row = self._row(company)
		identity = self._identity(company, row)
		build_id, nonce, name = uuid4().hex, uuid4().hex, files.new_name()
		if target == "candidate":
			self.addCleanup(frappe.cache.execute_command, "DEL", keys.key(company, "duck_pending", build_id))
		with duck_lock(name):
			files.create(
				name,
				{
					"file_id": name,
					"build_id": build_id,
					"wm": NOW,
					"nonce": nonce,
					"format": identity.format,
					"token": identity.token,
					"settings_fp": identity.settings_fp,
					"p": identity.p,
					"company_digest": identity.company_digest,
				},
			)
			with files.connect(name, writer=True) as conn:
				files.write_meta(conn, {"state": "clean"})
				if company == self.company:
					for side in (AR, AP):
						conn.execute(
							"INSERT INTO posting VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
							(side, self.invoice, TODAY, amount, GRAND, TOTAL, False, False),
						)
						conn.execute(
							"INSERT INTO due VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
							(side, self.invoice, TODAY, TODAY, 0, amount, GRAND, TOTAL, False, False),
						)
					if column == "count":
						# Duplicate one day's row while leaving all three sums intact.
						conn.execute(
							f"INSERT INTO {basis} SELECT * REPLACE (0 AS n, 0 AS g, 0 AS t) "
							f"FROM {basis} WHERE side = ?",
							(AR,),
						)
					elif column is not None:
						conn.execute(f"UPDATE {basis} SET {column} = {column} + 1 WHERE side = ?", (AR,))
		if target == "candidate":
			self._set(
				company,
				duck_build_file=name,
				duck_build_file2=files.new_name(),
				duck_build_id=build_id,
				duck_build_wm=NOW,
				duck_build_nonce=nonce,
				duck_build_status="verifying",
				duck_build_format=identity.format,
				duck_build_token=identity.token,
				duck_build_settings_fp=identity.settings_fp,
				duck_build_p=identity.p,
			)
			return partial(parity.check, company, target, name=name, nonce=nonce, build_id=build_id)
		self._set(
			company,
			duck_active="a",
			duck_pair_id=build_id,
			duck_pair_status="ready",
			duck_file_a=name,
			duck_wm_a=NOW,
			duck_nonce_a=nonce,
			duck_format=identity.format,
			duck_token=identity.token,
			duck_settings_fp=identity.settings_fp,
			duck_p=identity.p,
		)
		return partial(parity.check, company, target, name=name, nonce=nonce)

	def _row(self, company=None):
		frappe.db.rollback()
		return state.get(company or self.company)

	def _set(self, company=None, **fields):
		assignments = ", ".join(f"`{field}` = %s" for field in fields)
		frappe.db.sql(
			f"UPDATE `{STATE_TABLE}` SET {assignments} WHERE name = %s",
			(*fields.values(), company or self.company),
		)
		frappe.db.commit()

	def _reset(self):
		frappe.db.rollback()
		for company in (self.company, self.peer):
			self._set(company, **self.defaults, last_opened=None, build_version=1, lmin_receivable=0)
			frappe.cache.execute_command("DEL", keys.key(company, "duck_parity_alive"))

	def _remember(self, name):
		self.created.append(name)
		return name

	def _remove_files(self):
		for name in self.created:
			with duck_lock(name):
				files.delete_family(name)

	def _dummy_file(self):
		path = files.directory() / files.new_name()
		path.touch()
		return path

	def _change_meta(self, name, **items):
		with duck_lock(name), files.connect(name, writer=True) as conn:
			files.write_meta(conn, items)

	def _alerts(self, kind):
		return sum(entry.args[0] == kind for entry in self.alert.call_args_list)

	@contextmanager
	def _stopped_site(self):
		config = Path(frappe.get_site_path("site_config.json"))
		prior = frappe.parse_json(config.read_text()).get(constants.DISABLE_KEY, "None")
		cleanup = ExitStack()
		self.addCleanup(cleanup.close)
		with cleanup:
			cleanup.callback(
				update_site_config, constants.DISABLE_KEY, prior if prior is not None else "None"
			)
			update_site_config(constants.DISABLE_KEY, 1)
			yield

	@staticmethod
	def _age(path):
		stamp = datetime.now().timestamp() - 2 * constants.JANITOR_MIN_AGE.total_seconds()
		os.utime(path, (stamp, stamp))

	@staticmethod
	def _item_name(name, doctype):
		return f"{name}_{doctype.split()[0]}"

	def _repost_pair(self, name):
		return frozenset(((AR, self._item_name(name, SI)), (AP, self._item_name(name, PI))))
