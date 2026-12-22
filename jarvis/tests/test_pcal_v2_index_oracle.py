"""R1a-AC150: index scenario and oracle suite (design SC5, 4.3, K-48; plan T15; BN-1, BN-20, BN-30, BN-32, BN-33).

Every C5 fixture builds real, submitted ERPNext vouchers in a fixture company of its own. The index is filled
by the real first fill (`rebuild`), changed by one real delta (`delta`) and checked by one real full reconcile.
At each stage the open amounts of the index are compared with the live AR / AP report, called directly
(`ReceivablePayableReport(filters).run(args)`, never `Report.execute_script_report`): terms OFF per voucher,
terms ON per term. Per voucher there is no divergence. Per term the only differences allowed are the named
classes of 4.3 (`EXPECTED_DIFF_CLASSES`). Both immutable-ledger modes run (one class each).

The slices run on the writer lock's own connection, so the rows are committed. They carry the `_JPC2_` prefix
and every class deletes its own company in a class cleanup. A company filter is in every read, so rows left by
other (killed) runs never matter. No test starts a worker: `frappe.enqueue` is replaced by a recorder.

Run: bench --site test_jarvis run-tests --module jarvis.tests.test_pcal_v2_index_oracle
"""

import importlib
import traceback
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from unittest import TestCase
from unittest.mock import MagicMock, patch
from uuid import uuid4

import frappe
from frappe.utils import add_days, getdate

from jarvis.payment_calendar.open_index import delta, jobs, metrics, rebuild, reconcile, state, voucher_build
from jarvis.payment_calendar.open_index import lock as lock_mod
from jarvis.payment_calendar.open_index.constants import (
	ADJUSTMENT_KINDS,
	DOCTYPE_BOOK_MONTH,
	DOCTYPE_BUILD_SUMMARY,
	DOCTYPE_CANDIDATE,
	DOCTYPE_OPEN_DAY,
	DOCTYPE_OPEN_ITEM,
	DOCTYPE_OUTLIER,
	DOCTYPE_STATE,
	INVOICE_DOCTYPE,
	SIDES,
)
from jarvis.tests.payment_calendar_fixtures import require_calendar_test_site
from jarvis.tests.pcal_v2_fixtures import V2Fixtures
from jarvis.tests.pcal_v2_r0a_probe import NAMED_HINTS

D = Decimal
PREFIX = "_JPC2_or"
ITEM = f"tab{DOCTYPE_OPEN_ITEM}"
DAY = f"tab{DOCTYPE_OPEN_DAY}"
OUTLIER = f"tab{DOCTYPE_OUTLIER}"
STATE = f"tab{DOCTYPE_STATE}"
BOOK = f"tab{DOCTYPE_BOOK_MONTH}"
CANDIDATE = f"tab{DOCTYPE_CANDIDATE}"
SUMMARY = f"tab{DOCTYPE_BUILD_SUMMARY}"
PLE = "Payment Ledger Entry"
INVOICES = frozenset(INVOICE_DOCTYPE.values())
TERM_KINDS = ("term", "due")
STAGES = ("fill", "delta")

# The named divergence classes of 4.3 (per term only; per voucher there is none). The names are the ones of the
# R0a exactness report (`.claude/workflow/r0a/exactness.md`) and of the probe, in the same order:
#   write_off, advance: AR takes the write-off / advance off the term a second time;
#   own_settlement:     the invoice settles part of itself in its own ledger rows (is_paid, POS, withholding);
#   basis_residual:     the schedule does not add up to the invoiced amount (rounding, foreign-currency schedule).
EXPECTED_DIFF_CLASSES = ("write_off", "advance", "own_settlement", "basis_residual")

AR_ARGS = {
	"Receivable": {"account_type": "Receivable", "naming_by": ["Selling Settings", "cust_master_name"]},
	"Payable": {"account_type": "Payable", "naming_by": ["Buying Settings", "supp_master_name"]},
}
AR_FIELDS = (
	"voucher_type",
	"voucher_no",
	"party",
	"party_account",
	"due_date",
	"outstanding",
	"outstanding_in_account_currency",
)

# Adjustment kinds (O28-3) of the rows of each fixture after the first fill. A fixture that is not listed has none.
ADJUSTMENTS_AFTER_FILL = {
	"pe_unallocated_receive": ["unallocated_payment"],
	"pe_unallocated_pay": ["unallocated_payment"],
	"cancel_unlink": ["unallocated_payment"],  # the payment keeps its money when the invoice is cancelled
	"unreconcile_payment": ["unallocated_payment"],
	"credit_note_standalone": ["return"],
	"credit_note_update_self": ["return"],
	"advance_so": ["advance"],
	"fx_revaluation": ["exchange_adjustment"],
}
# What the one delta changes (an unreconcile frees the payment of a paid invoice).
ADJUSTMENTS_AFTER_DELTA = {**ADJUSTMENTS_AFTER_FILL, "si_fully_paid": ["unallocated_payment"]}


# ---- reads ------------------------------------------------------------------------------------------------


def _fresh() -> None:
	"""Commit what the test wrote, then start a new snapshot: the slices committed on other connections."""
	frappe.db.commit()
	frappe.db.rollback()


