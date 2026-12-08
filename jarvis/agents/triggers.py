"""Triggers for routines: a schedule sweep and document events.

Both are system context: they pick enabled routines, then hand each one to
``jarvis.agents.runner.start`` as the routine's owner (``routine_owner``), never as
the person who saved the document and never as Administrator. The runner passes the
admission door and writes the run with a dedupe key (``context["dedupe_key"]``).

Routines ship off: only ``enabled = 1`` rows fire. Nothing here raises into a
user's save, and each sweep does a bounded amount of work.

SLC-T1: a start that finds its routine still running (or the site at its run cap, R14)
is kept in ``trigger_pending`` instead of dropped; ``on_cancel`` is an event; the site
config ``agents_triggers_off`` stops every trigger start; and a routine that would start
itself from its own write is refused when it is switched on (``own_write_loop``).

A document event does only plain reads inside the saver's transaction (map, pause, condition,
read check) and hands its starts to ``run_deferred_starts``, a job enqueued after the commit,
where the routine row is claimed (security review finding 1).
"""

from __future__ import annotations

import hashlib
import json
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import frappe
from frappe.utils import cint, flt, get_datetime, get_system_timezone, getdate, now_datetime

DOCTYPE = "Jarvis Routine"
MAX_PER_TICK = 25
EVENTS = ("after_insert", "on_update", "on_submit", "on_cancel")
# Site config switch (apps design 7.3 "Off switch"): every trigger start stops.
OFF_SWITCH = "agents_triggers_off"
# The job that starts a document event's routines after the saver's commit.
DEFERRED_JOB = "jarvis.agents.triggers.run_deferred_starts"


class Outcome(str):
	"""What ``_start`` did. True only for ``STARTED``, so ``if _start(...)`` still reads as
	"a run started" (a kept start has not started yet)."""

	def __bool__(self) -> bool:
		return str.__eq__(self, "started")


STARTED, HELD, BUSY, REFUSED = (Outcome(x) for x in ("started", "held", "busy", "refused"))
MAP_KEY = "jarvis:agent_routine_events"
MAP_TTL_SEC = 300
MAX_HOLIDAY_SKIPS = 366
OPERATORS = ("=", "!=", "in", "not in", ">", ">=", "<", "<=", "changed")
# A record a routine just wrote: its created and saved events start no routine for this long
# (SQ19: a submit or cancel, and a person's own later save, always pass; see ``touched``).
TOUCH_KEY = "jarvis:agent_routine_touch:{doctype}:{name}"
TOUCH_TTL_SEC = 120
QUIET_EVENTS = ("after_insert", "on_update")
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
		# High-volume system rows: a routine on one of these would run on every tick of the site.
		"Prepared Report",
		"Integration Request",
		"Webhook Request Log",
		"Energy Point Log",
		"View Log",
		"Deleted Document",
		"Submission Queue",
		"Email Flag Queue",
		"Unhandled Email",
		"RQ Job",
		"Error Snapshot",
		"Data Import Log",
		"Notification Settings",
		"Session Default",
	)
)
# Limits on what every save on the site has to read and weigh.
MAX_CONDITION_BYTES = 4096
MAX_LIST_ITEMS = 100
MAX_DEPTH = 3  # {field: {operator: [values]}}: two dict levels and the list
MAX_ENABLED_EVENT_ROUTINES = 20
# Error Log and owner notices are throttled so a broken routine cannot flood either.
LOG_KEY = "jarvis:agent_trigger_log:{key}"
LOG_TTL_SEC = 3600
NOTE_KEY = "jarvis:agent_trigger_note:{routine}:{day}"
NOTE_TTL_SEC = 86400


class ConditionError(ValueError):
	"""The event condition is not in the grammar. The routine does not fire."""


def triggers_off() -> bool:
	"""The site config ``agents_triggers_off`` (a plain conf read, no query)."""
	return bool(cint(frappe.conf.get(OFF_SWITCH)))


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
	if triggers_off():
		return
	# system context (scheduler): reads every person's enabled routines, runs each as its owner
	rows = frappe.get_all(
		DOCTYPE,
		filters={"enabled": 1, "trigger_type": "schedule", "next_run_at": ["<=", now_datetime()]},
		fields=["name", "routine_owner", "cron", "timezone", "skip_holidays", "holiday_list", "next_run_at"],
		order_by="next_run_at asc",
		limit_page_length=MAX_PER_TICK,
	)
	with _keep_messages():
		for row in rows:
			_start_slot(row)


