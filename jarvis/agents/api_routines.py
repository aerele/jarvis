"""Routines API: routines, runs, run steps, copies and the step registry.

Frozen contract (docs/agents-framework-contract.md). Every endpoint returns
``{"ok": True, "data": ...}`` or throws.

Who sees what: a routine belongs to its ``routine_owner``; a person the agent is
shared with also sees the agent owner's routines as read-only templates and may copy
one (their copy runs as them). Runs and run steps are shown ONLY to the run person,
for every role (System Manager included). Routine rows are written only through
``jarvis.agents.routine_store``; runs only through ``jarvis.agents.runner``."""

from __future__ import annotations

import json

import frappe
from frappe import _
from frappe.utils import cint

from jarvis.agents import access, routine_store, runner, schedule_text, step_registry
from jarvis.permissions import refuse_in_tool_dispatch, require_jarvis_user

ROUTINE = "Jarvis Routine"
ROUTINE_STEP = "Jarvis Routine Step"
RUN = "Jarvis Routine Run"
RUN_STEP = "Jarvis Routine Run Step"
AGENT = "Jarvis User Agent"
MAX_LIMIT = 200
MAX_GATE_ITEMS = 50
MAX_DRAFTS = 50
APPROVAL_REQUEST = "Jarvis Approval Request"
# A test run ("Try it") says what starts the routine for real, by the routine's kind at the
# test's start (``steps.START_KEY``). A kind that brings values says the test had none.
TRY_STARTS = {
	"manual": "For real, it runs when you run it.",
	"schedule": "For real, it runs on its schedule.",
	"document_event": "For real, a record change starts it. This test had no record, so steps that read it found none.",
	"state_reached": "For real, a record that reaches its state starts it. This test had no record, so steps that read it found none.",
	"webhook": "For real, a call to its web address starts it. This test had no call, so steps that read the call found nothing.",
	"app_event": "For real, a new event in the app starts it. This test had no event, so steps that read it found nothing.",
}
_ROUTINE_FIELDS = (
	"name",
	"agent",
	"routine_owner",
	"title",
	"enabled",
	"version",
	"trigger_type",
	"cron",
	"timezone",
	"skip_holidays",
	"holiday_list",
	"event_doctype",
	"event",
	"event_condition",
	"max_items",
	"max_model_calls",
	"next_run_at",
	"ask_first",
	"needs_fix",
)
# What a copy takes from the template (never the owner, the switch or server fields).
_COPY_FIELDS = (
	"agent",
	"title",
	"trigger_type",
	"cron",
	"timezone",
	"skip_holidays",
	"holiday_list",
	"event_doctype",
	"event",
	"event_condition",
	"max_items",
	"max_model_calls",
	# A copy keeps "Ask me first": a copy never asks less than its template.
	"ask_first",
)
_RUN_FIELDS = (
	"name",
	"routine",
	"status",
	"current_step",
	"trigger",
	"run_user",
	"started_at",
	"finished_at",
	"error",
	"exceptions_json",
	"approval_request",
	"creation",
)
_STEP_FIELDS = (
	"run",
	"step_no",
	"step",
	"label",
	"status",
	"model_used",
	"run_as",
	"duration_ms",
	"input_json",
	"output_json",
	"error_message",
	"creation",
)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def list_routines(agent: str) -> dict:
	"""``data``: [RoutineDTO], the caller's own routines plus the owner's routine
	templates when the agent is shared with the caller."""
	user = frappe.session.user
	owner = frappe.db.get_value(AGENT, agent, "owner")
	own = frappe.get_list(
		ROUTINE,
		filters={"agent": agent, "routine_owner": user},
		fields=list(_ROUTINE_FIELDS),
		order_by="creation asc",
	)
	shared = owner is not None and (owner == user or access.may_use(agent, user))
	# the same answer for a missing agent and one not shared with the caller; a person who
	# lost access still sees (and can delete) the routines they already have there
	if owner is None or not (shared or own):
		raise frappe.DoesNotExistError(_("Agent not found."))
	templates = []
	if owner != user and shared:
		# system context: the agent owner's routines, shown read only to a person the
		# owner shared the agent with (may_use checked just above)
		templates = frappe.get_all(
			ROUTINE,
			filters={"agent": agent, "routine_owner": owner},
			fields=list(_ROUTINE_FIELDS),
			order_by="creation asc",
		)
	return {"ok": True, "data": _routine_dtos([*own, *templates], user)}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def get_routine(name: str) -> dict:
	"""``data``: RoutineDTO."""
	user = frappe.session.user
	return {"ok": True, "data": _routine_dtos([_readable_routine(name, user)], user)[0]}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def copy_routine(name: str) -> dict:
	"""A shared user's own disabled copy. ``data``: RoutineDTO of the copy."""
	user = frappe.session.user
	row = _readable_routine(name, user)
	values = {field: row.get(field) for field in _COPY_FIELDS}
	values["steps"] = [
		{k: step[k] for k in ("step_no", "step", "params_json", "out", "label")}
		for step in _steps_of([name])[name]
	]
	copy = routine_store.save_routine(values, owner=user)
	return get_routine(copy)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def set_routine_enabled(name: str, enabled: int | str | bool) -> dict:
	"""Routine owner only. ``data``: RoutineDTO."""
	routine_store.set_enabled(name, _truthy(enabled), owner=frappe.session.user)
	return get_routine(name)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def delete_routine(name: str) -> dict:
	"""Routine owner only. ``data``: ``{"name": name}``."""
	routine_store.delete_routine(name, owner=frappe.session.user)
	return {"ok": True, "data": {"name": name}}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def run_routine_now(name: str) -> dict:
	"""Routine owner only. ``data``: RunDTO of the queued run."""
	refuse_in_tool_dispatch()  # security review finding 9: a person's own action, never a tool's
	run = runner.start(name, trigger="manual", run_user=frappe.session.user)
	return get_run(run)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def try_routine(name: str) -> dict:
	"""SLC-RC2 "Try it": a test run of the routine. It reads and thinks for real, stops before
	its first change, sends no notice and changes nothing; it counts as one run of the day's
	budget. Routine owner only, like ``run_routine_now``; a draft agent's routine is open to its
	owner only (the door's ``try`` kind). ``data``: RunDTO of the queued test run; follow it with
	``get_run``: its ``test`` key carries the result once the run ends."""
	refuse_in_tool_dispatch()  # security review finding 9: a person's own action, never a tool's
	run = runner.start(name, trigger=runner.DRY_RUN, run_user=frappe.session.user)
	return get_run(run)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def list_runs(routine: str, limit: int = 20) -> dict:
	"""``data``: [RunDTO] of one routine, newest first: the caller's own runs only."""
	run = frappe.qb.DocType(RUN)
	return {"ok": True, "data": _run_dtos(_own_runs(run.routine == routine, limit))}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def list_agent_runs(agent: str, limit: int = 50) -> dict:
	"""``data``: [RunDTO] of the caller's runs of every routine of one agent, newest first."""
	routine = frappe.qb.DocType(ROUTINE)
	return {"ok": True, "data": _run_dtos(_own_runs(routine.agent == agent, limit))}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def get_run(name: str) -> dict:
	"""``data``: RunDTO. The run person only."""
	return {"ok": True, "data": run_dto(name)}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def retry_run(name: str) -> dict:
	"""A failed or stopped run starts again as a new run. ``data``: RunDTO of the new run."""
	refuse_in_tool_dispatch()  # security review finding 9: a person's own action, never a tool's
	return get_run(runner.retry(name, frappe.session.user))


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def stop_run(name: str) -> dict:
	"""The run person stops a queued, running or waiting run; a waiting gate request is
	closed and no later step runs. ``data``: RunDTO."""
	refuse_in_tool_dispatch()  # security review finding 9: a person's own action, never a tool's
	runner.stop(name, frappe.session.user)
	return get_run(name)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def list_steps() -> dict:
	"""``data``: the step registry, [{step, label, kind, params_schema}]."""
	return {"ok": True, "data": step_registry.describe()}


