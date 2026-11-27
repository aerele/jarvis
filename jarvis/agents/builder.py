"""The root agent's guided builder: four tools that let a person build an agent and its
routines by talking to the main Jarvis chat.

``propose_agent`` and ``propose_routine`` check a draft and answer in plain words; they
never write. ``save_agent`` and ``save_routine`` write, as the session user, and are
always gated: they sit in the always-ask set of ``jarvis.api`` (``_BRAKE``), so a
confirm card is shown on every route and the tool body only runs after the person
confirmed it. The save goes through the same code as the Agents page
(``api_agents.create_card`` / ``update_card`` and ``routine_store.save_routine``), so the
same validation, caps and owner-only rules apply.

An agent must not build or change agents: every function here refuses inside a user
agent session or a routine run (``user_agents.agent_context``), and the four names are
kept off the pickable tool list (``user_agents.BUILDER_TOOLS``).
"""

from __future__ import annotations

import json
from contextlib import contextmanager
from pathlib import Path

import frappe
from frappe import _
from frappe.permissions import AUTOMATIC_ROLES
from frappe.utils import cint

from jarvis.agents import access, api_agents, routine_store, step_registry, templates, triggers
from jarvis.chat import user_agents
from jarvis.exceptions import InvalidArgumentError, PermissionDeniedError

ROUTINE = "Jarvis Routine"
BRIEF_PREVIEW = 240
MAX_CHOICES = 40
CARD_KEYS = ("instructions", "tools", "connector_actions", "skills", "model_ref")
SPEC_KEYS = (
	*CARD_KEYS,
	"agent",
	"agent_name",
	"enabled",
	"title",
	"template",
	"answers",
	"steps",
	"trigger",
)
GUIDE_FILE = Path(__file__).parent / "skills" / "agent-builder" / "SKILL.md"
TRIGGER_KEYS = (
	"type",
	"cron",
	"timezone",
	"skip_holidays",
	"holiday_list",
	"event_doctype",
	"event",
	"event_condition",
)
QUESTIONS = (
	{"key": "job", "text": "What is the one job this agent does?", "choices": []},
	{
		"key": "voice",
		"text": "How should it sound?",
		"choices": ["Friendly and short", "Formal and careful", "Direct, facts only"],
	},
	{"key": "never", "text": "What must it never do?", "choices": []},
	{"key": "tools", "text": "Which records and actions does it need?", "choices": []},
	{
		"key": "routine",
		"text": "Should it do a job on its own on a schedule? Pick a starter, or none.",
		"choices": ["none"],
	},
)


# --------------------------------------------------------------------------- #
# guards
# --------------------------------------------------------------------------- #
def refuse_agent_session() -> None:
	"""Builder tools belong to the main chat. A user agent's session and a routine run
	never build or change agents."""
	if user_agents.agent_context() is not None:
		raise PermissionDeniedError(
			"An agent cannot build or change agents. Ask in the main Jarvis chat instead."
		)


def _begin() -> str:
	"""The session user, after the checks every builder tool starts with."""
	refuse_agent_session()
	user_agents.require_enabled()
	return frappe.session.user


@contextmanager
def write_scope():
	"""Open the one exception to "agents and routines change only on the Agents page":
	a save tool body, which ``jarvis.api`` runs only after the person confirmed its card.

	Refuses when the call is an uncarded write (auto mode, an armed macro, an approved
	skill): the save tools always ask, so that is a gate bug and must not write."""
	from jarvis.tools import _write_risk

	if _write_risk.uncarded_write():
		raise PermissionDeniedError("Saving an agent or a routine always asks you first.")
	prev = frappe.flags.get("agent_builder_save")
	frappe.flags.agent_builder_save = True
	try:
		yield
	finally:
		frappe.flags.agent_builder_save = prev


