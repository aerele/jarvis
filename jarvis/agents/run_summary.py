"""The Runs view of the agent side panel: one plain-words row per run, and one run in full.

Built from what a run already keeps (its row, its step rows and the drafts in its state), never
a new store. The caller's own runs only (``run_user`` = session user, every role), the same row
rule as ``api_routines``. A run is ``practice`` when it was a dry run ("Try it", the practice)
and ``live`` otherwise.
"""

from __future__ import annotations

import json

import frappe
from frappe import _
from frappe.utils import cint, fmt_money

from jarvis.agents import draft_submit, error_words, runner, step_registry

ROUTINE = "Jarvis Routine"
ROUTINE_STEP = "Jarvis Routine Step"
RUN = "Jarvis Routine Run"
RUN_STEP = "Jarvis Routine Run Step"
MAX_LIMIT = 200
MAX_RECORDS = 50

# run.status -> the one word the panel shows
STATUS_OF = {
	"completed": "done",
	"failed": "failed",
	"running": "running",
	"queued": "running",
	"waiting_approval": "waiting",
	"waiting_agent": "waiting",
	"stopped": "stopped",
}
# A sign-in the person can repair with one button
CONNECT_CODES = ("not_connected", "connector_not_ready", "sign_in_ended", "scope")
# A dry run plans these and does not run them
DRY_NOTES = {"erp.send_email": "stopped before send", "erp.create_draft": "stopped before saving"}
MADE_STEPS = ("erp.create_draft", "erp.send_email", "notify.owner")


def list_for_agent(agent: str, limit: int = 50) -> list[dict]:
	"""One row per run of the caller's own runs of this agent's routines, newest first."""
	routine = frappe.qb.DocType(ROUTINE)
	rows = _own(routine.agent == agent, limit)
	steps = _steps_of([r.name for r in rows])
	drafts = _drafts_of(rows)
	return [_row(r, steps.get(r.name, []), drafts.get(r.name, [])) for r in rows]


def one(name: str) -> dict:
	"""One of the caller's own runs in full. Anyone else's: ``frappe.PermissionError``."""
	rows = _own(frappe.qb.DocType(RUN).name == name, 1)
	if not rows:
		frappe.throw(_("You can only open your own runs."), frappe.PermissionError)
	run = rows[0]
	steps = _steps_of([run.name]).get(run.name, [])
	drafts = _drafts_of(rows).get(run.name, [])
	out = _row(run, steps, drafts)
	out["steps"] = _step_lines(run, steps)
	out["records"] = _records(drafts)
	items = _plan_items(run.name)
	out["worked_on"] = _worked_on(items, {(r["doctype"], r["name"]) for r in out["records"]})
	out["would_send"] = _would_send(items) if out["kind"] == "practice" else None
	out["drafts_total"] = draft_submit.total_line([r for r in out["records"] if r["can_submit"]])
	out["headline"] = _headline(out, out["records"])
	if out["status"] == "failed":
		out.update(_failure(run, steps, bool(out["records"])))
	out["can_stop"] = out["status"] in ("running", "waiting")
	out["can_retry"] = out["status"] in ("failed", "stopped")
	return out


# -- reading ------------------------------------------------------------------- #
def _own(condition, limit) -> list:
	run, routine = frappe.qb.DocType(RUN), frappe.qb.DocType(ROUTINE)
	limit = max(1, min(cint(limit) or 50, MAX_LIMIT))
	# system context: Jarvis User has no role read on runs; the run_user filter is the row rule
	return (
		frappe.qb.from_(run)
		.left_join(routine)
		.on(routine.name == run.routine)
		.select(
			run.name,
			run.routine,
			run.status,
			run.trigger,
			run.started_at,
			run.finished_at,
			run.error,
			run.current_step,
			run.creation,
			routine.title.as_("routine_title"),
			routine.agent,
		)
		.where((run.run_user == frappe.session.user) & condition)
		.orderby(run.creation, order=frappe.qb.desc)
		.limit(limit)
		.run(as_dict=True)
	)