@contextmanager
def _keep_messages():
	"""``frappe.throw`` queues its text in ``frappe.message_log`` before it raises. A start
	that was refused and swallowed here must not show that text to whoever is saving a
	document (or to the next request), so the log is cut back to its length on entry."""
	before = len(getattr(frappe.local, "message_log", None) or [])
	try:
		yield
	finally:
		log = getattr(frappe.local, "message_log", None)
		if log is not None and len(log) > before:
			del log[before:]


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
	key = slot_key(row.name, slot)
	_start(row.name, "schedule", row.routine_owner, {"dedupe_key": key, "slot": str(slot)}, pending_id=key)


def _start(
	routine: str,
	trigger: str,
	run_user: str,
	context: dict,
	*,
	hold: bool = True,
	pending_id: str | None = None,
) -> str:
	"""Start one run of ``routine`` as ``run_user`` (its owner); returns ``STARTED``,
	``HELD``, ``BUSY`` or ``REFUSED``. A refusal or any error is logged and never stops the
	caller.

	With ``hold`` (every live trigger), a start that finds the routine still running, or
	the site at its run cap (``trigger_pending.site_busy``, R14), is kept for later
	(``trigger_pending.hold``, keyed by ``pending_id``) instead of dropped. A schedule slot
	whose own routine still runs is skipped, as before: the next slot comes anyway."""
	from jarvis.agents import runner, trigger_pending

	if triggers_off():
		return REFUSED
	context = dict(context or {})
	pending_id = pending_id or str(context.get("dedupe_key") or "")
	if hold and pending_id and trigger_pending.site_busy():
		return HELD if trigger_pending.hold(routine, trigger, run_user, context, pending_id) else REFUSED
	frappe.db.savepoint("agent_trigger_start")
	try:
		# The run is stored with its true kind (``runner.TRIGGERS``); the runner refuses every
		# kind but "Run now" and a dry run on a routine that is switched off.
		runner.start(routine, trigger=trigger, run_user=run_user, context=context)
		return STARTED
	except runner.RoutineBusy as busy:
		frappe.db.rollback(save_point="agent_trigger_start")
		if hold and pending_id and trigger != "schedule":
			kept = trigger_pending.hold(routine, trigger, run_user, context, pending_id)
			if kept and isinstance(busy, runner.WaitingCard):
				# SE2: after the rollback above, or the notice would go with it. Once per card.
				from jarvis.agents import routine_ask

				routine_ask.tell_held(routine, run_user, busy.run)
			return HELD if kept else REFUSED
		# The routine is still running its last start: skip this one, no notice to anyone.
		frappe.logger("jarvis.agents").info(f"Routine {routine} is busy: {trigger} start skipped")
		return BUSY
	except (frappe.ValidationError, frappe.PermissionError) as e:
		frappe.db.rollback(save_point="agent_trigger_start")
		if _rate_refusal(e):
			# The routine's hourly start cap (or its counter is down): the event waits
			# instead of being lost; a kept start is tried again by the drain.
			if not hold:
				return BUSY
			if pending_id and trigger != "schedule":
				kept = trigger_pending.hold(routine, trigger, run_user, context, pending_id)
				return HELD if kept else REFUSED
		note_skipped(routine, run_user, _plain(e))
	except Exception:
		frappe.db.rollback(save_point="agent_trigger_start")
		_log_quietly(f"Routine start failed: {routine}", frappe.get_traceback())
	return REFUSED


def _rate_refusal(exc: BaseException) -> bool:
	"""The runner's hourly cap refusal (``TOO_OFTEN``) or its counter being down
	(``NO_COUNT``). Matched by sentence until the runner raises a typed error (OPEN)."""
	from frappe import _

	from jarvis.agents import runner

	text = _plain(exc)
	return any(text == _plain(_(sentence)) for sentence in (runner.TOO_OFTEN, runner.NO_COUNT))


def _plain(exc: BaseException) -> str:
	"""One short sentence of a refusal, tags and line breaks removed."""
	text = " ".join(frappe.utils.strip_html_tags(str(exc)).split())
	return text[:200] or "it was refused"


