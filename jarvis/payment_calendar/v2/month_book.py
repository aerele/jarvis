"""Read invoice figures by Posting Date."""

from datetime import date
from decimal import Decimal
from typing import NamedTuple

import frappe

from jarvis.payment_calendar.open_index import metrics, voucher_build
from jarvis.payment_calendar.open_index.constants import INVOICE_DOCTYPE, PS_PARENT_CHUNK
from jarvis.payment_calendar.v2 import constants, sql_hints
from jarvis.payment_calendar.v2.money import dec, nadd

_DATE_RANGE = "inv.posting_date >= %(start)s AND inv.posting_date < %(end)s"
_PARTY_FIELDS = {
	"Receivable": ("customer", "Customer", "0"),
	"Payable": ("supplier", "Supplier", "inv.on_hold"),
}
_DIRECTIONS = {"asc": ("ASC", ">"), "desc": ("DESC", "<")}


class BookSums(NamedTuple):
	count: int
	net: Decimal
	grand: Decimal
	total: Decimal


def ledger_writing_sql(alias: str, side: str) -> str:
	"""Build the K-44 filter for an invoice table alias from the caller's SQL."""
	party, _, _ = _PARTY_FIELDS[side]
	amount = _effective_total_sql(alias, "")
	return (
		f"{amount} != 0 AND NOT (IFNULL({alias}.is_internal_{party}, 0) = 1 "
		f"AND IFNULL({alias}.represents_company, '') = {alias}.company)"
	)


def total_amount_sql(alias: str) -> str:
	"""Build the F-1 Total Amount expression in company currency."""
	return _effective_total_sql(alias, "base_")


def examined_bound(company, side, start, end, limit) -> int:
	"""Count at most limit + 1 entries in the posting index across all companies."""
	doctype = INVOICE_DOCTYPE[side]
	hint = sql_hints.index_for(company, doctype, "posting_date")
	query = (
		f"SELECT COUNT(*) FROM (SELECT 1 FROM `tab{doctype}` inv{hint}"
		f"WHERE {_DATE_RANGE} LIMIT %(limit)s) AS examined"
	)
	return _select(query, {"start": start, "end": end, "limit": limit + 1})[0][0]


def posting_days(company, side, start, end, *, names=None) -> dict[date, BookSums]:
	"""Sum raw invoice amounts by day. If given, read only the named invoices."""
	names = tuple(dict.fromkeys(names)) if names is not None else None
	if names == ():
		return {}

	_, precision = voucher_build.precisions(company)
	params = {"company": company, "start": start, "end": end, "precision": precision}
	amounts = {"net": "inv.base_net_total", "grand": "inv.base_grand_total", "total": total_amount_sql("inv")}
	columns = ", ".join(
		f"CAST(SUM({amount}) AS CHAR) AS {field}, "
		f"SUM({amount} != ROUND({amount}, %(precision)s)) AS {field}_excess"
		for field, amount in amounts.items()
	)
	source = _posting_source(company, side, by_name=names is not None)
	query = f"SELECT inv.posting_date, COUNT(*) AS count, {columns} {source} GROUP BY inv.posting_date"
	days: dict[date, BookSums] = {}
	excess = False
	for chunk in _name_chunks(names):
		if chunk is not None:
			params["names"] = chunk
		for row in _select(query, params, as_dict=True):
			net, grand, total = (dec(row[field]) for field in ("net", "grand", "total"))
			previous = days.get(row.posting_date)
			if previous is None:
				days[row.posting_date] = BookSums(row.count, net, grand, total)
			else:
				days[row.posting_date] = BookSums(
					previous.count + row.count,
					nadd(previous.net, net),
					nadd(previous.grand, grand),
					nadd(previous.total, total),
				)
			excess = excess or bool(row.net_excess or row.grand_excess or row.total_excess)
	if excess:
		metrics.queue_alert("precision_excess", company, "basis=posting")
	return days


def posting_rows(company, side, start, end, order, limit, after):
	"""Read one page of invoices. The cursor holds (posting_date, voucher_no)."""
	direction, comparison = _DIRECTIONS[order.lower()]
	doctype = INVOICE_DOCTYPE[side]
	party, party_type, on_hold = _PARTY_FIELDS[side]
	source = _posting_source(company, side)
	params = {
		"company": company,
		"start": start,
		"end": end,
		"limit": limit,
		"voucher_type": doctype,
		"party_type": party_type,
	}
	if after is not None:
		params["after_date"], params["after_name"] = after
		source += (
			f" AND (inv.posting_date {comparison} %(after_date)s"
			" OR (inv.posting_date = %(after_date)s AND inv.name > %(after_name)s))"
		)

	query = f"""
		SELECT 'invoice' AS row_kind, %(voucher_type)s AS voucher_type, inv.name AS voucher_no,
			%(party_type)s AS party_type, inv.{party} AS party, inv.{party}_name AS party_name,
			inv.posting_date, inv.due_date, inv.is_return, inv.is_opening, {on_hold} AS on_hold,
			inv.party_account_currency,
			CAST(inv.base_net_total AS CHAR) AS net,
			CAST(inv.base_grand_total AS CHAR) AS grand,
			CAST({total_amount_sql("inv")} AS CHAR) AS total,
			{_party_amount_sql("inv.net_total", "inv.base_net_total")} AS party_net,
			{_party_amount_sql("inv.grand_total", "inv.base_grand_total")} AS party_grand,
			{_party_amount_sql(_effective_total_sql("inv", ""), total_amount_sql("inv"))} AS party_total
		{source}
		ORDER BY inv.posting_date {direction}, inv.name ASC
		LIMIT %(limit)s
	"""
	return _select(query.lstrip(), params, as_dict=True)


def _effective_total_sql(alias: str, prefix: str) -> str:
	adjustment = f"{alias}.{prefix}rounding_adjustment"
	rounded = f"{alias}.{prefix}rounded_total"
	grand = f"{alias}.{prefix}grand_total"
	return f"IF({adjustment} != 0 AND {rounded} != 0, {rounded}, {grand})"


def _posting_source(company, side, *, by_name=False) -> str:
	doctype = INVOICE_DOCTYPE[side]
	if by_name:
		hint = " FORCE INDEX (PRIMARY) "
		match_names = " AND inv.name IN %(names)s"
	else:
		hint = sql_hints.index_for(company, doctype, "posting_date")
		match_names = ""
	return (
		f"FROM `tab{doctype}` inv{hint}WHERE inv.company = %(company)s AND inv.docstatus = 1 "
		f"AND {_DATE_RANGE} AND inv.is_opening != 'Yes' AND {ledger_writing_sql('inv', side)}{match_names}"
	)


def _party_amount_sql(transaction_amount: str, base_amount: str) -> str:
	return f"CAST(IF(inv.currency = inv.party_account_currency, {transaction_amount}, {base_amount}) AS CHAR)"


def _name_chunks(names):
	if names is None:
		yield None
	else:
		for start in range(0, len(names), PS_PARENT_CHUNK):
			yield names[start : start + PS_PARENT_CHUNK]


def _select(query, params, *, as_dict=False):
	# A worker sets its statement cap on the session.
	if frappe.db.db_type == "mariadb" and not getattr(frappe.local, "job", None):
		query = f"SET STATEMENT max_statement_time = {constants.SYNC_STATEMENT_S} FOR {query}"
	# SQL fragments come from the schema or fixed choices. All values are bound.
	return frappe.db.sql(query, params, as_dict=as_dict)  # nosemgrep: frappe-sql-format-injection
