# PLAN-QUESTION: B11 implements date keyset paging only for open lists.
# A book list that needs Redis must wait for Redis to be available.
# PLAN-QUESTION: Resume a slice with the last ordered row and discard a checkpoint
# if the source snapshot changes. Only the complete list is visible to lookup.

from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, call, patch
from uuid import uuid4

import frappe
from erpnext.stock.doctype.item import item
from redis.exceptions import ConnectionError as RedisConnectionError

from jarvis.payment_calendar import api_v2, pcal_gate
from jarvis.payment_calendar.open_index import metrics, state, writer
from jarvis.payment_calendar.open_index.constants import DOCTYPE_STATE, SIDES
from jarvis.payment_calendar.v2 import (
	book_cache,
	constants,
	formats,
	jobs,
	key_lists,
	keys,
	leases,
	lists,
	month_book,
	restricted,
	snapshot,
	sql_hints,
	switches,
)
from jarvis.payment_calendar.v2.args import validate
from jarvis.payment_calendar.v2.updating import UpdatingSet
from jarvis.tests.payment_calendar_fixtures import is_calendar_test_site, require_calendar_test_site
from jarvis.tests.pcal_v2_api_case import V2ApiCase
from jarvis.tests.pcal_v2_fixtures import V2Fixtures
from jarvis.tests.pcal_v2_list_fixtures import ListFixtures
from jarvis.tests.pcal_v2_open_fixtures import BUILD, CLOCK, TODAY, freeze_site_time


def _run_enqueued(enqueued):
	kwargs = enqueued.kwargs.copy()
	for option in ("queue", "timeout", "enqueue_after_commit", "job_id", "deduplicate"):
		kwargs.pop(option, None)
	key_lists.build(**kwargs)


