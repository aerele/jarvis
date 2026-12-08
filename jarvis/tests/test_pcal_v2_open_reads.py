# PLAN-QUESTION: The R1a readers have no conn argument, and the core PLE change index does not cover company.
# Keep the R1a request path. Use the same filters on a dedicated connection and a company-scoped LIMIT count.
# Keep the Open Item name in the list position to distinguish account rows that share a voucher term.
"""B6 tests for live open figures, the Index State stamp and the bounded updating set."""

import json
from contextlib import contextmanager
from datetime import date, timedelta
from decimal import Decimal
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4

import frappe
from erpnext.stock.doctype.item import item

from jarvis.payment_calendar import read_log
from jarvis.payment_calendar.open_index import (
	book_month,
	change_sources,
	delta,
	metrics,
	reconcile,
	state,
	writer,
)
from jarvis.payment_calendar.open_index.constants import (
	DOCTYPE_BOOK_MONTH,
	DOCTYPE_OPEN_DAY,
	DOCTYPE_OPEN_ITEM,
	DOCTYPE_OUTLIER,
	DOCTYPE_STATE,
	UNDATED,
)
from jarvis.payment_calendar.v2 import constants, jobs, keys, open_reads, snapshot, updating
from jarvis.payment_calendar.v2.errors import TemporarilyUnavailable
from jarvis.tests.payment_calendar_fixtures import require_calendar_test_site
from jarvis.tests.pcal_v2_fixtures import _COMPANY_ROWS, V2Fixtures, _delete_rows
from jarvis.tests.pcal_v2_open_fixtures import BUILD, CLOCK, TODAY, OpenFixtures, freeze_site_time, reader

D = Decimal
SIDE = "Receivable"
SI = "Sales Invoice"
PE = "Payment Entry"
MONTH = date(2026, 12, 1)
_DELTA_CLOCKS = (book_month, change_sources, delta, state, writer)


def ple(name, *, change=CLOCK, voucher_type=SI, against=None):
	return {
		"name": name,
		"change": change,
		"voucher_type": voucher_type,
		"voucher_no": name,
		"against_voucher_type": against[0] if against else None,
		"against_voucher_no": against[1] if against else None,
	}


