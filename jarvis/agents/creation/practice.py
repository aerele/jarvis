"""Try it (M-164, the owner's decision of 2026-12-23): a routine runs once as a test
(``runner.DRY_RUN``: reads, thinks and checks run, the first write is only planned), one routine at
a time, and its owner marks the try right or wrong. Nothing here writes ERP data.

The rule (``switch_on_refusal``, checked by the routine's own save, so on every switch-on path): a
routine that acts by itself (``acts_by_itself``) switches on only after a try of what it does now
was marked right. Any other routine switches on at once. A draft agent's switch only puts a routine
in what goes on at go live (``held_state``), and go live switches on only the ones marked right.

``Jarvis User Agent.practice_json`` is ``{routines: [{key, routine, run, verdict, enabled,
version}], passed, error}``; ``create.create`` seeds it. ``version`` is the routine version the
marked try ran (``Jarvis Routine Run.routine_version``): a change of the steps, the start or "Ask me
first" bumps the routine's version, so the old mark no longer counts; a new title does not."""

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
TRY_FIRST = "Try it once first. This routine makes changes on its own."
# write steps the runner always asks about, whatever "Ask me first" says (``runner._prepare``)
ALWAYS_ASKS = ("erp.send_email",)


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
		frappe.throw(_("This agent has no routine waiting for its try."))
	return row


def _data(row) -> dict:
	data = engine._json(row.practice_json)
	data.setdefault("routines", [])
	return data


def _save(agent: str, data: dict) -> None:
	# Nothing switches on here: after Right the owner presses Switch on (or Keep it off).
	data["passed"] = _chat_open(data)
	frappe.db.set_value(AGENT, agent, "practice_json", json.dumps(data, default=str))


def _on(data: dict) -> list[dict]:
	return [r for r in data["routines"] if r.get("enabled") and r.get("routine")]


def _chat_open(data: dict) -> bool:
	"""Every routine still ON is marked right (none ON: nothing to practise)."""
	return all(r.get("verdict") == "right" for r in _on(data))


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
def start(agent: str, routine: str) -> dict:
	"""Try one routine of the agent: a test run of that routine only, the others keep their runs
	and marks. A missing app stops it before anything runs."""
	from jarvis.agents import runner

	row = _own_draft(agent)
	user = frappe.session.user
	data = _data(row)
	item = _item(data, routine)
	data["error"] = None
	rows = [
		{**p, "enabled": True} for p in _plan_rows(_setups_for(agent, user)) if p.get("routine") == routine
	]
	missing = plan.missing_apps(rows)
	if missing:
		link = plan.app_connect(missing[0])
		users = [r["title"] for r in rows if missing[0] in (r.get("apps") or [])]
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
	# the version tried: a change of the steps, the start or "Ask me first" makes its mark stale
	item.update(
		verdict="", run="", error="", version=cint(frappe.db.get_value("Jarvis Routine", routine, "version"))
	)
	try:
		item["run"] = runner.start(routine, trigger=runner.DRY_RUN, run_user=user)
	except (frappe.ValidationError, frappe.PermissionError) as e:
		frappe.clear_last_message()
		item["error"] = _cap(str(e))
		data["error"] = {"message": item["error"]}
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
			"{0} uses {1}, which routines cannot use on this site. Pick another model in the agent's settings, then try it again."
		).format(values.agent_name, values.model_ref)
	return ""


def mark(agent: str, routine: str, verdict: str) -> dict:
	if verdict not in VERDICTS:
		frappe.throw(_("Mark it right or wrong."))
	row = _own_draft(agent)
	data = _data(row)
	item = _item(data, routine)
	if verdict and not item.get("run"):
		frappe.throw(_("Try this routine first."))
	_set_verdict(item, item.get("run"), verdict)
	_save(agent, data)
	return report(agent)


def _set_verdict(item: dict, run: str | None, verdict: str) -> None:
	"""Mark the try ``run`` on the practice ``item``, with the routine version that try ran."""
	if not verdict:
		item["verdict"] = ""
		return
	status = _run_status(run)
	if status in runner_active():
		frappe.throw(_("Wait for the try to finish."))
	if verdict == "right" and status != "completed":
		frappe.throw(_("This try did not finish, so it cannot be right. Fix it and try it again."))
	# system context: the person's own try of her own routine (checked by the caller)
	version = frappe.db.get_value(RUN, run, "routine_version")
	item.update(
		run=run, verdict=verdict, version=cint(version if version is not None else item.get("version"))
	)


