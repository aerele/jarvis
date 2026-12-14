"""Check whether to show the Payment Calendar entry points to the current user.

The API applies its own permission gate. Import the calendar modules during the check
so failures can be reported without breaking boot.
"""

import frappe

from jarvis.payment_calendar.open_index.constants import SIDES

REPORT_KIND = "payment_calendar_visibility"

# A pass applies to one site and version pair. Retry failures on the next check so a site
# can recover after a migration or a transient error.
_contract_memo: set[tuple[str, str, str]] = set()


def reset_contract_cache() -> None:
	"""Forget the remembered contract result. For tests only."""
	_contract_memo.clear()


def _report_failure(call_site: str, title: str, message: str) -> None:
	"""Report a message that contains no company or party names."""
	try:
		from jarvis.holiday_touch import report

		report.report(
			kind=f"{REPORT_KIND}:{call_site}",
			title=title,
			message=message,
		)
	except Exception:
		pass


def _source_contract_ok() -> bool:
	"""True when the site can read changes by the indexed Payment Ledger Entry column."""
	try:
		import erpnext

		key = (frappe.local.site, frappe.__version__, erpnext.__version__)
		if key in _contract_memo:
			return True
		from jarvis.payment_calendar.open_index import change_sources

		try:
			change_sources.change_column("Payment Ledger Entry")
		except change_sources.SourceContractUnavailable as exc:
			failure = f"{type(exc).__name__}: {exc}"
		else:
			_contract_memo.add(key)
			return True
	except Exception as exc:
		failure = type(exc).__name__
	_report_failure("contract", "Payment Calendar hidden: ledger change probe failed", failure)
	return False


def _side_available(side: str) -> bool:
	try:
		from jarvis.payment_calendar import pcal_gate

		return pcal_gate.side_open_for_role(side)
	except Exception as exc:
		failure = type(exc).__name__
	_report_failure(
		"check", "Payment Calendar visibility: report check failed", f"Accounts {side}: {failure}"
	)
	return False


def _ledger_scope_blocks_boot(user: str) -> bool:
	from jarvis.payment_calendar import pcal_gate

	cache = getattr(frappe.local, "pcal_boot_ledger_scope", None)
	if cache is None:
		cache = frappe.local.pcal_boot_ledger_scope = {}
	if user not in cache:
		# Keep a failed lookup closed for the rest of the request.
		cache[user] = True
		cache[user] = pcal_gate.ledger_scoped(None, user)
	return cache[user]


def can_view_payment_calendar() -> bool:
	"""True when the ledger probe and scope checks pass, a side is open and a Company is visible."""
	saved = list(frappe.local.message_log)
	try:
		from jarvis.chat.agent_installability import installed_apps

		if "erpnext" not in installed_apps():
			return False
		if not _source_contract_ok():
			return False
		# Keep Payable first so a failed Payable check is reported even when Receivable passes.
		if not any(_side_available(side) for side in reversed(SIDES)):
			return False
		if _ledger_scope_blocks_boot(frappe.session.user):
			return False
		try:
			return bool(frappe.get_list("Company", pluck="name", limit=1))
		except frappe.PermissionError:
			return False
	except Exception as exc:
		failure = type(exc).__name__
	finally:
		frappe.local.message_log = saved
	_report_failure("check", "Payment Calendar hidden: visibility check failed", failure)
	return False
