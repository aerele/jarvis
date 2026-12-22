"""Change sources of the open-item index delta (design 4.2; plan T8, BN-10; R0a S3 map).

Read only. Every read is company-filtered (B9) and returns a `ChangePage`: the rows, the voucher keys they name,
and the position to continue from. The caller (the delta) owns the watermarks, the seen-set and the commit.

Sources, by the design's numbers:
1. `read_ple`: Payment Ledger Entry rows by the change column. Never filters `delinked`: a cancel adds reversal rows.
2. `read_unreconcile`: Unreconcile Payment, docstatus 1, by `modified`.
3. `cancelled_parties`: parties of the cancelled vouchers that source 1 found (an immediate party reconcile).
6. `read_ral`: Repost Accounting Ledger, docstatus 1, by `modified` on both majors (a draft submitted later keeps
   its old `creation`). A hint only (S-3e): the reconcile catches a repost that leaves no ledger row.
Invoice watermark: `read_invoice_ple`, source 1 limited to the invoice voucher types.

Change column (4.2): the DocType `sort_field` of Payment Ledger Entry, which is `modified` on Frappe 15 and
`creation` on 16. It must lead a single-column index, or the sources refuse (`SourceContractUnavailable`): a read
without the index would scan the whole table.

Keyset (R0a finding 1): only `c > a OR (c = a AND name > b)`. The row-value form `(c, name) > (a, b)` makes the
planner read the whole company and sort it. The run applies the overlap once (`run_from`); a slice that reaches
`limit` rows has more, and the next one starts after its last row.

Watermark: `next_watermark` = min(largest change value read, the Frappe clock). An empty read takes the site's
largest change value (one index-only MAX, any company) so a quiet company does not rescan other companies' rows.
The clock is `now_datetime()` (System Settings timezone), never the DB `NOW()`.
"""

from dataclasses import dataclass, field
from datetime import datetime

import frappe
from frappe.utils import now_datetime

from jarvis.payment_calendar.open_index import ledger_reads
from jarvis.payment_calendar.open_index.constants import INVOICE_DOCTYPE, OVERLAP, PS_PARENT_CHUNK

PLE = "Payment Ledger Entry"
UNRECONCILE = "Unreconcile Payment"
RAL = "Repost Accounting Ledger"
SOURCES = ("ple", "invoice", "unreconcile", "ral")
PAGE_LIMIT = 5_000
INVOICE_TYPES = tuple(INVOICE_DOCTYPE.values())
_CHANGE_COLUMNS = ("creation", "modified")
# Small tables with no `modified` index on v16: a scan is accepted (R0a map, section 3).
# source -> (table, child table, own voucher columns, child type field, child name field)
_SMALL = {
	"unreconcile": (
		UNRECONCILE,
		"Unreconcile Payment Entries",
		", voucher_type, voucher_no",
		"reference_doctype",
		"reference_name",
	),
	"ral": (RAL, "Repost Accounting Ledger Items", "", "voucher_type", "voucher_no"),
}
_PLE_COLUMNS = (
	"name, voucher_type, voucher_no, against_voucher_type, against_voucher_no, party_type, party, delinked"
)
_COLUMN_OK: dict[
	tuple[str, str], str
] = {}  # (site, column) -> name of its leading index; a miss is checked again


class SourceContractUnavailable(Exception):
	"""The change column of Payment Ledger Entry has no leading index (or is not a timestamp column)."""

	code = "source_contract_unavailable"


@dataclass
class ChangePage:
	"""One read. `rows`: dicts with `name` and `change` (the change value). `keys`: (voucher_type, voucher_no)
	of every voucher the rows name. `last` = (change, name) of the last row: the keyset to continue from.
	`more`: the page is full, read again after `last`."""

	rows: list = field(default_factory=list)
	keys: set = field(default_factory=set)
	last: tuple | None = None
	max_change: datetime | None = None
	more: bool = False


def change_column(doctype: str) -> str:
	"""The column that says "this row changed" for `doctype`.

	Payment Ledger Entry: its `sort_field` (v15 `modified`, v16 `creation`), checked against the indexes.
	The two small tables of sources 2 and 6: `modified`.
	"""
	if doctype != PLE:
		return "modified"
	column = frappe.get_meta(PLE).sort_field
	if column not in _CHANGE_COLUMNS:
		raise SourceContractUnavailable(f"{PLE} sort field is {column!r}: not a timestamp column")
	cache_key = (frappe.local.site, column)
	if cache_key not in _COLUMN_OK:
		index = frappe.db.get_column_index(f"tab{PLE}", column)
		if not index:
			raise SourceContractUnavailable(f"{PLE} has no index that leads with {column}")
		_COLUMN_OK[cache_key] = index.Key_name
	return column


