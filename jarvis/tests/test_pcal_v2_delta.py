"""R1a-AC100: the delta run of the open-item index (design 4.2, SC2, SC8, G-1, I-3; plan T10).

Real, submitted ERPNext vouchers (C5 `V2Fixtures`); the index is seeded empty, then the delta builds it. The
delta takes the writer lock on a connection of its own, so the rows of these tests are committed. They carry the
`_JPC2_` prefix, and the class deletes them in `tearDownClass`. No test starts a worker: `frappe.enqueue` is
replaced by a recorder. Each test uses its own parties, because the reconcile of a cancelled voucher compares a
whole party.

Run: bench --site test_jarvis run-tests --module jarvis.tests.test_pcal_v2_delta
"""

import json
import os
import traceback
from datetime import timedelta
from decimal import Decimal
from unittest import TestCase
from unittest.mock import MagicMock, patch
from uuid import uuid4

import frappe
from frappe.utils import get_datetime, now_datetime

from jarvis.payment_calendar.open_index import (
	book_month,
	build_summary,
	change_sources,
	delta,
	jobs,
	metrics,
	open_selector,
	rebuild,
	reconcile,
	state,
	voucher_build,
	writer,
)
from jarvis.payment_calendar.open_index import lock as lock_mod
from jarvis.payment_calendar.open_index.constants import (
	DEADLOCK_RETRIES,
	DOCTYPE_BOOK_MONTH,
	DOCTYPE_CANDIDATE,
	DOCTYPE_OPEN_DAY,
	DOCTYPE_OPEN_ITEM,
	DOCTYPE_OUTLIER,
	DOCTYPE_STATE,
	OVERLAP,
)
from jarvis.payment_calendar.open_index.lock import WriterBusy, writer_lock
from jarvis.payment_calendar.v2 import switches
from jarvis.tests import payment_calendar_acceptance_support as acceptance
from jarvis.tests.payment_calendar_fixtures import require_calendar_test_site
from jarvis.tests.pcal_v2_fixtures import V2Fixtures
from jarvis.tests.pcal_v2_jobs_in_test import JobsInTest

D = Decimal
BUILD = 7_200_000_000_000_001
BUILDING = 7_200_000_000_000_002
ITEM = f"tab{DOCTYPE_OPEN_ITEM}"
DAY = f"tab{DOCTYPE_OPEN_DAY}"
OUTLIER = f"tab{DOCTYPE_OUTLIER}"
STATE = f"tab{DOCTYPE_STATE}"
BOOK = f"tab{DOCTYPE_BOOK_MONTH}"
CANDIDATE = f"tab{DOCTYPE_CANDIDATE}"
PLE = "Payment Ledger Entry"
SI, PI = "Sales Invoice", "Purchase Invoice"
SOURCES = ("ple", "invoice", "unreconcile", "ral")


def _wipe(company: str) -> None:
	frappe.db.rollback()
	for table in (ITEM, DAY, OUTLIER, BOOK, CANDIDATE):
		frappe.db.sql(f"DELETE FROM `{table}` WHERE company = %s", (company,))  # nosemgrep
	frappe.db.sql(f"DELETE FROM `{STATE}` WHERE name = %s", (company,))  # nosemgrep
	frappe.db.commit()


def _fresh() -> None:
	"""Commit the fixtures, then start a new snapshot: the run committed on this connection or elsewhere."""
	frappe.db.commit()
	frappe.db.rollback()


def _state(company: str) -> state.IndexState | None:
	_fresh()
	return state.get(company)


class DeltaBase(JobsInTest, TestCase):
	"""One committed fixture company per class; every test starts from an empty current build."""

	fx: V2Fixtures

	@classmethod
	def setUpClass(cls) -> None:
		require_calendar_test_site()
		super().setUpClass()
		frappe.set_user("Administrator")
		cls.fx = V2Fixtures(f"_JPC2_dl{uuid4().hex[:8]}")
		cls.company = cls.fx.company
		frappe.db.commit()

	@classmethod
	def tearDownClass(cls) -> None:
		frappe.db.rollback()
		_wipe(cls.company)
		cls.fx.cleanup()
		frappe.db.commit()
		super().tearDownClass()

	def setUp(self) -> None:
		super().setUp()
		frappe.set_user("Administrator")
		self.enqueue = MagicMock(return_value="job")
		self.queue_alert = MagicMock()
		for patcher in (
			patch.object(frappe, "enqueue", self.enqueue),
			patch.object(lock_mod, "LOCK_TIMEOUT_S", 0),
			patch.object(metrics, "queue_alert", self.queue_alert),
			patch.object(metrics, "flush_alerts"),
		):
			patcher.start()
			self.addCleanup(patcher.stop)
		_wipe(self.company)
		self.age_ledger()
		state.create(self.company)
		self.stamp = now_datetime()
		self.set_state(
			build_version=BUILD,
			window_set=1,
			lmin_receivable=0,
			lmax_receivable=90,
			lmin_payable=0,
			lmax_payable=90,
			index_rows=0,
			**{f"{source}_wm": self.stamp for source in SOURCES},
		)
		self.addCleanup(self._clean)

	def _clean(self) -> None:
		frappe.db.rollback()
		_wipe(self.company)

	# -- helpers ---------------------------------------------------------------------------------

	def age_ledger(self, hours: int = 10) -> None:
		"""Put every ledger and unreconcile row of the company in the past, outside the overlap."""
		then = now_datetime() - timedelta(hours=hours)
		frappe.db.sql(
			f"UPDATE `tab{PLE}` SET creation = %s, modified = %s WHERE company = %s",
			(then, then, self.company),
		)
		frappe.db.sql(
			"UPDATE `tabUnreconcile Payment` SET creation = %s, modified = %s WHERE company = %s",
			(then, then, self.company),
		)
		frappe.db.commit()

	def set_state(self, **fields) -> None:
		fields = {
			k: json.dumps(v, default=str) if isinstance(v, dict | list) else v for k, v in fields.items()
		}
		assignments = ", ".join(f"`{field}` = %s" for field in fields)
		frappe.db.sql(
			f"UPDATE `{STATE}` SET {assignments} WHERE name = %s", (*fields.values(), self.company)
		)  # nosemgrep
		frappe.db.commit()

	def state(self) -> state.IndexState:
		return _state(self.company)

	def party(self, side="Receivable") -> str:
		doctype = "Customer" if side == "Receivable" else "Supplier"
		return self.fx._make_party(doctype, f"D{uuid4().hex[:8]}")

	def invoice(self, party=None, side="Receivable", **fields):
		field = "customer" if side == "Receivable" else "supplier"
		return self.fx.invoice(side=side, **{field: party or self.party(side)}, **fields)

	def pay(self, invoice, amount: D):
		term = invoice.payment_schedule[0].payment_term
		return self.fx.payment_entry(invoice, amount=amount, term=term)

	def run_delta(self, **kwargs) -> delta.DeltaOutcome:
		_fresh()
		if kwargs.get("target") is not None:
			return delta.run_delta(self.company, **kwargs)
		return frappe.get_attr(jobs.METHODS["delta"])(self.company, **kwargs)

	def item_rows(self, voucher_no: str, build_version: int = BUILD) -> list:
		_fresh()
		return list(
			frappe.db.sql(
				f"SELECT kind, CAST(open_company AS CHAR) FROM `{ITEM}` WHERE company = %s AND build_version = %s "
				"AND voucher_no = %s ORDER BY name",
				(self.company, build_version, voucher_no),
			)
		)

	def count(self, table: str, build_version: int | None = None) -> int:
		_fresh()
		sql, values = f"SELECT COUNT(*) FROM `{table}` WHERE company = %s", [self.company]  # nosemgrep
		if build_version is not None:
			sql += " AND build_version = %s"
			values.append(build_version)
		return frappe.db.sql(sql, values)[0][0]

	def enqueued(self, name: str) -> list:
		return [call for call in self.enqueue.call_args_list if call.args[0].endswith(name)]

	def assertIndexed(self, *docs, build_version: int = BUILD) -> None:
		"""The index rows of the vouchers (and what they pull in) equal a fresh build of them."""
		_fresh()
		row = state.get(self.company)
		building = build_version == row.building_version
		window = {
			side: bounds
			for side, bounds in voucher_build.window_of(row, building=building).items()
			if side not in rebuild.empty_sides(row, building=building)
		}
		closure = voucher_build.closure(self.company, build_version, [(d.doctype, d.name) for d in docs])
		result = voucher_build.build(self.company, build_version, closure.batch, window)
		expected = {item["name"]: item["row_hash"] for item in result.items}
		got = {}
		for voucher_type, voucher_no in closure.batch:
			for name, row_hash in frappe.db.sql(
				f"SELECT name, row_hash FROM `{ITEM}` WHERE company = %s AND build_version = %s "
				"AND voucher_type = %s AND voucher_no = %s",
				(self.company, build_version, voucher_type, voucher_no),
			):
				got[name] = row_hash
		self.assertEqual(got, expected)

	def building_state(self, **extra) -> None:
		"""A rebuild in flight: a building build with its window set and a replay start."""
		start = {source: self.stamp.isoformat() for source in SOURCES}
		fields = {
			"building_version": BUILDING,
			"building_window_set": 1,
			"building_lmin_receivable": 0,
			"building_lmax_receivable": 90,
			"building_lmin_payable": 0,
			"building_lmax_payable": 90,
			"rebuild_start": start,
			"rebuild_checkpoint": {"phase": "replay"},
			"rebuild_reason": "threshold",
		}
		self.set_state(**{**fields, **extra})


