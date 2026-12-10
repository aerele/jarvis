"""Reads and window helpers of the full rebuild (design 4.2; plan T11, T12): no writes, no locks.

Used by `rebuild` (phases 1 and 2) and `rebuild_flip` (the window recompute of BN-31), so the two never import
each other's private names. The K-44 terms rule (BN-21) lives here once: the lag histogram and the outlier terms
read the same invoices by the same rule.

An empty side (no K-44 term) holds the window columns `EMPTY_SIDE` = (1, 0), a pair no real window has
(lmin <= lmax); see `rebuild`.
"""

import hashlib
from datetime import date

import frappe
from frappe.utils import getdate

from jarvis.payment_calendar.open_index.constants import INVOICE_DOCTYPE, SIDES, VOUCHERS_PER_TXN
from jarvis.payment_calendar.open_index.window import choose_window, is_outlier

# The window columns of a side with no K-44 term (BN-15). A real window has lmin <= lmax.
EMPTY_SIDE = (1, 0)
PAGE_SIZE = VOUCHERS_PER_TXN  # keys read per chunk
_SKIPPED_TYPES = ("Sales Invoice", "Purchase Invoice", "Sales Order", "Purchase Order")
_VOUCHER_INDEX = "voucher_no_voucher_type_index"
_INTERNAL_FLAG = {"Sales Invoice": "is_internal_customer", "Purchase Invoice": "is_internal_supplier"}

# K-44 (design 2.4): the invoice writes ledger rows. NULL-safe, the same rule as `voucher_build.writes_ledger`.
_K44 = (
	"IFNULL(IF(IFNULL(inv.rounding_adjustment, 0) != 0 AND IFNULL(inv.rounded_total, 0) != 0, "
	"inv.rounded_total, inv.grand_total), 0) != 0 "
	"AND NOT (IFNULL(inv.{flag}, 0) != 0 AND IFNULL(inv.represents_company, '') = %(company)s)"
)
# T6's term rule (BN-21): the schedule terms of an invoice, and term 0 for a return and for an invoice with no
# schedule row (on the due date; on the posting date for a return).
_ZERO_DUE = "IF(inv.is_return = 1, inv.posting_date, IFNULL(inv.due_date, inv.posting_date))"
_SCHEDULE_TERMS = (
	"SELECT {select} FROM `tab{doctype}` inv JOIN `tabPayment Schedule` ps "
	"ON ps.parent = inv.name AND ps.parenttype = %(doctype)s "
	"WHERE inv.company = %(company)s AND inv.docstatus = 1 AND inv.is_return = 0 "
	"AND ps.due_date IS NOT NULL AND {k44} AND {scope} {tail}"
)
_ZERO_TERMS = (
	"SELECT {select} FROM `tab{doctype}` inv WHERE inv.company = %(company)s AND inv.docstatus = 1 "
	"AND {k44} AND (inv.is_return = 1 OR NOT EXISTS (SELECT 1 FROM `tabPayment Schedule` ps "
	"WHERE ps.parent = inv.name AND ps.parenttype = %(doctype)s)) AND {scope} {tail}"
)


# -- reads ------------------------------------------------------------------------


def posting_range(company: str, doctype: str) -> tuple[date | None, date | None]:
	low, high = frappe.db.sql(
		f"SELECT MIN(posting_date), MAX(posting_date) FROM `tab{doctype}` "  # nosemgrep: frappe-sql-format-injection -- doctype comes from INVOICE_DOCTYPE
		"WHERE company = %s AND docstatus = 1",
		(company,),
	)[0]
	return (getdate(low), getdate(high)) if low else (None, None)


def lag_counts(company: str, doctype: str, start: date, end: date) -> dict[int, int]:
	"""{lag in days: terms} of the K-44 invoices posted in [start, end), by the term rule of T6 (BN-21)."""
	counts: dict[int, int] = {}
	scope = "inv.posting_date >= %(start)s AND inv.posting_date < %(end)s"
	for sql, select in (
		(_SCHEDULE_TERMS, "DATEDIFF(ps.due_date, inv.posting_date) AS lag, COUNT(*) AS n"),
		(_ZERO_TERMS, f"DATEDIFF({_ZERO_DUE}, inv.posting_date) AS lag, COUNT(*) AS n"),
	):
		for row in _terms(sql, doctype, select, scope, "GROUP BY lag", company, start=start, end=end):
			counts[row.lag] = counts.get(row.lag, 0) + row.n
	return counts