def _money(value, precision: int) -> Decimal:
	"""A report float or an index Decimal at the site precision, half up (the report rounds with `flt`)."""
	return Decimal(str(0 if value is None else value)).quantize(
		Decimal(1).scaleb(-precision), rounding=ROUND_HALF_UP
	)


def _items(company: str, build_version: int) -> list[dict]:
	_fresh()
	rows = frappe.db.sql(
		"SELECT side, voucher_type, voucher_no, account, party, kind, adjustment_kind, term_idx, due_date, "
		"CAST(open_company AS CHAR) AS open_company, CAST(open_account AS CHAR) AS open_account "
		f"FROM `{ITEM}` WHERE company = %s AND build_version = %s",
		(company, build_version),
		as_dict=True,
	)
	for row in rows:
		row.open_company, row.open_account = D(row.open_company), D(row.open_account)
	return rows


def _signature(company: str, build_version: int) -> dict:
	"""Items, outliers and Open Day rows of one build, without the build version: two builds compare equal."""
	_fresh()
	query = lambda sql: sorted(frappe.db.sql(sql, (company, build_version)))  # noqa: E731
	return {
		"items": query(
			"SELECT side, voucher_type, voucher_no, account, party, term_idx, kind, IFNULL(adjustment_kind, ''), "
			f"row_hash FROM `{ITEM}` WHERE company = %s AND build_version = %s"
		),
		"outliers": query(
			"SELECT side, invoice, term_idx, due_date, posting_date "
			f"FROM `{OUTLIER}` WHERE company = %s AND build_version = %s"
		),
		"days": query(
			"SELECT side, date_basis, day, kind, CAST(open_company AS CHAR), item_count, voucher_count "
			f"FROM `{DAY}` WHERE company = %s AND build_version = %s"
		),
	}


def _current_build(company: str) -> int:
	_fresh()
	row = state.get(company)
	return row.build_version if row else 0


def _ar_rows(company: str, side: str, per_term: bool, report_date) -> list[dict]:
	"""The data rows of the live AR / AP report; the class itself, never `Report.execute_script_report`."""
	from erpnext.accounts.report.accounts_receivable.accounts_receivable import ReceivablePayableReport

	filters = {
		"company": company,
		"report_date": report_date,
		"based_on_payment_terms": int(per_term),
		"ageing_based_on": "Due Date",
		"range": "30,60,90,120",
		"group_by_party": 0,
		"ignore_accounts": 0,
	}
	data = ReceivablePayableReport(filters).run(dict(AR_ARGS[side]))[1]
	return [{name: row.get(name) for name in AR_FIELDS} for row in data if row.get("voucher_no")]


def _term_day(value, voucher_type: str) -> str:
	"""The due day of a term. The report gives a non-invoice voucher no due date (the index uses its posting date)."""
	return str(getdate(value)) if value and voucher_type in INVOICES else ""


@dataclass
class Snapshot:
	"""The index and the report at one moment, in comparable shapes (company currency, site precision)."""

	precision: int
	items: list[dict]
	ar_voucher: dict = field(
		default_factory=dict
	)  # (type, no, account, party) -> (company, account currency)
	ar_term: dict = field(default_factory=dict)  # (type, no, account, party, due day) -> open > 0
	ledger: dict = field(default_factory=dict)  # side -> sum of the active ledger rows, sign of the report
	index_voucher: dict = field(default_factory=dict)
	index_term: dict = field(default_factory=dict)


def _snapshot(company: str) -> Snapshot:
	"""The index (current build) and the report (terms OFF and ON, both sides) of the whole company."""
	precision = voucher_build.precisions(company)[0]
	snap = Snapshot(precision, _items(company, _current_build(company)))
	report_date = getdate()
	voucher = defaultdict(lambda: [D(0), D(0)])
	term = defaultdict(D)
	for side in SIDES:
		for row in _ar_rows(company, side, False, report_date):
			total = voucher[(row["voucher_type"], row["voucher_no"], row["party_account"], row["party"])]
			total[0] += _money(row["outstanding"], precision)
			total[1] += _money(row["outstanding_in_account_currency"], precision)
		for row in _ar_rows(company, side, True, report_date):
			amount = _money(row["outstanding"], precision)
			if amount > 0:
				key = (row["voucher_type"], row["voucher_no"], row["party_account"], row["party"])
				term[(*key, _term_day(row["due_date"], row["voucher_type"]))] += amount
	snap.ar_voucher = {key: tuple(value) for key, value in voucher.items()}
	snap.ar_term = dict(term)
	index_voucher = defaultdict(lambda: [D(0), D(0)])
	index_term = defaultdict(D)
	for item in snap.items:
		key = (item.voucher_type, item.voucher_no, item.account, item.party)
		index_voucher[key][0] += item.open_company
		index_voucher[key][1] += item.open_account
		amount = _money(item.open_company, precision)
		if (
			(item.kind in TERM_KINDS or item.voucher_type not in INVOICES)
			and item.kind != "breach"
			and amount > 0
		):
			index_term[(*key, _term_day(item.due_date, item.voucher_type))] += amount
	snap.index_voucher = {
		key: tuple(_money(amount, precision) for amount in value) for key, value in index_voucher.items()
	}
	snap.index_term = dict(index_term)
	for side, total in frappe.db.sql(
		"SELECT account_type, SUM(amount) FROM `tabPayment Ledger Entry` WHERE company = %s AND delinked = 0 "
		"AND account_type IN ('Receivable', 'Payable') GROUP BY account_type",
		(company,),
	):
		snap.ledger[side] = _money(total, precision)  # PLE amounts have the sign of the report on both sides
	return snap


