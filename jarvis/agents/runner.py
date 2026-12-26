"""The routine runner: start, execute, prepare the changes, ask, resume, retry and the reaper.

Identity (spec section 4, Review Focus 3): every step runs under ``impersonate`` as
the run person, who is always the routine's owner (a shared user runs their own copy,
never the owner's routine). Writes run as that owner, with their permissions, and only
what the saved write steps say (M-102, Amendments 35).

Before its first write step a run prepares every change (``steps.plan.build``, the
"Prepare the changes" run step). A routine set to "Ask me first" (``ask_first``, read
fresh at that moment) then waits for the owner's one answer (``routine_ask``); one set to
"Run by itself" writes at once.

Never twice: a run started with a dedupe key exists once (unique index), and every
item a write step commits leaves a key ``<step_no>:<item>`` in the run's
``state_json`` in the same transaction as the write. A retry is a NEW run that copies
the old run's state (outputs before the failed step, the committed keys, the step
list) and starts at the failed step, so a committed item is never written again.

The run keeps a copy of the routine's steps (``__steps__``) from its start, so an edit
to the routine never changes what an approved run writes.

Run and run step rows are written in system context (``frappe.db`` and
``insert(ignore_permissions=True)``) after the owner and ``may_use`` checks, as the
contract's "Write paths" allows. The job commits after each step: the run status and
state must be on disk before the next external call (a model call, an email), so a
crash never repeats a write and the reaper sees progress.

What ``tools.registry.dispatch`` skips compared with ``api._run_tool``, and what this
runner does instead:

* ``tool_refusal`` (agent tool list): ``step_registry.check_steps`` at save, at start
  and at retry; ``step_registry.refused_tool`` at every execute and resume.
* The confirm card: the saved routine is the person's confirmation (its save card); with
  "Ask me first" the run asks once more before it writes (``routine_ask``).
* The write-risk guard (structure refused, sensitive records, no-commit fence): writes
  go through ``api.dispatch_confirmed(..., uncarded=True)``, which runs it.
* Error envelope, the write's savepoint, the audit line, the Agent Write row
  (provenance ``approval`` after an answer, else ``auto_apply``; name = run) and the
  activity events: reads go through
  ``api._dispatch_and_wrap``, writes through ``dispatch_confirmed`` (which calls it).
* The statement time limit of agent reads: ``api._agent_read_time_limit``.
* ``impersonate``: every step.
* Not needed (no conversation): shared chat permits, File Box held writes, armed
  macro, auto mode and skill autorun, preview, the wiki switch (no wiki step), the
  connector safe-read check (no connector step in v1), chat telemetry, and the result
  budget (a step returns at most ``max_items`` rows).
"""

from __future__ import annotations

import json
import time
from datetime import timedelta

import frappe
from frappe import _
from frappe.utils import cint, now_datetime

from jarvis.agents import (
	access,
	agent_wait,
	door,
	error_words,
	outside_text,
	routine_ask,
	routine_store,
	run_reply,
	step_registry,
	task_changes,
)
from jarvis.agents import steps as S
from jarvis.agents.steps import (
	agent_ask,
	agent_task,
	app,
	app_act,
	code,
	erp,
	files,
	flow,
	placeholders,
	plan,
	report,
	think,
	trial,
	when,
)
from jarvis.chat import txn, user_agents

ROUTINE = "Jarvis Routine"
ROUTINE_STEP = "Jarvis Routine Step"
RUN = "Jarvis Routine Run"
RUN_STEP = "Jarvis Routine Run Step"
APPROVAL = "Jarvis Approval Request"
# "dry_run" is "Try it" (SLC-RC2, step library 1g): the run stops before its first write.
DRY_RUN = "dry_run"
MANUAL = "manual"
# How a routine starts by itself (the Run's ``trigger`` is the true kind, never a stand-in).
AUTOMATIC = ("schedule", "document_event", "state_reached", "webhook", "app_event")
TRIGGERS = (MANUAL, *AUTOMATIC, DRY_RUN)
# SE2: the starts that wait for an open card instead of replacing it (all but "schedule").
KEPT_BY_CARD = tuple(t for t in AUTOMATIC if t != "schedule")
STUCK_MINUTES = 30
EXPIRE_DAYS = 7
REAP_LIMIT = 200
# Starts per routine per clock hour (Redis counter, kept by the 5-minute cache clear).
MAX_STARTS_PER_HOUR = 30
STARTS_KEY = "jarvis:agent_routine_starts:{routine}:{hour}"
STARTS_TTL_SEC = 3600
# 60 model calls of up to two minutes each, plus the ERP steps and their waits.
JOB_TIMEOUT_S = 3 * 3600
MAX_OUTPUT_CHARS = 60_000
NOT_FOUND = "Routine not found."
RUN_NOT_FOUND = "Run not found."
BUSY = "This routine is already running. Wait for it to finish, or stop it first."
TOO_OFTEN = "This routine started too many times in the last hour. Try again later."
NO_COUNT = "Jarvis cannot check this routine's starts right now. Try again in a minute."
EXPIRED = "Nobody acted on this run for 7 days, so it stopped."
RUN_LOST = "The run was stopped while this step ran, so nothing more was written."
HANDLERS = {
	"erp.list": erp.erp_list,
	"erp.get": erp.erp_get,
	"erp.report": report.erp_report,
	"think.json": think.think_json,
	"check.rule": flow.check_rule,
	"check.exists": flow.check_exists,
	"code.method": code.code_method,
	"app.read": app.app_read,
	"file.read": files.file_read,
	"erp.create_draft": erp.create_draft,
	"erp.update": erp.update,
	"erp.send_email": erp.send_email,
	"erp.upsert": erp.upsert,
	"app.act": app_act.act,
	"agent.task": agent_task.agent_task,
	"agent.ask": agent_ask.agent_ask,
	"notify.owner": flow.notify_owner,
}
NOT_APPROVER = "Only the routine owner can approve this run."
NOT_OWNER = "Only the routine owner can make its changes."
# The run step that prepares every change before the first write (not a saved step type).
PREPARE = "prepare"
PREPARE_LABEL = "Prepare the changes"
PREPARE_SPEC = step_registry.StepSpec(PREPARE, "prepare", PREPARE_LABEL, {}, "object")
NOTHING = "Nothing to change."
LOST_ACCESS = "The run person cannot use this agent now, so the run stopped."
APPROVER_LOST = "The approver cannot use this agent now, so the run stopped."
NO_APPROVAL = "This step needs an approval first."
STUCK = "The run stopped responding."
REJECTED = "The approval was rejected, so the run stopped."
DISMISSED = "The approval was dismissed, so the run stopped."
STOPPED = "You stopped this run."
# SLC-RC2: how a dry run ends, then what it would have done.
TEST_DONE = "This was a test. Nothing was changed."
TEST_NOT_WRITTEN = "A test run never writes."
# W70: a routine that sends emails always waits for the owner's answer (the email extra).
MAIL_ASKS = "Every email waits for your answer first."
NO_MAIL_ACCOUNT = (
	"Email is not set up on this site yet: there is no outgoing email account, so these emails "
	"cannot be sent. Ask an administrator to add one."
)
WAITS_FOR_ANSWER = "This routine has a run waiting for your answer. Answer it first, then try it again."
# ``waiting_agent``: the run handed a task to an agent and waits for that agent's turn
# (``agent_wait``); it holds no job and no slot, and no second run of the routine starts.
ACTIVE = ("queued", "running", "waiting_approval", "waiting_agent")
BUDGET = "The run used all its model calls, so it stopped."
MODEL_BUSY = "Jarvis was busy with other work, so this run stopped. Run it again in a few minutes."
INTERNAL = "This step stopped with an error. An administrator can read the Error Log."
# M-114: a routine that fails this many runs in a row switches itself off and tells the owner.
MAX_FAILED_RUNS = 3
SWITCHED_OFF = (
	"{0} stopped after {1} failed runs in a row, so it is off now. Last error: {2} "
	"Open the routine to fix it and turn it back on."
)


# Start


