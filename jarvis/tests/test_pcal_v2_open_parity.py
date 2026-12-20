"""The superset suite of the open selector and the build compare helper.

Every voucher that the full rebuild gives an Open Item row must be a candidate of the open selector, on both selector
paths (company path, and the walk path through `SELECT_COMPANY_READ_MAX = 0`). The fixtures are the C5 scenarios of the
index oracle plus the parity scenarios of the plan (superset table rows 1-10): ERR writers that net to zero, a Payroll
Entry orphan, a Purchase Order advance, a near-zero group, a foreign-currency part payment, a future-dated invoice,
and ledger rows with a NULL against type or no (two of them cancel a sum on purpose, C3-COR-1).

`test_selector_superset_every_scenario` checks the selector alone, against a build made with the selector switch `off`
(no shadow step). `test_shadow_superset_every_scenario` and `test_two_builds_same_company_equal` run the shadow build
(Build Summary row, candidate table written by the rebuild). `EmptyCompanyCase` runs a shadow build of a company that
has no ledger row, on both paths.

Run: bench --site test_jarvis run-tests --module jarvis.tests.test_pcal_v2_open_parity
"""

import json
from contextlib import contextmanager
from decimal import Decimal
from unittest import TestCase, expectedFailure
from unittest.mock import patch

import frappe
from frappe.utils import add_days, add_to_date, now_datetime

from jarvis.payment_calendar.open_index import build_compare, rebuild, state
from jarvis.payment_calendar.open_index import open_selector as selector
from jarvis.payment_calendar.open_index.constants import (
	DOCTYPE_BUILD_SUMMARY,
	DOCTYPE_CANDIDATE,
	DOCTYPE_OPEN_ITEM,
)
from jarvis.payment_calendar.v2 import switches
from jarvis.tests.test_pcal_v2_index_oracle import (
	OracleBase,
	Scenarios,
	_current_build,
	_fresh,
	_full_reconcile,
	_wipe,
)

D = Decimal
PREFIX_TAG = "par"

# The parity scenarios: `je_null_type_cancels` and `si_null_against_cancels` cancel a sum on purpose:
# the earlier rule (a NULL row counts on its writer's own group) summed both to 0 and missed the writer.
PARITY_NAMES = (
	"err_two_writers_net_zero",
	"payroll_orphan_je",
	"advance_po",
	"near_zero_group",
	"usd_invoice_part_paid",
	"future_dated_si",
	"null_against_row",
	"null_type_row",
	"je_null_type_cancels",
	"si_null_against_cancels",
)

# Fixtures that need the HRMS app. Without it their builder makes nothing and the checks that need rows skip them.
HRMS_ONLY = frozenset({"expense_claim"})

# The fixtures that must give at least one Open Item after the first fill (a build that makes none proves nothing).
# The others close on purpose: a fully paid or cancelled invoice, a POS invoice that its consolidation settles, and
# `near_zero_group`, whose 0.000000001 the builder rounds away at the site precision (the selector still keeps it).
EXPECTS_ROWS = frozenset(
	{
		"si_two_terms",
		"si_term_paid",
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
		"opening_si",
		"opening_pi",
		"on_hold_pi",
		"expense_claim",
		"unreconcile_payment",
		"cancel_unlink",
		"err_two_writers_net_zero",
		"payroll_orphan_je",
		"advance_po",
		"usd_invoice_part_paid",
		"future_dated_si",
		"null_against_row",
		"null_type_row",
		"je_null_type_cancels",
		"si_null_against_cancels",
	}
)

JE, PE, SI = "Journal Entry", "Payment Entry", "Sales Invoice"
ITEM = f"tab{DOCTYPE_OPEN_ITEM}"
SELECT_UNITS_MAX = 500