# --------------------------------------------------------------------------- #
# agents
# --------------------------------------------------------------------------- #
def propose_agent(**spec) -> dict:
	"""Without any card field: what the interview needs (the guide, roles, tool choices,
	starter routines, questions, limits). With card fields: check the draft and describe it."""
	user = _begin()
	fields = _card_fields(spec)
	if not (spec.get("agent_name") or spec.get("agent") or fields):
		return _interview(user, spec.get("role_hint"))
	problems, doc = [], None
	try:
		doc = _check_agent(user, spec, fields)
	except (frappe.ValidationError, frappe.PermissionError) as e:
		problems.append(_plain(e))
	return {
		"valid": not problems,
		"problems": problems,
		"preview": _agent_preview(doc) if doc is not None else [],
		"note": "Nothing is saved. Call save_agent with the same details after the person agrees.",
	}


def precheck(tool: str, args: dict) -> None:
	"""Run before a save tool parks its confirm card: raises when the save could only
	fail, so the person is never asked to confirm a call that cannot run."""
	user = _begin()
	spec = {k: (args or {}).get(k) for k in SPEC_KEYS}
	if tool == "save_agent":
		_check_agent(user, spec, _card_fields(spec))
	else:
		_routine_draft(user, spec)


def _check_agent(user: str, spec: dict, fields: dict):
	"""The draft agent document after every card check (the controller's own validate),
	not saved. Raises a ``frappe.ValidationError`` or ``PermissionError`` on a problem."""
	doc = _draft_doc(user, spec, fields)
	with write_scope():
		doc.validate()
	return doc


def save_agent(**spec) -> dict:
	"""Create the caller's agent (``agent`` blank) or update their own (``agent`` set)."""
	user = _begin()
	fields = _card_fields(spec)
	if spec.get("enabled") is not None:
		fields["enabled"] = cint(spec["enabled"])
	name = (spec.get("agent") or "").strip()
	with write_scope():
		if name:
			if not access.may_edit(name, user):
				raise PermissionDeniedError("This agent was not found, or it belongs to someone else.")
			if spec.get("agent_name"):
				fields["agent_name"] = spec["agent_name"]
			doc = api_agents.update_card(name, fields)
			created = False
		else:
			if not (spec.get("agent_name") or "").strip():
				raise InvalidArgumentError("agent_name is required to create an agent")
			fields.setdefault("enabled", 1)
			doc = api_agents.create_card(spec["agent_name"], fields=fields)
			created = True
	return {
		"doctype": api_agents.DOCTYPE,
		"name": doc.name,
		"agent": doc.name,
		"agent_name": doc.agent_name,
		"created": created,
		"enabled": cint(doc.enabled),
		"note": "Saved. It is private to the owner. The person can change or share it on the Agents page.",
	}


def _card_fields(spec: dict) -> dict:
	"""The card settings the caller named (only the ones that were given)."""
	return {k: spec[k] for k in CARD_KEYS if spec.get(k) is not None}


def _draft_doc(user: str, spec: dict, fields: dict):
	"""The agent document as it would be saved, not saved. Update drafts start from
	the stored card of an agent the caller owns."""
	name = (spec.get("agent") or "").strip()
	if name:
		if not access.may_edit(name, user):
			raise frappe.PermissionError(_("This agent was not found, or it belongs to someone else."))
		doc = frappe.get_doc(api_agents.DOCTYPE, name)  # a draft to validate, not saved
		doc.load_doc_before_save()  # so saved rows are not checked again as new
		if spec.get("agent_name"):
			fields = {**fields, "agent_name": spec["agent_name"]}
		extra = {"enabled": cint(spec["enabled"])} if spec.get("enabled") is not None else {}
		for key, value in {**fields, **extra}.items():
			api_agents._apply(doc, key, value)
		return doc
	agent_name = (spec.get("agent_name") or "").strip()
	if not agent_name:
		raise frappe.ValidationError(_("Give the agent a name."))
	doc = frappe.get_doc(
		{
			"doctype": api_agents.DOCTYPE,
			"agent_name": agent_name,
			"instructions": api_agents.DEFAULT_BRIEF.format(name=agent_name),
			"tools_json": "[]",
			"enabled": 0,
			"visibility": "Private",
			"owner": user,
		}
	)
	doc.set("__islocal", 1)  # a new card: the cap checks run
	if fields.get("instructions") is None:
		fields["instructions"] = doc.instructions
	enabled = spec.get("enabled")
	fields["enabled"] = 1 if enabled is None else cint(enabled)
	for key, value in fields.items():
		api_agents._apply(doc, key, value)
	return doc