# ---- the comparison ---------------------------------------------------------------------------------------


def voucher_diffs(snap: Snapshot, members: set | None = None) -> list[dict]:
	"""Per voucher (terms OFF), company and account currency: any difference is a failure (no divergence)."""
	zero = (D(0), D(0))
	found = []
	for key in sorted(set(snap.ar_voucher) | set(snap.index_voucher)):
		if members is not None and key[:2] not in members:
			continue
		reported, indexed = snap.ar_voucher.get(key, zero), snap.index_voucher.get(key, zero)
		if reported != indexed:
			found.append({"key": key, "ar": reported, "index": indexed})
	return found


def term_diffs(snap: Snapshot, members: set | None = None) -> list[dict]:
	"""Per term (terms ON): every difference, to be classified by `classify`."""
	found = []
	for key in sorted(set(snap.ar_term) | set(snap.index_term)):
		if members is not None and key[:2] not in members:
			continue
		reported, indexed = snap.ar_term.get(key, D(0)), snap.index_term.get(key, D(0))
		if reported != indexed:
			found.append({"key": key, "ar": reported, "index": indexed})
	return found


def classify(company: str, diff: dict, precision: int) -> tuple[str, ...]:
	"""The named classes (4.3) that explain a per-term difference of one voucher; an empty tuple = unexplained."""
	voucher_type, voucher_no = diff["key"][:2]
	if voucher_type not in INVOICES:
		return ()
	doc = frappe.get_doc(voucher_type, voucher_no)
	classes = []
	if doc.base_write_off_amount:
		classes.append("write_off")
	if doc.total_advance:
		classes.append("advance")
	# The invoice's own ledger rows that settle it: the invoice itself is positive on both sides.
	own = frappe.db.sql(
		"SELECT COUNT(*) FROM `tabPayment Ledger Entry` WHERE company = %s AND voucher_type = %s "
		"AND voucher_no = %s AND delinked = 0 AND amount < 0",
		(company, voucher_type, voucher_no),
	)[0][0]
	if own:
		classes.append("own_settlement")
	total = (
		doc.base_rounded_total
		if doc.base_rounding_adjustment and doc.base_rounded_total
		else doc.base_grand_total
	)
	scheduled = sum((D(str(row.base_payment_amount)) for row in doc.payment_schedule), D(0))
	if doc.payment_schedule and abs(
		D(str(total)) - D(str(doc.base_write_off_amount)) - D(str(doc.total_advance)) - scheduled
	) >= D(1).scaleb(-precision):
		classes.append("basis_residual")
	return tuple(classes)


def balance_problems(snap: Snapshot) -> list[str]:
	"""The invariant "open terms + surplus = balance", and what a clean index never holds."""
	problems = []
	for item in snap.items:
		if item.kind == "breach":
			problems.append(f"breach row on {item.voucher_type} {item.voucher_no}")
		if item.kind in TERM_KINDS and item.open_company <= 0:
			problems.append(f"{item.kind} row with open <= 0 on {item.voucher_type} {item.voucher_no}")
		if (item.kind == "adjustment") != bool(item.adjustment_kind):
			problems.append(
				f"adjustment_kind {item.adjustment_kind!r} on a {item.kind} row of {item.voucher_no}"
			)
		if item.adjustment_kind and item.adjustment_kind not in ADJUSTMENT_KINDS:
			problems.append(f"unknown adjustment_kind {item.adjustment_kind!r}")
	for side in SIDES:
		indexed = sum(
			(_money(item.open_company, snap.precision) for item in snap.items if item.side == side), D(0)
		)
		if indexed != snap.ledger.get(side, D(0)):
			problems.append(f"{side}: index {indexed} != active ledger {snap.ledger.get(side, D(0))}")
	return problems


def adjustment_kinds(snap: Snapshot, members: set) -> list[str]:
	return sorted(
		item.adjustment_kind
		for item in snap.items
		if item.kind == "adjustment" and (item.voucher_type, item.voucher_no) in members
	)


# ---- the scenarios ----------------------------------------------------------------------------------------


