"""R1a-AC90: the reconcile of the open-item index (design SC9, I-2, S-8, S-8a; plan T9; BN-9, BN-12, BN-19, BN-29).

Every case builds real, submitted ERPNext vouchers (C5 `V2Fixtures`), seeds the index by the real build and
writer, breaks the ledger or the index the way one reconcile-only path does, and checks that the reconcile
brings the index back to what a fresh build of the whole company gives. The reconcile commits, so each test has
its own fixture company; every committed row is deleted in `tearDown`.

Run: bench --site test_jarvis run-tests --module jarvis.tests.test_pcal_v2_reconcile
"""

import json
from datetime import date, datetime, timedelta
from decimal import Decimal
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

import frappe
from frappe.utils import add_days, now_datetime

from jarvis.payment_calendar.open_index import (
	job_entries,
	jobs,
	ledger_reads,
	metrics,
	open_selector,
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
	UNDATED,
)
from jarvis.payment_calendar.open_index.lock import WriterBusy, writer_lock
from jarvis.payment_calendar.v2 import switches
from jarvis.tests.payment_calendar_fixtures import require_calendar_test_site
from jarvis.tests.pcal_v2_fixtures import V2Fixtures
from jarvis.tests.pcal_v2_jobs_in_test import JobsInTest
from jarvis.tests.pcal_v2_majors import current_major

D = Decimal
_DEFAULT_PAID = D("25")
BUILD = 7_100_000_000_000_001
BUILDING = 7_100_000_000_000_002
ITEM = f"tab{DOCTYPE_OPEN_ITEM}"
DAY = f"tab{DOCTYPE_OPEN_DAY}"
OUTLIER = f"tab{DOCTYPE_OUTLIER}"
STATE = f"tab{DOCTYPE_STATE}"
BOOK = f"tab{DOCTYPE_BOOK_MONTH}"
CANDIDATE = f"tab{DOCTYPE_CANDIDATE}"
PLE = "Payment Ledger Entry"
T0 = datetime(2026, 12, 5, 12, 0, 0)


def _key(doc):
	return (doc.doctype, doc.name)


class ReconcileCase(JobsInTest, TestCase):
	"""One fixture company per test, an Index State row for it, and the helpers that seed and compare."""

	def setUp(self) -> None:
		super().setUp()
		require_calendar_test_site()
		frappe.set_user("Administrator")
		self.fx = V2Fixtures("_JPC2_" + uuid4().hex[:10])
		self.company = self.fx.company
		self.parties = 0
		self.extra_companies = []
		self.patch_logs = []
		state.create(self.company)
		frappe.db.sql(f"UPDATE `{STATE}` SET build_version = %s WHERE name = %s", (BUILD, self.company))
		frappe.db.commit()
		self.addCleanup(self._cleanup)
		for name in ("RECONCILE_PAUSE_S",):
			patcher = patch.object(reconcile, name, 0)
			patcher.start()
			self.addCleanup(patcher.stop)
		self.queue_alert = self._patch(metrics, "queue_alert")
		self._patch(metrics, "flush_alerts")

	def _patch(self, target, name, *new, **kwargs):
		patcher = patch.object(target, name, *new, **kwargs)
		mocked = patcher.start()
		self.addCleanup(patcher.stop)
		return mocked

	def _cleanup(self) -> None:
		frappe.db.rollback()
		companies = [self.company, *self.extra_companies]
		for table in (ITEM, DAY, OUTLIER, BOOK, CANDIDATE):
			frappe.db.sql(f"DELETE FROM `{table}` WHERE company IN %s", (companies,))  # nosemgrep
		frappe.db.sql(f"DELETE FROM `{STATE}` WHERE name IN %s", (companies,))  # nosemgrep
		for name in self.patch_logs:
			frappe.db.delete("Patch Log", {"name": name})
		self.fx.cleanup()
		frappe.db.commit()

	# -- fixtures --------------------------------------------------------------------------------

	def party(self, side="Receivable") -> tuple[str, str]:
		"""A new party of the company: (party_type, party). Names sort in creation order."""
		self.parties += 1
		doctype = "Customer" if side == "Receivable" else "Supplier"
		return doctype, self.fx._make_party(doctype, f"P{self.parties:02d}")

	def invoice(self, party, side="Receivable", **fields):
		field = "customer" if side == "Receivable" else "supplier"
		return self.fx.invoice(side=side, **{field: party[1]}, **fields)

	def ledger_row(self, voucher, against, amount, party, account_type="Receivable", due=None):
		"""One raw ledger row; `voucher` and `against` are (type, name)."""
		account = self.fx.receivable if account_type == "Receivable" else self.fx.payable
		row = frappe.get_doc(
			{
				"doctype": PLE,
				"name": frappe.generate_hash(length=12),
				"company": self.company,
				"posting_date": self.fx.today,
				"account_type": account_type,
				"account": account,
				"account_currency": "INR",
				"party_type": party[0],
				"party": party[1],
				"voucher_type": voucher[0],
				"voucher_no": voucher[1],
				"against_voucher_type": against[0],
				"against_voucher_no": against[1],
				"amount": amount,
				"amount_in_account_currency": amount,
				"due_date": due or self.fx.today,
				"delinked": 0,
			}
		)
		row.db_insert()

	def voucher_keys(self) -> list:
		rows = frappe.db.sql(
			f"SELECT voucher_type, voucher_no, against_voucher_type, against_voucher_no FROM `tab{PLE}` "
			"WHERE company = %s",
			(self.company,),
		)
		keys = {(row[0], row[1]) for row in rows} | {(row[2], row[3]) for row in rows if row[3]}
		return sorted(keys)

	def build_all(self, build_version=BUILD) -> list:
		"""The BuildResults of every voucher of the company, as a fresh build gives them (500 at a time)."""
		results, pending = [], self.voucher_keys()
		row = state.get(self.company)
		window = voucher_build.window_of(row, building=build_version == row.building_version)
		while pending:
			closure = voucher_build.closure(self.company, build_version, pending)
			results.append(voucher_build.build(self.company, build_version, closure.batch, window))
			pending = closure.overflow
		return results

	def seed(self, build_version=BUILD) -> None:
		"""Write the whole build of the company into `build_version`, as the rebuild would."""
		results = self.build_all(build_version)
		frappe.db.commit()
		for result in results:
			with writer_lock(self.company) as lock:
				state.begin_write(lock)
				writer.apply(lock, self.company, build_version, result)
				frappe.db.commit()

	def snapshot(self, build_version=BUILD) -> dict:
		frappe.db.commit()
		rows = frappe.db.sql(
			f"SELECT name, row_hash FROM `{ITEM}` WHERE company = %s AND build_version = %s",
			(self.company, build_version),
		)
		return dict(rows)

	def expected(self, build_version=BUILD) -> dict:
		frappe.db.commit()
		return {
			item["name"]: item["row_hash"]
			for result in self.build_all(build_version)
			for item in result.items
		}

	def assertConsistent(self, build_version=BUILD) -> None:
		self.assertEqual(self.snapshot(build_version), self.expected(build_version))
		self.assertDays(build_version)

	def assertDays(self, build_version=BUILD) -> None:
		"""Open Day (due basis) equals the sums of Open Item."""
		days = {
			(row[0], row[1], row[2], row[3]): D(row[4])
			for row in frappe.db.sql(
				f"SELECT side, date_basis, day, kind, CAST(open_company AS CHAR) FROM `{DAY}` "
				"WHERE company = %s AND build_version = %s AND date_basis = 'due'",
				(self.company, build_version),
			)
		}
		sums = {}
		for side, kind, due, open_company in frappe.db.sql(
			f"SELECT side, kind, due_date, CAST(open_company AS CHAR) FROM `{ITEM}` "
			"WHERE company = %s AND build_version = %s AND kind IN ('term', 'due', 'adjustment')",
			(self.company, build_version),
		):
			day = UNDATED if kind == "adjustment" else (due or UNDATED)
			sums[(side, "due", day, kind)] = sums.get((side, "due", day, kind), D(0)) + D(open_company)
		self.assertEqual(days, sums)

	def reconcile_pairs(self, pairs, build_version=BUILD):
		with writer_lock(self.company) as lock:
			stats = reconcile.reconcile_parties(lock, self.company, pairs, build_version)
			frappe.db.commit()
		return stats

	def run_reconcile(self, full=False, **patches):
		frappe.db.commit()
		return frappe.get_attr(jobs.METHODS["reconcile"])(self.company, full=full)

	def drop_items(self, **where) -> None:
		clauses = " AND ".join(f"{field} = %s" for field in where)
		frappe.db.sql(
			f"DELETE FROM `{ITEM}` WHERE company = %s AND {clauses}",  # nosemgrep
			(self.company, *where.values()),
		)
		frappe.db.commit()

	def age_ledger(self, hours=10) -> None:
		"""Place every ledger row of the company `hours` in the past on both change columns."""
		then = frappe.utils.now_datetime() - timedelta(hours=hours)
		frappe.db.sql(
			f"UPDATE `tab{PLE}` SET creation = %s, modified = %s WHERE company = %s",
			(then, then, self.company),
		)
		frappe.db.commit()

	def set_state(self, **fields) -> None:
		assignments = ", ".join(f"`{field}` = %s" for field in fields)
		frappe.db.sql(
			f"UPDATE `{STATE}` SET {assignments} WHERE name = %s", (*fields.values(), self.company)
		)  # nosemgrep
		frappe.db.commit()

	def alerts(self) -> list:
		return [call.args for call in self.queue_alert.call_args_list if call.args[0] == "reconcile_mismatch"]

	def new_patch_log(self) -> str:
		log = frappe.get_doc({"doctype": "Patch Log", "patch": f"_JPC2_reconcile.{uuid4().hex[:8]}"}).insert()
		frappe.db.commit()
		return log.name

	def two_term_invoice(self, party=None, side="Receivable", paid=_DEFAULT_PAID):
		party = party or self.party(side)
		invoice = self.invoice(party, side=side)
		if paid:
			term = invoice.payment_schedule[0].payment_term
			self.fx.payment_entry(invoice, amount=paid, side=side, term=term)
		return party, invoice