def note_skipped(routine: str, owner: str, reason: str) -> None:
	"""Tell the OWNER, once per routine per day, that a start did not happen. The person
	saving the document never sees it. Never raises."""
	try:
		day = now_datetime().strftime("%Y%m%d")
		key = NOTE_KEY.format(routine=routine, day=day)
		if frappe.cache.get_value(key, expires=True):
			return
		frappe.cache.set_value(key, 1, expires_in_sec=NOTE_TTL_SEC)
		title = frappe.db.get_value(DOCTYPE, routine, "title") or routine
		reason = str(reason).strip().rstrip(".")
		from frappe import _

		frappe.get_doc(
			{
				"doctype": "Notification Log",
				"for_user": owner,
				"type": "Alert",
				"subject": frappe.utils.escape_html(
					_("Your routine {0} did not start: {1}.").format(title, reason)[:140]
				),
			}
		).insert(ignore_permissions=True)
	except Exception:
		pass


def refresh_schedule(doc) -> None:
	"""Keep ``next_run_at`` right after a routine saves: set when a schedule routine is
	on and was just enabled or its schedule changed, cleared otherwise. Server side only."""
	if doc.trigger_type == "state_reached":
		from jarvis.agents import trigger_state

		trigger_state.refresh(doc)  # its sweep time and what it saw (SLC-T2)
		return
	if doc.trigger_type == "app_event":
		from jarvis.agents import trigger_apps

		trigger_apps.refresh(doc)  # its poll time, cursor and seen ids (SLC-T4)
		return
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
	"""``doc_events "*"`` hook for after_insert, on_update, on_submit and on_cancel. One
	cached map read for a doctype with no routines (none at all with the site's trigger
	switch off). Never raises into the save."""
	try:
		if triggers_off():
			return
		flags = frappe.local.flags
		if method not in EVENTS or flags.in_agent_routine or flags.in_agent_trigger:
			return
		if flags.in_install or flags.in_patch or flags.in_migrate or flags.in_import:
			return
		routines = _routine_map().get(doc.doctype)
		if not routines or event_doctype_denied(doc.doctype):
			return
		if touched(doc.doctype, doc.name, method, doc.get("modified")):
			return
		if not any(event == method for _name, _owner, event in routines) or _paused():
			return
		flags.in_agent_trigger = True
		try:
			with _keep_messages():
				starts = [
					start
					for name, owner, event in routines
					if event == method and (start := _fire_for_doc(name, owner, doc, method))
				]
		finally:
			flags.in_agent_trigger = False
		if starts:
			_defer_starts(starts)
	except Exception:
		_log_quietly(f"Routine document event failed: {getattr(doc, 'doctype', '')}")


def _paused() -> bool:
	"""The site's "Pause all agents" switch (one plain read of a single value). A paused
	site starts nothing from a save; the door checks it again in the deferred start."""
	from jarvis.chat import user_agents

	return user_agents.is_paused()


def _defer_starts(starts: list[dict]) -> None:
	"""Hand the starts of one document event to a job that runs only AFTER the saver's
	transaction commits (security review finding 1). A save never takes a routine row lock
	(``runner._claim_start``) or does the door, budget and hourly-cap work inside the saver's
	transaction, so other people's saves never queue on a routine row. A save that rolls back
	enqueues nothing: Frappe drops ``after_commit`` work on rollback (``Database.rollback``).
	One job per event, however many routines listen."""
	frappe.enqueue(
		DEFERRED_JOB,
		queue="short",
		enqueue_after_commit=True,
		starts=starts,
	)


def run_deferred_starts(starts: list[dict]) -> None:
	"""Background job (after the saver's commit): start each routine a document event
	picked, through ``_start`` as the routine owner, so the routine row is claimed here,
	in this job's own transaction. A busy routine keeps the start (``trigger_pending``),
	a refusal tells the owner (``note_skipped``) and any error is logged (``_start``)
	exactly as a start inside the save did before. An event whose save did not last (rolled
	back to a savepoint, so the record or that version of it is not there) starts nothing."""
	if triggers_off():
		return
	flags = frappe.local.flags
	flags.in_agent_trigger = True
	try:
		with _keep_messages():
			for start in starts or []:
				_run_deferred(start)
	finally:
		flags.in_agent_trigger = False


