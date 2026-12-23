"""The ``erp.report`` step: run one saved ERPNext report as the run person (read only).

``erp.list`` reads at most ``max_items`` records, so a total over its items is wrong on a busy
site. A report counts every row in ERPNext itself. The step gives ``rows`` (the first ones, in the
asked order), ``totals`` (the report's OWN total row, never a sum made here) and ``count`` (all rows).
"""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import cint

from jarvis.agents.steps import StepContext, StepError
from jarvis.tools._report_rows import cell, normalise_columns

STEP = "erp.report"
OUT_KEYS = ("rows", "totals", "count")
NUMBER_TYPES = ("Currency", "Float", "Int", "Percent", "Duration")
MAX_SHOWN = 30
NO_REPORT = "There is no report called {0} on this site."
IS_OFF = "The report {0} is switched off on this site."
# A prepared report answers later, from the background: a run cannot wait for it.
IS_PREPARED = "The report {0} is made in the background, so a routine cannot read it. Use another report."
# Frappe runs a custom report with the filters saved in it and drops the ones it is given.
OWN_FILTERS = "The report {0} is a custom report with its own filters. Use the standard report."
NO_COLUMN = "The report {0} has no column {1}. Its columns are: {2}."


def problem(name) -> str | None:
	"""The plain sentence for a report a routine cannot run, else None. No rights are checked."""
	# system context: which reports a site has is no secret; no row of one is read.
	row = frappe.db.get_value("Report", name, ["disabled", "prepared_report", "report_type"], as_dict=True)
	if not name or not row:
		return _(NO_REPORT).format(name)
	if cint(row.disabled):
		return _(IS_OFF).format(name)
	if cint(row.prepared_report):
		return _(IS_PREPARED).format(name)
	if row.report_type == "Custom Report":
		return _(OWN_FILTERS).format(name)
	return None


def may_run(name: str, user: str) -> bool:
	"""True when ``user`` may run the report: the two rules Frappe applies before it runs one."""
	from jarvis._session import impersonate

	doc = frappe.get_cached_doc("Report", name)
	with impersonate(user):
		return bool(doc.is_permitted() and frappe.has_permission(doc.ref_doctype, "report"))


def record_type(name) -> str | None:
	"""The record type a report is about ("Sales Invoice" for Accounts Receivable)."""
	return frappe.db.get_value("Report", name, "ref_doctype") if isinstance(name, str) and name else None


def erp_report(ctx: StepContext, params: dict) -> dict:
	name = params["report"]
	if words := problem(name):
		# The report may have changed since the routine was saved.
		raise StepError("invalid_input", words)
	data = ctx.read("run_report", {"report_name": name, "filters": params.get("filters") or {}})
	table = _Table(name, data if isinstance(data, dict) else {})
	fields = params["fields"]
	field, _sep, way = (params.get("order_by") or "").partition(" ")
	table.require([*fields, field] if field else fields)
	rows = table.sorted(field, way.strip().lower() == "desc") if field else table.rows
	limit = min(cint(params.get("limit")) or ctx.max_items, ctx.max_items)
	return {
		"rows": [{f: table.value(row, f) for f in fields} for row in rows[:limit]],
		"totals": table.totals(fields),
		"count": len(rows),
	}


class _Table:
	"""One report answer: its columns, its rows and, apart from them, its total row."""

	def __init__(self, name: str, data: dict):
		self.name = name
		self.columns = {
			c["fieldname"]: (i, c) for i, c in enumerate(normalise_columns(data.get("columns") or []))
		}
		rows = list(data.get("result") or [])
		self.total = rows.pop() if data.get("add_total_row") and rows else None
		# A report may put an empty row between its groups.
		self.rows = [row for row in rows if row]

	def require(self, fields: list[str]) -> None:
		for field in fields:
			if field not in self.columns:
				shown = ", ".join(list(self.columns)[:MAX_SHOWN]) or "-"
				raise StepError("invalid_input", _(NO_COLUMN).format(self.name, field, shown))

	def value(self, row, field: str):
		index, column = self.columns[field]
		return cell(row, column, index)

	def sorted(self, field: str, descending: bool) -> list:
		"""The rows by one column; a row with no value there comes last either way."""
		number = self.columns[field][1]["fieldtype"] in NUMBER_TYPES
		filled = [r for r in self.rows if self.value(r, field) not in (None, "")]
		empty = [r for r in self.rows if self.value(r, field) in (None, "")]
		as_key = (lambda v: frappe.utils.flt(v)) if number else str
		return sorted(filled, key=lambda r: as_key(self.value(r, field)), reverse=descending) + empty

	def totals(self, fields: list[str]) -> dict:
		if self.total is None:
			return {}
		return {
			f: self.value(self.total, f) for f in fields if self.columns[f][1]["fieldtype"] in NUMBER_TYPES
		}
