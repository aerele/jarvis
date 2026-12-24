"""What the routine page's "Run a report" form may offer: the reports the person may run, a report's
filters and its columns. Runs as the session user, with that person's own rights.

Only names and shapes, never a line of a report. A report's columns exist only after it has run, so
``columns`` runs it once, as its own page in Desk does when it is opened."""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import cint

from jarvis.agents import start_controls, step_registry
from jarvis.agents.steps import placeholders, report
from jarvis.exceptions import InvalidArgumentError, PermissionDeniedError
from jarvis.tools._report_rows import visible_columns
from jarvis.tools.get_report_filters import get_report_filters
from jarvis.tools.run_report import live_rows, run_report

MAX_FOUND = 20
MAX_COLUMNS = 200
MAX_WHY = 300
CANNOT_USE = "You cannot use that report in a routine."
NO_COLUMNS = "Jarvis could not read the columns of this report. Check the filters and try again."
_TYPES = ("Script Report", "Query Report")
# The page has no control for these: a routine that has one keeps it as it is.
_NOT_SHOWN = ("DateRange", "Time", "Button", "Break")
# Desk fills these in the browser, so the script's text does not say with what.
_FIRST_DAYS = {
	"report_date": "{{today}}",
	"to_date": "{{today}}",
	"from_date": "{{month_start}}",
}


def search(query, user: str) -> list[dict]:
	"""``[{name, about}]``: the reports with ``query`` in their name that ``user`` may run."""
	text = query.strip()[:140] if isinstance(query, str) else ""
	filters = {"disabled": 0, "report_type": ["in", _TYPES]}
	if text:
		filters["name"] = ["like", f"%{text}%"]
	# system context: a person may lack the right to list reports; ``_roles_of`` and the rights on
	# the record type judge each one, by the rules of ``report.may_run``
	rows = frappe.get_all(
		"Report", filters=filters, fields=["name", "ref_doctype"], order_by="name asc", limit=0
	)
	needs, mine, may = _roles_of([r.name for r in rows]), set(frappe.get_roles(user)), {}
	found = []
	for row in rows:
		if needs.get(row.name) and not needs[row.name] & mine:
			continue
		if row.ref_doctype not in may:
			may[row.ref_doctype] = bool(frappe.has_permission(row.ref_doctype, "report", user=user))
		if may[row.ref_doctype]:
			found.append({"name": row.name, "about": row.ref_doctype or ""})
		if len(found) == MAX_FOUND:
			break
	return found


def _roles_of(names: list[str]) -> dict[str, set[str]]:
	"""The roles that may run each report. A Custom Role of a report takes the place of its own
	roles; a report with no role at all is open."""
	if not names:
		return {}
	role, custom = frappe.qb.DocType("Has Role"), frappe.qb.DocType("Custom Role")
	own = (
		frappe.qb.from_(role)
		.select(role.parent, role.role)
		.where((role.parenttype == "Report") & role.parent.isin(names))
	).run()
	instead = (
		frappe.qb.from_(custom)
		.join(role)
		.on((role.parent == custom.name) & (role.parenttype == "Custom Role"))
		.select(custom.report, role.role)
		.where(custom.report.isin(names))
	).run()
	out = {}
	for pairs in (own, instead):
		part = {}
		for name, allowed in pairs:
			part.setdefault(name, set()).add(allowed)
		out.update(part)
	return out


def settings(name, user: str) -> dict:
	"""``{report, slow, total, filters}``. ``slow``: Frappe makes this report in the background, so
	the page asks before it runs it for the columns. ``total``: it ends in a total line. A filter is
	``{fieldname, label, kind, reqd, start, default, options?, link_doctype?, type_from?}``; ``start``
	is what a new step begins with, None to leave the filter out; ``default`` is the report's own."""
	_gate(name, user)
	row = frappe.get_cached_value("Report", name, ["prepared_report", "add_total_row"], as_dict=True)
	raw = get_report_filters(name)["filters"]
	names = {f["fieldname"] for f in raw}
	return {
		"report": name,
		"slow": cint(row.prepared_report),
		"total": cint(row.add_total_row),
		"filters": [_filter(f, names, user) for f in raw if f["fieldtype"] not in _NOT_SHOWN],
	}