def _run_deferred(start: dict) -> None:
	routine = str(start.get("routine") or "")
	try:
		context = dict(start["context"])
		if not _event_lasted(context.get("doctype"), context.get("docname"), start.get("modified")):
			return
		_start(routine, "document_event", start["owner"], context, pending_id=start["pending_id"])
	except Exception:
		_log_quietly(f"Routine start failed: {routine}", frappe.get_traceback())


def _event_lasted(doctype, name, modified) -> bool:
	"""True when the saved version the event came from is in the database now: the record
	exists and its ``modified`` is that version or a later one. False for a record whose
	save was rolled back (to a savepoint: a full rollback never enqueues the job)."""
	if not isinstance(doctype, str) or not isinstance(name, str | int) or name in ("", None):
		return False  # a name may be a number (autoincrement doctypes)
	current = frappe.db.get_value(doctype, name, "modified")
	if current is None:
		return False
	if not modified:
		return True
	return get_datetime(current) >= get_datetime(modified)


def event_doctype_denied(doctype: str) -> bool:
	"""True for a document type whose events may not start a routine: a Jarvis module
	type or one of ``DENIED_EVENT_DOCTYPES`` (File is allowed)."""
	if doctype in DENIED_EVENT_DOCTYPES:
		return True
	try:
		meta = frappe.get_meta(doctype)
	except frappe.DoesNotExistError:
		return True
	# Child rows and single documents are not records a person saves one by one.
	return meta.module == "Jarvis" or bool(meta.istable) or bool(meta.issingle)


def mark_touched(doctype: str, name: str) -> None:
	"""A routine wrote this record: remember the version it wrote (the record's
	``modified`` now, in the write's own transaction) for ``TOUCH_TTL_SEC``, so the echo of
	that write does not start routines again (``touched``)."""
	try:
		version = _version(frappe.db.get_value(doctype, name, "modified")) or 1
		frappe.cache.set_value(
			TOUCH_KEY.format(doctype=doctype, name=name), version, expires_in_sec=TOUCH_TTL_SEC
		)
	except Exception:
		_log_quietly("Routine touch mark failed")


def touched(doctype: str, name, method: str | None = None, modified=None) -> bool:
	"""True when an event on a record a routine just wrote must start nothing (SQ19).

	Quiet, for ``TOUCH_TTL_SEC`` after the routine's write: its created and saved events
	(``QUIET_EVENTS``), whether they come back in the same job or through a later job.
	Never quiet:

	* a submit or a cancel. A routine never submits or cancels (M-122), so that is always a
	  person: the owner submitting a draft the routine made starts the next routine.
	* a person's own later save: an event from a web request (``_person_request``) on a
	  newer version than the one the routine wrote.

	The routine owner is also the person who submits, so who saved cannot tell the two
	apart; the event kind, the version and where the save came from do. ``method=None``
	asks only whether the mark is there."""
	if method is not None and method not in QUIET_EVENTS:
		return False
	try:
		# expires=True: read Redis every time, never this request's local copy
		mark = frappe.cache.get_value(TOUCH_KEY.format(doctype=doctype, name=name), expires=True)
	except Exception:
		return False
	if not mark:
		return False
	if method is None or not isinstance(mark, str) or modified is None:
		return True
	return not (_person_request() and _version(modified) != mark)


def _version(modified) -> str:
	"""A record's ``modified`` as one comparable text, from a datetime or a string."""
	if not modified:
		return ""
	try:
		return str(get_datetime(modified))
	except Exception:
		return str(modified)


def _person_request() -> bool:
	"""True inside a web request (a person in Desk, the SPA, or an API client) that is not
	an agent's tool call (``jarvis.api.call_tool`` is a web request too), False in a
	background job, where a routine's writes and their follow-up saves run. ASSUMED beyond
	the owner's SQ19 decision, which only lets submit and cancel through."""
	if getattr(frappe.local, "request", None) is None:
		return False
	from jarvis.tools.registry import in_tool_dispatch

	return not in_tool_dispatch()


