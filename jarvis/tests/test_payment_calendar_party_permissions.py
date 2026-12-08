"""Party scopes omitted by the standard report must never imply company coverage."""

from decimal import Decimal
from unittest import TestCase
from unittest.mock import patch

import frappe
from frappe.utils import add_days

from jarvis.payment_calendar import batch_permission
from jarvis.payment_calendar.permissions import visible_names
from jarvis.payment_calendar.sources import read_obligations
from jarvis.tests.batch_permission_fixtures import HOOK_PATH, HOOK_STATE, hooks
from jarvis.tests.payment_calendar_fixtures import CalendarFixtures, require_calendar_test_site

_selected_supplier = None


def supplier_query_condition(user=None, doctype=None):
	return "`tabSupplier`.`name` = " + frappe.db.escape(_selected_supplier)


class TestPaymentCalendarPartyPermissions(TestCase):
	def setUp(self):
		require_calendar_test_site()
		frappe.set_user("Administrator")
		frappe.db.savepoint("calendar_party_scope")
		self.fx = CalendarFixtures()
		self.fx.invoice((100,))
		if not frappe.db.exists("Party Type", "Employee"):
			frappe.get_doc(
				{
					"doctype": "Party Type",
					"name": "Employee",
					"party_type": "Employee",
					"account_type": "Payable",
				}
			).db_insert()
		else:
			frappe.db.set_value("Party Type", "Employee", "account_type", "Payable")
		self.a = self.employee("EmployeeA", 30)
		self.b = self.employee("EmployeeB", 70)

	def tearDown(self):
		global _selected_supplier
		_selected_supplier = None
		frappe.set_user("Administrator")
		frappe.db.rollback(save_point="calendar_party_scope")
		frappe.clear_cache(doctype="Employee")
		frappe.clear_cache(doctype="Purchase Invoice")

	def employee(self, suffix, amount):
		name = self.fx.insert(
			"Employee",
			suffix,
			employee_name="Calendar employee",
			first_name="Calendar",
			status="Active",
			company=self.fx.company,
		)
		voucher = self.fx.insert(
			"Journal Entry",
			suffix + "JE",
			company=self.fx.company,
			posting_date=self.fx.today,
			docstatus=1,
			bill_no=suffix,
			bill_date=self.fx.today,
		)
		self.fx.insert(
			"Payment Ledger Entry",
			suffix + "PLE",
			company=self.fx.company,
			posting_date=self.fx.today,
			account=self.fx.payable,
			account_type="Payable",
			account_currency="INR",
			party_type="Employee",
			party=name,
			voucher_type="Journal Entry",
			voucher_no=voucher,
			against_voucher_type="Journal Entry",
			against_voucher_no=voucher,
			amount=amount,
			amount_in_account_currency=amount,
			delinked=0,
		)
		return name

	def read(self):
		return read_obligations(
			self.fx.company, "Payable", self.fx.today, self.fx.today, add_days(self.fx.today, 40)
		)

	def user(self, applicable=None):
		user = self.fx.user()
		if applicable is not False:
			frappe.get_doc(
				{
					"doctype": "User Permission",
					"user": user,
					"allow": "Employee",
					"for_value": self.a,
					"apply_to_all_doctypes": int(applicable is None),
					"applicable_for": applicable,
				}
			).insert(ignore_permissions=True)
		frappe.clear_cache(user=user)
		frappe.set_user(user)
		return user

	def test_employee_permission_is_an_incomplete_company_obligation_scope(self):
		self.user()
		result = self.read()
		self.assertTrue(any(row["party"] == self.a for row in result["rows"]))
		self.assertFalse(any(row["party"] == self.b for row in result["rows"]))
		self.assertFalse(result["complete_for_company"])

	def test_permission_applicable_to_another_document_cannot_claim_company_coverage(self):
		self.user("ToDo")
		result = self.read()
		self.assertFalse(any(row["party_type"] == "Employee" for row in result["rows"]))
		self.assertFalse(result["complete_for_company"])

	def test_select_only_employee_access_is_sufficient_for_financial_party_ids(self):
		frappe.db.set_value(
			"Custom DocPerm", {"parent": "Employee", "role": "Accounts Manager"}, {"read": 0, "select": 1}
		)
		self.fx.insert(
			"Custom DocPerm",
			"EmployeeSelect",
			parent="Employee",
			role="Accounts Manager",
			permlevel=0,
			read=0,
			**{"select": 1},
		)
		frappe.clear_cache(doctype="Employee")
		self.user(False)
		self.assertFalse(frappe.has_permission("Employee", "read", doc=self.a))
		self.assertIn(
			self.a, frappe.get_list("Employee", filters={"name": ["in", [self.a, self.b]]}, pluck="name")
		)
		result = self.read()
		self.assertTrue(any(row["party"] == self.a for row in result["rows"]))
		self.assertTrue(any(row["party"] == self.b for row in result["rows"]))
		self.assertTrue(result["complete_for_company"])

	def test_supplier_custom_query_scope_cannot_leak_a_hidden_party(self):
		global _selected_supplier
		_selected_supplier = self.fx.supplier
		hidden = self.fx.insert(
			"Supplier", "HiddenSupplier", supplier_name="Hidden fixture", supplier_type="Company", disabled=0
		)
		self.fx.invoice((100,), supplier=hidden)
		self.user(False)
		original = frappe.get_hooks

		def hooks(name=None, *args, **kwargs):
			value = original(name, *args, **kwargs)
			if name == "permission_query_conditions":
				return {
					**value,
					"Supplier": [
						"jarvis.tests.test_payment_calendar_party_permissions.supplier_query_condition"
					],
				}
			return value

		with patch("frappe.get_hooks", side_effect=hooks):
			result = self.read()
		self.assertFalse(any(row["party"] == hidden for row in result["rows"]))
		self.assertFalse(result["complete_for_company"])

	def test_snapshot_permission_proof_contains_relationships_without_financial_or_free_text_fields(self):
		result = self.read()
		row = next(row for row in result["rows"] if row["voucher_type"] == "Purchase Invoice")
		self.assertEqual(row["_permission"]["party_account"], self.fx.payable)
		self.assertNotIn("remarks", row["_permission"])
		self.assertNotIn("paid", row["_permission"])
		self.assertTrue(result["permission_columns"])

	def test_owner_only_invoice_read_is_incomplete_even_when_all_current_rows_are_owned(self):
		user = self.fx.user()
		name = frappe.db.get_value("Purchase Invoice", {"company": self.fx.company}, "name")
		frappe.db.set_value("Purchase Invoice", name, "owner", user)
		frappe.db.set_value(
			"Custom DocPerm",
			{"parent": "Purchase Invoice", "role": "Accounts Manager"},
			{"read": 0, "report": 1, "if_owner": 0},
		)
		self.fx.insert(
			"Custom DocPerm",
			"InvoiceReport",
			parent="Purchase Invoice",
			role="Accounts Manager",
			permlevel=0,
			read=0,
			report=1,
			if_owner=0,
			**{"select": 1},
		)
		self.fx.insert(
			"Custom DocPerm",
			"InvoiceOwnerRead",
			parent="Purchase Invoice",
			role="Accounts Manager",
			permlevel=0,
			read=1,
			report=0,
			if_owner=1,
		)
		frappe.clear_cache(doctype="Purchase Invoice")
		frappe.clear_cache(user=user)
		frappe.set_user(user)
		result = self.read()
		self.assertTrue(any(row["voucher_no"] == name for row in result["rows"]))
		self.assertFalse(result["complete_for_company"])


