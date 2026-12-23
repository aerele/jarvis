"""Practice after creation (M-164): every routine of a new draft agent runs once as a dry run
(``runner.DRY_RUN``: reads, thinks and checks run, the first write is only planned), and the owner
marks each one right or wrong. Only a routine marked right is switched on; the chat never waits for
the practice. Owner only, draft agent only; nothing here writes ERP data.

``Jarvis User Agent.practice_json`` is ``{routines: [{key, routine, run, verdict, enabled}], passed,
error}``; ``create.create`` seeds it. Turning a routine off also turns it off in the setup's plan."""

import json

import frappe
from frappe import _
from frappe.utils import cint, strip_html_tags

from jarvis.agents.creation import engine, plan

AGENT = "Jarvis User Agent"
RUN = "Jarvis Routine Run"
VERDICTS = ("right", "wrong", "")
TEXT_CAP = 300
# a whole email the run would send: the person checks all of it before marking it right
MAIL_CAP = 5000
COMPARE_CAP = 10
NEVER_ALWAYS = "Submit, pay, post or file anything without your approval"
WRITE_STEPS = {
	"erp.send_email": "stopped before send",
	"erp.create_draft": "stopped before saving",
	"app.act": "stopped before the app change",
}
FAILED_STATUSES = ("failed", "stopped")
STEP_STATE = {"ok": "ok", "error": "wrong"}


# -- storage ------------------------------------------------------------------- #
def _own_draft(agent: str) -> dict:
	"""The session person's own agent row that is a draft or still needs practice (a live agent
	she added routines to). Same words for missing and not yours."""
	user = frappe.session.user
	row = (
		frappe.db.get_value(
			AGENT, agent, ["name", "owner", "is_draft", "needs_practice", "practice_json"], as_dict=True
		)
		if agent
		else None
	)
	if not row or row.owner != user:
		frappe.throw(_("This agent was not found, or it belongs to someone else."), frappe.PermissionError)
	if not (cint(row.is_draft) or cint(row.needs_practice)):
		frappe.throw(_("Practice is only for an agent that is a draft or has new routines to try."))
	return row


def _data(row) -> dict:
	data = engine._json(row.practice_json)
	data.setdefault("routines", [])
	return data


def _save(agent: str, data: dict) -> None:
	was = bool(data.get("passed"))
	data["passed"] = _chat_open(data)
	frappe.db.set_value(AGENT, agent, "practice_json", json.dumps(data, default=str))
	if data["passed"] and not was and not cint(frappe.db.get_value(AGENT, agent, "is_draft")):
		# A live agent: the routines practised and left ON start now (a draft waits for go live).
		from jarvis.agents.creation import create

		create.switch_on_routines(frappe.get_doc(AGENT, agent))  # reads owner and practice_json


def _on(data: dict) -> list[dict]:
	return [r for r in data["routines"] if r.get("enabled") and r.get("routine")]


def _chat_open(data: dict) -> bool:
	"""Every routine still ON is marked right (none ON: nothing to practise)."""
	return all(r.get("verdict") == "right" for r in _on(data))


def is_passed(practice_json: str) -> bool:
	"""Has the practice passed."""
	return bool(engine._json(practice_json).get("passed"))


def _setup_for(agent: str, user: str):
	"""The setup row that made this agent (its plan, parts and answers), or None."""
	name = frappe.db.get_value(
		engine.SETUP, {"agent": agent, "owner_user": user}, "name", order_by="modified desc"
	)
	if not name:
		return None
	doc = frappe.get_doc(engine.SETUP, name)  # read with child rows; changed only by turn_off
	doc.flags.ignore_permissions = True  # owner checked by the caller
	return doc


def _setups_for(agent: str, user: str) -> list:
	"""Every setup that made or added to this agent, oldest first (an add-to setup holds only its own rows)."""
	names = frappe.get_all(  # system context: the owner's own setups of this agent, owner filtered
		engine.SETUP, filters={"agent": agent, "owner_user": user}, pluck="name", order_by="modified asc"
	)
	out = []
	for name in names:
		doc = frappe.get_doc(engine.SETUP, name)  # read with child rows; changed only by turn_off
		doc.flags.ignore_permissions = True  # owner checked by the caller
		out.append(doc)
	return out