class RoutineBusy(frappe.ValidationError):
	"""The routine already has a run in progress. A trigger skips its start on this and
	says nothing to the person; "Run now" shows the sentence."""


class WaitingCard(RoutineBusy):
	"""SE2: a start from outside (a web call, an app message, a record event) met a run that
	waits for its owner's answer. The start is kept (``trigger_pending``) until that card is
	answered or ends, never replaces it. ``run`` is the waiting run."""

	run: str | None = None


def _lock_routine(routine: str) -> None:
	"""Lock the routine row (``for_update``) until the caller's transaction ends, which
	is after the new run row is inserted: a second start in parallel waits here."""
	# system context: the routine row of a start the caller already checked
	frappe.db.get_value(ROUTINE, routine, "name", for_update=True)


def _claim_start(routine: str, key: str | None) -> tuple[str | None, str | None]:
	"""One run of a routine at a time, for every trigger and for retry. Returns ``(the run
	that already holds key, a run that waits for its owner's answer)``; raises
	``RoutineBusy`` while a run is queued or running. The waiting run is ended by the
	caller only once the new run exists (``_replace_waiting``, M-104: no stacking), so a
	start refused after this point leaves it waiting.

	Decided on the rows as committed NOW. A start that waited on the routine lock still
	reads its old snapshot with a plain read, so it would miss the run the start before
	it just committed and queue a second one. The reads here lock (``for_update``) inside
	``txn.current_reads``, so they see that run and never fail with 1020, which would
	drop the caller's whole transaction (a webhook or a kept start runs inside a request
	or job that has other work in it; a document event starts after the saver's commit).
	The run row's status is the claim: every end of a run (completed, failed, stopped,
	expired, rejected, ``reap_stuck_runs`` after a crash) moves it out of ``ACTIVE``."""
	try:
		with txn.current_reads():
			_lock_routine(routine)  # parallel starts of one routine queue up here
			if key and (existing := frappe.db.get_value(RUN, {"dedupe_key": key}, "name", for_update=True)):
				return existing, None
			busy = _active_run(routine)
	except frappe.QueryTimeoutError:
		# Lock wait timeout: only the statement rolled back (innodb_rollback_on_timeout is
		# off), the caller's transaction stands. Another start or the run holds the routine.
		frappe.throw(_(BUSY), RoutineBusy)
	if busy and busy.status == "waiting_approval":
		return None, busy.name
	if busy:
		frappe.throw(_(BUSY), RoutineBusy)
	return None, None


def _keep_waiting(trigger: str, waiting: str | None) -> None:
	"""A dry run never replaces a real run that waits for its owner's answer (M-104 ends the
	waiting run when a new run starts): a test must not throw away real changes the owner has
	yet to answer. Raises ``RoutineBusy``.

	SE2: nor does a start from outside (``KEPT_BY_CARD``: a web call, an app message, a record
	or state event). Anyone who can send one more mail or call would otherwise close the owner's
	card A with no word, and its order is never read again (its never-twice key is taken). The
	start raises ``WaitingCard``; ``triggers._start`` keeps it and tells the owner once per card.
	A manual start or a schedule slot still replaces the waiting run (M-104, no stacking): the
	owner or their own schedule asked for the newer run."""
	if not waiting:
		return
	if trigger == DRY_RUN:
		frappe.throw(_(WAITS_FOR_ANSWER), RoutineBusy)
	if trigger in KEPT_BY_CARD:
		held = WaitingCard(_(WAITS_FOR_ANSWER))
		held.run = waiting
		raise held


def _replace_waiting(waiting: str | None, new_run: str) -> str:
	"""M-104, no stacking: once the new run is queued, the run that waited for an answer ends
	(nothing written) and its card closes. Same transaction as the new run's row."""
	if waiting and waiting != new_run:
		routine_ask.supersede(waiting)
	return new_run


def _active_run(routine: str):
	"""A queued, running or waiting run of ``routine``, read with a lock. Forced onto the
	``routine`` index: through ``status`` the lock would also take the active runs of
	every other routine, whose jobs write their rows all the time."""
	Run = frappe.qb.DocType(RUN)
	rows = (
		frappe.qb.from_(Run)
		.force_index("routine")
		.select(Run.name, Run.status)
		.where((Run.routine == routine) & Run.status.isin(list(ACTIVE)))
		.limit(1)
		.for_update()
		.run(as_dict=True)
	)
	return rows[0] if rows else None


def start(
	routine: str,
	*,
	trigger: str,
	run_user: str,
	context: dict | None = None,
	chat: str | None = None,
	telegram: dict | None = None,
) -> str:
	"""Queue one run of ``routine`` as ``run_user`` and return the run name.

	``run_user`` must be the routine's owner. ``context["dedupe_key"]`` (from a trigger)
	becomes the run's unique ``dedupe_key``: a second start with the same key returns
	the first run and uses no budget. Every start passes ``door.admit`` (so a person
	who lost the agent, a disabled user or agent, or a used-up budget starts nothing)
	and the tool check of every step. ``chat`` is the conversation of the person's own agent chat
	that asked for the run: its result is posted there (``run_reply``). ``telegram`` (``{account,
	sender}``) is the Telegram chat whose button asked for it: the result goes there instead. Raises ``frappe.PermissionError`` or
	``frappe.ValidationError``; a refused start creates no run."""
	if trigger not in TRIGGERS:
		frappe.throw(_("Unknown trigger: {0}.").format(trigger))
	context = dict(context or {})
	key = context.pop("dedupe_key", None) or None
	row = _routine_row(routine)
	if not row or row.routine_owner != run_user:
		frappe.throw(_(NOT_FOUND), frappe.PermissionError)  # the same words for missing and not yours
	if trigger not in (MANUAL, DRY_RUN) and not cint(row.enabled):
		# read fresh: a trigger's cached list can be minutes old, and a kept start can be hours
		# old. "Run now" and a dry run stay open to the owner; every start by itself is refused.
		frappe.throw(_("This routine is switched off."), frappe.PermissionError)
	existing, waiting = _claim_start(routine, key)
	if existing:
		return existing
	_keep_waiting(trigger, waiting)
	step_rows = _routine_steps(routine)
	if trigger == MANUAL and not cint(row.enabled):
		# "Run now" on a routine that is off is a real run: the try rule of the switch holds here too.
		from jarvis.agents.creation import practice

		if refusal := practice.run_now_refusal(routine, row, step_rows):
			frappe.throw(_(refusal))
	if not step_rows:
		# the routine page saves an empty routine; a run of it would only use up the day's budget
		frappe.throw(_(routine_store.NO_STEPS))
	step_registry.check_steps(step_rows, agent=row.agent)
	_check_web_call_steps(trigger, step_rows)
	_check_agent_outside(trigger, step_rows)
	# {{today}}, {{person.x}} and {{settings.x}} are filled once, into the run's own copy (design 1f).
	step_rows = placeholders.fill_run(step_rows, run_user, row.agent)
	step_registry.check_filled(step_rows)
	receipt = _admit_and_count(routine, row.agent, run_user, trigger)
	state = {
		S.STEPS_KEY: step_rows,
		S.COMMITTED_KEY: [],
		S.LIMITS_KEY: {
			"max_items": cint(row.max_items) or 50,
			"max_model_calls": cint(row.max_model_calls) or 60,
		},
		S.CONTEXT: context,
		# What started the run; for a test run, what would start the routine for real.
		S.START_KEY: (row.trigger_type or MANUAL) if trigger == DRY_RUN else trigger,
	}
	if chat:
		state[S.CHAT_KEY] = chat
	if telegram:
		state[S.TELEGRAM_KEY] = {"account": telegram["account"], "sender": telegram["sender"]}
		if isinstance(telegram.get("chat"), str) and telegram["chat"] != telegram["sender"]:
			# Asked in a registered group (Amendments 29): the result goes back there.
			state[S.TELEGRAM_KEY]["chat"] = telegram["chat"]
	first = step_registry.ordered(step_rows)
	values = {
		"routine": routine,
		"routine_version": cint(row.version),
		"run_user": run_user,
		"trigger": trigger,
		"current_step": cint(first[0]["step_no"]) if first else 0,
	}
	return _replace_waiting(waiting, _insert_run(values, state, key, receipt))