class Scenarios:
	"""The C5 fixtures of the oracle: name -> the documents that make it up (the builders submit them)."""

	def __init__(self, fx: V2Fixtures):
		self.fx = fx
		self.docs: dict[str, list] = {}
		self.errors: dict[str, str] = {}

	def build(self, names=None) -> None:
		"""Build each fixture in a savepoint of its own: a builder that fails fails only its own test."""
		for name in names or self.NAMES:
			frappe.db.savepoint("pcal_oracle")
			try:
				self.docs[name] = [doc for doc in getattr(self, f"_{name}")() if doc is not None]
			except Exception:
				frappe.db.rollback(save_point="pcal_oracle")
				self.errors[name] = traceback.format_exc()

	NAMES = (
		"si_two_terms",
		"si_term_paid",
		"si_fully_paid",
		"si_to_cancel",
		"pi_two_terms",
		"pi_term_paid",
		"pe_unallocated_receive",
		"pe_unallocated_pay",
		"je_two_parties",
		"credit_note_standalone",
		"credit_note_against",
		"credit_note_update_self",
		"debit_note_against",
		"write_off_pi",
		"advance_so",
		"fx_revaluation",
		"pos_consolidation",
		"opening_si",
		"opening_pi",
		"paid_pi",
		"on_hold_pi",
		"expense_claim",
		"unreconcile_payment",
		"cancel_unlink",
		"cancelled_si",
	)

	def members(self, name: str) -> set:
		return {(doc.doctype, doc.name) for doc in self.docs.get(name, ())}

	def _first_term(self, invoice) -> str:
		return invoice.payment_schedule[0].payment_term

	def _si_two_terms(self):
		return [self.fx.invoice(amount=D("100"), terms=2)]

	def _si_term_paid(self):
		invoice = self.fx.invoice(amount=D("100"), terms=2)
		return [invoice, self.fx.payment_entry(invoice, amount=D("25"), term=self._first_term(invoice))]

	def _si_fully_paid(self):
		invoice = self.fx.invoice(amount=D("100"), terms=0)
		return [invoice, self.fx.payment_entry(invoice, amount=D("100"))]

	def _si_to_cancel(self):
		return [self.fx.invoice(amount=D("60"), terms=2)]

	def _pi_two_terms(self):
		return [self.fx.invoice(side="Payable", amount=D("100"), terms=2)]

	def _pi_term_paid(self):
		invoice = self.fx.invoice(side="Payable", amount=D("100"), terms=2)
		return [invoice, self.fx.payment_entry(invoice, amount=D("25"), term=self._first_term(invoice))]

	def _pe_unallocated_receive(self):
		return [self.fx.payment_entry(amount=D("30"), side="Receivable")]

	def _pe_unallocated_pay(self):
		return [self.fx.payment_entry(amount=D("30"), side="Payable")]

	def _je_two_parties(self):
		return [self.fx.journal_entry(D("100"))]

	def _credit_note_standalone(self):
		return [self.fx.credit_note(side="Receivable", amount=D("20"))]

	def _credit_note_against(self):
		invoice = self.fx.invoice(amount=D("100"), terms=2)
		return [invoice, self.fx.credit_note(invoice, amount=D("20"))]

	def _credit_note_update_self(self):
		invoice = self.fx.invoice(amount=D("100"), terms=2)
		return [invoice, self.fx.credit_note(invoice, amount=D("20"), update_outstanding_for_self=True)]

	def _debit_note_against(self):
		invoice = self.fx.invoice(side="Payable", amount=D("100"), terms=2)
		return [invoice, self.fx.credit_note(invoice, amount=D("20"))]

	def _write_off_pi(self):
		return [self.fx.write_off_invoice(D("5"))]

	def _advance_so(self):
		order, payment = self.fx.advance(D("25"))
		return [order, payment]

	def _fx_revaluation(self):
		invoice, revaluation, journal = self.fx.fx_revaluation()
		return [invoice, revaluation, journal]

	def _pos_consolidation(self):
		pos_invoice, invoice = self.fx.pos_consolidation()
		return [pos_invoice, invoice]

	def _opening_si(self):
		return [self.fx.opening_invoice(side="Receivable")]

	def _opening_pi(self):
		return [self.fx.opening_invoice(side="Payable")]

	def _paid_pi(self):
		return [self.fx.paid_purchase_invoice()]

	def _on_hold_pi(self):
		return [self.fx.on_hold_purchase_invoice()]

	def _expense_claim(self):
		made = self.fx.expense_claim()  # None without hrms: the test asserts it
		return list(made) if made else []

	def _unreconcile_payment(self):
		invoice = self.fx.invoice(amount=D("100"), terms=0)
		payment = self.fx.payment_entry(invoice, amount=D("100"))
		return [invoice, payment, self.fx.unreconcile_payment(payment)]

	def _cancel_unlink(self):
		invoice = self.fx.invoice(amount=D("100"), terms=2)
		payment = self.fx.payment_entry(invoice, amount=D("25"), term=self._first_term(invoice))
		return [invoice, payment, self.fx.cancel_with_payment_unlink(invoice)]

	def _cancelled_si(self):
		return [self.fx.invoice(amount=D("40"), terms=2).cancel().reload()]

	# -- what the one delta changes (after the first fill) --------------------------------------

	DELTA_NAMES = (
		"delta_payment",
		"delta_new_invoices",
		"delta_debit_note",
		"delta_cancel",
		"delta_unreconcile",
	)

	def apply_delta_changes(self) -> None:
		self.build(self.DELTA_NAMES)

	def _delta_payment(self):
		invoice = self.docs["si_two_terms"][0]
		term = invoice.payment_schedule[1].payment_term
		return [self.fx.payment_entry(invoice, amount=D("40"), term=term)]

	def _delta_new_invoices(self):
		return [
			self.fx.invoice(amount=D("60"), terms=3),
			self.fx.invoice(side="Payable", amount=D("60"), terms=3),
		]

	def _delta_debit_note(self):
		return [self.fx.credit_note(self.docs["pi_two_terms"][0], amount=D("10"))]

	def _delta_cancel(self):
		return [self.docs["si_to_cancel"][0].reload().cancel().reload()]

	def _delta_unreconcile(self):
		return [self.fx.unreconcile_payment(self.docs["si_fully_paid"][1].reload())]