class TestFixtureImports(ReconcileCase):
	def test_fixture_imports_resolve(self) -> None:
		"""The fixtures, the built modules and the public API of the reconcile exist."""
		self.assertTrue(frappe.db.exists("Company", self.company))
		for name in ("run_reconcile", "reconcile_parties", "ReconcileStats", "ReconcileOutcome"):
			self.assertTrue(hasattr(reconcile, name), name)
		self.assertTrue(callable(ledger_reads.party_balances))
		self.assertTrue(callable(voucher_build.closure))
		self.assertTrue(callable(writer.apply))


class TestRepairs(ReconcileCase):
	def test_missing_row_repaired_and_alert(self) -> None:
		party, invoice = self.two_term_invoice()
		self.seed()
		self.drop_items(voucher_no=invoice.name)
		self.assertNotEqual(self.snapshot(), self.expected())
		outcome = self.run_reconcile()
		self.assertEqual(outcome.status, "done")
		self.assertConsistent()
		self.assertEqual(len(self.alerts()), 1)
		self.assertGreaterEqual(outcome.stats.changed, 1)

	def test_extra_row_removed(self) -> None:
		"""A cancel the delta never saw: the index still has rows, the ledger has none."""
		party, invoice = self.two_term_invoice(paid=None)
		self.seed()
		frappe.db.sql(f"UPDATE `tab{PLE}` SET delinked = 1 WHERE voucher_no = %s", (invoice.name,))
		frappe.db.commit()
		stats = self.reconcile_pairs([party])
		self.assertEqual(stats.changed, 1)
		self.assertEqual(self.snapshot(), {})
		self.assertConsistent()

	def test_moved_allocation_repaired(self) -> None:
		party = self.party()
		first, second = self.invoice(party), self.invoice(party)
		payment = self.fx.payment_entry(first, amount=D("40"), term=first.payment_schedule[0].payment_term)
		self.seed()
		frappe.db.sql(
			f"UPDATE `tab{PLE}` SET against_voucher_no = %s WHERE voucher_no = %s AND against_voucher_no = %s",
			(second.name, payment.name, first.name),
		)
		frappe.db.commit()
		stats = self.reconcile_pairs([party])
		self.assertGreaterEqual(stats.changed, 2)
		self.assertConsistent()

	def test_party_rename_rekeyed(self) -> None:
		"""S-8a: a rename moves the party with no amount change; the index must carry the new name."""
		party, invoice = self.two_term_invoice()
		self.seed()
		new_name = f"{party[1]}-Renamed"
		frappe.rename_doc("Customer", party[1], new_name, force=True)
		frappe.db.commit()
		outcome = self.run_reconcile()
		self.assertEqual(outcome.status, "done")
		self.assertConsistent()
		parties = {
			row[0]
			for row in frappe.db.sql(
				f"SELECT DISTINCT party FROM `{ITEM}` WHERE company = %s", (self.company,)
			)
		}
		self.assertEqual(parties, {new_name})

	def test_deleted_ple_repaired_by_reconcile(self) -> None:
		"""BN-9 delete with linked ledger entries: the entries go with no event."""
		party, invoice = self.two_term_invoice()
		self.seed()
		frappe.db.delete(PLE, {"voucher_no": invoice.name})
		frappe.db.commit()
		self.run_reconcile()
		self.assertConsistent()
		self.assertEqual(frappe.db.count(DOCTYPE_OPEN_ITEM, {"voucher_no": invoice.name}), 0)

	def test_party_without_ledger_rows_found_by_index_phase(self) -> None:
		"""Every ledger row of a party is gone: only the index enumeration still names it."""
		party, invoice = self.two_term_invoice(paid=None)
		self.seed()
		frappe.db.delete(PLE, {"company": self.company})
		frappe.db.commit()
		outcome = self.run_reconcile()
		self.assertEqual(outcome.status, "done")
		self.assertEqual(self.snapshot(), {})
		self.assertConsistent()

	def test_lending_loan_trash_repaired(self) -> None:
		"""BN-9 Lending Loan trash: a journal's ledger rows are deleted with no event."""
		journal = self.fx.journal_entry(D("80"))
		self.seed()
		self.assertGreater(frappe.db.count(DOCTYPE_OPEN_ITEM, {"voucher_no": journal.name}), 0)
		frappe.db.delete(PLE, {"voucher_no": journal.name})
		frappe.db.commit()
		self.run_reconcile()
		self.assertConsistent()
		self.assertEqual(frappe.db.count(DOCTYPE_OPEN_ITEM, {"voucher_no": journal.name}), 0)

	def test_repost_without_ledger_row_repaired(self) -> None:
		"""BN-9 repost that leaves no ledger row (K-51 window): a payable invoice and its payment."""
		party, invoice = self.two_term_invoice(side="Payable")
		self.seed()
		frappe.db.delete(PLE, {"voucher_no": invoice.name})
		frappe.db.commit()
		self.reconcile_pairs([party])
		self.assertConsistent()

	def test_patch_rewrite_repaired_when_patch_log_changes(self) -> None:
		"""BN-9 patches: a migrate rewrites amounts with no source row; the Patch Log marker forces the run."""
		party, invoice = self.two_term_invoice(paid=None)
		self.seed()
		self.age_ledger()
		self.assertEqual(self.run_reconcile().status, "done")  # sets the mark
		frappe.db.sql(
			f"UPDATE `tab{PLE}` SET amount = amount / 2, amount_in_account_currency = amount_in_account_currency / 2 WHERE voucher_no = %s",
			(invoice.name,),
		)
		self.patch_logs.append(self.new_patch_log())
		self.assertNotEqual(self.snapshot(), self.expected())
		self.assertEqual(self.run_reconcile().status, "done")
		self.assertConsistent()

	def test_schedule_date_edit_repaired(self) -> None:
		"""BN-9 raw edit of a Payment Schedule date: no amount moves, the due date and the month book do."""
		party, invoice = self.two_term_invoice(paid=None)
		self.seed()
		before = frappe.db.get_value("Payment Schedule", {"parent": invoice.name, "idx": 2}, "due_date")
		frappe.db.sql(
			"UPDATE `tabPayment Schedule` SET due_date = DATE_ADD(due_date, INTERVAL 70 DAY) WHERE parent = %s AND idx = 2",
			(invoice.name,),
		)
		frappe.db.commit()
		self.assertNotEqual(self.snapshot(), self.expected())
		stats = self.reconcile_pairs([party])
		self.assertEqual(stats.changed, 1)
		self.assertConsistent()
		moved = frappe.db.get_value(
			DOCTYPE_OPEN_ITEM, {"voucher_no": invoice.name, "term_idx": 2}, "due_date"
		)
		self.assertEqual(moved, add_days(before, 70))
		months = {
			row[0] for row in frappe.db.sql(f"SELECT month FROM `{BOOK}` WHERE company = %s", (self.company,))
		}
		self.assertIn(date(before.year, before.month, 1), months)  # the month the term left
		self.assertIn(date(moved.year, moved.month, 1), months)  # the month it came to

	def test_unreconcile_with_source_2_off_repaired(self) -> None:
		"""The index missed an Unreconcile Payment: the invoice is open again in the ledger."""
		party, invoice = self.two_term_invoice()
		payment = frappe.get_all("Payment Entry", {"party": party[1]}, pluck="name")[0]
		self.seed()
		self.fx.unreconcile_payment(frappe.get_doc("Payment Entry", payment))
		frappe.db.commit()
		self.assertNotEqual(self.snapshot(), self.expected())
		self.run_reconcile()
		self.assertConsistent()

	def test_fx_remainders_zero_mismatch(self) -> None:
		"""1k vouchers whose sums leave a sub-precision remainder: the open test matches the index (no mismatch)."""
		party = self.party()
		for number in range(1000):
			remainder = D("0.004") if number % 3 == 0 else D("0.006")
			voucher = ("Payment Entry", f"{self.fx.prefix}-FXPE-{number:04d}")
			settle = ("Journal Entry", f"{self.fx.prefix}-FXJE-{number:04d}")
			self.ledger_row(voucher, voucher, D("-100.000"), party)
			self.ledger_row(settle, voucher, D("100.000") - remainder, party)
		frappe.db.commit()
		self.seed()
		stats = self.reconcile_pairs([party])
		self.assertEqual((stats.differing, stats.changed), (0, 0))
		self.assertEqual(self.alerts(), [])