def _check_web_call_steps(trigger: str, step_rows: list) -> None:
	"""SQ14 again at the start of every web call run: such a run may only make new records and
	find records (``trigger_webhook.steps_refusal``), whatever passed the receiver."""
	if trigger != "webhook":
		return
	from jarvis.agents import trigger_webhook

	if refusal := trigger_webhook.steps_refusal(step_rows):
		frappe.throw(_(refusal), frappe.PermissionError)


def _check_agent_outside(trigger: str, step_rows: list) -> None:
	"""An agent step never gets text from outside, whatever started the run (``step_registry``)."""
	if refusal := step_registry.agent_outside_refusal(step_rows, trigger):
		frappe.throw(_(refusal), frappe.PermissionError)


def _insert_run(values: dict, state: dict, key: str | None, receipt) -> str:
	"""Insert and enqueue the run. Any failure after ``door.admit`` gives the run back
	exactly once (the duplicate branch refunds and may re-raise; a sibling ``except``
	never sees that), so a trigger whose start is refused here uses no budget."""
	savepoint = f"routine_run_{frappe.generate_hash(length=8)}"
	frappe.db.savepoint(savepoint)
	doc = frappe.new_doc(RUN)
	doc.update({"model_calls": 0, **values, "status": "queued", "state_json": S.dumps(state)})
	doc.dedupe_key = key or None  # NULL, never "": the unique index treats "" as a value
	doc.flags.from_runner = True
	try:
		# system context: the caller checked the routine owner and passed door.admit
		doc.insert(ignore_permissions=True)
		frappe.db.set_value(RUN, doc.name, "owner", values["run_user"], update_modified=False)
		_enqueue("jarvis.agents.runner.execute", run=doc.name)
	except (frappe.DuplicateEntryError, frappe.UniqueValidationError):
		frappe.db.rollback(save_point=savepoint)
		_refund(receipt)
		existing = frappe.db.get_value(RUN, {"dedupe_key": key}, "name") if key else None
		if not existing:
			raise
		return existing
	except Exception:
		_refund(receipt)
		raise
	return doc.name


def _starts_key(routine: str) -> str:
	hour = now_datetime().strftime("%Y%m%d%H")
	return frappe.cache.make_key(STARTS_KEY.format(routine=routine, hour=hour))


def door_kind(trigger: str) -> str:
	"""The door's kind of run for a trigger: a dry run is a ``try`` (BLD-1: the one routine run a
	draft agent allows, its owner's test), every other trigger a ``routine``."""
	return "try" if trigger == DRY_RUN else "routine"


def _admit_and_count(routine: str, agent: str, run_user: str, trigger: str):
	"""``door.admit``, then the hourly count. The door first, so a start the door refuses (agents
	paused, access lost, a draft agent, the day's budget used) uses none of the routine's hourly
	starts; a start the hourly count refuses gives its admission back (``_refund``), so it uses no
	run of the day's budget either."""
	receipt = door.admit(agent, run_user, kind=door_kind(trigger))
	try:
		_count_start(routine)
	except Exception:
		_refund(receipt)
		raise
	return receipt


def _count_start(routine: str) -> None:
	"""At most ``MAX_STARTS_PER_HOUR`` starts per routine per clock hour, counted after
	``door.admit`` (``_admit_and_count``). Fails closed."""
	from redis.exceptions import RedisError

	key = _starts_key(routine)
	try:
		pipe = frappe.cache.pipeline()
		pipe.set(key, 0, ex=STARTS_TTL_SEC, nx=True)
		pipe.incr(key)
		count = pipe.execute()[-1]
	except RedisError:
		frappe.throw(_(NO_COUNT))
	if count > MAX_STARTS_PER_HOUR:
		frappe.throw(_(TOO_OFTEN))


def _refund(receipt) -> None:
	"""Give back the budget of an admission that started no run (``door.refund`` where
	the door has it)."""
	refund = getattr(door, "refund", None)
	if refund is not None:
		try:
			refund(receipt)
		except Exception:
			frappe.log_error(title="Routine run budget refund failed")


# Execute


def execute(run: str) -> None:
	"""The job: run the steps of a queued run from ``current_step``."""
	row = _run_row(run)
	if not row or row.status != "queued":
		return
	if row.approval_request:
		resume(run)  # a queued run with a request is an approved "Ask me first" run
		return
	token = frappe.generate_hash(length=16)
	# A run that waited for an agent (``agent_wait``) keeps its first start, so its length counts the wait.
	started = {} if frappe.db.get_value(RUN, run, "started_at") else {"started_at": now_datetime()}
	if not _claim(run, "queued", "running", job_token=token, heartbeat_at=now_datetime(), **started):
		return
	_commit()
	_drive(run, token)


def resume(run: str, decided_by: str | None = None) -> None:
	"""The job after the owner approved an "Ask me first" run. The approver is read from the
	request row, never from the job: it must be the routine owner and the run person, and may
	still use the agent; else the run fails and nothing is written. Every target is checked
	again first (``plan.recheck``): a change whose record moved on is skipped and reported.
	The run goes on at the write step it waited at."""
	from jarvis._session import impersonate

	row = _run_row(run)
	if not row or row.status != "queued" or not row.approval_request:
		return
	request = frappe.db.get_value(
		APPROVAL, row.approval_request, ["status", "decided_by", "routine_run"], as_dict=True
	)
	state = _state(row)
	agent = _agent_of(row.routine)
	owner = frappe.db.get_value(ROUTINE, row.routine, "routine_owner")
	approver = request.decided_by if request else None
	problem = None
	if not request or request.routine_run != run or request.status != "Approved":
		problem = NO_APPROVAL
	elif decided_by and decided_by != approver:
		problem = NOT_APPROVER
	elif approver != row.run_user or approver != owner:
		problem = NOT_APPROVER
	elif not agent or not access.may_use(agent, approver):
		problem = APPROVER_LOST
	token = frappe.generate_hash(length=16)
	if not _claim(run, "queued", "running", job_token=token, heartbeat_at=now_datetime()):
		return
	if problem:
		_finish(run, "failed", problem)
		return
	if _paused(run):
		return
	no = cint(row.current_step)
	if gate := task_changes.gate_of(state, row.approval_request):
		_resume_task(run, state, gate, approver, token)
		return
	frappe.db.set_value(RUN_STEP, {"run": run, "step_no": no, "status": "waiting"}, "status", "ok")
	state[S.APPROVER_KEY] = approver
	with impersonate(approver):
		changed = plan.recheck(state)
	exceptions = _loads(row.exceptions_json) or []
	for line in changed:
		plan.note(state, line)
		exceptions.append({"step_no": no, "code": "changed", "errors": [line]})
	frappe.db.set_value(
		RUN,
		run,
		{"state_json": S.dumps(state), "exceptions_json": S.dumps(exceptions) if exceptions else None},
	)
	_commit()
	_drive(run, token)


def _resume_task(run: str, state: dict, gate: dict, approver: str, token: str) -> None:
	"""The owner answered the changes of an agent step: make the ticked ones, then go on at that same
	step, which finds the agent's answer. The step's waiting row is replaced there."""
	if routine_ask.changed_since(gate):
		_finish(run, "failed", _(plan.CHANGED))
		return
	_commit()  # the claim is on record before the first change runs
	said = task_changes.apply(run, gate, approver)
	# A stop that landed between two changes ended the run: keep its end, write no state over it.
	if frappe.db.get_value(RUN, run, "job_token", for_update=True) != token or (
		frappe.db.get_value(RUN, run, "status") != "running"
	):
		routine_ask.record_task(gate)
		_commit()
		return
	plan.note(state, said)
	frappe.db.set_value(RUN, run, {"state_json": S.dumps(state), "heartbeat_at": now_datetime()})
	routine_ask.record_task(gate)
	_commit()
	_drive(run, token)


