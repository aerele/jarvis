"""Triggers for routines: a schedule sweep and document events.

Both are system context: they pick enabled routines, then hand each one to
``jarvis.agents.runner.start`` as the routine's owner (``routine_owner``), never as
the person who saved the document and never as Administrator. The runner passes the
admission door and writes the run with a dedupe key (``context["dedupe_key"]``).

Routines ship off: only ``enabled = 1`` rows fire. Nothing here raises into a
user's save, and each sweep does a bounded amount of work.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import frappe
from frappe.utils import cint, flt, get_datetime, get_system_timezone, getdate, now_datetime

DOCTYPE = "Jarvis Routine"
MAX_PER_TICK = 25
EVENTS = ("after_insert", "on_update", "on_submit")
MAP_KEY = "jarvis:agent_routine_events"
MAP_TTL_SEC = 300
MAX_HOLIDAY_SKIPS = 366
OPERATORS = ("=", "!=", "in", "not in", ">", ">=", "<", "<=", "changed")
# A record a routine just wrote: its document events start no routine for this long.
TOUCH_KEY = "jarvis:agent_routine_touch:{doctype}:{name}"
TOUCH_TTL_SEC = 120
# Document types whose events never start a routine (plus every Jarvis module type):
# logs and system rows a routine run itself makes, so a routine cannot loop on them.
DENIED_EVENT_DOCTYPES = frozenset(
	(
		"Notification Log",
		"Email Queue",
		"Error Log",
		"Version",
		"Comment",
		"Communication",
		"Activity Log",
		"Access Log",
		"Scheduled Job Log",
		"Route History",
		"DocShare",
	)
)


class ConditionError(ValueError):
	"""The event condition is not in the grammar. The routine does not fire."""


# Schedule


def next_run(
	cron: str,
	tz: str | None,
	after: datetime,
	holiday_list: str | None = None,
	skip_holidays: bool = False,
) -> datetime:
	"""The first time after ``after`` that ``cron`` matches in timezone ``tz``, skipping
	dates in ``holiday_list`` when ``skip_holidays``. ``after`` and the result are naive
	datetimes in the site time zone (how Frappe stores them); ``cron`` runs on the
	wall clock of ``tz`` (empty = the site time zone)."""
	from croniter import croniter

	site_tz = ZoneInfo(get_system_timezone())
	routine_tz = ZoneInfo(tz) if tz else site_tz
	holidays = _holiday_dates(holiday_list) if skip_holidays and holiday_list else set()
	cursor = get_datetime(after).replace(tzinfo=site_tz).astimezone(routine_tz)
	walker = croniter(cron, cursor)
	for _ in range(MAX_HOLIDAY_SKIPS):
		found = walker.get_next(datetime)
		if found.date() not in holidays:
			return found.astimezone(site_tz).replace(tzinfo=None)
	raise ValueError("No run time found: every day for a year is a holiday.")


def _holiday_dates(holiday_list: str) -> set[date]:
	# system context: the holiday list is plain reference data read for a sweep
	rows = frappe.get_all(
		"Holiday",
		filters={"parent": holiday_list, "parenttype": "Holiday List"},
		pluck="holiday_date",
		parent_doctype="Holiday List",
		limit_page_length=0,
	)
	return {getdate(d) for d in rows}


def slot_key(routine: str, slot: datetime) -> str:
	return f"{routine}:{get_datetime(slot).strftime('%Y%m%d%H%M')}"


def run_due_routines() -> None:
	"""Scheduler job, every 5 minutes: start the enabled schedule routines that are due.

	``next_run_at`` moves to the next slot BEFORE the start, so a crash or a second
	tick cannot start the same slot again; the dedupe key is the slot being run. A
	missed slot runs once, then the schedule continues from now. At most
	``MAX_PER_TICK`` routines per tick; each start has its own try/except."""
	# system context (scheduler): reads every person's enabled routines, runs each as its owner
	rows = frappe.get_all(
		DOCTYPE,
		filters={"enabled": 1, "trigger_type": "schedule", "next_run_at": ["<=", now_datetime()]},
		fields=["name", "routine_owner", "cron", "timezone", "skip_holidays", "holiday_list", "next_run_at"],
		order_by="next_run_at asc",
		limit_page_length=MAX_PER_TICK,
	)
	for row in rows:
		_start_slot(row)


def _start_slot(row) -> None:
	slot = row.next_run_at
	try:
		upcoming = next_run(row.cron, row.timezone, now_datetime(), row.holiday_list, cint(row.skip_holidays))
		frappe.db.set_value(DOCTYPE, row.name, "next_run_at", upcoming, update_modified=False)
	except Exception:
		# A schedule that cannot advance would fire every tick: switch it off the clock instead.
		frappe.db.set_value(DOCTYPE, row.name, "next_run_at", None, update_modified=False)
		frappe.log_error(title=f"Routine schedule broken: {row.name}")
		return
	context = {"dedupe_key": slot_key(row.name, slot), "slot": str(slot)}
	_start(row.name, "schedule", row.routine_owner, context)


def _start(routine: str, trigger: str, run_user: str, context: dict) -> bool:
	"""Start one run; a refusal or any error is logged and never stops the caller."""
	from jarvis.agents import runner

	frappe.db.savepoint("agent_trigger_start")
	try:
		runner.start(routine, trigger=trigger, run_user=run_user, context=context)
		return True
	except (frappe.ValidationError, frappe.PermissionError):
		frappe.db.rollback(save_point="agent_trigger_start")
	except Exception:
		frappe.db.rollback(save_point="agent_trigger_start")
		frappe.log_error(title=f"Routine start failed: {routine}")
	return False


def refresh_schedule(doc) -> None:
	"""Keep ``next_run_at`` right after a routine saves: set when a schedule routine is
	on and was just enabled or its schedule changed, cleared otherwise. Server side only."""
	on = cint(doc.enabled) and doc.trigger_type == "schedule" and doc.cron
	before = doc.get_doc_before_save()
	if not on:
		value = None
	elif doc.next_run_at and before and not _schedule_changed(before, doc):
		return
	else:
		value = next_run(doc.cron, doc.timezone, now_datetime(), doc.holiday_list, cint(doc.skip_holidays))
	if doc.next_run_at != value:
		frappe.db.set_value(DOCTYPE, doc.name, "next_run_at", value, update_modified=False)
		doc.next_run_at = value


def _schedule_changed(before, doc) -> bool:
	fields = ("enabled", "trigger_type", "cron", "timezone", "skip_holidays", "holiday_list")
	return any(before.get(f) != doc.get(f) for f in fields)


# Document events


def on_doc_event(doc, method=None) -> None:
	"""``doc_events "*"`` hook for after_insert, on_update and on_submit. One cached map
	read for a doctype with no routines. Never raises into the save."""
	try:
		flags = frappe.local.flags
		if method not in EVENTS or flags.in_agent_routine or flags.in_agent_trigger:
			return
		if flags.in_install or flags.in_patch or flags.in_migrate or flags.in_import:
			return
		routines = _routine_map().get(doc.doctype)
		if not routines or event_doctype_denied(doc.doctype) or touched(doc.doctype, doc.name):
			return
		flags.in_agent_trigger = True
		try:
			for routine in routines:
				if routine["event"] == method:
					_fire_for_doc(routine, doc, method)
		finally:
			flags.in_agent_trigger = False
	except Exception:
		_log_quietly(f"Routine document event failed: {getattr(doc, 'doctype', '')}")


def event_doctype_denied(doctype: str) -> bool:
	"""True for a document type whose events may not start a routine: a Jarvis module
	type or one of ``DENIED_EVENT_DOCTYPES`` (File is allowed)."""
	if doctype in DENIED_EVENT_DOCTYPES:
		return True
	try:
		return frappe.get_meta(doctype).module == "Jarvis"
	except frappe.DoesNotExistError:
		return True


def mark_touched(doctype: str, name: str) -> None:
	"""A routine committed a write to this record: its events start nothing for
	``TOUCH_TTL_SEC``, even when they come back through a later job."""
	try:
		frappe.cache.set_value(TOUCH_KEY.format(doctype=doctype, name=name), 1, expires_in_sec=TOUCH_TTL_SEC)
	except Exception:
		_log_quietly("Routine touch mark failed")


def touched(doctype: str, name) -> bool:
	try:
		# expires=True: read Redis every time, never this request's local copy
		return bool(frappe.cache.get_value(TOUCH_KEY.format(doctype=doctype, name=name), expires=True))
	except Exception:
		return False


def _fire_for_doc(routine: dict, doc, method: str) -> None:
	try:
		if not _condition_ok(routine, doc):
			return
		if not frappe.has_permission(doc.doctype, "read", doc=doc, user=routine["routine_owner"]):
			return
		key = f"{routine['name']}:{doc.doctype}:{doc.name}:{method}:{doc.modified}"
		context = {
			"dedupe_key": key,
			"doctype": doc.doctype,
			"docname": doc.name,
			"event": method,
		}
		_start(routine["name"], "document_event", routine["routine_owner"], context)
	except Exception:
		_log_quietly(f"Routine document event failed: {routine['name']}")


def _condition_ok(routine: dict, doc) -> bool:
	"""True when there is no condition or it matches. A condition that does not parse
	fails closed: the routine does not fire and the reason goes to the Error Log."""
	raw = routine.get("event_condition")
	if not raw or not str(raw).strip():
		return True
	try:
		return condition_matches(json.loads(raw), doc, routine["routine_owner"])
	except (ConditionError, TypeError, ValueError) as e:
		_log_quietly(f"Routine condition not understood: {routine['name']}", str(e))
		return False


def _log_quietly(title: str, message: str | None = None) -> None:
	try:
		frappe.log_error(title=title[:140], message=message)
	except Exception:
		pass


def condition_matches(condition, doc, owner: str | None = None) -> bool:
	"""Evaluate a field filter against ``doc`` (grammar: contract "Amendments 5").
	Raises ``ConditionError`` when ``condition`` is outside the grammar, or, when
	``owner`` is given, names a field that person may not read."""
	clauses = _clauses(condition)
	if owner:
		meta = frappe.get_meta(doc.doctype)
		for field, _tests in clauses:
			_check_field(meta, field, owner)
	return all(_test(f, op, operand, doc.get(f), doc) for f, tests in clauses for op, operand in tests)


def _clauses(condition) -> list[tuple[str, list]]:
	"""[(field, [(operator, operand)])], checked against the grammar."""
	if not isinstance(condition, dict):
		raise ConditionError("The condition must be a JSON object.")
	out = []
	for field, test in condition.items():
		if not isinstance(field, str) or not field.isidentifier():
			raise ConditionError(f"Field name not allowed: {field!r}")
		tests = test if isinstance(test, dict) else {"=": test}
		if not tests:
			raise ConditionError(f"No test for field {field}.")
		for op, operand in tests.items():
			if op not in OPERATORS:
				raise ConditionError(f"Operator not allowed: {op!r}")
			if op in ("in", "not in") and not isinstance(operand, list):
				raise ConditionError(f"{op} needs a list.")
		out.append((field, list(tests.items())))
	return out


READABLE_SYSTEM_FIELDS = ("name", "owner", "modified_by", "creation", "modified", "docstatus")
UNTESTABLE_TYPES = frozenset(
	("Password", "Table", "Table MultiSelect", "Section Break", "Column Break", "Tab Break", "HTML", "Button")
)


def _check_field(meta, field: str, owner: str) -> None:
	"""The field must be one ``owner`` can read, or a condition would leak its value
	through whether the routine fired."""
	if field in READABLE_SYSTEM_FIELDS:
		return
	df = meta.get_field(field)
	if not df or df.fieldtype in UNTESTABLE_TYPES or df.hidden or field.startswith("_"):
		raise ConditionError(f"Field not allowed: {field}")
	if (df.permlevel or 0) not in meta.get_permlevel_access("read", user=owner):
		raise ConditionError(f"Field not readable by the routine owner: {field}")


def validate_condition(doctype: str, condition, owner: str) -> None:
	"""Refuse a routine whose owner cannot read ``doctype``, or whose condition is not
	in the grammar or names a field the owner may not read. Raises ``frappe.ValidationError``."""
	from frappe import _

	if event_doctype_denied(doctype):
		frappe.throw(_("A routine cannot start from {0} records.").format(_(doctype)))
	if not frappe.has_permission(doctype, "read", user=owner):
		frappe.throw(_("You need read access to {0} to start a routine from it.").format(_(doctype)))
	if not condition or not str(condition).strip():
		return
	try:
		parsed = json.loads(condition) if isinstance(condition, str) else condition
		meta = frappe.get_meta(doctype)
		for field, _tests in _clauses(parsed):
			_check_field(meta, field, owner)
	except ConditionError as e:
		frappe.throw(_("The condition cannot be used: {0}").format(str(e)))
	except (TypeError, ValueError):
		frappe.throw(_("The condition must be a JSON object of field filters."))


def _test(field, op, operand, value, doc) -> bool:
	if op not in OPERATORS:
		raise ConditionError(f"Operator not allowed: {op!r}")
	if op == "changed":
		return bool(doc.has_value_changed(field)) == bool(operand)
	if op in ("in", "not in"):
		if not isinstance(operand, list):
			raise ConditionError(f"{op} needs a list.")
		found = any(_same(value, item) for item in operand)
		return found if op == "in" else not found
	if op == "=":
		return _same(value, operand)
	if op == "!=":
		return not _same(value, operand)
	if value is None:
		return False
	left, right = _comparable(value, operand)
	return {">": left > right, ">=": left >= right, "<": left < right, "<=": left <= right}[op]


def _same(value, operand) -> bool:
	if value is None or operand is None:
		return value in (None, "") and operand in (None, "")
	left, right = _comparable(value, operand)
	return left == right


def _comparable(value, operand):
	"""Both sides in one type: numbers, dates, or text. An empty field never orders."""
	if isinstance(value, bool):
		return cint(value), cint(operand)
	if isinstance(value, (int, float)) or type(value).__name__ == "Decimal":
		return flt(value), flt(operand)
	if isinstance(value, datetime):
		return value, get_datetime(operand)
	if isinstance(value, date):
		return value, getdate(operand)
	if isinstance(value, timedelta):
		return value, timedelta(seconds=flt(operand))
	return str(value), str(operand)


def _build_map() -> dict:
	"""{doctype: [routine dicts]} over enabled document-event routines."""
	# system context: every person's enabled routines; each fires as its own owner
	rows = frappe.get_all(
		DOCTYPE,
		filters={"enabled": 1, "trigger_type": "document_event", "event_doctype": ["is", "set"]},
		fields=["name", "routine_owner", "event_doctype", "event", "event_condition"],
		limit_page_length=0,
	)
	out: dict = {}
	for row in rows:
		out.setdefault(row.event_doctype, []).append(dict(row))
	return out


def _routine_map() -> dict:
	"""The cached map. Fails safe (an empty map, not cached) when the table is missing,
	because this runs on every save on the site."""
	cached = frappe.cache.get_value(MAP_KEY)
	if cached is None:
		try:
			cached = _build_map()
		except Exception:
			return {}
		frappe.cache.set_value(MAP_KEY, cached, expires_in_sec=MAP_TTL_SEC)
	return cached


def clear_cache() -> None:
	"""Drop the map now and again after commit (a rebuild in between would cache old rows)."""
	frappe.cache.delete_value(MAP_KEY)
	try:
		frappe.db.after_commit.add(lambda: frappe.cache.delete_value(MAP_KEY))
	except Exception:
		pass