class TestInertAndQuiet(DeltaBase):
	def test_fixture_imports_resolve(self) -> None:
		self.assertTrue(frappe.db.exists("Company", self.company))
		for name in ("run_delta", "DeltaOutcome"):
			self.assertTrue(hasattr(delta, name), name)
		self.assertTrue(callable(change_sources.read_ple) and callable(reconcile.reconcile_parties))

	def test_inert_without_state(self) -> None:
		_wipe(self.company)
		outcome = self.run_delta()
		self.assertEqual(outcome.status, "no_index")
		self.assertIsNone(self.state())  # a delta never creates state
		self.assertEqual(self.count(BOOK), 0)

	def test_no_build_and_no_building_is_no_index(self) -> None:
		self.set_state(build_version=0)
		self.assertEqual(self.run_delta().status, "no_index")
		self.assertEqual(self.state().build_version, 0)

	def test_no_new_rows_zero_vouchers(self) -> None:
		before = self.state()
		outcome = self.run_delta()
		after = self.state()
		self.assertEqual((outcome.status, outcome.vouchers), ("done", 0))
		self.assertEqual(self.count(ITEM), 0)
		self.assertEqual(self.count(BOOK), 0)
		self.assertGreaterEqual(after.ple_wm, before.ple_wm)  # an empty read never moves a watermark back
		self.assertIsNotNone(after.last_delta_at)
		self.assertEqual(after.last_delta_outcome, "done")
		self.assertIsNone(after.ple_cursor)

	def test_first_fill_without_current_build_changes_nothing(self) -> None:
		"""BN-16: no current build, a first fill in flight: no write, no Book Month, `last_delta_at` stays NULL."""
		self.set_state(build_version=0)
		self.building_state()
		self.invoice()
		before = self.state()
		outcome = self.run_delta()
		after = self.state()
		self.assertEqual(outcome.status, "done")
		self.assertIsNone(after.last_delta_at)
		self.assertEqual(after.ple_wm, before.ple_wm)
		self.assertEqual(self.count(BOOK), 0)
		self.assertEqual(self.count(ITEM), 0)

	def test_timezone_change_starts_rebuild(self) -> None:
		with patch.object(state, "system_timezone", return_value="Asia/Tokyo"):
			outcome = self.run_delta()
		row = self.state()
		self.assertEqual(outcome.status, "rebuild_started")
		self.assertEqual(row.rebuild_reason, "timezone")
		self.assertTrue(row.building_version)
		self.assertEqual(len(self.enqueued(".job_entries.job_rebuild_slice")), 1)


