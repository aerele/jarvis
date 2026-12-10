"""Reuse the report and ledger gates without granting another reader's access."""

import frappe
from frappe.core.doctype.user_permission.user_permission import get_user_permissions
from frappe.permissions import get_role_permissions

from jarvis.exceptions import PermissionDeniedError
from jarvis.payment_calendar import batch_permission
from jarvis.permission_hooks import effective_hooks
from jarvis.tools._company_scope import assert_company_permitted
from jarvis.tools._ledger_access import _can_run_report, gl_dimension_doctypes
from jarvis.tools._report_scope import _assert_company_readable

REPORTS = {"Payable": "Accounts Payable", "Receivable": "Accounts Receivable"}


def row_filter_columns(columns):
	"""Columns for Frappe's per-row report filter, without the Link-to-DocType ones.

	ERPNext (15.124.2 and later) types the AP/AR party_type and voucher_type columns as
	Link to "DocType" (they were Data). get_filtered_data then asks for a read match
	condition on DocType itself and raises "No permission to read DocType" for any user
	who is not a System Manager. A DocType name carries no row-level scope; the real
	party and voucher visibility is applied by visible_names, so these columns are
	filtered as the Data columns they used to be."""
	return [
		{**col, "fieldtype": "Data", "options": None}
		if col.get("fieldtype") == "Link" and col.get("options") == "DocType"
		else col
		for col in columns
	]


def report_filter_columns(columns):
	"""The columns for `get_filtered_data` and the eligibility link checks: `row_filter_columns` on Frappe 15,
	unchanged on any other major (Frappe 16 does not throw on a Link-to-DocType column)."""
	return row_filter_columns(columns) if frappe.__version__.split(".")[0] == "15" else columns


def require_company(company: str) -> dict:
	if not isinstance(company, str) or not company:
		raise frappe.ValidationError("Choose a company.")
	try:
		_assert_company_readable(company, supplied=True)
	except PermissionDeniedError as exc:
		raise frappe.PermissionError("Company access is required.") from exc
	values = frappe.db.get_value(
		"Company", company, ["default_currency", "default_finance_book"], as_dict=True
	)
	if not values:
		raise frappe.DoesNotExistError("Company unavailable.")
	return values


def is_standard_accounts_report(report) -> bool:
	"""True only for the shipped Accounts script report, not a custom or relocated one."""
	return (
		report.report_type == "Script Report" and report.is_standard == "Yes" and report.module == "Accounts"
	)


def can_run_standard_report(report_name: str) -> bool:
	return _can_run_report(report_name) and is_standard_accounts_report(
		frappe.get_cached_doc("Report", report_name)
	)


def require_report(company: str, account_type: str):
	from frappe.desk.query_report import get_report_doc

	if account_type not in REPORTS:
		raise frappe.ValidationError("Choose payables or receivables.")
	require_company(company)
	report = get_report_doc(REPORTS[account_type])
	if not is_standard_accounts_report(report):
		raise frappe.PermissionError("The standard accounting report is unavailable.")
	return report


def incomplete_scope_reasons() -> list[str]:
	"""Do not pair a permission-limited obligation list with company-wide cash."""
	user = frappe.session.user
	relevant = {
		"Account",
		"Supplier",
		"Customer",
		"Sales Person",
		"Purchase Invoice",
		"Sales Invoice",
		"Journal Entry",
		"Payment Entry",
	}
	relevant.update(gl_dimension_doctypes())
	relevant.update(
		frappe.get_all(
			"Party Type", filters={"account_type": ["in", ["Payable", "Receivable"]]}, pluck="name"
		)
	)
	reasons = ["restricted_obligations"] if relevant.intersection(get_user_permissions(user)) else []
	for doctype in ("Purchase Invoice", "Sales Invoice", "Journal Entry", "Payment Entry"):
		if not frappe.has_permission(doctype, "read"):
			reasons.append("restricted_document_details")
		perms = get_role_permissions(frappe.get_meta(doctype), user)
		if {"read", "report"}.intersection(perms.get("if_owner", {})):
			reasons.append("owner_only_obligations")
	query_hooks = effective_hooks("permission_query_conditions", user)
	if any(
		query_hooks.get(dt)
		for dt in ("Purchase Invoice", "Sales Invoice", "Payment Ledger Entry", "GL Entry", "Account", "*")
	):
		reasons.append("custom_accounting_scope")
	return sorted(set(reasons))


def visible_names(doctype: str, names, filters: dict | None = None) -> set[str]:
	"""Use Frappe's read-or-select query gate, including custom party scopes. A missing name (None or "")
	names no document, so it is never visible."""
	names = sorted({name for name in names if name})
	allowed = set()
	try:
		for offset in range(0, len(names), 500):
			batch_permission.check_permission_stop()
			allowed.update(
				frappe.get_list(
					doctype,
					filters={**(filters or {}), "name": ["in", names[offset : offset + 500]]},
					pluck="name",
					limit_page_length=0,
				)
			)
	except (frappe.PermissionError, frappe.DoesNotExistError):
		return set()
	hooks = effective_hooks("has_permission")
	if hooks.get(doctype) or hooks.get("*"):
		ptype = "select" if frappe.only_has_select_perm(doctype) else "read"
		return batch_permission.batch_visible(doctype, allowed, ptype)
	return allowed


def _visible_names_per_doc(doctype: str, allowed: set[str], ptype: str) -> set[str]:
	"""Today's loop: Frappe's own document check for every name (the fallback and the oracle of the batch)."""
	visible = set()
	for name in allowed:
		batch_permission.check_permission_stop()
		try:
			if frappe.has_permission(doctype, ptype, doc=name):
				visible.add(name)
		except (frappe.DoesNotExistError, frappe.PermissionError):
			continue
	return visible


def require_floor_write(company: str) -> None:
	try:
		assert_company_permitted(company)
	except PermissionDeniedError as exc:
		raise frappe.PermissionError("Company access is required.") from exc
	if not {"Accounts Manager", "System Manager"}.intersection(frappe.get_roles()):
		raise frappe.PermissionError("An Accounts Manager must configure the minimum cash balance.")
	if not frappe.has_permission("Company", "write", doc=company):
		raise frappe.PermissionError("Company write permission is required.")
