"""State reached starts (SLC-T2; apps design 7.2 D-A16, M-121).

A routine with ``trigger_type = "state_reached"`` names a record type (``event_doctype``)
and a filter (``event_condition``, the same grammar as record events, without
``changed``): "Sales Invoice where status = Overdue". ERPNext sets some states in bulk
with no document event, so a sweep looks every ``EVERY_MINUTES`` instead.

* New activity only: switching the routine on, or changing its record type or filter,
  records what matches at that moment (``_seen_now``) and starts nothing. A record that
  reaches the state a second later starts a run at the next sweep.
* Once per record per state: a run starts for a record that newly matches; it starts
  again only after the record left the state and came back (``trigger_state`` keeps the
  names that matched at the last sweep).
* As the owner: the records are listed with ``frappe.get_list`` as the routine owner,
  so a record the owner cannot read is never seen, never starts a run and is never named
  anywhere. The filter may name only fields the owner can read (``validate_condition``).
* Bounded: ``MAX_PER_TICK`` routines a tick, ``MAX_MATCHES`` records a routine. A filter
  that matches more starts nothing and tells the owner once a day.
* Every start goes through ``triggers._start`` (the door, the hourly cap, kept starts).
"""

from __future__ import annotations

import json
from datetime import timedelta

import frappe
from frappe import _
from frappe.utils import cint, now_datetime

from jarvis.agents import triggers

DOCTYPE = "Jarvis Routine"
KIND = "state_reached"
EVERY_MINUTES = 15
MAX_PER_TICK = 25
MAX_MATCHES = 500
MAX_ENABLED_PER_OWNER = 20
TOO_MANY = "more than 500 records are in that state, so it waits until fewer are"
NO_LONGER = "you can no longer use its filter or read these records"
# Security review finding 4: the state version of ``triggers.own_write_loop``.
SELF_STATE = (
	"This routine would start itself: step {0} makes a new {1}, and a new {1} can reach the "
	"state that starts it. Start it from another kind of record."
)


def filters_of(condition) -> list:
	"""The condition as ``get_list`` filters. Raises ``triggers.ConditionError`` for a
	condition outside the grammar, an empty one, or one that uses ``changed`` (a sweep sees
	no save, so nothing "changed")."""
	clauses = triggers._clauses(triggers.parse_condition(condition))
	if not clauses:
		raise triggers.ConditionError('Name the state, for example {"status": "Overdue"}.')
	out = []
	for field, tests in clauses:
		for op, operand in tests:
			if op == "changed":
				raise triggers.ConditionError("A state cannot use changed.")
			if operand is None and op in ("=", "!="):
				out.append([field, "is", "not set" if op == "=" else "set"])
			else:
				out.append([field, op, operand])
	return out


def validate(doc) -> None:
	"""The routine's save rules for this start. Raises ``frappe.ValidationError``."""
	if not doc.event_doctype:
		frappe.throw(_("Pick the kind of record whose state starts the routine."))
	if not doc.event_condition or not str(doc.event_condition).strip():
		frappe.throw(_('Name the state that starts the routine, like {"status": "Overdue"}.'))
	try:
		filters_of(doc.event_condition)
	except (triggers.ConditionError, TypeError, ValueError, RecursionError) as e:
		frappe.throw(_("The state cannot be used: {0}").format(str(e)))
	if not cint(doc.enabled):
		return
	triggers.validate_condition(doc.event_doctype, doc.event_condition, doc.routine_owner)
	steps = [row.as_dict() if hasattr(row, "as_dict") else row for row in doc.get("steps") or []]
	if (step := triggers.own_create_step(doc.event_doctype, steps)) is not None:
		frappe.throw(_(SELF_STATE).format(step, _(doc.event_doctype)))
	before = doc.get_doc_before_save()
	if before and cint(before.enabled) and before.trigger_type == KIND:
		return
	others = frappe.db.count(
		DOCTYPE,
		{
			"routine_owner": doc.routine_owner,
			"enabled": 1,
			"trigger_type": KIND,
			"name": ["!=", doc.name or ""],
		},
	)
	if others >= MAX_ENABLED_PER_OWNER:
		frappe.throw(
			_(
				"You can have {0} routines on that start when a record reaches a state. Switch one off first."
			).format(MAX_ENABLED_PER_OWNER)
		)