class ParityScenarios(Scenarios):
	"""The oracle fixtures plus the parity fixtures, on one company."""

	NAMES = Scenarios.NAMES + PARITY_NAMES

	def __init__(self, fx):
		super().__init__(fx)
		self.targets: dict[str, set] = {}  # fixture -> vouchers that no document stands for (a Payroll Entry)
		# fixture -> the vouchers that MUST have an Open Item row (the writer too, not only its partner), and the
		# vouchers that must be candidates although the builder gives them no row (a near-zero group)
		self.required: dict[str, set] = {}
		self.kept: dict[str, set] = {}

	def members(self, name: str) -> set:
		return super().members(name) | self.targets.get(name, set())

	# -- raw ledger rows --------------------------------------------------------------------------

	def _receivable(self, suffix: str, amount, against=None, *, party=None, **extra) -> dict:
		"""One Receivable ledger line of a customer; `against` = (type, no), default: the voucher itself."""
		line = {
			"suffix": suffix,
			"amount": D(amount),
			"account_type": "Receivable",
			"account": self.fx.receivable,
			"party_type": "Customer",
			"party": party or self.fx.customer,
			**extra,
		}
		if against is not None:
			line["against_voucher_type"], line["against_voucher_no"] = against
		return line

	def _voucher(self, voucher_type: str, voucher_no: str, *lines: dict):
		self.fx.voucher_lines(voucher_type, voucher_no, list(lines))
		return frappe.get_doc(voucher_type, voucher_no)

	def _name(self, label: str) -> str:
		return f"{self.fx.prefix}-{label}"

	# -- the parity fixtures ----------------------------------------------------------------------

	def _err_two_writers_net_zero(self):
		"""Two journals write against one Exchange Rate Revaluation that has no row of its own; the rows net to 0."""
		target = ("Exchange Rate Revaluation", self._name("ERR1"))
		writers = [
			self._voucher(JE, self._name("ERRJEA"), self._receivable("ErrA", "50", target)),
			self._voucher(JE, self._name("ERRJEB"), self._receivable("ErrB", "-50", target)),
		]
		self.required["err_two_writers_net_zero"] = {(doc.doctype, doc.name) for doc in writers}
		return writers

	def _payroll_orphan_je(self):
		"""Payroll Entry P1 nets to 0 over two journals, P2 stays open by 40; neither entry has a row of its own."""
		first, second = ("Payroll Entry", self._name("PAY1")), ("Payroll Entry", self._name("PAY2"))
		self.targets["payroll_orphan_je"] = {first, second}  # v16 gives the entry itself the netted rows
		return [
			self._voucher(JE, self._name("PAYJEA"), self._receivable("PayA", "100", first)),
			self._voucher(JE, self._name("PAYJEB"), self._receivable("PayB", "-100", first)),
			self._voucher(JE, self._name("PAYJEC"), self._receivable("PayC", "100", second)),
			self._voucher(JE, self._name("PAYJED"), self._receivable("PayD", "-60", second)),
		]

	def _advance_po(self):
		"""A payment written against a Purchase Order (v15 advance): the order has no row of its own."""
		order = ("Purchase Order", self._name("PO1"))
		line = {
			"suffix": "PoAdv",
			"amount": D("25"),
			"against_voucher_type": order[0],
			"against_voucher_no": order[1],
		}  # the voucher_lines default is a Payable line of the fixture supplier
		writer = self._voucher(PE, self._name("POPE"), line)
		self.required["advance_po"] = {(writer.doctype, writer.name)}
		return [writer]

	def _near_zero_group(self):
		"""An invoice and a payment that leave 0.000000001: closed at the site precision, open in exact money."""
		invoice = self.fx.invoice(amount=D("100"), terms=0)
		payment = self.fx.payment_entry(invoice, amount=D("100"))
		row = frappe.db.get_value(
			"Payment Ledger Entry",
			{"company": self.fx.company, "voucher_no": payment.name, "against_voucher_no": invoice.name},
			["name", "amount"],
			as_dict=True,
		)
		nearly = "-99.999999999" if row.amount < 0 else "99.999999999"
		frappe.db.set_value(
			"Payment Ledger Entry",
			row.name,
			{"amount": nearly, "amount_in_account_currency": nearly},
			update_modified=False,
		)
		self.kept["near_zero_group"] = {(invoice.doctype, invoice.name)}  # no row, but the exact sum is not 0
		return [invoice, payment]

	def _usd_invoice_part_paid(self):
		"""A USD invoice (rate 80) paid in part: the account-currency sum and the company sum differ."""
		account = self.fx._account("USD Debtors Part", "Asset", "Receivable", currency="USD")
		customer = self.fx._make_party("Customer", "USD-Part-Customer", account=account, currency="USD")
		invoice = self.fx.invoice(
			terms=0, currency="USD", conversion_rate=80, debit_to=account, customer=customer
		)
		return [invoice, self.fx.payment_entry(invoice, amount=D("40"))]

	def _future_dated_si(self):
		return [self.fx.invoice(amount=D("70"), terms=2, posting_date=add_days(self.fx.today, 30))]

	def _null_against_row(self):
		"""A journal row with NULL against type and no: it is in no target group, its writer is a candidate."""
		writer = self._voucher(
			JE,
			self._name("NULLJE"),
			self._receivable("Null1", "70", (None, None)),
		)
		self.required["null_against_row"] = {(writer.doctype, writer.name)}
		return [writer]

	def _null_type_row(self):
		"""A row with a NULL against type and the no of journal X, which has a row of its own."""
		owner = self._voucher(JE, self._name("NTX"), self._receivable("NullTypeX", "50"))
		writer = self._voucher(
			JE,
			self._name("NTW"),
			self._receivable("NullTypeW", "-30", (None, owner.name)),
		)
		self.required["null_type_row"] = {(owner.doctype, owner.name), (writer.doctype, writer.name)}
		return [owner, writer]

	def _empty_type_row(self):
		"""A row with an EMPTY (not NULL) against type and a no that no voucher has (F4, not a parity fixture)."""
		writer = self._voucher(
			JE, self._name("EMPTYTYPE"), self._receivable("EmptyType", "20", ("", "NOWHERE"))
		)
		self.required["empty_type_row"] = {(writer.doctype, writer.name)}
		return [writer]

	def _je_null_type_cancels(self):
		"""W1 writes -100 with a NULL against type and no W2; W2 has +100 of its own: the sum is 0 by the old rule."""
		w2 = self._voucher(JE, self._name("CNW2"), self._receivable("CancelW2", "100"))
		w1 = self._voucher(
			JE,
			self._name("CNW1"),
			self._receivable("CancelW1", "-100", (None, w2.name)),
		)
		self.required["je_null_type_cancels"] = {(w2.doctype, w2.name), (w1.doctype, w1.name)}
		return [w2, w1]

	def _si_null_against_cancels(self):
		"""An invoice with +100 of its own and a -100 row with a NULL against type and no."""
		invoice = self.fx.invoice(amount=D("100"), terms=0, customer=self.fx.customer)
		self.fx.insert(
			"Payment Ledger Entry",
			"NullSiRow",
			company=self.fx.company,
			posting_date=self.fx.today,
			account_type="Receivable",
			account=invoice.debit_to,
			account_currency="INR",
			party_type="Customer",
			party=invoice.customer,
			voucher_type=SI,
			voucher_no=invoice.name,
			against_voucher_type=None,
			against_voucher_no=None,
			amount=D("-100"),
			amount_in_account_currency=D("-100"),
			delinked=0,
		)
		self.required["si_null_against_cancels"] = {(invoice.doctype, invoice.name)}
		return [invoice]