def mark_try(routine: str, run: str, verdict: str) -> dict:
	"""The owner marks one try (a test run of her own routine, from the panel, the routine page or
	the agent's own try) right or wrong. Returns ``try_state`` of the routine."""
	if verdict not in ("right", "wrong"):
		frappe.throw(_("Mark it right or wrong."))
	agent = _own_try(routine, run)
	# The row is locked so two marks at once never lose one; the list is the maker's bookkeeping,
	# also for a routine of hers on an agent shared with her (system context).
	data = engine._json(frappe.db.get_value(AGENT, agent, "practice_json", for_update=True))
	data.setdefault("routines", [])
	item = next((i for i in data["routines"] if i.get("routine") == routine), None)
	if item is None:
		item = {"key": "", "routine": routine, "run": "", "verdict": "", "enabled": False}
		data["routines"].append(item)
	_set_verdict(item, run, verdict)
	_save(agent, data)
	return try_state(item, routine)


def try_detail(routine: str, run: str) -> dict:
	"""What a person needs to judge her try ``run`` of her own routine before Right: the first
	record it would make or change next to her own latest record of that type (``compare``,
	``yours_ref``), and the first mail it would send in full (``would_send``)."""
	_own_try(routine, run)
	items = _plan_items(run)
	mail = next((e for e in items if e.get("tool") == "send_email"), None)
	record = next(
		(e for e in items if e.get("tool") != "send_email" and (e.get("args") or {}).get("doctype")), None
	)
	compare, yours_ref = (
		_compare(record["args"]["doctype"], record.get("shown") or {}, frappe.session.user)
		if record
		else ([], "")
	)
	return {
		"compare": compare,
		"yours_ref": yours_ref,
		"would_send": _would_send(mail.get("shown") or {}, mail.get("args") or {}) if mail else None,
	}


def _own_try(routine: str, run: str) -> str:
	"""The agent of ``routine`` when the session user owns it and ``run`` is her own try of it;
	refuses anything else (a shared agent's other people never reach each other's tries)."""
	user = frappe.session.user
	# system context: both rows are checked against the session user right here
	values = frappe.db.get_value("Jarvis Routine", routine, ["routine_owner", "agent"], as_dict=True)
	tried = frappe.db.get_value(RUN, run, ["routine", "trigger", "run_user"], as_dict=True) if run else None
	if not values or values.routine_owner != user:
		frappe.throw(_("This routine was not found, or it belongs to someone else."), frappe.PermissionError)
	from jarvis.agents import runner

	if not tried or tried.routine != routine or tried.trigger != runner.DRY_RUN or tried.run_user != user:
		frappe.throw(_("This is not a try of this routine. Try it again."))
	return values.agent


def _plan_items(run: str) -> list[dict]:
	"""Every change a try planned (``{tool, args, shown}``), from the run's plan snapshot."""
	from jarvis.agents.steps import plan as run_plan

	# system context: the state of the person's own try (checked by the caller)
	state = engine._json(frappe.db.get_value(RUN, run, "state_json"))
	_no, snap = run_plan.snapshot(state)
	return [e for e in (snap or {}).get("items") or [] if isinstance(e, dict)]


# -- the rule: a routine that acts by itself needs one try marked right -------- #
def acts_by_itself(steps, ask_first) -> bool:
	"""It makes a change or sends something with no question first: a write step
	(``step_registry.WRITE_STEPS``) and "Ask me first" off, the pair the agent's routine list words
	with ``step_words.changes_words``. An email step is left out: the runner asks before every
	mail whatever the setting (W70, ``alwaysAsks`` on the routine page). An app change stays in:
	"apps by itself" can let it run with no question."""
	from jarvis.agents import step_registry

	return not cint(ask_first) and any(
		s.get("step") in step_registry.WRITE_STEPS and s.get("step") not in ALWAYS_ASKS for s in steps or []
	)


def try_passed(item: dict | None, version) -> bool:
	"""A try of this routine version was marked right."""
	return bool(
		item
		and item.get("run")
		and item.get("verdict") == "right"
		# A mark from before tries were pinned to a version counts for the routine as it is now
		# (patch v2_42 stamps those with the version of that day).
		and (item.get("version") is None or cint(item["version"]) == cint(version))
	)