def _agent_preview(doc) -> list[str]:
	"""The draft in plain lines the person can read and confirm."""
	picked = user_agents.picked_tools(doc.tools_json)
	actions = [f"{r.connector}: {r.action}" for r in doc.connector_actions or []]
	skills = user_agents.picked_tools(doc.skills_json)
	brief = " ".join((doc.instructions or "").split())
	lines = [
		f"Agent: {doc.agent_name}",
		"Switched on" if cint(doc.enabled) else "Switched off",
		f"Brief: {brief[:BRIEF_PREVIEW]}{'...' if len(brief) > BRIEF_PREVIEW else ''}",
		f"Tools ({len(picked)}): {', '.join(picked) or 'none'}",
	]
	if actions:
		lines.append(f"Connector actions: {', '.join(actions)}")
	if skills:
		lines.append(f"Skills: {', '.join(skills)}")
	if doc.model_ref:
		lines.append(f"Model: {doc.model_ref}")
	lines.append("Memory: on" if cint(doc.memory_enabled) else "Memory: off")
	return lines


def _interview(user: str, role_hint) -> dict:
	"""What the root agent needs to ask good questions: the caller's roles, the tools an
	agent may be given, the starter routines (the ones that suit the caller first)."""
	roles = sorted(set(frappe.get_roles(user)) - set(AUTOMATIC_ROLES))
	hint = (role_hint or "").strip().lower()
	mine = {r.lower() for r in roles}
	listed = []
	for template in templates.list_templates():
		suits = {r.lower() for r in template["roles"]}
		fits = bool(suits & mine) or bool(hint and any(hint in r for r in suits))
		listed.append(
			{
				"key": template["key"],
				"title": template["title"],
				"summary": template["summary"],
				"tools": template["tools"],
				"suggested": fits,
				"steps": [s.get("label") or s["step"] for s in template["steps"]],
			}
		)
	listed.sort(key=lambda t: not t["suggested"])
	questions = [dict(q) for q in QUESTIONS]
	questions[-1]["choices"] = ["none", *[t["key"] for t in listed]]
	owned = frappe.db.count(api_agents.DOCTYPE, {"owner": user})
	return {
		"guide": guide_text(),
		"roles": roles[:MAX_CHOICES],
		"tool_choices": {g["label"]: [t["id"] for t in g["tools"]] for g in user_agents.pickable_groups()},
		"routine_templates": listed,
		"questions": questions,
		"limits": {"owned": owned, "max_per_owner": user_agents.MAX_PER_OWNER},
		"my_agents": [
			{"agent": r.name, "agent_name": r.agent_name, "enabled": cint(r.enabled)}
			for r in frappe.get_list(
				api_agents.DOCTYPE,
				filters={"owner": user},
				fields=["name", "agent_name", "enabled"],
				order_by="creation asc",
			)
		],
	}


def guide_text() -> str:
	"""How to interview the person and build well: the agent-builder skill text without
	its header. Delivered here because the app has no shipped-skill channel, and only the
	main chat can reach this tool."""
	text = GUIDE_FILE.read_text(encoding="utf-8")
	return text.split("---", 2)[2].strip() if text.startswith("---") else text.strip()