class TestOpenReads(TestCase):
	@classmethod
	def setUpClass(cls):
		require_calendar_test_site()
		cls.enterClassContext(freeze_site_time(CLOCK, *_DELTA_CLOCKS, reconcile, item, connection_clock=True))
		cls.addClassCleanup(frappe.set_user, frappe.session.user)
		frappe.set_user("Administrator")
		cls.fx = OpenFixtures(f"_JPC2_{uuid4().hex[:10]}")
		cls.company = cls.fx.company
		frappe.db.commit()

	@classmethod
	def tearDownClass(cls):
		frappe.db.rollback()
		cls.fx.cleanup()
		frappe.db.commit()

	def setUp(self):
		metrics._reset_queue()
		snapshot.clear()
		self.clear_alert_windows()
		self.addCleanup(self.clean)
		self.fx.open_build()
		frappe.db.commit()
		for name in ("enqueue_delta", "enqueue_reconcile", "enqueue_rebuild_slice"):
			patcher = patch(f"jarvis.payment_calendar.open_index.jobs.{name}", return_value=True)
			patcher.start()
			self.addCleanup(patcher.stop)
		for patcher in (
			patch.object(frappe, "enqueue", return_value=object()),
			patch.object(reconcile, "RECONCILE_PAUSE_S", 0),
			patch.object(frappe, "log_error"),
		):
			patcher.start()
			self.addCleanup(patcher.stop)

	def clear_alert_windows(self):
		digest = read_log.company_digest_or(self.company)
		frappe.cache.delete(read_log._window_key("pcal2:isolation_not_rr", read_log.SITE_DIGEST))
		frappe.cache.delete(read_log._window_key("pcal2:reconcile_mismatch", digest))

	def clean(self):
		frappe.db.rollback()
		for doctype in (
			DOCTYPE_OPEN_DAY,
			DOCTYPE_OPEN_ITEM,
			DOCTYPE_OUTLIER,
			DOCTYPE_BOOK_MONTH,
			DOCTYPE_STATE,
		):
			frappe.db.delete(doctype, {"company": ("in", (self.company, self.fx._peer))})
		# Keep the fixture masters. Remove vouchers and their ledger rows between cases that commit.
		for doctype in _COMPANY_ROWS[: _COMPANY_ROWS.index("Employee")]:
			if frappe.db.exists("DocType", doctype):
				_delete_rows(doctype, {"company": self.company})
		prefix = keys.company_prefix(self.company)
		for key in frappe.cache.scan_iter(match=f"{prefix}:*"):
			frappe.cache.delete(key)
		self.clear_alert_windows()
		metrics._reset_queue()
		frappe.db.commit()

	def test_fixture_imports_resolve(self):
		self.assertIsInstance(self.fx, V2Fixtures)

	def figures(self):
		return open_reads.overview(open_reads.snapshot(self.company))[SIDE]

	def seed_dates(self):
		self.fx.apply_items(
			self.fx.open_item("overdue", due_date=TODAY - timedelta(days=1)),
			self.fx.open_item("today"),
			self.fx.open_item("later", due_date=date(2027, 1, 1)),
			self.fx.open_item("undated", due_date=None),
		)

	def test_cards_overdue_and_today(self):
		self.seed_dates()
		figures = self.figures()
		self.assertEqual((figures.overdue, figures.due_today), (D(100), D(100)))
		self.assertEqual(figures.buckets["this_month"].start, TODAY)
		self.assertEqual(figures.buckets["this_month"].end, date(2026, 12, 31))

	def test_midnight_due_today_boundary(self):
		self.fx.apply_items(self.fx.open_item("today"))
		midnight = CLOCK.replace(hour=0) + timedelta(days=1)
		for moment, expected in (
			(midnight - timedelta(microseconds=1), (D(0), D(100))),
			(midnight, (D(100), D(0))),
		):
			with self.subTest(moment=moment), freeze_site_time(moment):
				figures = self.figures()
				self.assertEqual((figures.overdue, figures.due_today), expected)

	def test_undated_not_in_cards(self):
		self.fx.apply_items(self.fx.open_item("undated", due_date=None))
		figures = self.figures()
		self.assertEqual((figures.overdue, figures.due_today), (D(0), D(0)))
		self.assertEqual(figures.buckets["no_due_date"].count, 1)

	def test_after_this_month_excludes_undated(self):
		self.seed_dates()
		self.assertEqual(self.figures().buckets["after_this_month"].count, 1)

	def test_updating_subtracted_everywhere(self):
		invoice = self.fx.invoice(terms=0, due_date=TODAY)
		self.fx.apply_delta()
		self.fx.payment_entry(invoice)
		snap = open_reads.snapshot(self.company)
		figures = open_reads.overview(snap)[SIDE]
		self.assertEqual(figures.updating_count, 1)
		self.assertEqual(figures.due_today, D(0))
		self.assertEqual(figures.buckets["this_month"].count, 0)
		self.assertEqual(open_reads.open_totals(snap, SIDE, "overdue_and_today", None).count, 0)
		self.assertEqual(open_reads.open_rows(snap, SIDE, "overdue_and_today", None, "asc", 25, None), [])
		for basis in ("due", "posting"):
			day = open_reads.open_by_day(snap, SIDE, basis, TODAY, TODAY + timedelta(days=1))[TODAY]
			self.assertEqual((day.amount, day.count, day.updating), (D(0), 0, 1))

	def test_updating_undated_item_is_subtracted(self):
		item = self.fx.open_item("undated-updating", due_date=None, open_company=D("37.25"))
		self.fx.apply_items(item)
		before = self.figures()
		self.assertEqual(before.buckets["no_due_date"].amount, D("37.25"))
		pending = updating.UpdatingSet(
			frozenset({(item["voucher_type"], item["voucher_no"])}), frozenset(), None, False
		)
		with patch.object(updating, "resolved", return_value=pending):
			after = self.figures()
		self.assertEqual(after.buckets["no_due_date"].amount, D(0))
		self.assertEqual(after.buckets["no_due_date"].count, 0)
		self.assertEqual(after.updating_count, before.updating_count + 1)

	def test_credit_note_folds_on_original(self):
		invoice = self.fx.invoice(terms=0)
		self.fx.apply_delta()
		note = self.fx.credit_note(invoice)
		current = state.get(self.company)
		snap = open_reads.OpenSnapshot(self.company, current, state.get_seen(self.company), TODAY)
		with patch.object(
			change_sources, "read_ple", return_value=change_sources.ChangePage(rows=[ple(note.name)])
		):
			result = updating.inline(snap, 100)
		self.assertIn((SI, invoice.name), result.vouchers)

	def test_paid_at_submit_adds_no_updating_row_month_refreshing(self):
		invoice = self.fx.paid_purchase_invoice()
		snap = open_reads.snapshot(self.company)
		figures = open_reads.overview(snap)["Payable"]
		self.assertIn((invoice.doctype, invoice.name), snap.updating.vouchers)
		self.assertIn(MONTH, snap.updating.months)
		self.assertEqual(figures.updating_count, 0)

	def test_breach_after_apply_still_updating_not_summed(self):
		row = self.fx.open_item("breach", kind="breach", open_company=D(0))
		self.fx.apply_items(row)
		snap = open_reads.snapshot(self.company)
		self.assertIn((SI, row["voucher_no"]), snap.updating.vouchers)
		figures = open_reads.overview(snap)[SIDE]
		self.assertEqual(figures.updating_count, 1)
		self.assertEqual(figures.buckets["this_month"].count, 0)

	def test_cancelled_invoice_not_in_overdue_between_deltas(self):
		invoice = self.fx.invoice(
			terms=0, posting_date=TODAY - timedelta(days=15), due_date=TODAY - timedelta(days=1)
		)
		self.fx.apply_delta()
		self.assertEqual(self.figures().overdue, D(100))
		invoice.cancel()
		self.assertEqual(self.figures().overdue, D(0))

	def test_repeatable_read_one_snapshot(self):
		self.check_forked_delta("REPEATABLE READ", expected_calls=1, expected_amount=D(100))

	def test_read_committed_session_stamp_retry(self):
		self.check_forked_delta("READ COMMITTED", expected_calls=2, expected_amount=D(75))
		with patch.object(snapshot, "stamp", side_effect=[(1, BUILD, i) for i in range(4)]):
			with self.assertRaises(TemporarilyUnavailable):
				snapshot.consistent(self.company, lambda: None)

	def check_forked_delta(self, isolation, *, expected_calls, expected_amount):
		invoice = self.fx.invoice(terms=0, due_date=TODAY)
		self.fx.apply_delta()
		calls = 0

		with reader(isolation) as conn:

			def read():
				nonlocal calls
				calls += 1
				snap = open_reads.snapshot(self.company, conn=conn)
				if calls == 1:
					with freeze_site_time(CLOCK + timedelta(minutes=1), *_DELTA_CLOCKS):
						self.fx.payment_entry(invoice)
						frappe.db.commit()
						self.fx.forked_delta()
				return open_reads.overview(snap)[SIDE].due_today

			self.assertEqual(snapshot.consistent(self.company, read, conn=conn), expected_amount)
		self.assertEqual(calls, expected_calls)

	def test_every_index_write_moves_the_stamp(self):
		self.fx.invoice(terms=0)
		with self.committed_stamps() as commits:
			self.fx.apply_delta()
		self.assert_stamps_moved(commits)
		self.assertTrue(frappe.db.exists(DOCTYPE_OPEN_ITEM, {"company": self.company}))

	def test_isolation_alert_once(self):
		select = snapshot.select
		probe = Mock(
			return_value=[frappe._dict(Variable_name="transaction_isolation", Value="READ-COMMITTED")]
		)

		def reader(query, *args, **kwargs):
			if query.startswith("SHOW SESSION VARIABLES"):
				return probe(query, *args, **kwargs)
			return select(query, *args, **kwargs)

		with patch.object(snapshot, "select", side_effect=reader):
			for _ in range(3):
				open_reads.snapshot(self.company)
				metrics.flush_alerts()
		probe.assert_called_once()
		frappe.log_error.assert_called_once()
		self.assertEqual(frappe.log_error.call_args.kwargs["title"], metrics.error_title("isolation_not_rr"))

	def test_isolation_probe_with_legacy_or_missing_variables(self):
		for variables, expected in (
			({"transaction_isolation": "REPEATABLE-READ"}, True),
			({"tx_isolation": "REPEATABLE-READ"}, True),
			({"tx_isolation": "REPEATABLE-READ", "transaction_isolation": "READ-COMMITTED"}, False),
			({}, False),
		):
			with self.subTest(variables=variables):
				snapshot.clear()
				rows = [frappe._dict(Variable_name=name, Value=value) for name, value in variables.items()]
				with (
					patch.object(snapshot, "select", return_value=rows),
					patch.object(metrics, "queue_alert"),
				):
					self.assertIs(snapshot.isolation_ok(), expected)

	def test_late_commit_below_high_water_in_slack_tail(self):
		# A second session owns the real uncommitted ledger rows while the updating job scans.
		new_change = CLOCK + timedelta(minutes=2)
		with freeze_site_time(new_change, item):
			newer = self.fx.invoice(terms=0)
		frappe.db.commit()
		with self.fx.uncommitted_invoice() as older:
			updating.resolve(self.company, BUILD)
			first = open_reads.snapshot(self.company)
			self.assertIn((SI, newer.name), first.updating.vouchers)
			self.assertNotIn((SI, older), first.updating.vouchers)
			self.assertEqual(first.updating.high_water[0], new_change)
		frappe.db.rollback()
		self.assertIn((SI, older), open_reads.snapshot(self.company).updating.vouchers)

	def test_unreconcile_invoice_is_updating(self):
		invoice = self.fx.invoice(terms=0)
		payment = self.fx.payment_entry(invoice)
		self.fx.apply_delta()
		self.fx.unreconcile_payment(payment)
		with patch.object(change_sources, "read_ple", return_value=change_sources.ChangePage()):
			self.assertIn((SI, invoice.name), open_reads.snapshot(self.company).updating.vouchers)

	def test_reconcile_chunk_moves_stamp(self):
		invoice = self.fx.invoice(terms=0)
		self.fx.apply_delta()
		self.fx.payment_entry(invoice)
		frappe.db.commit()
		with self.committed_stamps() as commits:
			outcome = reconcile.run_reconcile(self.company)
		self.assertEqual(outcome.status, "done")
		self.assertGreater(outcome.stats.changed, 0)
		self.assert_stamps_moved(commits)

	def test_full_open_day_rebuild_moves_stamp(self):
		self.fx.invoice(terms=0)
		self.fx.apply_delta()
		frappe.db.delete(DOCTYPE_OPEN_DAY, {"company": self.company})
		frappe.db.commit()
		with self.committed_stamps() as commits:
			outcome = reconcile.run_reconcile(self.company, full=True)
		self.assertEqual(outcome.status, "done")
		self.assertGreater(outcome.stats.day_missing, 0)
		self.assert_stamps_moved(commits)

	@contextmanager
	def committed_stamps(self):
		begin, commit = state.begin_write, frappe.db.commit
		stamps = []
		before = None

		def begin_write(lock):
			nonlocal before
			row = begin(lock)
			before = snapshot.stamp(self.company)
			return row

		def commit_write():
			if state.is_fenced(self.company):
				stamps.append((before, snapshot.stamp(self.company)))
			commit()

		with (
			patch.object(state, "begin_write", side_effect=begin_write),
			patch.object(frappe.db, "commit", side_effect=commit_write),
		):
			yield stamps

	def assert_stamps_moved(self, commits):
		self.assertTrue(commits)
		for before, after in commits:
			self.assertEqual(before[:2], after[:2])
			self.assertGreater(after[2], before[2])

	def test_reads_on_a_dedicated_connection(self):
		self.fx.invoice(terms=0)
		self.fx.apply_delta()
		with reader("REPEATABLE READ") as conn, patch.object(frappe.db, "sql", side_effect=AssertionError):
			snap = open_reads.snapshot(self.company, conn=conn)
			self.assertEqual(snapshot.stamp(self.company, conn=conn)[1], BUILD)
			self.assertEqual(open_reads.overview(snap)[SIDE].buckets["this_month"].amount, D(100))

	def test_empty_side_ready_zero_is_empty(self):
		self.fx.apply_items(self.fx.open_item("receivable"))
		frappe.db.set_value(DOCTYPE_STATE, self.company, {"lmin_payable": 1, "lmax_payable": 0})
		figures = open_reads.overview(open_reads.snapshot(self.company))["Payable"]
		self.assertTrue(figures.is_empty)
		self.assertEqual(figures.total.amount, D(0))
		self.assertEqual(figures.total.count, 0)

	def test_open_rows_keyset_order(self):
		self.seed_dates()
		self.fx.apply_items(self.fx.open_item("today"), self.fx.open_item("today", account="Second account"))
		snap = open_reads.snapshot(self.company)
		for order in ("asc", "desc"):
			with self.subTest(order=order):
				args = (snap, SIDE, "open_bucket", "this_month", order)
				rows = open_reads.open_rows(*args, 2, None)
				self.assertEqual(len(rows), 2)
				self.assertTrue(all(isinstance(row.open_company, Decimal) for row in rows))
				self.assertEqual(open_reads.open_rows(*args, 1, rows[0].position), rows[1:])
		self.assertEqual(
			open_reads.open_rows(snap, SIDE, "open_bucket", "no_due_date", "desc", 1, None)[0].due_date, None
		)

	def test_adjustments_on_undated(self):
		self.fx.apply_items(self.fx.open_item("adjustment", kind="adjustment", due_date=UNDATED))
		figures = self.figures()
		self.assertEqual(figures.adjustments.amount, D(100))
		self.assertEqual(figures.buckets["no_due_date"].count, 0)

	def test_company_and_build_in_every_where(self):
		other_build = BUILD + 1
		frappe.db.sql(
			f"UPDATE `{state.TABLE}` SET building_version = %s WHERE name = %s",
			(other_build, self.company),
		)
		# The writer grants its lock on a separate connection.
		frappe.db.commit()
		self.fx.apply_items(self.fx.open_item("current"))
		peer_day = TODAY - timedelta(days=1)
		self.fx.apply_items(
			self.fx.open_item("peer", build=other_build, posting_date=peer_day, due_date=peer_day),
			build=other_build,
		)
		for doctype in (DOCTYPE_OPEN_ITEM, DOCTYPE_OPEN_DAY):
			# Move the seed rows to the same build number under the peer company.
			frappe.db.set_value(
				doctype,
				{"company": self.company, "build_version": other_build},
				{
					"company": self.fx._peer,
					"build_version": BUILD,
				},
			)
		other_day = TODAY - timedelta(days=2)
		self.fx.apply_items(
			self.fx.open_item("other-build", build=other_build, posting_date=other_day, due_date=other_day),
			build=other_build,
		)
		snap = open_reads.snapshot(self.company)
		self.assertEqual(open_reads.overview(snap)[SIDE].total.count, 1)
		self.assertEqual(open_reads.open_totals(snap, SIDE, "overdue_and_today", None).count, 1)
		self.assertEqual(len(open_reads.open_rows(snap, SIDE, "overdue_and_today", None, "asc", 25, None)), 1)