def refresh(doc) -> None:
	"""After a save: a switched-on routine (or one whose record type or filter changed)
	records what matches now and is swept soon; a routine that is off or no longer this kind is
	off the sweep. Server side only."""
	on = cint(doc.enabled) and doc.trigger_type == KIND
	before = doc.get_doc_before_save()
	fields = ("enabled", "trigger_type", "event_doctype", "event_condition")
	changed = not before or any(before.get(f) != doc.get(f) for f in fields)
	if not on:
		values = {"next_run_at": None, "trigger_state": None}
	elif changed:
		values = {"next_run_at": now_datetime(), "trigger_state": _seen_now(doc)}
	else:
		return
	frappe.db.set_value(DOCTYPE, doc.name, values, update_modified=False)
	doc.update(values)


def _seen_now(doc) -> str | None:
	"""The records in the state at switch on, as ``trigger_state``: old news that starts nothing.
	None when they cannot be listed or are too many: the first sweep then decides, as it tells the
	owner why. Never stops the save."""
	try:
		found = _matches(doc.event_doctype, filters_of(doc.event_condition), doc.routine_owner)
	except Exception:
		triggers._log_quietly(f"Routine state first look failed: {doc.name}", frappe.get_traceback())
		return None
	return None if len(found) > MAX_MATCHES else json.dumps({"seen": [r.name for r in found]})


def _matches(doctype: str, filters: list, owner: str) -> list:
	"""The records in the state that ``owner`` can read; one more than ``MAX_MATCHES`` at most."""
	from jarvis._session import impersonate

	with impersonate(owner):
		return frappe.get_list(
			doctype,
			filters=filters,
			fields=["name", "modified"],
			order_by="modified asc",
			limit_page_length=MAX_MATCHES + 1,
		)


def run_state_sweeps() -> None:
	"""Scheduler job, every 5 minutes: sweep the state routines that are due. The next
	sweep time moves first, so a crash or a second tick never sweeps one twice."""
	if triggers.triggers_off():
		return
	# system context (scheduler): every person's enabled state routines; each sweeps as its owner
	rows = frappe.get_all(
		DOCTYPE,
		filters={"enabled": 1, "trigger_type": KIND, "next_run_at": ["<=", now_datetime()]},
		fields=["name", "agent", "routine_owner", "event_doctype", "event_condition", "trigger_state"],
		order_by="next_run_at asc",
		limit_page_length=MAX_PER_TICK,
	)
	with triggers._keep_messages():
		for row in rows:
			frappe.db.set_value(
				DOCTYPE,
				row.name,
				"next_run_at",
				now_datetime() + timedelta(minutes=EVERY_MINUTES),
				update_modified=False,
			)
			try:
				sweep(row)
			except Exception:
				triggers._log_quietly(f"Routine state sweep failed: {row.name}", frappe.get_traceback())


def sweep(row) -> int:
	"""One routine: start a run for each record that newly matches; returns how many
	starts were asked for."""
	owner = row.routine_owner
	try:
		triggers.validate_condition(row.event_doctype, row.event_condition, owner)
		filters = filters_of(row.event_condition)
	except Exception:
		triggers.note_skipped(row.name, owner, NO_LONGER)
		return 0
	found = _matches(row.event_doctype, filters, owner)
	if len(found) > MAX_MATCHES:
		triggers.note_skipped(row.name, owner, TOO_MANY)
		return 0
	state = _state(row.trigger_state)
	names = [r.name for r in found]
	if state is None:
		_save(row.name, names)
		return 0  # nothing recorded at switch on: what is in the state now is old news
	seen = set(state)
	# Still in the state, and seen before: stays seen. A record that left is forgotten, so
	# coming back starts it again.
	kept = [n for n in names if n in seen]
	fresh = [r for r in found if r.name not in seen]
	asked = 0
	for record in fresh:
		context = {
			"dedupe_key": triggers.event_key(row.name, row.event_doctype, record.name, KIND, record.modified),
			"doctype": row.event_doctype,
			"docname": record.name,
			"event": KIND,
		}
		outcome = triggers._start(
			row.name, KIND, owner, context, pending_id=f"{row.event_doctype}\x00{record.name}\x00{KIND}"
		)
		if outcome not in (triggers.STARTED, triggers.HELD):
			break  # refused (paused, budget, kept list full): the rest wait for the next sweep
		kept.append(record.name)
		asked += 1
	_save(row.name, kept)
	return asked


def _state(raw) -> list | None:
	if not raw:
		return None
	try:
		value = json.loads(raw)
	except ValueError:
		return None
	seen = value.get("seen") if isinstance(value, dict) else None
	return [n for n in seen if isinstance(n, str)] if isinstance(seen, list) else None


def _save(routine: str, names: list) -> None:
	frappe.db.set_value(DOCTYPE, routine, "trigger_state", json.dumps({"seen": names}), update_modified=False)