# --------------------------------------------------------------------------- #
# routines
# --------------------------------------------------------------------------- #
def propose_routine(**spec) -> dict:
	"""Check a routine draft and describe it in plain words. Nothing is saved."""
	user = _begin()
	try:
		draft = _routine_draft(user, spec)
	except (frappe.ValidationError, frappe.PermissionError) as e:
		return {"valid": False, "problems": [_plain(e)], "plain_steps": [], "note": _NOT_SAVED}
	return {
		"valid": True,
		"problems": [],
		"title": draft["values"]["title"],
		"agent": draft["values"]["agent"],
		"when": _when_words(draft["values"]),
		"plain_steps": _plain_steps(draft["steps"]),
		"steps": [
			{"step": s["step"], "label": s["label"], "params": json.loads(s["params_json"]), "out": s["out"]}
			for s in draft["steps"]
		],
		"note": "Nothing is saved. A saved routine is switched off. The person switches it on on the Agents page.",
	}


def save_routine(**spec) -> dict:
	"""Save the routine, switched off, owned by the caller."""
	user = _begin()
	draft = _routine_draft(user, spec)
	with write_scope():
		name = routine_store.save_routine(draft["values"], owner=user)
	return {
		"doctype": ROUTINE,
		"name": name,
		"routine": name,
		"enabled": 0,
		"note": "Saved and switched off. The person switches it on from the Agents page when they are ready.",
	}


_NOT_SAVED = "Nothing is saved."


def _routine_draft(user: str, spec: dict) -> dict:
	"""``{values, steps}`` ready for ``routine_store.save_routine``, after every check:
	the agent is usable by the caller, ``check_steps``, ``validate_condition`` and the
	routine's own save rules (``validate`` of a copy that is not saved)."""
	agent = (spec.get("agent") or "").strip()
	_require_agent(agent, user)
	steps, trigger, title = _plan(spec)
	rows = [
		{
			"step_no": n,
			"step": s["step"],
			"params_json": json.dumps(s["params"], sort_keys=True),
			"out": s.get("out") or "",
			"label": s.get("label") or "",
		}
		for n, s in enumerate(steps, start=1)
	]
	step_registry.check_steps(rows, agent=agent)
	values = {"agent": agent, "title": title, "steps": rows, **_trigger_values(trigger)}
	if values["trigger_type"] == "document_event":
		if not values.get("event_doctype") or not frappe.db.exists("DocType", values["event_doctype"]):
			frappe.throw(_("Pick the document type that starts the routine."))
		triggers.validate_condition(values["event_doctype"], values.get("event_condition"), user)
	if frappe.db.exists(ROUTINE, {"agent": agent, "routine_owner": user, "title": title}):
		frappe.throw(_("You already have a routine with this title on this agent. Pick another title."))
	doc = frappe.new_doc(ROUTINE)  # a draft to validate, not saved
	doc.update({**values, "routine_owner": user})
	with write_scope():
		doc.validate()
	return {"values": values, "steps": rows}


def _require_agent(agent: str, user: str) -> None:
	if not agent:
		raise InvalidArgumentError("agent is required")
	owner = frappe.db.get_value(api_agents.DOCTYPE, agent, "owner")
	if owner is None:
		frappe.throw(_("This agent was not found."), frappe.PermissionError)
	if access.may_use(agent, user):
		return
	if owner == user:
		frappe.throw(_("Switch this agent on first. A routine can only be added to an agent that is on."))
	frappe.throw(_("This agent was not found, or it is not shared with you."), frappe.PermissionError)


def _plan(spec: dict) -> tuple[list[dict], dict, str]:
	"""``(steps, trigger, title)`` from a template, or from steps the caller wrote. Steps
	the caller wrote replace the template's; a trigger the caller wrote replaces its."""
	template = (
		templates.render(templates.get_template(spec["template"]), spec.get("answers"))
		if spec.get("template")
		else None
	)
	steps = spec.get("steps")
	if steps is None and template is None:
		raise InvalidArgumentError("give a template, or the steps of the routine")
	steps = template["steps"] if steps is None else [_step(i, s) for i, s in enumerate(steps, start=1)]
	trigger = _trigger_of(spec.get("trigger"), template["trigger"] if template else {})
	title = " ".join(str(spec.get("title") or (template or {}).get("title") or "").split())
	if not title:
		raise InvalidArgumentError("title is required")
	return steps, trigger, title