def _drive(run: str, token: str | None = None) -> None:
	row = _run_row(run)
	state = _state(row)
	routine = frappe.db.get_value(ROUTINE, row.routine, ["agent", "title"], as_dict=True)
	if not routine:
		_finish(run, "failed", _("The routine was deleted, so the run stopped."))
		return
	if not access.may_use(routine.agent, row.run_user):
		_finish(run, "failed", _(LOST_ACCESS))
		return
	rows = step_registry.ordered(state.get(S.STEPS_KEY) or [])
	missing = step_registry.refused_tool(rows, routine.agent)
	if missing:
		level = step_registry.agent_level(routine.agent)
		_finish(run, "failed", step_registry.missing_tools_sentence(level, [missing]))
		return
	limits = state.get(S.LIMITS_KEY) or {}
	model_calls = cint(row.model_calls)
	exceptions = _loads(row.exceptions_json) or []
	summary_line = None
	# SLC-RC2 "Try it": reads and think steps run for real; the plan is prepared at the first
	# write step and the run ends there. No write step runs, no notice is sent.
	test = row.trigger == DRY_RUN
	# The broker, the memory tools and the document triggers read both flags
	# (``user_agents.agent_context``): this call is a routine step of this agent.
	previous = (frappe.flags.in_agent_routine, frappe.flags.agent_routine_agent)
	frappe.flags.in_agent_routine = True
	frappe.flags.agent_routine_agent = routine.agent
	try:
		for step_row in rows:
			if cint(step_row.get("step_no")) < cint(row.current_step):
				continue
			now = frappe.db.get_value(RUN, run, ["status", "job_token"], as_dict=True)
			if now.status != "running" or now.job_token != token:
				return  # the reaper or a person ended the run, or another job owns it
			if not access.may_use(routine.agent, row.run_user):
				# unshared, switched off or disabled since the last step: read nothing more
				_finish(run, "failed", _(LOST_ACCESS))
				return
			if _paused(run):
				return
			spec = step_registry.STEPS[step_row["step"]]
			todo = [(step_row, spec)]
			writes = spec.kind == "commit" or spec.writes
			if test and writes:
				# A test stops at its first write: only the plan, never the write itself.
				todo = []
			if writes and plan.snapshot(state)[1] is None:
				# Before the first write: prepare every change once (and ask, when set).
				todo.insert(0, ({"step_no": step_row.get("step_no"), "step": PREPARE}, PREPARE_SPEC))
			for this_row, this_spec in todo:
				ctx = S.StepContext(
					run=run,
					routine=row.routine,
					title=routine.title or "",
					agent=routine.agent,
					run_user=row.run_user,
					step_no=cint(this_row.get("step_no")),
					label=this_row.get("label") or _(this_spec.label),
					state=state,
					max_items=cint(limits.get("max_items")) or 50,
					max_model_calls=cint(limits.get("max_model_calls")) or 60,
					model_calls=model_calls,
					exceptions=exceptions,
					job_token=token,
					test=test,
				)
				outcome = _run_step(ctx, this_row, this_spec)
				model_calls = ctx.model_calls
				summary_line = ctx.summary_line or summary_line
				if outcome != "ok":
					return
			if test and (writes or spec.kind == "agent"):
				# "Try it" stops at its first write, and at an agent step: it starts no agent turn, so
				# the steps after it would work on an answer that does not exist.
				break
		final = frappe.db.get_value(RUN, run, ["status", "job_token"], as_dict=True)
		if final.status == "running" and final.job_token == token:
			# A line on the run, no notice: a routine that tells you only when something matches
			# must stay silent on the other days.
			quiet = _(when.NOTHING) if not summary_line and when.nothing_done(state) else None
			if test:
				# A finished test is no error: its note ("This was a test...") is built from the
				# run's `test` flag where it is shown (RunDTO `test`, ``run_reply``), never stored here.
				# Its own closing line is kept in the state for that note (``test_line``).
				if summary_line or quiet:
					state[S.CLOSING_KEY] = summary_line or quiet
					frappe.db.set_value(RUN, run, "state_json", S.dumps(state))
				_finish(run, "completed", None)
				return
			summary_line = _with_notes(state, summary_line)
			_finish(run, "completed", summary_line or quiet)
			if summary_line:
				_notify_done(run, summary_line, state)
	finally:
		frappe.flags.in_agent_routine, frappe.flags.agent_routine_agent = previous


def test_line(state: dict) -> str:
	"""What a finished test run tells the person in the chat: it changed nothing, then each line
	of the plan it prepared, or the run's own closing line when it prepared nothing to change
	(``S.CLOSING_KEY``), then the changes it refused or skipped (``_with_notes``)."""
	_no, snap = plan.snapshot(state)
	will = [w for w in (snap or {}).get("will") or [] if isinstance(w, str)]
	if not (snap or {}).get("items"):
		line = state.get(S.CLOSING_KEY)
		will = [line] if isinstance(line, str) and line else []
	return _with_notes(state, " ".join([_(TEST_DONE), *will]))


def _paused(run: str) -> bool:
	"""BASE-7: the site paused every agent since this run was admitted. The run ends
	"stopped" (never "failed": a pause is no fault of the routine, so it does not count to
	the switch-off after ``MAX_FAILED_RUNS``) with the pause sentence, before its next step.
	``user_agents.is_paused`` fails closed: an unreadable switch stops the run too."""
	if not user_agents.is_paused():
		return False
	# An approved run that never resumed: its waiting step did not run.
	frappe.db.set_value(RUN_STEP, {"run": run, "status": "waiting"}, "status", "skipped")
	_finish(run, "stopped", _(user_agents.PAUSED_SENTENCE))
	return True


def _with_notes(state: dict, line: str | None) -> str | None:
	"""The run's closing line plus the changes it refused or skipped (``steps.plan.note``)."""
	notes = [n for n in state.get(S.NOTES_KEY) or [] if isinstance(n, str)]
	if not notes:
		return line
	return " ".join([line, *notes] if line else notes)


def _prepare(ctx: S.StepContext, params: dict) -> dict:
	"""Build every change the write steps from here on will make (``steps.plan.build``) and
	keep it as the run's plan. "Ask me first" (read fresh) with changes: ask and park. No
	change: the writes write nothing and the run ends "Nothing to change."."""
	# A test run never asks: it ends right after this step (SLC-RC2).
	ask = not ctx.test and bool(cint(frappe.db.get_value(ROUTINE, ctx.routine, "ask_first")))
	# Routine app steps (slice 2): a plan that follows text from outside (a web call's or an app
	# message's data) always asks, unless the owner allowed it (``apps_by_itself``).
	outside = outside_text.plan_source(ctx.state, ctx.routine, ctx.step_no)
	if outside and not ctx.test and not outside_text.by_itself(ctx.routine, ctx.state):
		ask = True
	before = len(ctx.exceptions)
	repeat = bool(outside and not ctx.test and outside_text.already(ctx.state, ctx.routine, ctx.run))
	entries = [] if repeat else plan.build(ctx)
	# BASE-6: a change above the agent's money cap always asks, even in "Run by itself" (never a
	# silent block). Its line goes on the card, which the approval's digest covers.
	cap = plan.money_cap(ctx.agent)
	over = plan.over_cap(entries, cap)
	# W70: an email is sent only after the owner's answer, even in "Run by itself" (money-cap
	# style). Set before ``asked``, so the trial below cannot drop it.
	mail = _mail_lines(entries)
	if mail and not ctx.test:
		ask = True
	# An app change (``app.act``) is made only after the owner's answer, unless the owner turned on
	# "apps by itself" for this routine (``routine_store.set_apps_by_itself``): the broker grant skips
	# the app's own per-call card, so this card is the only question the owner is asked.
	if not ctx.test and any(e.get("tool") == "call_connector" for e in entries):
		if not outside_text.by_itself(ctx.routine, ctx.state):
			ask = True
	asked = ask
	if over and not ctx.test:
		ask = True
	if ask and entries and not ctx.test:
		# W55: the card is next. A change that can never save never reaches it: each one is tried
		# once, as the run person, and undone (``steps.trial``); a failed one is set aside.
		kept = trial.check(ctx, entries)
		# SE1: the trial's row locks (naming series rows, target rows) outlive its rolled back
		# savepoint, so release them now, before the card is built and the run parks. Safe here: no
		# write of this run is half done. A real write commits its item, its committed key and the
		# never-twice mark together (``_persist_committed``), and only the write steps after this
		# plan step do that. What is uncommitted now is the run's own bookkeeping (step and model
		# call counters), which every ``charge_model_call`` commits the same way, and the plan itself,
		# which is built in memory (``ctx.state``) and stored by the caller after this step.
		_commit()
		if len(kept) != len(entries):
			entries = kept
			over = plan.over_cap(entries, cap)
			ask = asked or bool(over)
	taint = [outside_text.line(outside)] if outside and entries else []
	snapshot = {
		"run": ctx.run,
		"ask": bool(ask and entries),
		"request": None,
		"items": entries,
		"digest": None,
		"will": [*plan.will(ctx.state, entries, ctx.step_no), *taint, *over, *(mail if entries else [])],
		"skipped": [],
		"outside": outside if entries else None,
	}
	ctx.state.setdefault(S.GATE_KEY, {})[str(ctx.step_no)] = snapshot
	if not entries:
		# Every item the run set aside counts here, the ones before this step too.
		ctx.summary_line = _(outside_text.ALREADY) if repeat else _nothing(len(ctx.exceptions))
	elif snapshot["ask"]:
		routine_ask.ask(ctx, snapshot, len(ctx.exceptions) - before)
	return {"changes": len(entries), "ask": snapshot["ask"], "will": snapshot["will"]}


