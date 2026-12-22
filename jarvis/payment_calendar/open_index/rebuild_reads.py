"""Reads and window helpers of the full rebuild (design 4.2; plan T11, T12): no writes, no locks.

Used by `rebuild` (phases 1 and 2) and `rebuild_flip` (the window recompute of BN-31), so the two never import
each other's private names. The K-44 terms rule (BN-21) is written in three forms that must stay in step:
`_K44` with `_SCHEDULE_TERMS` and `_ZERO_TERMS` (raw SQL: the lag histogram and `outlier_rows`),
`_terms_range_queries` (`frappe.qb`: the set-based phase 1b, `outlier_terms_range`) and `voucher_build.writes_ledger`
(Python). A change to the rule goes into all three; `OutlierParityCase` (set-based against per-invoice rows) and the
oracle tests fail when they differ.

An empty side (no K-44 term) holds the window columns `EMPTY_SIDE` = (1, 0), a pair no real window has
(lmin <= lmax); see `rebuild`.
"""

import hashlib
from datetime import date
from typing import NamedTuple

import frappe
from frappe.query_builder import CustomFunction
from frappe.query_builder.functions import Coalesce, Max
from frappe.utils import getdate
from pypika.terms import Case, ExistsCriterion, ValueWrapper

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


_DATEDIFF = CustomFunction("DATEDIFF", ["later", "earlier"])


class OutlierTerm(NamedTuple):
	"""One term of a K-44 invoice, as `_outlier_row` reads it."""

	invoice: str
	idx: int
	due_date: date
	posting_date: date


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


def invoice_upper_bound(company: str, doctype: str, after: str, n: int) -> str | None:
	"""The name of the `n`-th submitted invoice of the company after `after`, by primary key.

	Fewer than `n` left: the last one. None: no invoice is left after `after`. The range `(after, upper]` holds
	the same invoices as the next `n` rows of `invoice_page` (the cursor of phase 1b moves to `upper`).
	"""
	inv = frappe.qb.DocType(doctype)
	page = (
		frappe.qb.from_(inv)
		.select(inv.name)
		.where((inv.company == company) & (inv.docstatus == 1) & (inv.name > after))
		.orderby(inv.name)
		.limit(n)
	).as_("page")
	return frappe.qb.from_(page).select(Max(page.name)).run()[0][0]


def outlier_terms_range(company: str, side: str, window, after: str, upper: str) -> list[OutlierTerm]:
	"""The terms outside `window` of the K-44 invoices in `(after, upper]`, in one pass (Design 10).

	The same rule as `outlier_rows` (`_SCHEDULE_TERMS`, `_ZERO_TERMS`, BN-21), with the window test in SQL.
	"""
	return [
		OutlierTerm(*row)
		for query in _terms_range_queries(company, INVOICE_DOCTYPE[side], window, after, upper)
		for row in query.run()
	]


def _terms_range_queries(company: str, doctype: str, window, after: str, upper: str) -> tuple:
	"""The schedule terms and the zero terms of a range, each as a `frappe.qb` query (see `_SCHEDULE_TERMS`).

	A schedule row with no due date is no term: its lag is NULL, so the window test drops it (same as
	`ps.due_date IS NOT NULL` in `_SCHEDULE_TERMS`).
	"""
	lmin, lmax = window
	inv = frappe.qb.DocType(doctype)
	ps = frappe.qb.DocType("Payment Schedule")
	rounded = (Coalesce(inv.rounding_adjustment, 0) != 0) & (Coalesce(inv.rounded_total, 0) != 0)
	total = Case().when(rounded, inv.rounded_total).else_(inv.grand_total)
	internal = (Coalesce(inv[_INTERNAL_FLAG[doctype]], 0) != 0) & (
		Coalesce(inv.represents_company, "") == company
	)
	scope = (
		(inv.company == company)
		& (inv.docstatus == 1)
		& (Coalesce(total, 0) != 0)  # K-44 (design 2.4): the invoice writes ledger rows
		& ~internal
		& (inv.name > after)
		& (inv.name <= upper)
	)

	def outside(lag):
		return (lag < lmin) | (lag > lmax)

	due_term_0 = (
		Case().when(inv.is_return == 1, inv.posting_date).else_(Coalesce(inv.due_date, inv.posting_date))
	)
	# The range on `ps.parent` holds the same rows as `ps.parent = inv.name` and keeps the planner from
	# materializing the whole Payment Schedule table for every unit (EXPLAIN on the playground).
	schedule_row = (
		frappe.qb.from_(ps)
		.select(1)
		.where(
			(ps.parent == inv.name) & (ps.parenttype == doctype) & (ps.parent > after) & (ps.parent <= upper)
		)
	)
	schedule = (
		frappe.qb.from_(inv)
		.join(ps)
		.on((ps.parent == inv.name) & (ps.parenttype == doctype))
		.select(inv.name, ps.idx, ps.due_date, inv.posting_date)
		.where(scope & (inv.is_return == 0) & outside(_DATEDIFF(ps.due_date, inv.posting_date)))
	)
	zero = (
		frappe.qb.from_(inv)
		.select(inv.name, ValueWrapper(0), due_term_0, inv.posting_date)
		.where(
			scope
			& ((inv.is_return == 1) | ExistsCriterion(schedule_row).negate())
			& outside(_DATEDIFF(due_term_0, inv.posting_date))
		)
	)
	return schedule, zero


def outlier_rows_range(
	company: str, build_version: int, side: str, window, after: str, upper: str
) -> list[dict]:
	"""The Outlier Term rows of `outlier_terms_range`, built by the same `_outlier_row` as the page path."""
	return [
		_outlier_row(company, build_version, side, term)
		for term in outlier_terms_range(company, side, window, after, upper)
	]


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
