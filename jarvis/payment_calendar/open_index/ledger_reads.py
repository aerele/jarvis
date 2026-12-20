"""Read-only ledger reads of the open-item index (design S-2, S-7, G-7, E-d; plan T17, B9, A10).

Every read:
- filters `company` (B9), through the parent for Payment Schedule;
- takes a key list and cuts it into chunks of `PS_PARENT_CHUNK`, so each statement stays on an ERPNext index;
- reads money as text (`CAST(... AS CHAR)`) and returns `Decimal` (G-7);
- never uses `get_list` or `has_permission` (S-7), never filters finance book (rev 6.14 R16), never writes.

Amount reads skip `delinked = 1` rows (E-d). Only `ple_keys_any_state` sees them, and it returns keys, never amounts.
"""

from decimal import Decimal

import frappe
from frappe.query_builder.functions import IfNull
from pypika.terms import Not

from jarvis.payment_calendar.open_index import metrics
from jarvis.payment_calendar.open_index.constants import INVOICE_DOCTYPE, PS_PARENT_CHUNK

# doctype -> (party field, party type, ledger account field, internal-party flag)
_INVOICE_FIELDS = {
	"Sales Invoice": ("customer", "Customer", "debit_to", "is_internal_customer"),
	"Purchase Invoice": ("supplier", "Supplier", "credit_to", "is_internal_supplier"),
}
_HEADER_PLAIN = (
	"name, company, posting_date, due_date, is_return, return_against, is_opening, "
	"update_outstanding_for_self, party_account_currency, currency, represents_company"
)
_HEADER_MONEY = (
	"conversion_rate",
	"total_advance",
	"base_write_off_amount",
	"base_net_total",
	"base_total_taxes_and_charges",
	"base_grand_total",
	"base_rounding_adjustment",
	"base_rounded_total",
	"grand_total",
	"rounding_adjustment",
	"rounded_total",
	"outstanding_amount",
)
_SCHEDULE_MONEY = (
	"invoice_portion",
	"payment_amount",
	"base_payment_amount",
	"paid_amount",
	"base_paid_amount",
	"discounted_amount",
)
# ERPNext's own PLE indexes (payment_ledger_entry.py on_doctype_update). The hint stops the planner from
# taking the low-selectivity `company` index on a one-company site.
_AGAINST_INDEX = "against_voucher_no_against_voucher_type_index"
_VOUCHER_INDEX = "voucher_no_voucher_type_index"
_PARTY_INDEX = "party"
_RETURN_INDEX = "return_against"
_KEY_COLUMNS = {
	"voucher": ("voucher_type", "voucher_no", _VOUCHER_INDEX),
	"against": ("against_voucher_type", "against_voucher_no", _AGAINST_INDEX),
}
_INDEX_PRESENT: dict[tuple[str, str, str], bool] = {}
_PLE_MONEY = ("amount", "amount_in_account_currency")
BALANCE_PAGE = 20_000  # groups per page of `party_balance_pages`
_PROBE_BATCH = 100  # probes per statement
_PLE_COLUMNS = (
	"name, voucher_type, voucher_no, against_voucher_type, against_voucher_no, account, account_type, "
	"party_type, party, posting_date, due_date, account_currency, "
	"CAST(amount AS CHAR) AS amount, CAST(amount_in_account_currency AS CHAR) AS amount_in_account_currency"
)
# The AR report's party_type <> 'Employee' also drops NULL and keeps an empty string.
REPORT_LINES = "NOT (IFNULL(account_type, '') = 'Receivable' AND IFNULL(party_type, 'Employee') = 'Employee')"


def against_target(against_type, against_no) -> tuple[str, str] | None:
	"""The voucher a ledger row settles, or None: a row needs BOTH an against type and an against no.

	NULL, '' and a blank (MariaDB PAD SPACE) are empty, as the selector counts them. A row with no target counts
	on the voucher that wrote it. Every reader of a row's target takes it from here, so the keys they build can be
	sorted and compared (a `(None, no)` key makes `sorted` raise `TypeError`).
	"""
	if (against_type or "").rstrip(" ") and (against_no or "").rstrip(" "):
		return against_type, against_no
	return None