def _mail_lines(entries: list[dict]) -> list[str]:
	"""The card lines of a plan that sends email, else ``[]``: ``MAIL_ASKS``, and
	``NO_MAIL_ACCOUNT`` when no outgoing email account can send for the run person (the session
	user here), so the owner reads it before answering. The send step itself still fails with
	``email_not_set_up`` in that case. Each change's own line names its address ("Email
	<address> about ...")."""
	sends = [e for e in entries if e.get("tool") == "send_email"]
	if not sends:
		return []
	from jarvis.tools.send_email import require_outgoing_account

	try:
		require_outgoing_account([(e.get("args") or {}).get("doctype") for e in sends])
	except frappe.OutgoingEmailError:
		frappe.clear_messages()
		return [_(MAIL_ASKS), _(NO_MAIL_ACCOUNT)]
	return [_(MAIL_ASKS)]


def mail_blocked(entries: list[dict]) -> bool:
	"""These changes send email and no outgoing account can send for the session user."""
	return _(NO_MAIL_ACCOUNT) in _mail_lines(entries)


def _nothing(set_aside: int) -> str:
	if not set_aside:
		return _(NOTHING)
	if set_aside == 1:
		return _("Nothing to change. 1 item was set aside.")
	return _("Nothing to change. {0} items were set aside.").format(set_aside)


def _run_step(ctx: S.StepContext, step_row: dict, spec=None) -> str:
	"""Run one step and record it. Returns ``ok``, or ``parked``/``failed``/``stopped``
	after the run row says so."""
	from jarvis._session import impersonate

	spec = spec or step_registry.STEPS[step_row["step"]]
	params = step_registry.params_of(step_row) or {}
	ctx.run_as = ctx.run_user
	started = time.monotonic()
	savepoint = None
	if spec.kind != "commit":
		# A write step keeps each committed item (its own savepoint per item).
		savepoint = f"routine_step_{frappe.generate_hash(length=8)}"
		frappe.db.savepoint(savepoint)
	input_ref = params.get("input_from") or params.get("values_from")
	base = {"run": ctx.run, "step_no": ctx.step_no, "step": spec.name, "label": ctx.label}
	base["input_json"] = S.dumps(
		{"params": params, "input": S.summary(ctx.resolve(input_ref)) if input_ref else ""}
	)
	skipped = False
	try:
		skipped = spec.name != PREPARE and not when.enter(ctx, step_row)
		if ctx.took:
			base["input_json"] = S.dumps({**json.loads(base["input_json"]), "took": ctx.took})
		if skipped:
			output = []
		else:
			with impersonate(ctx.run_user):
				output = (_prepare if spec.name == PREPARE else HANDLERS[spec.name])(ctx, params)
		if len(S.dumps(output).encode()) > S.MAX_OUTPUT_BYTES:
			raise S.StepError("too_much_data", S.TOO_MUCH)
	except S.GateParked as parked:
		_record(ctx, base, "waiting", started)
		frappe.db.set_value(
			RUN,
			ctx.run,
			{
				"status": "waiting_approval",
				"approval_request": parked.request,
				"current_step": ctx.step_no,
				"state_json": S.dumps(ctx.state),  # the plan the card shows
				**_progress(ctx),
			},
		)
		_commit()
		routine_ask.announce(ctx.run)
		run_reply.tell(ctx.run, "waiting")
		return "parked"
	except S.AgentParked:
		# The task's turn is on its way: free the slot and wait (``agent_wait``). The row of the turn
		# was committed before it started; an answer that comes before this commit wakes the run below.
		_record(ctx, base, "waiting", started)
		frappe.db.set_value(
			RUN,
			ctx.run,
			{
				"status": "waiting_agent",
				"current_step": ctx.step_no,
				"state_json": S.dumps(ctx.state),
				"heartbeat_at": now_datetime(),
				**_progress(ctx),
			},
		)
		_commit()
		agent_wait.parked(ctx)
		return "parked"
	except S.RunLost:
		_rollback_to(savepoint)
		_record(ctx, base, "error", started, code="run_ended", message=_(RUN_LOST))
		_commit()
		return "ended"
	except S.BudgetStop:
		_rollback_to(savepoint)
		_record(ctx, base, "error", started, code="budget_used", message=_(BUDGET))
		_finish(ctx.run, "stopped", _(BUDGET), ctx=ctx, label=ctx.label)
		return "stopped"
	except S.ModelBusy:
		# R14: no model slot came free in time. Stopped, never failed, so it does not count
		# toward the routine switching itself off; the owner is told and runs it again.
		_rollback_to(savepoint)
		_record(ctx, base, "error", started, code="model_busy", message=_(MODEL_BUSY))
		_finish(ctx.run, "stopped", _(MODEL_BUSY), ctx=ctx, label=ctx.label)
		return "stopped"
	except S.StepError as e:
		_rollback_to(savepoint)
		_record(ctx, base, "error", started, code=e.code, message=e.message)
		_finish(ctx.run, "failed", e.message, ctx=ctx, label=ctx.label)
		return "failed"
	except Exception as exc:
		_rollback_to(savepoint)
		log = frappe.log_error(title=f"Routine step failed: {ctx.run} step {ctx.step_no}")
		# BASE-3: a refused, missing or invalid record reads as its kind, never as "an error".
		kind, words = error_words.for_exception(exc)
		code = kind if kind != error_words.FAILED else "internal"
		_record(ctx, base, "error", started, code=code, message=words, log=log)
		_finish(ctx.run, "failed", words, ctx=ctx, label=ctx.label)
		return "failed"
	out_name = (step_row.get("out") or "").strip()
	if out_name:
		ctx.state[out_name] = output
		lineage = ctx.state.setdefault(S.SOURCES_KEY, {})
		for suffix, pointers in ctx.out_sources.items():
			lineage[f"{out_name}.{suffix}" if suffix else out_name] = pointers
		if ctx.out_read is not None:
			ctx.state.setdefault(S.READ_KEY, {})[out_name] = ctx.out_read
		if ctx.out_cut or ctx.is_cut(input_ref):
			ctx.state.setdefault(S.CUT_KEY, {})[out_name] = 1
	if skipped:
		ctx.state.setdefault(S.SKIPPED_KEY, []).append(ctx.step_no)
	_record(ctx, base, "skipped" if skipped else "ok", started, output=output)
	# The prepare step stays on its write step: that step runs next.
	nxt = ctx.step_no if spec.name == PREPARE else _next_step_no(ctx.state, ctx.step_no)
	frappe.db.set_value(
		RUN,
		ctx.run,
		{
			"state_json": S.dumps(ctx.state),
			"current_step": nxt,
			"heartbeat_at": now_datetime(),
			**_progress(ctx),
		},
	)
	_commit()
	return "ok"