class TestOpenDay(ReconcileCase):
	def test_open_day_row_deleted_repaired(self) -> None:
		"""I-2: a full run rebuilds Open Day from Open Item, repairs and alerts with counts; a partial run does not."""
		self.two_term_invoice()
		self.seed()
		self.assertConsistent()
		frappe.db.sql(f"DELETE FROM `{DAY}` WHERE company = %s LIMIT 1", (self.company,))
		frappe.db.sql(
			f"UPDATE `{DAY}` SET open_company = open_company + 1, item_count = 9 WHERE company = %s LIMIT 1",
			(self.company,),
		)
		frappe.db.commit()
		self.age_ledger()
		self.run_reconcile(full=False)
		with self.assertRaises(AssertionError):
			self.assertDays()
		self.queue_alert.reset_mock()
		outcome = self.run_reconcile(full=True)
		self.assertEqual(outcome.status, "done")
		self.assertConsistent()
		self.assertTrue(any("open_day" in call[2] for call in self.alerts()))

	def test_open_day_posting_rows_rebuilt(self) -> None:
		self.two_term_invoice()
		self.seed()
		frappe.db.sql(f"DELETE FROM `{DAY}` WHERE company = %s AND date_basis = 'posting'", (self.company,))
		frappe.db.commit()
		self.run_reconcile(full=True)
		posting = frappe.db.count(DOCTYPE_OPEN_DAY, {"company": self.company, "date_basis": "posting"})
		self.assertGreater(posting, 0)