def _fire_for_doc(name: str, owner: str, doc, method: str) -> dict | None:
	"""One routine from the cached map: the start to hand to ``run_deferred_starts``, or
	None. Only plain reads here (this runs inside the saver's transaction): the row is read
	fresh (one query), so a routine switched off, retyped or changed since the map was built
	does not start, and the condition is read here, never held in the cache. The condition
	is checked here because ``changed`` needs the record as it was before this save."""
	try:
		row = frappe.db.get_value(
			DOCTYPE,
			name,
			["enabled", "trigger_type", "event_doctype", "event", "event_condition", "routine_owner"],
			as_dict=True,
		)
		if (
			not row
			or not cint(row.enabled)
			or row.trigger_type != "document_event"
			or row.event_doctype != doc.doctype
			or row.event != method
			or row.routine_owner != owner
		):
			return None
		# Read access BEFORE the condition (security review finding 3): a condition tested on a
		# record the owner cannot read would tell them, through the notice, that such a record
		# was saved. Losing the whole document type is told once a day; one record they may
		# not read is skipped without a word.
		if not frappe.has_permission(doc.doctype, "read", user=owner):
			note_skipped(name, owner, "you can no longer read these records")
			return None
		if not frappe.has_permission(doc.doctype, "read", doc=doc, user=owner):
			return None
		if not _condition_ok(name, owner, row.event_condition, doc):
			return None
		context = {
			"dedupe_key": event_key(name, doc.doctype, doc.name, method, doc.modified),
			"doctype": doc.doctype,
			"docname": doc.name,
			"event": method,
		}
		return {
			"routine": name,
			"owner": owner,
			"context": context,
			# Kept once per record and event while the routine is busy (apps design 7.3).
			"pending_id": f"{doc.doctype}\x00{doc.name}\x00{method}",
			"modified": str(doc.modified) if doc.get("modified") else None,
		}
	except Exception:
		_log_quietly(f"Routine document event failed: {name}")
		return None


def event_key(routine: str, doctype: str, name: str, method: str, modified) -> str:
	"""The run's dedupe key for one document event. A record name can be long, and the
	column holds 140 characters, so the parts are hashed."""
	digest = hashlib.sha256("\x00".join((doctype, str(name), method, str(modified))).encode()).hexdigest()
	return f"{routine}:{digest}"


def _condition_ok(routine: str, owner: str, raw, doc) -> bool:
	"""True when there is no condition or it matches. A condition that does not parse
	fails closed: the routine does not fire, the owner is told once a day and the
	reason goes to the Error Log (once an hour)."""
	if not raw or not str(raw).strip():
		return True
	try:
		return condition_matches(parse_condition(raw), doc, owner)
	except (ConditionError, TypeError, ValueError, RecursionError) as e:
		_log_quietly(f"Routine condition not understood: {routine}", str(e))
		note_skipped(routine, owner, "its condition cannot be used any more")
		return False


def _log_quietly(title: str, message: str | None = None) -> None:
	"""Error Log row, at most one per title per hour: a broken routine would otherwise
	write a row inside every saver's transaction. Never raises."""
	try:
		key = LOG_KEY.format(key=hashlib.sha256(title.encode()).hexdigest()[:32])
		if frappe.cache.get_value(key, expires=True):
			return
		frappe.cache.set_value(key, 1, expires_in_sec=LOG_TTL_SEC)
		frappe.log_error(title=title[:140], message=message)
	except Exception:
		pass


def parse_condition(raw):
	"""The condition as a dict, or ``ConditionError``: at most ``MAX_CONDITION_BYTES``,
	``MAX_LIST_ITEMS`` per list, ``MAX_DEPTH`` levels of nesting, and plain JSON."""
	if isinstance(raw, str):
		if len(raw.encode("utf-8")) > MAX_CONDITION_BYTES:
			raise ConditionError("The condition is too long (4 KB at most).")
		try:
			value = json.loads(raw)
		except RecursionError:
			raise ConditionError("The condition is nested too deeply.") from None
		except (TypeError, ValueError):
			raise ConditionError("The condition must be JSON.") from None
	else:
		value = raw
		try:
			if len(json.dumps(value).encode("utf-8")) > MAX_CONDITION_BYTES:
				raise ConditionError("The condition is too long (4 KB at most).")
		except (TypeError, ValueError, RecursionError):
			raise ConditionError("The condition must be JSON.") from None
	_check_shape(value)
	if not isinstance(value, dict):
		raise ConditionError("The condition must be a JSON object.")
	return value


