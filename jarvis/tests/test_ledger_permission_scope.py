"""Permission-scope tests for the stock and ledger tools and the v1 bank balance.

Real users, roles and User Permissions against real records (the ERPNext
helpers are patched where a test only needs to know whether they were
reached). Company, Item, Warehouse and User Permission rows are not
committed, so FrappeTestCase's per-class rollback removes them.
"""

from __future__ import annotations

import contextlib
import importlib
from unittest.mock import patch

import erpnext
import frappe
from frappe.core.doctype.server_script import server_script_utils
from frappe.desk import reportview
from frappe.model.meta import Meta
from frappe.tests.utils import FrappeTestCase

from jarvis import permission_hooks
from jarvis.exceptions import PermissionDeniedError
from jarvis.payment_calendar import banks, scope
from jarvis.permission_hooks import AUDITED_WILDCARD_HOOKS
from jarvis.tools import _ledger_access
from jarvis.tools._ledger_access import gl_dimension_doctypes, gl_dimension_restrictions
from jarvis.tools.get_balance_on import get_balance_on
from jarvis.tools.get_customer_outstanding import get_customer_outstanding
from jarvis.tools.get_stock_balance import get_stock_balance
from jarvis.tools.get_valuation_rate import get_valuation_rate

COMPANY_A = "_JLS Company A"
COMPANY_B = "_JLS Company B"
ITEM_GROUP = "_JLS Item Group"
UOM = "_JLS Nos"
ITEM_1 = "_JLS Item 1"
ITEM_2 = "_JLS Item 2"
WH_A1 = "_JLS Warehouse A1"
WH_A2 = "_JLS Warehouse A2"
WH_B = "_JLS Warehouse B"

# Stock User reads Item and Warehouse by role; each user below is then
# narrowed by exactly one User Permission.
USER_COMPANY_A = "jls-company-a@example.com"
USER_WAREHOUSE_A1 = "jls-warehouse-a1@example.com"
USER_ITEM_1 = "jls-item-1@example.com"
USER_UNRESTRICTED = "jls-unrestricted@example.com"

# Accounts User reads GL Entry; each user below is narrowed by one GL
# dimension User Permission (or none).
CUSTOMER = "_JLS Customer"
CUSTOMER_RETURNS = "_JLS Customer Returns"
PROJECT = "_JLS Project"
PROJECT_2 = "_JLS Project 2"
ACCOUNT_ROOT_PL = "_JLS Expenses"
ACCOUNT_PL = "_JLS Rent"
ACCOUNT_ROOT_BS = "_JLS Assets"
ACCOUNT_BS = "_JLS Cash"
COST_CENTER_OTHER = "_JLS Other Cost Center"
COST_CENTER_GROUP = "_JLS Group Cost Center"
COST_CENTER_CHILD_1 = "_JLS Group Child 1"
COST_CENTER_CHILD_2 = "_JLS Group Child 2"
USER_GL_PROJECT = "jls-gl-project@example.com"
USER_GL_COST_CENTER = "jls-gl-cost-center@example.com"
USER_GL_FREE = "jls-gl-free@example.com"
USER_GL_GROUP = "jls-gl-group@example.com"
USER_GL_GROUP_HIDDEN = "jls-gl-group-hidden@example.com"
USER_OUTSTANDING_PROJECT = "jls-outstanding-project@example.com"
# Accounts Manager reads Customer and GL Entry but neither Sales Order nor
# Delivery Note; Auditor + Sales Manager reads Sales Order but not Delivery Note.
USER_OUTSTANDING_NO_ORDERS = "jls-outstanding-no-orders@example.com"
USER_OUTSTANDING_NO_NOTES = "jls-outstanding-no-notes@example.com"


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
	# No chart of accounts and no perpetual inventory: the fixture only needs
	# a Company row for permission checks (same as test_tier2a_erpnext_reads).
	frappe.local.flags.ignore_chart_of_accounts = True
	try:
		frappe.get_doc(
			{
				"doctype": "Company",
				"company_name": name,
				"abbr": abbr,
				"default_currency": "INR",
				"country": "India",
				"enable_perpetual_inventory": 0,
			}
		).insert(ignore_permissions=True)
		if frappe.db.get_value("Company", name, "enable_perpetual_inventory"):
			frappe.db.set_value("Company", name, "enable_perpetual_inventory", 0)
	finally:
		frappe.local.flags.ignore_chart_of_accounts = False


def _ensure_item(name: str) -> None:
	if frappe.db.exists("Item", name):
		return
	if not frappe.db.exists("Item Group", ITEM_GROUP):
		frappe.get_doc({"doctype": "Item Group", "item_group_name": ITEM_GROUP, "is_group": 0}).insert(
			ignore_permissions=True
		)
	if not frappe.db.exists("UOM", UOM):
		frappe.get_doc({"doctype": "UOM", "uom_name": UOM}).insert(ignore_permissions=True)
	values = {
		"doctype": "Item",
		"item_code": name,
		"item_name": name,
		"item_group": ITEM_GROUP,
		"stock_uom": UOM,
	}
	if frappe.get_meta("Item").has_field("gst_hsn_code"):
		values["gst_hsn_code"] = "84821020"
	frappe.get_doc(values).insert(ignore_permissions=True)


def _ensure_warehouse(name: str, company: str) -> str:
	existing = frappe.db.exists("Warehouse", {"warehouse_name": name, "company": company})
	if existing:
		return existing
	doc = frappe.get_doc({"doctype": "Warehouse", "warehouse_name": name, "company": company})
	# The fixture companies have no chart of accounts (see _ensure_company).
	doc.flags.ignore_inventory_account_validation = True
	doc.insert(ignore_permissions=True)
	return doc.name


def _ensure_account(name: str, company: str, **kwargs) -> str:
	account = frappe.db.exists("Account", {"account_name": name, "company": company})
	if account:
		return account
	doc = frappe.get_doc({"doctype": "Account", "account_name": name, "company": company, **kwargs})
	# Roots have no parent; the fixture companies carry no chart of accounts.
	doc.insert(ignore_permissions=True, ignore_mandatory=True)
	return doc.name


def _ensure_cost_center(name: str, company: str, parent: str | None = None, is_group: int = 0) -> str:
	existing = frappe.db.exists("Cost Center", {"cost_center_name": name, "company": company})
	if existing:
		return existing
	root = frappe.db.get_value("Cost Center", {"company": company, "is_group": 1}, order_by="lft")
	doc = frappe.get_doc(
		{
			"doctype": "Cost Center",
			"cost_center_name": name,
			"company": company,
			"parent_cost_center": parent or root,
			"is_group": is_group,
		}
	)
	doc.insert(ignore_permissions=True)
	return doc.name


def _ensure_customer(name: str) -> str:
	existing = frappe.db.exists("Customer", {"customer_name": name})
	if existing:
		return existing
	values = {"doctype": "Customer", "customer_name": name, "customer_type": "Company"}
	if frappe.get_meta("Customer").has_field("gst_category"):
		values["gst_category"] = "Unregistered"
	return frappe.get_doc(values).insert(ignore_permissions=True).name


def _ensure_project(name: str, company: str) -> str:
	existing = frappe.db.exists("Project", {"project_name": name})
	if existing:
		return existing
	return (
		frappe.get_doc({"doctype": "Project", "project_name": name, "company": company})
		.insert(ignore_permissions=True)
		.name
	)