# ---- the base of the oracle classes -----------------------------------------------------------------------


def _wipe(*companies: str) -> None:
	"""Every index row of the companies (committed). A company filter only: other runs' rows are left alone."""
	frappe.db.rollback()
	for company in companies:
		for table in (ITEM, DAY, OUTLIER, BOOK, CANDIDATE, SUMMARY):
			frappe.db.sql(f"DELETE FROM `{table}` WHERE company = %s", (company,))  # nosemgrep
		frappe.db.sql(f"DELETE FROM `{STATE}` WHERE name = %s", (company,))  # nosemgrep
	frappe.db.commit()


def _first_fill(company: str) -> None:
	"""The real first fill: start, every slice, the replay and the flip."""
	assert rebuild.start_rebuild(company, "first_fill"), "the first fill did not start"
	for _ in range(40):
		_fresh()
		outcome = rebuild.run_rebuild_slice(company, state.get(company).building_version)
		if outcome == rebuild.FLIPPED:
			return
		assert outcome in (rebuild.CONTINUE, rebuild.REPLAY), f"first fill slice returned {outcome!r}"
	raise AssertionError("the first fill did not flip")


def _run_delta(company: str) -> list[str]:
	statuses = []
	for _ in range(10):
		_fresh()
		statuses.append(delta.run_delta(company).status)
		if statuses[-1] != "continue":
			return statuses
	return statuses


def _full_reconcile(company: str) -> tuple[str, reconcile.ReconcileStats]:
	"""Run slices of the full reconcile to its end; return the last status and the summed stats."""
	total = reconcile.ReconcileStats()
	status = ""
	for _ in range(20):
		_fresh()
		outcome = reconcile.run_reconcile(company, full=True)
		total.add(outcome.stats)
		status = outcome.status
		if status != "continue":
			break
	return status, total


class OracleBase:
	"""Class setup shared by the oracle classes: patches, company, stages. Tests live in `OracleChecks`."""

	IMMUTABLE = False

	@classmethod
	def start_patches(cls) -> None:
		cls.enqueue = MagicMock(return_value="job")
		cls.alerts = MagicMock()
		for patcher in (
			patch.object(frappe, "enqueue", cls.enqueue),
			patch.object(lock_mod, "LOCK_TIMEOUT_S", 0),
			patch.object(rebuild, "SLOT_RETRY_S", 0),
			patch.object(reconcile, "RECONCILE_PAUSE_S", 0),
			patch.object(metrics, "queue_alert", cls.alerts),
			patch.object(metrics, "flush_alerts"),
		):
			patcher.start()
			cls.addClassCleanup(patcher.stop)

	@classmethod
	def open_company(cls, tag: str, fixture=V2Fixtures) -> None:
		require_calendar_test_site()
		frappe.set_user("Administrator")
		cls.fx = fixture(f"{PREFIX}{tag}{uuid4().hex[:8]}")
		cls.company = cls.fx.company
		cls.addClassCleanup(cls.close_company)
		cls.start_patches()

	@classmethod
	def close_company(cls) -> None:
		frappe.db.rollback()
		_wipe(cls.company)
		cls.fx.cleanup()
		frappe.db.commit()