def _check_shape(value) -> None:
	stack = [(value, 1)]
	while stack:
		item, depth = stack.pop()
		if isinstance(item, (dict, list)) and depth > MAX_DEPTH:
			raise ConditionError("The condition is nested too deeply.")
		if isinstance(item, list):
			if len(item) > MAX_LIST_ITEMS:
				raise ConditionError("A list in the condition can hold 100 values at most.")
			stack.extend((v, depth + 1) for v in item)
		elif isinstance(item, dict):
			stack.extend((v, depth + 1) for v in item.values())


def condition_matches(condition, doc, owner: str | None = None) -> bool:
	"""Evaluate a field filter against ``doc`` (grammar: contract "Amendments 5").
	Raises ``ConditionError`` when ``condition`` is outside the grammar, or, when
	``owner`` is given, names a field that person may not read."""
	clauses = _clauses(condition)
	meta = frappe.get_meta(doc.doctype) if doc.get("doctype") else None
	for field, tests in clauses if meta else []:
		if owner:
			_check_field(meta, field, owner)
		_check_operands(meta, field, tests)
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
	through whether the routine fired. A masked field (Frappe v16 ``mask``) counts as
	unreadable unless ``owner`` has the mask right at its permlevel: Frappe shows such a
	person only a masked value, so a test of the real one would leak it the same way.
	Checked for ``owner`` here, never through ``meta.get_masked_fields`` (that one reads the
	session user). On a Frappe without masking ``df.mask`` is never set and this is a no-op."""
	if field in READABLE_SYSTEM_FIELDS:
		return
	df = meta.get_field(field)
	# The active workflow's state field is hidden on the form (Frappe makes it so) but shown
	# as the record's status, so it may be tested; its permlevel is still checked below.
	hidden = df and df.hidden and field != workflow_state_field(meta.name)
	if not df or df.fieldtype in UNTESTABLE_TYPES or hidden or field.startswith("_"):
		raise ConditionError(f"Field not allowed: {field}")
	level = df.permlevel or 0
	if level not in meta.get_permlevel_access("read", user=owner):
		raise ConditionError(f"Field not readable by the routine owner: {field}")
	if df.get("mask") and level not in meta.get_permlevel_access("mask", user=owner):
		raise ConditionError(f"Field not readable by the routine owner: {field}")


def workflow_state_field(doctype: str | None) -> str | None:
	"""The state field of ``doctype``'s active workflow, else None (Frappe's cached lookup)."""
	from frappe.model.workflow import get_workflow_name, get_workflow_state_field

	name = get_workflow_name(doctype) if doctype else None
	return get_workflow_state_field(name) if name else None


NUMBER_TYPES = frozenset(("Int", "Long Int", "Float", "Currency", "Percent", "Rating", "Duration", "Check"))
DATE_TYPES = frozenset(("Date", "Datetime", "Time"))
_SYSTEM_KINDS = {
	"creation": "date",
	"modified": "date",
	"docstatus": "number",
}


def _field_kind(meta, field: str) -> str:
	if field in _SYSTEM_KINDS:
		return _SYSTEM_KINDS[field]
	df = meta.get_field(field)
	if df is None:
		return "text"
	if df.fieldtype in NUMBER_TYPES:
		return "check" if df.fieldtype == "Check" else "number"
	if df.fieldtype in DATE_TYPES:
		return "date"
	return "text"


def _check_operands(meta, field: str, tests: list) -> None:
	"""Every operand has the type its field holds: a number for a number field, a date
	text for a date field, text or a number for the rest. A list, a dict or a bool in
	the wrong place is a ``ConditionError`` (no fire), never a silent compare."""
	kind = _field_kind(meta, field)
	for op, operand in tests:
		if op == "changed":
			if not isinstance(operand, bool):
				raise ConditionError(f"changed needs true or false for {field}.")
			continue
		for item in operand if op in ("in", "not in") else [operand]:
			if not _operand_ok(kind, item, nullable=op in ("=", "!=")):
				raise ConditionError(f"The value for {field} does not fit the field type.")


def _operand_ok(kind: str, value, *, nullable: bool = False) -> bool:
	if value is None:
		return nullable
	if isinstance(value, (list, dict)):
		return False
	if kind == "check":
		return isinstance(value, bool) or (isinstance(value, int) and value in (0, 1))
	if isinstance(value, bool):
		return False
	if kind == "number":
		if isinstance(value, (int, float)):
			return True
		try:
			float(value)
		except (TypeError, ValueError):
			return False
		return True
	if kind == "date":
		if not isinstance(value, str):
			return False
		try:
			with _keep_messages():
				get_datetime(value)
		except Exception:
			return False
		return True
	return isinstance(value, (str, int, float))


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
		parsed = parse_condition(condition)
		meta = frappe.get_meta(doctype)
		for field, tests in _clauses(parsed):
			_check_field(meta, field, owner)
			_check_operands(meta, field, tests)
	except ConditionError as e:
		frappe.throw(_("The condition cannot be used: {0}").format(str(e)))
	except (TypeError, ValueError, RecursionError):
		frappe.throw(_("The condition must be a JSON object of field filters."))


# A routine that would start itself (apps design 7.3 "Loop guard", SLC-T1).
SELF_UPDATE = (
	"This routine would start itself: step {0} changes the {1} records it starts from. Add a "
	'condition on a field it does not change, like {{"status": {{"changed": true}}}}.'
)
SELF_CREATE = (
	"This routine would start itself: step {0} makes a new {1} each time a {1} is saved. "
	"Start it from another kind of record."
)
_CREATES = ("erp.create_draft", "erp.upsert")
_UPDATES = ("erp.update",)


def own_write_loop(doctype: str, event: str, condition, steps) -> str | None:
	"""The sentence that refuses a document-event routine that would start itself, else
	None. Checked when the routine is switched on (and on every save while on):

	* a step that creates a record of ``doctype`` on ``after_insert`` or ``on_update``
	  (each new record would start it again);
	* a step that updates records of ``doctype`` on ``on_update``, unless the condition
	  has ``{"changed": true}`` on a field no such step sets.

	``on_submit`` and ``on_cancel`` never loop: a routine never submits or cancels (M-122).
	The runner's in-step flag and the quiet window (``touched``) still stand behind this."""
	from jarvis.agents import step_registry

	if event not in ("after_insert", "on_update") or not doctype:
		return None
	guard = _changed_fields(condition)
	for row in step_registry.ordered(steps or []):
		params = step_registry.params_of(row) or {}
		if params.get("doctype") != doctype:
			continue
		step, no = row.get("step"), row.get("step_no")
		if step in _CREATES:
			return SELF_CREATE.format(no, doctype)
		if step in _UPDATES and event == "on_update" and not (guard - _written_fields(params)):
			return SELF_UPDATE.format(no, doctype)
	return None