def _record(ctx, base: dict, status: str, started: float, *, output=None, code=None, message=None, log=None):
	doc = frappe.new_doc(RUN_STEP)
	text = S.dumps(output) if output is not None else None
	if text and len(text) > MAX_OUTPUT_CHARS:
		text = S.dumps({"truncated": True, "summary": S.summary(output)})
	doc.update(
		{
			**base,
			"status": status,
			"output_json": text,
			"model_used": ctx.model_used,
			"run_as": ctx.run_as or ctx.run_user,
			"duration_ms": int((time.monotonic() - started) * 1000),
			"error_code": code,
			"error_message": message,
			"error_log": getattr(log, "name", None),
		}
	)
	# system context: a step of a run whose owner and agent access were checked
	doc.insert(ignore_permissions=True)
	return doc.name


def _progress(ctx) -> dict:
	return {
		"model_calls": ctx.model_calls,
		"exceptions_json": S.dumps(ctx.exceptions) if ctx.exceptions else None,
	}


def _next_step_no(state: dict, step_no: int) -> int:
	later = [cint(r.get("step_no")) for r in state.get(S.STEPS_KEY) or [] if cint(r.get("step_no")) > step_no]
	return min(later) if later else step_no + 1


# The gate


def decide_gate(request, decision: str, approve: bool, leave_out: list | None = None) -> dict:
	"""The Routine branch of ``approvals_api.decide`` (the approvals page and the run view):
	one answer for the whole run (``routine_ask.decide``), only from the routine owner."""
	run = frappe.db.get_value(RUN, {"approval_request": request.name}, "name")
	if not run or request.get("routine_run") != run:
		frappe.throw(_("This approval does not belong to a routine run."))
	out = routine_ask.decide(
		run, frappe.session.user, approve, decision=decision, via="web", leave_out=leave_out
	)
	request.reload()
	request.run_method("on_update")
	return out


def _check_writer(ctx: S.StepContext) -> str:
	"""Who a write step writes as: the routine owner (who is the run person), who may still
	use the agent; after "Ask me first", only once that owner approved the run."""
	if ctx.test:
		# Fail closed: the runner never runs a write step in a test; if one gets here anyway,
		# nothing is written.
		raise S.StepError("test_run", _(TEST_NOT_WRITTEN))
	owner = frappe.db.get_value(ROUTINE, ctx.routine, "routine_owner")
	if ctx.run_user != owner:
		raise S.StepError("not_owner", _(NOT_OWNER))
	if not access.may_use(ctx.agent, owner):
		raise S.StepError("access_lost", _(LOST_ACCESS))
	_no, snap = plan.snapshot(ctx.state)
	if (snap or {}).get("ask") and ctx.state.get(S.APPROVER_KEY) != owner:
		raise S.StepError("not_approved", _(NO_APPROVAL))
	return owner


def _persist_committed(ctx: S.StepContext) -> None:
	"""Store the committed keys with the write they record, then commit both."""
	frappe.db.set_value(RUN, ctx.run, {"state_json": S.dumps(ctx.state), "heartbeat_at": now_datetime()})
	_commit()


def _reload_committed(ctx: S.StepContext) -> None:
	stored = _loads(frappe.db.get_value(RUN, ctx.run, "state_json")) or {}
	ctx.state[S.COMMITTED_KEY] = list(stored.get(S.COMMITTED_KEY) or [])
	ctx.state[S.SENDING_KEY] = list(stored.get(S.SENDING_KEY) or [])
	# What the stored writes made, with the keys (1i-2): never a record of a write that is gone.
	ctx.state[S.CHAIN_KEY] = dict(stored.get(S.CHAIN_KEY) or {})


# Retry


def retry(run: str, by: str) -> str:
	"""Start a failed or stopped run again as a NEW run, from its failed step, and return
	the new run's name. Only the run person may retry; the new run passes the door and
	the tool check again. It copies the old run's step list, the outputs of the steps
	before the failed one and the committed keys, so no item is written twice. Its changes
	are prepared again (and, with "Ask me first", asked again). A second retry of the same
	run returns the first retry."""
	row = _run_row(run)
	if not row or row.run_user != by:
		frappe.throw(_(RUN_NOT_FOUND), frappe.PermissionError)  # the same words for missing and not yours
	if row.status not in ("failed", "stopped"):
		frappe.throw(_("Only a failed or stopped run can be retried."))
	key = f"retry:{run}"
	if existing := frappe.db.get_value(RUN, {"dedupe_key": key}, "name"):
		return existing
	routine = _routine_row(row.routine)
	if not routine or routine.routine_owner != by:
		frappe.throw(_(NOT_FOUND), frappe.PermissionError)
	existing, waiting = _claim_start(row.routine, key)
	if existing:
		return existing
	_keep_waiting(row.trigger, waiting)
	old = _state(row)
	rows = old.get(S.STEPS_KEY) or []
	step_registry.check_steps(rows, agent=routine.agent)
	_check_web_call_steps(row.trigger, rows)
	_check_agent_outside(row.trigger, rows)
	receipt = _admit_and_count(row.routine, routine.agent, by, row.trigger)
	start_no = cint(row.current_step)
	before = {
		(r.get("out") or "").strip()
		for r in rows
		if cint(r.get("step_no")) < start_no and (r.get("out") or "").strip()
	}
	state = {k: v for k, v in old.items() if k in before or k == S.CONTEXT}
	state.update(
		{
			S.STEPS_KEY: rows,
			S.COMMITTED_KEY: list(old.get(S.COMMITTED_KEY) or []),
			# calls that were about to be made: unknown to a retry, never repeated (``steps.app_act``)
			S.SENDING_KEY: list(old.get(S.SENDING_KEY) or []),
			S.LIMITS_KEY: old.get(S.LIMITS_KEY) or {},
			S.ORIGIN_KEY: old.get(S.ORIGIN_KEY) or run,
			# the lineage of the outputs kept
			S.SOURCES_KEY: {
				k: v for k, v in (old.get(S.SOURCES_KEY) or {}).items() if k.split(".", 1)[0] in before
			},
			S.READ_KEY: {k: v for k, v in (old.get(S.READ_KEY) or {}).items() if k in before},
			S.CUT_KEY: {k: v for k, v in (old.get(S.CUT_KEY) or {}).items() if k in before},
			S.SKIPPED_KEY: [no for no in old.get(S.SKIPPED_KEY) or [] if cint(no) < start_no],
			# what the committed writes made: a retry goes on with each item's chain (1i-2)
			S.CHAIN_KEY: old.get(S.CHAIN_KEY) or {},
			# the drafts the committed writes made, for the owner's review (STEP-3)
			S.DRAFTS_KEY: old.get(S.DRAFTS_KEY) or [],
			S.START_KEY: old.get(S.START_KEY) or routine.trigger_type or MANUAL,
		}
	)
	values = {
		"routine": row.routine,
		"routine_version": cint(row.routine_version),
		"run_user": by,
		"trigger": row.trigger,
		"current_step": start_no,
		# a run stopped for its model budget never retries into a fresh budget
		"model_calls": cint(row.model_calls),
	}
	return _replace_waiting(waiting, _insert_run(values, state, key, receipt))


# Stop