def _writes(doc) -> list:
	from jarvis.agents import step_registry

	return [
		(s.get("step"), step_registry.params_of(s))
		for s in step_registry.ordered(doc.get("steps") or [])
		if s.get("step") in step_registry.WRITE_STEPS
	]


def switch_on_refusal(doc) -> str:
	"""``TRY_FIRST`` when this save makes the routine ``doc`` act by itself while on, with no try of
	what it does marked right, else "". That is: it is switched on (off to on), or it stays on and
	starts acting by itself ("Ask me first" turned off, or its first write step). A routine that was
	on and acting by itself before the save is never refused, so a rename, the runner's and the
	scheduler's own writes and a patch always save. Called by the routine's own validate, so every
	switch-on path is checked (the panel and the routine page, the agent's chat tool and its card,
	Telegram, go live). The pass is read from the agent's list by routine name, never by the session
	user, so a background job, go live or Administrator meets the owner's own pass."""
	if not cint(doc.enabled) or not acts_by_itself(doc.get("steps"), doc.ask_first):
		return ""
	before = doc.get_doc_before_save()
	if not before:
		return ""  # a new routine is saved off
	if cint(before.enabled) and acts_by_itself(before.get("steps"), before.ask_first):
		return ""
	raw = frappe.db.get_value(AGENT, doc.agent, "practice_json") if doc.agent else None
	item = next(
		(i for i in _data(frappe._dict(practice_json=raw))["routines"] if i.get("routine") == doc.name), None
	)
	# A try of this version, or of the version before this save when its writes are the same (a try
	# never asks, so turning "Ask me first" off changes nothing the try showed).
	passed = try_passed(item, doc.version) or (
		try_passed(item, before.get("version")) and _writes(before) == _writes(doc)
	)
	return "" if passed else TRY_FIRST


def run_now_refusal(routine: str, row, steps) -> str:
	"""``TRY_FIRST`` when a routine that is off and acts by itself is run for real with no try of
	this version marked right, else "". A routine that is on is not asked: it runs by itself anyway."""
	if not acts_by_itself(steps, row.ask_first):
		return ""
	raw = frappe.db.get_value(AGENT, row.agent, "practice_json") if row.agent else None
	item = next(
		(i for i in _data(frappe._dict(practice_json=raw))["routines"] if i.get("routine") == routine), None
	)
	return "" if try_passed(item, row.version) else TRY_FIRST


def try_state(item: dict | None, routine: str, row=None) -> dict:
	"""``{must, tried, right}`` of one routine for its owner's screens: ``must`` when it acts by
	itself and no try of this version is marked right, ``tried`` when a try is on record, ``right``
	when a try of this version is marked right."""
	if row is None:
		# system context: the owner's own routine (checked by the caller)
		row = frappe.db.get_value("Jarvis Routine", routine, ["version", "ask_first"], as_dict=True)
		row.steps = frappe.get_all(
			"Jarvis Routine Step",
			filters={"parent": routine, "parenttype": "Jarvis Routine"},
			fields=["step"],
		)
	right = try_passed(item, row.version)
	return {
		"must": acts_by_itself(row.steps, row.ask_first) and not right,
		"tried": bool(item and item.get("run")),
		"right": right,
	}


def items_of(agents) -> dict:
	"""``{agent: {routine: practice item}}`` for the agents named, in one read."""
	agents = [a for a in set(agents or []) if a]
	if not agents:
		return {}
	# system context: the maker's bookkeeping of the caller's own routines (names come from them)
	rows = frappe.get_all(AGENT, filters={"name": ["in", agents]}, fields=["name", "practice_json"])
	return {
		r.name: {i["routine"]: i for i in _data(r)["routines"] if isinstance(i, dict) and i.get("routine")}
		for r in rows
	}


def turn_off(agent: str, routine: str) -> dict:
	"""This routine will not be switched on at go live; the plan keeps it off too."""
	set_included(agent, routine, False)
	return report(agent)