def _steps_of(names: list) -> dict:
	if not names:
		return {}
	step = frappe.qb.DocType(RUN_STEP)
	out: dict[str, list] = {}
	# system context: the steps of the caller's own runs (names filtered by the caller)
	for s in (
		frappe.qb.from_(step)
		.select(
			step.run,
			step.step_no,
			step.step,
			step.label,
			step.status,
			step.error_code,
			(step.output_json == "[]").as_("nothing"),
		)
		.where(step.run.isin(names))
		.orderby(step.step_no)
		.orderby(step.creation)
		.run(as_dict=True)
	):
		out.setdefault(s.run, []).append(s)
	return out


def _drafts_of(rows: list) -> dict:
	"""``{run: [{doctype, name}]}`` the run made (kept in its state), also the ones since submitted."""
	from jarvis.agents.steps import DRAFTS_KEY

	names = [
		r.name for r in rows if r.status in ("completed", "failed", "stopped", "waiting_approval", "running")
	]
	if not names:
		return {}
	run = frappe.qb.DocType(RUN)
	# system context: the state of the caller's own runs; only runs that kept a draft are loaded
	states = (
		frappe.qb.from_(run)
		.select(run.name, run.state_json)
		.where(run.name.isin(names) & run.state_json.like(f"%{DRAFTS_KEY}%"))
		.run(as_dict=True)
	)
	out: dict[str, list] = {}
	for r in states:
		try:
			state = json.loads(r.state_json)
		except (TypeError, ValueError, RecursionError):
			continue
		kept = [
			{
				"doctype": d["doctype"],
				"name": d["name"],
				**({"creation": d["creation"]} if d.get("creation") else {}),
			}
			for d in (state.get(DRAFTS_KEY) if isinstance(state, dict) else None) or []
			if isinstance(d, dict) and isinstance(d.get("doctype"), str) and isinstance(d.get("name"), str)
		]
		if kept:
			out[r.name] = kept[:MAX_RECORDS]
	return out


# -- one row ------------------------------------------------------------------- #
def _row(run, steps: list, drafts: list) -> dict:
	status = STATUS_OF.get(run.status, "stopped")
	return {
		"name": run.name,
		"routine": run.routine,
		"title": run.routine_title or _("Routine"),
		"kind": "practice" if run.trigger == runner.DRY_RUN else "live",
		"status": status,
		"started_at": run.started_at or run.creation,
		"finished_at": run.finished_at,
		"duration_s": _seconds(run.started_at, run.finished_at),
		"outcome": _outcome(run, status, steps, drafts),
	}


def _seconds(start, end):
	if not start or not end:
		return None
	return max(0, int((frappe.utils.get_datetime(end) - frappe.utils.get_datetime(start)).total_seconds()))


def _outcome(run, status: str, steps: list, drafts: list) -> str:
	"""The one phrase after the time: what the run did, or why it failed, in words."""
	if status == "failed":
		return _reason(run, _failed_step(steps))
	if status == "waiting":
		return _("Waiting for you")
	if status == "stopped":
		return _("Stopped")
	if status != "done":
		return ""
	if drafts:
		return _("{0} drafts made").format(len(drafts)) if len(drafts) > 1 else _("1 draft made")
	if run.trigger == runner.DRY_RUN:
		return _("Nothing saved or sent")
	if any(s.step == "notify.owner" and s.status == "ok" for s in steps):
		return _("reminder sent")
	return ""


def _failed_step(steps: list):
	return next((s for s in steps if s.status == "error"), None)


# -- the failure --------------------------------------------------------------- #
def _failure_app(run, step) -> str:
	"""The app key the failed step used (its routine step's params), or ""."""
	if not step:
		return ""
	rs = frappe.qb.DocType(ROUTINE_STEP)
	# system context: the step list of the caller's own run's routine
	raw = (
		frappe.qb.from_(rs)
		.select(rs.params_json)
		.where((rs.parent == run.routine) & (rs.step_no == step.step_no))
		.run(pluck=True)
	)
	try:
		params = json.loads(raw[0]) if raw and raw[0] else {}
	except (TypeError, ValueError, RecursionError):
		return ""
	app = params.get("app") if isinstance(params, dict) else ""
	return app if isinstance(app, str) else ""


def _app_label(app: str) -> str:
	from jarvis.agents import agent_apps

	if not app:
		return _("the app")
	label = agent_apps.labels([app]).get(app) or app
	return label if label != app else app.title()