def own_create_step(doctype: str, steps) -> int | None:
	"""The number of the first step that makes a new record of ``doctype`` (``erp.create_draft``
	or ``erp.upsert``), else None. A routine that starts when a ``doctype`` record reaches a
	state would start again on such a record (``trigger_state.validate``)."""
	from jarvis.agents import step_registry

	if not doctype:
		return None
	for row in step_registry.ordered(steps or []):
		params = step_registry.params_of(row) or {}
		if row.get("step") in _CREATES and params.get("doctype") == doctype:
			return row.get("step_no")
	return None


def _changed_fields(condition) -> set:
	"""Fields the condition tests with ``{"changed": true}``."""
	if not condition or not str(condition).strip():
		return set()
	try:
		clauses = _clauses(parse_condition(condition))
	except (ConditionError, TypeError, ValueError, RecursionError):
		return set()
	return {field for field, tests in clauses if ("changed", True) in tests}


def _written_fields(params: dict) -> set:
	written = set()
	fields = params.get("fields")
	if isinstance(fields, list):
		written |= {f for f in fields if isinstance(f, str)}
	for key in ("defaults", "from_write"):
		if isinstance(params.get(key), dict):
			written |= set(params[key])
	return written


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
	"""{doctype: [(routine name, owner, event)]} over enabled document-event routines.
	No condition text: the map is read on every save on the site, so it stays small, and
	a condition is read from the routine's own row when its doctype and event match."""
	# system context: every person's enabled routines; each fires as its own owner
	rows = frappe.get_all(
		DOCTYPE,
		filters={"enabled": 1, "trigger_type": "document_event", "event_doctype": ["is", "set"]},
		fields=["name", "routine_owner", "event_doctype", "event"],
		limit_page_length=0,
	)
	out: dict = {}
	for row in rows:
		out.setdefault(row.event_doctype, []).append((row.name, row.routine_owner, row.event))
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
