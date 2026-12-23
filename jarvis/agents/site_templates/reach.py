"""What a person cannot reach in a template, said before they use it (TPL-2 left L5).

"Make from template" (``builder_template_use``) refuses a routine whose step works on a record
type the person cannot open (or create, or change). ``warnings`` says the same thing early, on
the read view, in plain lines, so nobody finds out only after they answered the questions. It
reads nothing of any record: only the record types the routines name, and the person's rights on
them. A name that is not a DocType of this site is never said (the use path refuses it with its
own sentence), so text a template's maker wrote never lands in a warning.
"""

from __future__ import annotations

import frappe
from frappe import _

from jarvis.agents.site_templates import strip

MAX_WARNINGS = 10
MAX_TITLE = 60
USES_REPORT = 'Routine "{title}" uses the report {report}, which you cannot open.'
ASK_ROLE = "Ask your admin for this role: {roles}."
WORKS_ON = 'Routine "{title}" works on {doctype} records, which you cannot {what}.'
_WORDS = {"read": "open", "create": "create", "write": "change"}


def warnings(routines, user: str) -> list[str]:
	"""One line per (routine, record type) the ``user`` lacks a right on, in routine order, at
	most ``MAX_WARNINGS``. ``routines`` is the template's cleaned routine list."""
	from jarvis.agents.builder_template_use import WRITE_NEEDS  # lazy: that module imports this package

	wanted: dict[tuple[str, str], set[str]] = {}
	for routine in routines if isinstance(routines, list) else []:
		if not isinstance(routine, dict):
			continue
		title = str(routine.get("title") or "")
		for doctype, ptypes in _needs(routine, WRITE_NEEDS):
			wanted.setdefault((title, doctype), set()).update(ptypes)
	known = _existing({doctype for _title, doctype in wanted})
	lines = []
	for (title, doctype), ptypes in wanted.items():
		if doctype not in known:
			continue
		missing = [p for p in ("read", "create", "write") if p in ptypes and not _may(doctype, p, user)]
		if not missing:
			continue
		# Without the right to open it, the rest does not matter.
		what = _WORDS["read"] if "read" in missing else _(" or ").join(_(_WORDS[p]) for p in missing)
		lines.append(_(WORKS_ON).format(title=title[:MAX_TITLE], doctype=doctype, what=what))
	return [*lines, *_report_lines(routines, user)][:MAX_WARNINGS]


def role_line(roles: list[str], user: str) -> str:
	"""What to ask an admin for: the template's ``roles`` this person lacks, or "" for none. Said
	only next to a real warning: a site may give the same rights through a role of its own."""
	missing = [r for r in roles if r not in frappe.get_roles(user)]
	return _(ASK_ROLE).format(roles=", ".join(missing)) if missing else ""


def _report_lines(routines, user: str) -> list[str]:
	"""One line per (routine, report) the ``user`` may not run. A report the site lacks, or that a
	routine cannot use, is left to the use path, like an unknown record type."""
	from jarvis.agents.steps import report

	found: dict[tuple[str, str], None] = {}
	for routine in routines if isinstance(routines, list) else []:
		for name in _reports(routine) if isinstance(routine, dict) else ():
			found.setdefault((str(routine.get("title") or ""), name))
	return [
		_(USES_REPORT).format(title=title[:MAX_TITLE], report=name)
		for title, name in found
		if not report.problem(name) and not report.may_run(name, user)
	]


def _reports(routine: dict) -> list[str]:
	steps = routine.get("steps") if isinstance(routine.get("steps"), list) else []
	params = [s.get("params") for s in steps if isinstance(s, dict) and s.get("step") == "erp.report"]
	return [p["report"] for p in params if isinstance(p, dict) and isinstance(p.get("report"), str)]


def doctypes_of(routines) -> list[str]:
	"""The main record type of each routine, one entry per routine (so a type can repeat), sorted,
	no rights check. Main = the one the routine starts from: its start event's type, else the type
	of its first step that names one. Types a later step only reads or touches do not count.
	Start from offers a template when most of its routines start from her ticked types."""
	found: list[str] = []
	for routine in routines if isinstance(routines, list) else []:
		pairs = _needs(routine, {}) if isinstance(routine, dict) else []
		if pairs:
			found.append(pairs[0][0])
	return sorted(found)


def _needs(routine: dict, write_needs: dict):
	"""``(record type, rights)`` pairs one routine needs: its start event's type and each step's."""
	from jarvis.agents.steps import report

	trigger = routine.get("trigger") if isinstance(routine.get("trigger"), dict) else {}
	pairs = [(trigger.get("event_doctype"), ("read",))]
	for step in routine.get("steps") if isinstance(routine.get("steps"), list) else []:
		if not isinstance(step, dict):
			continue
		params = step.get("params") if isinstance(step.get("params"), dict) else {}
		extra = write_needs.get(step.get("step"), ()) if isinstance(step.get("step"), str) else ()
		if step.get("step") == "erp.report":
			# What the routine is about; the right to run a report is its own (``_report_lines``).
			pairs.append((report.record_type(params.get("report")), ()))
			continue
		pairs.append((params.get("doctype"), ("read", *extra)))
	return [
		(doctype, ptypes)
		for doctype, ptypes in pairs
		if isinstance(doctype, str) and doctype and not strip.ASK_RE.search(doctype)
	]


def _existing(names: set[str]) -> set[str]:
	if not names:
		return set()
	# system context: which record types exist is no secret; nothing of a record is read.
	return set(frappe.get_all("DocType", filters={"name": ["in", sorted(names)]}, pluck="name"))


def _may(doctype: str, ptype: str, user: str) -> bool:
	return bool(frappe.has_permission(doctype, ptype, user=user))