class TestChangeSources(DeltaBase):
	def test_submit_si_appears(self) -> None:
		invoice = self.invoice(amount=D("100"), terms=2)
		outcome = self.run_delta()
		self.assertEqual(outcome.status, "done")
		self.assertEqual(sum(D(open_) for _, open_ in self.item_rows(invoice.name)), D("100"))
		self.assertIndexed(invoice)
		row = self.state()
		self.assertGreater(row.ple_wm, self.stamp)
		self.assertGreater(row.invoice_wm, self.stamp)
		self.assertEqual(row.last_delta_outcome, "done")

	def test_cancel_si_removed(self) -> None:
		invoice = self.invoice()
		self.run_delta()
		self.assertTrue(self.item_rows(invoice.name))
		invoice.reload().cancel()
		self.run_delta()
		self.assertEqual(self.item_rows(invoice.name), [])

	def test_immutable_ledger_cancel_removed(self) -> None:
		with self.fx.immutable_ledger(True):
			invoice = self.invoice()
			self.run_delta()
			self.assertTrue(self.item_rows(invoice.name))
			invoice.reload().cancel()
			self.run_delta()
		self.assertEqual(self.item_rows(invoice.name), [])

	def test_cancel_unlink_reconciles_party(self) -> None:
		"""Source 3: a cancelled voucher reconciles its party, inside the slice, in the current build."""
		party = self.party()
		invoice = self.invoice(party)
		payment = self.pay(invoice, D("25"))
		self.run_delta()
		self.assertIndexed(invoice, payment)
		self.fx.cancel_with_payment_unlink(invoice)
		with patch.object(reconcile, "reconcile_parties", wraps=reconcile.reconcile_parties) as spy:
			self.run_delta()
		spy.assert_called_once()
		lock, company, parties, build_version = spy.call_args.args
		self.assertEqual((company, build_version), (self.company, BUILD))
		self.assertIn(("Customer", party), set(parties))
		self.assertEqual(self.item_rows(invoice.name), [])
		self.assertIndexed(payment)  # the payment is open again

	def test_unreconcile_reflected(self) -> None:
		party = self.party()
		invoice = self.invoice(party)
		payment = self.pay(invoice, D("25"))
		self.run_delta()
		self.assertEqual(sum(D(open_) for _, open_ in self.item_rows(invoice.name)), D("75"))
		self.fx.unreconcile_payment(payment)
		self.run_delta()
		self.assertEqual(sum(D(open_) for _, open_ in self.item_rows(invoice.name)), D("100"))
		self.assertIndexed(invoice, payment)

	def test_payment_reconciliation_reflected(self) -> None:
		payment = self.fx.payment_entry(side="Receivable", amount=D("30"))  # unallocated, default customer
		invoice = self.invoice(self.fx.customer)
		self.run_delta()
		reconciliation = frappe.get_doc(
			{
				"doctype": "Payment Reconciliation",
				"company": self.company,
				"party_type": "Customer",
				"party": self.fx.customer,
				"receivable_payable_account": self.fx.receivable,
			}
		)
		reconciliation.get_unreconciled_entries()
		reconciliation.allocate_entries(
			{
				"invoices": [
					row.as_dict() for row in reconciliation.invoices if row.invoice_number == invoice.name
				],
				"payments": [
					row.as_dict() for row in reconciliation.payments if row.reference_name == payment.name
				],
			}
		)
		reconciliation.reconcile()
		self.run_delta()
		self.assertEqual(sum(D(open_) for _, open_ in self.item_rows(invoice.name)), D("70"))
		self.assertIndexed(invoice, payment)

	def test_ral_reflected(self) -> None:
		"""Source 6: a Repost Accounting Ledger names its vouchers; ral_wm moves."""
		invoice = self.invoice()
		self.age_ledger()  # the ledger rows are old: only the repost hint can name the invoice
		page = change_sources.ChangePage(
			rows=[{"name": "RAL-1", "change": self.stamp + timedelta(seconds=5)}],
			keys={(SI, invoice.name)},
			last=(self.stamp + timedelta(seconds=5), "RAL-1"),
			max_change=self.stamp + timedelta(seconds=5),
		)
		with patch.object(change_sources, "read_ral", return_value=page):
			self.run_delta()
		self.assertTrue(self.item_rows(invoice.name))
		self.assertGreater(self.state().ral_wm, self.stamp)

	def test_is_paid_pi_no_open_row(self) -> None:
		invoice = self.fx.paid_purchase_invoice()
		self.run_delta()
		self.assertEqual(self.item_rows(invoice.name), [])

	def test_late_commit_inside_overlap_is_read(self) -> None:
		"""A row older than the watermark but inside the overlap is read (4.2: wm less overlap)."""
		invoice = self.invoice()
		then = self.stamp - timedelta(hours=2)
		frappe.db.sql(
			f"UPDATE `tab{PLE}` SET creation = %s, modified = %s WHERE company = %s",
			(then, then, self.company),
		)
		self.run_delta()
		self.assertTrue(self.item_rows(invoice.name))

	def test_row_older_than_overlap_is_not_read(self) -> None:
		invoice = self.invoice()
		then = self.stamp - OVERLAP - timedelta(hours=1)
		frappe.db.sql(
			f"UPDATE `tab{PLE}` SET creation = %s, modified = %s WHERE company = %s",
			(then, then, self.company),
		)
		self.run_delta()
		self.assertEqual(self.item_rows(invoice.name), [])


class TestSeenSet(DeltaBase):
	def seen_with(self, invoice, *, drop: bool = False) -> None:
		seen = state.SeenSet.dropped_set() if drop else state.SeenSet()
		if not drop:
			_fresh()
			for name, change in frappe.db.sql(
				f"SELECT name, creation FROM `tab{PLE}` WHERE company = %s AND voucher_no = %s",
				(self.company, invoice.name),
			):
				seen.add(name, change)
		self.set_state(seen_set=None if drop else seen.encode())

	def test_seen_rows_are_not_worked_again(self) -> None:
		invoice = self.invoice()
		self.seen_with(invoice)
		self.run_delta()
		self.assertEqual(self.item_rows(invoice.name), [])

	def test_dropped_seen_set_rereads_overlap(self) -> None:
		invoice = self.invoice()
		self.seen_with(invoice, drop=True)
		self.run_delta()
		self.assertTrue(self.item_rows(invoice.name))

	def test_applied_rows_are_remembered(self) -> None:
		invoice = self.invoice()
		self.run_delta()
		seen = state.get_seen(self.company)
		_fresh()
		rows = frappe.db.sql(
			f"SELECT name, creation FROM `tab{PLE}` WHERE company = %s AND voucher_no = %s",
			(self.company, invoice.name),
		)
		self.assertTrue(rows)
		for name, change in rows:
			self.assertTrue(seen.contains(name, change))


class TestThreshold(DeltaBase):
	def test_threshold_starts_rebuild(self) -> None:
		for _ in range(2):
			self.invoice()
		with patch.object(delta, "REBUILD_VOUCHERS", 1):
			outcome = self.run_delta()
		row = self.state()
		self.assertEqual(outcome.status, "rebuild_started")
		self.assertEqual(row.rebuild_reason, "threshold")
		self.assertTrue(row.building_version)
		self.assertEqual(len(self.enqueued(".job_entries.job_rebuild_slice")), 1)
		self.assertEqual(self.count(ITEM), 0)  # the run stops: the rebuild reads everything

	def test_count_at_the_threshold_does_not_rebuild(self) -> None:
		for _ in range(2):
			self.invoice()
		with patch.object(delta, "REBUILD_VOUCHERS", 2):
			outcome = self.run_delta()
		self.assertEqual(outcome.status, "done")
		self.assertEqual(self.state().building_version, 0)

	def test_flip_then_delta_does_not_retrigger_threshold(self) -> None:
		"""BN-38: the count starts after the watermark; rows only inside the overlap are read, never counted."""
		invoices = [self.invoice() for _ in range(2)]
		self.set_state(
			**{f"{source}_wm": now_datetime() for source in SOURCES}
		)  # the rows are now behind the watermark
		with patch.object(delta, "REBUILD_VOUCHERS", 1):
			outcome = (
				self.run_delta()
			)  # 2 vouchers inside the overlap: over a limit of 1 if they were counted
		self.assertEqual(outcome.status, "done")
		self.assertEqual(self.state().building_version, 0)
		self.assertEqual(self.enqueued(".job_entries.job_rebuild_slice"), [])
		for invoice in invoices:
			self.assertTrue(self.item_rows(invoice.name))  # the overlap rows are still applied

	def test_share_of_a_big_index_starts_rebuild(self) -> None:
		for _ in range(2):
			self.invoice()
		self.set_state(index_rows=100)
		with (
			patch.object(delta, "REBUILD_SHARE_MIN_ROWS", 100),
			patch.object(delta, "REBUILD_SHARE", D("0.01")),
		):
			outcome = self.run_delta()  # 2 vouchers > 1 % of 100 rows
		self.assertEqual(outcome.status, "rebuild_started")

	def test_no_threshold_while_building(self) -> None:
		self.building_state()
		self.invoice()
		invoice = self.invoice()  # two vouchers: over a threshold of 1
		with patch.object(delta, "REBUILD_VOUCHERS", 1):
			outcome = self.run_delta()
		self.assertEqual(outcome.status, "done")
		self.assertEqual(self.state().building_version, BUILDING)  # still the same rebuild
		self.assertTrue(self.item_rows(invoice.name))  # the current build is kept fresh
		self.assertEqual(self.item_rows(invoice.name, BUILDING), [])  # the rebuild is not written by this run