class TestSkipAndWatermark(ReconcileCase):
	def settled(self) -> None:
		"""A consistent, old ledger and one finished partial run: the mark is set."""
		self.two_term_invoice()
		self.seed()
		self.age_ledger()
		self.assertEqual(self.run_reconcile().status, "done")
		self.queue_alert.reset_mock()

	def test_skip_when_no_source_rows(self) -> None:
		self.settled()
		before = state.get(self.company)
		with patch.object(reconcile, "reconcile_parties") as chunk:
			outcome = self.run_reconcile()
		self.assertEqual(outcome.status, "skipped")
		chunk.assert_not_called()
		after = state.get(self.company)
		self.assertGreater(after.last_reconcile_at, before.last_reconcile_at)
		self.assertEqual(after.last_reconcile_outcome, "skipped")
		self.assertEqual(after.last_full_reconcile_at, before.last_full_reconcile_at)

	def test_marks_written_on_another_clock_do_not_skip(self) -> None:
		"""CDX-2: after a timezone change the old marks mean another instant: the run is not skipped."""
		self.settled()
		mark = {**state.get(self.company).reconcile_mark, "tz": "Asia/Tokyo"}
		self.set_state(reconcile_mark=json.dumps(mark))
		self.assertEqual(self.run_reconcile().status, "done")
		self.assertEqual(state.get(self.company).reconcile_mark["tz"], state.system_timezone())
		self.assertEqual(self.run_reconcile().status, "skipped")  # the new marks are on the new clock

	def test_untagged_marks_follow_the_state_timezone(self) -> None:
		self.settled()
		mark = {key: value for key, value in state.get(self.company).reconcile_mark.items() if key != "tz"}
		self.set_state(reconcile_mark=json.dumps(mark), system_timezone="Asia/Tokyo")
		self.assertEqual(self.run_reconcile().status, "done")

	def test_new_source_row_forces_run(self) -> None:
		self.settled()
		self.two_term_invoice()  # fresh ledger rows: newer than the mark less the overlap
		self.assertEqual(self.run_reconcile().status, "done")

	def test_patch_log_change_forces_run(self) -> None:
		self.settled()
		with patch.object(reconcile, "reconcile_parties", wraps=reconcile.reconcile_parties) as chunk:
			self.assertEqual(self.run_reconcile().status, "skipped")
			chunk.assert_not_called()
			self.patch_logs.append(self.new_patch_log())
			self.assertEqual(self.run_reconcile().status, "done")
			self.assertTrue(chunk.called)

	def test_full_runs_after_24h_even_if_quiet(self) -> None:
		self.settled()
		with patch.object(reconcile, "reconcile_parties", wraps=reconcile.reconcile_parties) as chunk:
			outcome = self.run_reconcile(full=True)
		self.assertEqual(outcome.status, "done")
		self.assertTrue(chunk.called)
		self.assertIsNotNone(state.get(self.company).last_full_reconcile_at)

	def test_wm_advance_only_after_full(self) -> None:
		old = T0 - timedelta(days=3)
		self.set_state(ple_wm=old)
		self.two_term_invoice()
		self.seed()
		with patch.object(reconcile, "now_datetime", return_value=T0):
			self.run_reconcile(full=False)
			self.assertEqual(state.get(self.company).ple_wm, old)
			self.run_reconcile(full=True)
		self.assertEqual(state.get(self.company).ple_wm, T0 - OVERLAP)

	def test_wm_never_moves_back(self) -> None:
		ahead = T0 + timedelta(days=1)
		self.set_state(ple_wm=ahead)
		self.seed()
		with patch.object(reconcile, "now_datetime", return_value=T0):
			self.run_reconcile(full=True)
		self.assertEqual(state.get(self.company).ple_wm, ahead)

	def test_invoice_wm_untouched(self) -> None:
		marker = T0 - timedelta(days=2)
		self.set_state(invoice_wm=marker, unreconcile_wm=marker, ral_wm=marker)
		self.two_term_invoice()
		self.seed()
		with patch.object(reconcile, "now_datetime", return_value=T0):
			self.run_reconcile(full=True)
		row = state.get(self.company)
		self.assertEqual((row.invoice_wm, row.unreconcile_wm, row.ral_wm), (marker, marker, marker))