class TestMissingPartyNames(TestCase):
	"""A missing party name (`None` or `""`) names no document, so it is never visible and never reaches the sort."""

	def setUp(self):
		require_calendar_test_site()
		frappe.set_user("Administrator")
		frappe.db.savepoint("calendar_missing_names")
		self.fx = CalendarFixtures()

	def tearDown(self):
		HOOK_STATE.clear()
		frappe.set_user("Administrator")
		frappe.db.rollback(save_point="calendar_missing_names")

	def test_a_missing_name_is_dropped_before_the_sort(self):
		supplier = self.fx.supplier
		self.assertEqual(visible_names("Supplier", [None, "", supplier]), {supplier})
		self.assertEqual(visible_names("Supplier", [supplier, None]), {supplier})

	def test_input_with_only_missing_names_is_empty(self):
		self.assertEqual(visible_names("Supplier", [None, ""]), set())
		self.assertEqual(visible_names("Supplier", [None]), set())

	def test_a_missing_name_is_dropped_when_a_has_permission_hook_decides(self):
		user = self.fx.user()
		frappe.set_user(user)
		other = self.fx.insert(
			"Supplier", "OtherSupplier", supplier_name="Other fixture", supplier_type="Company", disabled=0
		)
		HOOK_STATE["deny"] = {other}
		for switch in (0, 1):
			with self.subTest(batch_switch=switch):
				with (
					hooks({"Supplier": [HOOK_PATH + "deny_listed"]}),
					patch.dict(frappe.local.conf, {batch_permission.SWITCH: switch}),
				):
					self.assertEqual(
						visible_names("Supplier", [None, "", self.fx.supplier, other]), {self.fx.supplier}
					)
					self.assertEqual(visible_names("Supplier", [None, ""]), set())