def ple_for_invoices(company: str, side: str, names: list[str]) -> dict[str, list]:
	"""Active ledger rows against the invoices `names` of `side`, by `against_voucher_no` (own, payment, return rows)."""
	doctype = _invoice_doctype_of_side(side)
	grouped: dict[str, list] = {}
	for chunk in _chunks(names):
		rows = _select(
			f"SELECT {_PLE_COLUMNS} FROM `tabPayment Ledger Entry`{_hint(_AGAINST_INDEX, company)}"  # nosemgrep: frappe-sql-format-injection -- constant column list and index name
			"WHERE company = %(company)s AND delinked = 0 "
			"AND against_voucher_no IN %(names)s AND against_voucher_type = %(doctype)s "
			f"AND {REPORT_LINES}",
			{"company": company, "names": chunk, "doctype": doctype},
		)
		for row in rows:
			grouped.setdefault(row.against_voucher_no, []).append(_decimals(row, _PLE_MONEY))
	return grouped


def ple_for_vouchers(
	company: str, keys: list[tuple[str, str]], *, by: str = "voucher"
) -> dict[tuple[str, str], list]:
	"""Active ledger rows of the vouchers `keys` ((voucher_type, voucher_no)).

	`by="voucher"`: rows written BY the voucher. `by="against"`: rows that settle it
	(`against_voucher_*` = the key), as the report groups them: a Journal Entry row against a Payment Entry.
	"""
	if by not in _KEY_COLUMNS:
		raise ValueError(f"unknown mode: {by!r}")
	type_column, no_column, index = _KEY_COLUMNS[by]
	wanted = set(keys)
	grouped: dict[tuple[str, str], list] = {}
	for chunk in _chunks(list(wanted)):
		rows = _select(
			f"SELECT {_PLE_COLUMNS} FROM `tabPayment Ledger Entry`{_hint(index, company)}"  # nosemgrep: frappe-sql-format-injection -- constant column list; columns and index come from _KEY_COLUMNS
			f"WHERE company = %(company)s AND delinked = 0 AND {no_column} IN %(nos)s AND {type_column} IN %(types)s "
			f"AND {REPORT_LINES}",
			{"company": company, "nos": _column(chunk, 1), "types": _column(chunk, 0)},
		)
		for row in rows:
			key = (row[type_column], row[no_column])
			if key in wanted:  # drops the cross product of the two IN lists
				grouped.setdefault(key, []).append(_decimals(row, _PLE_MONEY))
	return grouped


def ple_keys_any_state(company: str, keys: list[tuple[str, str]]) -> set[tuple[str, str, str, str]]:
	"""(voucher_type, voucher_no, against_voucher_type, against_voucher_no) of rows of ANY `delinked` value.

	Keys only, never amounts (A10): an unreconciled payment still points at its old invoice.
	"""
	wanted = set(keys)
	found = set()
	for chunk in _chunks(list(wanted)):
		rows = _select(
			"SELECT DISTINCT voucher_type, voucher_no, against_voucher_type, against_voucher_no "
			f"FROM `tabPayment Ledger Entry`{_hint(_VOUCHER_INDEX, company)}"  # nosemgrep: frappe-sql-format-injection -- constant index name
			"WHERE company = %(company)s AND voucher_no IN %(nos)s AND voucher_type IN %(types)s "
			f"AND {REPORT_LINES}",
			{"company": company, "nos": _column(chunk, 1), "types": _column(chunk, 0)},
		)
		for row in rows:
			if (row.voucher_type, row.voucher_no) in wanted:
				found.add(
					(row.voucher_type, row.voucher_no, row.against_voucher_type, row.against_voucher_no)
				)
	return found


def invoice_headers(company: str, doctype: str, names: list[str]) -> dict[str, frappe._dict]:
	"""Submitted invoices of `company` by primary key, with the fields the open amounts need."""
	party_field, party_type, account_field, internal_field = _invoice_fields(doctype)
	on_hold = "on_hold" if doctype == "Purchase Invoice" else "0 AS on_hold"
	money = ", ".join(f"CAST({field} AS CHAR) AS {field}" for field in _HEADER_MONEY)
	headers = {}
	for chunk in _chunks(names):
		rows = _select(
			f"SELECT {_HEADER_PLAIN}, {party_field} AS party, {account_field} AS account, "  # nosemgrep: frappe-sql-format-injection -- table and columns come from the _INVOICE_FIELDS whitelist; values are bound
			f"IFNULL({internal_field}, 0) AS is_internal, {on_hold}, {money} "
			f"FROM `tab{doctype}` WHERE name IN %(names)s AND company = %(company)s AND docstatus = 1",
			{"names": chunk, "company": company},
		)
		for row in rows:
			row.party_type = party_type
			headers[row.name] = _decimals(row, _HEADER_MONEY)
	return headers