class TestChunks(ReconcileCase):
	def three_parties(self):
		pairs = []
		for _ in range(3):
			party, _invoice = self.two_term_invoice()
			pairs.append(party)
		self.seed()
		return pairs

	def test_chunk_commits_alone(self) -> None:
		"""A failure in chunk 2 leaves chunk 1 committed with its cursor."""
		pairs = self.three_parties()
		self._patch(reconcile, "CHUNK_START", 1)
		self._patch(reconcile, "CHUNK_MAX", 1)
		real = reconcile.reconcile_parties
		calls = []

		def flaky(*args, **kwargs):
			calls.append(1)
			if len(calls) == 2:
				raise RuntimeError("boom")
			return real(*args, **kwargs)

		self._patch(reconcile, "reconcile_parties", side_effect=flaky)
		frappe.db.commit()
		with self.assertRaises(RuntimeError):
			reconcile.run_reconcile(self.company, full=False)
		frappe.db.rollback()
		cursor = state.get(self.company).reconcile_mark["cursor"]
		self.assertEqual((cursor["phase"], cursor["after"]), ("ple", pairs[0][1]))

	def test_slice_continues_with_a_cursor(self) -> None:
		pairs = self.three_parties()
		self._patch(reconcile, "CHUNK_START", 1)
		self._patch(reconcile, "CHUNK_MAX", 1)
		self._patch(reconcile, "DELTA_SLICE_S", -1)
		enqueue = self._patch(reconcile.jobs, "enqueue_reconcile")
		first = self.run_reconcile()
		self.assertEqual(first.status, "continue")
		enqueue.assert_called_once_with(self.company, False)
		self.assertIsNotNone(state.get(self.company).reconcile_mark["cursor"])
		for _ in range(20):
			outcome = self.run_reconcile()
			if outcome.status == "done":
				break
		self.assertEqual(outcome.status, "done")
		self.assertNotIn("cursor", state.get(self.company).reconcile_mark)
		self.assertEqual(len(pairs), 3)
		self.assertConsistent()

	def test_chunk_retries_after_a_conflict_from_the_saved_cursor(self) -> None:
		"""BN-35: a deadlock in a chunk runs the whole chunk again; the cursor is not left moved."""
		pairs = self.three_parties()
		self._patch(reconcile, "CHUNK_START", 1)
		self._patch(reconcile, "CHUNK_MAX", 1)
		real = reconcile.reconcile_parties
		calls = []

		def flaky(*args, **kwargs):
			calls.append(args[2])
			if len(calls) == 1:
				frappe.db.rollback()
				raise writer.WriteConflict("deadlock")
			return real(*args, **kwargs)

		self._patch(reconcile, "reconcile_parties", side_effect=flaky)
		self._patch(writer.time, "sleep")
		frappe.db.commit()
		self.run_reconcile()
		self.assertEqual(calls[0], calls[1], "the retry reads the same parties again")
		cursor = state.get(self.company).reconcile_mark
		self.assertNotIn("cursor", cursor)  # the run finished
		self.assertEqual(len(pairs), 3)
		self.assertConsistent()

	def test_chunk_gives_up_after_the_retries(self) -> None:
		self.three_parties()
		self._patch(writer.time, "sleep")
		spy = self._patch(reconcile, "reconcile_parties", side_effect=writer.WriteConflict("deadlock"))
		frappe.db.commit()
		with self.assertRaises(writer.WriteConflict):
			reconcile.run_reconcile(self.company, full=False)
		self.assertEqual(spy.call_count, DEADLOCK_RETRIES + 1)

	def test_party_limited_form(self) -> None:
		"""Only the given parties are read and repaired."""
		first, second = self.three_parties()[:2]
		self.drop_items(party=first[1])
		self.drop_items(party=second[1])
		with patch.object(ledger_reads, "party_balances", wraps=ledger_reads.party_balances) as balances:
			stats = self.reconcile_pairs([first])
		for call in balances.call_args_list:
			self.assertEqual(set(call.args[1]), {first})
		self.assertEqual(stats.changed, 1)
		self.assertGreater(frappe.db.count(DOCTYPE_OPEN_ITEM, {"party": first[1]}), 0)
		self.assertEqual(frappe.db.count(DOCTYPE_OPEN_ITEM, {"party": second[1]}), 0)

	def test_reconcile_parties_targets_build(self) -> None:
		"""A replay passes the building version: only its rows change, and no Book Month row is written."""
		party, invoice = self.two_term_invoice()
		self.set_state(building_version=BUILDING)
		self.seed(BUILD)
		self.seed(BUILDING)
		self.drop_items(build_version=BUILD, voucher_no=invoice.name)
		self.drop_items(build_version=BUILDING, voucher_no=invoice.name)
		current_before = self.snapshot(BUILD)
		stats = self.reconcile_pairs([party], build_version=BUILDING)
		self.assertEqual(stats.changed, 1)
		self.assertEqual(self.snapshot(BUILD), current_before)
		self.assertEqual(self.snapshot(BUILDING), self.expected(BUILDING))
		self.assertEqual(frappe.db.count(DOCTYPE_BOOK_MONTH, {"company": self.company}), 0)

	def test_reconcile_batch_marks_late(self) -> None:
		"""Source 3 into the building build of a shadow rebuild: a missed voucher it rebuilds becomes `late` (C2-COR-4)."""
		party, invoice = self.two_term_invoice()
		checkpoint = {"phase": "invoices", "select": {"mode": "shadow", "done": True}}
		for build in (
			BUILDING,
			BUILD,
		):  # the current build has no miss rows to settle: only the building one marks
			with self.subTest(build=build):
				self.set_state(building_version=BUILDING, rebuild_checkpoint=json.dumps(checkpoint))
				frappe.db.sql(f"DELETE FROM `{CANDIDATE}` WHERE company = %s", (self.company,))  # nosemgrep
				open_selector.record_missing(self.company, BUILDING, [("Sales Invoice", invoice.name)])
				frappe.db.commit()
				self.reconcile_pairs([party], build_version=build)
				counts = open_selector.miss_counts(self.company, BUILDING)
				self.assertEqual(counts["late"], int(build == BUILDING), counts)
				self.assertEqual(counts["miss"], int(build != BUILDING), counts)

	def test_marking_error_never_fails_the_reconcile(self) -> None:
		party, invoice = self.two_term_invoice()
		checkpoint = {"phase": "invoices", "select": {"mode": "shadow", "done": True}}
		self.set_state(building_version=BUILDING, rebuild_checkpoint=json.dumps(checkpoint))
		open_selector.record_missing(self.company, BUILDING, [("Sales Invoice", invoice.name)])
		frappe.db.commit()
		with (
			patch.object(open_selector, "mark_replayed", side_effect=ValueError(invoice.name)),
			patch.object(metrics, "queue_alert", wraps=metrics.queue_alert) as alert,
		):
			stats = self.reconcile_pairs([party], build_version=BUILDING)
		self.assertEqual(stats.changed, 1)
		self.assertEqual(open_selector.miss_counts(self.company, BUILDING)["miss"], 1)
		failed = [call.args for call in alert.call_args_list if call.args[0] == "open_selector_failed"]
		self.assertEqual(len(failed), 1)  # M2: alerted, and kept for the verdict of the build
		self.assertIn("mark failed class=ValueError phase=mark", failed[0][2])
		self.assertNotIn(invoice.name, failed[0][2])
		frappe.db.rollback()
		self.assertEqual(state.get(self.company).rebuild_checkpoint["select"]["mark_error"], "ValueError")

	def test_wrong_build_refused(self) -> None:
		party, _ = self.two_term_invoice()
		self.seed()
		from jarvis.payment_calendar.open_index.lock import LockLost

		with self.assertRaises(LockLost):
			self.reconcile_pairs([party], build_version=BUILD + 99)


