import json
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import frappe
from frappe.utils import add_months, get_first_day, get_last_day, nowdate

from jarvis.exceptions import PermissionDeniedError
from jarvis.payment_calendar import scope
from jarvis.tests._frappe_local import patch_local
from jarvis.tests.payment_calendar_fixtures import CalendarFixtures, require_calendar_test_site


class TestBankAccountValidation(TestCase):
	def setUp(self):
		self.account = frappe._dict(
			name="Bank", company="Company", is_group=0, disabled=0, account_type="Bank"
		)
		self.get_value = Mock(return_value=self.account)
		self.enterContext(patch_local("db", SimpleNamespace(get_value=self.get_value)))
		self.enterContext(patch.object(scope, "require_company"))
		self.enterContext(patch.object(scope, "assert_ledger_readable"))
		self.in_scope = self.enterContext(patch.object(scope, "assert_gl_balance_in_scope"))
		self.can_read = self.enterContext(patch.object(frappe, "has_permission", return_value=True))

	def test_invalid_ledger_accounts_are_refused(self):
		for field, value in (
			("disabled", 1),
			("is_group", 1),
			("account_type", "Receivable"),
			("company", "Other"),
		):
			self.get_value.return_value = frappe._dict({**self.account, field: value})
			with (
				self.subTest(field=field),
				self.assertRaisesRegex(frappe.ValidationError, "enabled bank or cash"),
			):
				scope.validate_bank_accounts("Company", ["Bank"])

	def test_unreadable_account_raises_permission_error_before_reading_the_row(self):
		self.can_read.return_value = False
		with self.assertRaisesRegex(frappe.PermissionError, "selected account is unavailable"):
			scope.validate_bank_accounts("Company", ["Bank"])
		self.can_read.assert_called_once_with("Account", "read", doc="Bank")
		self.get_value.assert_not_called()

	def test_ledger_scope_refusal_propagates_before_the_account_permission_check(self):
		self.in_scope.side_effect = PermissionDeniedError("GL dimension is restricted")
		with self.assertRaises(PermissionDeniedError):
			scope.validate_bank_accounts("Company", ["Bank"])
		self.in_scope.assert_called_once_with("Bank", None)
		self.can_read.assert_not_called()
		self.get_value.assert_not_called()

	def test_legacy_preference_scope_reports_a_clear_permission_error_for_ledger_refusal(self):
		self.get_value.return_value = "Company"
		self.in_scope.side_effect = PermissionDeniedError("GL dimension is restricted")
		with self.assertRaisesRegex(frappe.PermissionError, "Selected bank balances are outside"):
			scope.normalize_scope("Company", ["Bank"])

	def test_scope_refuses_malformed_account_json(self):
		with self.assertRaisesRegex(frappe.ValidationError, "Select bank or cash accounts"):
			scope.normalize_scope("Company", "[")
		self.get_value.assert_not_called()

	def test_scope_treats_null_accounts_as_an_empty_selection(self):
		self.get_value.return_value = "Company"
		with (
			patch_local("session", SimpleNamespace(user="calendar-user@example.test")),
			patch.object(scope, "nowdate", return_value="2026-03-01"),
		):
			for value in (None, "null"):
				with self.subTest(value=value):
					self.assertEqual(scope.normalize_scope("Company", value)["accounts"], [])
		self.in_scope.assert_not_called()
		self.can_read.assert_not_called()

	def test_the_account_cap_is_one_constant(self):
		self.assertEqual(scope.MAX_BANK_ACCOUNTS, 50)
		names = ["Bank"] * 3
		with patch.object(scope, "MAX_BANK_ACCOUNTS", 2), self.assertRaises(frappe.ValidationError):
			scope.validate_bank_accounts("Company", names)
		self.in_scope.assert_not_called()
		self.assertEqual(scope.validate_bank_accounts("Company", names), ["Bank"])

	def test_case_variants_return_one_canonical_name(self):
		self.assertEqual(scope.validate_bank_accounts("Company", ["BANK", "Bank"]), ["Bank"])


class TestPaymentCalendarScope(TestCase):
	def setUp(self):
		require_calendar_test_site()
		frappe.set_user("Administrator")
		frappe.db.savepoint("calendar_scope")
		self.fx = CalendarFixtures()

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback(save_point="calendar_scope")

	def test_scope_uses_site_date_and_complete_bounded_history_and_future_window(self):
		result = scope.normalize_scope(self.fx.company, [self.fx.bank])
		anchor = nowdate()
		self.assertEqual(result["anchor"], anchor)
		self.assertEqual(result["selectable_start"], str(get_first_day(add_months(anchor, -12))))
		self.assertEqual(result["selectable_end"], str(get_last_day(add_months(anchor, 11))))
		self.assertEqual(result["window_start"], result["selectable_start"])
		self.assertEqual(result["window_end"], frappe.utils.add_days(result["selectable_end"], 30))
		self.assertEqual(result["actor"], frappe.session.user)

	def test_account_ids_are_canonical_sorted_and_deduplicated(self):
		other = self.fx.account("OtherCash", "Cash", "Asset")
		result = scope.normalize_scope(self.fx.company, [self.fx.bank.lower(), other, self.fx.bank])
		self.assertEqual(result["accounts"], sorted([self.fx.bank, other]))

	def test_encoded_account_array_is_supported_without_filter_shaped_values(self):
		self.assertEqual(
			scope.normalize_scope(self.fx.company, json.dumps([self.fx.bank]))["accounts"], [self.fx.bank]
		)
		for value in ({"name": ["like", "%"]}, "{}", [True], [["like", "%"]], [None]):
			with self.subTest(value=value), self.assertRaises(frappe.ValidationError):
				scope.normalize_scope(self.fx.company, value)

	def test_no_accounts_is_an_explicit_dues_only_scope(self):
		self.assertEqual(scope.normalize_scope(self.fx.company, [])["accounts"], [])

	def test_more_than_fifty_requested_accounts_is_rejected_before_document_probes(self):
		with self.assertRaises(frappe.ValidationError):
			scope.normalize_scope(self.fx.company, [f"BANK-{i}" for i in range(51)])

	def test_company_filter_objects_are_not_treated_as_company_ids(self):
		for value in (None, [], {"name": ["like", "%"]}, True, ""):
			with self.subTest(value=value), self.assertRaises(frappe.ValidationError):
				scope.normalize_scope(value, [])

	def test_an_account_of_another_company_is_refused(self):
		other = CalendarFixtures()
		with self.assertRaises(frappe.ValidationError):
			scope.normalize_scope(self.fx.company, [other.bank])

	def test_company_restriction_is_checked_before_accepting_a_scope(self):
		other = CalendarFixtures()
		user = self.fx.user()
		frappe.get_doc(
			{
				"doctype": "User Permission",
				"user": user,
				"allow": "Company",
				"for_value": other.company,
				"apply_to_all_doctypes": 1,
			}
		).insert(ignore_permissions=True)
		frappe.clear_cache(user=user)
		frappe.set_user(user)
		with self.assertRaises(frappe.PermissionError):
			scope.normalize_scope(self.fx.company, [])