def _ensure_user_permission(user: str, allow: str, for_value: str, hide_descendants: int = 0) -> None:
	if frappe.db.exists("User Permission", {"user": user, "allow": allow, "for_value": for_value}):
		return
	frappe.get_doc(
		{
			"doctype": "User Permission",
			"user": user,
			"allow": allow,
			"for_value": for_value,
			"hide_descendants": hide_descendants,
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


def _name_chunk(size: int):
	"""Make get_customer_outstanding price Delivery Notes ``size`` names at a time."""
	module = importlib.import_module("jarvis.tools.get_customer_outstanding")
	return patch.object(module, "_NAME_CHUNK", size)


class LedgerScopeTestCase(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		# Users are cheap and reused idempotently; everything else rolls back.
		for email in (USER_COMPANY_A, USER_WAREHOUSE_A1, USER_ITEM_1, USER_UNRESTRICTED):
			_ensure_user(email, ("Stock User",))
		for email in (
			USER_GL_PROJECT,
			USER_GL_COST_CENTER,
			USER_GL_FREE,
			USER_GL_GROUP,
			USER_GL_GROUP_HIDDEN,
			USER_OUTSTANDING_PROJECT,
		):
			_ensure_user(email, ("Accounts User",))
		_ensure_user(USER_OUTSTANDING_NO_ORDERS, ("Accounts Manager",))
		_ensure_user(USER_OUTSTANDING_NO_NOTES, ("Auditor", "Sales Manager"))
		frappe.db.commit()
		_ensure_company(COMPANY_A, "JLSA")
		_ensure_company(COMPANY_B, "JLSB")
		_ensure_item(ITEM_1)
		_ensure_item(ITEM_2)
		cls.wh_a1 = _ensure_warehouse(WH_A1, COMPANY_A)
		cls.wh_a2 = _ensure_warehouse(WH_A2, COMPANY_A)
		cls.wh_b = _ensure_warehouse(WH_B, COMPANY_B)
		_ensure_user_permission(USER_COMPANY_A, "Company", COMPANY_A)
		_ensure_user_permission(USER_WAREHOUSE_A1, "Warehouse", cls.wh_a1)
		_ensure_user_permission(USER_ITEM_1, "Item", ITEM_1)

		root_pl = _ensure_account(ACCOUNT_ROOT_PL, COMPANY_A, is_group=1, root_type="Expense")
		cls.account_pl = _ensure_account(ACCOUNT_PL, COMPANY_A, parent_account=root_pl, root_type="Expense")
		root_bs = _ensure_account(ACCOUNT_ROOT_BS, COMPANY_A, is_group=1, root_type="Asset")
		cls.account_bs = _ensure_account(ACCOUNT_BS, COMPANY_A, parent_account=root_bs, root_type="Asset")
		cls.cost_center = frappe.db.get_value("Cost Center", {"company": COMPANY_A, "is_group": 0})
		cls.cost_center_other = _ensure_cost_center(COST_CENTER_OTHER, COMPANY_A)
		cls.project = _ensure_project(PROJECT, COMPANY_A)
		cls.customer = _ensure_customer(CUSTOMER)
		_ensure_user_permission(USER_GL_PROJECT, "Project", cls.project)
		_ensure_user_permission(USER_GL_COST_CENTER, "Cost Center", cls.cost_center)
		cls.cc_group = _ensure_cost_center(COST_CENTER_GROUP, COMPANY_A, is_group=1)
		cls.cc_child_1 = _ensure_cost_center(COST_CENTER_CHILD_1, COMPANY_A, parent=cls.cc_group)
		cls.cc_child_2 = _ensure_cost_center(COST_CENTER_CHILD_2, COMPANY_A, parent=cls.cc_group)
		# Group permitted with its descendants (Frappe's default) vs. the group row alone.
		_ensure_user_permission(USER_GL_GROUP, "Cost Center", cls.cc_group)
		_ensure_user_permission(USER_GL_GROUP_HIDDEN, "Cost Center", cls.cc_group, hide_descendants=1)

	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")

	def tearDown(self):
		frappe.set_user("Administrator")
		super().tearDown()


STOCK_HELPER = "erpnext.stock.utils.get_stock_balance"
VALUATION_HELPER = "erpnext.stock.get_item_details.get_valuation_rate"


class TestGetStockBalanceScope(LedgerScopeTestCase):
	def test_company_scoped_user_denied_for_other_company_warehouse(self):
		with _as(USER_COMPANY_A), patch(STOCK_HELPER, return_value=5.0) as helper:
			with self.assertRaises(PermissionDeniedError):
				get_stock_balance(ITEM_1, self.wh_b)
		helper.assert_not_called()

	def test_company_scoped_user_allowed_for_own_company_warehouse(self):
		with _as(USER_COMPANY_A), patch(STOCK_HELPER, return_value=5.0):
			self.assertEqual(get_stock_balance(ITEM_1, self.wh_a1), {"qty": 5.0})

	def test_warehouse_user_permission_denies_other_warehouse(self):
		with _as(USER_WAREHOUSE_A1), patch(STOCK_HELPER, return_value=5.0) as helper:
			with self.assertRaises(PermissionDeniedError):
				get_stock_balance(ITEM_1, self.wh_a2)
		helper.assert_not_called()

	def test_warehouse_user_permission_allows_permitted_warehouse(self):
		with _as(USER_WAREHOUSE_A1), patch(STOCK_HELPER, return_value=5.0):
			self.assertEqual(get_stock_balance(ITEM_1, self.wh_a1), {"qty": 5.0})

	def test_item_user_permission_denies_other_item(self):
		# ERPNext's own check is doctype-level, so an Item User Permission
		# was not applied before the wrapper checked the Item document.
		with _as(USER_ITEM_1), patch(STOCK_HELPER, return_value=5.0) as helper:
			with self.assertRaises(PermissionDeniedError):
				get_stock_balance(ITEM_2, self.wh_a1)
		helper.assert_not_called()

	def test_unrestricted_user_reads_any_warehouse(self):
		with _as(USER_UNRESTRICTED), patch(STOCK_HELPER, return_value=5.0):
			self.assertEqual(get_stock_balance(ITEM_2, self.wh_b), {"qty": 5.0})


class TestGetValuationRateScope(LedgerScopeTestCase):
	def test_company_scoped_user_denied_for_other_company(self):
		with _as(USER_COMPANY_A), patch(VALUATION_HELPER, return_value=7.0) as helper:
			with self.assertRaises(PermissionDeniedError):
				get_valuation_rate(ITEM_1, COMPANY_B)
		helper.assert_not_called()

	def test_company_scoped_user_denied_for_other_company_warehouse(self):
		with _as(USER_COMPANY_A), patch(VALUATION_HELPER, return_value=7.0) as helper:
			with self.assertRaises(PermissionDeniedError):
				get_valuation_rate(ITEM_1, COMPANY_A, self.wh_b)
		helper.assert_not_called()

	def test_company_scoped_user_allowed_for_own_company(self):
		with _as(USER_COMPANY_A), patch(VALUATION_HELPER, return_value=7.0):
			self.assertEqual(get_valuation_rate(ITEM_1, COMPANY_A), {"rate": 7.0})
			self.assertEqual(get_valuation_rate(ITEM_1, COMPANY_A, self.wh_a1), {"rate": 7.0})

	def test_warehouse_user_permission_denies_other_warehouse(self):
		with _as(USER_WAREHOUSE_A1), patch(VALUATION_HELPER, return_value=7.0) as helper:
			with self.assertRaises(PermissionDeniedError):
				get_valuation_rate(ITEM_1, COMPANY_A, self.wh_a2)
		helper.assert_not_called()

	def test_unrestricted_user_reads_any_company(self):
		with _as(USER_UNRESTRICTED), patch(VALUATION_HELPER, return_value=7.0):
			self.assertEqual(get_valuation_rate(ITEM_1, COMPANY_B, self.wh_b), {"rate": 7.0})

	def test_warehouse_restricted_user_must_name_a_warehouse(self):
		with _as(USER_WAREHOUSE_A1), patch(VALUATION_HELPER, return_value=7.0) as helper:
			with self.assertRaises(PermissionDeniedError):
				get_valuation_rate(ITEM_1, COMPANY_A)
		helper.assert_not_called()

	def test_warehouse_restricted_user_allowed_with_permitted_warehouse(self):
		with _as(USER_WAREHOUSE_A1), patch(VALUATION_HELPER, return_value=7.0):
			self.assertEqual(get_valuation_rate(ITEM_1, COMPANY_A, self.wh_a1), {"rate": 7.0})

	def test_unrestricted_user_needs_no_warehouse(self):
		with _as(USER_UNRESTRICTED), patch(VALUATION_HELPER, return_value=7.0):
			self.assertEqual(get_valuation_rate(ITEM_1, COMPANY_A), {"rate": 7.0})

	def test_company_scope_alone_does_not_require_a_warehouse(self):
		with _as(USER_COMPANY_A), patch(VALUATION_HELPER, return_value=7.0):
			self.assertEqual(get_valuation_rate(ITEM_1, COMPANY_A), {"rate": 7.0})


BALANCE_HELPER = "erpnext.accounts.utils.get_balance_on"
ACCOUNTING_DIMENSIONS = (
	"erpnext.accounts.doctype.accounting_dimension.accounting_dimension.get_accounting_dimensions"
)


class TestGetBalanceOnGlDimensionScope(LedgerScopeTestCase):
	def test_preconditions_users_read_ledger(self):
		# Without GL Entry read the refusals below could pass for the wrong reason.
		for user in (USER_GL_PROJECT, USER_GL_COST_CENTER, USER_GL_FREE):
			self.assertTrue(frappe.has_permission("GL Entry", "read", user=user))
		self.assertEqual(frappe.db.get_value("Account", self.account_pl, "report_type"), "Profit and Loss")
		self.assertEqual(frappe.db.get_value("Account", self.account_bs, "report_type"), "Balance Sheet")

	def test_project_restricted_user_refused(self):
		with _as(USER_GL_PROJECT), patch(BALANCE_HELPER, return_value=10.0) as helper:
			with self.assertRaises(PermissionDeniedError):
				get_balance_on(account=self.account_pl, cost_center=self.cost_center)
			with self.assertRaises(PermissionDeniedError):
				get_balance_on(account=self.account_bs)
		helper.assert_not_called()

	def test_cost_center_restricted_user_refused_without_cost_center(self):
		with _as(USER_GL_COST_CENTER), patch(BALANCE_HELPER, return_value=10.0) as helper:
			with self.assertRaises(PermissionDeniedError):
				get_balance_on(account=self.account_pl)
		helper.assert_not_called()

	def test_cost_center_restricted_user_refused_for_other_cost_center(self):
		with _as(USER_GL_COST_CENTER), patch(BALANCE_HELPER, return_value=10.0) as helper:
			with self.assertRaises(PermissionDeniedError):
				get_balance_on(account=self.account_pl, cost_center=self.cost_center_other)
		helper.assert_not_called()

	def test_cost_center_restricted_user_refused_where_cost_center_is_ignored(self):
		# ERPNext applies cost_center to Profit and Loss accounts only, so a
		# Balance Sheet account or a party balance would still sum every row.
		with _as(USER_GL_COST_CENTER), patch(BALANCE_HELPER, return_value=10.0) as helper:
			with self.assertRaises(PermissionDeniedError):
				get_balance_on(account=self.account_bs, cost_center=self.cost_center)
			with self.assertRaises(PermissionDeniedError):
				get_balance_on(party_type="Customer", party=self.customer, cost_center=self.cost_center)
		helper.assert_not_called()

	def test_cost_center_restricted_user_allowed_for_permitted_cost_center(self):
		with _as(USER_GL_COST_CENTER), patch(BALANCE_HELPER, return_value=10.0) as helper:
			out = get_balance_on(account=self.account_pl, cost_center=self.cost_center)
		self.assertEqual(out["balance"], 10.0)
		self.assertEqual(helper.call_args.kwargs["cost_center"], self.cost_center)

	def test_unrestricted_user_unchanged(self):
		with _as(USER_GL_FREE), patch(BALANCE_HELPER, return_value=10.0) as helper:
			out = get_balance_on(account=self.account_bs)
			get_balance_on(account=self.account_pl, cost_center=self.cost_center_other)
		self.assertEqual(out["balance"], 10.0)
		self.assertEqual(helper.call_count, 2)

	def test_group_cost_center_allowed_when_whole_subtree_permitted(self):
		with _as(USER_GL_GROUP), patch(BALANCE_HELPER, return_value=10.0) as helper:
			get_balance_on(account=self.account_pl, cost_center=self.cc_group)
			get_balance_on(account=self.account_pl, cost_center=self.cc_child_1)
		self.assertEqual(helper.call_args_list[0].kwargs["cost_center"], self.cc_group)

	def test_group_cost_center_refused_when_descendants_not_permitted(self):
		# Permission on the group row only (hide_descendants): ERPNext would
		# still sum the whole subtree for the group.
		with _as(USER_GL_GROUP_HIDDEN), patch(BALANCE_HELPER, return_value=10.0) as helper:
			with self.assertRaises(PermissionDeniedError):
				get_balance_on(account=self.account_pl, cost_center=self.cc_group)
		helper.assert_not_called()

	def test_restrictions_use_accounting_dimensions_and_gl_branch_link(self):
		perms = frappe._dict(
			{
				"Cost Center": [frappe._dict(doc="CC-1", applicable_for=None)],
				"Project": [frappe._dict(doc="P-1", applicable_for="GL Entry")],
				"Branch": [frappe._dict(doc="B-1", applicable_for=None)],
				"Department": [frappe._dict(doc="D-1", applicable_for=None)],
				"Customer": [frappe._dict(doc="C-1", applicable_for=None)],
			}
		)
		dimensions = [frappe._dict(document_type="Department"), frappe._dict(document_type="Branch")]
		with (
			patch("jarvis.tools._ledger_access.get_user_permissions", return_value=perms),
			patch(ACCOUNTING_DIMENSIONS, return_value=dimensions),
		):
			self.assertEqual(
				gl_dimension_restrictions("anyone@example.com"),
				{
					"Cost Center": {"CC-1"},
					"Project": {"P-1"},
					"Branch": {"B-1"},
					"Department": {"D-1"},
				},
			)

	def test_branch_counts_only_where_gl_entry_links_it(self):
		on_site = any(f.options == "Branch" for f in frappe.get_meta("GL Entry").get_link_fields())
		with patch(ACCOUNTING_DIMENSIONS, return_value=[]):
			doctypes = gl_dimension_doctypes()
		self.assertEqual(doctypes - {"Branch"}, {"Cost Center", "Project"})
		self.assertEqual("Branch" in doctypes, on_site)
		with patch(ACCOUNTING_DIMENSIONS, return_value=[frappe._dict(document_type="Branch")]):
			self.assertIn("Branch", gl_dimension_doctypes())

	def test_restriction_for_another_doctype_does_not_count(self):
		perms = frappe._dict({"Project": [frappe._dict(doc="P-1", applicable_for="Task")]})
		with patch("jarvis.tools._ledger_access.get_user_permissions", return_value=perms):
			self.assertEqual(gl_dimension_restrictions("anyone@example.com"), {})

	def test_accounting_dimension_restricted_user_refused(self):
		perms = frappe._dict({"Department": [frappe._dict(doc="D-1", applicable_for=None)]})
		with (
			_as(USER_GL_FREE),
			patch("jarvis.tools._ledger_access.get_user_permissions", return_value=perms),
			patch(ACCOUNTING_DIMENSIONS, return_value=[frappe._dict(document_type="Department")]),
			patch(BALANCE_HELPER, return_value=10.0) as helper,
			self.assertRaises(PermissionDeniedError),
		):
			get_balance_on(account=self.account_pl, cost_center=self.cc_group)
		helper.assert_not_called()

	def test_accounting_dimension_with_cost_center_restriction_refused(self):
		# A Cost Center restriction does not excuse another dimension's.
		perms = frappe._dict(
			{
				"Cost Center": [frappe._dict(doc=self.cost_center, applicable_for=None)],
				"Department": [frappe._dict(doc="D-1", applicable_for=None)],
			}
		)
		with (
			_as(USER_GL_FREE),
			patch("jarvis.tools._ledger_access.get_user_permissions", return_value=perms),
			patch(ACCOUNTING_DIMENSIONS, return_value=[frappe._dict(document_type="Department")]),
			patch(BALANCE_HELPER, return_value=10.0) as helper,
			self.assertRaises(PermissionDeniedError),
		):
			get_balance_on(account=self.account_pl, cost_center=self.cost_center)
		helper.assert_not_called()

	def test_branch_restricted_user_refused(self):
		perms = frappe._dict({"Branch": [frappe._dict(doc="B-1", applicable_for=None)]})
		with (
			_as(USER_GL_FREE),
			patch("jarvis.tools._ledger_access.get_user_permissions", return_value=perms),
			patch(ACCOUNTING_DIMENSIONS, return_value=[frappe._dict(document_type="Branch")]),
			patch(BALANCE_HELPER, return_value=10.0) as helper,
			self.assertRaises(PermissionDeniedError),
		):
			get_balance_on(account=self.account_pl, cost_center=self.cost_center)
		helper.assert_not_called()


class TestGetCustomerOutstandingReadableDocuments(LedgerScopeTestCase):
	"""The Sales Order and Delivery Note parts count only documents the
	caller can read; an unrestricted caller gets ERPNext's own number.

	Documents are written with db_insert (no submit flow, so no items,
	accounts or stock ledger are needed); amounts:

	  GL            debit 5000 / credit 1000 (cost center A), debit 300 (cost center B)
	  SO-1  P1      1000 x 75% unbilled = 750
	  SO-2  P2       400 x 100% unbilled = 400
	  SO closed / fully billed: excluded
	  DN-1  P1      600 item (6 qty), 2 qty billed -> 4 / 6 x 600 / 600 x 708 = 472
	  DN-2  P2      300 item (3 qty), 1 qty returned -> 2 / 3 x 300 / 300 x 354 = 236
	  DN item against a Sales Order: excluded

	ERPNext prices a Delivery Note by quantity (net of billed and returned stock
	quantity), so the rows carry stock_qty and base_net_amount (the formula
	divides by them) and the billing Sales Invoice exists.
	"""

	GL_TOTAL = 4300.0
	GL_COST_CENTER_A = 4000.0
	SO_P1 = 750.0
	SO_ALL = 1150.0
	DN_P1 = 472.0
	DN_ALL = 708.0

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.customer = _ensure_customer(CUSTOMER)
		cls.cc_a = frappe.db.get_value("Cost Center", {"company": COMPANY_A, "is_group": 0})
		cls.cc_b = _ensure_cost_center(COST_CENTER_OTHER, COMPANY_A)
		cls.p1 = _ensure_project(PROJECT, COMPANY_A)
		cls.p2 = _ensure_project(PROJECT_2, COMPANY_A)
		_ensure_user_permission(USER_OUTSTANDING_PROJECT, "Project", cls.p1)
		cls._insert_ledger_and_documents()

	@classmethod
	def _insert(cls, doctype: str, name: str, **values) -> None:
		frappe.get_doc({"doctype": doctype, "name": name, **values}).db_insert()

	@classmethod
	def _insert_ledger_and_documents(cls):
		gl = {
			"party_type": "Customer",
			"party": cls.customer,
			"company": COMPANY_A,
			"is_cancelled": 0,
			"docstatus": 1,
			"posting_date": frappe.utils.today(),
		}
		cls._insert("GL Entry", "_JLS-GLE-1", debit=5000, credit=0, cost_center=cls.cc_a, **gl)
		cls._insert("GL Entry", "_JLS-GLE-2", debit=0, credit=1000, cost_center=cls.cc_a, **gl)
		cls._insert("GL Entry", "_JLS-GLE-3", debit=300, credit=0, cost_center=cls.cc_b, **gl)
		cls._insert(
			"GL Entry", "_JLS-GLE-4", debit=999, credit=0, cost_center=cls.cc_a, **{**gl, "is_cancelled": 1}
		)

		so = {"customer": cls.customer, "company": COMPANY_A, "docstatus": 1}
		cls._insert(
			"Sales Order",
			"_JLS-SO-1",
			base_grand_total=1000,
			per_billed=25,
			status="To Bill",
			project=cls.p1,
			**so,
		)
		cls._insert(
			"Sales Order",
			"_JLS-SO-2",
			base_grand_total=400,
			per_billed=0,
			status="To Deliver and Bill",
			project=cls.p2,
			**so,
		)
		cls._insert(
			"Sales Order",
			"_JLS-SO-3",
			base_grand_total=900,
			per_billed=0,
			status="Closed",
			project=cls.p1,
			**so,
		)
		cls._insert(
			"Sales Order",
			"_JLS-SO-4",
			base_grand_total=900,
			per_billed=100,
			status="Completed",
			project=cls.p1,
			**so,
		)

		dn = {"customer": cls.customer, "company": COMPANY_A, "docstatus": 1, "status": "To Bill"}
		cls._insert(
			"Delivery Note", "_JLS-DN-1", base_net_total=600, base_grand_total=708, project=cls.p1, **dn
		)
		cls._insert(
			"Delivery Note", "_JLS-DN-2", base_net_total=300, base_grand_total=354, project=cls.p2, **dn
		)
		cls._insert(
			"Delivery Note",
			"_JLS-DN-3",
			base_net_total=500,
			base_grand_total=590,
			project=cls.p1,
			**{**dn, "status": "Closed"},
		)

		def dn_item(name, parent, amount, stock_qty, **extra):
			cls._insert(
				"Delivery Note Item",
				name,
				parent=parent,
				parenttype="Delivery Note",
				parentfield="items",
				amount=amount,
				base_net_amount=amount,
				stock_qty=stock_qty,
				docstatus=1,
				**extra,
			)

		dn_item("_JLS-DNI-1", "_JLS-DN-1", 600, 6)
		dn_item("_JLS-DNI-2", "_JLS-DN-2", 300, 3, returned_qty=1)
		dn_item("_JLS-DNI-3", "_JLS-DN-1", 250, 5, against_sales_order="_JLS-SO-1")
		dn_item("_JLS-DNI-4", "_JLS-DN-3", 500, 5)
		cls._insert(
			"Sales Invoice",
			"_JLS-SI-1",
			customer=cls.customer,
			company=COMPANY_A,
			docstatus=1,
			is_return=0,
		)
		cls._insert(
			"Sales Invoice Item",
			"_JLS-SII-1",
			parent="_JLS-SI-1",
			parenttype="Sales Invoice",
			parentfield="items",
			dn_detail="_JLS-DNI-1",
			amount=200,
			stock_qty=2,
			docstatus=1,
		)

	def _erpnext(self, **kwargs) -> float:
		from erpnext.selling.doctype.customer.customer import get_customer_outstanding as erpnext_gco

		return erpnext_gco(customer=self.customer, company=COMPANY_A, **kwargs)

	def test_preconditions_user_reads_customer_ledger_and_only_p1_documents(self):
		user = USER_OUTSTANDING_PROJECT
		self.assertTrue(frappe.has_permission("Customer", "read", doc=self.customer, user=user))
		self.assertTrue(frappe.has_permission("GL Entry", "read", user=user))
		for doctype, readable, hidden in (
			("Sales Order", "_JLS-SO-1", "_JLS-SO-2"),
			("Delivery Note", "_JLS-DN-1", "_JLS-DN-2"),
		):
			self.assertTrue(frappe.has_permission(doctype, "read", doc=readable, user=user))
			self.assertFalse(frappe.has_permission(doctype, "read", doc=hidden, user=user))

	def test_unrestricted_user_matches_erpnext(self):
		with _as("Administrator"):
			for kwargs in (
				{},
				{"ignore_outstanding_sales_order": True},
				{"cost_center": self.cc_a},
				{"cost_center": self.cc_a, "ignore_outstanding_sales_order": True},
			):
				got = get_customer_outstanding(self.customer, COMPANY_A, **kwargs)["outstanding"]
				self.assertAlmostEqual(got, self._erpnext(**kwargs), places=4, msg=str(kwargs))

	def test_unrestricted_user_total(self):
		with _as("Administrator"):
			out = get_customer_outstanding(self.customer, COMPANY_A)
		self.assertAlmostEqual(out["outstanding"], self.GL_TOTAL + self.SO_ALL + self.DN_ALL, places=4)

	def test_restricted_user_counts_only_readable_orders_and_notes(self):
		with _as(USER_OUTSTANDING_PROJECT):
			out = get_customer_outstanding(self.customer, COMPANY_A)
		self.assertAlmostEqual(out["outstanding"], self.GL_TOTAL + self.SO_P1 + self.DN_P1, places=4)

	def test_restricted_user_ignore_sales_order_and_cost_center_still_work(self):
		with _as(USER_OUTSTANDING_PROJECT):
			no_so = get_customer_outstanding(self.customer, COMPANY_A, ignore_outstanding_sales_order=True)[
				"outstanding"
			]
			cc_a = get_customer_outstanding(self.customer, COMPANY_A, cost_center=self.cc_a)["outstanding"]
		self.assertAlmostEqual(no_so, self.GL_TOTAL + self.DN_P1, places=4)
		self.assertAlmostEqual(cc_a, self.GL_COST_CENTER_A + self.SO_P1 + self.DN_P1, places=4)

	def test_user_without_order_or_note_read_gets_the_gl_outstanding(self):
		user = USER_OUTSTANDING_NO_ORDERS
		self.assertTrue(frappe.has_permission("Customer", "read", doc=self.customer, user=user))
		self.assertTrue(frappe.has_permission("GL Entry", "read", user=user))
		self.assertFalse(frappe.has_permission("Sales Order", "read", user=user))
		self.assertFalse(frappe.has_permission("Delivery Note", "read", user=user))
		with _as(user):
			out = get_customer_outstanding(self.customer, COMPANY_A)
		self.assertAlmostEqual(out["outstanding"], self.GL_TOTAL, places=4)

	def test_user_without_note_read_still_gets_sales_orders(self):
		user = USER_OUTSTANDING_NO_NOTES
		self.assertTrue(frappe.has_permission("Sales Order", "read", user=user))
		self.assertFalse(frappe.has_permission("Delivery Note", "read", user=user))
		with _as(user):
			out = get_customer_outstanding(self.customer, COMPANY_A)
		self.assertAlmostEqual(out["outstanding"], self.GL_TOTAL + self.SO_ALL, places=4)


class TestGetCustomerOutstandingDeliveryReturns(LedgerScopeTestCase):
	"""Delivery Note part with returns, chunking and an unreadable return note.

	A separate customer keeps these documents out of the totals above. The
	customer has no ledger or order rows, so the whole figure is Delivery Notes:

	  DN-R1  P1  1000 net / 1180 gross, one row of 10 qty with 4 returned
	  DN-R1-RET  P2  the return note (is_return, negative total: never counted itself)
	  SI-1   bills 3 qty of the DN-R1 row; SI-CN is a credit note against the
	         return row (-4 qty, update_billed_amount_in_delivery_note)
	         -> billed 3 - 4 = -1, so (10 + 1 - 4) / 10 x 1180 = 826
	  DN-R2  P2  500 net / 590 gross, 5 qty unbilled = 590
	  DN-R3  P1  200 net / 236 gross, 2 qty unbilled = 236
	"""

	DN_R1 = 826.0
	DN_R2 = 590.0
	DN_R3 = 236.0

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.customer = _ensure_customer(CUSTOMER_RETURNS)
		cls.p1 = _ensure_project(PROJECT, COMPANY_A)
		cls.p2 = _ensure_project(PROJECT_2, COMPANY_A)
		_ensure_user_permission(USER_OUTSTANDING_PROJECT, "Project", cls.p1)
		cls._insert_documents()

	@classmethod
	def _insert(cls, doctype: str, name: str, **values) -> None:
		frappe.get_doc({"doctype": doctype, "name": name, **values}).db_insert()

	@classmethod
	def _insert_documents(cls):
		dn = {"customer": cls.customer, "company": COMPANY_A, "docstatus": 1, "status": "To Bill"}
		cls._insert(
			"Delivery Note", "_JLS-RDN-1", base_net_total=1000, base_grand_total=1180, project=cls.p1, **dn
		)
		cls._insert(
			"Delivery Note",
			"_JLS-RDN-1-RET",
			base_net_total=-400,
			base_grand_total=-472,
			is_return=1,
			project=cls.p2,
			**dn,
		)
		cls._insert(
			"Delivery Note", "_JLS-RDN-2", base_net_total=500, base_grand_total=590, project=cls.p2, **dn
		)
		cls._insert(
			"Delivery Note", "_JLS-RDN-3", base_net_total=200, base_grand_total=236, project=cls.p1, **dn
		)

		def dn_item(name, parent, amount, stock_qty, **extra):
			cls._insert(
				"Delivery Note Item",
				name,
				parent=parent,
				parenttype="Delivery Note",
				parentfield="items",
				amount=amount,
				base_net_amount=amount,
				stock_qty=stock_qty,
				docstatus=1,
				**extra,
			)

		dn_item("_JLS-RDNI-1", "_JLS-RDN-1", 1000, 10, returned_qty=4)
		dn_item("_JLS-RDNI-1-RET", "_JLS-RDN-1-RET", -400, -4, dn_detail="_JLS-RDNI-1")
		dn_item("_JLS-RDNI-2", "_JLS-RDN-2", 500, 5)
		dn_item("_JLS-RDNI-3", "_JLS-RDN-3", 200, 2)

		def invoice(name, item_name, dn_detail, stock_qty, **extra):
			cls._insert(
				"Sales Invoice",
				name,
				customer=cls.customer,
				company=COMPANY_A,
				docstatus=1,
				**extra,
			)
			cls._insert(
				"Sales Invoice Item",
				item_name,
				parent=name,
				parenttype="Sales Invoice",
				parentfield="items",
				dn_detail=dn_detail,
				stock_qty=stock_qty,
				docstatus=1,
			)

		invoice("_JLS-RSI-1", "_JLS-RSII-1", "_JLS-RDNI-1", 3, is_return=0)
		invoice(
			"_JLS-RSI-CN",
			"_JLS-RSII-CN",
			"_JLS-RDNI-1-RET",
			-4,
			is_return=1,
			update_billed_amount_in_delivery_note=1,
		)

	def _erpnext(self) -> float:
		from erpnext.selling.doctype.customer.customer import get_customer_outstanding as erpnext_gco

		return erpnext_gco(customer=self.customer, company=COMPANY_A)

	def _outstanding(self, user: str) -> float:
		with _as(user):
			return get_customer_outstanding(self.customer, COMPANY_A)["outstanding"]

	def test_unrestricted_user_matches_erpnext_with_credit_note_against_return(self):
		got = self._outstanding("Administrator")
		self.assertAlmostEqual(got, self._erpnext(), places=4)
		self.assertAlmostEqual(got, self.DN_R1 + self.DN_R2 + self.DN_R3, places=4)

	def test_total_is_unchanged_across_several_chunks(self):
		for chunk in (1, 2):
			with _name_chunk(chunk):
				got = self._outstanding("Administrator")
			self.assertAlmostEqual(got, self._erpnext(), places=4, msg=f"chunk={chunk}")

	def test_restricted_user_chunked_counts_only_readable_notes(self):
		with _name_chunk(1):
			got = self._outstanding(USER_OUTSTANDING_PROJECT)
		self.assertAlmostEqual(got, self.DN_R1 + self.DN_R3, places=4)

	def test_unreadable_return_note_only_reduces_readable_rows(self):
		user = USER_OUTSTANDING_PROJECT
		self.assertFalse(frappe.has_permission("Delivery Note", "read", doc="_JLS-RDN-1-RET", user=user))
		self.assertTrue(frappe.has_permission("Delivery Note", "read", doc="_JLS-RDN-1", user=user))
		# The credit note against the unreadable return still lands on the readable
		# row (826, not the 826 + 590 an unrestricted caller sees): no leak, no crash.
		got = self._outstanding(user)
		self.assertAlmostEqual(got, self.DN_R1 + self.DN_R3, places=4)
		self.assertLess(got, self._erpnext())


class TestPaymentCalendarBankGlScope(LedgerScopeTestCase):
	REFUSAL = "Selected bank balances are outside your permitted scope."
	GL_ENTRY = "_JLS Bank GL Entry"

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.clear_cache(doctype="GL Entry")
		root = frappe.db.get_value("Account", {"account_name": ACCOUNT_ROOT_BS, "company": COMPANY_A})
		cls.accounts = [
			_ensure_account(name, COMPANY_A, parent_account=root, root_type="Asset", account_type="Bank")
			for name in ("_JLS Bank A", "_JLS Bank B")
		]
		cls.book = frappe.get_doc(doctype="Finance Book", finance_book_name="_JLS Finance Book").insert().name
		frappe.get_doc(
			doctype="GL Entry", name=cls.GL_ENTRY, company=COMPANY_A, account=cls.accounts[0]
		).db_insert()

	def setUp(self):
		super().setUp()
		frappe.db.savepoint("jls_bank_scope")
		frappe.clear_cache(user=USER_GL_FREE)
		self._clear_request_cache()
		self.addCleanup(self._clear_request_cache)
		self.hooks = {name: {} for name in AUDITED_WILDCARD_HOOKS}
		get_hooks = frappe.get_hooks

		def get_permission_hooks(hook=None, *args, **kwargs):
			if hook in self.hooks:
				return self.hooks[hook]
			return get_hooks(hook, *args, **kwargs)

		hooks_patch = patch.object(frappe, "get_hooks", side_effect=get_permission_hooks)
		hooks_patch.start()
		self.addCleanup(hooks_patch.stop)
		self.query_scripts = {}
		script_patch = patch.object(
			server_script_utils,
			"get_server_script_map",
			return_value={"permission_query": self.query_scripts},
		)
		script_patch.start()
		self.addCleanup(script_patch.stop)

	def tearDown(self):
		super().tearDown()
		frappe.db.rollback(save_point="jls_bank_scope")
		frappe.clear_cache(user=USER_GL_FREE)

	def test_gl_entry_user_permission_refuses(self):
		self._permit("GL Entry", self.GL_ENTRY)
		self._assert_refused()

	def test_finance_book_user_permission_refuses(self):
		self._permit("Finance Book", self.book)
		self._assert_refused()

	def test_company_user_permission_refuses_other_company(self):
		self._permit("Company", COMPANY_B, applicable_for="GL Entry")
		with patch.object(frappe, "logger") as logger:
			self._assert_refused()
		logger.return_value.debug.assert_any_call(
			"bank_scope_refused doctype=GL Entry reason=%s", "company_scope"
		)

	def test_account_user_permission_refuses_partial_selection(self):
		self._permit("Account", self.accounts[0], applicable_for="GL Entry")
		with patch.object(frappe, "logger") as logger:
			self._assert_refused()
		logger.return_value.debug.assert_any_call(
			"bank_scope_refused doctype=GL Entry reason=%s", "account_scope"
		)

	def test_no_user_permission_allows_selection(self):
		self._assert_allowed()

	def test_company_user_permission_allows_selected_company(self):
		self._permit("Company", COMPANY_A, applicable_for="GL Entry")
		self._assert_allowed()

	def test_account_user_permissions_allow_all_selected_accounts(self):
		self._permit_selected_accounts()
		self._assert_allowed()

	def test_account_user_permissions_allow_selecting_one_of_multiple_permitted_accounts(self):
		self._permit_selected_accounts()
		self._assert_allowed(self.accounts[:1])

	def test_company_user_permissions_allow_each_permitted_company(self):
		root = _ensure_account(ACCOUNT_ROOT_BS, COMPANY_B, is_group=1, root_type="Asset")
		other_bank = _ensure_account(
			"_JLS Bank C", COMPANY_B, parent_account=root, root_type="Asset", account_type="Bank"
		)
		self._permit("Company", COMPANY_A, applicable_for="GL Entry")
		self._permit("Company", COMPANY_B, applicable_for="GL Entry")
		# Check both companies so the order of the permissions does not matter.
		self._assert_allowed()
		self._assert_allowed([other_bank], company=COMPANY_B)

	def test_company_and_account_user_permissions_allow_covered_selection(self):
		self._permit("Company", COMPANY_A, applicable_for="GL Entry")
		self._permit_selected_accounts()
		self._assert_allowed()

	def test_second_company_link_refuses_permitted_company(self):
		self._add_gl_link("_jls_second_company", "Company")
		self._permit("Company", COMPANY_A)
		with _as(USER_GL_FREE):
			self.assertEqual(
				reportview.build_match_conditions("GL Entry", USER_GL_FREE, as_condition=False),
				[{"Company": [COMPANY_A]}],
			)
			self.assertIn(
				"_jls_second_company",
				reportview.build_match_conditions("GL Entry", USER_GL_FREE, as_condition=True),
			)
			with patch.object(frappe, "logger") as logger, self._bank_read_path() as amounts:
				with self.assertRaises(PermissionDeniedError) as error:
					banks.read_bank_balances(COMPANY_A, self.accounts, frappe.utils.today())
				self.assertEqual(str(error.exception), self.REFUSAL)
				amounts.assert_not_called()
		logger.return_value.debug.assert_any_call(
			"bank_scope_refused doctype=GL Entry reason=%s", "unfiltered_link"
		)

	def test_second_account_link_refuses_permitted_accounts(self):
		self._add_gl_link("_jls_second_account", "Account")
		self._permit_selected_accounts()
		with patch.object(frappe, "logger") as logger:
			self._assert_refused()
		logger.return_value.debug.assert_any_call(
			"bank_scope_refused doctype=GL Entry reason=%s", "unfiltered_link"
		)

	def test_second_company_link_that_ignores_user_permissions_allows(self):
		self._add_gl_link("_jls_second_company", "Company", ignore_user_permissions=1)
		self._permit("Company", COMPANY_A)
		with _as(USER_GL_FREE):
			self.assertNotIn(
				"_jls_second_company",
				reportview.build_match_conditions("GL Entry", USER_GL_FREE, as_condition=True),
			)
		self._assert_allowed()

	def test_second_company_link_without_company_permission_allows(self):
		self._add_gl_link("_jls_second_company", "Company")
		self._permit_selected_accounts()
		self._assert_allowed()

	def test_unfiltered_links_read_from_meta_at_each_call(self):
		self._permit("Company", COMPANY_A)
		self._assert_allowed()
		original_get_link_fields = Meta.get_link_fields

		def get_link_fields(meta):
			fields = original_get_link_fields(meta)
			if meta.name == "GL Entry":
				extra_field = frappe._dict(
					fieldname="_jls_second_company", options="Company", ignore_user_permissions=0
				)
				return [*fields, extra_field]
			return fields

		with patch.object(Meta, "get_link_fields", autospec=True, side_effect=get_link_fields):
			self._assert_refused()

	def test_gl_entry_query_hook_refuses(self):
		self.hooks["permission_query_conditions"]["GL Entry"] = ["custom_app.permissions.gl_query"]
		self._assert_refused()

	def test_gl_entry_has_permission_hook_refuses(self):
		self.hooks["has_permission"]["GL Entry"] = ["custom_app.permissions.gl_permission"]
		self._assert_refused()

	def test_audited_wildcard_hooks_follow_installed_erpnext_major(self):
		for name, paths in AUDITED_WILDCARD_HOOKS.items():
			with self.subTest(hook=name), patch.dict(self.hooks[name], {"*": sorted(paths)}):
				self._clear_request_cache()
				if erpnext.__version__.split(".")[0] == "16":
					with _as(USER_GL_FREE):
						_ledger_access.assert_gl_entry_unscoped(COMPANY_A, self.accounts)
				else:
					self._assert_refused()

	def test_unaudited_wildcard_hooks_refuse_on_v15_and_v16(self):
		for version in ("15.0.0", "16.0.0"):
			for name in AUDITED_WILDCARD_HOOKS:
				with (
					self.subTest(version=version, hook=name),
					patch.object(erpnext, "__version__", version),
					patch.dict(self.hooks[name], {"*": ["custom_app.permissions.any"]}),
				):
					self._clear_request_cache()
					self._assert_refused()

	def test_audited_wildcard_hooks_kept_on_v16_refuse(self):
		self._permit("Company", COMPANY_A, applicable_for="GL Entry")
		with (
			patch.object(erpnext, "__version__", "16.0.0"),
			patch.object(permission_hooks, "_restriction_configured", return_value=True) as restricted,
		):
			for name, paths in AUDITED_WILDCARD_HOOKS.items():
				with self.subTest(hook=name), patch.dict(self.hooks[name], {"*": sorted(paths)}):
					self._clear_request_cache()
					restricted.reset_mock()
					self._assert_refused()
					restricted.assert_called_once_with()

	def test_gl_entry_permission_query_server_script_refuses(self):
		self.query_scripts["GL Entry"] = "_JLS Enabled Permission Query"
		self._assert_refused()

	def test_unrelated_permission_hooks_and_query_script_allow_selection(self):
		self.hooks["permission_query_conditions"]["Sales Invoice"] = ["custom_app.permissions.invoice_query"]
		self.hooks["has_permission"]["Sales Invoice"] = ["custom_app.permissions.invoice_permission"]
		self.query_scripts["Sales Invoice"] = "_JLS Invoice Permission Query"
		self._assert_allowed()

	def test_gl_entry_owner_only_rights_refuse(self):
		for right in ("read", "report", "select"):
			with (
				self.subTest(right=right),
				patch.object(
					frappe.permissions,
					"get_role_permissions",
					return_value=frappe._dict(read=1, has_if_owner_enabled=True, if_owner={right: 0}),
				),
			):
				self._clear_request_cache()
				self._assert_refused()

	def test_gl_entry_owner_only_write_allows_selection(self):
		with (
			_as(USER_GL_FREE),
			patch.object(
				frappe.permissions,
				"get_role_permissions",
				return_value=frappe._dict(read=1, has_if_owner_enabled=True, if_owner={"write": 0}),
			),
		):
			_ledger_access.assert_gl_entry_unscoped(COMPANY_A, self.accounts)

	def test_gl_entry_share_without_role_read_refuses(self):
		frappe.get_doc(
			doctype="DocShare",
			share_doctype="GL Entry",
			share_name=self.GL_ENTRY,
			user=USER_UNRESTRICTED,
			read=1,
		).db_insert()
		with _as(USER_UNRESTRICTED):
			self.assertTrue(frappe.has_permission("GL Entry", "read"))
			self.assertFalse(frappe.permissions.get_role_permissions("GL Entry").get("read"))
			self.assertEqual(reportview.build_match_conditions("GL Entry", as_condition=False), [])
			with self.assertRaises(PermissionDeniedError):
				_ledger_access.assert_gl_entry_unscoped(COMPANY_A, self.accounts)

	def test_gl_entry_match_permission_error_becomes_scope_refusal(self):
		with patch.object(reportview, "build_match_conditions", side_effect=frappe.PermissionError) as match:
			for _ in range(10):
				self._assert_refused()
		match.assert_called_once_with("GL Entry", USER_GL_FREE, as_condition=False)

	def test_gl_entry_scope_checks_run_once_and_account_coverage_is_rechecked(self):
		filters = [{"Company": [COMPANY_A], "Account": self.accounts[:1]}]
		with (
			_as(USER_GL_FREE),
			patch.object(frappe.permissions, "get_role_permissions", return_value={"read": 1}) as role_perms,
			patch.object(_ledger_access, "effective_hooks", return_value={}) as hooks,
			patch.object(server_script_utils, "get_server_script_map", return_value={}) as scripts,
			patch.object(reportview, "build_match_conditions", return_value=filters) as match,
		):
			for _ in range(10):
				_ledger_access.assert_gl_entry_unscoped(COMPANY_A, self.accounts[:1])
				with self.assertRaises(PermissionDeniedError):
					_ledger_access.assert_gl_entry_unscoped(COMPANY_A, self.accounts[1:])
		role_perms.assert_called_once_with("GL Entry", user=USER_GL_FREE)
		self.assertEqual(hooks.call_count, 2)
		scripts.assert_called_once_with()
		match.assert_called_once_with("GL Entry", USER_GL_FREE, as_condition=False)

	def test_gl_entry_scope_cache_isolated_by_user_company_and_request(self):
		with patch.object(reportview, "build_match_conditions", return_value=[]) as match:
			with _as(USER_GL_FREE):
				_ledger_access.assert_gl_entry_unscoped(COMPANY_A, self.accounts)
				_ledger_access.assert_gl_entry_unscoped(COMPANY_B, self.accounts)
			self.assertEqual(match.call_count, 2)
			with _as(USER_UNRESTRICTED), self.assertRaises(PermissionDeniedError):
				_ledger_access.assert_gl_entry_unscoped(COMPANY_A, self.accounts)
			self._clear_request_cache()
			match.side_effect = frappe.PermissionError
			self._assert_refused()
		self.assertEqual(match.call_count, 3)

	def test_gl_entry_scope_logs_refusal_cause_without_error_log(self):
		filters = [{"Finance Book": [self.book]}]
		with (
			patch.object(reportview, "build_match_conditions", return_value=filters) as match,
			patch.object(frappe, "logger") as logger,
			patch.object(frappe, "log_error") as log_error,
		):
			for _ in range(10):
				self._assert_refused()
		match.assert_called_once_with("GL Entry", USER_GL_FREE, as_condition=False)
		logger.assert_called_once_with("payment_calendar")
		logger.return_value.debug.assert_called_once_with(
			"bank_scope_refused doctype=GL Entry reason=%s", "unsupported_match_option"
		)
		log_error.assert_not_called()

	def test_v1_bank_read_refuses_before_summing_gl_entries(self):
		self._permit("Finance Book", self.book)
		with _as(USER_GL_FREE), self._bank_read_path() as amounts:
			with self.assertRaises(PermissionDeniedError):
				banks.read_bank_balances(COMPANY_A, self.accounts, frappe.utils.today())
			amounts.assert_not_called()
			with self.assertRaises(frappe.PermissionError) as error:
				scope.normalize_scope(COMPANY_A, self.accounts)
			self.assertEqual(str(error.exception), self.REFUSAL)

	def test_cache_shadow_handles_bank_scope_refusal_on_repeated_runs(self):
		try:
			cache_shadow = importlib.import_module("jarvis.payment_calendar.cache_shadow")
		except ModuleNotFoundError as exc:
			if exc.name != "jarvis.payment_calendar.cache_shadow":
				raise
			self.skipTest("Payment Calendar cache_shadow is absent on this branch (version-15-hotfix).")
		from jarvis.payment_calendar import cache_alerts

		self._permit("Finance Book", self.book)
		rows = [
			{"kind": cache_shadow.cache_store.KIND_BANK, "account": self.accounts[0], "remaining": "0.00"}
		]
		payload = {"ple_book_flag": 0, "multibook_accounts": [], "precision": 2, "currency": "INR"}
		anchor = frappe.utils.getdate()
		with (
			_as(USER_GL_FREE),
			self._bank_read_path(),
			patch.object(cache_shadow.cache_state, "cache_settings", return_value=frappe._dict(active=True)),
			patch.object(cache_shadow.routing, "cache_build", return_value="test"),
			patch.object(frappe, "log_error") as log_error,
		):
			records = [cache_shadow.night_oracle(COMPANY_A, "Bank", anchor, rows, payload) for _ in range(2)]
			with patch.object(cache_alerts.cache_status, "oracle_records", return_value=records):
				diffs = cache_alerts.recent_diffs()
		self.assertEqual([r["outcome"] for r in records], ["not_compared"] * 2)
		self.assertEqual([r["reason"] for r in records], ["error:PermissionDeniedError"] * 2)
		self.assertEqual(diffs, [])
		log_error.assert_not_called()

	@staticmethod
	def _clear_request_cache():
		getattr(frappe.local, "request_cache", {}).clear()

	def _add_gl_link(self, fieldname, options, *, ignore_user_permissions=0):
		self.addCleanup(frappe.clear_cache, doctype="GL Entry")
		frappe.get_doc(
			doctype="Custom Field",
			name=f"GL Entry-{fieldname}",
			dt="GL Entry",
			fieldname=fieldname,
			label=fieldname,
			fieldtype="Link",
			options=options,
			insert_after="company",
			ignore_user_permissions=ignore_user_permissions,
		).db_insert()
		frappe.clear_cache(doctype="GL Entry")

	def _permit(self, allow, value, *, applicable_for=None):
		frappe.get_doc(
			doctype="User Permission",
			user=USER_GL_FREE,
			allow=allow,
			for_value=value,
			apply_to_all_doctypes=int(applicable_for is None),
			applicable_for=applicable_for,
		).insert()
		frappe.clear_cache(user=USER_GL_FREE)

	def _permit_selected_accounts(self):
		for account in self.accounts:
			self._permit("Account", account, applicable_for="GL Entry")

	def _assert_refused(self):
		with _as(USER_GL_FREE), self.assertRaises(PermissionDeniedError):
			_ledger_access.assert_gl_entry_unscoped(COMPANY_A, self.accounts)

	def _assert_allowed(self, accounts=None, *, company=COMPANY_A):
		if accounts is None:
			accounts = self.accounts
		with _as(USER_GL_FREE):
			_ledger_access.assert_gl_entry_unscoped(company, accounts)
			self.assertEqual(banks.validate_bank_accounts(company, accounts), accounts)

	@contextlib.contextmanager
	def _bank_read_path(self):
		with (
			patch.object(banks, "_bank_route", return_value=("one_pass", None)),
			patch.object(banks, "bank_read_inputs", return_value=banks.BankReadInputs(True, 2, None)),
			patch.object(banks, "one_pass_amounts", return_value=dict.fromkeys(self.accounts, 0)) as amounts,
		):
			yield amounts
