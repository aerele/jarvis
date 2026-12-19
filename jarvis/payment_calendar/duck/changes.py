"""Find invoice keys whose DuckDB totals may have changed."""

from contextlib import contextmanager
from datetime import datetime

import frappe
from frappe.utils import now_datetime

from jarvis.payment_calendar.duck.gate import deleted_doc_column
from jarvis.payment_calendar.duck.meter import RowMeter
from jarvis.payment_calendar.open_index import change_sources
from jarvis.payment_calendar.open_index.constants import INVOICE_DOCTYPE, PS_PARENT_CHUNK
from jarvis.payment_calendar.v2.constants import SYNC_STATEMENT_S

_SIDE = {doctype: side for side, doctype in INVOICE_DOCTYPE.items()}
_INVOICES = tuple(_SIDE)
_RAL_ITEMS = "Repost Accounting Ledger Items"


class Overflow(Exception):
	"""The change set or a bounded request scan reached its limit."""


def changed_set(
	company: str, run_from: datetime, cap: int, *, meter: RowMeter, scan_cap: int | None = None
) -> frozenset[tuple[str, str]] | Overflow:
	"""Read the invoice change sources in the caller's snapshot."""
	scan = _Scan(company, run_from, cap, meter, scan_cap)
	try:
		scan.invoice_ple()
		scan.ral_items()
		scan.deleted_documents()
	except Overflow:
		return Overflow()
	except Exception as exc:
		if scan_cap is not None and _statement_timeout(exc):
			return Overflow()
		raise
	return frozenset(scan.keys)


def turn_watermark() -> datetime:
	"""Use the site PLE watermark, or the current clock for an empty ledger."""
	return change_sources.next_watermark(None, "ple") or now_datetime()