# Routines


def _readable_routine(name: str, user: str):
	"""The routine when ``user`` owns it, or when it is the agent owner's routine and
	``user`` may use the agent (a template). Raises ``frappe.PermissionError`` else."""
	# system context: the rule below decides who may read the row
	row = frappe.db.get_value(ROUTINE, name, list(_ROUTINE_FIELDS), as_dict=True)
	if row and row.routine_owner == user:
		return row
	if row and frappe.db.get_value(AGENT, row.agent, "owner") == row.routine_owner:
		if access.may_use(row.agent, user):
			return row
	frappe.throw(_("You cannot open this routine."), frappe.PermissionError)


def _routine_dtos(rows: list, user: str) -> list[dict]:
	names = [r.name for r in rows]
	steps = _steps_of(names)
	last = _last_runs(names, user)
	return [_routine_dto(r, steps.get(r.name, []), last.get(r.name), user) for r in rows]


def _schedule_words(row) -> str:
	"""The plain words of a schedule (empty for any other trigger), in the site's clock."""
	if (row.trigger_type or "manual") != "schedule":
		return ""
	return schedule_text.plain(row.cron, row.timezone)[0]


def _routine_dto(row, steps: list, last_run, user: str) -> dict:
	is_owner = row.routine_owner == user
	return {
		"name": row.name,
		"agent": row.agent,
		"title": row.title,
		"enabled": cint(row.enabled),
		"version": cint(row.version),
		"trigger": {
			"type": row.trigger_type or "manual",
			"cron": row.cron,
			"timezone": row.timezone,
			"schedule_text": _schedule_words(row),
			"skip_holidays": cint(row.skip_holidays),
			"event_doctype": row.event_doctype,
			"event": row.event,
			"event_condition": row.event_condition,
		},
		"steps": [
			{
				"step_no": s["step_no"],
				"step": s["step"],
				"label": s["label"],
				"out": s.get("out") or "",
				"params": step_registry.params_of(s) or {},
			}
			for s in steps
		],
		"last_run": last_run,
		"next_run_at": row.next_run_at,
		"routine_owner": row.routine_owner,
		"is_owner": is_owner,
		"is_template": not is_owner,
		# M-104: "Run by itself" (0) or "Ask me first" (1) for ERP changes.
		"ask_first": cint(row.get("ask_first")),
		# A plain note when the routine was switched off for a step that is not clear.
		"needs_fix": row.get("needs_fix") or "",
	}


