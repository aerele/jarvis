"""Ledger-read gate for the balance tools.

A party or account balance is a sum of GL Entries, so reading one needs the
same access as reading the ledger. Read on the Customer (or Account) is not
enough: Stock and Sales Users read customers, and Sales/Purchase Users read
accounts, without any ledger access. ERPNext v16 doesn't expose these helpers
over HTTP, so the jarvis tools are the only route to those numbers and must
apply the gate themselves.

Allowed when the user can read GL Entry (the General Ledger report's own
gate), or, for a Customer / Supplier balance, can run Accounts Receivable /
Accounts Payable, the reports that already show that balance.

A balance also sums GL Entries across every Cost Center, Project and Branch,
so a User Permission on one of those dimensions has to be honoured by the
caller (``assert_gl_balance_in_scope``).

The v1 bank sum refuses if its filters miss any GL Entry permission, including
a User Permission on another Company or Account Link (``assert_gl_entry_unscoped``).

The stock-quantity tools get the matching gate here: the Item, and the
Warehouse together with its Company, must be readable by the caller.
"""

from __future__ import annotations

from contextlib import suppress

import frappe
from frappe import permissions
from frappe.core.doctype.server_script import server_script_utils
from frappe.core.doctype.user_permission.user_permission import get_user_permissions
from frappe.desk import reportview
from frappe.utils.caching import request_cache

from jarvis.exceptions import PermissionDeniedError
from jarvis.permission_hooks import effective_hooks
from jarvis.tools._company_scope import assert_company_permitted

_PARTY_REPORT = {
	"Customer": "Accounts Receivable",
	"Supplier": "Accounts Payable",
}
_BANK_SCOPE_REFUSAL = "Selected bank balances are outside your permitted scope."
# GL Entry Link fields that the v1 bank SQL filters itself (`banks._ONE_PASS_SQL`).
_BANK_SQL_FILTERED = {"Company": "company", "Account": "account"}


def _can_run_report(report_name: str) -> bool:
	# The checks frappe.desk.query_report.get_report_doc applies, without its
	# frappe.throw (which would leave a message in the response's message_log).
	if not frappe.db.exists("Report", report_name):
		return False
	report = frappe.get_cached_doc("Report", report_name)
	return bool(
		not report.disabled and report.is_permitted() and frappe.has_permission(report.ref_doctype, "report")
	)


def can_read_ledger(party_type: str | None = None) -> bool:
	if frappe.has_permission("GL Entry", "read"):
		return True
	report = _PARTY_REPORT.get(party_type or "")
	return bool(report and _can_run_report(report))


def assert_ledger_readable(party_type: str | None = None) -> None:
	if not can_read_ledger(party_type):
		raise PermissionDeniedError(
			"no permission to read ledger balances (needs GL Entry read"
			+ (f" or the {_PARTY_REPORT[party_type]} report" if party_type in _PARTY_REPORT else "")
			+ ")"
		)


def assert_gl_entry_unscoped(company: str, accounts: list[str]) -> None:
	"""Allow a bank sum only when its company and account filters cover GL Entry's scope."""
	match_filters = _gl_entry_match_filters(frappe.session.user, company)
	if match_filters is None:
		raise PermissionDeniedError(_BANK_SCOPE_REFUSAL)
	unfiltered = _unfiltered_scope_links()
	for options in match_filters:
		if unfiltered.intersection(options):
			_log_bank_scope_refusal("unfiltered_link")
			raise PermissionDeniedError(_BANK_SCOPE_REFUSAL)
		if "Company" in options and company not in options["Company"]:
			_log_bank_scope_refusal("company_scope")
			raise PermissionDeniedError(_BANK_SCOPE_REFUSAL)
		if "Account" in options and not set(accounts).issubset(options["Account"]):
			_log_bank_scope_refusal("account_scope")
			raise PermissionDeniedError(_BANK_SCOPE_REFUSAL)


def assert_item_readable(item_code: str) -> None:
	# doc= applies Item User Permissions; ERPNext's own check is doctype-level only.
	if not frappe.has_permission("Item", "read", doc=item_code):
		raise PermissionDeniedError(f"no read permission on Item {item_code}")


def assert_warehouse_readable(warehouse: str) -> None:
	"""The caller can read ``warehouse`` (doc-level, so Warehouse User
	Permissions apply) and is permitted the Company that owns it."""
	if not frappe.has_permission("Warehouse", "read", doc=warehouse):
		raise PermissionDeniedError(f"no read permission on Warehouse {warehouse}")
	assert_company_permitted(frappe.db.get_value("Warehouse", warehouse, "company"))


def gl_dimension_doctypes() -> set[str]:
	"""DocTypes whose User Permissions can slice a GL Entry sum: Cost Center,
	Project, every enabled Accounting Dimension's document type, and Branch
	when this site links it from GL Entry (a Branch custom field). Company is
	scoped separately by _company_scope."""
	# Imported here: ERPNext is not a hard import of the jarvis app.
	from erpnext.accounts.doctype.accounting_dimension.accounting_dimension import (
		get_accounting_dimensions,
	)

	doctypes = {"Cost Center", "Project"}
	doctypes.update(d.document_type for d in get_accounting_dimensions(as_list=False) if d.document_type)
	if any(f.options == "Branch" for f in frappe.get_meta("GL Entry").get_link_fields()):
		doctypes.add("Branch")
	return doctypes