# ---- builds and reads ------------------------------------------------------------------------------------


@contextmanager
def selector_mode(mode: str):
	"""The open selector switch, patched: a shared site's config is never written."""
	with patch.object(switches, "open_selector_mode", return_value=mode):
		yield


def run_build(company: str, reason: str) -> int:
	"""A real rebuild of `company`, every slice and the flip; return the build version it flipped to."""
	assert rebuild.start_rebuild(company, reason), f"the {reason} rebuild did not start"
	for _ in range(40):
		_fresh()
		outcome = rebuild.run_rebuild_slice(company, state.get(company).building_version)
		if outcome == rebuild.FLIPPED:
			return _current_build(company)
		assert outcome in (rebuild.CONTINUE, rebuild.REPLAY), (
			f"rebuild slice returned {outcome!r}{_why(company)}"
		)
	raise AssertionError("the rebuild did not flip")


def _why(company: str) -> str:
	"""The error code and the last Error Log text of a failed build, for the assertion message."""
	current = state.get(company)
	log = frappe.get_all("Error Log", fields=["method", "error"], order_by="creation desc", limit=1)
	return f" (error_code={getattr(current, 'error_code', None)!r}; {log[0].error[-1500:] if log else 'no error log'})"


def select_all(company: str, *, walk: bool, limit: int | None = None) -> set[tuple[str, str]]:
	"""Every candidate of the selector, units run to the end. `walk` forces the walk path (company cap -1: even a company
	with no row, whose count 0 is not over a cap of 0, takes the walk)."""
	cursor = {"limit": limit} if limit else {}
	found = set()
	with patch.object(selector, "SELECT_COMPANY_READ_MAX", -1 if walk else selector.SELECT_COMPANY_READ_MAX):
		for _ in range(SELECT_UNITS_MAX):
			unit = selector.select_unit(company, cursor)
			found |= set(unit.candidates)
			cursor = unit.cursor
			if cursor.get("done"):
				break
		else:
			raise AssertionError("the selector does not end")
	assert cursor["path"] == ("walk" if walk else "company"), cursor["path"]
	return found


def stored_candidates(company: str, build_version: int) -> set[tuple[str, str]]:
	"""The candidate keys the rebuild stored for the build, read page by page."""
	found, after = set(), ("", "")
	while page := selector.candidate_page(company, build_version, after, 5_000):
		found |= set(page)
		after = page[-1]
	return found


def _wipe_selector_rows(company: str) -> None:
	"""The candidate and Build Summary rows of the company (the oracle `_wipe` knows only the index tables)."""
	for doctype in (DOCTYPE_CANDIDATE, DOCTYPE_BUILD_SUMMARY):
		if frappe.db.table_exists(doctype):
			frappe.db.delete(doctype, {"company": company})
	frappe.db.commit()