def _reason(run, step) -> str:
	"""The plain sentence for a failed run: a sign-in that ended says so; any other failure keeps
	the words the runner already wrote (no exception, no code)."""
	code = (step.error_code if step else "") or ""
	if code in CONNECT_CODES:
		label = _app_label(_failure_app(run, step))
		return {
			"not_connected": _("{0} is not connected.").format(label),
			"connector_not_ready": _("{0} is not connected.").format(label),
			"sign_in_ended": _("Your {0} sign-in has ended.").format(label),
			"scope": _("{0} needs a permission you did not give.").format(label),
		}[code]
	return run.error or error_words.for_code(code)


def _failure(run, steps: list, made: bool) -> dict:
	step = _failed_step(steps)
	out = {
		"reason": _reason(run, step),
		"made_nothing": not made and not any(s.step in MADE_STEPS and s.status == "ok" for s in steps),
		"fix": None,
	}
	if step and (step.error_code or "") in CONNECT_CODES and (app := _failure_app(run, step)):
		from jarvis.agents.creation import plan

		out["fix"] = {"kind": "connect", "app_connect": plan.app_connect(app)}
	return out


# -- steps and records --------------------------------------------------------- #
def _defined(routine: str) -> list:
	rs = frappe.qb.DocType(ROUTINE_STEP)
	# system context: the step list of the caller's own run's routine
	return (
		frappe.qb.from_(rs)
		.select(rs.step_no, rs.step, rs.label)
		.where(rs.parent == routine)
		.orderby(rs.step_no)
		.run(as_dict=True)
	)


def _label(step_no, step: str, label: str | None) -> str:
	if label:
		return label
	spec = step_registry.STEPS.get(step)
	return spec.label if spec else _("Step {0}").format(step_no)


def _as_defined(run, steps: list) -> list:
	"""A dry run stops at its first write: the runner's own "Prepare the changes" step stands in
	for it. Show it under the routine's own step title (the words the practice report uses)."""
	if run.trigger != runner.DRY_RUN or not any(s.step == runner.PREPARE for s in steps):
		return steps
	defined = {cint(d.step_no): d for d in _defined(run.routine)}
	out = []
	for s in steps:
		d = defined.get(cint(s.step_no))
		out.append(
			frappe._dict({**s, "step": d.step, "label": d.label}) if s.step == runner.PREPARE and d else s
		)
	return out


def _step_lines(run, steps: list) -> list[dict]:
	"""``[{state, label}]``: ok, warn (a planned write a practice did not run, or one that waits),
	wrong (the step that stopped it), running (the step in hand). A run still going shows the
	steps done and the one it is on; a failed run stops at the step that failed."""
	out = []
	for s in _as_defined(run, steps):
		label = _label(s.step_no, s.step, s.label)
		if s.status == "error":
			out.append({"state": "wrong", "label": _("{0}: stopped here").format(label)})
			return out
		if s.status == "ok" and run.trigger == runner.DRY_RUN and s.step in DRY_NOTES:
			out.append({"state": "warn", "label": f"{label}: {_(DRY_NOTES[s.step])}"})
		elif s.status == "skipped" and s.nothing:
			out.append({"state": "ok", "label": _("{0}: skipped, nothing was left for it").format(label)})
		elif s.status in ("waiting", "skipped"):
			out.append({"state": "warn", "label": label})
		else:
			out.append({"state": "ok", "label": label})
	if run.status in ("running", "queued"):
		done = {cint(s.step_no) for s in steps}
		nxt = next((d for d in _defined(run.routine) if cint(d.step_no) not in done), None)
		if nxt:
			out.append({"state": "running", "label": _label(nxt.step_no, nxt.step, nxt.label)})
	return out


