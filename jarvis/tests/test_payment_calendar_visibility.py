"""Who sees the Payment Calendar entry points: the boot flag helper."""

import sys
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import call, patch

import frappe

from jarvis.holiday_touch import report
from jarvis.payment_calendar import pcal_gate, permissions, visibility
from jarvis.payment_calendar.open_index.change_sources import SourceContractUnavailable
from jarvis.payment_calendar.open_index.constants import SIDES
from jarvis.tests.payment_calendar_fixtures import CalendarFixtures, require_calendar_test_site

REPORTER = "jarvis.holiday_touch.report.report"
CONTRACT = "jarvis.payment_calendar.open_index.change_sources.change_column"
APPS = "jarvis.chat.agent_installability.installed_apps"
AR = "Accounts Receivable"
AP = "Accounts Payable"
PLE = "Payment Ledger Entry"


class TestPaymentCalendarSideRule(TestCase):
	def test_d7_custom_role_keeps_visibility_without_ledger_read(self):
		read_types = {"Sales Invoice", "Purchase Invoice", "Payment Entry", "Journal Entry"}
		with (
			patch(APPS, return_value={"erpnext"}),
			patch.object(visibility, "_source_contract_ok", return_value=True),
			patch.object(frappe, "local", SimpleNamespace(message_log=[])),
			patch.object(frappe, "session", SimpleNamespace(user="custom-role@example.test")),
			patch.object(frappe, "get_list", return_value=["Company"]),
			patch.object(pcal_gate, "ledger_scoped", return_value=False),
			patch.object(permissions, "require_company"),
			patch.object(permissions, "can_run_standard_report", side_effect=lambda report: report == AP),
			patch.object(
				frappe, "has_permission", side_effect=lambda doctype, *a, **kw: doctype in read_types
			),
		):
			available = any(pcal_gate._side_status("Company", side) == pcal_gate.OPEN for side in SIDES)
			self.assertTrue(available)
			self.assertIs(visibility.can_view_payment_calendar(), available)

	def test_ledger_scope_refusal_hides_the_entry_points(self):
		user = "accounts-user@example.test"
		with (
			patch(APPS, return_value={"erpnext"}),
			patch.object(visibility, "_source_contract_ok", return_value=True),
			patch.object(visibility, "_side_available", return_value=True),
			patch.object(frappe, "local", SimpleNamespace(message_log=[])),
			patch.object(frappe, "session", SimpleNamespace(user=user)),
			patch.object(frappe, "get_list", return_value=["Company"]),
			patch.object(pcal_gate, "ledger_scoped", return_value=True) as scoped,
			patch.object(visibility, "_report_failure") as failure,
		):
			self.assertFalse(visibility.can_view_payment_calendar())
		scoped.assert_called_once_with(None, user)
		failure.assert_not_called()

	def test_boot_reads_the_ledger_scope_once_per_user_and_fails_closed(self):
		session = SimpleNamespace(user="allowed@example.test")
		local = SimpleNamespace(message_log=[])
		party_rule = frappe._dict(
			allow="Supplier", applicable_for="Purchase Invoice", ledger_party_type="Supplier"
		)
		with (
			patch(APPS, return_value={"erpnext"}),
			patch.object(visibility, "_source_contract_ok", return_value=True),
			patch.object(visibility, "_side_available", return_value=True),
			patch.object(frappe, "local", local),
			patch.object(frappe, "session", session),
			patch.object(frappe, "get_list", return_value=["Company"]),
			patch.object(frappe, "db", SimpleNamespace()),
			patch.object(
				frappe.db, "sql", side_effect=[[], [party_rule], RuntimeError, []], create=True
			) as sql,
			patch("erpnext.accounts.utils.get_link_fields_grouped_by_option", return_value={}),
			patch("erpnext.accounts.utils.get_party_types_from_account_type", side_effect=AssertionError),
			patch.object(visibility, "_report_failure") as report_failure,
		):
			for user, available in (
				(session.user, True),
				("scoped@example.test", False),
				("error@example.test", False),
			):
				session.user = user
				self.assertIs(visibility.can_view_payment_calendar(), available)
				self.assertIs(visibility.can_view_payment_calendar(), available)
			self.assertEqual(sql.call_count, 3)
			self.assertIn("LEFT JOIN `tabParty Type`", sql.call_args.args[0])
			report_failure.assert_called_once()
			with patch.object(frappe, "local", SimpleNamespace(message_log=[])):
				self.assertTrue(visibility.can_view_payment_calendar())
			self.assertEqual(sql.call_count, 4)

	def test_missing_payment_entry_read_hides_a_report_user(self):
		with (
			patch.object(permissions, "can_run_standard_report", return_value=True),
			patch.object(pcal_gate, "_role_read", side_effect=lambda doctype: doctype != "Payment Entry"),
		):
			self.assertFalse(pcal_gate.side_open_for_role("Payable"))

	def test_report_permission_error_is_quiet(self):
		with (
			patch.object(permissions, "can_run_standard_report", side_effect=frappe.PermissionError),
			patch.object(visibility, "_report_failure") as failure,
		):
			self.assertFalse(visibility._side_available("Payable"))
			failure.assert_not_called()
			self.assertFalse(pcal_gate.side_open_for_role("Payable"))

	def test_visibility_and_company_gate_share_the_same_side_rule(self):
		with (
			patch.object(permissions, "require_company") as company,
			patch.object(pcal_gate, "side_open_for_role", side_effect=[False, False, True, True]),
		):
			self.assertFalse(visibility._side_available("Payable"))
			self.assertEqual(pcal_gate._side_status("Company", "Payable"), pcal_gate.FORBIDDEN)
			self.assertTrue(visibility._side_available("Payable"))
			self.assertEqual(pcal_gate._side_status("Company", "Payable"), pcal_gate.OPEN)
		company.assert_any_call("Company")