# ---- the suite -------------------------------------------------------------------------------------------


class ParityChecks:
	"""The tests of the suite; `setUpClass` of the subclass builds `scenarios`, `build_off` and `snap_off`."""

	def members(self, name: str) -> set:
		return self.scenarios.members(name)

	def hrms_missing(self, name: str) -> bool:
		return name in HRMS_ONLY and "hrms" not in frappe.get_installed_apps()

	def assert_superset(self, rows: set, candidates: set, label: str) -> None:
		missing = sorted(rows - candidates)
		self.assertEqual(
			missing, [], f"{label}: {len(missing)} voucher(s) with an Open Item row are no candidate"
		)

	def test_scenarios_built_without_error(self):
		"""Every fixture is built; the ones that must give rows give at least one."""
		errors = {name: text for name, text in self.scenarios.errors.items() if not self.hrms_missing(name)}
		self.assertEqual(errors, {})
		self.assertEqual(set(self.scenarios.NAMES), set(Scenarios.NAMES) | set(PARITY_NAMES))
		self.assertTrue(EXPECTS_ROWS <= set(self.scenarios.NAMES))
		indexed = build_compare.item_vouchers(self.snap_off)
		for name in sorted(EXPECTS_ROWS):
			with self.subTest(name=name):
				if self.hrms_missing(name):
					continue  # no HRMS on the site: the builder made nothing, there is nothing to expect
				self.assertTrue(self.members(name), f"{name} built nothing")
				self.assertTrue(self.members(name) & indexed, f"{name} gave no Open Item row")

	def test_selector_superset_every_scenario(self):
		"""The selector alone: every voucher of an Open Item row of the mode-off build is a candidate, per path.

		This is the check of the plan's superset table on every scenario; it needs no shadow step. A miss here is a
		selector bug.
		"""
		rows = build_compare.item_vouchers(self.snap_off)
		self.assertGreater(len(rows), 30)
		paths = {
			"company": select_all(self.company, walk=False),
			"walk": select_all(self.company, walk=True),
			"walk_tiny_pages": select_all(self.company, walk=True, limit=3),
		}
		for label, candidates in paths.items():
			with self.subTest(path=label):
				self.assert_superset(rows, candidates, label)
				for name in self.scenarios.NAMES:
					with self.subTest(path=label, scenario=name):
						self.assert_superset(rows & self.members(name), candidates, f"{label}/{name}")
		self.assertEqual(paths["company"], paths["walk"])
		self.assertEqual(paths["company"], paths["walk_tiny_pages"])

	def test_shadow_superset_every_scenario(self):
		"""A shadow first fill is `clean` and its stored candidates hold every voucher with a row, per path."""
		for path in ("company", "walk"):
			with self.subTest(path=path):
				build = self.shadow_build(path)
				summary = frappe.db.get_value(
					DOCTYPE_BUILD_SUMMARY,
					{"company": self.company, "build_version": build},
					["verdict", "counters"],
					as_dict=True,
				)
				self.assertIsNotNone(summary, "the flip wrote no Build Summary row")
				self.assertEqual(summary.verdict, "clean")
				self.assertEqual(json.loads(summary.counters).get("path"), path)
				rows = build_compare.item_vouchers(build_compare.snapshot(self.company, build))
				self.assertTrue(rows)
				self.assert_superset(rows, stored_candidates(self.company, build), f"shadow/{path}")

	def test_two_builds_same_company_equal(self):
		"""A mode-off build and a shadow build of one company write the same rows (business columns only)."""
		build = self.shadow_build("company")
		self.assertEqual(build_compare.diff(self.snap_off, build_compare.snapshot(self.company, build)), {})
		self.assertIsNotNone(
			frappe.db.get_value(DOCTYPE_BUILD_SUMMARY, {"company": self.company, "build_version": build}),
			"the shadow build wrote no Build Summary row",
		)

	def test_open_only_equals_full_every_scenario(self):
		"""A mode-`off` build and a mode-`on` build of one company write the same rows, per selector path.

		The company holds every scenario, so `diff` empty is the check of each of them.
		"""
		for path in ("company", "walk"):
			with self.subTest(path=path):
				build = self.on_build(path)
				summary = frappe.db.get_value(
					DOCTYPE_BUILD_SUMMARY,
					{"company": self.company, "build_version": build},
					["verdict", "mode_effective", "counters"],
					as_dict=True,
				)
				self.assertIsNotNone(summary, "the flip wrote no Build Summary row")
				counters = json.loads(summary.counters)
				self.assertEqual((summary.verdict, summary.mode_effective), ("clean", "on"))
				self.assertEqual((counters["path"], counters["open_fallback"]), (path, ""))
				self.assertGreaterEqual(counters["open_units"], 1)  # the open pass ran, not the full pass
				self.assertEqual(
					build_compare.diff(self.snap_off, build_compare.snapshot(self.company, build)), {}
				)

	def test_diff_reports_a_missing_row(self):
		"""`diff` names a dropped row, an added row and a changed hash; equal snapshots give an empty diff."""
		snap = self.snap_off
		self.assertEqual(build_compare.diff(snap, snap), {})
		row = sorted(snap["item"], key=repr)[0]
		fewer = {**snap, "item": snap["item"] - {row}}
		found = build_compare.diff(snap, fewer)
		self.assertEqual(found["item"], (frozenset({row}), frozenset()))
		self.assertEqual(build_compare.diff(fewer, snap)["item"], (frozenset(), frozenset({row})))
		at = build_compare.ITEM_COLUMNS.index("row_hash")
		changed = (*row[:at], "changed", *row[at + 1 :])
		self.assertEqual(
			build_compare.diff(snap, {**snap, "item": (snap["item"] - {row}) | {changed}})["item"],
			(frozenset({row}), frozenset({changed})),
		)
		stamp = next(iter(snap["row_hash"]))
		self.assertEqual(
			build_compare.diff(snap, {**snap, "row_hash": snap["row_hash"] - {stamp}}),
			{"row_hash": (frozenset({stamp}), frozenset())},
		)
		for part, row in (
			("day", ("Receivable", "due", "2026-01-01", "term", D(1), 1, 1)),
			("outlier", ("Receivable", "I", 0, None, None)),
		):
			with self.subTest(part=part):  # synthetic rows: the branch never depends on what the build wrote
				base = {
					"item": frozenset(),
					"day": frozenset(),
					"outlier": frozenset(),
					"row_hash": frozenset(),
				}
				more = {**base, part: frozenset({row})}
				self.assertEqual(build_compare.diff(base, base), {})
				self.assertEqual(build_compare.diff(more, base), {part: (frozenset({row}), frozenset())})
				self.assertEqual(build_compare.diff(base, more), {part: (frozenset(), frozenset({row}))})

	def test_snapshot_has_business_columns_only(self):
		"""No column that embeds the build or the company: two builds of one ledger must compare equal (C2-TST-5)."""
		for columns in (
			build_compare.ITEM_COLUMNS,
			build_compare.DAY_COLUMNS,
			build_compare.OUTLIER_COLUMNS,
		):
			self.assertFalse({"name", "build_version", "company", "creation", "modified"} & set(columns))
		for part in ("item", "day", "row_hash"):
			with self.subTest(part=part):
				self.assertTrue(self.snap_off[part])
		for row in self.snap_off["item"]:
			self.assertEqual(len(row), len(build_compare.ITEM_COLUMNS))
			for column in ("amount_company", "open_company", "open_account", "amount_account"):
				self.assertIsInstance(
					row[build_compare.ITEM_COLUMNS.index(column)], Decimal
				)  # money is exact

	def test_every_parity_fixture_has_a_test(self):
		"""One `test_parity_<fixture>` per parity fixture, so a new builder cannot join without a check."""
		for name in PARITY_NAMES:
			self.assertTrue(hasattr(self, f"test_parity_{name}"), name)