class TestSlices(DeltaBase):
	def test_slice_commits_watermark_and_continues(self) -> None:
		invoices = [self.invoice() for _ in range(3)]
		seen_wm = []
		with patch.object(delta, "PAGE_LIMIT", 1), patch.object(delta, "DELTA_SLICE_S", 0):
			for _ in range(30):
				outcome = self.run_delta()
				row = self.state()
				seen_wm.append(row.ple_wm)
				if outcome.status == "done":
					break
				self.assertEqual(outcome.status, "continue")
				self.assertIsNotNone(row.ple_cursor)  # a sliced run keeps its cursor
		self.assertEqual(outcome.status, "done")
		self.assertIsNone(self.state().ple_cursor)
		self.assertIsNone(self.state().invoice_cursor)
		self.assertGreater(len(seen_wm), 1)
		self.assertEqual(seen_wm, sorted(seen_wm))  # a watermark never moves back
		self.assertGreater(seen_wm[0], self.stamp)  # the first slice already committed one
		for invoice in invoices:
			self.assertTrue(self.item_rows(invoice.name))
		self.assertGreaterEqual(len(self.enqueued(".job_entries.job_delta")), 1)  # a continuation was queued

	def test_over_budget_twice_alerts(self) -> None:
		for _ in range(4):
			self.invoice()
		with patch.object(delta, "PAGE_LIMIT", 1), patch.object(delta, "DELTA_SLICE_S", 0):
			for _ in range(3):
				self.run_delta()
		kinds = [call.args[0] for call in self.queue_alert.call_args_list]
		self.assertIn("delta_over_budget", kinds)

	def test_one_continuation_does_not_alert(self) -> None:
		for _ in range(2):
			self.invoice()
		with patch.object(delta, "PAGE_LIMIT", 1), patch.object(delta, "DELTA_SLICE_S", 0):
			self.run_delta()
		self.assertNotIn("delta_over_budget", [call.args[0] for call in self.queue_alert.call_args_list])

	def test_overflow_vouchers_are_carried_not_lost(self) -> None:
		invoices = [self.invoice() for _ in range(3)]
		with patch.object(voucher_build, "VOUCHERS_PER_TXN", 1), patch.object(delta, "DELTA_SLICE_S", 0):
			for _ in range(30):
				if self.run_delta().status == "done":
					break
		for invoice in invoices:
			self.assertTrue(self.item_rows(invoice.name))

	def test_crash_before_commit_leaves_watermark(self) -> None:
		invoice = self.invoice()
		before = self.state()
		real = book_month.bump

		def bump_then_crash(*args, **kwargs):
			real(*args, **kwargs)
			raise RuntimeError("crash before the commit")

		with patch.object(book_month, "bump", side_effect=bump_then_crash), self.assertRaises(RuntimeError):
			self.run_delta()
		after = self.state()
		self.assertEqual(after.ple_wm, before.ple_wm)
		self.assertEqual(after.invoice_wm, before.invoice_wm)
		self.assertEqual(self.item_rows(invoice.name), [])
		self.assertEqual(self.count(BOOK), 0)


class TestConflictRetry(DeltaBase):
	"""BN-35: a deadlock in `apply` rolls the slice back; the run does the whole slice again."""

	def conflict_once(self):
		real = writer.apply
		calls = []

		def apply(*args, **kwargs):
			calls.append(1)
			if len(calls) == 1:
				frappe.db.rollback()  # what the real `apply` does before it raises
				raise writer.WriteConflict("deadlock")
			return real(*args, **kwargs)

		return patch.object(writer, "apply", side_effect=apply), calls

	def test_slice_retries_after_a_conflict(self) -> None:
		invoice = self.invoice()
		patcher, calls = self.conflict_once()
		with patcher, patch.object(writer.time, "sleep") as sleep:
			outcome = self.run_delta()
		self.assertEqual(outcome.status, "done")
		self.assertEqual(len(calls), 2)
		sleep.assert_called_once_with(writer._BACKOFF_S)
		self.assertTrue(self.item_rows(invoice.name))
		self.assertGreater(self.state().ple_wm, self.stamp)

	def test_retry_reconciles_the_cancelled_party_again(self) -> None:
		"""The seen-parties set of the run is restored: the retry does not skip the party."""
		party = self.party()
		invoice = self.invoice(party)
		payment = self.pay(invoice, D("25"))
		self.run_delta()
		self.fx.cancel_with_payment_unlink(invoice)
		patcher, _calls = self.conflict_once()
		with (
			patcher,
			patch.object(writer.time, "sleep"),
			patch.object(reconcile, "reconcile_parties", wraps=reconcile.reconcile_parties) as spy,
		):
			self.run_delta()
		self.assertEqual(spy.call_count, 2)
		self.assertEqual(self.item_rows(invoice.name), [])
		self.assertIndexed(payment)

	def test_conflict_every_time_gives_up(self) -> None:
		self.invoice()
		with (
			patch.object(writer, "apply", side_effect=writer.WriteConflict("deadlock")) as apply,
			patch.object(writer.time, "sleep"),
			self.assertRaises(writer.WriteConflict),
		):
			self.run_delta()
		self.assertEqual(apply.call_count, DEADLOCK_RETRIES + 1)
		self.assertEqual(self.state().ple_wm, self.stamp)


class TestBookMonth(DeltaBase):
	def test_book_month_bumped_with_watermark(self) -> None:
		invoice = self.invoice(terms=2, posting_date=self.fx.today.replace(day=1))
		self.run_delta()
		months = book_month.months_of(self.company, [(SI, invoice.name)])
		_fresh()
		rows = dict(
			frappe.db.sql(f"SELECT month, generation FROM `{BOOK}` WHERE company = %s", (self.company,))
		)
		self.assertEqual(set(rows), months)
		self.assertTrue(all(generation == 1 for generation in rows.values()))
		stamps = frappe.db.sql(
			f"SELECT DISTINCT invoice_wm FROM `{BOOK}` WHERE company = %s", (self.company,)
		)
		self.assertEqual([row[0] for row in stamps], [self.state().invoice_wm])

	def test_payment_only_does_not_bump(self) -> None:
		invoice = self.invoice()
		self.run_delta()
		before = self.count(BOOK)
		generations = frappe.db.sql(
			f"SELECT SUM(generation) FROM `{BOOK}` WHERE company = %s", (self.company,)
		)[0][0]
		self.pay(invoice, D("25"))
		self.run_delta()
		_fresh()
		after = frappe.db.sql(f"SELECT SUM(generation) FROM `{BOOK}` WHERE company = %s", (self.company,))[0][
			0
		]
		self.assertEqual((self.count(BOOK), after), (before, generations))


