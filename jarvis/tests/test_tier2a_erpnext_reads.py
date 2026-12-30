"""Validation + envelope tests for the Tier-2a ERPNext computed-read
tools: get_stock_balance, get_valuation_rate, scan_barcode,
get_balance_on, get_customer_outstanding, get_party_dashboard_info,
get_exchange_rate, get_fiscal_year, get_itemised_tax_breakup.

These tools wrap ERPNext helpers that depend on fully-configured
company / chart-of-accounts / item master / fiscal year records.
Seeding all of that for unit tests is heavy and brittle (the master-
data defaults differ across ERPNext releases). The tests here pin
the boundary contract - arg validation, envelope shape, perm gating -
by patching:

  - ``frappe.db.exists`` for the existence checks (so tests don't
    care whether the bench is seeded)
  - the underlying ERPNext helper itself (so we assert the wrapper
    forwards args + reshapes the return correctly)

The ERPNext computations themselves are tested upstream.
"""

from __future__ import annotations

import contextlib
from datetime import date as _date
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis.exceptions import InvalidArgumentError, PermissionDeniedError
from jarvis.tests import _erpnext_masters as masters
from jarvis.tools.get_balance_on import get_balance_on
from jarvis.tools.get_customer_outstanding import get_customer_outstanding
from jarvis.tools.get_exchange_rate import get_exchange_rate
from jarvis.tools.get_fiscal_year import get_fiscal_year
from jarvis.tools.get_itemised_tax_breakup import get_itemised_tax_breakup
from jarvis.tools.get_party_dashboard_info import get_party_dashboard_info
from jarvis.tools.get_stock_balance import get_stock_balance
from jarvis.tools.get_valuation_rate import get_valuation_rate
from jarvis.tools.scan_barcode import scan_barcode


def _all_exist():
	"""Patch ``frappe.db.exists`` to return True for every check.

	Used by happy-path tests where the test doesn't care whether the
	bench actually has the named master record - only whether the
	wrapper forwards correct args to the underlying helper.
	"""
	return patch("frappe.db.exists", return_value=True)


def _no_exists():
	"""Inverse of ``_all_exist`` - drives the InvalidArgumentError
	branches for "unknown <doctype>" without depending on the bench
	being unseeded."""
	return patch("frappe.db.exists", return_value=False)


def _allow_perm():
	"""Patch ``frappe.has_permission`` to return True so the wrappers
	don't bail at the perm gate during happy-path envelope tests."""
	return patch("frappe.has_permission", return_value=True)


# ---------------------------------------------------------------------
# get_stock_balance
# ---------------------------------------------------------------------


class TestGetStockBalance(FrappeTestCase):
	def test_rejects_empty_item_code(self):
		with self.assertRaises(InvalidArgumentError):
			get_stock_balance("", "_T-Warehouse")

	def test_rejects_empty_warehouse(self):
		with self.assertRaises(InvalidArgumentError):
			get_stock_balance("_T-Item", "")

	def test_rejects_unknown_item(self):
		with _no_exists(), self.assertRaises(InvalidArgumentError):
			get_stock_balance("Definitely-Not-An-Item", "_T-Warehouse")

	def test_returns_qty_envelope_without_rate(self):
		with (
			_all_exist(),
			patch(
				"erpnext.stock.utils.get_stock_balance",
				return_value=42.5,
			),
		):
			out = get_stock_balance("_T-Item", "_T-Warehouse")
		self.assertEqual(out, {"qty": 42.5})

	def test_returns_qty_and_rate_envelope_when_requested(self):
		with (
			_all_exist(),
			patch(
				"erpnext.stock.utils.get_stock_balance",
				return_value=(42.5, 12.75),
			),
		):
			out = get_stock_balance(
				"_T-Item",
				"_T-Warehouse",
				with_valuation_rate=True,
			)
		self.assertEqual(out, {"qty": 42.5, "rate": 12.75})


# ---------------------------------------------------------------------
# get_valuation_rate
# ---------------------------------------------------------------------


class TestGetValuationRate(FrappeTestCase):
	def test_rejects_empty_item(self):
		with self.assertRaises(InvalidArgumentError):
			get_valuation_rate("", "_T-Co")

	def test_rejects_empty_company(self):
		with self.assertRaises(InvalidArgumentError):
			get_valuation_rate("_T-Item", "")

	def test_returns_rate_envelope_from_bare_number(self):
		with (
			_all_exist(),
			_allow_perm(),
			patch(
				"erpnext.stock.get_item_details.get_valuation_rate",
				return_value=99.5,
			),
		):
			out = get_valuation_rate("_T-Item", "_T-Co")
		self.assertEqual(out, {"rate": 99.5})

	def test_returns_rate_envelope_from_dict(self):
		with (
			_all_exist(),
			_allow_perm(),
			patch(
				"erpnext.stock.get_item_details.get_valuation_rate",
				return_value={"valuation_rate": 88.0},
			),
		):
			out = get_valuation_rate("_T-Item", "_T-Co")
		self.assertEqual(out, {"rate": 88.0})


# ---------------------------------------------------------------------
# scan_barcode
# ---------------------------------------------------------------------