class TestKeyListRedis(TestCase):
	def setUp(self):
		super().setUp()
		self.assertTrue(is_calendar_test_site())
		self.company = f"_JPC2_{uuid4().hex[:10]}"
		self.addCleanup(self.clean_keys)
		self.cache = frappe.cache
		self.enqueue = self.enterContext(patch.object(frappe, "enqueue"))
		self.enterContext(patch.object(metrics, "flush_alerts"))
		self.addCleanup(metrics._reset_queue)
		metrics._reset_queue()
		self.enterContext(patch.object(formats, "settings_fp", return_value="settings"))
		self.enterContext(patch.object(snapshot, "stamp", return_value=(1, BUILD, CLOCK)))
		self.snap = SimpleNamespace(
			company=self.company,
			build_version=BUILD,
			today=TODAY,
			state=SimpleNamespace(cache_token="token", last_delta_at=CLOCK),
			open_state="ready",
			updating=UpdatingSet(frozenset(), frozenset(), None, 0),
		)
		self.enterContext(patch.object(lists.open_reads, "snapshot", return_value=self.snap))
		args = validate("get_list", company=self.company, kind="overdue_and_today", side="receivable")
		self.read = lists._ListRead(args, self.snap)
		self.binding = key_lists.bind(self.read, "outstanding", "desc")
		self.lease = keys.key_list_lease_key(self.company, self.binding.digest, "outstanding")
		self.source = [self.row("a", "30.123"), self.row("b", "20.002"), self.row("c", "10.005")]
		self.stream = self.enterContext(patch.object(key_lists, "_stream", side_effect=self.stream_rows))
		self.enterContext(patch.object(frappe.db, "rollback"))

	def test_page_by_getrange_exact(self):
		self.build()
		record = key_lists.lookup(self.binding, "outstanding")
		self.assertEqual(record.totals.count, 3)
		self.assertEqual(record.totals.outstanding, Decimal("60.130"))
		with patch.object(self.cache, "eval", wraps=self.cache.eval) as script:
			self.assertEqual(key_lists.page(record, 2, 2), [lists._row_key(self.source[-1])])
		args = script.call_args.args
		self.assertEqual(
			args[-2:],
			(
				record.offset + 2 * constants.KEY_RECORD_BYTES,
				record.offset + 3 * constants.KEY_RECORD_BYTES - 1,
			),
		)

	def test_built_only_by_job(self):
		self.assertIsNone(key_lists.lookup(self.binding, "outstanding"))
		self.stream.assert_not_called()
		self.assertIsNone(self.cache.get(self.binding.key))
		kwargs = self.enqueue.call_args.kwargs
		self.assertEqual(kwargs["queue"], "default")
		self.assertEqual(kwargs["timeout"], constants.JOB_TIMEOUT_S)
		self.assertTrue(kwargs["deduplicate"])
		self.assertIn(self.binding.digest, kwargs["job_id"])
		self.run_enqueued()
		self.assertEqual(key_lists.lookup(self.binding, "outstanding").totals.count, 3)
		self.enqueue.assert_called_once()

	def test_maintenance_on_lookup_does_not_enqueue_a_build(self):
		with patch.object(switches, "maintenance_on", return_value=True):
			self.assertIsNone(key_lists.lookup(self.binding, "outstanding"))
		self.stream.assert_not_called()
		self.enqueue.assert_not_called()

	def test_maintenance_off_lookup_enqueues_a_build(self):
		with patch.object(switches, "maintenance_on", return_value=False):
			self.assertIsNone(key_lists.lookup(self.binding, "outstanding"))
		self.enqueue.assert_called_once()

	def test_failed_build_alerts_and_polls_do_not_enqueue(self):
		with (
			patch.object(key_lists, "_build_slice", side_effect=RuntimeError),
			patch.object(metrics, "queue_alert") as alert,
			patch.object(metrics, "metrics_line") as line,
		):
			self.build()
		alert.assert_called_once_with("compute_failed", self.company, "key_list_failed class=RuntimeError")
		self.assertEqual(line.call_args.args, ("key_list", self.company))
		self.assertEqual(line.call_args.kwargs["rows"], 0)
		for _ in range(3):
			with self.assertRaises(key_lists.TemporarilyUnavailable):
				key_lists.lookup(self.binding, "outstanding")
		self.enqueue.assert_not_called()

	def test_outstanding_list_invalid_after_delta(self):
		self.build()
		self.snap.state.last_delta_at += timedelta(seconds=1)
		current = key_lists.bind(self.read, "outstanding", "desc")
		self.assertNotEqual(current.key, self.binding.key)
		self.assertIsNone(key_lists.lookup(current, "outstanding"))

	def test_key_includes_build_version(self):
		self.build()
		self.snap.build_version += 1
		current = key_lists.bind(self.read, "outstanding", "desc")
		self.assertNotEqual(current.key, self.binding.key)
		self.assertIsNone(key_lists.lookup(current, "outstanding"))

	def test_budget_shared_with_books(self):
		with (
			patch.object(constants, "COMPANY_BUDGET_BYTES", 1250),
			patch.object(formats, "settings_fp", return_value="settings"),
		):
			value = book_cache.BookValue(
				{
					"receivable": {
						TODAY + timedelta(days=day): month_book.BookSums(
							1, Decimal("100"), Decimal("100"), Decimal("100")
						)
						for day in range(20)
					}
				},
				CLOCK,
			)
			book_cache.store(self.company, "token", "2026-03", "posting", 1, value)
			book = keys.book_key(self.company, "token", "settings", "2026-03", "posting", 1)
			self.assertIsNotNone(self.cache.get(book))
			self.build()
		self.assertIsNone(self.cache.get(book))
		self.assertIsNotNone(self.cache.get(self.binding.key))

	def test_second_chain_refused_by_lease(self):
		def stream(*args):
			self.build()
			return self.stream_rows(*args)

		self.stream.side_effect = stream
		self.build()
		self.assertEqual(key_lists.lookup(self.binding, "outstanding").totals.count, 3)
		self.stream.assert_called_once()
		self.assertIsNone(self.cache.get(self.lease))

	def test_lease_taken_by_other_token_ends_continuation(self):
		self.start_continuation()
		self.cache.set(self.lease, "other", ex=constants.LEASE_TTL_S)
		self.run_enqueued()
		self.stream.assert_called_once()
		self.assertIsNone(self.cache.get(self.binding.key))
		self.assertEqual(self.cache.get(self.lease), b"other")

	def test_lease_expired_in_queue_reclaimed_and_continues(self):
		self.start_continuation()
		token = self.enqueue.call_args.kwargs["lease_token"]
		self.cache.delete(self.lease)
		with patch.object(leases, "hold", wraps=leases.hold) as held:
			self.run_enqueued()
		self.assertEqual(held.call_args_list[0], call(self.lease, token, constants.LEASE_TTL_S))
		record = key_lists.lookup(self.binding, "outstanding")
		self.assertEqual(key_lists.page(record, 1, 3), [lists._row_key(row) for row in self.source])
		self.assertIsNone(self.cache.get(self.lease))

	def test_lease_renewed_before_continuation_enqueue(self):
		trace = Mock()
		with patch.object(leases, "hold", wraps=leases.hold) as held:
			trace.attach_mock(held, "hold")
			trace.attach_mock(self.enqueue, "enqueue")
			self.start_continuation()
		token = self.enqueue.call_args.kwargs["lease_token"]
		self.assertEqual(trace.mock_calls[-2], call.hold(self.lease, token, constants.LEASE_TTL_S))
		self.assertNotIn("job_id", self.enqueue.call_args.kwargs)
		self.assertEqual(self.cache.get(self.lease), token.encode())

	def test_maintenance_stops_build_without_failure_or_queue(self):
		with (
			patch.object(switches, "maintenance_on", return_value=True),
			patch.object(jobs, "read_job_failed") as failed,
			patch.object(metrics, "queue_alert") as alert,
		):
			self.build()
		self.stream.assert_called_once()
		failed.assert_not_called()
		alert.assert_not_called()
		self.enqueue.assert_not_called()
		failure = jobs.read_job_failure_key(self.company, "key_list", self.binding.digest)
		self.assertIsNone(self.cache.get(failure))
		self.assertIsNone(self.cache.get(failure + ":count"))
		self.assertIsNone(self.cache.get(self.binding.key))
		self.assertIsNone(self.cache.get(self.lease))
		jobs.require_read_job_available(failure)
		self.assertIsNone(key_lists.lookup(self.binding, "outstanding"))
		self.enqueue.assert_called_once()
		self.run_enqueued()
		self.assertEqual(key_lists.lookup(self.binding, "outstanding").totals.count, 3)

	def test_maintenance_stops_continuation_and_releases_lease(self):
		self.start_continuation()
		with patch.object(switches, "maintenance_on", return_value=True):
			self.run_enqueued()
		self.enqueue.assert_called_once()
		self.assertIsNone(self.cache.get(self.lease))
		self.assertIsNone(self.cache.get(self.binding.key))

	def test_maintenance_checked_at_most_once_a_second(self):
		with (
			patch.object(switches, "monotonic", return_value=100.0),
			patch.object(switches, "maintenance_on", return_value=False) as check,
		):
			self.build()
		self.assertEqual(check.call_count, 1)
		self.assertEqual(key_lists.lookup(self.binding, "outstanding").totals.count, 3)

	def test_maintenance_checked_again_after_a_second(self):
		# Three rows, each more than the 1 s interval past the previous check: every row is due.
		ticks = iter([100.0, 101.5, 103.0])
		with (
			patch.object(switches, "monotonic", side_effect=lambda: next(ticks)),
			patch.object(switches, "maintenance_on", return_value=False) as check,
		):
			self.build()
		self.assertEqual(check.call_count, 3)

	def test_stop_key_alone_does_not_stop_key_list_build(self):
		with patch.object(switches, "_stopped_by_config", return_value=True):
			self.build()
		self.assertEqual(key_lists.lookup(self.binding, "outstanding").totals.count, 3)

	def build(self):
		key_lists.build(self.company, self.binding, "outstanding")

	def run_enqueued(self):
		_run_enqueued(self.enqueue.call_args)

	def start_continuation(self):
		with patch.object(
			key_lists, "monotonic", side_effect=[0, constants.JOB_TIMEOUT_S, constants.JOB_TIMEOUT_S]
		):
			self.build()
		self.enqueue.assert_called_once()
		self.assertIsNone(self.cache.get(self.binding.key))

	def clean_keys(self):
		for key in frappe.cache.scan_iter(match=f"{keys.company_prefix(self.company)}:*"):
			frappe.cache.delete(key)

	def row(self, label, amount):
		return {
			"row_kind": "due",
			"voucher_type": "Journal Entry",
			"voucher_no": label,
			"term_idx": 0,
			"row_id": label,
			"updating": 0,
			"net": amount,
			"grand": amount,
			"total": amount,
			"open_company": amount,
		}

	@contextmanager
	def stream_rows(self, read, sort, order, anchor, limit):
		rows = self.source if anchor is None else self.source[1:]
		yield iter(rows[:limit])


