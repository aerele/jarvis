"""Read the submitted invoice headers and terms used by DuckDB builds and turns."""

from datetime import date
from decimal import Decimal

import frappe
from frappe.utils import now_datetime

from jarvis.payment_calendar.duck.content import DuckHeader
from jarvis.payment_calendar.duck.meter import RowMeter
from jarvis.payment_calendar.open_index import change_sources, ledger_reads
from jarvis.payment_calendar.open_index.constants import INVOICE_DOCTYPE, PS_PARENT_CHUNK
from jarvis.payment_calendar.open_index.open_amounts import TermInput
from jarvis.payment_calendar.v2 import sql_hints
from jarvis.payment_calendar.v2.month_book import ledger_writing_sql

_HEADER_MONEY = ("base_net_total", "base_grand_total", "base_rounded_total", "base_rounding_adjustment")
_MONEY_SQL = ", ".join(f"CAST(inv.{column} AS CHAR) AS {column}" for column in _HEADER_MONEY)
_ZERO = Decimal(0)


class DuplicateScheduleIndex(ValueError):
	reason = "schedule_idx_duplicate"

	def __init__(self):
		super().__init__(self.reason)


def names_in_range(
	company: str,
	side: str,
	start: date,
	end: date,
	after: tuple[date, str] | None,
	limit: int,
) -> list[str]:
	"""Page over a half-open posting range in posting-date and name order."""
	doctype = INVOICE_DOCTYPE[side]
	hint = sql_hints.index_for(company, doctype, "posting_date")
	params = {"company": company, "start": start, "end": end, "limit": limit}
	keyset = ""
	if after is not None:
		params["after_date"], params["after_name"] = after
		keyset = (
			" AND (inv.posting_date > %(after_date)s"
			" OR (inv.posting_date = %(after_date)s AND inv.name > %(after_name)s))"
		)
	rows = frappe.db.sql(
		f"SELECT inv.name FROM `tab{doctype}` inv{hint}"  # nosemgrep: frappe-sql-format-injection -- closed invoice table and schema index hint
		"WHERE inv.company = %(company)s AND inv.docstatus = 1 "
		"AND inv.posting_date >= %(start)s AND inv.posting_date < %(end)s "
		f"AND {ledger_writing_sql('inv', side)}{keyset} "
		"ORDER BY inv.posting_date, inv.name LIMIT %(limit)s",
		params,
	)
	return [name for (name,) in rows]


def invoices(company: str, side: str, names, *, meter: RowMeter) -> list[tuple[DuckHeader, list[TermInput]]]:
	"""Read company-specific headers by primary key and terms for qualifying non-returns."""
	doctype = INVOICE_DOCTYPE[side]
	names = tuple(dict.fromkeys(names))
	result = []
	for start in range(0, len(names), PS_PARENT_CHUNK):
		chunk = names[start : start + PS_PARENT_CHUNK]
		rows = frappe.db.sql(
			f"SELECT inv.name, inv.posting_date, inv.due_date, inv.is_return, {_MONEY_SQL}, "
			"(inv.is_opening != 'Yes') IS NOT TRUE AS is_opening "
			f"FROM `tab{doctype}` inv FORCE INDEX (PRIMARY) "  # nosemgrep: frappe-sql-format-injection -- closed invoice table and K-44 predicate
			"WHERE inv.company = %(company)s AND inv.docstatus = 1 AND inv.name IN %(names)s "
			f"AND {ledger_writing_sql('inv', side)}",
			{"company": company, "names": chunk},
			as_dict=True,
		)
		meter.try_charge(len(rows))
		scheduled_names = [row.name for row in rows if not row.is_return]
		schedules = ledger_reads.schedules(company, doctype, scheduled_names) if scheduled_names else {}
		meter.try_charge(sum(len(terms) for terms in schedules.values()))
		for row in rows:
			header = DuckHeader(
				side=side,
				voucher=row.name,
				posting_date=row.posting_date,
				due_date=row.due_date,
				is_opening=bool(row.is_opening),
				is_return=bool(row.is_return),
				**{column: _amount(row[column]) for column in _HEADER_MONEY},
			)
			terms = [
				TermInput(
					idx=term.idx,
					due_date=term.due_date,
					base_payment_amount=term.base_payment_amount,
					invoice_portion=term.invoice_portion,
				)
				for term in schedules.get(row.name, ())
			]
			if len({term.idx for term in terms}) != len(terms):
				raise DuplicateScheduleIndex
			result.append((header, terms))
	return result


def last_posting_date(company: str, side: str, name: str, meter: RowMeter) -> date:
	"""Get the date of the last key in a full page, in the same snapshot as the page."""
	doctype = INVOICE_DOCTYPE[side]
	rows = frappe.db.sql(
		f"SELECT posting_date FROM `tab{doctype}` WHERE name = %s AND company = %s",  # nosemgrep: frappe-sql-format-injection -- closed invoice table
		(name, company),
	)
	meter.try_charge(len(rows))
	[(posting_date,)] = rows
	return posting_date


def turn_watermark():
	"""Use the site PLE watermark, or the current clock for an empty ledger."""
	return change_sources.next_watermark(None, "ple") or now_datetime()


def _amount(value: str | None) -> Decimal:
	return _ZERO if value is None else Decimal(value)