class TestScanBarcode(FrappeTestCase):
	def test_rejects_empty(self):
		with self.assertRaises(InvalidArgumentError):
			scan_barcode("")

	def test_returns_dict_envelope_when_helper_returns_dict(self):
		with patch(
			"erpnext.stock.utils.scan_barcode",
			return_value={"item_code": "X", "barcode": "012"},
		):
			out = scan_barcode("012")
		self.assertEqual(out, {"item_code": "X", "barcode": "012"})

	def test_returns_dict_when_helper_returns_frappe_dict(self):
		"""A real match comes back from ``frappe.db.get_value(..., as_dict=True)``, a
		``frappe._dict``: its ``__getattr__`` answers ``__dict__`` with None, so it must
		never be read as an object."""
		found = frappe._dict(barcode="012", item_code="X", uom="Nos")
		with (
			patch("erpnext.stock.utils.scan_barcode", return_value=found),
			patch("frappe.has_permission", return_value=True),
		):
			out = scan_barcode("012")
		self.assertEqual(out, {"barcode": "012", "item_code": "X", "uom": "Nos"})

	def test_returns_public_fields_when_helper_returns_an_object(self):
		class Result:
			def __init__(self):
				self.item_code = "X"
				self.serial_no = None
				self._cache = "hidden"

		with (
			patch("erpnext.stock.utils.scan_barcode", return_value=Result()),
			patch("frappe.has_permission", return_value=True),
		):
			out = scan_barcode("012")
		self.assertEqual(out, {"item_code": "X", "serial_no": None})


# ---------------------------------------------------------------------
# get_balance_on
# ---------------------------------------------------------------------


def _lookup(answers):
	"""A ``frappe.db.get_value`` stand-in that answers only the (doctype, field)
	pairs a test names. Any other lookup gets None, so a wrong lookup fails the test."""

	def get_value(doctype, name, field=None, *args, **kwargs):
		if isinstance(field, list):
			return {f: answers.get((doctype, f)) for f in field}
		return answers.get((doctype, field))

	return get_value