def _steps_of(names: list) -> dict[str, list]:
	if not names:
		return {}
	# system context: child rows of routines the caller may read (filtered above)
	rows = frappe.get_all(
		ROUTINE_STEP,
		filters={"parent": ["in", names], "parenttype": ROUTINE, "parentfield": "steps"},
		fields=["parent", "step_no", "step", "params_json", "out", "label", "idx"],
		order_by="idx asc",
	)
	out: dict[str, list] = {}
	for r in rows:
		params = r.params_json if isinstance(r.params_json, str) else json.dumps(r.params_json or {})
		out.setdefault(r.parent, []).append(
			{
				"step_no": cint(r.step_no) or cint(r.idx),
				"step": r.step,
				"params_json": params,
				"out": r.out or "",
				"label": r.label or "",
			}
		)
	return out


def _last_runs(names: list, user: str) -> dict:
	if not names:
		return {}
	run = frappe.qb.DocType(RUN)
	# system context: the caller's own runs only (run_user = session user)
	rows = (
		frappe.qb.from_(run)
		.select(run.name, run.routine, run.status, run.finished_at, run.trigger)
		.where(run.routine.isin(names) & (run.run_user == user))
		.orderby(run.creation, order=frappe.qb.desc)
		.run(as_dict=True)
	)
	last: dict = {}
	for r in rows:
		# ``trigger`` tells a test run ("dry_run") from a real one.
		last.setdefault(
			r.routine,
			{"name": r.name, "status": r.status, "finished_at": r.finished_at, "trigger": r.trigger},
		)
	return last


# Runs


def run_dto(name: str) -> dict:
	"""The RunDTO of one of the session user's own runs (``get_run`` and the builder's
	``try_routine``). Raises ``frappe.PermissionError`` for any other run."""
	rows = _own_runs(frappe.qb.DocType(RUN).name == name, 1)
	if not rows:
		frappe.throw(_("You can only open your own runs."), frappe.PermissionError)
	return _run_dtos(rows)[0]


def _own_runs(condition, limit) -> list:
	"""The caller's runs (``run_user`` = session user, every role) matching
	``condition``, newest first, with the routine title."""
	run, routine = frappe.qb.DocType(RUN), frappe.qb.DocType(ROUTINE)
	limit = max(1, min(cint(limit) or 20, MAX_LIMIT))
	# system context: Jarvis User has no role read on runs; the filter on run_user is
	# the row rule ("Row access")
	return (
		frappe.qb.from_(run)
		.left_join(routine)
		.on(routine.name == run.routine)
		.select(*[run[f] for f in _RUN_FIELDS], routine.title.as_("routine_title"))
		.where((run.run_user == frappe.session.user) & condition)
		.orderby(run.creation, order=frappe.qb.desc)
		.limit(limit)
		.run(as_dict=True)
	)