def schedules(company: str, doctype: str, names: list[str]) -> dict[str, list]:
	"""Payment Schedule rows per invoice, in the report's order (paid desc, due date, idx).

	The company filter goes through the parent invoice. Returns have no terms, as in the report.
	"""
	_invoice_fields(doctype)
	money = ", ".join(f"CAST(ps.{field} AS CHAR) AS {field}" for field in _SCHEDULE_MONEY)
	grouped: dict[str, list] = {}
	for chunk in _chunks(names):
		rows = _select(
			f"SELECT ps.parent, ps.idx, ps.due_date, ps.payment_term, {money} "  # nosemgrep: frappe-sql-format-injection -- table comes from the _INVOICE_FIELDS whitelist; values are bound
			f"FROM `tabPayment Schedule` ps JOIN `tab{doctype}` inv ON inv.name = ps.parent "
			"WHERE ps.parenttype = %(doctype)s AND ps.parent IN %(names)s "
			"AND inv.company = %(company)s AND inv.docstatus = 1 AND inv.is_return = 0 "
			"ORDER BY ps.parent, ps.paid_amount DESC, ps.due_date, ps.idx",
			{"doctype": doctype, "names": chunk, "company": company},
		)
		for row in rows:
			grouped.setdefault(row.parent, []).append(_decimals(row, _SCHEDULE_MONEY))
	return grouped


def returns_against(company: str, doctype: str, names: list[str], *, by: str = "return") -> dict[str, str]:
	"""{credit note: original invoice} for submitted returns, as the report folds them.

	`by="return"` (default): `names` are credit notes (primary key). `by="original"`: `names` are the original
	invoices, and the read goes through the `return_against` index (forced: the planner scans the table).
	A return that settles itself (`update_outstanding_for_self = 1`) is never folded onto the original.
	"""
	_invoice_fields(doctype)
	if by not in ("return", "original"):
		raise ValueError(f"unknown mode: {by!r}")
	column = "name" if by == "return" else "return_against"
	folded = {}
	for chunk in _chunks(names):
		hint = _hint(_RETURN_INDEX, company, doctype) if by == "original" else " "
		rows = _select(
			f"SELECT name, return_against FROM `tab{doctype}`{hint}"  # nosemgrep: frappe-sql-format-injection -- table comes from the _INVOICE_FIELDS whitelist, column from two constants; values are bound
			f"WHERE {column} IN %(names)s AND company = %(company)s AND docstatus = 1 AND is_return = 1 "
			"AND update_outstanding_for_self = 0 AND IFNULL(return_against, '') != ''",
			{"names": chunk, "company": company},
		)
		folded.update({row.name: row.return_against for row in rows})
	return folded


def party_balances(company: str, party_keys: list[tuple[str, str]]) -> list:
	"""Active ledger sums per (account, against voucher, party), for the reconcile (S-8a).

	`party_keys` are (party_type, party). Return folding and the open test stay with the caller. A group whose
	sums are zero in BOTH currencies is dropped in the database: it is not open and a fold adds nothing to it.
	Each group also reports whether the target voucher wrote an active row against itself in that group.
	"""
	return [row for page in party_balance_pages(company, party_keys) for row in page]


def party_balance_pages(company: str, party_keys: list[tuple[str, str]]):
	"""`party_balances` as pages of at most `BALANCE_PAGE` groups, cut between two against vouchers.

	A page never ends inside the groups of one against voucher, so a caller may fold page by page.
	"""
	wanted = set(party_keys)
	for chunk in _chunks(list(wanted)):
		for page in _balance_pages(company, chunk):
			yield [_decimals(row, _PLE_MONEY) for row in page if (row.party_type, row.party) in wanted]