class TestGetBalanceOn(FrappeTestCase):
	def test_rejects_when_no_account_or_party(self):
		with self.assertRaises(InvalidArgumentError):
			get_balance_on()

	def test_returns_envelope_for_account_only(self):
		with (
			_all_exist(),
			patch(
				"erpnext.accounts.utils.get_balance_on",
				return_value=1500.0,
			),
		):
			out = get_balance_on(account="_T-Acct", date="2026-06-18")
		self.assertEqual(out["balance"], 1500.0)
		self.assertEqual(out["account"], "_T-Acct")
		self.assertEqual(out["date"], "2026-06-18")

	def test_default_basis_is_account_currency_and_is_echoed(self):
		with (
			_all_exist(),
			patch("erpnext.accounts.utils.get_balance_on", return_value=10.0) as helper,
			patch("frappe.db.get_value", side_effect=_lookup({("Account", "account_currency"): "USD"})),
		):
			out = get_balance_on(account="_T-Acct")
		self.assertIs(helper.call_args.kwargs["in_account_currency"], True)
		self.assertIs(out["in_account_currency"], True)
		self.assertEqual(out["currency"], "USD")

	def test_false_is_passed_through_and_echoes_the_company_currency(self):
		for flag in (False, 0, "false", "0"):
			with (
				_all_exist(),
				patch("erpnext.accounts.utils.get_balance_on", return_value=10.0) as helper,
				patch("frappe.db.get_value", side_effect=_lookup({("Company", "default_currency"): "INR"})),
			):
				out = get_balance_on(account="_T-Acct", company="_T-Co", in_account_currency=flag)
			self.assertIs(helper.call_args.kwargs["in_account_currency"], False, flag)
			self.assertIs(out["in_account_currency"], False)
			self.assertEqual(out["currency"], "INR")

	def test_true_spellings_keep_the_default(self):
		for flag in (True, 1, "true", "1", None):
			with (
				_all_exist(),
				patch("erpnext.accounts.utils.get_balance_on", return_value=10.0) as helper,
				patch("frappe.db.get_value", side_effect=_lookup({("Account", "account_currency"): "USD"})),
			):
				get_balance_on(account="_T-Acct", in_account_currency=flag)
			self.assertIs(helper.call_args.kwargs["in_account_currency"], True, flag)

	def test_bad_flag_is_rejected_before_the_helper_runs(self):
		for flag in (2, -1, 1.5, "maybe", "", [], {}):
			with (
				_all_exist(),
				patch("erpnext.accounts.utils.get_balance_on") as helper,
				self.assertRaises(InvalidArgumentError),
			):
				get_balance_on(account="_T-Acct", in_account_currency=flag)
			helper.assert_not_called()

	def test_party_balance_without_company_has_no_currency(self):
		with _all_exist(), patch("erpnext.accounts.utils.get_balance_on", return_value=5.0):
			in_party_currency = get_balance_on(party_type="Customer", party="_T-Cust")
			in_company_currency = get_balance_on(
				party_type="Customer", party="_T-Cust", in_account_currency=False
			)
		self.assertIsNone(in_party_currency["currency"])
		self.assertIsNone(in_company_currency["currency"])

	def test_party_balance_currency_is_the_party_account_currency(self):
		with (
			_all_exist(),
			patch("erpnext.accounts.utils.get_balance_on", return_value=5.0),
			patch("erpnext.accounts.party.get_party_account_currency", return_value="USD") as lookup,
		):
			out = get_balance_on(party_type="Customer", party="_T-Cust", company="_T-Co")
		lookup.assert_called_once_with("Customer", "_T-Cust", "_T-Co")
		self.assertEqual(out["currency"], "USD")

	def test_company_basis_without_company_takes_the_accounts_company(self):
		with (
			_all_exist(),
			patch("erpnext.accounts.utils.get_balance_on", return_value=5.0),
			patch(
				"frappe.db.get_value",
				side_effect=_lookup(
					{("Account", "company"): "_T-Co", ("Company", "default_currency"): "INR"}
				),
			) as lookup,
		):
			out = get_balance_on(account="_T-Acct", in_account_currency=False)
		self.assertEqual(out["currency"], "INR")
		account_reads = [c for c in lookup.call_args_list if c.args and c.args[0] == "Account"]
		self.assertEqual(len(account_reads), 1, "the account facts are read in one query")

	def test_party_balance_with_company_on_company_basis_is_the_company_currency(self):
		with (
			_all_exist(),
			patch("erpnext.accounts.utils.get_balance_on", return_value=5.0),
			patch("frappe.db.get_value", side_effect=_lookup({("Company", "default_currency"): "INR"})),
		):
			out = get_balance_on(
				party_type="Customer", party="_T-Cust", company="_T-Co", in_account_currency=False
			)
		self.assertEqual(out["currency"], "INR")
		self.assertIsNone(out["currency_note"])

	def test_party_balance_without_company_carries_a_currency_note(self):
		with _all_exist(), patch("erpnext.accounts.utils.get_balance_on", return_value=5.0):
			out = get_balance_on(party_type="Customer", party="_T-Cust")
		self.assertIsNotNone(out["currency_note"])
		self.assertIn("company", out["currency_note"])

	def test_account_balance_has_no_currency_note(self):
		with (
			_all_exist(),
			patch("erpnext.accounts.utils.get_balance_on", return_value=5.0),
			patch("frappe.db.get_value", side_effect=_lookup({("Account", "account_currency"): "USD"})),
		):
			out = get_balance_on(account="_T-Acct")
		self.assertIsNone(out["currency_note"])

	def test_non_group_account_in_a_foreign_currency_has_no_currency_note(self):
		answers = {
			("Account", "account_currency"): "USD",
			("Account", "company"): "_T-Co",
			("Company", "default_currency"): "INR",
		}
		with (
			_all_exist(),
			patch("erpnext.accounts.utils.get_balance_on", return_value=5.0),
			patch("frappe.db.get_value", side_effect=_lookup(answers)),
		):
			out = get_balance_on(account="_T-Acct")
		self.assertEqual(out["currency"], "USD")
		self.assertIsNone(out["currency_note"])

	def test_empty_account_currency_falls_back_to_the_company_currency(self):
		answers = {
			("Account", "account_currency"): None,
			("Account", "company"): "_T-Co",
			("Company", "default_currency"): "INR",
		}
		with (
			_all_exist(),
			patch("erpnext.accounts.utils.get_balance_on", return_value=5.0),
			patch("frappe.db.get_value", side_effect=_lookup(answers)),
		):
			out = get_balance_on(account="_T-Acct")
		self.assertEqual(out["currency"], "INR")
		self.assertIsNone(out["currency_note"])

	def test_party_currency_lookup_failure_gives_null_and_is_logged(self):
		with (
			_all_exist(),
			patch("erpnext.accounts.utils.get_balance_on", return_value=5.0),
			patch("erpnext.accounts.party.get_party_account_currency", side_effect=frappe.ValidationError),
			patch("frappe.log_error") as log_error,
		):
			out = get_balance_on(party_type="Customer", party="_T-Cust", company="_T-Co")
		self.assertIsNone(out["currency"])
		self.assertIn("could not be determined", out["currency_note"])
		log_error.assert_called_once()
		self.assertEqual(log_error.call_args.kwargs["title"], "jarvis.get_balance_on.currency_lookup")
		self.assertIn(
			"party_type=Customer party=_T-Cust company=_T-Co", log_error.call_args.kwargs["message"]
		)

	def test_failed_error_log_write_still_gives_the_degraded_result_and_a_trace(self):
		with (
			_all_exist(),
			patch("erpnext.accounts.utils.get_balance_on", return_value=5.0),
			patch("erpnext.accounts.party.get_party_account_currency", side_effect=frappe.ValidationError),
			patch("frappe.get_traceback", return_value="TB-MARK"),
			patch("frappe.log_error", side_effect=RuntimeError("log insert failed")),
			patch("frappe.logger") as logger,
		):
			out = get_balance_on(party_type="Customer", party="_T-Cust", company="_T-Co")
		self.assertIsNone(out["currency"])
		self.assertIn("could not be determined", out["currency_note"])
		logger.return_value.exception.assert_called_once()
		self.assertIn("_T-Cust", str(logger.return_value.exception.call_args))
		self.assertIn("TB-MARK", logger.return_value.exception.call_args.args)

	def test_a_logger_that_cannot_open_its_file_still_gives_the_degraded_result(self):
		with (
			_all_exist(),
			patch("erpnext.accounts.utils.get_balance_on", return_value=5.0),
			patch("erpnext.accounts.party.get_party_account_currency", side_effect=frappe.ValidationError),
			patch("frappe.log_error", side_effect=RuntimeError("log insert failed")),
			patch("frappe.logger", side_effect=OSError("read-only logs")),
		):
			out = get_balance_on(party_type="Customer", party="_T-Cust", company="_T-Co")
		self.assertIsNone(out["currency"])
		self.assertIn("could not be determined", out["currency_note"])

	def test_group_account_with_a_blank_account_currency_carries_a_currency_note(self):
		with (
			_all_exist(),
			patch("erpnext.accounts.utils.get_balance_on", return_value=5.0),
			patch(
				"frappe.db.get_value",
				side_effect=_lookup(
					{
						("Account", "is_group"): 1,
						("Account", "account_currency"): None,
						("Account", "company"): "_T-Co",
						("Company", "default_currency"): "INR",
					}
				),
			),
		):
			out = get_balance_on(account="_T-Group")
		self.assertIn("group account", out["currency_note"])
		self.assertEqual(out["currency"], "INR")

	def test_group_account_in_company_currency_has_no_currency_note(self):
		with (
			_all_exist(),
			patch("erpnext.accounts.utils.get_balance_on", return_value=5.0),
			patch(
				"frappe.db.get_value",
				side_effect=_lookup(
					{
						("Account", "is_group"): 1,
						("Account", "account_currency"): "INR",
						("Account", "company"): "_T-Co",
						("Company", "default_currency"): "INR",
					}
				),
			),
		):
			out = get_balance_on(account="_T-Group")
		self.assertIsNone(out["currency_note"])

	def test_group_account_on_company_basis_has_no_currency_note(self):
		with (
			_all_exist(),
			patch("erpnext.accounts.utils.get_balance_on", return_value=5.0),
			patch(
				"frappe.db.get_value",
				side_effect=_lookup(
					{
						("Account", "is_group"): 1,
						("Account", "account_currency"): "USD",
						("Account", "company"): "_T-Co",
						("Company", "default_currency"): "INR",
					}
				),
			),
		):
			out = get_balance_on(account="_T-Group", in_account_currency=False)
		self.assertIsNone(out["currency_note"])
		self.assertEqual(out["currency"], "INR")

	def test_group_account_in_a_foreign_currency_carries_a_currency_note(self):
		with (
			_all_exist(),
			patch("erpnext.accounts.utils.get_balance_on", return_value=5.0),
			patch(
				"frappe.db.get_value",
				side_effect=_lookup(
					{
						("Account", "is_group"): 1,
						("Account", "account_currency"): "USD",
						("Account", "company"): "_T-Co",
						("Company", "default_currency"): "INR",
					}
				),
			),
		):
			out = get_balance_on(account="_T-Group")
		self.assertIn("group account", out["currency_note"])
		self.assertEqual(out["currency"], "USD")