def _parity_test(name: str):
	def test(self):
		"""The fixture is built; its vouchers with a row are candidates on every path."""
		self.assertNotIn(name, self.scenarios.errors, self.scenarios.errors.get(name))
		members = self.members(name)
		self.assertTrue(members, f"{name} built nothing")
		indexed = build_compare.item_vouchers(self.snap_off)
		rows = indexed & members
		if name in EXPECTS_ROWS:
			self.assertTrue(rows, f"{name} gave no Open Item row")
		required = self.scenarios.required.get(name, set())
		self.assertEqual(required - indexed, set(), f"{name}: a voucher that must have a row has none")
		kept = self.scenarios.kept.get(name, set())
		for path, walk in (("company", False), ("walk", True)):
			with self.subTest(path=path):
				self.assert_superset(rows, self.selected(walk), f"{path}/{name}")
				self.assert_superset(required | kept, self.selected(walk), f"{path}/{name} (kept)")

	test.__name__ = f"test_parity_{name}"
	test.__doc__ = f"Fixture {name}: the vouchers with an Open Item row are candidates on both paths."
	return test


for _name in PARITY_NAMES:
	setattr(ParityChecks, f"test_parity_{_name}", _parity_test(_name))


class ParityCase(OracleBase, ParityChecks, TestCase):
	"""All fixtures on one company, the immutable ledger off, one first fill with the selector switch `off`."""

	@classmethod
	def setUpClass(cls) -> None:
		super().setUpClass()
		cls.open_company(PREFIX_TAG)
		cls.scenarios = ParityScenarios(cls.fx)
		with cls.fx.immutable_ledger(False):
			cls.scenarios.build()
		frappe.db.commit()
		with selector_mode("off"):
			cls.build_off = run_build(cls.company, "first_fill")
		_fresh()
		cls.snap_off = build_compare.snapshot(cls.company, cls.build_off)
		cls._selected: dict[bool, set] = {}

	@classmethod
	def close_company(cls) -> None:
		frappe.db.rollback()
		_wipe_selector_rows(cls.company)
		super().close_company()

	@classmethod
	def on_build(cls, path: str) -> int:
		return _on_build_of(cls.company, path)

	@classmethod
	def selected(cls, walk: bool) -> set:
		"""The selector's candidates of the company on one path (read once per class)."""
		if walk not in cls._selected:
			cls._selected[walk] = select_all(cls.company, walk=walk)
		return cls._selected[walk]

	@classmethod
	def shadow_build(cls, path: str) -> int:
		"""A shadow FIRST FILL of the company on `path` (the walk path through a company cap of 0).

		The index rows and the state of the company are wiped first, so the build starts as a first fill. Every call
		builds again and replaces the rows of the build before: read a build before the next call.
		"""
		_wipe(cls.company)
		_wipe_selector_rows(cls.company)
		cap = 0 if path == "walk" else selector.SELECT_COMPANY_READ_MAX
		with selector_mode("shadow"), patch.object(selector, "SELECT_COMPANY_READ_MAX", cap):
			build = run_build(cls.company, "first_fill")
		_fresh()
		return build