def _plan_rows(setups: list) -> list[dict]:
	"""The plan rows of all the setups; a later setup wins for the same routine."""
	by_routine, rest = {}, []
	for setup in setups:
		for row in plan.load(setup):
			if row.get("routine"):
				by_routine[row["routine"]] = row
			else:
				rest.append(row)
	return [*rest, *by_routine.values()]


def _row_of(rows: list[dict], item: dict) -> dict:
	"""The plan row of a practice item: by its routine, else by its key."""
	for row in rows:
		if item.get("routine") and row.get("routine") == item["routine"]:
			return row
	return next((r for r in rows if r.get("key") and r.get("key") == item.get("key")), {})


# -- actions ------------------------------------------------------------------- #
def start(agent: str) -> dict:
	"""Dry-run every routine that is ON. A missing app stops it before anything runs."""
	from jarvis.agents import runner

	row = _own_draft(agent)
	user = frappe.session.user
	data = _data(row)
	data["error"] = None
	on_routines = {r["routine"] for r in _on(data)}
	rows = [
		{**p, "enabled": p.get("routine") in on_routines}
		for p in _plan_rows(_setups_for(agent, user))
		if p.get("routine")
	]
	missing = plan.missing_apps(rows)
	if missing:
		link = plan.app_connect(missing[0])
		users = [r["title"] for r in rows if r.get("enabled") and missing[0] in (r.get("apps") or [])]
		data["error"] = {
			"message": _("Connect {0} first: {1}.").format(
				link["label"], ", ".join(users) + (" needs it" if len(users) == 1 else " need it")
			),
			"app_connect": link,
		}
		frappe.db.set_value(AGENT, agent, "practice_json", json.dumps(data, default=str))
		return report(agent)
	refused = _model_refusal(agent)
	if refused:
		# No run is made: every routine would stop on the same model.
		data["error"] = {"message": refused, "agent_settings": agent}
		frappe.db.set_value(AGENT, agent, "practice_json", json.dumps(data, default=str))
		return report(agent)
	failures = []
	for item in data["routines"]:
		item["verdict"] = ""
		item["run"] = ""
		item["error"] = ""
		if not (item.get("enabled") and item.get("routine")):
			continue
		try:
			item["run"] = runner.start(item["routine"], trigger=runner.DRY_RUN, run_user=user)
		except (frappe.ValidationError, frappe.PermissionError) as e:
			frappe.clear_last_message()
			item["error"] = _cap(str(e))
			failures.append(item["error"])
	if failures and not any(r.get("run") for r in data["routines"]):
		data["error"] = {"message": failures[0]}
	_save(agent, data)
	return report(agent)


def _model_refusal(agent: str) -> str:
	"""The plain sentence when the agent's stored model is not in the pool routines may use, else ''."""
	from jarvis.agents.steps import think

	try:
		think._model_override(agent)
	except think.StepError:
		values = frappe.db.get_value(AGENT, agent, ["agent_name", "model_ref"], as_dict=True)
		return _(
			"{0} uses {1}, which routines cannot use on this site. Pick another model in the agent's settings, then practise again."
		).format(values.agent_name, values.model_ref)
	return ""


def mark(agent: str, routine: str, verdict: str) -> dict:
	if verdict not in VERDICTS:
		frappe.throw(_("Mark it right or wrong."))
	row = _own_draft(agent)
	data = _data(row)
	item = _item(data, routine)
	if verdict and not item.get("run"):
		frappe.throw(_("Run the practice for this routine first."))
	status = _run_status(item.get("run")) if verdict else ""
	if verdict and status in runner_active():
		frappe.throw(_("Wait for the practice run to finish."))
	if verdict == "right" and status != "completed":
		frappe.throw(_("This practice run did not finish, so it cannot be right. Fix it and practice again."))
	item["verdict"] = verdict
	_save(agent, data)
	return report(agent)


def turn_off(agent: str, routine: str) -> dict:
	"""This routine will not be switched on at go live; the plan keeps it off too."""
	set_included(agent, routine, False)
	return report(agent)


