"""Reuse the report and ledger gates without granting another reader's access."""

import frappe

from jarvis.exceptions import PermissionDeniedError
from jarvis.payment_calendar import batch_permission
from jarvis.permission_hooks import effective_hooks
from jarvis.tools._ledger_access import _can_run_report
from jarvis.tools._report_scope import _assert_company_readable

REPORTS = {"Payable": "Accounts Payable", "Receivable": "Accounts Receivable"}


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