class OracleChecks:
	"""The tests of the two ledger modes. `setUpClass` of the subclass builds `scenarios` and `snap`."""

	def members(self, name: str) -> set:
		return self.scenarios.members(name)

	def assert_built(self, name: str) -> None:
		self.assertNotIn(name, self.scenarios.errors, self.scenarios.errors.get(name))

	def check_oracle(self, name: str) -> None:
		"""One fixture, both stages: per voucher exact, per term only the named classes, adjustment kinds."""
		self.assert_built(name)
		members = self.members(name)
		if name == "expense_claim" and "hrms" not in frappe.get_installed_apps():
			self.assertIsNone(
				self.fx.expense_claim()
			)  # no hrms: the builder says so, nothing else to compare
			return
		self.assertTrue(members, f"{name} built nothing")
		for stage in STAGES:
			snap = self.snaps[stage]
			with self.subTest(stage=stage):
				self.assertEqual(
					voucher_diffs(snap, members), [], "per voucher the index equals AR (terms OFF)"
				)
				for diff in term_diffs(snap, members):
					classes = classify(self.company, diff, snap.precision)
					self.assertTrue(
						set(classes) & set(EXPECTED_DIFF_CLASSES), f"unexplained per-term diff {diff}"
					)
				expected = (ADJUSTMENTS_AFTER_FILL if stage == "fill" else ADJUSTMENTS_AFTER_DELTA).get(
					name, []
				)
				self.assertEqual(adjustment_kinds(snap, members), sorted(expected), "adjustment_kind per row")

	# -- the list of tests of the plan -------------------------------------------------------------

	def test_invariant_all_fixtures(self):
		"""Open terms + surplus = balance, on every voucher of the company, at both stages; no breach row."""
		for stage in STAGES:
			with self.subTest(stage=stage):
				snap = self.snaps[stage]
				self.assertGreater(len(snap.items), 20)
				self.assertEqual(voucher_diffs(snap), [])
				self.assertEqual(balance_problems(snap), [])

	def test_reconcile_zero_after_all(self):
		status, stats = self.reconciled
		self.assertEqual(status, "done")
		self.assertEqual((stats.differing, stats.changed, stats.open_days), (0, 0, 0))
		mismatch = [call for call in self.alerts.call_args_list if call.args[0] == "reconcile_mismatch"]
		self.assertEqual(mismatch, [])
		self.assertEqual(self.signature_after_reconcile, self.signature_after_delta)  # it repaired nothing

	def test_first_fill_equals_reconcile_result(self):
		"""BN-32: the rows of the first fill equal what the full reconcile builds from the ledger alone."""
		status, stats = self.rebuilt_by_reconcile
		self.assertEqual(status, "done")
		self.assertGreater(stats.changed, 0)
		for part in ("items", "outliers", "days"):
			with self.subTest(part=part):
				self.assertEqual(self.signature_after_reconcile_fill[part], self.signature_fill[part])

	def test_divergence_classes_listed(self):
		"""The expected-diff list carries the names of the exactness report; every observed diff is named."""
		self.assertEqual(EXPECTED_DIFF_CLASSES, tuple(NAMED_HINTS))
		self.assertTrue({"basis_residual", "own_settlement"} <= set(EXPECTED_DIFF_CLASSES))
		# The expected-diff fixture: a write-off invoice settles part of itself in its own ledger rows.
		write_off = self.scenarios.members("write_off_pi")
		self.assertTrue(
			any(key[:2] in write_off and "own_settlement" in classes for _, key, classes in self.diffs),
			"the write-off fixture shows the own_settlement class",
		)
		for stage, key, classes in self.diffs:
			self.assertTrue(set(classes) & set(EXPECTED_DIFF_CLASSES), (stage, key))

	def test_every_job_target_resolves(self):
		"""BN-8: T10-T13 are merged, so no job path is left pending."""
		for path in jobs.METHODS.values():
			module, _, name = path.rpartition(".")
			self.assertTrue(callable(getattr(importlib.import_module(module), name, None)), path)

	def test_every_fixture_has_a_test(self):
		"""One `test_oracle_<fixture>` per fixture name, so a new builder cannot join without a check."""
		for name in Scenarios.NAMES:
			self.assertTrue(hasattr(self, f"test_oracle_{name}"), name)


def _oracle_test(name: str):
	def test(self):
		self.check_oracle(name)

	test.__name__ = f"test_oracle_{name}"
	test.__doc__ = f"Fixture {name}: the index against AR after the first fill and after one delta."
	return test


for _name in Scenarios.NAMES:
	setattr(OracleChecks, f"test_oracle_{_name}", _oracle_test(_name))


class OracleLedgerCase(OracleBase, OracleChecks, TestCase):
	"""Every fixture with the immutable ledger OFF (the cancel of a voucher marks its rows `delinked`)."""

	IMMUTABLE = False
	tag = "m"

	@classmethod
	def setUpClass(cls) -> None:
		super().setUpClass()
		cls.open_company(cls.tag)
		cls.scenarios = Scenarios(cls.fx)
		with cls.fx.immutable_ledger(cls.IMMUTABLE):
			cls.scenarios.build()
		frappe.db.commit()
		_first_fill(cls.company)
		snap_fill = _snapshot(cls.company)
		cls.signature_fill = _signature(cls.company, _current_build(cls.company))
		cls.rebuild_from_ledger_only()
		with cls.fx.immutable_ledger(cls.IMMUTABLE):
			cls.scenarios.apply_delta_changes()
		frappe.db.commit()
		cls.delta_statuses = _run_delta(cls.company)
		cls.snaps = {"fill": snap_fill, "delta": _snapshot(cls.company)}
		cls.diffs = [  # (stage, key, named classes) of every per-term difference of the company
			(stage, diff["key"], classify(cls.company, diff, snap.precision))
			for stage, snap in cls.snaps.items()
			for diff in term_diffs(snap)
		]
		cls.signature_after_delta = _signature(cls.company, _current_build(cls.company))
		cls.alerts.reset_mock()
		cls.reconciled = _full_reconcile(cls.company)
		cls.signature_after_reconcile = _signature(cls.company, _current_build(cls.company))

	@classmethod
	def rebuild_from_ledger_only(cls) -> None:
		"""Delete every row of the current build, run the full reconcile, keep what it built (BN-32)."""
		build = _current_build(cls.company)
		for table in (ITEM, DAY, OUTLIER):
			frappe.db.sql(
				f"DELETE FROM `{table}` WHERE company = %s AND build_version = %s", (cls.company, build)
			)  # nosemgrep
		frappe.db.commit()
		cls.rebuilt_by_reconcile = _full_reconcile(cls.company)
		cls.signature_after_reconcile_fill = _signature(cls.company, build)

	def test_delta_ran_to_its_end(self):
		self.assertEqual(self.delta_statuses[-1], "done", self.delta_statuses)


class OracleImmutableLedgerCase(OracleLedgerCase):
	"""The same fixtures with the immutable ledger ON: a cancel adds reversal rows with `delinked = 0`."""

	IMMUTABLE = True
	tag = "i"