class TestGetBalanceOnCurrencyBasis(FrappeTestCase):
	"""A USD account with two GL Entries booked at 83 / 85: ERPNext sums the account
	currency columns by default and the company currency columns when asked."""

	COMPANY = masters.COMPANY
	ACCOUNT = f"_JBO USD Debtors - {masters.ABBR}"

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		masters.clear_cache_after_rollback(cls)
		masters.ensure_fiscal_years("2026-06-18", "2026-06-30")
		company = masters.ensure_ledger_company()
		cls.COMPANY = company
		cls.ACCOUNT = f"_JBO USD Debtors - {masters.ABBR}"
		if not frappe.db.exists("Account", cls.ACCOUNT):
			frappe.get_doc(
				{
					"doctype": "Account",
					"account_name": "_JBO USD Debtors",
					"company": company,
					"account_currency": "USD",
					"account_type": "Receivable",
					"root_type": "Asset",
					"report_type": "Balance Sheet",
					"is_group": 0,
				}
			).db_insert()
		gl = {
			"account": cls.ACCOUNT,
			"company": company,
			"account_currency": "USD",
			"posting_date": "2026-06-18",
			"is_cancelled": 0,
			"docstatus": 1,
		}
		for name, debit, credit, debit_ac, credit_ac in (
			("_JBO-GLE-1", 8300, 0, 100, 0),  # 100 USD at 83
			("_JBO-GLE-2", 0, 1700, 0, 20),  # 20 USD at 85
		):
			frappe.get_doc(
				{
					"doctype": "GL Entry",
					"name": name,
					"debit": debit,
					"credit": credit,
					"debit_in_account_currency": debit_ac,
					"credit_in_account_currency": credit_ac,
					**gl,
				}
			).db_insert()

	def test_default_is_the_account_currency_balance(self):
		out = get_balance_on(account=self.ACCOUNT, date="2026-06-30", company=self.COMPANY)
		self.assertEqual(out["balance"], 80.0)
		self.assertIs(out["in_account_currency"], True)
		self.assertEqual(out["currency"], "USD")

	def test_false_is_the_company_currency_balance(self):
		out = get_balance_on(
			account=self.ACCOUNT, date="2026-06-30", company=self.COMPANY, in_account_currency=False
		)
		self.assertEqual(out["balance"], 6600.0)
		self.assertIs(out["in_account_currency"], False)
		self.assertEqual(out["currency"], "INR")

	def test_company_defaults_to_the_accounts_company(self):
		out = get_balance_on(account=self.ACCOUNT, date="2026-06-30", in_account_currency=False)
		self.assertEqual(out["balance"], 6600.0)
		self.assertEqual(out["currency"], "INR")

	def test_bad_flag_is_rejected(self):
		with self.assertRaises(InvalidArgumentError):
			get_balance_on(account=self.ACCOUNT, in_account_currency="no thanks")


# ---------------------------------------------------------------------
# get_customer_outstanding
# ---------------------------------------------------------------------


class TestGetCustomerOutstanding(FrappeTestCase):
	def test_rejects_empty_customer(self):
		with self.assertRaises(InvalidArgumentError):
			get_customer_outstanding("", "Any-Co")

	def test_returns_envelope(self):
		with (
			_all_exist(),
			_allow_perm(),
			patch(
				"jarvis.tools.get_customer_outstanding._gl_outstanding",
				return_value=2500.0,
			),
		):
			out = get_customer_outstanding("_T-Customer", "_T-Co")
		self.assertEqual(out["outstanding"], 2500.0)
		self.assertEqual(out["customer"], "_T-Customer")
		self.assertEqual(out["company"], "_T-Co")


# ---------------------------------------------------------------------
# get_party_dashboard_info
# ---------------------------------------------------------------------