def gl_dimension_restrictions(user: str | None = None) -> dict[str, set[str]]:
	"""``{dimension DocType: permitted values}`` for each GL dimension the user
	is restricted on for GL Entry. A User Permission whose ``applicable_for`` is
	another DocType does not slice GL Entry, so it is not counted. Frappe has
	already expanded a group value to its descendants (unless hide_descendants)."""
	perms = get_user_permissions(user or frappe.session.user) or {}
	restrictions = {}
	for dimension in gl_dimension_doctypes():
		values = {
			p.get("doc")
			for p in perms.get(dimension) or []
			if p.get("applicable_for") in (None, "", "GL Entry")
		}
		if values:
			restrictions[dimension] = values
	return restrictions


def assert_gl_balance_in_scope(account: str | None, cost_center: str | None) -> None:
	"""Refuse a balance that would sum GL Entries outside the caller's GL
	dimension User Permissions.

	ERPNext's get_balance_on can only narrow by Cost Center, and only for a
	Profit and Loss account (it ignores cost_center for Balance Sheet accounts
	and party-only queries), and it expands a group cost center to its whole
	subtree. So a Cost Center restriction is honoured only for a P&L account
	queried with a permitted cost_center whose subtree is entirely permitted;
	a restriction on any other dimension can't be honoured at all."""
	restrictions = gl_dimension_restrictions()
	if not restrictions:
		return
	unsupported = sorted(d for d in restrictions if d != "Cost Center")
	if unsupported:
		raise PermissionDeniedError(
			f"balances can't be returned: your access is restricted by {', '.join(unsupported)} "
			"User Permission, and a balance sums ledger entries across every " + ", ".join(unsupported)
		)
	allowed = restrictions["Cost Center"]
	if not cost_center or cost_center not in allowed:
		raise PermissionDeniedError(
			"balances need a cost_center: your access is restricted by Cost Center User Permission, "
			"so pass one of your permitted cost centers" + (f" (not {cost_center!r})" if cost_center else "")
		)
	if (
		frappe.db.get_value("Cost Center", cost_center, "is_group")
		and not set(frappe.db.get_descendants("Cost Center", cost_center)) <= allowed
	):
		raise PermissionDeniedError(
			f"cost_center {cost_center!r} is a group that includes cost centers outside your "
			"Cost Center User Permission; pass a cost center whose whole subtree you can access"
		)
	if not account or frappe.db.get_value("Account", account, "report_type") != "Profit and Loss":
		raise PermissionDeniedError(
			"a cost_center narrows only a Profit and Loss account balance; with a Cost Center User "
			"Permission, query a Profit and Loss account"
		)


def assert_warehouse_named_if_restricted(warehouse: str | None) -> None:
	"""Without a warehouse, ERPNext's valuation rate comes from the item's
	default warehouse or is averaged across every warehouse, so a caller with
	Warehouse User Permissions must name a warehouse (checked separately by
	``assert_warehouse_readable``)."""
	if warehouse:
		return
	perms = get_user_permissions(frappe.session.user) or {}
	# A permission applicable only to some other DocType doesn't scope warehouses.
	if any(p.get("applicable_for") in (None, "", "Warehouse", "Bin") for p in perms.get("Warehouse") or []):
		raise PermissionDeniedError(
			"warehouse is required: your access is restricted by Warehouse User Permission, "
			"so a rate across all warehouses can't be returned. Pass one of your permitted warehouses"
		)


@request_cache
def _gl_entry_match_filters(user: str, company: str) -> list[dict[str, list[str]]] | None:
	"""Cache filters or a refusal for the user and company across account checks."""
	perms = permissions.get_role_permissions("GL Entry", user=user)
	if not perms.get("read"):
		return _log_bank_scope_refusal("role_read")
	if {"read", "report", "select"}.intersection(perms.get("if_owner", {})):
		return _log_bank_scope_refusal("if_owner")
	for hook_name in ("permission_query_conditions", "has_permission"):
		hooks = effective_hooks(hook_name, user) or {}
		if hooks.get("GL Entry") or hooks.get("*"):
			return _log_bank_scope_refusal(hook_name)
	scripts = server_script_utils.get_server_script_map()
	if scripts.get("permission_query", {}).get("GL Entry"):
		return _log_bank_scope_refusal("permission_query_server_script")

	try:
		match_filters = reportview.build_match_conditions("GL Entry", user, as_condition=False)
	except frappe.PermissionError:
		return _log_bank_scope_refusal("match_permission_error")
	if any(options.keys() - {"Company", "Account"} for options in match_filters):
		return _log_bank_scope_refusal("unsupported_match_option")
	return match_filters


def _unfiltered_scope_links() -> set[str]:
	"""Return the targets of extra Company or Account Links subject to User Permissions."""
	return {
		df.options
		for df in frappe.get_meta("GL Entry").get_link_fields()
		if df.options in _BANK_SQL_FILTERED
		and df.fieldname != _BANK_SQL_FILTERED[df.options]
		and not df.ignore_user_permissions
	}


def _log_bank_scope_refusal(reason: str) -> None:
	with suppress(Exception):
		frappe.logger("payment_calendar").debug("bank_scope_refused doctype=GL Entry reason=%s", reason)