class EmployeeReceivableCase(OracleBase, TestCase):
	tag = "employee"

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.open_company(cls.tag)

	def setUp(self):
		settings = "Accounts Settings"
		field = "enable_immutable_ledger"
		previous = frappe.db.get_single_value(settings, field, cache=False)
		self.addCleanup(self.restore_immutable_ledger, previous)
		frappe.db.set_single_value(settings, field, int(self.IMMUTABLE), update_modified=False)

	@staticmethod
	def restore_immutable_ledger(previous):
		# The test commits the override. Roll back unfinished work before committing the restore.
		frappe.db.rollback()
		frappe.db.set_single_value(
			"Accounts Settings", "enable_immutable_ledger", previous, update_modified=False
		)
		frappe.db.commit()

	def test_employee_advances_stay_out_of_receivable(self):
		from jarvis.tests.pcal_v2_hr_fixtures import (
			advance_payment,
			advance_settled_claim,
			employee,
		)

		fx = self.fx
		worker = employee(fx)
		claim, advance = advance_settled_claim(fx, worker)
		invoice = fx.invoice(terms=0)
		frappe.db.commit()
		_first_fill(self.company)
		self.assert_report_parity(claim, invoice.name)

		advance_payment(fx, worker, advance, suffix="AdvanceDelta")
		frappe.db.commit()
		self.assertEqual(_run_delta(self.company)[-1], "done")
		self.assert_report_parity(claim, invoice.name)

		status, stats = _full_reconcile(self.company)
		self.assertEqual(status, "done")
		self.assertEqual((stats.differing, stats.reread, stats.changed), (0, 0, 0))
		self.assert_report_parity(claim, invoice.name)

	def assert_report_parity(self, claim, invoice):
		build = _current_build(self.company)
		self.assertFalse(
			frappe.db.sql(
				f"""SELECT name FROM `{ITEM}` WHERE company = %s AND build_version = %s
				AND side = 'Receivable' AND IFNULL(party_type, 'Employee') = 'Employee'""",
				(self.company, build),
			)
		)
		indexed = _items(self.company, build)
		for side, expected_name in (("Receivable", invoice), ("Payable", claim)):
			actual = defaultdict(Decimal)
			for row in indexed:
				if row.side == side:
					actual[(row.voucher_type, row.voucher_no, row.party)] += row.open_company
			expected = defaultdict(Decimal)
			for row in _ar_rows(self.company, side, False, self.fx.today):
				expected[(row["voucher_type"], row["voucher_no"], row["party"])] += D(str(row["outstanding"]))
			self.assertIn(expected_name, {key[1] for key in expected})
			if side == "Payable":
				self.assertEqual(sum(amount for key, amount in expected.items() if key[1] == claim), D(100))
			self.assertEqual(dict(actual), dict(expected), side)


class EmployeeReceivableImmutableCase(EmployeeReceivableCase):
	IMMUTABLE = True
	tag = "employeeImmutable"


# ---- K-48: invoices that write no ledger row ------------------------------------------------------------


class K48Case(OracleBase, TestCase):
	"""Zero-total invoices and internal transfers within the company give no Open Item and no Outlier row.

	ERPNext writes no ledger row for these invoices, and the index is built from the ledger. C5 sets the
	internal flag AFTER the submit, so its `same_company` invoice keeps the rows ERPNext wrote before the flag
	(a legacy header): the index then equals the report for it, and it still has no Outlier row (K-44). The
	invoice `no_ledger` models what ERPNext writes today: the same header and no ledger row.
	"""

	NO_ROWS = ("zero", "zero_return", "no_ledger")
	KEPT = ("other_company", "null", "empty")

	@classmethod
	def setUpClass(cls) -> None:
		super().setUpClass()
		cls.open_company("k48")
		cls.cases = {}
		for side in SIDES:
			for _ in range(4):  # the usual lag: the window is these 10 days, so a lag of 700 is an outlier
				cls.fx.invoice(side=side, terms=0)
			cases = cls.fx.k48_invoices(side=side)
			cases["no_ledger"] = cls.no_ledger_invoice(side)
			for invoice in cases.values():
				cls.move_due_date(invoice, add_days(invoice.posting_date, 700))
			cls.cases[side] = cases
		frappe.db.commit()
		_first_fill(cls.company)
		cls.snap = _snapshot(cls.company)
		cls.build = _current_build(cls.company)
		cls.alerts.reset_mock()
		cls.reconciled = _full_reconcile(cls.company)

	@classmethod
	def no_ledger_invoice(cls, side: str):
		"""An internal invoice within the company as ERPNext writes it today: no ledger row."""
		invoice = cls.fx.invoice(side=side, terms=0)
		flag = "is_internal_customer" if side == "Receivable" else "is_internal_supplier"
		frappe.db.set_value(invoice.doctype, invoice.name, {flag: 1, "represents_company": cls.company})
		frappe.db.delete(
			PLE, {"company": cls.company, "voucher_type": invoice.doctype, "voucher_no": invoice.name}
		)
		return invoice.reload()

	@classmethod
	def move_due_date(cls, invoice, due) -> None:
		frappe.db.set_value(invoice.doctype, invoice.name, "due_date", due)
		frappe.db.set_value("Payment Schedule", {"parent": invoice.name}, "due_date", due)
		frappe.db.set_value(PLE, {"voucher_no": invoice.name, "company": cls.company}, "due_date", due)

	def names(self, keys) -> set:
		return {self.cases[side][key].name for side in SIDES for key in keys}

	def outlier_invoices(self) -> set:
		_fresh()
		return {
			row[0]
			for row in frappe.db.sql(
				f"SELECT invoice FROM `{OUTLIER}` WHERE company = %s AND build_version = %s",
				(self.company, self.build),
			)
		}

	def test_invoices_without_ledger_rows_have_no_open_item(self):
		indexed = {item.voucher_no for item in self.snap.items}
		no_rows = self.names(self.NO_ROWS)
		self.assertEqual(len(no_rows), 6)
		self.assertFalse(indexed & no_rows)

	def test_excluded_invoices_have_no_outlier_row(self):
		outliers = self.outlier_invoices()
		self.assertFalse(outliers & self.names((*self.NO_ROWS, "same_company")))
		self.assertEqual(
			outliers, self.names(self.KEPT)
		)  # the control: kept invoices with a far due date are outliers

	def test_kept_and_legacy_invoices_equal_the_report(self):
		members = {
			(self.cases[side][key].doctype, self.cases[side][key].name)
			for side in SIDES
			for key in (*self.KEPT, "same_company")
		}
		self.assertEqual(voucher_diffs(self.snap, members), [])
		indexed = {item.voucher_no for item in self.snap.items}
		self.assertEqual(indexed & self.names(self.KEPT), self.names(self.KEPT))

	def test_reconcile_finds_nothing_with_k48_invoices(self):
		status, stats = self.reconciled
		self.assertEqual(status, "done")
		self.assertEqual((stats.changed, stats.open_days), (0, 0))
		self.assertEqual([c for c in self.alerts.call_args_list if c.args[0] == "reconcile_mismatch"], [])