class TestKeyListLedger(V2ApiCase, TestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		require_calendar_test_site()
		cls.enterClassContext(freeze_site_time(CLOCK, lists, restricted, state, writer, item))
		cls.addClassCleanup(frappe.set_user, frappe.session.user)
		frappe.set_user("Administrator")
		cls.fx = ListFixtures(f"_JPC2_{uuid4().hex[:10]}")
		cls.company = cls.fx.company
		cls.addClassCleanup(cls.fx.clean_lists)
		cls.fx.open_build()
		frappe.db.set_value(DOCTYPE_STATE, cls.company, {"last_delta_at": CLOCK, "last_reconcile_at": CLOCK})
		frappe.db.commit()

	def setUp(self):
		super().setUp()
		self.addCleanup(self.fx.clean_case)
		self.addCleanup(self.clean_keys)
		for module in (formats, sql_hints, snapshot):
			module.clear()
			self.addCleanup(module.clear)
		self.gate = pcal_gate.Gate(
			self.company, frappe.session.user, dict.fromkeys(SIDES, pcal_gate.OPEN), {}, False
		)
		self.enterContext(patch.object(api_v2, "refresh_actor_access"))
		self.enterContext(patch.object(metrics, "flush_alerts"))
		self.enqueue = self.enterContext(patch.object(frappe, "enqueue"))
		self.enterContext(patch.object(pcal_gate, "entry", return_value=self.gate))
		self.enterContext(patch.object(pcal_gate, "unrestricted", return_value=(True, [])))
		self.pending = self.enterContext(
			patch.object(
				lists.open_reads.updates,
				"resolved",
				return_value=UpdatingSet(frozenset(), frozenset(), None, 0),
			)
		)
		self.enterContext(patch.object(constants, "DIRECT_LIST_MAX", 1))

	def test_fixture_imports_resolve(self):
		self.assertIsInstance(self.fx, V2Fixtures)

	def test_byte_cap_drops_sort_date_stays(self):
		self.seed_open()
		with (
			patch.object(constants, "KEY_LIST_MAX_BYTES", constants.KEY_RECORD_BYTES),
			patch.object(lists._ListRead, "examined_bound", return_value=constants.SYNC_ROWS_MAX + 1),
		):
			self.assertEqual(self.data()["state"], "calculating")
			self.run_enqueued()
			result = self.data()
		self.assertEqual((result["sort"], result["order"]), ("date", "asc"))
		self.assertIsNotNone(result["next_cursor"])
		self.enqueue.assert_called_once()

	def test_long_due_book_key_falls_back_to_date_without_another_build(self):
		self.fx.invoice(terms=0)
		self.fx.seed_due("long", voucher_no="å" * 115)
		self.fx.seed_due("other")
		frappe.db.commit()
		selection = {"kind": "month", "view": "due", "ym": TODAY.strftime("%Y-%m")}
		with patch.object(constants, "DIRECT_LIST_MAX", 0):
			self.assertEqual(self.data(**selection)["state"], "calculating")
			self.run_enqueued()
			first = self.data(**selection)
			self.assertEqual(first["sort"], "date")
			self.assertIsNotNone(first["next_cursor"])
			self.assertEqual(self.data(**selection, cursor=first["next_cursor"])["page"], 2)
			self.assertEqual(self.data(**selection, sort="party")["sort"], "date")
		self.enqueue.assert_called_once()

	def test_large_month_deep_page_no_offset_scan(self):
		invoices = [self.fx.invoice(terms=0) for _ in range(3)]
		frappe.db.commit()
		selection = {"kind": "month", "view": "posting", "ym": TODAY.strftime("%Y-%m"), "sort": "date"}
		with patch.object(month_book, "examined_bound", return_value=constants.SYNC_ROWS_MAX + 1):
			self.assertEqual(self.data(**selection)["state"], "calculating")
			self.run_enqueued()
			first = self.data(**selection)
			second = self.data(**selection, cursor=first["next_cursor"])
			with patch.object(frappe.db, "sql", wraps=frappe.db.sql) as sql:
				third = self.data(**selection, cursor=second["next_cursor"])
		self.assertEqual(third["page"], 3)
		self.assertEqual(
			[page["rows"][0]["voucher_no"] for page in (first, second, third)],
			sorted(invoice.name for invoice in invoices),
		)
		query = next(entry for entry in sql.call_args_list if "page_keys" in str(entry.args[0]))
		statement, params = query.args[:2]
		self.assertNotIn("OFFSET", statement.upper())
		if statement.startswith("SET STATEMENT"):
			statement = statement.split(" FOR ", 1)[1]
		plan = frappe.db.sql("EXPLAIN " + statement, params, as_dict=True)
		self.assertTrue(any(row.table == "inv" and row.key == "PRIMARY" for row in plan), plan)

	def test_vanished_row_cursor_stale(self):
		rows = self.seed_open()
		self.data()
		self.run_enqueued()
		first = self.data()
		missing = next(row for row in rows if row["voucher_no"] != first["rows"][0]["voucher_no"])
		self.pending.return_value = UpdatingSet(
			frozenset({(missing["voucher_type"], missing["voucher_no"])}), frozenset(), None, 0
		)
		with patch.object(constants, "DIRECT_LIST_MAX", 0):
			result = self.request(cursor=first["next_cursor"])
		self.assertEqual(result["code"], "cursor_stale")

	def test_redis_down_date_keyset_other_sort_unavailable(self):
		self.seed_open()
		with patch.object(frappe.cache, "eval", side_effect=RedisConnectionError):
			self.assertEqual(self.data(sort="date")["sort"], "date")
			self.assertEqual(self.request(sort="outstanding")["code"], "temporarily_unavailable")
		self.enqueue.assert_not_called()

	def test_key_list_end_to_end_through_get_list(self):
		rows = self.seed_open()
		pending = self.data()
		self.assertEqual(pending["state"], "calculating")
		self.assertIsNone(pending["rows"])
		self.run_enqueued()
		first = self.data()
		second = self.data(cursor=first["next_cursor"])
		self.assertEqual(
			[first["rows"][0]["voucher_no"], second["rows"][0]["voucher_no"]],
			[row["voucher_no"] for row in rows],
		)
		self.assertEqual(first["total"], 2)
		self.enqueue.assert_called_once()

	def seed_open(self):
		rows = [self.fx.seed_due(label) for label in ("a", "b")]
		frappe.db.commit()
		return rows

	def run_enqueued(self):
		call_ = next(item for item in self.enqueue.call_args_list if item.args[0] == jobs.KEY_LIST_METHOD)
		_run_enqueued(call_)

	def request(self, **kwargs):
		return api_v2.get_list(
			**{
				"company": self.company,
				"side": "receivable",
				"kind": "overdue_and_today",
				"page_size": 1,
				**kwargs,
			}
		)

	def data(self, **kwargs):
		result = self.request(**kwargs)
		self.assertTrue(result["ok"], result)
		return result["data"]

	def clean_keys(self):
		for key in frappe.cache.scan_iter(match=f"{keys.company_prefix(self.company)}:*"):
			frappe.cache.delete(key)

	def test_restricted_list_per_user_and_fingerprint(self):
		args = validate("get_list", company=self.company, kind="overdue_and_today", side="receivable")
		with patch.object(restricted, "fingerprint", side_effect=("first", "second", "first")):
			first = restricted._result_key(self.gate, "get_list", args, TODAY)
			changed = restricted._result_key(self.gate, "get_list", args, TODAY)
			other = restricted._result_key(
				replace(self.gate, actor="other@example.test"), "get_list", args, TODAY
			)
		self.assertEqual(len({first, changed, other}), 3)