def outlier_rows(company: str, build_version: int, side: str, names: list, window) -> list[dict]:
	"""The Outlier Term rows of the K-44 invoices `names`: the terms whose lag is outside `window`."""
	doctype = INVOICE_DOCTYPE[side]
	lmin, lmax = window
	cols = "inv.name AS invoice, {idx} AS idx, {due} AS due_date, inv.posting_date AS posting_date"
	rows = []
	for sql, select in (
		(_SCHEDULE_TERMS, cols.format(idx="ps.idx", due="ps.due_date")),
		(_ZERO_TERMS, cols.format(idx="0", due=_ZERO_DUE)),
	):
		for term in _terms(sql, doctype, select, "inv.name IN %(names)s", "", company, names=tuple(names)):
			if is_outlier((getdate(term.due_date) - getdate(term.posting_date)).days, lmin, lmax):
				rows.append(_outlier_row(company, build_version, side, term))
	return rows


def _outlier_row(company: str, build_version: int, side: str, term) -> dict:
	# The name is the one `voucher_build` writes: a phase-2 build replaces these rows by the same names.
	key = "\0".join(str(part) for part in (company, build_version, side, term.invoice, term.idx))
	return {
		"name": hashlib.sha1(key.encode()).hexdigest(),
		"company": company,
		"build_version": build_version,
		"side": side,
		"invoice": term.invoice,
		"term_idx": term.idx,
		"due_date": term.due_date,
		"posting_date": term.posting_date,
	}


def _terms(sql: str, doctype: str, select: str, scope: str, tail: str, company: str, **values) -> list:
	query = sql.format(  # nosemgrep: frappe-sql-format-injection -- every part is a constant of this module; values are bound
		select=select,
		doctype=doctype,
		scope=scope,
		tail=tail,
		k44=_K44.format(flag=_INTERNAL_FLAG[doctype]),
	)
	return frappe.db.sql(query, {"company": company, "doctype": doctype, **values}, as_dict=True)


def invoice_page(company: str, doctype: str, after: str) -> list[str]:
	"""The next `PAGE_SIZE` submitted invoices of the company after `after`, by primary key."""
	rows = frappe.db.sql(
		f"SELECT name FROM `tab{doctype}` WHERE company = %s AND docstatus = 1 AND name > %s "  # nosemgrep: frappe-sql-format-injection -- doctype comes from INVOICE_DOCTYPE
		"ORDER BY name LIMIT %s",
		(company, after, PAGE_SIZE),
	)
	return [row[0] for row in rows]


def invoice_count(company: str) -> int:
	return sum(
		frappe.db.sql(  # nosemgrep: frappe-sql-format-injection -- INVOICE_DOCTYPE selects the table, company is bound
			f"SELECT COUNT(*) FROM `tab{doctype}` WHERE company = %s AND docstatus = 1",
			(company,),
		)[0][0]
		for doctype in INVOICE_DOCTYPE.values()
	)


def other_vouchers(company: str, after_no: str, after_type: str) -> list[tuple[str, str]]:
	"""The next `PAGE_SIZE` vouchers (not invoices or orders) with active ledger rows of their own.

	Keyset in the expanded form `a > x OR (a = x AND b > y)` on the ledger's (voucher_no, voucher_type) index.
	"""
	hint = (
		f" FORCE INDEX ({_VOUCHER_INDEX}) "
		if frappe.db.has_index("tabPayment Ledger Entry", _VOUCHER_INDEX)
		else " "
	)
	rows = frappe.db.sql(
		f"SELECT DISTINCT voucher_type, voucher_no FROM `tabPayment Ledger Entry`{hint}"  # nosemgrep: frappe-sql-format-injection -- constant index name
		"WHERE company = %(company)s AND delinked = 0 AND voucher_type NOT IN %(skipped)s "
		"AND (voucher_no > %(no)s OR (voucher_no = %(no)s AND voucher_type > %(type)s)) "
		"ORDER BY voucher_no, voucher_type LIMIT %(limit)s",
		{
			"company": company,
			"skipped": _SKIPPED_TYPES,
			"no": after_no,
			"type": after_type,
			"limit": PAGE_SIZE,
		},
	)
	return [(row[0], row[1]) for row in rows]


def side_window(counts: dict | None) -> list | None:
	"""The window of one side from its histogram {lag text: terms}; None for an empty side (BN-15)."""
	if not counts:
		return None
	return list(choose_window({int(lag): n for lag, n in counts.items()}))


def is_empty(bounds) -> bool:
	"""True for the window columns of an empty side."""
	return bounds[0] > bounds[1]


def window_fields(window: dict | None) -> dict:
	"""The building window columns of Index State. `window` maps a side to [lmin, lmax], or None for an empty
	side; `window` None resets the columns to "not set" (0, 0), as a new Index State row has them."""
	fields = {}
	for side in SIDES:
		bounds = (0, 0) if window is None else (window.get(side) or EMPTY_SIDE)
		fields[f"building_lmin_{side.lower()}"], fields[f"building_lmax_{side.lower()}"] = bounds
	return fields