def stop(run: str, by: str, *, commit: bool = True) -> None:
	"""The run person stops a queued, running or waiting run. The run becomes ``stopped``,
	a waiting request is dismissed, its Telegram card closed, and no later step runs (``_drive`` and ``resume``
	check the status). Raises ``frappe.PermissionError`` for another person's run and
	``frappe.ValidationError`` for a run that is already over. ``commit=False`` leaves the
	commit to the caller's request (a stop from the agent's chat runs inside a tool call)."""
	row = _run_row(run)
	if not row:
		raise frappe.DoesNotExistError(_("Run not found."))
	if row.run_user != by:
		frappe.throw(_("You can only stop your own runs."), frappe.PermissionError)
	if frappe.db.get_value(RUN, run, "status", for_update=True) not in ACTIVE:
		frappe.throw(_("This run is already over."))
	if row.approval_request:
		# system context: the gate request of the caller's own run; a pending one is closed
		frappe.db.set_value(
			APPROVAL,
			{"name": row.approval_request, "status": "Pending"},
			{
				"status": "Dismissed",
				"decision": "(stopped - no action taken)",
				"decided_by": by,
				"decided_at": now_datetime(),
			},
		)
		routine_ask.close_card(run, "Expired", _(STOPPED))
	frappe.db.set_value(RUN_STEP, {"run": run, "status": "waiting"}, "status", "skipped")
	agent_wait.cancel_for_run(run)  # an agent task of the run ends, its cards are cancelled
	frappe.db.set_value(RUN, run, {"status": "stopped", "finished_at": now_datetime(), "error": _(STOPPED)})
	# SE9: an Approved run that was stopped half way says how many changes landed (a Pending one
	# was dismissed above, which ``record_apply`` leaves alone).
	routine_ask.record_apply(run, "stopped", _(STOPPED))
	task_changes.close_run(run)
	run_reply.mark_stopped(run, row.approval_request)
	if commit:
		_commit()


# Finish, notices, the reaper


def _finish(
	run: str, status: str, error: str | None = None, *, ctx=None, label=None, commit=True, notify=True
) -> None:
	values = {"status": status, "finished_at": now_datetime(), "error": error}
	if ctx is not None:
		values.update(_progress(ctx))
	frappe.db.set_value(RUN, run, values)
	if status in ("completed", "failed", "stopped"):
		routine_ask.record_apply(run, status, error, ctx.state if ctx is not None else None)
		task_changes.close_run(run)
	count = True
	if frappe.db.get_value(RUN, run, "trigger") == DRY_RUN:
		# A test run neither counts to the switch-off nor resets it, and sends no notice: the
		# person who tried it reads the result where they tried it (run view, chat).
		count, notify = False, False
	switched_off = count and _count_failures(run, status)
	if switched_off:
		# One notice on the third failure: the routine is off now (M-114). With a commit the
		# Telegram part is the owner's message with buttons, sent below (BASE-4).
		_notify_switched_off(run, error, channel=not commit)
	elif status in ("failed", "stopped") and notify:
		_notify_failure(run, error, label)
	if commit:
		_commit()
		run_reply.tell(run, status, label=label)
		if switched_off:
			_tell_switched_off(run, error)


def _count_failures(run: str, status: str) -> bool:
	"""M-114: count failed runs in a row on the routine (``failed_runs``); a completed run
	sets the count back to 0. A stopped run (a person stopped it, its budget or its time ran
	out) does not count either way. On the ``MAX_FAILED_RUNS``th failure in a row an enabled
	routine switches itself off; True then. "Run now" still works on an off routine, so a
	routine that is off already only counts. Never raises: a run always ends."""
	if status not in ("failed", "completed"):
		return False
	savepoint = f"routine_fails_{frappe.generate_hash(length=8)}"
	try:
		frappe.db.savepoint(savepoint)
		routine = frappe.db.get_value(RUN, run, "routine")
		# system context: the routine of a run this runner ends
		row = frappe.db.get_value(
			ROUTINE, routine, ["name", "enabled", "failed_runs"], as_dict=True, for_update=True
		)
		if not row:
			return False
		if status == "completed":
			if cint(row.failed_runs):
				frappe.db.set_value(ROUTINE, row.name, "failed_runs", 0, update_modified=False)
			return False
		count = cint(row.failed_runs) + 1
		values = {"failed_runs": count}
		switch_off = count >= MAX_FAILED_RUNS and cint(row.enabled)
		if switch_off:
			values.update({"enabled": 0, "next_run_at": None})
		frappe.db.set_value(ROUTINE, row.name, values, update_modified=bool(switch_off))
		if switch_off:
			from jarvis.agents import triggers

			triggers.clear_cache()  # a cached event map would still start it
		return bool(switch_off)
	except Exception:
		_rollback_to(savepoint)
		frappe.log_error(title=f"Routine failure count failed: {run}")
		return False


def _notify_switched_off(run: str, error: str | None, *, channel: bool = True) -> None:
	"""Bell and the routine's group: "<routine> stopped after 3 failed runs. Last error: ...".
	The bell opens the routine, where the person turns it back on. ``channel`` off: the owner's
	Telegram message is sent after the commit (``_tell_switched_off``)."""
	row, title, text = _switched_off_words(run, error)
	routine = frappe.db.get_value(ROUTINE, row.routine, "agent")
	_notify(
		row.run_user,
		routine,
		_("Routine {0} is off").format(title),
		text,
		channel=channel,
		link=(ROUTINE, row.routine),
	)


def _switched_off_words(run: str, error: str | None):
	"""``(run row, routine title, the plain notice)`` of a routine that switched itself off."""
	row = frappe.db.get_value(RUN, run, ["run_user", "routine"], as_dict=True)
	title = frappe.db.get_value(ROUTINE, row.routine, "title") or row.routine
	return row, title, _(SWITCHED_OFF).format(title, MAX_FAILED_RUNS, S.plain(error or _("not known")))


def _tell_switched_off(run: str, error: str | None) -> None:
	"""BASE-4: ONE Telegram message to the owner, after the commit, with [Open] and [Turn back
	on] (``telegram_turn_on``). When it cannot go (no Telegram, no link, a refused send) the
	plain notice goes to the linked channel as it did before. Never raises."""
	from jarvis.agents import telegram_turn_on

	if telegram_turn_on.send_notice(run, error, MAX_FAILED_RUNS):
		return
	try:
		from jarvis.agents import channels

		row, title, text = _switched_off_words(run, error)
		agent = frappe.db.get_value(ROUTINE, row.routine, "agent")
		if agent:
			channels.send(row.run_user, agent, text, subject=_("Routine {0} is off").format(title))
	except Exception:
		frappe.log_error(title="Routine channel notice failed")


def _notify_done(run: str, line: str, state: dict | None = None) -> None:
	"""Tell the owner how a run ended when it has a closing line (nothing to change, changes
	refused or skipped), in the same words as the run. The routine's group gets the counts only
	(``state``: the run's own state, OD1)."""
	row = frappe.db.get_value(RUN, run, ["run_user", "routine"], as_dict=True)
	routine = frappe.db.get_value(ROUTINE, row.routine, ["title", "agent"], as_dict=True) or frappe._dict()
	_notify(
		row.run_user,
		routine.agent,
		_("Routine {0} finished").format(routine.title or row.routine),
		line,
		channel=not from_telegram(run),
		routine=row.routine,
		group_text=run_reply.group_counts(state or {}),
	)


def _notify_failure(run: str, error: str | None, label: str | None) -> None:
	row = frappe.db.get_value(RUN, run, ["run_user", "routine", "status"], as_dict=True)
	routine = frappe.db.get_value(ROUTINE, row.routine, ["title", "agent"], as_dict=True) or frappe._dict()
	word = _("failed") if row.status == "failed" else _("stopped")
	text = f"{label}: {error}" if label else (error or "")
	_notify(
		row.run_user,
		routine.agent,
		_("Routine {0} {1}").format(routine.title or row.routine, word),
		text,
		channel=not from_telegram(run),
	)


def from_telegram(run: str) -> bool:
	"""Whether a Telegram button started ``run``: its result goes to that chat (``run_reply``),
	so the routine's own notices skip Telegram (the person gets one message, with buttons)."""
	raw = frappe.db.get_value(RUN, run, "state_json")
	try:
		state = frappe.parse_json(raw) if raw else {}
	except Exception:
		return False
	return isinstance(state, dict) and bool(state.get(S.TELEGRAM_KEY))