def _run_dtos(rows: list) -> list[dict]:
	names = [r.name for r in rows]
	steps: dict[str, list] = {}
	notices: dict[str, list] = {}
	if names:
		step = frappe.qb.DocType(RUN_STEP)
		# system context: steps of the caller's own runs (names filtered above)
		for s in (
			frappe.qb.from_(step)
			.select(*[step[f] for f in _STEP_FIELDS])
			.where(step.run.isin(names))
			.orderby(step.step_no)
			.orderby(step.creation)
			.run(as_dict=True)
		):
			steps.setdefault(s.run, []).append(_step_dto(s))
			if text := _unsent_notice(s):
				notices.setdefault(s.run, []).append(text)
	gates = _gates(rows)
	tries = _try_results(rows, notices)
	drafts = _run_drafts(names)
	return [
		{
			"name": r.name,
			"routine": r.routine,
			"routine_title": r.routine_title,
			"status": r.status,
			"current_step": cint(r.current_step),
			"trigger": r.trigger,
			"run_user": r.run_user,
			"started_at": r.started_at,
			"finished_at": r.finished_at,
			"error": r.error,
			"steps": steps.get(r.name, []),
			"exceptions": _loads(r.exceptions_json) or [],
			"approval_request": r.approval_request,
			"approval": gates.get(r.name),
			# SLC-RC2: the result of a test run ("Try it"), None for every other run.
			"test": tries.get(r.name),
			# STEP-3: the drafts this run made that are still drafts and that the caller may read.
			"drafts": drafts.get(r.name, []),
		}
		for r in rows
	]


def _run_drafts(names: list) -> dict:
	"""``{run name: [{doctype, name, url}]}`` for the runs of ``names`` that kept drafts (STEP-3):
	only the ones still in draft that the session user may read (the same list the review notice
	makes), at most ``MAX_DRAFTS`` per run. A run with none, or any error, gives no entry."""
	if not names:
		return {}
	from jarvis.agents.steps import DRAFTS_KEY, flow

	run = frappe.qb.DocType(RUN)
	# system context: the state of the caller's own runs (names filtered by the caller); only
	# runs that kept a draft are loaded
	states = (
		frappe.qb.from_(run)
		.select(run.name, run.state_json)
		.where(run.name.isin(names) & run.state_json.like(f"%{DRAFTS_KEY}%"))
		.run(as_dict=True)
	)
	out: dict[str, list] = {}
	for r in states:
		try:
			state = _loads(r.state_json)
			ctx = frappe._dict(state=state if isinstance(state, dict) else {})
			if found := flow.review_drafts(ctx)[:MAX_DRAFTS]:
				out[r.name] = [{k: d[k] for k in ("doctype", "name", "url")} for d in found]
		except Exception:
			frappe.clear_last_message()
	return out


def _try_results(rows: list, notices: dict) -> dict:
	"""``{run name: TestDTO}`` for the test runs among ``rows`` (``trigger`` "dry_run")."""
	names = [r.name for r in rows if r.trigger == runner.DRY_RUN]
	if not names:
		return {}
	run = frappe.qb.DocType(RUN)
	# system context: the state of the caller's own runs (rows filtered above); read only for
	# test runs, so a list of real runs never loads their state
	states = {
		r.name: r.state_json
		for r in frappe.qb.from_(run)
		.select(run.name, run.state_json)
		.where(run.name.isin(names))
		.run(as_dict=True)
	}
	return {
		r.name: try_result(r.status, _loads(states.get(r.name)) or {}, notices.get(r.name, []))
		for r in rows
		if r.name in states
	}


