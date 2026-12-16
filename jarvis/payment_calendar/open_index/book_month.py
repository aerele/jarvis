"""Book Month generations of the open-item index (design G-1, G-1a).

A (company, month) book has one generation. The delta raises it in the SAME transaction that commits
its watermark, so a rolled-back delta never leaves a raised generation behind (and a committed one never
lacks it). The caller must have opened the writer transaction with `state.begin_write` first: the fence check
comes before any write of the transaction (A5), so a writer that lost its lock never touches a book.
"""

import hashlib
from datetime import date

import frappe
from frappe.utils import now_datetime

from jarvis.payment_calendar.open_index import state
from jarvis.payment_calendar.open_index.constants import (
	DOCTYPE_BOOK_MONTH,
	INSERT_CHUNK,
	INVOICE_DOCTYPE,
	PS_PARENT_CHUNK,
)

TABLE = f"tab{DOCTYPE_BOOK_MONTH}"
_INVOICE_DOCTYPES = frozenset(INVOICE_DOCTYPE.values())


def months_of(company: str, invoice_keys) -> set[date]:
	"""The first days of the months a set of invoices can show in: posting month and every term due month.

	`invoice_keys` is a list of (doctype, name). A cancelled invoice counts too (docstatus 1 and 2): its
	months are the ones whose book must change. An invoice without a schedule has one term, on its own
	`due_date`, so that date counts as well. Keys of other doctypes are ignored.
	"""
	months = set()
	for doctype, names in _by_doctype(invoice_keys).items():
		for chunk in _chunks(names):
			months.update(_header_months(company, doctype, chunk))
			months.update(_schedule_months(company, doctype, chunk))
	return months


def bump(company: str, months, invoice_wm, token: str) -> None:
	"""Raise the generation of each month by one (creating it at 1), in the caller's transaction.

	Raises `RuntimeError` unless `state.begin_write` opened this transaction for `company`.
	"""
	if not state.is_fenced(company):
		raise RuntimeError("Book Month bump needs state.begin_write first, in the same transaction.")
	ordered = sorted(months)  # one order for every writer: no lock cycles between companies' bumps
	stamp = now_datetime()
	for start in range(0, len(ordered), INSERT_CHUNK):
		chunk = ordered[start : start + INSERT_CHUNK]
		placeholders = ", ".join(["(%s, %s, %s, 1, %s, %s, %s, %s, %s, %s)"] * len(chunk))
		values = []
		for month in chunk:
			values += [
				book_month_name(company, month),
				company,
				month,
				invoice_wm,
				token,
				stamp,
				stamp,
				state.STAMP_USER,
				state.STAMP_USER,
			]
		frappe.db.sql(
			f"INSERT INTO `{TABLE}` (name, company, month, generation, invoice_wm, cache_token, "
			f"creation, modified, owner, modified_by) VALUES {placeholders} "  # nosemgrep: frappe-sql-format-injection -- only placeholders are formatted in; values are bound
			"ON DUPLICATE KEY UPDATE generation = COALESCE(generation, 0) + 1, "
			"invoice_wm = VALUES(invoice_wm), cache_token = VALUES(cache_token), modified = VALUES(modified)",
			values,
		)


def book_month_name(company: str, month: date) -> str:
	return hashlib.sha1(f"{company}\0{month.isoformat()}".encode()).hexdigest()


def _header_months(company: str, doctype: str, names: list[str]) -> set[date]:
	rows = frappe.db.sql(
		f"SELECT posting_date, due_date FROM `tab{doctype}` "  # nosemgrep: frappe-sql-format-injection -- doctype comes from INVOICE_DOCTYPE; values are bound
		"WHERE name IN %(names)s AND company = %(company)s AND docstatus IN (1, 2)",
		{"names": names, "company": company},
	)
	return {_first_of_month(day) for row in rows for day in row if day}


def _schedule_months(company: str, doctype: str, names: list[str]) -> set[date]:
	rows = frappe.db.sql(
		"SELECT ps.due_date FROM `tabPayment Schedule` ps "
		f"JOIN `tab{doctype}` inv ON inv.name = ps.parent "  # nosemgrep: frappe-sql-format-injection -- doctype comes from INVOICE_DOCTYPE; values are bound
		"WHERE ps.parenttype = %(doctype)s AND ps.parent IN %(names)s "
		"AND inv.company = %(company)s AND inv.docstatus IN (1, 2)",
		{"doctype": doctype, "names": names, "company": company},
	)
	return {_first_of_month(row[0]) for row in rows if row[0]}


def _by_doctype(invoice_keys) -> dict[str, list[str]]:
	grouped: dict[str, list[str]] = {}
	for doctype, name in invoice_keys:
		if doctype in _INVOICE_DOCTYPES:
			grouped.setdefault(doctype, []).append(name)
	return grouped


def _chunks(names: list[str]):
	for start in range(0, len(names), PS_PARENT_CHUNK):
		yield names[start : start + PS_PARENT_CHUNK]


def _first_of_month(day) -> date:
	return date(day.year, day.month, 1)