class TestLock(DeltaBase):
	def test_busy_requeues_once(self) -> None:
		with patch.object(delta, "writer_lock", side_effect=WriterBusy("held")):
			first = self.run_delta()
			second = self.run_delta(requeued=True)
		self.assertEqual((first.status, second.status), ("busy", "busy"))
		calls = self.enqueued(".job_entries.job_delta")
		self.assertEqual(len(calls), 1)
		self.assertTrue(calls[0].kwargs["requeued"])

	def test_busy_across_processes(self) -> None:
		frappe.db.commit()

		def other_process():
			with patch.object(frappe, "enqueue", MagicMock()), patch.object(lock_mod, "LOCK_TIMEOUT_S", 0):
				return {"status": delta.run_delta(self.company).status}

		with writer_lock(self.company):
			result, _ = acceptance.run_isolated(other_process, reopen=True)
		self.assertEqual(result["status"], "busy")

	def test_target_mode_never_enqueues_delta(self) -> None:
		self.building_state()
		for _ in range(3):
			self.invoice()
		with patch.object(delta, "PAGE_LIMIT", 1), patch.object(delta, "DELTA_SLICE_S", 0):
			over_budget = self.run_delta(target=BUILDING)
		with patch.object(delta, "writer_lock", side_effect=WriterBusy("held")):
			busy = self.run_delta(target=BUILDING)
		self.assertEqual((over_budget.status, busy.status), ("continue", "busy"))
		self.enqueue.assert_not_called()

	def test_lock_param_no_new_grant(self) -> None:
		self.building_state()
		invoice = self.invoice()
		frappe.db.commit()
		with (
			writer_lock(self.company) as held,
			patch.object(delta, "writer_lock", side_effect=AssertionError("a second grant")),
		):
			outcome = delta.run_delta(self.company, target=BUILDING, lock=held)
			held.assert_held()  # not released
		self.assertEqual(outcome.status, "done")
		self.assertTrue(self.item_rows(invoice.name, BUILDING))

	def test_purge_during_delta_no_resurrection(self) -> None:
		"""A purge between two slices: the next slice stops; no Index State or Book Month row comes back."""
		for _ in range(2):
			self.invoice()
		with patch.object(delta, "PAGE_LIMIT", 1), patch.object(delta, "DELTA_SLICE_S", 0):
			self.assertEqual(self.run_delta().status, "continue")
			frappe.db.commit()
			company = self.company

			def purge():
				for table in (BOOK, ITEM, DAY, OUTLIER):
					frappe.db.sql(f"DELETE FROM `{table}` WHERE company = %s", (company,))  # nosemgrep
				frappe.db.sql(f"DELETE FROM `{STATE}` WHERE name = %s", (company,))  # nosemgrep
				frappe.db.commit()
				return {}

			acceptance.run_isolated(purge, reopen=True)
			outcome = self.run_delta()
		self.assertEqual(outcome.status, "no_index")
		self.assertIsNone(self.state())
		self.assertEqual(self.count(BOOK), 0)
		self.assertEqual(self.count(ITEM), 0)

	def test_parallel_runs_one_writer(self) -> None:
		"""Two deltas at once: one at a time, no deadlock, and the index equals a fresh build."""
		invoices = [self.invoice() for _ in range(3)]
		frappe.db.commit()
		company = self.company

		def run():
			with patch.object(frappe, "enqueue", MagicMock()), patch.object(lock_mod, "LOCK_TIMEOUT_S", 30):
				return {"status": delta.run_delta(company).status}

		children = [_spawn(run) for _ in range(2)]
		results = [_join(*child) for child in children]
		self.assertEqual({result["status"] for result in results} <= {"done", "busy"}, True)
		self.assertIn("done", {result["status"] for result in results})
		self.assertIndexed(*invoices)
		for invoice in invoices:
			self.assertEqual(len(self.item_rows(invoice.name)), 2)  # two terms, written once


class TestReplay(DeltaBase):
	def test_replay_leaves_current_watermarks(self) -> None:
		self.building_state()
		invoice = self.invoice()
		before = self.state()
		outcome = self.run_delta(target=BUILDING)
		after = self.state()
		self.assertEqual(outcome.status, "done")
		self.assertTrue(self.item_rows(invoice.name, BUILDING))
		self.assertEqual(self.item_rows(invoice.name, BUILD), [])  # the current build is not touched
		for column in (
			"ple_wm",
			"invoice_wm",
			"unreconcile_wm",
			"ral_wm",
			"ple_cursor",
			"invoice_cursor",
			"last_delta_at",
			"last_delta_outcome",
			"build_version",
		):
			self.assertEqual(getattr(after, column), getattr(before, column), column)
		self.assertEqual(state.get_seen(self.company).encode(), state.SeenSet.dropped_set().encode())
		self.assertEqual(self.count(BOOK), 0)  # the replay never writes Book Month
		replay = after.rebuild_checkpoint["replay"]
		self.assertEqual(set(replay["reached"]), set(SOURCES))
		self.assertGreater(get_datetime(replay["reached"]["ple"]), self.stamp)

	def test_replay_starts_from_rebuild_start_less_overlap(self) -> None:
		self.building_state()
		invoice = self.invoice()
		then = self.stamp - timedelta(hours=2)  # inside the overlap of the rebuild start
		frappe.db.sql(
			f"UPDATE `tab{PLE}` SET creation = %s, modified = %s WHERE company = %s",
			(then, then, self.company),
		)
		self.run_delta(target=BUILDING)
		self.assertTrue(self.item_rows(invoice.name, BUILDING))

	def test_replay_ignores_the_delta_seen_set(self) -> None:
		self.building_state()
		invoice = self.invoice()
		seen = state.SeenSet()
		_fresh()
		for name, change in frappe.db.sql(
			f"SELECT name, creation FROM `tab{PLE}` WHERE company = %s AND voucher_no = %s",
			(self.company, invoice.name),
		):
			seen.add(name, change)
		self.set_state(seen_set=seen.encode())
		self.run_delta(target=BUILDING)
		self.assertTrue(self.item_rows(invoice.name, BUILDING))
		self.assertEqual(state.get_seen(self.company).encode(), seen.encode())  # not read, not written

	def test_replay_cancel_parties_go_to_the_building_build(self) -> None:
		self.building_state()
		invoice = self.invoice()
		self.run_delta(target=BUILDING)
		invoice.reload().cancel()
		with patch.object(reconcile, "reconcile_parties", wraps=reconcile.reconcile_parties) as spy:
			self.run_delta(target=BUILDING)
		spy.assert_called_once()
		self.assertEqual(spy.call_args.args[3], BUILDING)
		self.assertEqual(self.item_rows(invoice.name, BUILDING), [])

	def test_replay_seen_set_too_big_alerts(self) -> None:
		"""OPS-m6: the replay seen-set dropped for its size is told, like the delta one."""
		self.building_state()
		self.invoice()
		with patch.object(delta, "SEEN_SET_MAX_BYTES", 1):
			self.run_delta(target=BUILDING)
		alerts = [call.args for call in self.queue_alert.call_args_list if call.args[0] == "seen_set_dropped"]
		self.assertEqual(len(alerts), 1)
		self.assertNotIn(self.company, alerts[0][2])

	def test_target_must_be_the_building_build(self) -> None:
		self.building_state()
		with self.assertRaises(lock_mod.LockLost):
			self.run_delta(target=BUILDING + 1)

	def shadow_replay(self, **select):
		"""A replay with a `miss` row for a fresh invoice, under the given `select` block of the checkpoint."""
		checkpoint = {"phase": "replay", "select": {"mode": "shadow", "done": True, **select}}
		self.building_state(rebuild_checkpoint=checkpoint)
		invoice = self.invoice()
		open_selector.record_missing(self.company, BUILDING, [(SI, invoice.name)])
		frappe.db.commit()
		return invoice

	def counts(self) -> dict:
		return open_selector.miss_counts(self.company, BUILDING)

	def test_replay_marks_the_rebuilt_miss_late(self) -> None:
		invoice = self.shadow_replay()
		self.run_delta(target=BUILDING)
		self.assertTrue(self.item_rows(invoice.name, BUILDING))
		self.assertEqual(self.counts(), {"miss": 0, "late": 1, "deferred": 0})

	def test_replay_marks_nothing_when_the_selector_is_off(self) -> None:
		for select in ({"effective": "off"}, {"mode": "off"}):
			with self.subTest(select=select):
				_wipe(self.company)
				state.create(self.company)
				invoice = self.shadow_replay(**select)
				self.run_delta(target=BUILDING)
				self.assertTrue(self.item_rows(invoice.name, BUILDING))
				self.assertEqual(self.counts(), {"miss": 1, "late": 0, "deferred": 0})

	def test_marking_error_never_fails_the_replay(self) -> None:
		invoice = self.shadow_replay()
		name = invoice.name
		with (
			patch.object(open_selector, "mark_replayed", side_effect=ValueError(f"cannot mark {name}")),
			patch.object(frappe, "logger") as logger,
		):
			outcome = self.run_delta(target=BUILDING)
		self.assertEqual(outcome.status, "done")
		self.assertTrue(self.item_rows(invoice.name, BUILDING))
		logged = " ".join(str(call) for call in logger.mock_calls)
		self.assertIn("ValueError", logged)
		self.assertNotIn(name, logged)
		self.assertEqual(self.counts(), {"miss": 1, "late": 0, "deferred": 0})

	def test_marking_error_is_alerted_and_kept_for_the_verdict(self) -> None:
		"""M2: the failed marks are no silent warning: an alert (class and errno), and `select.mark_error` in the checkpoint."""
		invoice = self.shadow_replay()
		with patch.object(
			open_selector,
			"mark_replayed",
			side_effect=frappe.db.ProgrammingError(1146, f"no table {invoice.name}"),
		):
			self.run_delta(target=BUILDING)
		alerts = [
			call.args for call in self.queue_alert.call_args_list if call.args[0] == "open_selector_failed"
		]
		self.assertEqual(len(alerts), 1)
		self.assertIn("mark failed class=ProgrammingError errno=1146 phase=mark", alerts[0][2])
		self.assertNotIn(invoice.name, alerts[0][2])
		self.assertEqual(self.state().rebuild_checkpoint["select"]["mark_error"], "ProgrammingError")
		self.assertEqual(
			build_summary.verdict(self.state().rebuild_checkpoint, self.counts()["miss"]), "failed"
		)  # the miss row that was not marked `late` is no proof of a miss

	def test_marking_timeout_propagates(self) -> None:
		self.shadow_replay()
		with (
			patch.object(open_selector, "mark_replayed", side_effect=TimeoutError),
			self.assertRaises(TimeoutError),
		):
			self.run_delta(target=BUILDING)

	def test_normal_delta_marks_nothing(self) -> None:
		invoice = self.shadow_replay()
		self.run_delta()
		self.assertTrue(self.item_rows(invoice.name, BUILD))
		self.assertEqual(self.counts(), {"miss": 1, "late": 0, "deferred": 0})