def _step(n: int, item) -> dict:
	if not isinstance(item, dict) or not isinstance(item.get("step"), str):
		frappe.throw(_("Step {0} needs a step type.").format(n))
	params = item.get("params", {})
	if isinstance(params, str):
		try:
			params = json.loads(params) if params.strip() else {}
		except ValueError:
			params = None
	if not isinstance(params, dict):
		frappe.throw(_("Step {0} has settings that are not a JSON object.").format(n))
	return {
		"step": item["step"].strip(),
		"params": params,
		"out": item.get("out"),
		"label": item.get("label"),
	}


def _trigger_of(given, base: dict) -> dict:
	if given is None:
		return dict(base)
	if not isinstance(given, dict):
		frappe.throw(_("The trigger must be an object, like {0}.").format('{"type": "manual"}'))
	unknown = sorted(set(given) - set(TRIGGER_KEYS))
	if unknown:
		frappe.throw(_("These trigger settings are not known: {0}.").format(", ".join(unknown)))
	return dict(given)


def _trigger_values(trigger: dict) -> dict:
	condition = trigger.get("event_condition")
	if isinstance(condition, dict):
		condition = json.dumps(condition, sort_keys=True)
	return {
		"trigger_type": trigger.get("type") or "manual",
		"cron": trigger.get("cron"),
		"timezone": trigger.get("timezone"),
		"skip_holidays": cint(trigger.get("skip_holidays")),
		"holiday_list": trigger.get("holiday_list"),
		"event_doctype": trigger.get("event_doctype"),
		"event": trigger.get("event"),
		"event_condition": condition,
	}


def _when_words(values: dict) -> str:
	kind = values["trigger_type"]
	if kind == "schedule":
		return f"On a schedule: {values['cron']}" + (
			f" ({values['timezone']})" if values.get("timezone") else ""
		)
	if kind == "document_event":
		return f"When a {values['event_doctype']} is changed ({values['event']})"
	return "Only when the person runs it"


def _plain_steps(rows: list[dict]) -> list[str]:
	"""One plain line per step: the step's own label, else the registry's, plus what it
	touches."""
	out = []
	for row in rows:
		spec = step_registry.spec(row["step"])
		params = json.loads(row["params_json"])
		label = row["label"] or spec.label
		touches = params.get("doctype")
		suffix = f" ({touches})" if touches else ""
		note = " Waits for the person to approve." if spec.kind == "gate" else ""
		out.append(f"{row['step_no']}. {label}{suffix}.{note}")
	return out


# --------------------------------------------------------------------------- #
# the confirm card text
# --------------------------------------------------------------------------- #
def describe_save(tool: str, args: dict) -> str:
	"""The plain line a parked save shows on its confirm card."""
	a = args if isinstance(args, dict) else {}
	if tool == "save_agent":
		verb = "Update agent" if a.get("agent") else "Create agent"
		picked = a.get("tools") or []
		extra = f" with {len(picked)} tools" if isinstance(picked, list) and picked else ""
		state = " (switched off)" if a.get("enabled") is not None and not cint(a["enabled"]) else ""
		return f"{verb} {a.get('agent_name') or a.get('agent') or ''}{extra}{state}".strip()
	count = len(a["steps"]) if isinstance(a.get("steps"), list) else None
	extra = (
		f" with {count} steps"
		if count
		else f" from the {a['template']} template"
		if a.get("template")
		else ""
	)
	return f"Save routine {a.get('title') or a.get('template') or ''}{extra}, switched off".strip()


def _plain(error: Exception) -> str:
	"""One plain sentence from a Frappe error (message text without markup)."""
	text = frappe.utils.strip_html_tags(str(error)).strip()
	return text or _("This could not be saved.")