def _records(drafts: list) -> list[dict]:
	"""The records the run made: ``[{doctype, name, title, amount, status}]`` as the caller may
	read them (a record that is gone or not theirs to read is left out)."""
	by_type: dict[str, list[str]] = {}
	for d in drafts:
		by_type.setdefault(d["doctype"], []).append(d["name"])
	facts = {(f["doctype"], f["name"]): f for f in draft_submit.with_facts(drafts)} if drafts else {}
	rows: dict[tuple, dict] = {}
	for doctype, names in by_type.items():
		try:
			meta = frappe.get_meta(doctype)
			title_field = meta.title_field if meta.title_field and meta.has_field(meta.title_field) else None
			rows.update(
				{
					(doctype, r.name): r
					for r in frappe.get_list(
						doctype,
						filters={"name": ["in", names]},
						fields=["name", "docstatus", *([title_field] if title_field else [])],
						limit=len(names),
					)
				}
			)
			for r in rows.values():
				r["_title_field"] = title_field
		except frappe.PermissionError:
			frappe.clear_last_message()
	out = []
	for d in drafts:
		row = rows.get((d["doctype"], d["name"]))
		if not row:
			continue
		fact = facts.get((d["doctype"], d["name"])) or {}
		total = fact.get("total")
		out.append(
			{
				"doctype": d["doctype"],
				"name": d["name"],
				# what "Submit all" sends back: the stamp it compares, and whether this person may
				# submit it from here (still a draft, no workflow, her own submit right)
				"modified": fact.get("modified", ""),
				"can_submit": bool(fact.get("can_submit"))
				and cint(row.docstatus) == 0
				and bool(frappe.has_permission(d["doctype"], "submit")),
				"priced": bool(fact.get("priced")),
				"total": total,
				"currency": fact.get("currency") or "",
				"title": (row.get(row.get("_title_field")) if row.get("_title_field") else "") or "",
				"amount": fmt_money(total, currency=fact.get("currency") or None)
				if total is not None
				else "",
				"status": {0: _("Draft"), 1: _("Submitted"), 2: _("Cancelled")}.get(cint(row.docstatus), ""),
				"url": f"/app/{frappe.scrub(d['doctype']).replace('_', '-')}/{d['name']}",
			}
		)
	return out


def _plan_items(run_name: str) -> list[dict]:
	"""The changes the run's plan holds (``{tool, args, shown, check}``), from its kept state."""
	from jarvis.agents.steps import plan

	run = frappe.qb.DocType(RUN)
	# system context: the state of the caller's own run (``one`` checked run_user already)
	raw = frappe.qb.from_(run).select(run.state_json).where(run.name == run_name).run(pluck=True)
	try:
		state = json.loads(raw[0]) if raw and raw[0] else {}
	except (TypeError, ValueError, RecursionError):
		return []
	_no, snap = plan.snapshot(state if isinstance(state, dict) else {})
	return [e for e in (snap or {}).get("items") or [] if isinstance(e, dict)]


def _worked_on(items: list, made: set) -> list[dict]:
	"""``[{doctype, name, url}]``: the records the plan reads or changes (not the ones the run made),
	as far as the caller may read them."""
	seen: dict[tuple, None] = {}
	for e in items:
		check = e.get("check") if isinstance(e.get("check"), dict) else {}
		doctype, name = check.get("doctype"), check.get("name")
		if isinstance(doctype, str) and isinstance(name, str) and (doctype, name) not in made:
			seen[(doctype, name)] = None
	out = []
	for doctype, name in list(seen)[:MAX_RECORDS]:
		try:
			readable = bool(frappe.get_list(doctype, filters={"name": name}, pluck="name", limit=1))
		except frappe.PermissionError:
			frappe.clear_last_message()
			readable = False
		if readable:
			out.append(
				{
					"doctype": doctype,
					"name": name,
					"url": f"/app/{frappe.scrub(doctype).replace('_', '-')}/{name}",
				}
			)
	return out


def _would_send(items: list) -> dict | None:
	"""The first mail a practice run planned: ``{to, subject, body}``, the same shape the practice report shows."""
	from jarvis.agents.creation import practice

	for e in items:
		if e.get("tool") == "send_email":
			return practice._would_send(e.get("shown") or {}, e.get("args") or {})
	return None


def _headline(row: dict, records: list) -> str:
	"""The words after "Done": what the run made."""
	if row["status"] != "done":
		return ""
	if records:
		kinds = {r["doctype"] for r in records}
		noun = next(iter(kinds)) if len(kinds) == 1 else _("record")
		if len(records) == 1:
			return _("1 draft {0} made").format(noun)
		return _("{0} draft {1}s made").format(len(records), noun)
	return _("Nothing saved or sent") if row["kind"] == "practice" else ""