class TestEmptySide(DeltaBase):
	def empty_payable(self) -> None:
		self.set_state(lmin_payable=rebuild.EMPTY_SIDE[0], lmax_payable=rebuild.EMPTY_SIDE[1])
		self.assertEqual(rebuild.empty_sides(self.state()), {"Payable"})

	def test_first_invoice_on_empty_side_starts_rebuild(self) -> None:
		"""BN-25, BN-31: started inside the slice, with the writer lock held: one commit for both."""
		self.empty_payable()
		invoice = self.invoice(side="Payable")
		outcome = self.run_delta()
		row = self.state()
		self.assertEqual(outcome.status, "rebuild_started")
		self.assertEqual(row.rebuild_reason, "side_first_invoice")
		self.assertTrue(row.building_version)
		self.assertGreater(row.ple_wm, self.stamp)  # the watermark of the slice is committed with the start
		self.assertTrue(self.item_rows(invoice.name))  # and so are the rows: the side never reads zeros
		self.assertEqual(len(self.enqueued(".job_entries.job_rebuild_slice")), 1)

	def test_k44_only(self) -> None:
		"""A zero-value invoice writes no ledger rows (K-44): it does not start a rebuild."""
		self.empty_payable()
		invoice = self.invoice(
			side="Payable", amount=D("0"), terms=0
		)  # no ledger rows: only a repost names it
		page = change_sources.ChangePage(keys={(PI, invoice.name)})
		with patch.object(change_sources, "read_ral", return_value=page):
			self.assertEqual(self.run_delta().status, "done")
		self.assertEqual(self.state().building_version, 0)

	def test_first_invoice_while_another_rebuild_runs_marks_it(self) -> None:
		self.empty_payable()
		self.building_state(building_lmin_payable=1, building_lmax_payable=0)
		self.invoice(side="Payable")
		outcome = self.run_delta()
		row = self.state()
		self.assertEqual(outcome.status, "done")
		self.assertEqual(row.building_version, BUILDING)  # no second rebuild
		self.assertEqual(row.rebuild_reason, "threshold")
		self.assertEqual(row.rebuild_checkpoint["window_recompute"], ["Payable"])

	def test_non_empty_side_starts_nothing(self) -> None:
		self.empty_payable()
		self.invoice(side="Receivable")
		self.assertEqual(self.run_delta().status, "done")
		self.assertEqual(self.state().building_version, 0)


class TestOutcomeLine(DeltaBase):
	"""OPS-M4, SEC-m4: one metrics line on every way out of a delta, and a sanitized error."""

	def setUp(self) -> None:
		super().setUp()
		self.line = MagicMock()
		patcher = patch.object(metrics, "metrics_line", self.line)
		patcher.start()
		self.addCleanup(patcher.stop)

	def outcomes(self) -> list:
		return [call.kwargs["outcome"] for call in self.line.call_args_list if call.args[0] == "delta"]

	def test_done_line(self) -> None:
		self.run_delta()
		self.assertEqual(self.outcomes(), ["done"])
		self.assertEqual(self.line.call_args.args[1], self.company)

	def test_busy_line(self) -> None:
		with patch.object(delta, "writer_lock", side_effect=WriterBusy("held")):
			self.run_delta()
		self.assertEqual(self.outcomes(), ["busy"])

	def test_no_index_line(self) -> None:
		self.set_state(build_version=0)
		self.assertEqual(self.run_delta().status, "no_index")
		self.assertEqual(self.outcomes(), ["no_index"])

	def test_lost_line(self) -> None:
		_wipe(self.company)
		self.run_delta()
		self.assertEqual(self.outcomes(), ["lost"])

	def test_continue_line(self) -> None:
		for _ in range(2):
			self.invoice()
		with patch.object(delta, "PAGE_LIMIT", 1), patch.object(delta, "DELTA_SLICE_S", 0):
			self.run_delta()
		self.assertEqual(self.outcomes(), ["continue"])

	def test_failed_line_and_sanitized_error(self) -> None:
		"""The class is logged and alerted; the text (SQL, a company name) never leaves the run."""
		secret = f"SELECT name FROM `tabCompany` WHERE name = '{self.company}'"
		self.invoice()
		with (
			patch.object(voucher_build, "closure", side_effect=RuntimeError(secret)),
			self.assertRaises(reconcile.RunFailed) as caught,
		):
			self.run_delta()
		self.assertNotIn(self.company, str(caught.exception))
		self.assertNotIn("SELECT", str(caught.exception))
		self.assertIn("RuntimeError", str(caught.exception))
		self.assertEqual(self.outcomes(), ["failed"])
		self.assertEqual(self.line.call_args.kwargs["error"], "RuntimeError")
		alert = self.queue_alert.call_args.args
		self.assertEqual(alert[0], "rebuild_failed")
		self.assertIn("RuntimeError", alert[2])
		self.assertNotIn(self.company, alert[2])