def set_included(agent: str, routine: str, on: bool) -> None:
	"""Put a routine in the practice (and so in what goes on at go live) or take it out. The
	routine itself stays off: a draft never runs it, a live agent switches it on when the practice
	passes. Putting one IN clears its verdict."""
	row = _own_draft(agent)
	data = _data(row)
	item = next((i for i in data["routines"] if i.get("routine") == routine), None)
	if item is None:
		if not on:
			return
		item = {"key": "", "routine": routine, "run": "", "verdict": "", "enabled": False}
		data["routines"].append(item)
	item["enabled"] = bool(on)
	item["verdict"] = ""
	if on:
		item["run"] = ""
		item["error"] = ""
		if not cint(row.needs_practice):
			frappe.db.set_value(AGENT, agent, "needs_practice", 1)
	_save(agent, data)
	for setup in _setups_for(agent, frappe.session.user):
		rows = plan.load(setup)
		hit = [p for p in rows if p.get("routine") == routine]
		for p in hit:
			p["enabled"] = bool(on)
		if hit:
			setup.plan_json = json.dumps(rows, default=str)
			setup.save()


def held_state(agent: str) -> dict | None:
	"""``None`` when the agent's routines switch on and off as usual. Otherwise ``{draft, items}``:
	a draft agent (its routines never run, the switch only means "include in the practice") or a live
	agent with new routines still to practise. ``items`` maps routine -> practice item."""
	row = frappe.db.get_value(AGENT, agent, ["is_draft", "needs_practice", "practice_json"], as_dict=True)
	if not row:
		return None
	data = _data(row)
	draft = bool(cint(row.is_draft))
	if not draft and not (cint(row.needs_practice) and not is_passed(row.practice_json)):
		return None
	return {"draft": draft, "items": {i["routine"]: i for i in data["routines"] if i.get("routine")}}


def hold_of(state: dict | None, routine: str, enabled: int) -> dict | None:
	"""``{included}`` when this routine waits for the practice, else ``None``; plus ``right`` when it
	is marked right (a draft's then starts at go live). A live agent's routine that is already ON runs
	as usual; only an OFF one in the practice waits."""
	if not state:
		return None
	item = state["items"].get(routine)
	if not state["draft"] and (item is None or cint(enabled)):
		return None
	out = {"included": bool(item and item.get("enabled"))}
	if out["included"] and item.get("verdict") == "right":
		out["right"] = True
	return out


def _item(data: dict, routine: str) -> dict:
	for item in data["routines"]:
		if item.get("routine") == routine:
			return item
	frappe.throw(_("This routine was not found on the agent."), frappe.PermissionError)


# -- the report ---------------------------------------------------------------- #
def report(agent: str) -> dict:
	row = _own_draft(agent)
	user = frappe.session.user
	data = _data(row)
	setup = _setup_for(agent, user)
	rows = _plan_rows(_setups_for(agent, user))
	routines = [_routine_report(item, _row_of(rows, item), user) for item in data["routines"]]
	running = any(r["running"] for r in routines if r["enabled"])
	started = any(i.get("run") for i in _on(data))
	error = data.get("error")
	status = "error" if error else "running" if running else "done" if (started or not _on(data)) else "none"
	return {
		"status": status,
		"error": error or None,
		"purpose": purpose_card(setup)
		if setup
		else {"will": [], "never": [], "asks_before": [], "approvers": []},
		"made_with": _made_with(agent, routines),
		"reads_as": _reads_as(user, setup),
		"will_not": _will_not(setup),
		"routines": [{k: v for k, v in r.items() if k != "running"} for r in routines],
		"chat_open": _chat_open(data),
		"routines_on": len(_on(data)),
		"routines_right": len([r for r in _on(data) if r.get("verdict") == "right"]),
	}


def purpose_card(setup) -> dict:
	"""What the agent will do, never do, ask before, and who approves: from the setup's data."""
	answers = engine._json(setup.answers_json)
	will, asks, approvers = [], [], []
	for part in engine.included_parts(setup):
		for t in part.transitions:
			if t.agent_may == "prepare":
				will.append(_("{0}: prepares {1}").format(part.title, t.action))
			elif t.agent_may == "ask":
				asks.append(_("{0}: {1}").format(part.title, t.action))
			label = engine.approver_label(t.approver or "")
			if t.agent_may != "never" and label and label not in approvers:
				approvers.append(label)
	never = list(answers.get("never") or []) + [_(NEVER_ALWAYS)]
	return {"will": will, "never": never, "asks_before": asks, "approvers": approvers}