def _notify(
	user: str,
	agent: str | None,
	subject: str,
	text: str,
	*,
	channel: bool = True,
	routine: str | None = None,
	link: tuple[str, str] | None = None,
	group_text: str = "",
) -> str | None:
	"""A notice in the person's bell, plus their linked channel (unless ``channel`` is off)
	when the channels module has ``send``, plus the routine's Telegram group when it has one
	(Amendments 29, slice 2: ``None``, ``"sent"`` or the fall-back sentence). The group gets the
	subject and ``group_text`` ONLY, never ``text`` (OD1): pass the counts line
	(``run_reply.group_counts``), nothing else. Best effort: never raises."""
	group = None
	if routine:
		try:
			from jarvis.agents import telegram_groups

			group = telegram_groups.send_routine_message(routine, subject, group_text)
		except Exception:
			frappe.log_error(title="Routine group message failed")
			group = "failed"
		if group not in (None, "sent"):
			frappe.log_error(title="Routine group message fell back", message=f"routine={routine}")
	try:
		notice = {
			"doctype": "Notification Log",
			"for_user": user,
			"type": "Alert",
			# The bell renders both as HTML: a title or template is text, never markup.
			"subject": frappe.utils.escape_html(subject[:140]),
			"email_content": frappe.utils.escape_html(text or ""),
		}
		if link:
			notice.update({"document_type": link[0], "document_name": link[1]})
		frappe.get_doc(notice).insert(ignore_permissions=True)
	except Exception:
		frappe.log_error(title="Routine notice failed")
	try:
		from jarvis.agents import channels
	except ImportError:
		return group
	send = getattr(channels, "send", None)
	if send is None or not agent or not channel:
		return group
	try:
		send(user, agent, text, subject=subject)
	except Exception:
		frappe.log_error(title="Routine channel notice failed")
	return group


def reap_stuck_runs() -> None:
	"""Scheduler: a ``running`` run with no step or item progress (``heartbeat_at``) for
	30 minutes fails; a ``waiting_approval`` run is never reaped as stuck. A run waiting
	for its answer gets one reminder and ends unanswered after a day (``routine_ask.sweep``).
	A run queued for 7 days stops. A run whose request was dismissed stops."""
	cutoff = now_datetime() - timedelta(minutes=STUCK_MINUTES)
	run, request = frappe.qb.DocType(RUN), frappe.qb.DocType(APPROVAL)
	quiet = (run.heartbeat_at < cutoff) | (run.heartbeat_at.isnull() & (run.modified < cutoff))
	# system context: the scheduler sweeps every person's runs
	stuck = frappe.qb.from_(run).select(run.name).where((run.status == "running") & quiet).limit(REAP_LIMIT)
	for name in stuck.run(pluck=True):
		# Re-read under the row lock: a job that wrote meanwhile moved its heartbeat.
		row = frappe.db.get_value(
			RUN, name, ["status", "heartbeat_at", "modified"], as_dict=True, for_update=True
		)
		beat = row.heartbeat_at or row.modified
		if row.status == "running" and beat and beat < cutoff:
			_finish(name, "failed", _(STUCK))
	routine_ask.sweep()
	_expire(now_datetime() - timedelta(days=EXPIRE_DAYS))
	dismissed = (
		frappe.qb.from_(run)
		.join(request)
		.on(request.name == run.approval_request)
		.select(run.name)
		.where((run.status == "waiting_approval") & (request.status == "Dismissed"))
		.limit(REAP_LIMIT)
		.run(pluck=True)
	)
	for name in dismissed:
		if frappe.db.get_value(RUN, name, "status", for_update=True) == "waiting_approval":
			_finish(name, "stopped", _(DISMISSED))


def _expire(cutoff) -> None:
	"""Stop runs left queued or waiting for approval since ``cutoff`` and close their
	pending request, so an old approval can never resume a run."""
	# system context: the scheduler sweeps every person's runs
	old = frappe.get_all(
		RUN,
		filters={"status": ["in", ["queued", "waiting_approval"]], "modified": ["<", cutoff]},
		fields=["name", "approval_request"],
		limit=REAP_LIMIT,
	)
	for row in old:
		if frappe.db.get_value(RUN, row.name, "status", for_update=True) not in (
			"queued",
			"waiting_approval",
		):
			continue
		if row.approval_request:
			frappe.db.set_value(
				APPROVAL,
				{"name": row.approval_request, "status": "Pending"},
				{"status": "Dismissed", "decision": _(EXPIRED)[:140], "decided_at": now_datetime()},
			)
		frappe.db.set_value(RUN_STEP, {"run": row.name, "status": "waiting"}, "status", "skipped")
		_finish(row.name, "stopped", _(EXPIRED))


# Tool calls (patched in tests)


def _read(tool: str, args: dict) -> dict:
	"""A read tool as the session user, with the agent read time limit, the error
	envelope and the activity row of ``api._dispatch_and_wrap``."""
	from jarvis import api

	with api._agent_read_time_limit(tool):
		return api._dispatch_and_wrap(tool, args, False)


def _write(tool: str, args: dict, run: str, provenance: str = "approval") -> dict:
	"""A write tool as the session user through the confirmed-write path: the write-risk
	guard (uncarded: sensitive and structure writes are refused), the savepoint, the
	audit line and the Agent Write row (``provenance``: ``approval`` after the owner's
	answer, ``auto_apply`` for "Run by itself"; name = the run)."""
	from jarvis import api

	return api.dispatch_confirmed(tool, args, provenance=provenance, provenance_name=run, uncarded=True)


def _trial_write(tool: str, args: dict, run: str) -> dict:
	"""A write tried before the card (``steps.trial``): the envelope ``_write`` would give, with
	nothing recorded. Inside the trial's preview sandbox, never committed."""
	from jarvis import api

	return api.trial_write(tool, args, run)


def _commit() -> None:
	# The runner is a background job: the runtime commits only when the job ends, but
	# the run status and each committed item's key must be on disk before the next
	# external call (a model call, an email), so a crash never writes twice.
	try:
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- routine job, see comment
	except Exception:
		frappe.db.rollback()
		raise


def _enqueue(method: str, **kwargs) -> None:
	frappe.enqueue(method, queue="long", timeout=JOB_TIMEOUT_S, enqueue_after_commit=True, **kwargs)


def _sleep(seconds: float) -> None:
	time.sleep(seconds)


# Reads


def _routine_row(routine: str):
	row = frappe.db.get_value(
		ROUTINE,
		routine,
		[
			"name",
			"agent",
			"routine_owner",
			"title",
			"version",
			"max_items",
			"max_model_calls",
			"enabled",
			"trigger_type",
			"ask_first",
		],
		as_dict=True,
	)
	return row or None


def _routine_steps(routine: str) -> list[dict]:
	# system context: child rows of a routine whose owner the caller checked
	rows = frappe.get_all(
		ROUTINE_STEP,
		filters={"parent": routine, "parenttype": ROUTINE, "parentfield": "steps"},
		fields=["step_no", "step", "params_json", "out", "label", "idx"],
		order_by="idx asc",
	)
	return [
		{
			"step_no": cint(r.step_no) or cint(r.idx),
			"step": r.step,
			"params_json": r.params_json if isinstance(r.params_json, str) else S.dumps(r.params_json or {}),
			"out": r.out or "",
			"label": r.label or "",
			"idx": cint(r.idx),
		}
		for r in rows
	]


def _run_row(run: str):
	return frappe.db.get_value(
		RUN,
		run,
		[
			"name",
			"routine",
			"routine_version",
			"run_user",
			"trigger",
			"status",
			"current_step",
			"state_json",
			"approval_request",
			"exceptions_json",
			"model_calls",
		],
		as_dict=True,
	)


def _agent_of(routine: str) -> str | None:
	return frappe.db.get_value(ROUTINE, routine, "agent")


def _state(row) -> dict:
	return _loads(row.state_json) or {}


def _loads(raw):
	if not raw:
		return None
	if isinstance(raw, dict | list):
		return raw
	try:
		return json.loads(raw)
	except (TypeError, ValueError):
		return None


def _claim(run: str, src: str, dst: str, **extra) -> bool:
	"""Move the run from ``src`` to ``dst`` under its row lock; False when another job
	already moved it."""
	if frappe.db.get_value(RUN, run, "status", for_update=True) != src:
		return False
	frappe.db.set_value(RUN, run, {"status": dst, **extra})
	return True


def _rollback_to(savepoint: str | None) -> None:
	if not savepoint:
		return
	try:
		frappe.db.rollback(save_point=savepoint)
	except Exception:
		# The savepoint is gone when a commit or the database ended the transaction.
		pass