class TestLateChange(DeltaBase):
	"""RES-M3: a change that lands while the job is STARTED is queued once, after the lock is gone."""

	def run_with_change_during(self, **kwargs):
		real = delta._with_own_lock

		def late(*args, **kw):
			outcome = real(*args, **kw)
			self.invoice()  # a ledger row newer than the watermark this run just stored
			frappe.db.commit()
			return outcome

		with patch.object(delta, "_with_own_lock", late):
			return self.run_delta(**kwargs)

	def test_change_during_the_run_queues_one_delta(self) -> None:
		self.assertEqual(self.run_with_change_during().status, "done")
		calls = self.enqueued(".job_entries.job_delta")
		self.assertEqual(len(calls), 1)
		self.assertTrue(calls[0].kwargs["requeued"])

	def test_the_requeued_run_does_not_queue_again(self) -> None:
		self.run_with_change_during(requeued=True)
		self.assertEqual(self.enqueued(".job_entries.job_delta"), [])

	def test_no_change_queues_nothing(self) -> None:
		self.invoice()
		self.run_delta()
		self.assertEqual(self.enqueued(".job_entries.job_delta"), [])

	def test_target_mode_does_not_check(self) -> None:
		self.building_state()
		with patch.object(delta, "_late_change", side_effect=AssertionError("checked")):
			self.run_delta(target=BUILDING)


class TestDeadRebuild(DeltaBase):
	"""A rebuild whose chain died is restarted by the next delta, after the writer lock is released."""

	def test_done_run_checks_the_rebuild_chain(self) -> None:
		with patch.object(rebuild, "resume_if_dead") as resume:
			self.run_delta()
		resume.assert_called_once_with(self.company)

	def test_busy_and_replay_do_not_check(self) -> None:
		with (
			patch.object(rebuild, "resume_if_dead") as resume,
			patch.object(delta, "writer_lock", side_effect=WriterBusy("held")),
		):
			self.run_delta()
		self.building_state()
		with patch.object(rebuild, "resume_if_dead") as resume_replay:
			self.run_delta(target=BUILDING)
		resume.assert_not_called()
		resume_replay.assert_not_called()


class TestBigParty(DeltaBase):
	"""PERF-M2: a cancelled voucher's party above the cap is left to the reconcile job."""

	def run_in_maintenance(self) -> delta.DeltaOutcome:
		"""The run itself, not the job entry: the entry is gated and maintenance is the gate."""
		_fresh()
		with patch.object(switches, "maintenance_on", return_value=True):
			return delta.run_delta(self.company)

	def cancelled_party(self):
		party = self.party()
		invoice = self.invoice(party)
		self.pay(invoice, D("25"))
		self.run_delta()
		self.fx.cancel_with_payment_unlink(invoice)
		self.enqueue.reset_mock()
		return invoice

	def test_large_party_is_deferred_not_reconciled(self) -> None:
		invoice = self.cancelled_party()
		with (
			patch.object(delta, "SOURCE3_PARTY_ROWS", 0),
			patch.object(reconcile, "reconcile_parties", wraps=reconcile.reconcile_parties) as spy,
		):
			outcome = self.run_delta()
		spy.assert_not_called()
		self.assertEqual((outcome.status, outcome.deferred), ("done", 1))
		self.assertEqual(outcome.deferred_parties, (("Customer", invoice.customer),))
		calls = self.enqueued(".job_entries.job_reconcile")
		self.assertEqual(len(calls), 1)
		self.assertFalse(calls[0].kwargs["full"])

	def test_deferred_parties_leave_the_reconcile_due_in_maintenance(self) -> None:
		"""In maintenance `_after_run` queues nothing: the run marks the reconcile as due in its own commit."""
		self.cancelled_party()
		stamp = now_datetime().replace(microsecond=0)
		self.set_state(last_reconcile_at=stamp, last_full_reconcile_at=stamp)
		self.assertEqual(state.reconcile_due(self.state(), now_datetime()), "none")
		with patch.object(delta, "SOURCE3_PARTY_ROWS", 0):
			outcome = self.run_in_maintenance()
		self.assertEqual(outcome.deferred, 1)
		self.assertEqual(self.enqueued(".job_entries.job_reconcile"), [])  # nothing queued
		row = self.state()
		self.assertIsNone(row.last_reconcile_at)
		self.assertEqual(state.reconcile_due(row, now_datetime()), "partial")

	def test_deferred_parties_keep_last_reconcile_at_when_maintenance_is_off(self) -> None:
		"""Outside maintenance the reconcile is queued: a NULL mark would blank the overview ("preparing")."""
		self.cancelled_party()
		stamp = now_datetime().replace(microsecond=0)
		self.set_state(last_reconcile_at=stamp, last_full_reconcile_at=stamp)
		with patch.object(delta, "SOURCE3_PARTY_ROWS", 0):
			outcome = self.run_delta()
		self.assertEqual(outcome.deferred, 1)
		self.assertEqual(len(self.enqueued(".job_entries.job_reconcile")), 1)
		row = self.state()
		self.assertEqual(row.last_reconcile_at, stamp)
		self.assertEqual(state.reconcile_due(row, now_datetime()), "none")

	def test_no_deferred_party_keeps_last_reconcile_at(self) -> None:
		self.cancelled_party()
		stamp = now_datetime().replace(microsecond=0)
		self.set_state(last_reconcile_at=stamp, last_full_reconcile_at=stamp)
		outcome = self.run_in_maintenance()
		self.assertEqual(outcome.deferred, 0)
		self.assertEqual(outcome.deferred_parties, ())
		row = self.state()
		self.assertEqual(row.last_reconcile_at, stamp)
		self.assertEqual(state.reconcile_due(row, now_datetime()), "none")

	def test_small_party_is_reconciled_in_the_slice(self) -> None:
		invoice = self.cancelled_party()
		with patch.object(reconcile, "reconcile_parties", wraps=reconcile.reconcile_parties) as spy:
			outcome = self.run_delta()
		spy.assert_called_once()
		self.assertEqual(outcome.deferred, 0)
		self.assertEqual(self.enqueued(".job_entries.job_reconcile"), [])
		self.assertEqual(self.item_rows(invoice.name), [])

	def test_replay_defers_but_never_enqueues(self) -> None:
		self.building_state()
		invoice = self.invoice()
		# Keep an active ledger row for this customer after the cancellation.
		self.invoice(invoice.customer)
		self.run_delta(target=BUILDING)
		invoice.reload().cancel()
		with patch.object(delta, "SOURCE3_PARTY_ROWS", 0):
			outcome = self.run_delta(target=BUILDING)
		self.assertEqual(outcome.deferred, 1)
		self.enqueue.assert_not_called()