class TestGetPartyDashboardInfo(FrappeTestCase):
	def test_rejects_invalid_party_type(self):
		with self.assertRaises(InvalidArgumentError):
			get_party_dashboard_info("Employee", "any")

	def test_rejects_empty_party(self):
		with self.assertRaises(InvalidArgumentError):
			get_party_dashboard_info("Customer", "")

	def test_returns_envelope(self):
		with (
			_all_exist(),
			_allow_perm(),
			patch(
				"erpnext.accounts.party.get_dashboard_info",
				return_value=[{"company": "X", "total_unpaid": 100}],
			),
		):
			out = get_party_dashboard_info("Customer", "_T-Customer")
		self.assertEqual(out["party_type"], "Customer")
		self.assertEqual(out["party"], "_T-Customer")
		self.assertEqual(out["dashboard"], [{"company": "X", "total_unpaid": 100}])


# ---------------------------------------------------------------------
# get_exchange_rate
# ---------------------------------------------------------------------


class TestGetExchangeRate(FrappeTestCase):
	def test_rejects_empty(self):
		with self.assertRaises(InvalidArgumentError):
			get_exchange_rate("", "INR")

	def test_returns_envelope(self):
		with (
			_all_exist(),
			patch(
				"erpnext.setup.utils.get_exchange_rate",
				return_value=83.25,
			),
		):
			out = get_exchange_rate("USD", "INR", "2026-06-18")
		self.assertEqual(out["rate"], 83.25)
		self.assertEqual(out["from_currency"], "USD")
		self.assertEqual(out["to_currency"], "INR")
		self.assertEqual(out["transaction_date"], "2026-06-18")


# ---------------------------------------------------------------------
# get_fiscal_year
# ---------------------------------------------------------------------


class TestGetFiscalYear(FrappeTestCase):
	def test_rejects_when_neither_date_nor_fiscal_year(self):
		with self.assertRaises(InvalidArgumentError):
			get_fiscal_year()

	def test_returns_envelope(self):
		with (
			_all_exist(),
			patch(
				"erpnext.accounts.utils.get_fiscal_year",
				return_value=("FY26", _date(2025, 4, 1), _date(2026, 3, 31)),
			),
		):
			out = get_fiscal_year(date="2025-12-15")
		self.assertEqual(out["fiscal_year"], "FY26")
		self.assertEqual(out["year_start_date"], "2025-04-01")
		self.assertEqual(out["year_end_date"], "2026-03-31")


# ---------------------------------------------------------------------
# get_itemised_tax_breakup
# ---------------------------------------------------------------------


class TestGetItemisedTaxBreakup(FrappeTestCase):
	def test_rejects_unsupported_doctype(self):
		with self.assertRaises(InvalidArgumentError):
			get_itemised_tax_breakup("Address", "x")

	def test_rejects_empty_name(self):
		with self.assertRaises(InvalidArgumentError):
			get_itemised_tax_breakup("Sales Invoice", "")

	def test_rejects_unknown_doc(self):
		with _no_exists(), self.assertRaises(InvalidArgumentError):
			get_itemised_tax_breakup("Sales Invoice", "SINV-not-a-real-doc")

	def test_returns_envelope(self):
		# The wrapper calls frappe.get_doc to load the source; rather
		# than seed a Sales Invoice (heavy + brittle across releases)
		# we patch get_doc to return a sentinel and assert the loaded doc
		# was handed to the compat shim.
		#
		# Patch the shim, NOT erpnext's get_itemised_tax: ERPNext 15 takes the
		# taxes child table and 16 takes the document, so a mock standing in for
		# the erpnext function pins one major's calling convention and passes on
		# both. That is how the 'SalesInvoice' object is not iterable bug reached
		# production. Which object each major receives is asserted for real in
		# tests/test_compat_frappe_versions.py.
		sentinel_doc = object()
		with (
			_all_exist(),
			_allow_perm(),
			patch(
				"frappe.get_doc",
				return_value=sentinel_doc,
			),
			patch(
				"jarvis.compat.itemised_tax",
				return_value={"_T-Item": {"VAT - X": 18.0}},
			) as git,
		):
			out = get_itemised_tax_breakup("Sales Invoice", "SINV-001")
		git.assert_called_once()
		self.assertIs(git.call_args.args[0], sentinel_doc)
		self.assertEqual(out["doctype"], "Sales Invoice")
		self.assertEqual(out["name"], "SINV-001")
		self.assertEqual(out["itemised_tax"], {"_T-Item": {"VAT - X": 18.0}})


# ---------------------------------------------------------------------
# Real permission-path regression tests (F13/F14/F15/F16 - see
# .superpowers/sdd/audit-findings.md). Unlike the envelope tests above
# (which patch frappe.has_permission/frappe.db.exists to pin the boundary
# contract without heavy master-data), these exercise real
# frappe.has_permission decisions against real users/roles/records so the
# permission checks the fix added are proven end to end, not just wired.
# ---------------------------------------------------------------------

PERM_COMPANY_A = "_JPL Perm Company A"
PERM_COMPANY_B = "_JPL Perm Company B"
PERM_ITEM_GROUP = "_JPL Perm Test Item Group"
PERM_UOM = "_JPL Perm Nos"
PERM_ITEM = "_JPL Perm Test Item"
PERM_CUSTOMER = "_JPL Perm Test Customer"
PERM_WAREHOUSE = "_JPL Perm Test Warehouse"
ROLE_NO_GRANTS = "JPL Perm No Grants Role"
USER_NO_GRANTS = "jpl-perm-no-grants@example.com"
USER_ITEM_READER = "jpl-perm-item-reader@example.com"
# Sales User grants role-level Customer + Company read, but this user is
# additionally scoped by a Company User Permission to PERM_COMPANY_A only -
# exactly the "restricted via a Company User Permission" case the audit
# findings call out. Accounts User adds the ledger read the balance tools
# require, so these cases exercise the company scope, not the ledger gate.
USER_COMPANY_SCOPED = "jpl-perm-company-scoped@example.com"
# Plain Sales User: reads Customers and Accounts but no ledger, the persona
# the balance tools' ledger gate exists for.
USER_SALES_ONLY = "jpl-perm-sales-only@example.com"
# Plain Purchase User: no GL Entry read, but ERPNext lets it run Accounts
# Payable, so it may see a Supplier balance and nothing else.
USER_PURCHASE_ONLY = "jpl-perm-purchase-only@example.com"
# ERPNext's stock "Auditor" role (GL Entry read, Company "select" only -
# not "read") combined with "Sales Manager" (Customer read, no Company
# permission of any kind) for party read - together, real stock roles
# that add up to GL/party read with NO Company read anywhere and no
# Company User Permission at all. This is exactly the over-block Fix A
# addresses: gating on Company-doctype read (rather than Company User
# Permission scope) would deny this combination outright.
USER_AUDITOR_LIKE = "jpl-perm-auditor-like@example.com"