def _change_index_hint(column: str) -> str:
	"""`FORCE INDEX` of the index that leads with the change column (PERF-m5).

	`change_column` has just proved the index exists, so the hint cannot name a missing one. Without it the
	planner may pick the `company` index and sort a company's whole history for each page; the change index
	reads only rows since `run_from`, already in the keyset order (the index ends with the primary key `name`).
	"""
	index = _COLUMN_OK[(frappe.local.site, column)]
	return f" FORCE INDEX (`{index}`) "


def run_from(wm: datetime) -> datetime:
	"""The first change value a run reads: the watermark less the overlap (applied once per run)."""
	return wm - OVERLAP


def read_ple(
	company: str, run_from: datetime, *, after: tuple | None = None, limit: int = PAGE_LIMIT
) -> ChangePage:
	"""Source 1: ledger rows of `company` with change value >= `run_from`, after the keyset `after` = (change, name)."""
	return _read_ledger(company, run_from, after, limit, types=None)


def read_invoice_ple(
	company: str, run_from: datetime, *, after: tuple | None = None, limit: int = PAGE_LIMIT
) -> ChangePage:
	"""The invoice watermark read: source 1 limited to rows written by a Sales or Purchase Invoice.

	On v16 `creation` of a ledger row is the SUBMIT time, so an invoice drafted long ago is still seen.
	"""
	return _read_ledger(company, run_from, after, limit, types=INVOICE_TYPES)


def read_unreconcile(company: str, run_from: datetime) -> ChangePage:
	"""Source 2: submitted Unreconcile Payments changed since `run_from` -> the payment and every allocation."""
	return _read_small("unreconcile", company, run_from)


def read_ral(company: str, run_from: datetime) -> ChangePage:
	"""Source 6 (a hint, S-3e): submitted Repost Accounting Ledgers changed since `run_from` -> their vouchers."""
	return _read_small("ral", company, run_from)


def party_sort_key(party) -> tuple:
	"""The order of (party_type, party) pairs, one for the replay and the flip: a NULL part sorts as ''."""
	return tuple(str(part or "") for part in party)


def cancelled_parties(company: str, rows, already=frozenset()) -> set[tuple[str, str]]:
	"""Source 3: (party_type, party) of the cancelled vouchers named by source-1 `rows`, minus `already`.

	A voucher is cancelled when its header has docstatus 2. `already` holds the parties of earlier slices of the
	run: a party is reconciled once per run. A voucher type that is not a submittable DocType is skipped.
	"""
	skip = set(already)
	parties_of: dict[tuple[str, str], set] = {}
	for row in rows:
		party = (row["party_type"], row["party"])
		if party[1] and party not in skip:
			for key in _row_keys(row):
				parties_of.setdefault(key, set()).add(party)
	names_of: dict[str, list[str]] = {}
	for doctype, name in parties_of:
		names_of.setdefault(doctype, []).append(name)
	found: set[tuple[str, str]] = set()
	for doctype, names in names_of.items():
		for name in _cancelled_names(company, doctype, names):
			found |= parties_of[(doctype, name)]
	return found


def site_max_change(source: str) -> datetime | None:
	"""The largest change value of the source's table, for ANY company (index-only MAX on the ledger)."""
	_check_source(source)
	if source in _SMALL:
		table = _SMALL[source][0]
		column = change_column(table)
	else:
		table, column = PLE, change_column(PLE)
	rows = _select(
		f"SELECT MAX({column}) AS value FROM `tab{table}`", {}
	)  # nosemgrep: frappe-sql-format-injection -- table and column come from constants
	return rows[0].value if rows else None


def next_watermark(max_change: datetime | None, source: str) -> datetime | None:
	"""The watermark after a read: min(largest value read, now). No row read: the site maximum, capped the same way.

	None only when there is nothing at all to measure. The caller never moves a watermark back.
	"""
	_check_source(source)
	value = max_change if max_change is not None else site_max_change(source)
	return None if value is None else min(value, now_datetime())


def count_vouchers_bounded(company: str, run_from: datetime, limit: int) -> int:
	"""How many vouchers (written or settled) the ledger rows since `run_from` name, counted up to `limit + 1`.

	Each side is read with `LIMIT limit + 1`, so a large backlog never costs more than that: the delta only needs
	to know whether the count passes the threshold.
	"""
	column = change_column(PLE)
	cap = limit + 1
	found: set[tuple[str, str]] = set()
	for type_column, no_column in (
		("voucher_type", "voucher_no"),
		("against_voucher_type", "against_voucher_no"),
	):
		rows = _select(
			f"SELECT DISTINCT {type_column} AS voucher_type, {no_column} AS voucher_no "  # nosemgrep: frappe-sql-format-injection -- column names come from the constants above
			f"FROM `tab{PLE}` WHERE company = %(company)s AND {column} >= %(run_from)s "
			f"AND IFNULL({no_column}, '') != '' AND IFNULL({type_column}, '') != '' LIMIT %(cap)s",
			{"company": company, "run_from": run_from, "cap": cap},
		)
		found.update((row.voucher_type, row.voucher_no) for row in rows)
		if len(found) >= cap:
			return cap
	return len(found)