def try_result(status: str, state: dict, notices: list) -> dict:
	"""TestDTO, what a "Try it" screen shows (U5): ``finished`` (the run ended), ``sentence``
	("This was a test. Nothing was changed.", once it completed), ``will`` (one plain line per
	change step), ``changes`` (each change as the approval card shows it, at most
	``MAX_GATE_ITEMS``) with ``changes_total`` and ``labels``, ``notes`` (changes it refused or
	skipped) and ``notices`` (the text a notice step would have sent). The plan exists only once
	the run reached its first change step; a routine with no change step has none. ``start`` is
	the routine's kind when the test started and ``start_words`` what starts it for real ("" for
	a test run from before the kind was kept)."""
	from jarvis.agents import steps as S
	from jarvis.agents.steps import plan

	state = state if isinstance(state, dict) else {}
	kind = state.get(S.START_KEY)
	kind = kind if kind in TRY_STARTS else ""
	_no, snap = plan.snapshot(state)
	snap = snap or {}
	entries = [e for e in snap.get("items") or [] if isinstance(e, dict)]
	shown = entries[:MAX_GATE_ITEMS]
	return {
		"finished": int(status not in runner.ACTIVE),
		"sentence": _(runner.TEST_DONE) if status == "completed" else "",
		"will": [w for w in snap.get("will") or [] if isinstance(w, str)],
		"changes": [e.get("shown") or {} for e in shown],
		"changes_total": len(entries),
		"labels": plan.entry_labels(shown),
		"notes": [n for n in state.get(S.NOTES_KEY) or [] if isinstance(n, str)],
		"notices": list(notices),
		"start": kind,
		"start_words": _(TRY_STARTS[kind]) if kind else "",
	}


def _unsent_notice(step) -> str:
	"""The text a notice step of a test run kept instead of sending it, or ""."""
	if step.step != "notify.owner":
		return ""
	out = _loads(step.output_json)
	if not isinstance(out, dict) or not out.get("test"):
		return ""
	text = out.get("text")
	return text if isinstance(text, str) else ""


def _gates(rows: list) -> dict:
	"""``{run name: {name, status, can_act, items, labels, will}}`` for the runs waiting for
	their owner's answer ("Ask me first"). ``items`` are the changes exactly as the card shows
	them (``shown`` of the run's plan, the same plan the write steps replay, at most
	``MAX_GATE_ITEMS``); ``will`` is the plain words of what approving does; ``labels`` maps
	each key to the field label (display only)."""
	waiting = {
		r.approval_request: r.name for r in rows if r.status == "waiting_approval" and r.approval_request
	}
	if not waiting:
		return {}
	request, run = frappe.qb.DocType(APPROVAL_REQUEST), frappe.qb.DocType(RUN)
	# system context: the requests of the caller's own waiting runs (rows filtered above)
	found = (
		frappe.qb.from_(request)
		.join(run)
		.on(run.name == request.routine_run)
		.select(request.name, request.status, run.state_json)
		.where(request.name.isin(list(waiting)) & (run.name.isin(list(waiting.values()))))
		.run(as_dict=True)
	)
	out = {}
	for g in found:
		from jarvis.agents.steps import plan

		snapshot = _snapshot(g.state_json, g.name)
		entries = (snapshot.get("items") or [])[:MAX_GATE_ITEMS]
		out[waiting[g.name]] = {
			"name": g.name,
			"status": g.status,
			"can_act": 1,  # the run person is the routine owner: _own_runs only returns their runs
			"items": [e.get("shown") or {} for e in entries],
			"labels": plan.entry_labels(entries),
			"will": list(snapshot.get("will") or []),
		}
	return out


def _snapshot(state_json, request: str) -> dict:
	"""The run's plan when it belongs to ``request``, else empty."""
	from jarvis.agents.steps import plan

	_no, snapshot = plan.snapshot(_loads(state_json) or {})
	return snapshot if snapshot and snapshot.get("request") == request else {}


def _step_dto(s) -> dict:
	inp = _loads(s.input_json) or {}
	return {
		"step_no": cint(s.step_no),
		"step": s.step,
		"label": s.label or "",
		"status": s.status,
		"model_used": s.model_used,
		"run_as": s.run_as,
		"duration_ms": cint(s.duration_ms),
		"output_summary": _summary(_loads(s.output_json)),
		"input_summary": inp.get("input") if isinstance(inp, dict) else "",
		"error": s.error_message or None,
	}


def _summary(value) -> str:
	from jarvis.agents.steps import summary

	return summary(value)


def _loads(raw):
	if not raw:
		return None
	if isinstance(raw, dict | list):
		return raw
	try:
		return json.loads(raw)
	except (TypeError, ValueError):
		return None


def _truthy(value) -> bool:
	if isinstance(value, str):
		return value.strip().lower() in ("1", "true", "yes", "on")
	return bool(cint(value))