def _ensure_role(name: str) -> None:
	if not frappe.db.exists("Role", name):
		frappe.get_doc(
			{
				"doctype": "Role",
				"role_name": name,
				"desk_access": 1,
				"is_custom": 1,
			}
		).insert(ignore_permissions=True)


def _ensure_user(email: str, roles: tuple) -> None:
	if not frappe.db.exists("User", email):
		frappe.get_doc(
			{
				"doctype": "User",
				"email": email,
				"first_name": email.split("@")[0],
				"send_welcome_email": 0,
				"enabled": 1,
				"user_type": "System User",
			}
		).insert(ignore_permissions=True)
	user = frappe.get_doc("User", email)
	if "System Manager" in frappe.get_roles(email):
		user.remove_roles("System Manager")
	missing = [r for r in roles if r not in frappe.get_roles(email)]
	if missing:
		user.add_roles(*missing)


def _ensure_company(name: str, abbr: str) -> None:
	if frappe.db.exists("Company", name):
		return
	# Skip default chart-of-accounts / warehouse / tax-template creation -
	# this fixture only needs a Company row for permission checks, not a
	# functioning ledger, and CI sites may be missing the fixtures those
	# hooks depend on (e.g. Warehouse Type "Transit").
	frappe.local.flags.ignore_chart_of_accounts = True
	try:
		frappe.get_doc(
			{
				"doctype": "Company",
				"company_name": name,
				"abbr": abbr,
				"default_currency": "INR",
				"country": "India",
				# COA is skipped above, so this company has NO default inventory
				# account; perpetual inventory MUST be off or erpnext refuses to
				# create a Warehouse here ("Please set Account in Warehouse ... or
				# Default Inventory Account in Company"). This showed up only under
				# some test-shard orderings; the fixture never posts stock, so
				# disabling it just lets _ensure_warehouse succeed deterministically.
				"enable_perpetual_inventory": 0,
			}
		).insert(ignore_permissions=True)
		# Belt-and-suspenders: if a Company hook re-enabled it on insert, force off
		# before any Warehouse is created against this company.
		if frappe.db.get_value("Company", name, "enable_perpetual_inventory"):
			frappe.db.set_value("Company", name, "enable_perpetual_inventory", 0)
	finally:
		frappe.local.flags.ignore_chart_of_accounts = False


def _ensure_item(name: str) -> None:
	if frappe.db.exists("Item", name):
		return
	if not frappe.db.exists("Item Group", PERM_ITEM_GROUP):
		frappe.get_doc(
			{
				"doctype": "Item Group",
				"item_group_name": PERM_ITEM_GROUP,
				"is_group": 0,
			}
		).insert(ignore_permissions=True)
	if not frappe.db.exists("UOM", PERM_UOM):
		frappe.get_doc({"doctype": "UOM", "uom_name": PERM_UOM}).insert(ignore_permissions=True)
	frappe.get_doc(
		{
			"doctype": "Item",
			"item_code": name,
			"item_name": name,
			"item_group": PERM_ITEM_GROUP,
			"stock_uom": PERM_UOM,
		}
	).insert(ignore_permissions=True)


def _ensure_warehouse(name: str, company: str) -> str:
	existing = frappe.db.exists("Warehouse", {"warehouse_name": name, "company": company})
	if existing:
		return existing
	doc = frappe.get_doc(
		{
			"doctype": "Warehouse",
			"warehouse_name": name,
			"company": company,
		}
	)
	# Upstream erpnext develop now validates a new Warehouse against the
	# company's inventory account (Warehouse.validate_inventory_account ->
	# get_warehouse_account), and this fixture's companies deliberately skip
	# chart-of-accounts creation - they exist for permission checks, not a
	# ledger. Use the escape flag upstream provides for exactly this case
	# (harmless on older erpnext that predates the validation).
	doc.flags.ignore_inventory_account_validation = True
	doc.insert(ignore_permissions=True)
	return doc.name


def _ensure_customer(name: str) -> str:
	existing = frappe.db.exists("Customer", {"customer_name": name})
	if existing:
		return existing
	doc = frappe.get_doc(
		{
			"doctype": "Customer",
			"customer_name": name,
			"customer_type": "Company",
		}
	)
	doc.insert(ignore_permissions=True)
	return doc.name


def _ensure_user_permission(user: str, allow: str, for_value: str) -> None:
	if frappe.db.exists("User Permission", {"user": user, "allow": allow, "for_value": for_value}):
		return
	frappe.get_doc(
		{
			"doctype": "User Permission",
			"user": user,
			"allow": allow,
			"for_value": for_value,
		}
	).insert(ignore_permissions=True)


@contextlib.contextmanager
def _as(user: str):
	orig = frappe.session.user
	frappe.set_user(user)
	try:
		yield
	finally:
		frappe.set_user(orig)