class TestMaintenance(ReconcileCase):
	"""Maintenance mode is a spent budget for a reconcile too, but it queues no continuation."""

	def three_parties(self):
		for _ in range(3):
			self.two_term_invoice()
		self.seed()

	def run_in_maintenance(self):
		"""The run itself, not the job entry: the entry is gated and maintenance is the gate."""
		frappe.db.commit()
		with patch.object(switches, "maintenance_on", return_value=True):
			return reconcile.run_reconcile(self.company, full=False)

	def test_maintenance_returns_after_one_chunk_without_a_continuation(self) -> None:
		self.three_parties()
		self._patch(reconcile, "CHUNK_START", 1)
		self._patch(reconcile, "CHUNK_MAX", 1)
		enqueue = self._patch(reconcile.jobs, "enqueue_reconcile")
		pause = self._patch(reconcile.time, "sleep")
		outcome = self.run_in_maintenance()
		self.assertEqual(outcome.status, "stopped")
		enqueue.assert_not_called()
		pause.assert_not_called()
		self.assertEqual(outcome.stats.parties, 1)  # one chunk, one party
		self.assertIsNotNone(state.get(self.company).reconcile_mark["cursor"])  # the work is kept

	def test_busy_lock_after_work_queues_nothing_in_maintenance(self) -> None:
		"""`busy()` after a committed chunk is a pause too."""
		run = reconcile._Run(self.company, False)
		run.started = True
		enqueue = self._patch(reconcile.jobs, "enqueue_reconcile")
		with patch.object(switches, "maintenance_on", return_value=True):
			self.assertEqual(run.busy().status, "stopped")
		enqueue.assert_not_called()

	def fresh_stamp(self):
		"""A reconcile that is NOT due: the case of a reconcile queued for deferred parties (large cancelled party)."""
		stamp = now_datetime().replace(microsecond=0)
		self.set_state(last_reconcile_at=stamp, last_full_reconcile_at=stamp)
		self.assertEqual(state.reconcile_due(state.get(self.company), now_datetime()), "none")

	def test_stop_in_maintenance_leaves_the_reconcile_due(self) -> None:
		"""The cursor stays, but nothing queues the rest: the stop marks the reconcile as due for the tick."""
		self.three_parties()
		self.fresh_stamp()
		self._patch(reconcile, "CHUNK_START", 1)
		self._patch(reconcile, "CHUNK_MAX", 1)
		self._patch(reconcile.time, "sleep")
		self.assertEqual(self.run_in_maintenance().status, "stopped")
		row = state.get(self.company)
		self.assertIsNone(row.last_reconcile_at)
		self.assertEqual(state.reconcile_due(row, now_datetime()), "partial")

	def test_busy_stop_in_maintenance_leaves_the_reconcile_due(self) -> None:
		self.seed()
		self.fresh_stamp()
		run = reconcile._Run(self.company, False)
		run.started = True
		with patch.object(switches, "maintenance_on", return_value=True):
			self.assertEqual(run.busy().status, "stopped")
		self.assertIsNone(state.get(self.company).last_reconcile_at)

	def test_job_entry_in_maintenance_leaves_the_reconcile_due(self) -> None:
		"""A reconcile queued just before maintenance started (the race): the entry stops it and keeps the work due."""
		self.seed()
		self.fresh_stamp()
		with (
			patch.object(switches, "maintenance_on", return_value=True),
			patch.object(reconcile, "run_reconcile") as run,
		):
			self.assertEqual(job_entries.job_reconcile(self.company, full=False), "stopped")
		run.assert_not_called()
		row = state.get(self.company)
		self.assertIsNone(row.last_reconcile_at)
		self.assertEqual(state.reconcile_due(row, now_datetime()), "partial")

	def test_job_entry_stopped_outside_maintenance_keeps_last_reconcile_at(self) -> None:
		"""Only maintenance gets the mark: another stop (the key, the flag) is left as it was."""
		self.seed()
		self.fresh_stamp()
		with (
			patch.object(switches, "maintenance_on", return_value=False),
			patch.object(switches, "jobs_allowed", return_value=False),
		):
			self.assertEqual(job_entries.job_reconcile(self.company, full=False), "stopped")
		self.assertIsNotNone(state.get(self.company).last_reconcile_at)


