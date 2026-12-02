"""The routine runner: start, execute, the approval gate, resume, retry and the reaper.

Identity (spec section 4, Review Focus 3): every step runs under ``impersonate`` as
the run person, who is always the routine's owner (a shared user runs their own copy,
never the owner's routine). Write steps come after an approved gate and run as the
approver, who must also be the routine owner and must still be allowed to use the
agent when the run resumes.

Never twice: a run started with a dedupe key exists once (unique index), and every
item a write step commits leaves a key ``<step_no>:<item>`` in the run's
``state_json`` in the same transaction as the write. A retry is a NEW run that copies
the old run's state (outputs before the failed step, the committed keys, the step
list and the approval) and starts at the failed step, so a committed item is never
written again.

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
* The confirm card: the ``gate.approval`` step; write steps refuse to run without an
  approval from the routine owner.
* The write-risk guard (structure refused, sensitive records, no-commit fence): writes
  go through ``api.dispatch_confirmed(..., uncarded=True)``, which runs it.
* Error envelope, the write's savepoint, the audit line, the Agent Write row
  (provenance ``approval``, name = run) and the activity events: reads go through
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

from jarvis.agents import access, door, run_reply, step_registry
from jarvis.agents import steps as S
from jarvis.agents.steps import erp, flow, plan, think
from jarvis.chat import txn

ROUTINE = "Jarvis Routine"
ROUTINE_STEP = "Jarvis Routine Step"
RUN = "Jarvis Routine Run"
RUN_STEP = "Jarvis Routine Run Step"
APPROVAL = "Jarvis Approval Request"
TRIGGERS = ("manual", "schedule", "document_event", "dry_run")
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
	"think.json": think.think_json,
	"check.rule": flow.check_rule,
	"gate.approval": flow.gate,
	"erp.create_draft": erp.create_draft,
	"erp.update": erp.update,
	"erp.send_email": erp.send_email,
	"notify.owner": flow.notify_owner,
}
NOT_APPROVER = "Only the routine owner can approve this run."
LOST_ACCESS = "The run person cannot use this agent now, so the run stopped."
APPROVER_LOST = "The approver cannot use this agent now, so the run stopped."
NO_APPROVAL = "This step needs an approval first."
STUCK = "The run stopped responding."
REJECTED = "The approval was rejected, so the run stopped."
DISMISSED = "The approval was dismissed, so the run stopped."
STOPPED = "You stopped this run."
ACTIVE = ("queued", "running", "waiting_approval")
BUDGET = "The run used all its model calls, so it stopped."
INTERNAL = "This step stopped with an error. An administrator can read the Error Log."


# Start


class RoutineBusy(frappe.ValidationError):
	"""The routine already has a run in progress. A trigger skips its start on this and
	says nothing to the person; "Run now" shows the sentence."""


def _lock_routine(routine: str) -> None:
	"""Lock the routine row (``for_update``) until the caller's transaction ends, which
	is after the new run row is inserted: a second start in parallel waits here."""
	# system context: the routine row of a start the caller already checked
	frappe.db.get_value(ROUTINE, routine, "name", for_update=True)


def _claim_start(routine: str, key: str | None) -> str | None:
	"""One run of a routine at a time, for every trigger and for retry. Returns the run
	that already holds ``key``; raises ``RoutineBusy`` while a run is active.

	Decided on the rows as committed NOW. A start that waited on the routine lock still
	reads its old snapshot with a plain read, so it would miss the run the start before
	it just committed and queue a second one. The reads here lock (``for_update``) inside
	``txn.current_reads``, so they see that run and never fail with 1020, which would
	drop the caller's whole transaction (a document event runs inside the user's save).
	The run row's status is the claim: every end of a run (completed, failed, stopped,
	expired, rejected, ``reap_stuck_runs`` after a crash) moves it out of ``ACTIVE``."""
	try:
		with txn.current_reads():
			_lock_routine(routine)  # parallel starts of one routine queue up here
			if key and (existing := frappe.db.get_value(RUN, {"dedupe_key": key}, "name", for_update=True)):
				return existing
			busy = _active_run(routine)
	except frappe.QueryTimeoutError:
		# Lock wait timeout: only the statement rolled back (innodb_rollback_on_timeout is
		# off), the caller's transaction stands. Another start or the run holds the routine.
		frappe.throw(_(BUSY), RoutineBusy)
	if busy:
		frappe.throw(_(BUSY), RoutineBusy)
	return None


def _active_run(routine: str) -> str | None:
	"""A queued, running or waiting run of ``routine``, read with a lock. Forced onto the
	``routine`` index: through ``status`` the lock would also take the active runs of
	every other routine, whose jobs write their rows all the time."""
	Run = frappe.qb.DocType(RUN)
	rows = (
		frappe.qb.from_(Run)
		.force_index("routine")
		.select(Run.name)
		.where((Run.routine == routine) & Run.status.isin(list(ACTIVE)))
		.limit(1)
		.for_update()
		.run(pluck=True)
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
	if trigger in ("schedule", "document_event") and not cint(row.enabled):
		# read fresh: a trigger's cached list can be minutes old. "Run now" and a dry run stay open to the owner.
		frappe.throw(_("This routine is switched off."), frappe.PermissionError)
	if existing := _claim_start(routine, key):
		return existing
	_count_start(routine)
	step_rows = _routine_steps(routine)
	step_registry.check_steps(step_rows, agent=row.agent)
	receipt = door.admit(row.agent, run_user, kind="routine")
	state = {
		S.STEPS_KEY: step_rows,
		S.COMMITTED_KEY: [],
		S.LIMITS_KEY: {
			"max_items": cint(row.max_items) or 50,
			"max_model_calls": cint(row.max_model_calls) or 60,
		},
		S.CONTEXT: context,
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
	return _insert_run(values, state, key, receipt)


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


def _count_start(routine: str) -> None:
	"""At most ``MAX_STARTS_PER_HOUR`` starts per routine per clock hour. Counted before
	``door.admit``, so a refused start uses no run of the budget. Fails closed."""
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
		resume(run)  # a queued run with a request is an approved gate
		return
	token = frappe.generate_hash(length=16)
	if not _claim(
		run, "queued", "running", started_at=now_datetime(), job_token=token, heartbeat_at=now_datetime()
	):
		return
	_commit()
	_drive(run, token)


def resume(run: str, decided_by: str | None = None) -> None:
	"""The job after an approved gate. The approver is read from the request row, never
	from the job: it must be the routine owner and the run person, and may still use
	the agent; else the run fails and nothing is written."""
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
	gate_no = cint(row.current_step)
	frappe.db.set_value(RUN_STEP, {"run": run, "step_no": gate_no, "status": "waiting"}, "status", "ok")
	state[S.APPROVER_KEY] = approver
	nxt = _next_step_no(state, gate_no)
	frappe.db.set_value(RUN, run, {"state_json": S.dumps(state), "current_step": nxt})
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
			ctx = S.StepContext(
				run=run,
				routine=row.routine,
				title=routine.title or "",
				agent=routine.agent,
				run_user=row.run_user,
				step_no=cint(step_row.get("step_no")),
				label=step_row.get("label") or step_registry.STEPS[step_row["step"]].label,
				state=state,
				max_items=cint(limits.get("max_items")) or 50,
				max_model_calls=cint(limits.get("max_model_calls")) or 60,
				model_calls=model_calls,
				exceptions=exceptions,
				job_token=token,
			)
			outcome = _run_step(ctx, step_row)
			model_calls = ctx.model_calls
			summary_line = ctx.summary_line or summary_line
			if outcome != "ok":
				return
		final = frappe.db.get_value(RUN, run, ["status", "job_token"], as_dict=True)
		if final.status == "running" and final.job_token == token:
			_finish(run, "completed", summary_line)
			if summary_line:
				_notify_done(run, summary_line)
	finally:
		frappe.flags.in_agent_routine, frappe.flags.agent_routine_agent = previous


def _run_step(ctx: S.StepContext, step_row: dict) -> str:
	"""Run one step and record it. Returns ``ok``, or ``parked``/``failed``/``stopped``
	after the run row says so."""
	from jarvis._session import impersonate

	spec = step_registry.STEPS[step_row["step"]]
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
	try:
		with impersonate(ctx.run_user):
			output = HANDLERS[spec.name](ctx, params)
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
				"state_json": S.dumps(ctx.state),  # the gate's approved-values snapshot
				**_progress(ctx),
			},
		)
		_commit()
		run_reply.tell(ctx.run, "waiting")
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
	except S.StepError as e:
		_rollback_to(savepoint)
		_record(ctx, base, "error", started, code=e.code, message=e.message)
		_finish(ctx.run, "failed", e.message, ctx=ctx, label=ctx.label)
		return "failed"
	except Exception:
		_rollback_to(savepoint)
		log = frappe.log_error(title=f"Routine step failed: {ctx.run} step {ctx.step_no}")
		_record(ctx, base, "error", started, code="internal", message=_(INTERNAL), log=log)
		_finish(ctx.run, "failed", _(INTERNAL), ctx=ctx, label=ctx.label)
		return "failed"
	out_name = (step_row.get("out") or "").strip()
	if out_name:
		ctx.state[out_name] = output
		lineage = ctx.state.setdefault(S.SOURCES_KEY, {})
		for suffix, pointers in ctx.out_sources.items():
			lineage[f"{out_name}.{suffix}" if suffix else out_name] = pointers
	_record(ctx, base, "ok", started, output=output)
	nxt = _next_step_no(ctx.state, ctx.step_no)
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


def decide_gate(request, decision: str, approve: bool) -> dict:
	"""The Routine branch of ``approvals_api.decide``. Only the run's request counts
	(``Run.approval_request``), only the routine owner (who is the run person) may
	decide, and only while the run waits. Approve queues ``resume``; reject stops."""
	run = frappe.db.get_value(
		RUN, {"approval_request": request.name}, ["name", "run_user", "routine"], as_dict=True
	)
	if not run or request.get("routine_run") != run.name:
		frappe.throw(_("This approval does not belong to a routine run."))
	user = frappe.session.user
	owner = frappe.db.get_value(ROUTINE, run.routine, "routine_owner")
	if user != run.run_user or user != owner:
		frappe.throw(_(NOT_APPROVER), frappe.PermissionError)
	if frappe.db.get_value(APPROVAL, request.name, "status", for_update=True) != "Pending":
		frappe.throw(_("This approval is already decided."))
	if frappe.db.get_value(RUN, run.name, "status", for_update=True) != "waiting_approval":
		frappe.throw(_("This run is not waiting for approval."))
	status = "Approved" if approve else "Rejected"
	frappe.db.set_value(
		APPROVAL,
		request.name,
		{"status": status, "decision": decision[:140], "decided_by": user, "decided_at": now_datetime()},
	)
	if approve:
		frappe.db.set_value(RUN, run.name, "status", "queued")
		_enqueue("jarvis.agents.runner.resume", run=run.name, decided_by=user)
	else:
		frappe.db.set_value(RUN_STEP, {"run": run.name, "status": "waiting"}, "status", "skipped")
		_finish(run.name, "stopped", _(REJECTED), commit=False)
	request.reload()
	request.run_method("on_update")
	return {"ok": True, "status": status, "resumed": False, "queued": bool(approve)}


def _check_approver(ctx: S.StepContext) -> str:
	"""The approver a write step runs as: the run's approval, given by the routine owner
	(who is the run person), who may still use the agent."""
	approver = ctx.state.get(S.APPROVER_KEY)
	if not approver:
		raise S.StepError("not_approved", _(NO_APPROVAL))
	owner = frappe.db.get_value(ROUTINE, ctx.routine, "routine_owner")
	if approver != ctx.run_user or approver != owner:
		raise S.StepError("not_approved", _(NOT_APPROVER))
	if not access.may_use(ctx.agent, approver):
		raise S.StepError("access_lost", _(APPROVER_LOST))
	return approver


def _persist_committed(ctx: S.StepContext) -> None:
	"""Store the committed keys with the write they record, then commit both."""
	frappe.db.set_value(RUN, ctx.run, {"state_json": S.dumps(ctx.state), "heartbeat_at": now_datetime()})
	_commit()


def _reload_committed(ctx: S.StepContext) -> None:
	stored = _loads(frappe.db.get_value(RUN, ctx.run, "state_json")) or {}
	ctx.state[S.COMMITTED_KEY] = list(stored.get(S.COMMITTED_KEY) or [])


# Retry


def retry(run: str, by: str) -> str:
	"""Start a failed or stopped run again as a NEW run, from its failed step, and return
	the new run's name. Only the run person may retry; the new run passes the door and
	the tool check again. It copies the old run's step list, the outputs of the steps
	before the failed one, the committed keys and the approval, so no item is written
	twice; a run stopped at its gate asks for approval again. A stopped run, and a run
	whose approval is more than 24 hours old, start again at the gate and ask again
	(``_retry_start``). A second retry of the same run returns the first retry."""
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
	if existing := _claim_start(row.routine, key):
		return existing
	_count_start(row.routine)
	old = _state(row)
	rows = old.get(S.STEPS_KEY) or []
	step_registry.check_steps(rows, agent=routine.agent)
	receipt = door.admit(routine.agent, by, kind="routine")
	failed_no = cint(row.current_step)
	start_no = _retry_start(row, old, failed_no)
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
			S.LIMITS_KEY: old.get(S.LIMITS_KEY) or {},
			S.ORIGIN_KEY: old.get(S.ORIGIN_KEY) or run,
			# the approved snapshots of the gates before the first step to run, and the
			# lineage of the outputs kept
			S.GATE_KEY: {k: v for k, v in (old.get(S.GATE_KEY) or {}).items() if cint(k) < start_no},
			S.SOURCES_KEY: {
				k: v for k, v in (old.get(S.SOURCES_KEY) or {}).items() if k.split(".", 1)[0] in before
			},
		}
	)
	if start_no == failed_no and old.get(S.APPROVER_KEY) == by:
		state[S.APPROVER_KEY] = by  # a gate that asks again sets its own approver
	values = {
		"routine": row.routine,
		"routine_version": cint(row.routine_version),
		"run_user": by,
		"trigger": row.trigger,
		"current_step": start_no,
		# a run stopped for its model budget never retries into a fresh budget
		"model_calls": cint(row.model_calls),
	}
	return _insert_run(values, state, key, receipt)


def _retry_start(row, old: dict, failed_no: int) -> int:
	"""The step a retry starts at: the failed step, unless its approval may not be used
	again. A stopped run never reuses its gate (the person pressed Stop in the middle of
	the writes), and an approval older than 24 hours is not used either: the retry
	starts at that gate, which asks again. Items already written stay in the committed
	keys, so they are not written twice."""
	gate_no = plan.gate_before(old, failed_no)
	if gate_no is None:
		return failed_no
	if row.status != "stopped":
		request = ((old.get(S.GATE_KEY) or {}).get(str(gate_no)) or {}).get("request")
		if not request:
			return failed_no  # the gate had nothing to approve, so there is no approval to age
		if plan.approval_fresh(frappe.db.get_value(APPROVAL, request, "decided_at")):
			return failed_no
	return gate_no


# Stop


def stop(run: str, by: str, *, commit: bool = True) -> None:
	"""The run person stops a queued, running or waiting run. The run becomes ``stopped``,
	a waiting gate request is dismissed and no later step runs (``_drive`` and ``resume``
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
	frappe.db.set_value(RUN_STEP, {"run": run, "status": "waiting"}, "status", "skipped")
	frappe.db.set_value(RUN, run, {"status": "stopped", "finished_at": now_datetime(), "error": _(STOPPED)})
	if commit:
		_commit()


# Finish, notices, the reaper


def _finish(run: str, status: str, error: str | None = None, *, ctx=None, label=None, commit=True) -> None:
	values = {"status": status, "finished_at": now_datetime(), "error": error}
	if ctx is not None:
		values.update(_progress(ctx))
	frappe.db.set_value(RUN, run, values)
	if status in ("failed", "stopped"):
		_notify_failure(run, error, label)
	if commit:
		_commit()
		run_reply.tell(run, status, label=label)


def _notify_done(run: str, line: str) -> None:
	"""Tell the owner a run that finished with nothing to approve, in the same words as the run."""
	row = frappe.db.get_value(RUN, run, ["run_user", "routine"], as_dict=True)
	routine = frappe.db.get_value(ROUTINE, row.routine, ["title", "agent"], as_dict=True) or frappe._dict()
	_notify(
		row.run_user,
		routine.agent,
		_("Routine {0} finished").format(routine.title or row.routine),
		line,
		channel=not from_telegram(run),
		routine=row.routine,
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
	user: str, agent: str | None, subject: str, text: str, *, channel: bool = True, routine: str | None = None
) -> str | None:
	"""A notice in the person's bell, plus their linked channel (unless ``channel`` is off)
	when the channels module has ``send``, plus the routine's Telegram group when it has one
	(Amendments 29, slice 2: ``None``, ``"sent"`` or the fall-back sentence). Best effort:
	never raises."""
	group = None
	if routine:
		try:
			from jarvis.agents import telegram_groups

			group = telegram_groups.send_routine_message(routine, subject, text)
		except Exception:
			frappe.log_error(title="Routine group message failed")
			group = "failed"
		if group not in (None, "sent"):
			frappe.log_error(title="Routine group message fell back", message=f"routine={routine}")
	try:
		frappe.get_doc(
			{
				"doctype": "Notification Log",
				"for_user": user,
				"type": "Alert",
				# The bell renders both as HTML: a title or template is text, never markup.
				"subject": frappe.utils.escape_html(subject[:140]),
				"email_content": frappe.utils.escape_html(text or ""),
			}
		).insert(ignore_permissions=True)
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
	or queued for 7 days stops and its pending request is closed. A run whose approval
	was dismissed stops."""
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


def _write(tool: str, args: dict, run: str) -> dict:
	"""A write tool as the session user through the confirmed-write path: the write-risk
	guard (uncarded: sensitive and structure writes are refused), the savepoint, the
	audit line and the Agent Write row (provenance ``approval``, name = the run)."""
	from jarvis import api

	return api.dispatch_confirmed(tool, args, provenance="approval", provenance_name=run, uncarded=True)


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
		["name", "agent", "routine_owner", "title", "version", "max_items", "max_model_calls", "enabled"],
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