class CrossCompanyPermTestCase(FrappeTestCase):
	"""Shared fixture for the F13/F14/F15/F16 permission-path tests."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		# Roles/users are cheap, harmless to leave committed (reused
		# idempotently across runs, mirrors test_permlevel_leak.py).
		_ensure_role(ROLE_NO_GRANTS)
		_ensure_user(USER_NO_GRANTS, roles=(ROLE_NO_GRANTS,))
		_ensure_user(USER_ITEM_READER, roles=("Stock User",))
		_ensure_user(USER_COMPANY_SCOPED, roles=("Sales User", "Accounts User"))
		_ensure_user(USER_SALES_ONLY, roles=("Sales User",))
		_ensure_user(USER_PURCHASE_ONLY, roles=("Purchase User",))
		_ensure_user(USER_AUDITOR_LIKE, roles=("Auditor", "Sales Manager"))
		frappe.db.commit()
		# Company/Item/Customer/User Permission are NOT committed - unlike
		# roles/users, a leftover Company row changes production inference
		# elsewhere (e.g. the agent scope resolver's "single Company on
		# the site" fallback), so these must vanish via FrappeTestCase's
		# automatic per-class rollback rather than persist across test
		# modules. They're still visible within this class's own
		# transaction (same DB connection), which is all these tests need.
		_ensure_company(PERM_COMPANY_A, "JPLA")
		_ensure_company(PERM_COMPANY_B, "JPLB")
		_ensure_item(PERM_ITEM)
		cls.customer = _ensure_customer(PERM_CUSTOMER)
		cls.warehouse = _ensure_warehouse(PERM_WAREHOUSE, PERM_COMPANY_A)
		_ensure_user_permission(USER_COMPANY_SCOPED, "Company", PERM_COMPANY_A)

	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")

	def tearDown(self):
		frappe.set_user("Administrator")
		super().tearDown()


class TestScanBarcodePermissionGate(CrossCompanyPermTestCase):
	"""F16: scan_barcode must gate on Item / Warehouse read permission -
	the underlying erpnext helper performs none itself."""

	def test_restricted_user_denied(self):
		with (
			_as(USER_NO_GRANTS),
			patch(
				"erpnext.stock.utils.scan_barcode",
				return_value={"item_code": PERM_ITEM, "barcode": "012"},
			),
			self.assertRaises(frappe.PermissionError),
		):
			scan_barcode("012")

	def test_item_reader_still_succeeds(self):
		with (
			_as(USER_ITEM_READER),
			patch(
				"erpnext.stock.utils.scan_barcode",
				return_value={"item_code": PERM_ITEM, "barcode": "012"},
			),
		):
			out = scan_barcode("012")
		self.assertEqual(out["item_code"], PERM_ITEM)

	def test_restricted_user_denied_for_warehouse_match(self):
		# The erpnext helper's Warehouse branch (scanning a warehouse name
		# itself, e.g. a bin-location barcode) returns {"warehouse": ...}
		# with no permission check of its own - this must be gated too.
		with (
			_as(USER_NO_GRANTS),
			patch(
				"erpnext.stock.utils.scan_barcode",
				return_value={"warehouse": self.warehouse},
			),
			self.assertRaises(frappe.PermissionError),
		):
			scan_barcode("WH-012")

	def test_warehouse_reader_still_succeeds_for_warehouse_match(self):
		# Stock User has role-level Warehouse read.
		with (
			_as(USER_ITEM_READER),
			patch(
				"erpnext.stock.utils.scan_barcode",
				return_value={"warehouse": self.warehouse},
			),
		):
			out = scan_barcode("WH-012")
		self.assertEqual(out["warehouse"], self.warehouse)


class TestGetCustomerOutstandingCompanyPermission(CrossCompanyPermTestCase):
	"""F13: company must be permission-checked, not just the customer."""

	def test_company_scoped_user_denied_for_other_company(self):
		with (
			_as(USER_COMPANY_SCOPED),
			patch(
				"jarvis.tools.get_customer_outstanding._gl_outstanding",
				return_value=2500.0,
			),
			self.assertRaises(PermissionDeniedError),
		):
			get_customer_outstanding(self.customer, PERM_COMPANY_B)

	def test_company_scoped_user_allowed_for_own_company(self):
		with (
			_as(USER_COMPANY_SCOPED),
			patch(
				"jarvis.tools.get_customer_outstanding._gl_outstanding",
				return_value=2500.0,
			),
		):
			out = get_customer_outstanding(self.customer, PERM_COMPANY_A)
		self.assertEqual(out["outstanding"], 2500.0)


class TestGetPartyDashboardInfoCompanyStrip(CrossCompanyPermTestCase):
	"""F14: dashboard entries for companies the caller can't read must be
	stripped, not just gated on the party itself."""

	def test_company_scoped_user_only_sees_own_company_entry(self):
		with (
			_as(USER_COMPANY_SCOPED),
			patch(
				"erpnext.accounts.party.get_dashboard_info",
				return_value=[
					{"company": PERM_COMPANY_A, "total_unpaid": 100},
					{"company": PERM_COMPANY_B, "total_unpaid": 999},
				],
			),
		):
			out = get_party_dashboard_info("Customer", self.customer)
		companies = [d["company"] for d in out["dashboard"]]
		self.assertEqual(companies, [PERM_COMPANY_A])

	def test_unrestricted_user_sees_every_company_entry(self):
		# No Company User Permission at all -> role-level Company read
		# (granted broadly to most ERP roles) is unrestricted, so both
		# entries must survive the strip.
		with (
			_as("Administrator"),
			patch(
				"erpnext.accounts.party.get_dashboard_info",
				return_value=[
					{"company": PERM_COMPANY_A, "total_unpaid": 100},
					{"company": PERM_COMPANY_B, "total_unpaid": 999},
				],
			),
		):
			out = get_party_dashboard_info("Customer", self.customer)
		companies = {d["company"] for d in out["dashboard"]}
		self.assertEqual(companies, {PERM_COMPANY_A, PERM_COMPANY_B})


class TestGetBalanceOnCompanyPermission(CrossCompanyPermTestCase):
	"""F15: an explicit company must be permission-checked, and party-only
	mode (which otherwise sums across every company) must not silently
	blend in companies a restricted caller can't read."""

	def test_company_scoped_user_denied_for_other_company(self):
		with _as(USER_COMPANY_SCOPED), self.assertRaises(PermissionDeniedError):
			get_balance_on(account=None, party_type="Customer", party=self.customer, company=PERM_COMPANY_B)

	def test_company_scoped_user_allowed_for_own_company(self):
		with (
			_as(USER_COMPANY_SCOPED),
			patch(
				"erpnext.accounts.utils.get_balance_on",
				return_value=500.0,
			),
		):
			out = get_balance_on(party_type="Customer", party=self.customer, company=PERM_COMPANY_A)
		self.assertEqual(out["balance"], 500.0)

	def test_company_scoped_user_must_pass_company_in_party_only_mode(self):
		with _as(USER_COMPANY_SCOPED), self.assertRaises(InvalidArgumentError):
			get_balance_on(party_type="Customer", party=self.customer)

	def test_unrestricted_user_party_only_mode_still_works(self):
		with (
			_as("Administrator"),
			patch(
				"erpnext.accounts.utils.get_balance_on",
				return_value=750.0,
			),
		):
			out = get_balance_on(party_type="Customer", party=self.customer)
		self.assertEqual(out["balance"], 750.0)