class TestPaymentCalendarVisibility(TestCase):
	def setUp(self):
		require_calendar_test_site()
		frappe.set_user("Administrator")
		frappe.db.savepoint("calendar_visibility")
		visibility.reset_contract_cache()
		self.fx = CalendarFixtures()

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback(save_point="calendar_visibility")
		frappe.clear_cache(doctype="Purchase Invoice")
		frappe.clear_document_cache("Report", "Accounts Payable")
		frappe.clear_document_cache("Report", "Accounts Receivable")
		visibility.reset_contract_cache()

	def as_user(self, *roles):
		user = self.fx.user(role=roles[0])
		frappe.get_doc("User", user).add_roles(*roles[1:])
		frappe.clear_cache(user=user)
		frappe.set_user(user)
		return user

	def company_list(self, **outcome):
		"""Patch get_list for Company only: other checks use it through get_all."""
		real = frappe.get_list

		def get_list(doctype, *args, **kwargs):
			if doctype == "Company":
				if "error" in outcome:
					raise outcome["error"]
				return outcome["rows"]
			return real(doctype, *args, **kwargs)

		return patch("frappe.get_list", side_effect=get_list)

	def disable_report(self, name):
		frappe.db.set_value("Report", name, "disabled", 1)
		frappe.clear_document_cache("Report", name)

	def test_administrator_sees_it(self):
		self.assertIs(visibility.can_view_payment_calendar(), True)

	def test_visibility_agrees_with_the_side_gate(self):
		for role, expected in (
			("Purchase User", False),
			("Auditor", False),
			("Accounts User", True),
			("Accounts Manager", True),
		):
			with self.subTest(role=role):
				frappe.set_user("Administrator")
				self.as_user("Jarvis User", role)
				self.check_visibility_parity(expected)

	def test_accounts_user_with_company_permission_has_visibility_parity(self):
		user = self.as_user("Jarvis User", "Accounts User")
		frappe.set_user("Administrator")
		frappe.get_doc(
			doctype="User Permission",
			user=user,
			allow="Company",
			for_value=self.fx.company,
			apply_to_all_doctypes=1,
		).insert(ignore_permissions=True)
		frappe.clear_cache(user=user)
		frappe.set_user(user)
		self.check_visibility_parity(True)

	def check_visibility_parity(self, expected):
		available = any(pcal_gate._side_status(self.fx.company, side) == pcal_gate.OPEN for side in SIDES)
		self.assertIs(available, expected)
		self.assertIs(visibility.can_view_payment_calendar(), available)

	def test_user_without_report_access_is_hidden_at_the_report_check(self):
		# The report gate now checks both sides.
		self.as_user("Jarvis User", "HR Manager")
		with patch(REPORTER) as reporter:
			self.assertIs(visibility.can_view_payment_calendar(), False)
		self.assertIs(permissions.can_run_standard_report(AR), False)
		self.assertIs(permissions.can_run_standard_report(AP), False)
		self.assertTrue(frappe.get_list("Company", pluck="name", limit=1))
		reporter.assert_not_called()

	def test_a_site_without_erpnext_is_hidden_before_the_contract_check(self):
		with patch(APPS, return_value={"frappe", "jarvis"}), patch(CONTRACT) as contract:
			self.assertIs(visibility.can_view_payment_calendar(), False)
		contract.assert_not_called()

	def test_missing_ple_change_index_hides_and_reports_once(self):
		# The v2 probe checks the ledger change index and retries after a missing index.
		cache = frappe.cache()
		reason = "Payment Ledger Entry has no index that leads with creation"
		with (
			patch(APPS, return_value={"erpnext"}),
			patch(
				CONTRACT,
				side_effect=[
					SourceContractUnavailable(reason),
					SourceContractUnavailable(reason),
					"creation",
				],
			) as contract,
			patch.object(cache, "set", side_effect=[True, False]) as claim_log,
			patch("frappe.log_error") as log,
		):
			self.assertIs(visibility.can_view_payment_calendar(), False)
			self.assertIs(visibility.can_view_payment_calendar(), False)
			self.assertTrue(visibility._source_contract_ok())
			self.assertTrue(visibility._source_contract_ok())
		self.assertEqual(contract.call_args_list, [call(PLE)] * 3)
		key = cache.make_key(report.PREFIX + "payment_calendar_visibility:contract")
		self.assertEqual(claim_log.call_args_list, [call(name=key, value=1, nx=True, ex=report.INTERVAL)] * 2)
		log.assert_called_once()
		self.assertEqual(log.call_args.kwargs["title"], "Payment Calendar hidden: ledger change probe failed")
		self.assertEqual(log.call_args.kwargs["message"], f"SourceContractUnavailable: {reason}")

	def test_unexpected_contract_failure_hides_is_not_remembered_and_is_reported_each_time(self):
		for exc in (AttributeError("private company"), ImportError("private company")):
			visibility.reset_contract_cache()
			with patch(CONTRACT, side_effect=exc) as contract, patch(REPORTER) as reporter:
				self.assertIs(visibility.can_view_payment_calendar(), False)
				self.assertIs(visibility.can_view_payment_calendar(), False)
			self.assertEqual(contract.call_count, 2, exc)
			self.assertEqual(reporter.call_count, 2, exc)
			self.assertEqual(reporter.call_args.kwargs["kind"], "payment_calendar_visibility:contract")
			self.assertNotIn("private company", reporter.call_args.kwargs["message"])

	def test_erpnext_that_cannot_be_imported_hides_is_not_remembered_and_is_reported(self):
		with (
			patch.dict(sys.modules, {"erpnext": None}),
			patch(CONTRACT) as contract,
			patch(REPORTER) as reporter,
		):
			self.assertIs(visibility._source_contract_ok(), False)
			self.assertIs(visibility._source_contract_ok(), False)
		contract.assert_not_called()
		self.assertEqual(reporter.call_count, 2)
		self.assertEqual(reporter.call_args.kwargs["kind"], "payment_calendar_visibility:contract")
		self.assertFalse(visibility._contract_memo)

	def test_a_passing_contract_is_remembered(self):
		# The passing site probe now checks the Payment Ledger Entry change column.
		with patch(CONTRACT, return_value="creation") as contract:
			self.assertIs(visibility.can_view_payment_calendar(), True)
			self.assertIs(visibility.can_view_payment_calendar(), True)
		contract.assert_called_once_with(PLE)

	def test_visibility_memo_is_per_site(self):
		with (
			patch(APPS, return_value={"erpnext"}),
			patch(CONTRACT, side_effect=["creation", SourceContractUnavailable()]) as contract,
			patch.object(permissions, "can_run_standard_report", return_value=True),
			self.company_list(rows=["visible"]),
			patch(REPORTER),
		):
			self.assertIs(visibility.can_view_payment_calendar(), True)
			with patch.object(frappe.local, "site", "other.test"):
				self.assertIs(visibility.can_view_payment_calendar(), False)
			self.assertIs(visibility.can_view_payment_calendar(), True)
		self.assertEqual(contract.call_args_list, [call(PLE)] * 2)

	def test_accounts_receivable_is_not_required(self):
		self.disable_report(AR)
		self.assertIs(visibility.can_view_payment_calendar(), True)

	def test_ar_only_user_can_view(self):
		self.disable_report(AP)
		self.as_user("Jarvis User", "Accounts User")
		self.assertIs(visibility.can_view_payment_calendar(), True)

	def test_ap_only_user_can_view(self):
		self.disable_report(AR)
		self.as_user("Jarvis User", "Accounts User")
		self.assertIs(visibility.can_view_payment_calendar(), True)

	def test_neither_report_cannot_view(self):
		# Either report can grant visibility, so both must be disabled.
		self.disable_report(AR)
		self.disable_report(AP)
		self.as_user("Jarvis User", "Accounts User")
		self.assertIs(visibility.can_view_payment_calendar(), False)

	def test_a_non_standard_report_hides_it(self):
		# Disable Receivable to test rejection of the non-standard Payable report.
		self.disable_report(AR)
		frappe.db.set_value("Report", "Accounts Payable", "is_standard", "No")
		frappe.clear_document_cache("Report", "Accounts Payable")
		self.assertIs(visibility.can_view_payment_calendar(), False)

	def test_the_data_gate_still_refuses_a_non_standard_report(self):
		from jarvis.payment_calendar.permissions import require_report

		self.assertEqual(require_report(self.fx.company, "Payable").name, "Accounts Payable")
		frappe.db.set_value("Report", "Accounts Payable", "is_standard", "No")
		frappe.clear_document_cache("Report", "Accounts Payable")
		with self.assertRaises(frappe.PermissionError):
			require_report(self.fx.company, "Payable")

	def test_custom_role_on_the_report_is_respected(self):
		# Disable Receivable to test the custom role on Payable in isolation.
		self.disable_report(AR)
		frappe.get_doc(
			{
				"doctype": "Custom Role",
				"report": "Accounts Payable",
				"roles": [{"role": "Accounts Manager"}],
			}
		).insert(ignore_permissions=True)
		self.as_user("Jarvis User", "Accounts User")
		self.assertIs(visibility.can_view_payment_calendar(), False)

	def test_no_visible_company_hides_it(self):
		with self.company_list(rows=[]):
			self.assertIs(visibility.can_view_payment_calendar(), False)

	def test_company_denial_is_quiet(self):
		with self.company_list(error=frappe.PermissionError), patch(REPORTER) as reporter:
			self.assertIs(visibility.can_view_payment_calendar(), False)
		reporter.assert_not_called()

	def test_payable_check_failure_does_not_hide_receivable(self):
		with (
			patch.object(
				permissions, "can_run_standard_report", side_effect=[RuntimeError("private"), True]
			) as check,
			patch(REPORTER) as reporter,
		):
			self.assertIs(visibility.can_view_payment_calendar(), True)
		self.assertEqual(check.call_args_list, [call(AP), call(AR)])
		reporter.assert_called_once_with(
			kind="payment_calendar_visibility:check",
			title="Payment Calendar visibility: report check failed",
			message="Accounts Payable: RuntimeError",
		)

	def test_both_report_failures_are_reported(self):
		with (
			patch.object(permissions, "can_run_standard_report", side_effect=RuntimeError("private")),
			patch(REPORTER) as reporter,
		):
			self.assertIs(visibility.can_view_payment_calendar(), False)
		self.assertEqual(
			[entry.kwargs["message"] for entry in reporter.call_args_list],
			["Accounts Payable: RuntimeError", "Accounts Receivable: RuntimeError"],
		)

	def test_unexpected_company_check_failure_hides_and_is_reported(self):
		with self.company_list(error=RuntimeError("private")), patch(REPORTER) as reporter:
			self.assertIs(visibility.can_view_payment_calendar(), False)
		reporter.assert_called_once_with(
			kind="payment_calendar_visibility:check",
			title="Payment Calendar hidden: visibility check failed",
			message="RuntimeError",
		)

	def test_report_permission_on_the_reference_doctype_is_required(self):
		# Disable Receivable to test report permission on Payable's reference DocType.
		self.disable_report(AR)
		report = frappe.get_cached_doc("Report", "Accounts Payable")
		self.assertTrue(report.is_permitted())
		real = frappe.has_permission

		def has_permission(doctype=None, *args, **kwargs):
			if doctype == report.ref_doctype and (args[:1] == ("report",) or kwargs.get("ptype") == "report"):
				return False
			return real(doctype, *args, **kwargs)

		with patch("frappe.has_permission", side_effect=has_permission), patch(REPORTER) as reporter:
			self.assertIs(visibility.can_view_payment_calendar(), False)
		reporter.assert_not_called()

	def test_only_a_standard_accounts_script_report_counts(self):
		# Disable Receivable so the Payable report type and module govern the result.
		self.disable_report(AR)
		for field, value in (("report_type", "Query Report"), ("module", "Buying")):
			original = frappe.db.get_value("Report", "Accounts Payable", field)
			frappe.db.set_value("Report", "Accounts Payable", field, value)
			frappe.clear_document_cache("Report", "Accounts Payable")
			self.assertIs(visibility.can_view_payment_calendar(), False, field)
			frappe.db.set_value("Report", "Accounts Payable", field, original)
			frappe.clear_document_cache("Report", "Accounts Payable")

	def test_the_data_gate_refuses_a_query_report_and_another_module(self):
		from jarvis.payment_calendar.permissions import require_report

		for field, value in (("report_type", "Query Report"), ("module", "Buying")):
			original = frappe.db.get_value("Report", "Accounts Payable", field)
			frappe.db.set_value("Report", "Accounts Payable", field, value)
			frappe.clear_document_cache("Report", "Accounts Payable")
			with self.assertRaises(frappe.PermissionError, msg=field):
				require_report(self.fx.company, "Payable")
			frappe.db.set_value("Report", "Accounts Payable", field, original)
			frappe.clear_document_cache("Report", "Accounts Payable")

	def test_a_missing_accounts_payable_report_hides_quietly(self):
		# Disable Receivable so a missing Payable report leaves no route to visibility.
		self.disable_report(AR)
		real = frappe.db.exists

		def exists(doctype, name=None, *args, **kwargs):
			if doctype == "Report" and name == "Accounts Payable":
				return None
			return real(doctype, name, *args, **kwargs)

		with patch.object(frappe.db, "exists", side_effect=exists), patch(REPORTER) as reporter:
			self.assertIs(visibility.can_view_payment_calendar(), False)
		reporter.assert_not_called()

	def test_a_thrown_message_does_not_leak_into_the_response(self):
		# The shared report check receives the report name.
		def throws(_name):
			frappe.msgprint("noise")
			frappe.throw("denied inside the check")

		frappe.local.message_log = [{"message": "before"}]
		before = list(frappe.local.message_log)
		with patch.object(permissions, "can_run_standard_report", side_effect=throws), patch(REPORTER):
			self.assertIs(visibility.can_view_payment_calendar(), False)
		self.assertEqual(frappe.local.message_log, before)
		frappe.local.message_log = []