def _read_ledger(company, run_from, after, limit, types) -> ChangePage:
	column = change_column(PLE)
	where = ["company = %(company)s", f"{column} >= %(run_from)s"]
	values = {"company": company, "run_from": run_from, "limit": limit}
	if types:
		where.append("voucher_type IN %(types)s")
		values["types"] = types
	if after is not None:
		values["after_change"], values["after_name"] = after
		where.append(
			f"({column} > %(after_change)s OR ({column} = %(after_change)s AND name > %(after_name)s))"
		)
	rows = _select(
		f"SELECT {_PLE_COLUMNS}, `{column}` AS `change` FROM `tab{PLE}`{_change_index_hint(column)}"  # nosemgrep: frappe-sql-format-injection -- column comes from change_column (whitelist), the index name from SHOW INDEX; values are bound
		f"WHERE {' AND '.join(where)} ORDER BY {column}, name LIMIT %(limit)s",
		values,
	)
	keys = {key for row in rows for key in _row_keys(row) if types is None or key[0] in types}
	page = _page(rows, keys)
	page.more = len(rows) >= limit
	return page


def _read_small(source: str, company: str, run_from: datetime) -> ChangePage:
	table, child, own_columns, type_field, no_field = _SMALL[source]
	rows = _select(
		f"SELECT name, modified AS `change`{own_columns} FROM `tab{table}` "  # nosemgrep: frappe-sql-format-injection -- table and columns come from the _SMALL constants
		"WHERE company = %(company)s AND docstatus = 1 AND modified >= %(run_from)s ORDER BY modified, name",
		{"company": company, "run_from": run_from},
	)
	keys = {(row["voucher_type"], row["voucher_no"]) for row in rows if own_columns}
	for chunk in _chunks([row["name"] for row in rows]):
		children = _select(
			f"SELECT {type_field} AS voucher_type, {no_field} AS voucher_no FROM `tab{child}` "  # nosemgrep: frappe-sql-format-injection -- table and fields come from the _SMALL constants
			"WHERE parenttype = %(parenttype)s AND parent IN %(parents)s",
			{"parenttype": table, "parents": chunk},
		)
		keys.update((row.voucher_type, row.voucher_no) for row in children if row.voucher_no)
	return _page(rows, keys)


def _page(rows, keys) -> ChangePage:
	page = ChangePage(rows=rows, keys=set(keys))
	if rows:
		page.last = (rows[-1]["change"], rows[-1]["name"])
		page.max_change = page.last[0]
	return page


def _row_keys(row) -> list[tuple[str, str]]:
	"""The voucher a ledger row belongs to, and the voucher it settles (when it names one)."""
	keys = [(row["voucher_type"], row["voucher_no"])]
	if target := ledger_reads.against_target(row["against_voucher_type"], row["against_voucher_no"]):
		keys.append(target)
	return keys


def _cancelled_names(company: str, doctype: str, names: list[str]) -> list[str]:
	meta = _submittable_meta(doctype)
	if meta is None:
		return []
	scope = " AND company = %(company)s" if meta.has_field("company") else ""
	found = []
	for chunk in _chunks(names):
		rows = _select(
			f"SELECT name FROM `tab{doctype}` WHERE name IN %(names)s AND docstatus = 2{scope}",  # nosemgrep: frappe-sql-format-injection -- doctype was checked against the DocType table
			{"names": chunk, "company": company},
		)
		found.extend(row.name for row in rows)
	return found


def _submittable_meta(doctype: str):
	if not doctype or not frappe.db.exists("DocType", doctype):
		return None
	meta = frappe.get_meta(doctype)
	return meta if meta.is_submittable and not meta.istable and not meta.issingle else None


def _check_source(source: str) -> None:
	if source not in SOURCES:
		raise ValueError(f"unknown change source: {source!r}")


def _chunks(items):
	distinct = tuple(dict.fromkeys(items))
	for start in range(0, len(distinct), PS_PARENT_CHUNK):
		yield distinct[start : start + PS_PARENT_CHUNK]


def _select(sql: str, values: dict) -> list:
	return frappe.db.sql(
		sql, values, as_dict=True
	)  # nosemgrep: frappe-sql-format-injection -- callers bind every value