class _Scan:
	def __init__(self, company, run_from, cap, meter, scan_cap):
		self.params = {
			"company": company,
			"run_from": run_from,
			"types": _INVOICES,
			"submitted": 1,
			"cancelled": "2",
			"is_return": 1,
		}
		self.cap = cap
		self.page_limit = min(change_sources.PAGE_LIMIT, cap + 1)
		self.scan_cap = scan_cap
		self.meter = meter if scan_cap is None else meter.sub(scan_cap)
		self.keys = set()

	def add(self, doctype, name):
		if name and doctype in _SIDE:
			self.keys.add((_SIDE[doctype], name))
			if len(self.keys) > self.cap:
				raise Overflow

	def invoice_ple(self):
		origins = {doctype: set() for doctype in _INVOICES}
		for rows in self._invoice_ple_pages():
			for row in rows:
				self.add(row.voucher_type, row.voucher_no)
				self.add(row.against_voucher_type, row.against_voucher_no)
				if row.voucher_no:
					origins[row.voucher_type].add(row.voucher_no)
		for doctype, names in origins.items():
			self._return_targets(doctype, sorted(names))

	def _invoice_ple_pages(self):
		table = change_sources.PLE
		if self.scan_cap is not None:
			column = change_sources.change_column(table)
			hint = change_sources._change_index_hint(column)
			yield self._bounded(
				"voucher_type, voucher_no, against_voucher_type, against_voucher_no",
				f"`tab{table}`{hint} WHERE `{column}` >= %(run_from)s",
				" AND company = %(company)s AND voucher_type IN %(types)s",
				self.params,
			)
			return

		after = None
		while True:
			page = change_sources.read_invoice_ple(
				self.params["company"], self.params["run_from"], after=after, limit=self.page_limit
			)
			self.meter.try_charge(len(page.rows))
			yield page.rows
			if not page.more:
				return
			after = page.last

	def _return_targets(self, doctype, names):
		for chunk in _chunks(names):
			table_range = f"`tab{doctype}` FORCE INDEX (PRIMARY) WHERE name IN %(names)s"
			filters = " AND company = %(company)s AND is_return = %(is_return)s"
			params = {**self.params, "names": chunk}
			if self.scan_cap is None:
				rows = self._read("return_against", table_range, filters, params, len(chunk))
				self.meter.try_charge(len(rows))
			else:
				rows = self._bounded("return_against", table_range, filters, params)
			for row in rows:
				self.add(doctype, row.return_against)

	def ral_items(self):
		for parents in self._ral_parents():
			for chunk in _chunks([row.name for row in parents]):
				params = {**self.params, "parents": chunk, "parenttype": change_sources.RAL}
				for rows in self._pages(
					"voucher_type, voucher_no",
					f"`tab{_RAL_ITEMS}` WHERE parent IN %(parents)s",
					" AND parenttype = %(parenttype)s AND voucher_type IN %(types)s",
					"parent",
					params,
				):
					for row in rows:
						self.add(row.voucher_type, row.voucher_no)

	def _ral_parents(self):
		table = f"tab{change_sources.RAL}"
		time_range = "modified >= %(run_from)s"
		filters = " AND company = %(company)s AND docstatus = %(submitted)s"
		if self.scan_cap is None:
			yield from self._pages("name", f"`{table}` WHERE {time_range}", filters, "modified", self.params)
			return

		index = frappe.db.get_column_index(table, "modified")
		if index:
			table_range = f"`{table}` FORCE INDEX (`{index.Key_name}`) WHERE {time_range}"
		else:
			# Frappe v16 can lack this index. The read can examine every parent row.
			table_range = f"`{table}`"
			filters = f" WHERE {time_range}{filters}"
		yield self._bounded("name", table_range, filters, self.params)

	def deleted_documents(self):
		column = deleted_doc_column()
		for rows in self._pages(
			"deleted_doctype, deleted_name",
			f"`tabDeleted Document` WHERE `{column}` >= %(run_from)s",
			" AND deleted_doctype IN %(types)s"
			" AND JSON_VALUE(data, '$.docstatus') = %(cancelled)s"
			" AND JSON_VALUE(data, '$.company') = %(company)s",
			column,
			self.params,
		):
			for row in rows:
				self.add(row.deleted_doctype, row.deleted_name)

	def _pages(self, columns, table_range, filters, cursor_column, params):
		if self.scan_cap is not None:
			yield self._bounded(columns, table_range, filters, params)
			return

		params = params.copy()
		keyset = ""
		while True:
			rows = self._read(
				f"{columns}, `{cursor_column}` AS cursor_value, name AS cursor_name",
				table_range,
				f"{filters}{keyset} ORDER BY `{cursor_column}`, name",
				params,
				self.page_limit,
			)
			self.meter.try_charge(len(rows))
			yield rows
			if len(rows) < self.page_limit:
				return
			params.update(cursor_value=rows[-1].cursor_value, cursor_name=rows[-1].cursor_name)
			keyset = (
				f" AND (`{cursor_column}` > %(cursor_value)s"
				f" OR (`{cursor_column}` = %(cursor_value)s AND name > %(cursor_name)s))"
			)

	def _bounded(self, columns, table_range, filters, params):
		limit = self.meter.count_limit(self.scan_cap)
		if limit == 0:
			raise Overflow
		with self._charge_on_timeout(limit):
			((count,),) = frappe.db.sql(
				f"SET STATEMENT max_statement_time = %(statement_s)s FOR SELECT COUNT(*) FROM "
				f"(SELECT 1 FROM {table_range} LIMIT %(limit)s) AS scanned",  # nosemgrep: frappe-sql-format-injection -- fixed ranges, bound data
				{**params, "limit": limit, "statement_s": SYNC_STATEMENT_S},
			)
		if not self.meter.try_charge(count) or count == limit:
			raise Overflow
		if not count:
			return []
		with self._charge_on_timeout(count):
			rows = self._read(columns, table_range, filters, params, count)
		# The read can examine the whole range even when its filters return fewer rows.
		if not self.meter.try_charge(count):
			raise Overflow
		return rows

	@contextmanager
	def _charge_on_timeout(self, rows):
		try:
			yield
		except Exception as exc:
			if self.scan_cap is None or not _statement_timeout(exc):
				raise
			self.meter.try_charge(rows)
			raise Overflow from None

	def _read(self, columns, table_range, filters, params, limit):
		timeout = (
			"SET STATEMENT max_statement_time = %(statement_s)s FOR " if self.scan_cap is not None else ""
		)
		return frappe.db.sql(  # nosemgrep: frappe-sql-format-injection -- fixed scan clauses and schema index hints, all values bound
			f"{timeout}SELECT {columns} FROM {table_range}{filters} LIMIT %(limit)s",
			{**params, "limit": limit, "statement_s": SYNC_STATEMENT_S},
			as_dict=True,
		)


def _chunks(names):
	for start in range(0, len(names), PS_PARENT_CHUNK):
		yield tuple(names[start : start + PS_PARENT_CHUNK])


def _statement_timeout(exc):
	return isinstance(exc, frappe.QueryTimeoutError) or frappe.db.is_statement_timeout(exc)
