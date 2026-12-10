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

from contextlib import suppress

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
	in_account_currency, currency, currency_note}``.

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
	with no ``company``). ``currency_note`` is a short plain-text reason when the
	currency may not describe the whole balance, or when it is unknown; otherwise null.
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

	facts = _account_facts(account)
	currency = _balance_currency(account, party_type, party, company, in_account_currency, facts)
	note = _currency_note(account, party_type, party, company, in_account_currency, facts, currency)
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
		"currency": currency,
		"currency_note": note,
	}


def _account_facts(account: str | None) -> dict:
	"""The Account fields the currency helpers need, read in one query."""
	if not account:
		return {}
	return (
		frappe.db.get_value("Account", account, ["is_group", "account_currency", "company"], as_dict=True)
		or {}
	)


_PARTY_NO_COMPANY_NOTE = (
	"party balance has no company, so it may add several currencies together; "
	"give a company to get a single-currency figure"
)
_GROUP_FOREIGN_NOTE = (
	"group account adds its child accounts in the account currency; the currency code may not fit every child; "
	"the company-currency figure gives one consistent total, so offer it"
)
_UNKNOWN_CURRENCY_NOTE = (
	"the currency could not be determined, so treat the figure as having no stated currency"
)


def _company_currency(company: str | None, facts: dict) -> str | None:
	"""The default currency of ``company``, else of the account's own company."""
	company = company or facts.get("company")
	return (frappe.db.get_value("Company", company, "default_currency") if company else None) or None


def _currency_note(
	account: str | None,
	party_type: str | None,
	party: str | None,
	company: str | None,
	in_account_currency: bool,
	facts: dict,
	currency: str | None,
) -> str | None:
	"""Why ``balance`` may mix currencies, or why its currency is unknown; None otherwise.
	A party balance without a company sums every company's GL Entries, so one currency
	code cannot describe it. A group account in a foreign currency sums its child
	accounts' own-currency columns, and those children may be in other currencies."""
	if not account and party_type and party and not company:
		return _PARTY_NO_COMPANY_NOTE
	if account and in_account_currency and facts.get("is_group"):
		# ERPNext keeps the account basis unless the group's own currency is the company's;
		# a blank currency is never equal to it, so it gets the note too.
		account_currency = facts.get("account_currency")
		if not account_currency:
			return _GROUP_FOREIGN_NOTE
		# the account's own company, the one ERPNext compares with; not the balance's company
		company_currency = _company_currency(None, facts)
		if company_currency and account_currency != company_currency:
			return _GROUP_FOREIGN_NOTE
	if currency is None:
		return _UNKNOWN_CURRENCY_NOTE
	return None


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
	facts: dict,
) -> str | None:
	"""The currency code ``balance`` is in, or None when it cannot be told.

	Company basis: the default currency of ``company``, else of the account's company.
	Account basis: the account's currency; in party mode, the party's account currency
	for ``company`` (ERPNext's own lookup), which needs a company.
	"""
	if not in_account_currency:
		return _company_currency(company, facts)
	if account:
		return facts.get("account_currency") or _company_currency(None, facts)
	if not company:
		return None
	from erpnext.accounts.party import get_party_account_currency

	try:
		return get_party_account_currency(party_type, party, company) or None
	except Exception as err:
		# Best effort: a failed lookup must not hide the degraded result.
		_log_currency_lookup_failure(party_type, party, company, err)
		return None


def _log_currency_lookup_failure(
	party_type: str | None,
	party: str | None,
	company: str | None,
	err: Exception,
) -> None:
	"""Record a failed party-currency lookup: an Error Log row, else a log line. A failed write is logged, not raised."""
	traceback_text = ""
	with suppress(Exception):
		traceback_text = frappe.get_traceback()
	try:
		frappe.log_error(
			title="jarvis.get_balance_on.currency_lookup",
			message=f"party_type={party_type} party={party} company={company}\n{traceback_text}",
		)
	except Exception:
		with suppress(Exception):
			frappe.logger("jarvis").exception(
				"jarvis.get_balance_on: the currency_lookup Error Log row was not written; "
				"party_type=%r party=%r company=%r; lookup error=%r\n%s",
				party_type,
				party,
				company,
				err,
				traceback_text,
			)