def _made_with(agent: str, routines: list[dict]) -> dict:
	from jarvis.agents import agent_apps

	keys = agent_apps.keys(agent)
	ready = {a["key"] for a in agent_apps.connected_apps()} if keys else set()
	labels = agent_apps.labels(keys)
	return {
		"routines": [
			{k: r[k] for k in ("routine", "title", "when_words", "enabled")} for r in routines if r["enabled"]
		],
		"left_out": [r["title"] for r in routines if not r["enabled"] and r["title"]],
		"apps": [{"key": k, "label": labels[k], "connected": k in ready} for k in keys],
	}


def _reads_as(user: str, setup) -> list[str]:
	org = engine._profile(user).get("org") or {}
	me = org.get("employee") or {}
	who = ", ".join(x for x in (me.get("employee_name"), me.get("designation")) if x) or user
	roles = ", ".join(engine.own_roles(user)[:6])
	return [
		_("You: {0}").format(who),
		_("Your roles: {0}").format(roles),
		_("It sees only what you can see."),
	]


def _will_not(setup) -> list[str]:
	out = list(engine._json(setup.answers_json).get("never") or []) if setup else []
	out.append(_(NEVER_ALWAYS))
	if setup:
		from jarvis.agents.creation import gate

		out += [i["message"] for i in gate._info(engine.included_parts(setup))]
	return [_cap(x) for x in out]


def _routine_report(item: dict, prow: dict, user: str) -> dict:
	from jarvis.agents import api_routines, schedule_text

	routine = item.get("routine") or ""
	meta = (
		frappe.db.get_value(
			"Jarvis Routine", routine, ["title", "trigger_type", "cron", "timezone"], as_dict=True
		)
		if routine
		else None
	)
	meta = meta or frappe._dict()
	when = when_words(prow, meta)
	status = _run_status(item.get("run"))
	run = _run(item.get("run"), api_routines)
	test = (run or {}).get("test") or {}
	changes = test.get("changes") or []
	doctype = prow.get("doctype") or ""
	compare, yours_ref = _compare(doctype, changes[0] if changes else {}, user)
	first = _first_change(item.get("run")) if changes else {}
	steps = _steps(routine, run)
	note = _outcome_note(prow, steps, status, test, changes, compare)
	return {
		"routine": routine,
		"title": _cap(meta.get("title") or prow.get("title") or ""),
		"when_words": when,
		"enabled": bool(item.get("enabled")),
		"verdict": item.get("verdict") or "",
		"running": status in runner_active(),
		"failed": status in FAILED_STATUSES,
		"error": item.get("error") or (_run_error(item.get("run")) if status in FAILED_STATUSES else ""),
		"steps": steps,
		"compare": compare,
		"yours_ref": yours_ref,
		"would_send": _would_send(changes[0], first.get("args") or {}) if changes else None,
		"note": note,
	}


def when_words(prow: dict, meta) -> str:
	"""The schedule in the words the Final check shows (the plan's own label), so the two never
	differ. A routine whose schedule was changed since, or that was never saved, falls back to the
	routine's own cron words, or to the plan row's label."""
	from jarvis.agents import schedule_text, start_controls

	chosen = plan.WHEN.get(prow.get("when") or "")
	label = _(chosen[0]) if chosen else ""
	if not meta.get("trigger_type"):
		return label or _("Only when I ask")  # no routine saved (a row switched off whose app was missing)
	if meta.get("trigger_type") != "schedule":
		return _("Only when I ask")
	if chosen and chosen[1] and meta.get("cron") == start_controls.cron_from_simple(chosen[1]):
		return label
	return schedule_text.words(meta.cron, meta.timezone)[0]


def _first_change(run: str | None) -> dict:
	"""The first change a dry run planned (``{args, shown}``), read from the run's plan snapshot."""
	from jarvis.agents.steps import plan as run_plan

	if not run:
		return {}
	# system context: the state of the person's own practice run (a name stored by ``start``)
	state = engine._json(frappe.db.get_value(RUN, run, "state_json"))
	_no, snap = run_plan.snapshot(state)
	items = [e for e in (snap or {}).get("items") or [] if isinstance(e, dict)]
	return items[0] if items else {}


