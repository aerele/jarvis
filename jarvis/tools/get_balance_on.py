"""GL account balance as of a date, optionally narrowed by party /
cost-center / finance book.

Wraps ``erpnext.accounts.utils.get_balance_on``. This is the same code
path that powers ERPNext's General Ledger report, so the answer is
canonical - including handling for in-account-currency, default finance
book inclusion, and reverse-charge subtleties an LLM walking GL Entry
rows by hand will miss.

Permission gating: the underlying helper checks Account read perm
internally unless ``ignore_account_permission`` is set, which we do
NOT expose to the agent (callers can't override perm checks), and party
read in party mode. Neither is ledger access (Sales / Purchase Users read
accounts, Stock / Sales Users read customers), so this wrapper also
requires GL Entry read, or for a Customer / Supplier balance the Accounts
Receivable / Payable report (``jarvis.tools._ledger_access``). It applies
NO company-level filter of its own, so this wrapper additionally gates
``company`` by Company User Permission scope (not Company-doctype read
- see ``jarvis.tools._company_scope``) whenever ``company`` is supplied,
and - in party-only mode, where the balance is otherwise summed across
every company in the bench - requires an explicit, permission-checked
``company`` from a caller who is restricted to specific companies.

A balance also sums GL Entries across every Cost Center, Project and
accounting dimension. A caller restricted on any dimension but Cost Center is
refused, and one restricted on Cost Center must name a permitted
``cost_center`` (a group only if its whole subtree is permitted) on a Profit
and Loss account, the only case ERPNext narrows by cost center.
"""

from __future__ import annotations

import frappe

from jarvis.exceptions import InvalidArgumentError
from jarvis.tools._company_scope import assert_company_permitted
from jarvis.tools._ledger_access import assert_gl_balance_in_scope, assert_ledger_readable


def get_balance_on(
	account: str | None = None,
	date: str | None = None,
	party_type: str | None = None,
	party: str | None = None,
	company: str | None = None,
	cost_center: str | None = None,
	in_account_currency: bool = True,
) -> dict:
	"""Return the balance of an account (or of a party) as of ``date`` (defaults
	to today), as ``{balance, account, date, party_type, party, company,
	in_account_currency, currency}``.

	Either ``account`` or (``party_type`` + ``party``) must be supplied.
	Party-only queries return the party's net receivable / payable
	across all linked GL accounts.

	``in_account_currency`` (optional bool, default true) picks the basis of
	``balance``. True: the account's own currency (a USD account gives USD).
	False: the company currency (debit minus credit as booked in each GL Entry,
	so a foreign-currency account gives the amount in the company's default
	currency, converted at each entry's booking rate). The result echoes the
	basis: ``in_account_currency`` and ``currency``, the code of the currency
	``balance`` is in (null when it cannot be told, for example a party balance
	with no ``company``).
	"""
	if not account and not (party_type and party):
		raise InvalidArgumentError(
			"either account or (party_type + party) is required",
		)
	if account and not frappe.db.exists("Account", account):
		raise InvalidArgumentError(f"unknown Account: {account}")
	if company and not frappe.db.exists("Company", company):
		raise InvalidArgumentError(f"unknown Company: {company}")
	if party and party_type and not frappe.db.exists(party_type, party):
		raise InvalidArgumentError(f"unknown {party_type}: {party}")

	# Party mode may use the party's AR/AP report; an account balance needs GL Entry read.
	assert_ledger_readable(party_type if (party_type and party) else None)
	assert_gl_balance_in_scope(account, cost_center)

	if company:
		assert_company_permitted(company)
	elif party_type and party and not account:
		# Party-only mode sums the balance across every company in the
		# bench (the underlying helper applies no company filter here at
		# all). A caller restricted to specific companies via a Company
		# User Permission would otherwise get that cross-company exposure
		# blended in - require an explicit, permission-checked company
		# instead of silently aggregating across companies they can't see.
		from frappe.permissions import get_user_permissions

		if get_user_permissions(frappe.session.user).get("Company"):
			raise InvalidArgumentError(
				"company is required: your access is restricted to specific companies, so a "
				"party balance cannot be summed across every company in the bench"
			)

	in_account_currency = _bool_arg(in_account_currency, "in_account_currency")

	from erpnext.accounts.utils import get_balance_on as _gbo

	balance = _gbo(
		account=account,
		date=date,
		party_type=party_type,
		party=party,
		company=company,
		cost_center=cost_center,
		in_account_currency=in_account_currency,
	)
	return {
		"balance": float(balance or 0),
		"account": account,
		"date": date,
		"party_type": party_type,
		"party": party,
		"company": company,
		"in_account_currency": in_account_currency,
		"currency": _balance_currency(account, party_type, party, company, in_account_currency),
	}


def _bool_arg(value, name: str) -> bool:
	"""A flag as a JSON client sends it: a bool, 0 / 1, or their text. Unset (None)
	keeps the default (true). Anything else is refused, not guessed."""
	if value is None:
		return True
	if isinstance(value, bool):
		return value
	if isinstance(value, int) and value in (0, 1):
		return bool(value)
	if isinstance(value, str) and value.strip().lower() in ("0", "1", "true", "false"):
		return value.strip().lower() in ("1", "true")
	raise InvalidArgumentError(f"{name} must be true or false")


def _balance_currency(
	account: str | None,
	party_type: str | None,
	party: str | None,
	company: str | None,
	in_account_currency: bool,
) -> str | None:
	"""The currency code ``balance`` is in, or None when it cannot be told.

	Company basis: the default currency of ``company``, else of the account's company.
	Account basis: the account's currency; in party mode, the party's account currency
	for ``company`` (ERPNext's own lookup), which needs a company.
	"""
	if not in_account_currency:
		company = company or (frappe.db.get_value("Account", account, "company") if account else None)
		return (frappe.db.get_value("Company", company, "default_currency") if company else None) or None
	if account:
		return frappe.db.get_value("Account", account, "account_currency") or None
	if not company:
		return None
	from erpnext.accounts.party import get_party_account_currency

	try:
		return get_party_account_currency(party_type, party, company) or None
	except Exception:
		return None