def set_included(agent: str, routine: str, on: bool) -> None:
	"""Put a draft's routine in what goes on at go live or take it out. The routine itself stays
	off: a draft never runs it. Its mark stays: it counts only for the version that was tried."""
	row = _own_draft(agent)
	data = _data(row)
	if frappe.db.get_value("Jarvis Routine", routine, "routine_owner") != frappe.session.user:
		frappe.throw(_("This routine was not found on the agent."), frappe.PermissionError)
	item = next((i for i in data["routines"] if i.get("routine") == routine), None)
	if item is None:
		if not on:
			return
		item = {"key": "", "routine": routine, "run": "", "verdict": "", "enabled": False}
		data["routines"].append(item)
	item["enabled"] = bool(on)
	if on:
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
	"""``None`` when the agent's routines switch on and off as usual (a live agent: its switch is
	real, and ``switch_on_refusal`` keeps an untried routine that acts by itself off). Otherwise
	``{draft, items}``: a draft agent, whose routines never run, so the switch only means "include it
	in what goes on at go live". ``items`` maps routine -> practice item."""
	row = frappe.db.get_value(AGENT, agent, ["is_draft", "practice_json"], as_dict=True)
	if not row or not cint(row.is_draft):
		return None
	data = _data(row)
	return {"draft": True, "items": {i["routine"]: i for i in data["routines"] if i.get("routine")}}


def hold_of(state: dict | None, routine: str, enabled: int) -> dict | None:
	"""``{included}`` when this draft's routine is held for go live, else ``None``; plus ``right``
	when its try is marked right (it then starts at go live)."""
	if not state:
		return None
	item = state["items"].get(routine)
	out = {"included": bool(item and item.get("enabled"))}
	if out["included"] and item.get("verdict") == "right":
		out["right"] = True
	return out


def _item(data: dict, routine: str) -> dict:
	"""The practice item of ``routine``, only when the session user owns that routine."""
	if routine and routine in _mine(data):
		for item in data["routines"]:
			if item.get("routine") == routine:
				return item
	frappe.throw(_("This routine was not found on the agent."), frappe.PermissionError)


def _mine(data: dict) -> set:
	"""The routines of the list the session user owns. A shared agent's list also holds the tries
	of the people it is shared with: nobody reads or changes another person's item or run."""
	names = [i["routine"] for i in data["routines"] if i.get("routine")]
	if not names:
		return set()
	# system context: only the names the session user owns come back
	return set(
		frappe.get_all(
			"Jarvis Routine",
			filters={"name": ["in", names], "routine_owner": frappe.session.user},
			pluck="name",
		)
	)


def _own_items(data: dict) -> list[dict]:
	"""The items of the session user's own routines, plus plan rows saved with no routine."""
	mine = _mine(data)
	return [i for i in data["routines"] if not i.get("routine") or i["routine"] in mine]


# -- the report ---------------------------------------------------------------- #
def report(agent: str) -> dict:
	row = _own_draft(agent)
	user = frappe.session.user
	data = _data(row)
	setup = _setup_for(agent, user)
	rows = _plan_rows(_setups_for(agent, user))
	own = {"routines": _own_items(data)}
	routines = [_routine_report(item, _row_of(rows, item), user) for item in own["routines"]]
	running = any(r["running"] for r in routines if r["enabled"])
	started = any(i.get("run") for i in _on(own))
	error = data.get("error")
	status = "error" if error else "running" if running else "done" if (started or not _on(own)) else "none"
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
		"chat_open": _chat_open(own),
		"routines_on": len(_on(own)),
		"routines_right": len([r for r in _on(own) if r.get("verdict") == "right"]),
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
	"""The first change a try planned (``{args, shown}``), read from the run's plan snapshot."""
	from jarvis.agents.steps import plan as run_plan

	if not run:
		return {}
	# system context: the state of the person's own try (a name stored by ``start``)
	state = engine._json(frappe.db.get_value(RUN, run, "state_json"))
	_no, snap = run_plan.snapshot(state)
	items = [e for e in (snap or {}).get("items") or [] if isinstance(e, dict)]
	return items[0] if items else {}


def _outcome_note(
	prow: dict, steps: list[dict], status: str, test: dict, changes: list, compare: list
) -> str:
	"""Plain words for what the report cannot show: why a finished try has no mail or record to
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
			# a try planned this write and did not run it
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
	"""The reason a try ended without finishing, in the words the runner stored."""
	if not run:
		return ""
	# system context: the error of the person's own try (a name stored by ``start``)
	return _cap(frappe.db.get_value(RUN, run, "error") or "")


def _run_status(run: str | None) -> str:
	if not run:
		return ""
	# system context: the status of the person's own try (a name stored by ``start``)
	return frappe.db.get_value(RUN, run, "status") or ""


def _cap(value, limit: int = TEXT_CAP) -> str:
	"""Untrusted text for the screen: no HTML, cut short."""
	return strip_html_tags(str(value if value is not None else ""))[:limit]