def _on_build_of(company: str, path: str) -> int:
	"""A first fill of `company` in mode `on` on `path` (the walk through a company cap of 0). The selector rows
	are wiped first, so the company has no hold (the hold, tested in `test_pcal_v2_rebuild`). The index rows are wiped
	too; read the build before the next call."""
	_wipe(company)
	_wipe_selector_rows(company)
	cap = -1 if path == "walk" else selector.SELECT_COMPANY_READ_MAX  # -1: even a company of no row walks
	with (
		selector_mode("on"),
		patch.object(selector, "SELECT_COMPANY_READ_MAX", cap),
	):
		build = run_build(company, "first_fill")
	_fresh()
	return build


class EmptyCompanyCase(OracleBase, TestCase):
	"""A company with no ledger row: a shadow first fill on each path is `clean`, with no candidate and no miss."""

	@classmethod
	def setUpClass(cls) -> None:
		super().setUpClass()
		cls.open_company("empty")
		frappe.db.commit()  # the Company row must be visible to the writer-lock connection (`state.create`)

	@classmethod
	def close_company(cls) -> None:
		frappe.db.rollback()
		_wipe_selector_rows(cls.company)
		super().close_company()

	def shadow_build(self, path: str) -> int:
		_wipe(self.company)
		_wipe_selector_rows(self.company)
		cap = -1 if path == "walk" else selector.SELECT_COMPANY_READ_MAX
		with selector_mode("shadow"), patch.object(selector, "SELECT_COMPANY_READ_MAX", cap):
			build = run_build(self.company, "first_fill")
		_fresh()
		return build

	def test_shadow_build_of_an_empty_company_is_clean_on_both_paths(self):
		for path in ("company", "walk"):
			with self.subTest(path=path):
				build = self.shadow_build(path)
				summary = frappe.db.get_value(
					DOCTYPE_BUILD_SUMMARY,
					{"company": self.company, "build_version": build},
					["verdict", "counters", "sample"],
					as_dict=True,
				)
				self.assertIsNotNone(summary, "the flip wrote no Build Summary row")
				counters = json.loads(summary.counters)
				self.assertEqual(summary.verdict, "clean")
				self.assertEqual(counters["path"], path)
				self.assertEqual(
					(counters["candidates"], counters["produced"], counters["misses"]), (0, 0, 0)
				)
				self.assertFalse(summary.sample)
				self.assertEqual(stored_candidates(self.company, build), set())
				self.assertEqual(
					build_compare.item_vouchers(build_compare.snapshot(self.company, build)), set()
				)
		self.assertEqual(select_all(self.company, walk=False), set())
		self.assertEqual(select_all(self.company, walk=True), set())

	def test_on_build_of_an_empty_company_ends_the_open_pass_at_once(self):
		for path in ("company", "walk"):
			with self.subTest(path=path):
				build = _on_build_of(self.company, path)
				summary = frappe.db.get_value(
					DOCTYPE_BUILD_SUMMARY,
					{"company": self.company, "build_version": build},
					["verdict", "mode_effective", "counters"],
					as_dict=True,
				)
				counters = json.loads(summary.counters)
				self.assertEqual((summary.verdict, summary.mode_effective), ("clean", "on"))
				self.assertEqual(
					(counters["candidates"], counters["open_built"], counters["open_fallback"]), (0, 0, "")
				)
				self.assertEqual(
					build_compare.item_vouchers(build_compare.snapshot(self.company, build)), set()
				)


