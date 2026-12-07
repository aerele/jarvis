"""Pending starts of a routine (SLC-T1; apps design 7.3 "One run at a time").

A routine runs one run at a time (``runner._claim_start``). An event that comes while
its routine still runs, or while the site already has ``max_active_runs`` routine runs
going (R14: trigger runs count against the site's chat cap), is kept here instead of
dropped: one row per routine and record and event (``pending_key``), so a record saved
ten times while the routine ran is kept once.

``drain`` (every minute) starts the oldest kept event of each routine that is free
again, one per routine per pass, through ``triggers._start`` and so through the same
door as any start (pause, draft agent, access, budget, hourly cap). Before it starts a
kept record event it checks again that the routine is on and that its owner can still
read the record. A start that is refused is dropped (the owner gets the daily note); a
row older than ``MAX_AGE_HOURS`` is dropped. At most ``MAX_PENDING`` rows per routine:
past that the owner is told once a day and the event is dropped, so a flood never grows
a backlog and never sends one notice per event.

System context: rows are inserted and deleted here only, and read only by this module.
"""

from __future__ import annotations

import hashlib
import json
from datetime import timedelta

import frappe
from frappe.query_builder.functions import Min
from frappe.utils import cint, now_datetime

PENDING = "Jarvis Routine Pending"
ROUTINE = "Jarvis Routine"
RUN = "Jarvis Routine Run"
MAX_PENDING = 50
MAX_AGE_HOURS = 24
MAX_ROUTINES_PER_PASS = 50
# R14 (ASSUMED): routine runs the site runs at once before trigger starts wait, as a
# multiple of the site's chat cap (``admission._max_inflight``, default 4).
RUNS_PER_CHAT_SLOT = 2
ACTIVE = ("queued", "running")
FULL = "too many starts came while it was still running, so some were skipped"
GONE = "the record it was started for is gone or you can no longer read it"


def pending_key(routine: str, pending_id: str) -> str:
	"""One key per routine and record and event. Hashed: the column holds 140 characters."""
	digest = hashlib.sha256(f"{routine}\x00{pending_id}".encode()).hexdigest()
	return f"{routine}:{digest[:64]}"


def max_active_runs() -> int:
	from jarvis.chat import admission

	return max(1, cint(admission._max_inflight())) * RUNS_PER_CHAT_SLOT


def site_busy() -> bool:
	"""True when the site already runs ``max_active_runs`` LIVE routine runs. A queued or
	running row with no progress for ``runner.STUCK_MINUTES`` (the reaper's own measure:
	``heartbeat_at``, else ``modified``) is not counted: a stuck or lost run must not hold
	every trigger of the site back until the reaper gets to it."""
	return live_runs() >= max_active_runs()


def live_runs() -> int:
	"""Queued or running routine runs with progress in the last ``runner.STUCK_MINUTES``."""
	from frappe.query_builder.functions import Count

	from jarvis.agents import runner

	cutoff = now_datetime() - timedelta(minutes=runner.STUCK_MINUTES)
	run = frappe.qb.DocType(RUN)
	fresh = (run.heartbeat_at >= cutoff) | (run.heartbeat_at.isnull() & (run.modified >= cutoff))
	# system context: a count over every person's runs; no row is returned
	rows = frappe.qb.from_(run).select(Count("*")).where(run.status.isin(list(ACTIVE)) & fresh).run()
	return int(rows[0][0] or 0)


def hold(routine: str, kind: str, owner: str, context: dict, pending_id: str) -> bool:
	"""Keep one start for later. True when it is kept (or was kept already); False when
	the routine already keeps ``MAX_PENDING`` (the owner is told once a day). Never raises
	into the caller (a person's save may be on the stack)."""
	from jarvis.agents import triggers

	try:
		key = pending_key(routine, pending_id)
		if frappe.db.exists(PENDING, {"pending_key": key}):
			return True
		if frappe.db.count(PENDING, {"routine": routine}) >= MAX_PENDING:
			triggers.note_skipped(routine, owner, FULL)
			return False
		savepoint = f"routine_pending_{frappe.generate_hash(length=8)}"
		frappe.db.savepoint(savepoint)
		doc = frappe.get_doc(
			{
				"doctype": PENDING,
				"routine": routine,
				"pending_key": key,
				"kind": kind,
				"event_at": now_datetime(),
				"context_json": json.dumps(context, default=str),
			}
		)
		doc.flags.from_triggers = True
		try:
			doc.insert(ignore_permissions=True)
		except (frappe.DuplicateEntryError, frappe.UniqueValidationError):
			frappe.db.rollback(save_point=savepoint)  # kept by a parallel save a moment ago
		return True
	except Exception:
		triggers._log_quietly(f"Routine start could not be kept: {routine}", frappe.get_traceback())
		return False