class TestUpdating(TestCase):
	def setUp(self):
		self.company = f"_JPC2_{uuid4().hex[:8]}"
		self.current = state.IndexState(company=self.company, build_version=BUILD, ple_wm=CLOCK)
		self.seen = state.SeenSet()
		self.snap = open_reads.OpenSnapshot(self.company, self.current, self.seen, TODAY)
		self.redis = Mock()
		values = {}
		self.redis.make_key.side_effect = lambda key: f"B6-local|{key}".encode()
		self.redis.get.side_effect = values.get
		self.redis.set.side_effect = lambda key, value, **kw: values.update({key: value})
		self.stub(frappe, "cache", new=self.redis)
		self.stub(updating, "_other_vouchers", return_value=set())
		self.stub(updating, "_originals", return_value=set())
		self.stub(updating, "_months", return_value=set())
		self.count_rows = updating._count_rows
		self.count = self.stub(updating, "_count_rows", return_value=0)
		self.read = self.stub(change_sources, "read_ple", return_value=change_sources.ChangePage())
		self.stub(state, "get", return_value=self.current)
		self.stub(state, "get_seen", return_value=self.seen)
		self.stub(snapshot, "stamp", return_value=(1, BUILD, CLOCK))
		self.stub(snapshot, "isolation_ok", return_value=True)
		self.stub(updating, "_scan_in_transaction", side_effect=lambda read: read())
		self.stub(open_reads, "getdate", return_value=TODAY)
		self.alert = self.stub(metrics, "queue_alert")
		self.stub(metrics, "flush_alerts")
		self.enqueue = self.stub(jobs, "enqueue_updating", wraps=jobs.enqueue_updating)
		self.dispatch = self.stub(frappe, "enqueue", return_value=object())

	def stub(self, obj, name, **kwargs):
		patcher = patch.object(obj, name, **kwargs)
		self.addCleanup(patcher.stop)
		return patcher.start()

	def rows(self, *rows):
		last = (rows[-1]["change"], rows[-1]["name"]) if rows else None
		self.read.return_value = change_sources.ChangePage(rows=list(rows), last=last)
		self.count.return_value = len(rows)

	def resolve(self, *rows):
		self.rows(*rows)
		updating.resolve(self.company, BUILD)

	def test_updating_from_against_voucher(self):
		self.rows(ple("payment", voucher_type=PE, against=(SI, "invoice")))
		result = updating.inline(self.snap, 1)
		self.assertEqual(result.vouchers, {(PE, "payment"), (SI, "invoice")})

	def test_updating_cap_job_then_figures(self):
		with patch.object(constants, "UPDATING_READ_CAP", 2):
			self.count.return_value = 3
			pending = open_reads.snapshot(self.company)
			self.assertEqual(pending.open_state, "preparing")
			self.assertEqual(pending.job, f"pcal2:updating:{jobs.company_hash(self.company)}:{BUILD}")
			self.dispatch.assert_called_once_with(
				jobs.UPDATING_METHOD,
				queue="default",
				timeout=150,
				job_id=pending.job,
				deduplicate=True,
				enqueue_after_commit=False,
				company=self.company,
				build_version=BUILD,
			)
			self.enqueue.assert_called_once_with(self.company, BUILD)
			self.read.assert_not_called()
			old = [ple(name, change=CLOCK - timedelta(seconds=1)) for name in ("a", "b", "c")]
			for row in old:
				self.seen.add(row["name"], row["change"])
			high = ple("high", change=CLOCK + timedelta(hours=1))
			self.resolve(*old, high)
			self.rows(high)
			ready = open_reads.snapshot(self.company)
			self.assertEqual(ready.open_state, "ready")
			self.assertEqual(ready.updating.vouchers, {(SI, "high")})
			self.enqueue.assert_called_once()

	def test_failed_updating_scan_backs_off_before_another_enqueue(self):
		self.count.return_value = constants.UPDATING_READ_CAP + 1
		with (
			patch.object(updating, "_scan", side_effect=RuntimeError),
			patch.object(
				self.redis,
				"eval",
				side_effect=lambda script, count, counter, failure, *args: self.redis.set(
					failure, b"1", ex=args[1]
				),
			),
		):
			updating.resolve(self.company, BUILD)
		with self.assertRaises(TemporarilyUnavailable):
			open_reads.snapshot(self.company)
		self.dispatch.assert_not_called()
		self.assertEqual(self.alert.call_args.args[:2], ("compute_failed", self.company))

	def test_stored_u_survives_new_ple_wm_same_build(self):
		future = CLOCK + timedelta(hours=1)
		self.resolve(ple("future", change=future))
		self.rows()
		for minute in (1, 2, 3):
			self.current.ple_wm = CLOCK + timedelta(minutes=minute)
			self.assertEqual(open_reads.snapshot(self.company).updating.vouchers, {(SI, "future")})
		self.enqueue.assert_not_called()

	def test_stored_row_dropped_once_applied(self):
		self.resolve(ple("applied"))
		self.seen.add("applied", CLOCK)
		self.rows()
		self.assertEqual(open_reads.snapshot(self.company).updating.vouchers, set())

	def test_tail_after_high_water_unioned(self):
		self.resolve(ple("first"))
		self.rows(ple("payment", change=CLOCK + timedelta(seconds=1), voucher_type=PE, against=(SI, "paid")))
		self.assertEqual(
			open_reads.snapshot(self.company).updating.vouchers,
			{(SI, "first"), (PE, "payment"), (SI, "paid")},
		)

	def test_stored_rows_over_byte_cap_marker_preparing_no_job_loop(self):
		with (
			patch.object(constants, "UPDATING_READ_CAP", 0),
			patch.object(constants, "UPDATING_STORE_MAX_BYTES", 1),
		):
			self.rows(ple("large"))
			self.assertEqual(open_reads.snapshot(self.company).open_state, "preparing")
			updating.resolve(self.company, BUILD)
			for _ in range(4):
				self.assertEqual(open_reads.snapshot(self.company).open_state, "preparing")
		self.enqueue.assert_called_once()
		self.alert.assert_called_once()
		self.assertEqual(self.alert.call_args.args[0], "updating_cap")

	def test_tail_rows_deduplicated_with_stored_rows(self):
		self.resolve(ple("same"))
		result = open_reads.snapshot(self.company).updating
		self.assertEqual(result.vouchers, {(SI, "same")})
		updating.resolve(self.company, BUILD)
		self.assertEqual(len(json.loads(self.redis.set.call_args.args[1])["rows"]), 1)

	def test_too_large_marker_ignored_after_ple_wm_moves(self):
		with patch.object(constants, "UPDATING_STORE_MAX_BYTES", 1):
			self.resolve(ple("large"))
		self.assertIsInstance(open_reads.snapshot(self.company).updating, updating.TooLarge)
		self.enqueue.assert_not_called()
		self.current.ple_wm = CLOCK + timedelta(seconds=1)
		self.rows()
		self.assertEqual(open_reads.snapshot(self.company).open_state, "ready")
		self.enqueue.assert_not_called()

	def test_updating_key_changes_with_build_version(self):
		self.resolve(ple("old-build"))
		self.current.build_version += 1
		self.rows()
		self.assertEqual(open_reads.snapshot(self.company).updating.vouchers, set())
		self.redis.get.assert_called_with(keys.updating_key(self.company, BUILD + 1))
		self.assertNotEqual(
			keys.updating_key(self.company, BUILD), keys.updating_key(self.company, BUILD + 1)
		)

	def test_resolved_before_inline_no_row_fetch_over_cap(self):
		with patch.object(constants, "UPDATING_READ_CAP", 2):
			self.resolve(ple("cached"))
			self.rows()
			with patch.object(updating, "inline", wraps=updating.inline) as inline:
				open_reads.snapshot(self.company)
				inline.assert_not_called()
			self.read.reset_mock()
			self.count.side_effect = self.count_rows
			with (
				patch.object(updating, "_change_index", return_value=("creation", "creation")),
				patch.object(snapshot, "select", return_value=[frappe._dict(row_count=3)]) as sql,
			):
				self.assertEqual(open_reads.snapshot(self.company).open_state, "preparing")
			self.read.assert_not_called()
			self.assertTrue(sql.called)
			for call in sql.call_args_list:
				query, params = call.args
				self.assertIn("SELECT COUNT(*)", query)
				self.assertIn("LIMIT %s", query)
				self.assertEqual(params[0], self.company)
				self.assertEqual(params[2], 3)