class TestNoChange(ReconcileCase):
	def test_no_alert_when_nothing_changed(self) -> None:
		self.two_term_invoice()
		self.two_term_invoice(side="Payable")
		self.fx.advance()
		self.fx.credit_note(side="Receivable")
		self.seed()
		outcome = self.run_reconcile(full=True)
		self.assertEqual(outcome.status, "done")
		self.assertEqual(outcome.stats.changed, 0)
		self.assertEqual(self.alerts(), [])
		self.assertConsistent()

	def test_order_target_rows_rechecked_not_flagged(self) -> None:
		"""A journal row against an order has no balance owner: the compare cannot place it, the re-read finds no change."""
		party = self.party()
		order = ("Sales Order", f"{self.fx.prefix}-SO-RAW")
		journal = ("Journal Entry", f"{self.fx.prefix}-JE-RAW")
		self.ledger_row(journal, order, D("-50"), party)
		self.seed()
		self.assertGreater(frappe.db.count(DOCTYPE_OPEN_ITEM, {"voucher_no": journal[1]}), 0)
		with patch.object(writer, "apply", wraps=writer.apply) as apply:
			stats = self.reconcile_pairs([party])
		self.assertEqual((stats.differing, stats.changed), (0, 0))
		apply.assert_not_called()  # a re-read that finds equal rows writes nothing
		self.drop_items(voucher_no=journal[1])  # the compare cannot see this: the re-read must
		stats = self.reconcile_pairs([party])
		self.assertEqual(stats.changed, 1)
		self.assertEqual(self.snapshot(), self.expected())
		frappe.db.delete(PLE, {"voucher_no": journal[1]})
		frappe.db.commit()
		stats = self.reconcile_pairs([party])
		self.assertEqual(stats.changed, 1)
		self.assertEqual(self.snapshot(), {})

	def test_payroll_entry_rows_rechecked_not_flagged(self) -> None:
		"""BN-30: v16 nets journal rows onto a Payroll Entry row; the voucher type is not assumed, the compare stays quiet."""
		employee = ("Employee", f"{self.fx.prefix}-EMP-RAW")
		payroll = ("Payroll Entry", f"{self.fx.prefix}-PAY-RAW")
		accrual, bank = (
			("Journal Entry", f"{self.fx.prefix}-JE-ACC"),
			("Journal Entry", f"{self.fx.prefix}-JE-BANK"),
		)
		self.ledger_row(accrual, payroll, D("100"), employee, account_type="Payable")
		self.ledger_row(bank, payroll, D("-60"), employee, account_type="Payable")
		self.seed()
		# v15 AR keeps the journal rows. v16 nets them onto the Payroll Entry.
		expected_vouchers = [accrual, bank] if current_major() == "15" else [payroll]
		rows = frappe.get_all(
			DOCTYPE_OPEN_ITEM,
			filters={"company": self.company, "build_version": BUILD},
			fields=["voucher_type", "voucher_no"],
		)
		self.assertCountEqual([(row.voucher_type, row.voucher_no) for row in rows], expected_vouchers)
		stats = self.reconcile_pairs([employee])
		self.assertEqual((stats.differing, stats.changed), (0, 0))
		self.assertEqual(self.snapshot(), self.expected())
		frappe.db.delete(PLE, {"company": self.company})
		frappe.db.commit()
		stats = self.reconcile_pairs([employee])
		self.assertEqual(self.snapshot(), {})
		# v15 keeps the accrual and payment on separate Journal Entries.
		self.assertEqual(stats.changed, len(expected_vouchers))

	def test_both_directions_are_compared(self) -> None:
		"""Missing (ledger open, no index row) and extra (index row, ledger closed) are both found."""
		party, invoice = self.two_term_invoice(paid=None)
		other = self.invoice(party)
		self.seed()
		self.drop_items(voucher_no=invoice.name)  # missing
		frappe.db.sql(f"UPDATE `tab{PLE}` SET delinked = 1 WHERE voucher_no = %s", (other.name,))  # extra
		frappe.db.commit()
		stats = self.reconcile_pairs([party])
		self.assertEqual(stats.differing, 2)
		self.assertConsistent()


class TestLifecycle(ReconcileCase):
	def test_no_index(self) -> None:
		self.assertEqual(reconcile.run_reconcile(f"{self.fx.prefix}-Nobody").status, "no_index")
		self.set_state(build_version=0)
		self.assertEqual(self.run_reconcile().status, "no_index")

	def test_busy(self) -> None:
		self._patch(reconcile, "writer_lock", side_effect=WriterBusy("held"))
		self.assertEqual(self.run_reconcile().status, "busy")

	def test_company_isolation(self) -> None:
		"""Rows of another company, in the same build, are never read or changed."""
		self.two_term_invoice()
		self.seed()
		other = f"{self.fx.prefix}-Other"
		self.extra_companies.append(other)
		with patch.object(state, "company_exists", return_value=True):
			state.create(other)
		now = frappe.utils.now()
		frappe.db.sql(
			f"INSERT INTO `{ITEM}` (name, creation, modified, modified_by, owner, docstatus, idx, company, "
			"build_version, side, voucher_type, voucher_no, account, party_type, party, term_idx, kind) "
			"VALUES (%s, %s, %s, 'Administrator', 'Administrator', 0, 0, %s, %s, 'Receivable', 'Sales Invoice', "
			"'GHOST', 'A', 'Customer', 'GhostParty', 0, 'term')",
			(uuid4().hex, now, now, other, BUILD),
		)
		frappe.db.commit()
		self.run_reconcile(full=True)
		self.assertEqual(frappe.db.count(DOCTYPE_OPEN_ITEM, {"company": other}), 1)
		self.assertConsistent()

	def test_purged_state_aborts_without_resurrection(self) -> None:
		"""A purge between two chunks: the next chunk stops, no Index State row comes back."""
		self.two_term_invoice()
		self.seed()
		self._patch(reconcile, "CHUNK_START", 1)
		real = reconcile.reconcile_parties

		def purge_then_run(*args, **kwargs):
			frappe.db.sql(f"DELETE FROM `{STATE}` WHERE name = %s", (self.company,))
			frappe.db.commit()
			return real(*args, **kwargs)

		self._patch(reconcile, "reconcile_parties", side_effect=purge_then_run)
		outcome = self.run_reconcile()
		self.assertEqual(outcome.status, "aborted")
		self.assertIsNone(state.get(self.company))


class TestLockPerChunk(ReconcileCase):
	"""RES-M2: the writer lock is taken for one chunk; the pause between two chunks is taken outside it."""

	def seeded_parties(self, count=3):
		for _ in range(count):
			self.two_term_invoice()
		self.seed()
		self._patch(reconcile, "CHUNK_START", 1)
		self._patch(reconcile, "CHUNK_MAX", 1)

	def test_a_delta_can_take_the_lock_between_two_chunks(self) -> None:
		self.seeded_parties()
		self._patch(lock_mod, "LOCK_TIMEOUT_S", 0)
		got = []

		def delta_takes_the_lock(_seconds):
			try:
				with writer_lock(self.company):
					got.append(True)
			except WriterBusy:
				got.append(False)

		self._patch(reconcile.time, "sleep", side_effect=delta_takes_the_lock)
		outcome = self.run_reconcile()
		self.assertEqual(outcome.status, "done")
		self.assertGreaterEqual(len(got), 3)
		self.assertTrue(all(got), got)

	def test_busy_after_a_chunk_goes_on_in_a_new_job(self) -> None:
		self.seeded_parties()
		real, calls = reconcile.writer_lock, []

		def second_grant_is_busy(company):
			calls.append(1)
			if len(calls) == 2:
				raise WriterBusy("held")
			return real(company)

		self._patch(reconcile, "writer_lock", side_effect=second_grant_is_busy)
		enqueue = self._patch(reconcile.jobs, "enqueue_reconcile")
		outcome = self.run_reconcile()
		self.assertEqual(outcome.status, "continue")
		enqueue.assert_called_once_with(self.company, False)
		cursor = state.get(self.company).reconcile_mark["cursor"]
		self.assertEqual(cursor["phase"], "ple")

	def test_open_day_is_rebuilt_in_chunks_with_counts(self) -> None:
		self.two_term_invoice()
		self.seed()
		self._patch(reconcile, "INSERT_CHUNK", 1)
		frappe.db.sql(f"DELETE FROM `{DAY}` WHERE company = %s LIMIT 1", (self.company,))
		frappe.db.sql(
			f"UPDATE `{DAY}` SET item_count = 9 WHERE company = %s ORDER BY name DESC LIMIT 1",
			(self.company,),
		)
		frappe.db.commit()
		outcome = self.run_reconcile(full=True)
		self.assertEqual(outcome.status, "done")
		self.assertEqual(outcome.stats.day_missing, 1)
		self.assertEqual(outcome.stats.day_wrong, 1)
		self.assertConsistent()
		message = self.alerts()[0][2]
		self.assertIn("open_day missing=1 extra=0 wrong=1", message)