class _OffOnChecks:
	"""For a company of its own: one build in mode `off`, then one in mode `on` on each path, rows compared (m7)."""

	@classmethod
	def build_off_company(cls, tag: str, make_vouchers) -> None:
		"""Open the company, make its vouchers, and take the mode-`off` build as `snap_off`."""
		cls.open_company(tag)
		make_vouchers(cls.fx)
		frappe.db.commit()
		with selector_mode("off"):
			cls.build_off = run_build(cls.company, "first_fill")
		_fresh()
		cls.snap_off = build_compare.snapshot(cls.company, cls.build_off)

	@classmethod
	def close_company(cls) -> None:
		frappe.db.rollback()
		_wipe_selector_rows(cls.company)
		super().close_company()

	def on_counters(self, path: str):
		build = _on_build_of(self.company, path)
		summary = frappe.db.get_value(
			DOCTYPE_BUILD_SUMMARY,
			{"company": self.company, "build_version": build},
			["verdict", "mode_effective", "counters"],
			as_dict=True,
		)
		self.assertEqual((summary.verdict, summary.mode_effective), ("clean", "on"))
		counters = json.loads(summary.counters)
		self.assertEqual((counters["path"], counters["open_fallback"]), (path, ""))
		return build, counters


def _closed_invoice(fx, side: str, *, far_due_date: bool):
	"""A fully paid invoice. With `far_due_date` its due date is 700 days after posting: an outlier term (K-48)."""
	invoice = fx.invoice(side=side, terms=0)
	fx.payment_entry(invoice, amount=invoice.grand_total, side=side)
	if far_due_date:
		due = add_days(invoice.posting_date, 700)
		frappe.db.set_value(invoice.doctype, invoice.name, "due_date", due)
		frappe.db.set_value("Payment Schedule", {"parent": invoice.name}, "due_date", due)
		frappe.db.set_value(
			"Payment Ledger Entry", {"voucher_no": invoice.name, "company": fx.company}, "due_date", due
		)
	return invoice


class AllClosedWithOutliersCase(_OffOnChecks, OracleBase, TestCase):
	"""m7: every invoice is closed and has an outlier term: the open pass has no candidate, the outlier rows are the
	phase 1b rows alone, and they equal those of the full pass."""

	@classmethod
	def setUpClass(cls) -> None:
		super().setUpClass()
		cls.build_off_company("closed", cls.make_vouchers)

	@staticmethod
	def make_vouchers(fx) -> None:
		for side in ("Receivable", "Payable"):
			for _ in range(4):  # the usual lag of 10 days sets the window: a lag of 700 is an outlier
				_closed_invoice(fx, side, far_due_date=False)
			for _ in range(2):
				_closed_invoice(fx, side, far_due_date=True)

	def test_outlier_rows_of_off_and_on_are_equal_on_both_paths(self):
		self.assertTrue(self.snap_off["outlier"], "the control: the closed invoices have outlier rows")
		for path in ("company", "walk"):
			with self.subTest(path=path):
				build, counters = self.on_counters(path)
				self.assertEqual(counters["open_built"], 0)  # nothing is open: phase 2 built no voucher
				self.assertEqual(
					build_compare.diff(self.snap_off, build_compare.snapshot(self.company, build)), {}
				)


class AllCandidatesCase(_OffOnChecks, OracleBase, TestCase):
	"""m7: every voucher is open, so every voucher is a candidate: the open pass builds as many vouchers as the full
	pass and writes the same rows."""

	@classmethod
	def setUpClass(cls) -> None:
		super().setUpClass()
		cls.build_off_company("allopen", cls.make_vouchers)

	@staticmethod
	def make_vouchers(fx) -> None:
		for side in ("Receivable", "Payable"):
			for _ in range(3):
				fx.invoice(side=side)

	def test_every_voucher_is_a_candidate_and_the_rows_equal(self):
		vouchers = build_compare.item_vouchers(self.snap_off)
		self.assertEqual(len(vouchers), 6)
		for path in ("company", "walk"):
			with self.subTest(path=path):
				build, counters = self.on_counters(path)
				self.assertEqual(counters["candidates"], len(vouchers))
				self.assertGreaterEqual(counters["open_built"], len(vouchers))
				self.assertEqual(stored_candidates(self.company, build), vouchers)
				self.assertEqual(
					build_compare.diff(self.snap_off, build_compare.snapshot(self.company, build)), {}
				)