def _balance_pages(company: str, chunk: tuple):
	"""Keyset by `against_voucher_no`: the last voucher of a full page is read again at the head of the next."""
	after, limit = "", BALANCE_PAGE
	while True:
		rows = _select(
			"SELECT account, account_currency, against_voucher_type, against_voucher_no, party_type, party, "
			"CAST(SUM(amount) AS CHAR) AS amount, "
			"CAST(SUM(amount_in_account_currency) AS CHAR) AS amount_in_account_currency, "
			"MAX(voucher_type = against_voucher_type AND voucher_no = against_voucher_no) AS has_own_row "
			f"FROM `tabPayment Ledger Entry`{_hint(_PARTY_INDEX, company)}"  # nosemgrep: frappe-sql-format-injection -- constant index name
			"WHERE company = %(company)s AND delinked = 0 "
			"AND party IN %(parties)s AND party_type IN %(party_types)s "
			f"AND {REPORT_LINES} AND IFNULL(against_voucher_no, '') >= %(after)s "
			"GROUP BY account, account_currency, against_voucher_type, against_voucher_no, party_type, party "
			"HAVING SUM(amount) != 0 OR SUM(amount_in_account_currency) != 0 "
			"ORDER BY IFNULL(against_voucher_no, '') LIMIT %(limit)s",
			{
				"company": company,
				"parties": _column(chunk, 1),
				"party_types": _column(chunk, 0),
				"after": after,
				"limit": limit,
			},
		)
		if len(rows) < limit:
			yield rows
			return
		last = rows[-1].against_voucher_no or ""
		complete = [row for row in rows if (row.against_voucher_no or "") != last]
		if not complete:
			limit *= 2  # one voucher fills the page: read a bigger one
			continue
		yield complete
		after = last


def ledger_pairs(company: str, pairs) -> set[tuple[str, str]]:
	"""The (party_type, party) pairs of `pairs` that have an active ledger row (one `LIMIT 1` probe each)."""
	found: set[tuple[str, str]] = set()
	for batch in _batches(sorted(set(pairs)), _PROBE_BATCH):
		probes, values = [], {"company": company}
		for number, (party_type, party) in enumerate(batch):
			values[f"type{number}"], values[f"party{number}"] = party_type, party
			probes.append(
				_probe(company, f" AND party = %(party{number})s AND party_type = %(type{number})s")
			)
		found.update((row.party_type, row.party) for row in _select(" UNION ALL ".join(probes), values))
	return found


def party_pairs_of(company: str, parties) -> set[tuple[str, str]]:
	"""The (party_type, party) pairs that have an active ledger row, for party NAMES.

	No read walks the rows of a party: a `LIMIT 1` probe per name finds one type, and a probe per same-named master
	of another party type finds the others (a customer and a supplier may share a name).
	"""
	names = list(dict.fromkeys(parties))
	found: set[tuple[str, str]] = set()
	for batch in _batches(names, _PROBE_BATCH):
		probes, values = [], {"company": company}
		for number, party in enumerate(batch):
			values[f"party{number}"] = party
			probes.append(_probe(company, f" AND party = %(party{number})s"))
		found.update((row.party_type, row.party) for row in _select(" UNION ALL ".join(probes), values))
	candidates: set[tuple[str, str]] = set()
	for party_type in _master_party_types():
		for chunk in _chunks(names):
			rows = _select(
				f"SELECT name FROM `tab{party_type}` WHERE name IN %(names)s",  # nosemgrep: frappe-sql-format-injection -- the name is a Party Type whose DocType exists; values are bound
				{"names": chunk},
			)
			candidates |= {(party_type, row.name) for row in rows}
	return found | ledger_pairs(company, candidates - found)


def party_row_counts(company: str, pairs, cap: int) -> dict[tuple[str, str], int]:
	"""{(party_type, party): active ledger rows, counted up to `cap + 1`} (a read of at most `cap + 1` index entries)."""
	counts = {}
	hint = _hint(_PARTY_INDEX, company)
	for party_type, party in sorted(set(pairs)):
		rows = _select(
			"SELECT COUNT(*) AS total FROM ("
			f"SELECT 1 FROM `tabPayment Ledger Entry`{hint}"  # nosemgrep: frappe-sql-format-injection -- constant index name
			"WHERE company = %(company)s AND delinked = 0 AND party = %(party)s AND party_type = %(type)s "
			"LIMIT %(cap)s) AS bounded",
			{"company": company, "party": party, "type": party_type, "cap": cap + 1},
		)
		counts[(party_type, party)] = int(rows[0].total)
	return counts


def journal_voucher_types(company: str, names: list[str]) -> dict[str, str]:
	"""{journal entry: its `voucher_type`} of the submitted Journal Entries of `company` (the exchange test needs it)."""
	found = {}
	for chunk in _chunks(names):
		rows = _select(
			"SELECT name, voucher_type FROM `tabJournal Entry` "
			"WHERE name IN %(names)s AND company = %(company)s AND docstatus = 1",
			{"names": chunk, "company": company},
		)
		found.update({row.name: row.voucher_type for row in rows})
	return found


