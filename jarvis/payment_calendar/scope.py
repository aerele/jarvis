"""Server-owned accounting scope; request fields cannot change its as-of date."""

import json
from datetime import date

import frappe
from frappe.utils import add_days, add_months, get_first_day, get_last_day, nowdate

from jarvis.exceptions import PermissionDeniedError
from jarvis.payment_calendar.permissions import require_company
from jarvis.tools._ledger_access import assert_gl_balance_in_scope, assert_ledger_readable

PROTOCOL = 1
MAX_BANK_ACCOUNTS = 50


def validate_bank_accounts(company: str, accounts: list[str]) -> list[str]:
	"""Authorize selection without reading money; deduplicate database identities."""
	require_company(company)
	assert_ledger_readable()
	if (
		not isinstance(accounts, list)
		or not accounts
		or len(accounts) > MAX_BANK_ACCOUNTS
		or any(not isinstance(a, str) or not a for a in accounts)
	):
		raise frappe.ValidationError("Select bank or cash accounts.")
	names = []
	for name in dict.fromkeys(accounts):
		assert_gl_balance_in_scope(name, None)
		if not frappe.has_permission("Account", "read", doc=name):
			raise frappe.PermissionError("A selected account is unavailable.")
		account = frappe.db.get_value(
			"Account", name, ["name", "company", "is_group", "disabled", "account_type"], as_dict=True
		)
		if (
			not account
			or account.company != company
			or account.is_group
			or account.disabled
			or account.account_type not in ("Bank", "Cash")
		):
			raise frappe.ValidationError("Select enabled bank or cash ledger accounts from this company.")
		if account.name not in names:
			names.append(account.name)
	return names


def _account_ids(accounts):
	if isinstance(accounts, str):
		if len(accounts) > 8192:
			raise frappe.ValidationError("Select up to 50 bank or cash accounts.")
		try:
			accounts = json.loads(accounts)
		except (ValueError, TypeError) as exc:
			raise frappe.ValidationError("Select bank or cash accounts.") from exc
	if accounts is None:
		accounts = []
	if (
		not isinstance(accounts, list)
		or len(accounts) > 50
		or any(not isinstance(value, str) or not value or len(value) > 140 for value in accounts)
	):
		raise frappe.ValidationError("Select up to 50 bank or cash accounts.")
	return accounts


def normalize_scope(
	company: str, accounts: list[str] | str | None, *, month: str | None = None, check_accounts: bool = True
) -> dict:
	"""`check_accounts=False` is for a read of a stored snapshot: the fingerprint hashes the
	account rows, so a changed account still refuses, and the gate runs once where it is due."""
	if not isinstance(company, str) or not company.strip() or len(company) > 140:
		raise frappe.ValidationError("Choose a company.")
	accounts = _account_ids(accounts)
	company = company.strip()
	require_company(company)
	company = frappe.db.get_value("Company", company, "name")
	try:
		if not accounts:
			names = []
		elif check_accounts:
			names = sorted(validate_bank_accounts(company, accounts))
		else:
			names = sorted(dict.fromkeys(accounts))
	except PermissionDeniedError as exc:
		raise frappe.PermissionError("Selected bank balances are outside your permitted scope.") from exc
	anchor = nowdate()
	first = str(get_first_day(add_months(anchor, -12)))
	last = str(get_last_day(add_months(anchor, 11)))
	window_start, window_end = first, add_days(last, 30)
	if month is not None:
		try:
			if not isinstance(month, str) or len(month) != 7:
				raise ValueError
			requested = date.fromisoformat(month + "-01")
			if requested.isoformat()[:7] != month or not first[:7] <= month <= last[:7]:
				raise ValueError
		except (TypeError, ValueError) as exc:
			raise frappe.ValidationError("Choose a month within the calendar range.") from exc
		window_start, window_end = month + "-01", str(get_last_day(requested))
	return {
		**({"month": month} if month is not None else {}),
		"protocol": PROTOCOL,
		"actor": frappe.session.user,
		"company": company,
		"accounts": names,
		"anchor": anchor,
		"selectable_start": first,
		"selectable_end": last,
		"window_start": window_start,
		"window_end": window_end,
	}