class TestBalanceToolsNeedLedgerRead(CrossCompanyPermTestCase):
	"""A balance is a ledger sum: Customer or Account read is not enough.
	A Sales User reads both, but has no GL Entry read and can't run
	Accounts Receivable, so every balance mode must refuse it, without
	reaching the ERPNext helper."""

	def test_preconditions_sales_user_reads_customer_and_account(self):
		# Without these the refusals below would pass for the wrong reason.
		self.assertTrue(frappe.has_permission("Customer", "read", doc=self.customer, user=USER_SALES_ONLY))
		self.assertTrue(frappe.has_permission("Account", "read", user=USER_SALES_ONLY))
		self.assertFalse(frappe.has_permission("GL Entry", "read", user=USER_SALES_ONLY))

	def test_customer_outstanding_refused(self):
		with (
			_as(USER_SALES_ONLY),
			patch("jarvis.tools.get_customer_outstanding._gl_outstanding") as helper,
			self.assertRaises(PermissionDeniedError),
		):
			get_customer_outstanding(self.customer, PERM_COMPANY_A)
		helper.assert_not_called()

	def test_party_balance_refused(self):
		with (
			_as(USER_SALES_ONLY),
			patch("erpnext.accounts.utils.get_balance_on") as helper,
			self.assertRaises(PermissionDeniedError),
		):
			get_balance_on(party_type="Customer", party=self.customer, company=PERM_COMPANY_A)
		helper.assert_not_called()

	def test_account_balance_refused(self):
		with (
			_as(USER_SALES_ONLY),
			_all_exist(),
			patch("erpnext.accounts.utils.get_balance_on") as helper,
			self.assertRaises(PermissionDeniedError),
		):
			get_balance_on(account="_T-Acct")
		helper.assert_not_called()

	def test_payable_report_allows_supplier_balance_only(self):
		from jarvis.tools._ledger_access import can_read_ledger

		with _as(USER_PURCHASE_ONLY):
			self.assertTrue(can_read_ledger("Supplier"))
			self.assertFalse(can_read_ledger("Customer"))
			self.assertFalse(can_read_ledger(None))


class TestAuditorLikeCompanyScope(CrossCompanyPermTestCase):
	"""Fix A: company scoping must be by Company User Permission, not
	Company-doctype read - so a real, non-Administrator user with GL/party
	read but NO Company read anywhere (like ERPNext's stock "Auditor"
	role) and no Company User Permission is allowed, not denied. Using
	Administrator wouldn't catch a regression here (Administrator bypasses
	frappe.has_permission entirely), so USER_AUDITOR_LIKE genuinely lacks
	Company read via any of its roles - see the constant's docstring."""

	def test_get_customer_outstanding_allowed_without_company_read(self):
		with (
			_as(USER_AUDITOR_LIKE),
			patch(
				"jarvis.tools.get_customer_outstanding._gl_outstanding",
				return_value=42.0,
			),
		):
			out = get_customer_outstanding(self.customer, PERM_COMPANY_A)
		self.assertEqual(out["outstanding"], 42.0)

	def test_get_party_dashboard_info_keeps_entry_without_company_read(self):
		with (
			_as(USER_AUDITOR_LIKE),
			patch(
				"erpnext.accounts.party.get_dashboard_info",
				return_value=[{"company": PERM_COMPANY_A, "total_unpaid": 10}],
			),
		):
			out = get_party_dashboard_info("Customer", self.customer)
		self.assertEqual([d["company"] for d in out["dashboard"]], [PERM_COMPANY_A])

	def test_get_balance_on_allowed_without_company_read(self):
		with (
			_as(USER_AUDITOR_LIKE),
			patch(
				"erpnext.accounts.utils.get_balance_on",
				return_value=333.0,
			),
		):
			out = get_balance_on(party_type="Customer", party=self.customer, company=PERM_COMPANY_A)
		self.assertEqual(out["balance"], 333.0)