class F1Case(OracleBase, TestCase):
	"""F1 (C1-APP-7) on a company of its own that holds the ERR fixture only."""

	@classmethod
	def setUpClass(cls) -> None:
		super().setUpClass()
		cls.open_company("f1")
		cls.scenarios = ParityScenarios(cls.fx)
		with cls.fx.immutable_ledger(False):
			cls.scenarios.build(["err_two_writers_net_zero"])
		frappe.db.commit()
		with selector_mode("off"):
			cls.build = run_build(cls.company, "first_fill")

	@classmethod
	def close_company(cls) -> None:
		frappe.db.rollback()
		_wipe_selector_rows(cls.company)
		super().close_company()

	def written(self) -> set:
		_fresh()
		return build_compare.item_vouchers(build_compare.snapshot(self.company, self.build))

	@expectedFailure
	def test_f1_reconcile_err_writer_gap(self):
		"""The reconcile does not rebuild the writers of an owner-less target whose groups net to 0 (F1).

		Expected to fail until follow-up F1 fixes `reconcile.py` and `ledger_reads.py`: delete the Open Item rows of
		the two ERR writers, run the full reconcile, and the rows must come back. Today they do not.
		"""
		self.assertNotIn("err_two_writers_net_zero", self.scenarios.errors)
		writers = self.scenarios.members("err_two_writers_net_zero")
		self.assertEqual(len(writers), 2)
		self.assertEqual(self.written() & writers, writers, "the build has no rows for the ERR writers")
		item = frappe.qb.DocType(DOCTYPE_OPEN_ITEM)
		for voucher_type, voucher_no in writers:
			(
				frappe.qb.from_(item)
				.delete()
				.where(item.company == self.company)
				.where(item.build_version == self.build)
				.where(item.voucher_type == voucher_type)
				.where(item.voucher_no == voucher_no)
				.run()
			)
		frappe.db.commit()
		self.assertFalse(self.written() & writers)
		status, _ = _full_reconcile(self.company)
		self.assertEqual(status, "done")
		self.assertEqual(self.written() & writers, writers, "the reconcile did not rebuild the ERR writers")


class NullTypeRowCase(OracleBase, TestCase):
	"""F4: a ledger row with an empty against type and a set against no (NULL and '' both) on a company of its own.

	One rule: a row without a type AND a no has no target and counts on its writer. The reconcile, the replay of a
	build, the full pass and the open-only pass must all take it, and none may build a `(None, no)` key.
	"""

	@classmethod
	def setUpClass(cls) -> None:
		super().setUpClass()
		cls.open_company("f4")
		cls.scenarios = ParityScenarios(cls.fx)
		with cls.fx.immutable_ledger(False):
			cls.scenarios.build(["null_type_row", "je_null_type_cancels", "empty_type_row"])
		frappe.db.commit()
		with selector_mode("off"):
			cls.build_off = run_build(cls.company, "first_fill")
		_fresh()
		cls.snap_off = build_compare.snapshot(cls.company, cls.build_off)

	@classmethod
	def close_company(cls) -> None:
		frappe.db.rollback()
		_wipe_selector_rows(cls.company)
		super().close_company()

	def test_the_fixture_has_the_rows(self):
		"""The company holds rows with a NULL and an empty against type and a set no, and the build made rows."""
		self.assertEqual(self.scenarios.errors, {})
		kinds = frappe.db.sql(
			"SELECT DISTINCT against_voucher_type IS NULL FROM `tabPayment Ledger Entry` WHERE company = %s "
			"AND IFNULL(against_voucher_type, '') = '' AND IFNULL(against_voucher_no, '') != ''",
			self.company,
		)
		self.assertEqual(sorted(row[0] for row in kinds), [0, 1])  # an empty one and a NULL one
		self.assertTrue(build_compare.item_vouchers(self.snap_off))

	def test_full_reconcile_completes_and_repairs_nothing(self):
		"""(a) The full reconcile ends and finds no false repair: the build before it is right."""
		status, stats = _full_reconcile(self.company)
		self.assertEqual(status, "done")
		self.assertEqual(stats.changed, 0)

	def test_open_only_build_equals_full_build_on_both_paths(self):
		"""(b) The open-only build writes the rows of the full build."""
		for path in ("company", "walk"):
			with self.subTest(path=path):
				build = _on_build_of(self.company, path)
				self.assertEqual(
					build_compare.diff(self.snap_off, build_compare.snapshot(self.company, build)), {}
				)