class TestOutcomeLine(ReconcileCase):
	"""OPS-M4, OPS-m5, SEC-m4: a line on every way out, one alert with the run totals, a sanitized error."""

	def setUp(self) -> None:
		super().setUp()
		self.line = self._patch(metrics, "metrics_line")

	def outcomes(self) -> list:
		return [call.kwargs["outcome"] for call in self.line.call_args_list if call.args[0] == "reconcile"]

	def test_busy_line(self) -> None:
		self._patch(reconcile, "writer_lock", side_effect=WriterBusy("held"))
		self.run_reconcile()
		self.assertEqual(self.outcomes(), ["busy"])

	def test_no_index_line(self) -> None:
		self.set_state(build_version=0)
		self.run_reconcile()
		self.assertEqual(self.outcomes(), ["no_index"])

	def test_done_line(self) -> None:
		self.two_term_invoice()
		self.seed()
		self.run_reconcile()
		self.assertEqual(self.outcomes(), ["done"])
		self.assertEqual(self.line.call_args.args[1], self.company)

	def test_continue_line(self) -> None:
		self.two_term_invoice()
		self.seed()
		self._patch(reconcile, "CHUNK_START", 1)
		self._patch(reconcile, "CHUNK_MAX", 1)
		self._patch(reconcile, "DELTA_SLICE_S", -1)
		self._patch(reconcile.jobs, "enqueue_reconcile")
		self.run_reconcile()
		self.assertEqual(self.outcomes(), ["continue"])

	def test_lost_line(self) -> None:
		self.two_term_invoice()
		self.seed()
		real = reconcile.reconcile_parties

		def purge_then_run(*args, **kwargs):
			frappe.db.sql(f"DELETE FROM `{STATE}` WHERE name = %s", (self.company,))
			frappe.db.commit()
			return real(*args, **kwargs)

		self._patch(reconcile, "reconcile_parties", side_effect=purge_then_run)
		self.run_reconcile()
		self.assertEqual(self.outcomes(), ["lost"])

	def test_failed_line_and_sanitized_error(self) -> None:
		self.two_term_invoice()
		self.seed()
		secret = f"SELECT name FROM `tabCompany` WHERE name = '{self.company}'"
		self._patch(reconcile, "reconcile_parties", side_effect=RuntimeError(secret))
		frappe.db.commit()
		with self.assertRaises(reconcile.RunFailed) as caught:
			reconcile.run_reconcile(self.company)
		self.assertNotIn(self.company, str(caught.exception))
		self.assertNotIn("SELECT", str(caught.exception))
		self.assertTrue(caught.exception.__suppress_context__)
		self.assertEqual(self.outcomes(), ["failed"])
		self.assertEqual(self.line.call_args.kwargs["error"], "RuntimeError")
		alert = self.queue_alert.call_args.args
		self.assertEqual(alert[0], "rebuild_failed")
		self.assertIn("class=RuntimeError", alert[2])
		self.assertNotIn(self.company, alert[2])

	def test_one_alert_with_the_totals_of_the_run(self) -> None:
		first, _ = self.two_term_invoice()
		second, _ = self.two_term_invoice()
		self.seed()
		self.drop_items(party=first[1])
		self.drop_items(party=second[1])
		self._patch(reconcile, "CHUNK_START", 1)
		self._patch(reconcile, "CHUNK_MAX", 1)
		self.run_reconcile()
		alerts = self.alerts()
		self.assertEqual(len(alerts), 1, "one alert for the run, not one per chunk")
		self.assertIn("vouchers=2", alerts[0][2])
		self.assertIn("differing=2", alerts[0][2])


class TestCompareRules(ReconcileCase):
	def test_empty_side_has_no_window_in_the_repair(self) -> None:
		"""EDG-m1: a side with the empty sentinel (1, 0) is left out of the window, as the delta and the rebuild do."""
		party, invoice = self.two_term_invoice(side="Payable")
		self.seed()  # no window yet
		self.set_state(window_set=1, lmin_receivable=0, lmax_receivable=90, lmin_payable=1, lmax_payable=0)
		self.drop_items(voucher_no=invoice.name)  # the repair must re-read it
		stats = self.reconcile_pairs([party])
		self.assertEqual(stats.changed, 1)
		self.assertEqual(self.snapshot(), self.expected_unwindowed())
		self.assertEqual(frappe.db.count(DOCTYPE_OUTLIER, {"company": self.company}), 0)

	def expected_unwindowed(self) -> dict:
		return {item["name"]: item["row_hash"] for result in self.build_all_with({}) for item in result.items}

	def build_all_with(self, window: dict) -> list:
		results, pending = [], self.voucher_keys()
		while pending:
			closure = voucher_build.closure(self.company, BUILD, pending)
			results.append(voucher_build.build(self.company, BUILD, closure.batch, window))
			pending = closure.overflow
		return results

	def test_exchange_flag_follows_the_journal_voucher_type(self) -> None:
		"""EDG-m3: only a journal of an exchange type is open with a zero account side, not any journal."""
		differ = reconcile._Differ(self.company, BUILD, [])
		party = ("Customer", "P")
		totals = {
			("Journal Entry", "JE-EXCHANGE", "A", *party): [D("5"), D("0")],
			("Journal Entry", "JE-PLAIN", "A", *party): [D("5"), D("0")],
			("Sales Invoice", "SINV", "A", *party): [D("5"), D("0")],
		}
		kinds = {"JE-EXCHANGE": "Exchange Gain Or Loss", "JE-PLAIN": "Journal Entry"}
		with patch.object(ledger_reads, "journal_voucher_types", return_value=kinds):
			expected = differ._open(totals)
		self.assertEqual(set(expected), {("Journal Entry", "JE-EXCHANGE", "A", *party)})