def _outcome_note(
	prow: dict, steps: list[dict], status: str, test: dict, changes: list, compare: list
) -> str:
	"""Plain words for what the report cannot show: why a finished practice has no mail or record to
	look at (nothing was found), or why there is no record of hers to compare with."""
	if status != "completed" or not any(s.get("note") for s in steps):
		return ""
	if not changes:
		return plan.empty_words(prow)
	if not compare and prow.get("doctype") and prow.get("recipe") != "reminder":
		return _("You have no {0} of your own yet, so there is nothing to compare it with.").format(
			_(prow["doctype"])
		)
	return ""


def _steps(routine: str, run: dict | None) -> list[dict]:
	if not routine:
		return []
	# system context: the step list of the person's own routine (Jarvis User has no role read on routines)
	defined = frappe.get_all(
		"Jarvis Routine Step",
		filters={"parent": routine, "parenttype": "Jarvis Routine"},
		fields=["step_no", "label", "step"],
		order_by="step_no asc",
	)
	done = {cint(s["step_no"]): s["status"] for s in (run or {}).get("steps") or []}
	out = []
	for s in defined:
		state = STEP_STATE.get(done.get(cint(s.step_no)), "stopped")
		step = {"label": _cap(s.label or s.step), "state": state}
		if run and state != "wrong" and s.step in WRITE_STEPS:
			# a practice is a dry run: it planned this write and did not run it
			step["state"], step["note"] = "stopped", _(WRITE_STEPS[s.step])
		out.append(step)
	return out


def _compare(doctype: str, draft: dict, user: str) -> tuple[list[dict], str]:
	"""Draft field values next to her most recent own record of that DocType (labels from meta)."""
	if not doctype or not draft or not frappe.db.exists("DocType", doctype):
		return [], ""
	meta = frappe.get_meta(doctype)
	keys = [
		k
		for k in draft
		if meta.has_field(k) and meta.get_field(k).fieldtype not in ("Table", "Table MultiSelect")
	][:COMPARE_CAP]
	if not keys:
		return [], ""
	mine = frappe.get_list(
		doctype,
		filters={"owner": user},
		fields=["name", *keys],
		order_by="creation desc",
		limit_page_length=1,
	)
	if not mine:
		return [], ""
	record = mine[0]
	rows = [
		{
			"label": meta.get_label(k),
			"value": _cap(draft[k]),
			"yours": _cap(record.get(k)),
			"differs": _cap(draft[k]) != _cap(record.get(k)),
		}
		for k in keys
	]
	return rows, record.name


def _would_send(shown: dict, args: dict | None = None) -> dict | None:
	"""The first mail the run would send: ``to`` from the planned call, the subject and text from
	what the change card shows (it names the text ``text``)."""
	args = args or {}
	to = args.get("recipients") or shown.get("to")
	subject = shown.get("subject")
	body = shown.get("body") if shown.get("body") is not None else shown.get("text")
	if to is None and subject is None and body is None:
		return None
	return {"to": _cap(to), "subject": _cap(subject), "body": _cap(body, MAIL_CAP)}


def _run(run: str | None, api_routines) -> dict | None:
	if not run:
		return None
	try:
		return api_routines.run_dto(run)
	except frappe.PermissionError:
		frappe.clear_last_message()
		return None


def runner_active() -> tuple:
	from jarvis.agents import runner

	return runner.ACTIVE


def _run_error(run: str | None) -> str:
	"""The reason a practice run ended without finishing, in the words the runner stored."""
	if not run:
		return ""
	# system context: the error of the person's own practice run (a name stored by ``start``)
	return _cap(frappe.db.get_value(RUN, run, "error") or "")


def _run_status(run: str | None) -> str:
	if not run:
		return ""
	# system context: the status of the person's own practice run (a name stored by ``start``)
	return frappe.db.get_value(RUN, run, "status") or ""


def _cap(value, limit: int = TEXT_CAP) -> str:
	"""Untrusted text for the screen: no HTML, cut short."""
	return strip_html_tags(str(value if value is not None else ""))[:limit]