def _probe(company: str, condition: str) -> str:
	"""One `LIMIT 1` probe of the party index: the first active row that matches `condition` (bound names only)."""
	return (
		"(SELECT party_type, party FROM `tabPayment Ledger Entry`"
		f"{_hint(_PARTY_INDEX, company)}WHERE company = %(company)s AND delinked = 0{condition} LIMIT 1)"  # nosemgrep: frappe-sql-format-injection -- constant index name; the condition holds bound names only
	)


def _master_party_types() -> list[str]:
	"""The Party Types that have a DocType of the same name (Customer, Supplier, Employee ...)."""
	names = [row[0] for row in frappe.db.sql("SELECT name FROM `tabParty Type`")]
	return [name for name in names if frappe.db.exists("DocType", name)]


def party_index_hint(company: str) -> str:
	"""The `FORCE INDEX` text of the PLE `party` index, for the reads that walk it (reconcile)."""
	return _hint(_PARTY_INDEX, company)


def index_hint(index: str, company: str = "") -> str:
	"""The `FORCE INDEX` text of a Payment Ledger Entry index (`company` only names the `index_missing` alert).

	For raw SQL that `frappe.qb` cannot say (a `BINARY` group). An empty `company` is the site.
	"""
	return _hint(index, company)


def index_present(index: str, company: str = "") -> bool:
	"""True when the ledger has `index`, so a `frappe.qb` read may `.force_index(index)` (same cache and alert)."""
	return _has_index(index, company, "Payment Ledger Entry")


def report_lines(table):
	"""`REPORT_LINES` as a `frappe.qb` criterion on `table` (a Payment Ledger Entry): the AR report's own filter."""
	return Not(
		(IfNull(table.account_type, "") == "Receivable")
		& (IfNull(table.party_type, "Employee") == "Employee")
	)


def _hint(index: str, company: str, doctype: str = "Payment Ledger Entry") -> str:
	"""` FORCE INDEX (x) ` when the index exists, else a space: a hint on a missing index is a SQL error."""
	return f" FORCE INDEX ({index}) " if _has_index(index, company, doctype) else " "


def _has_index(index: str, company: str, doctype: str) -> bool:
	"""True when `doctype` has `index`. The check runs once per process, site and table.

	A missing index falls back to the plain query, with a warning and an `index_missing` alert (index and doctype
	only). The caller flushes the alert after its commit.
	"""
	cache_key = (frappe.local.site, doctype, index)
	if cache_key not in _INDEX_PRESENT:
		_INDEX_PRESENT[cache_key] = bool(frappe.db.has_index(f"tab{doctype}", index))
		if not _INDEX_PRESENT[cache_key]:
			frappe.logger("payment_calendar").warning("ledger_reads: %s index %s is missing", doctype, index)
			metrics.queue_alert("index_missing", company, f"doctype={doctype} index={index}")
	return _INDEX_PRESENT[cache_key]


def _select(sql: str, values: dict) -> list:
	return frappe.db.sql(
		sql, values, as_dict=True
	)  # nosemgrep: frappe-sql-format-injection -- callers bind every value


def _chunks(items):
	"""Distinct items in tuples of at most `PS_PARENT_CHUNK`; no chunk for an empty input."""
	distinct = tuple(dict.fromkeys(items))
	for start in range(0, len(distinct), PS_PARENT_CHUNK):
		yield distinct[start : start + PS_PARENT_CHUNK]


def _batches(items: list, size: int):
	for start in range(0, len(items), size):
		yield items[start : start + size]


def _column(chunk, index):
	return tuple(dict.fromkeys(item[index] for item in chunk))


def _decimals(row, fields):
	for field in fields:
		row[field] = Decimal(row[field]) if row[field] is not None else Decimal(0)
	return row


def _invoice_doctype_of_side(side):
	if side not in INVOICE_DOCTYPE:
		raise ValueError(f"unknown side: {side!r}")
	return INVOICE_DOCTYPE[side]


def _invoice_fields(doctype):
	if doctype not in _INVOICE_FIELDS:
		raise ValueError(f"not an invoice doctype: {doctype!r}")
	return _INVOICE_FIELDS[doctype]