class MissingPartyCase(TestCase):
	"""Calendar reads over a fixture company whose ledger holds rows with no party."""

	def setUp(self):
		require_calendar_test_site()
		frappe.set_user("Administrator")
		frappe.db.savepoint("calendar_missing_party")
		self.fx = CalendarFixtures()

	def tearDown(self):
		global _selected_supplier
		_selected_supplier = None
		frappe.set_user("Administrator")
		frappe.db.rollback(save_point="calendar_missing_party")
		frappe.clear_cache(doctype="Supplier")
		frappe.clear_cache(doctype="Customer")

	def read(self, side="Payable"):
		return read_obligations(
			self.fx.company, side, self.fx.today, self.fx.today, add_days(self.fx.today, 40)
		)

	def assert_no_missing_party(self, result):
		for row in [*result["rows"], *result["excluded_rows"]]:
			self.assertTrue(row["party"], f"a row without a party reached the reply: {row}")

	def assert_filtered(self, result):
		self.assertIn("filtered_obligations", result["scope_reasons"])
		self.assertFalse(result["complete_for_company"])

	def named_total(self, result):
		return sum((Decimal(row["remaining"]) for row in result["rows"] if row["party"]), Decimal(0))


class TestMissingPartyRows(MissingPartyCase):
	def test_open_rows_with_no_party_are_dropped_and_the_side_stays_available(self):
		for side in ("Payable", "Receivable"):
			for kind in ("payment", "journal", "against_named"):
				with self.subTest(side=side, kind=kind):
					case = self.fx.missing_party_case(side, kind)
					result = self.read(side)
					self.assert_no_missing_party(result)
					self.assert_filtered(result)
					self.assertEqual(Decimal(result["canonical_total"]), self.named_total(result))
					self.assertIn(case.named, {row["voucher_no"] for row in result["rows"]})
					self.assertNotIn(case.missing, {row["voucher_no"] for row in result["rows"]})

	def test_a_party_less_payment_against_a_named_invoice_leaves_the_invoice_row_unchanged(self):
		case = self.fx.missing_party_case("Payable", "against_named")
		result = self.read()
		invoice = [row for row in result["rows"] if row["voucher_no"] == case.named]
		self.assertTrue(invoice)
		self.assertEqual(
			[(row["original"], row["paid"], row["remaining"], row["settlement"]) for row in invoice],
			[("100.00", "0.00", "100.00", "Unpaid")],
		)

	def test_a_settled_term_with_no_party_is_dropped_and_the_side_stays_available(self):
		for side in ("Payable", "Receivable"):
			with self.subTest(side=side):
				case = self.fx.missing_party_case(side, "settled")
				result = self.read(side)
				self.assert_no_missing_party(result)
				self.assert_filtered(result)
				vouchers = {row["voucher_no"] for row in result["rows"]}
				self.assertIn(case.named, vouchers)
				self.assertNotIn(case.missing, vouchers)

	def test_the_payroll_and_the_empty_party_rows_beside_named_rows_never_crash(self):
		for side in ("Payable", "Receivable"):
			for kind in ("payroll", "empty"):
				with self.subTest(side=side, kind=kind):
					case = self.fx.missing_party_case(side, kind)
					result = self.read(side)
					self.assert_no_missing_party(result)
					self.assertIn(case.named, {row["voucher_no"] for row in result["rows"]})