def forget(routine: str) -> None:
	"""Drop every kept start of ``routine`` (it was deleted, switched off, its start changed,
	or its web call secret was replaced)."""
	frappe.db.delete(PENDING, {"routine": routine})


def count(routine: str) -> int:
	return frappe.db.count(PENDING, {"routine": routine})


def drain() -> None:
	"""Scheduler job, every minute: start one kept event per free routine. One indexed
	query when nothing is kept."""
	from jarvis.agents import routine_ask, triggers

	if triggers.triggers_off():
		return
	# system context (scheduler): kept starts of every person's routines, each started as its owner
	Pending = frappe.qb.DocType(PENDING)
	first = Min(Pending.event_at).as_("first")
	rows = (
		frappe.qb.from_(Pending)
		.select(Pending.routine, first)
		.groupby(Pending.routine)
		.orderby(first)
		.limit(MAX_ROUTINES_PER_PASS)
		.run(as_dict=True)
	)
	if not rows:
		return
	# SE2: a start kept behind a waiting card must outlive the card (it ends after ``expire_hours``).
	age = max(MAX_AGE_HOURS, routine_ask.expire_hours() + 1)
	frappe.db.delete(PENDING, {"event_at": ["<", now_datetime() - timedelta(hours=age)]})
	with triggers._keep_messages():
		for row in rows:
			if site_busy():
				return
			try:
				_drain_one(row.routine)
			except Exception:
				triggers._log_quietly(f"Kept routine start failed: {row.routine}", frappe.get_traceback())


def _drain_one(routine: str) -> None:
	from jarvis.agents import runner, triggers
	from jarvis.chat import txn

	# The routine row first (the order of every start and of a new web call secret), then the
	# oldest kept start, read as committed now: a start a new secret or a start change dropped
	# a moment ago (``forget``, in that locked transaction) is gone here and never started.
	try:
		with txn.current_reads():
			runner._lock_routine(routine)
			head = frappe.db.get_value(
				PENDING,
				{"routine": routine},
				["name", "kind", "context_json", "pending_key"],
				order_by="event_at asc, creation asc",
				as_dict=True,
				for_update=True,
			)
	except frappe.QueryTimeoutError:
		return  # a start or a change holds the routine: the next pass tries again
	if not head:
		return
	row = frappe.db.get_value(ROUTINE, routine, ["routine_owner", "enabled", "trigger_type"], as_dict=True)
	if not row or not cint(row.enabled):
		forget(routine)  # deleted or switched off: what it kept is not replayed
		return
	if head.kind != row.trigger_type:
		# The routine starts another way now: a kept web call must never run steps that
		# were only allowed after it came (for example an update after a webhook).
		forget(routine)
		return
	if frappe.db.exists(RUN, {"routine": routine, "status": ["in", list(ACTIVE)]}):
		return  # still running: wait for the next pass
	try:
		context = json.loads(head.context_json or "{}")
	except ValueError:
		context = None
	if not isinstance(context, dict):
		frappe.db.delete(PENDING, {"name": head.name})
		return
	if not _record_readable(context, row.routine_owner):
		frappe.db.delete(PENDING, {"name": head.name})
		triggers.note_skipped(routine, row.routine_owner, GONE)
		return
	outcome = triggers._start(routine, head.kind, row.routine_owner, context, hold=False)
	if outcome != triggers.BUSY:
		frappe.db.delete(PENDING, {"name": head.name})


def _record_readable(context: dict, owner: str) -> bool:
	"""A kept record event still points at a record its owner may read (checked again
	now: access can change while it waits). Other starts carry no record."""
	doctype, name = context.get("doctype"), context.get("docname")
	if not doctype and not name:
		return True
	if not isinstance(doctype, str) or not isinstance(name, str):
		return False
	try:
		if not frappe.db.exists(doctype, name):
			return False
		return bool(frappe.has_permission(doctype, "read", doc=name, user=owner))
	except Exception:
		return False