# ---- a product gap found by the oracle (RED until the product is fixed) -------------------------------------


class SchedulePennyOverCase(OracleBase, TestCase):
	"""A schedule that adds up to a cent MORE than the invoice (ERPNext accepts up to 0.1) must not breach.

	Invoice 90.00 with the three-term template (33.33 / 33.33 / 33.34 percent): ERPNext stores 30.00, 30.00 and
	30.01, and AR shows three terms that add up to 90.01. Design 4.3 puts a NEGATIVE basis residual on an
	Adjustments row, so the invariant holds; but `invoice_open_items` compares the sum of the open TERMS with the
	invoice total (F-7) and replaces the voucher by one `breach` row with open 0, so the voucher shows
	"updating" for ever and a `breach` alert is raised. Per voucher the index must equal AR.
	"""

	@classmethod
	def setUpClass(cls) -> None:
		super().setUpClass()
		cls.open_company("pen")
		cls.invoices = [cls.fx.invoice(side=side, amount=D("90"), terms=3) for side in SIDES]
		frappe.db.commit()
		_first_fill(cls.company)
		cls.snap = _snapshot(cls.company)

	def test_schedule_one_cent_over_total_is_not_a_breach(self):
		self.assertEqual([item.voucher_no for item in self.snap.items if item.kind == "breach"], [])
		self.assertEqual(voucher_diffs(self.snap), [])

	def test_the_negative_basis_residual_is_one_surplus_adjustment_per_invoice(self):
		for invoice in self.invoices:
			members = {(invoice.doctype, invoice.name)}
			self.assertEqual(adjustment_kinds(self.snap, members), ["surplus"])
			rows = [item for item in self.snap.items if (item.voucher_type, item.voucher_no) in members]
			self.assertEqual(sum((item.open_company for item in rows), D(0)), D("90"))


# ---- the adjustment kind `journal_entry` (no C5 fixture makes it) --------------------------------------------


class JournalEntryAdjustmentCase(OracleBase, TestCase):
	"""A journal that credits a customer and debits a supplier: one `journal_entry` adjustment on each side."""

	@classmethod
	def setUpClass(cls) -> None:
		super().setUpClass()
		cls.open_company("jea")
		cls.journal = cls.reverse_journal(D("40"))
		frappe.db.commit()
		_first_fill(cls.company)
		cls.snap = _snapshot(cls.company)

	@classmethod
	def reverse_journal(cls, amount):
		"""Credit the customer and debit the supplier: both balances are against the side's direction."""
		fx = cls.fx
		fx._ensure_fiscal_year(fx.today)
		return fx._submit(
			frappe.new_doc(
				"Journal Entry",
				company=cls.company,
				posting_date=fx.today,
				voucher_type="Journal Entry",
				accounts=[
					{
						"account": fx.receivable,
						"party_type": "Customer",
						"party": fx.customer,
						"credit_in_account_currency": amount,
					},
					{
						"account": fx.payable,
						"party_type": "Supplier",
						"party": fx.supplier,
						"debit_in_account_currency": amount,
					},
				],
			)
		)

	def test_journal_without_reference_is_two_journal_entry_adjustments(self):
		members = {(self.journal.doctype, self.journal.name)}
		self.assertEqual(adjustment_kinds(self.snap, members), ["journal_entry", "journal_entry"])
		self.assertEqual(voucher_diffs(self.snap, members), [])