class TestRepostRereads(DeltaBase):
	"""CDX-8: a Repost Accounting Ledger stays inside the overlap; its re-read must not bump a month again."""

	def test_second_delta_bumps_no_month(self) -> None:
		invoice = self.invoice(terms=2, posting_date=self.fx.today.replace(day=1))
		self.age_ledger()  # only the repost hint names the invoice
		change = self.stamp + timedelta(seconds=5)
		page = change_sources.ChangePage(
			rows=[{"name": "RAL-1", "change": change}],
			keys={(SI, invoice.name)},
			last=(change, "RAL-1"),
			max_change=change,
		)
		generations = f"SELECT SUM(generation), COUNT(*) FROM `{BOOK}` WHERE company = %s"
		with patch.object(change_sources, "read_ral", return_value=page):
			self.run_delta()
			_fresh()
			first = frappe.db.sql(generations, (self.company,))[0]
			self.run_delta()
			_fresh()
			second = frappe.db.sql(generations, (self.company,))[0]
		self.assertGreater(first[1], 0)  # the first read built the invoice and raised its months
		self.assertEqual(first, second)
		self.assertTrue(self.item_rows(invoice.name))


def _spawn(work):
	"""Fork a child that runs `work()` on a connection of its own; the parent reads the result with `_join`."""
	read_fd, write_fd = os.pipe()
	pid = os.fork()
	if pid == 0:
		code = 1
		try:
			os.close(read_fd)
			payload = acceptance._child_run(work, True)
			with os.fdopen(write_fd, "w") as pipe:
				pipe.write(json.dumps(payload["work"], default=str))
			code = 0
		except BaseException:
			traceback.print_exc()
		finally:
			os._exit(code)
	os.close(write_fd)
	return pid, read_fd


def _join(pid: int, read_fd: int) -> dict:
	with os.fdopen(read_fd) as pipe:
		data = pipe.read()
	_, status = os.waitpid(pid, 0)
	if status != 0 or not data:
		raise RuntimeError(f"the child failed (wait status {status})")
	return json.loads(data)


class TestMaintenance(DeltaBase):
	"""Maintenance mode is a spent budget: a run ends after its commit and a plain run queues nothing."""

	def run_in_maintenance(self, **kwargs) -> delta.DeltaOutcome:
		"""The run itself, not the job entry: the entry is gated and maintenance is the gate."""
		_fresh()
		with patch.object(switches, "maintenance_on", return_value=True):
			return delta.run_delta(self.company, **kwargs)

	def test_delta_over_budget_in_maintenance(self) -> None:
		for _ in range(3):
			self.invoice()
		with patch.object(delta, "PAGE_LIMIT", 1):  # work is left; the time budget is not spent
			outcome = self.run_in_maintenance()
		self.assertEqual((outcome.status, outcome.slices), ("continue", 1))
		self.assertIsNotNone(self.state().ple_cursor)  # the slice committed; the work is not lost
		self.assertEqual(self.enqueue.call_args_list, [])

	def test_off_runs_to_the_end_with_the_same_data(self) -> None:
		for _ in range(3):
			self.invoice()
		with patch.object(delta, "PAGE_LIMIT", 1):
			_fresh()
			outcome = delta.run_delta(self.company)
		self.assertEqual(outcome.status, "done")
		self.assertGreater(outcome.slices, 1)

	def test_plain_delta_after_run_skipped_in_maintenance(self) -> None:
		for status, page_limit in (("continue", 1), ("done", delta.PAGE_LIMIT)):
			with self.subTest(status=status):
				self.invoice()
				self.invoice()
				with (
					patch.object(delta, "PAGE_LIMIT", page_limit),
					patch.object(rebuild, "resume_if_dead") as resume,
					patch.object(delta, "_late_change", return_value=True) as late,
					patch.object(delta.jobs, "enqueue_reconcile") as reconcile_job,
					patch.object(delta.jobs, "enqueue_delta") as delta_job,
				):
					outcome = self.run_in_maintenance()
				self.assertEqual(outcome.status, status)
				for spy in (resume, late, reconcile_job, delta_job):
					spy.assert_not_called()
		self.assertEqual(self.enqueue.call_args_list, [])

	def test_plain_delta_after_run_skipped_for_deferred_parties_in_maintenance(self) -> None:
		with (
			patch.object(delta, "_with_own_lock", return_value=delta.DeltaOutcome("continue", deferred=1)),
			patch.object(delta.jobs, "enqueue_reconcile") as reconcile_job,
			patch.object(delta.jobs, "enqueue_delta") as delta_job,
		):
			self.run_in_maintenance()
		reconcile_job.assert_not_called()
		delta_job.assert_not_called()

	def test_maintenance_stops_do_not_count_as_continuations(self) -> None:
		for _ in range(4):
			self.invoice()
		with patch.object(delta, "PAGE_LIMIT", 1):
			for _ in range(3):
				self.assertEqual(self.run_in_maintenance().status, "continue")
		self.assertNotIn("delta_over_budget", [call.args[0] for call in self.queue_alert.call_args_list])
		self.assertEqual(self.state().ple_cursor["conts"], 0)

	def test_busy_lock_queues_no_retry_in_maintenance(self) -> None:
		with (
			patch.object(delta, "writer_lock", side_effect=WriterBusy("held")),
			patch.object(delta.jobs, "enqueue_delta") as delta_job,
		):
			self.assertEqual(self.run_in_maintenance().status, "busy")
		delta_job.assert_not_called()

	def test_maintenance_stop_metrics_line_has_reason(self) -> None:
		for _ in range(3):
			self.invoice()
		line = MagicMock()
		with (
			patch.object(delta, "PAGE_LIMIT", 1),
			patch.object(metrics, "metrics_line", line),
		):
			outcome = self.run_in_maintenance()
		self.assertEqual(outcome.status, "continue")
		fields = next(call.kwargs for call in line.call_args_list if call.args[0] == "delta")
		self.assertEqual(fields["reason"], "maintenance")

	def test_deadline_stop_metrics_line_has_no_maintenance_reason(self) -> None:
		for _ in range(3):
			self.invoice()
		line = MagicMock()
		with (
			patch.object(delta, "DELTA_SLICE_S", 0),
			patch.object(delta, "PAGE_LIMIT", 1),
			patch.object(metrics, "metrics_line", line),
		):
			_fresh()
			outcome = delta.run_delta(self.company)
		self.assertEqual(outcome.status, "continue")
		fields = next(call.kwargs for call in line.call_args_list if call.args[0] == "delta")
		self.assertNotIn("reason", fields)