def columns(name, filters, user: str) -> dict:
	"""``{columns: [{fieldname, label, kind}], problem}``. ``problem`` is the plain sentence when the
	report could not run with these filters."""
	_gate(name, user)
	filters = filters if isinstance(filters, dict) else {}
	try:
		with live_rows():
			data = run_report(name, _filled(filters, user))
	except (frappe.ValidationError, frappe.PermissionError, InvalidArgumentError, PermissionDeniedError) as e:
		frappe.clear_messages()  # the answer carries the sentence; no second pop-up
		return {"columns": [], "problem": frappe.utils.strip_html(str(e))[:MAX_WHY] or _(NO_COLUMNS)}
	except Exception:
		# A report script may fail in any way when a filter is missing.
		frappe.clear_messages()
		frappe.log_error(title="Routine page: columns of a report")
		return {"columns": [], "problem": _(NO_COLUMNS)}
	shown = [c for _i, c in visible_columns(data.get("columns") or [])]
	return {
		"columns": [
			{
				"fieldname": c["fieldname"],
				"label": frappe.utils.strip_html(str(c["label"])),
				"kind": start_controls._TYPE_KINDS.get(c["fieldtype"])
				if c["fieldtype"] != "Link"
				else "text",
			}
			for c in shown
			if step_registry.FIELD_RE.match(c["fieldname"])
		][:MAX_COLUMNS],
		"problem": "",
	}


def _gate(name, user: str) -> None:
	if not report.known(name) or not report.may_run(name, user):
		frappe.throw(_(CANNOT_USE), frappe.PermissionError)
	if words := report.problem(name):
		frappe.throw(words)


def _filled(filters: dict, user: str) -> dict:
	"""The filters as a run would send them today. A setting of the agent is left out."""
	values = placeholders.run_values(user)
	today = values[placeholders.TODAY]
	out = {}
	for key, value in filters.items():
		names = placeholders.tokens(value)
		for n in names:
			if n not in values and placeholders.is_date(n):
				values[n] = placeholders.date_value(n, today)
		if all(n in values for n in names):
			out[key] = placeholders._fill(value, lambda n: n in values, values)
	return out


def _filter(f: dict, names: set[str], user: str) -> dict:
	fieldname, fieldtype = f["fieldname"], f["fieldtype"]
	options = (f["options"] or "").replace("\\n", "\n")
	item = {
		"fieldname": fieldname,
		"label": _(f["label"]) if f["label"] else fieldname.replace("_", " ").capitalize(),
		"reqd": int(f["reqd"]),
		"kind": start_controls._TYPE_KINDS.get(fieldtype, "text"),
	}
	if fieldtype == "MultiSelectList":
		item["kind"] = "many"
	if fieldname == "party_type":
		# its choices are made in the browser; every one is a Party Type
		item.update(kind="link", link_doctype="Party Type")
	elif options in names:
		item.update(kind="many" if item["kind"] == "many" else "link", type_from=options)
	elif item["kind"] in ("link", "many"):
		if frappe.db.exists("DocType", options, cache=True):
			item["link_doctype"] = options
		elif item["kind"] == "link":
			item["kind"] = "text"
	elif item["kind"] == "choice":
		item["options"] = start_controls._select_options(options)
		if not item["options"]:
			item["kind"] = "text"
	item["start"] = _start(item, f, user)
	item["default"] = f["default"]
	return item


def _start(item: dict, f: dict, user: str):
	if item.get("link_doctype") == "Company" and item["kind"] == "link":
		return frappe.defaults.get_user_default("company", user) or ("" if item["reqd"] else None)
	if item["kind"] == "date" and item["fieldname"] in _FIRST_DAYS:
		return _FIRST_DAYS[item["fieldname"]]
	if not item["reqd"]:
		return None
	if f["default"] is not None:
		return f["default"]
	return {"date": "{{today}}", "many": [], "check": 0}.get(item["kind"], "")