class TestMissingPartyUnchangedInputs(MissingPartyCase):
	"""Rows that never met the crash give the same result as before: nothing else changed."""

	def test_a_payroll_row_alone_on_payable_is_dropped_and_marks_the_side(self):
		self.fx.missing_party_case("Payable", "payroll", alone=True)
		result = self.read("Payable")
		self.assertEqual(result["rows"], [])
		self.assert_filtered(result)

	def test_a_payroll_row_alone_on_receivable_never_reaches_the_engine(self):
		self.fx.missing_party_case("Receivable", "payroll", alone=True)
		result = self.read("Receivable")
		self.assertEqual(result["rows"], [])
		self.assertNotIn("filtered_obligations", result["scope_reasons"])
		self.assertTrue(result["complete_for_company"])

	def test_an_empty_party_alone_is_dropped_and_marks_the_side(self):
		for side in ("Payable", "Receivable"):
			with self.subTest(side=side):
				self.fx.missing_party_case(side, "empty", alone=True)
				result = self.read(side)
				self.assertEqual(result["rows"], [])
				self.assert_filtered(result)


class TestMissingPartyShowsNothingNew(MissingPartyCase):
	"""Dropping a party-less row never shows a row to a user who could not see it before."""

	def restricted_user(self, applicable=None):
		user = self.fx.user()
		frappe.get_doc(
			{
				"doctype": "User Permission",
				"user": user,
				"allow": "Supplier",
				"for_value": self.fx.supplier,
				"apply_to_all_doctypes": int(applicable is None),
				"applicable_for": applicable,
			}
		).insert(ignore_permissions=True)
		frappe.clear_cache(user=user)
		frappe.set_user(user)
		return user

	def test_a_user_permission_on_a_supplier_shows_only_that_supplier(self):
		self.fx.missing_party_case("Payable", "payment")
		self.fx.missing_party_case("Payable", "journal")
		self.restricted_user()
		result = self.read()
		self.assert_no_missing_party(result)
		self.assertIn("restricted_obligations", result["scope_reasons"])

	def test_a_supplier_query_hook_shows_no_party_less_row(self):
		global _selected_supplier
		_selected_supplier = self.fx.supplier
		self.fx.missing_party_case("Payable", "payment")
		self.fx.missing_party_case("Payable", "journal")
		frappe.set_user(self.fx.user())
		original = frappe.get_hooks

		def hooks_with_scope(name=None, *args, **kwargs):
			value = original(name, *args, **kwargs)
			if name == "permission_query_conditions":
				return {
					**value,
					"Supplier": [
						"jarvis.tests.test_payment_calendar_party_permissions.supplier_query_condition"
					],
				}
			return value

		with patch("frappe.get_hooks", side_effect=hooks_with_scope):
			result = self.read()
		self.assert_no_missing_party(result)
		self.assert_filtered(result)

	def test_the_administrator_sees_no_party_less_row(self):
		self.fx.missing_party_case("Payable", "payment")
		self.fx.missing_party_case("Payable", "journal")
		result = self.read()
		self.assert_no_missing_party(result)
		self.assert_filtered(result)

	def test_an_empty_party_never_passes_an_empty_allowed_list(self):
		"""ERPNext's own query uses `party IN ('')` for a user whose allowed list is empty, so a `party = ''`
		row passes the report query; the calendar must still drop it."""
		self.fx.missing_party_case("Payable", "empty")
		self.restricted_user("ToDo")
		result = self.read()
		self.assert_no_missing_party(result)
		self.assertEqual(result["rows"], [])


class TestMissingPartyOverlay(MissingPartyCase):
	def test_the_settled_overlay_has_no_term_without_a_party(self):
		case = self.fx.missing_party_case("Payable", "settled")
		result = self.read()
		self.assertTrue(
			all(row["voucher_no"] != case.missing for row in result["rows"]),
			"the party-less settled invoice reached the reply",
		)
		self.assert_no_missing_party(result)
		self.assert_filtered(result)
