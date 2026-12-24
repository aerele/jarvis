"""The root agent's guided builder: five tools that let a person build an agent and its
routines by talking to the main Jarvis chat.

``propose_agent`` and ``propose_routine`` check a draft and answer in plain words; they
never write. ``save_agent`` and ``save_routine`` write, as the session user, and are
always gated: they sit in the always-ask set of ``jarvis.api`` (``_BRAKE``), so a
confirm card is shown on every route and the tool body only runs after the person
confirmed it. The save goes through the same code as the Agents page
(``api_agents.create_card`` / ``update_card`` and ``routine_store.save_routine``), so the
same validation, caps and owner-only rules apply. ``try_routine`` starts only a test run
("Try it", SLC-RC2) of a routine the person owns on an agent they own, and reads its result.

An agent must not build or change agents: every function here refuses inside a user
agent session or a routine run (``user_agents.agent_context``), and ``propose_agent`` /
``save_agent`` / ``try_routine`` are never pickable (``user_agents.AGENT_BUILDER_TOOLS``). The one exception
(Amendments 13): an agent's own web thread may check a routine and park a
``save_routine`` card for a routine on that same agent (``refuse_agent_session``).
"""

from __future__ import annotations

import json
import unicodedata
from contextlib import contextmanager
from pathlib import Path

import frappe
from frappe import _
from frappe.permissions import AUTOMATIC_ROLES
from frappe.utils import cint, get_system_timezone, now_datetime

from jarvis.agents import (
	access,
	agent_apps,
	agent_names,
	api_agents,
	app_step_guide,
	builder_template_use,
	builder_templates,
	calculations,
	card,
	guided_test,
	own_skills,
	routine_proposal,
	routine_store,
	schedule_text,
	self_routines,
	step_registry,
	step_words,
	templates,
	triggers,
)
from jarvis.agents.steps import a_type, placeholders
from jarvis.chat import user_agents
from jarvis.exceptions import InvalidArgumentError, PermissionDeniedError

ROUTINE = "Jarvis Routine"
BRIEF_PREVIEW = 240
MAX_NAME = 140  # Jarvis User Agent.agent_name
MAX_TITLE = 140  # Jarvis Routine.title
MAX_LABEL = 140  # a routine step's label
NOT_FOUND = "This agent was not found, or it is not shared with you."
# The routine tools' agent miss: the same words for every miss, plus where the ids are.
ROUTINE_AGENT_NOT_FOUND = NOT_FOUND + " propose_agent with no details lists the person's agents."
OTHER_AGENT = "I can only add routines to myself. Open the other agent to change it."
NEW_IS_DRAFT = "A new agent starts as a draft. Save it first, test it, then take it live."
DRAFT_LINE = "Draft: only you can chat with it; its routines do not run"
WORKSPACE_DEFAULT = "Workspace default"
MAX_CHOICES = 40
SKILL_LINE = 120  # a new or changed skill's description on the save card, one line
# BLD-3 (M-131): every feature in its place. Sharing (``visibility``, ``access``) stays on the
# Agents page (M-054, M-132: suggested later), so it is not a builder key.
CARD_KEYS = (
	"instructions",
	"tools",
	"connector_actions",
	"skills",
	"model_ref",
	"memory_enabled",
	"web_enabled",
	"apps",
	"avatar_shape",
	"avatar_color",
)
SWITCH_KEYS = ("memory_enabled", "web_enabled")
TEXT_KEYS = (
	("instructions", "The instructions"),
	("model_ref", "The model"),
	("avatar_shape", "The avatar shape"),
	("avatar_color", "The avatar color"),
)
# BLD-4 (M-131, U22): the person connects an app with a Connect card the chat draws from a
# ``jarvis-connect`` block. The model is never given an address or a settings path.
CONNECT_HOW = api_agents.CONNECT_HOW
NOT_READY_WORDS = {
	"not_signed_in": "connected by the company; you have not signed in yet",
	"not_tested": "added, but its connection test has not passed",
	"no_allowed_actions": "added, but no action is allowed yet",
}
MAX_REUSE_SHARED = 10
JOB_LINE = 160
# BLD-3 (M-131, M-132, design 3b): what an agent can have, its default, where it is set and
# the words that make the builder suggest it. Never a list of switches; the shell is never
# suggested to a business user, so it is not here.
FEATURES = (
	{
		"feature": "apps",
		"default": "none",
		"place": "this chat (apps=[key]); connect a new app with a jarvis-connect block",
		"suggest_when": "email customers, post to Slack, Shopify orders",
	},
	{
		"feature": "routines",
		"default": "on; each routine is saved off",
		"place": "this chat (propose_routine)",
		"suggest_when": "every Monday, each morning, when an order comes",
	},
	{
		"feature": "memory",
		"default": "on",
		"place": "this chat (memory_enabled), or Settings",
		"suggest_when": "remember how I like it",
	},
	{
		"feature": "web search",
		"default": "on",
		"place": "this chat (web_enabled), or Settings",
		"suggest_when": "check online, look up a rule",
	},
	{"feature": "files", "default": "always on", "place": "nothing to set", "suggest_when": ""},
	# W70: sending mail is switched on by the owner in Settings only, never from this chat.
	{
		"feature": "email",
		"default": "off",
		"place": "Settings only (Abilities, Email); every email asks the owner first",
		"suggest_when": "email customers, send reminders by email",
	},
	{
		"feature": "look",
		"default": "circle, no colour",
		"place": "this chat (avatar_shape, avatar_color), or Settings",
		"suggest_when": "the person asks for a colour or shape",
	},
	{
		"feature": "sharing",
		"default": "private",
		"place": "the Agents page, by the owner, after it goes live",
		"suggest_when": "my team, my colleagues",
	},
	{
		"feature": "telegram",
		"default": "off",
		"place": "the agent's Settings only (the bot token is a secret)",
		"suggest_when": "on my phone, when I am out, field staff",
	},
	{
		"feature": "browser",
		"default": "off",
		"place": "the agent's Settings only",
		"suggest_when": "log in to a portal, fill a website",
	},
	{
		"feature": "computer",
		"default": "off",
		"place": "the agent's Settings only",
		"suggest_when": "download from a website, run a tool",
	},
)
# BLD-5: the guided test questions. On the card and in the call only when they are given.
TEST_KEY = "tests"
SPEC_KEYS = (
	*CARD_KEYS,
	"ability",
	"agent",
	"agent_name",
	"enabled",
	"live",
	"tests",
	"title",
	"template",
	"answers",
	"steps",
	"trigger",
	"ask_first",
	"routine",
	"seen",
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
	"fields",
	"app",
	"action",
	"args",
	"since_arg",
	"items",
	"id",
	"time",
)
# Trigger settings that are text (a number or a list there is a plain refusal).
TRIGGER_TEXT_KEYS = (
	"type",
	"cron",
	"timezone",
	"holiday_list",
	"event_doctype",
	"event",
	"app",
	"action",
	"since_arg",
	"items",
	"id",
	"time",
)
EVENT_WORDS = {
	"after_insert": "is created",
	"on_update": "is saved",
	"on_submit": "is submitted",
	"on_cancel": "is cancelled",
}
# The trigger kinds the builder writes and can describe on its card. A web call start is written
# with NO secret and saved off (W48): its address and secret are made on the routine's screen
# (How it starts), where the secret shows once. A state or an app event start is set there too.
BUILDER_TRIGGERS = ("manual", "schedule", "document_event", "webhook", "app_event")
OTHER_TRIGGER_KIND = (
	"The trigger type must be manual, schedule, document_event, webhook or app_event. A start by a "
	"record reaching a state is set on the routine's screen: save the routine with "
	"trigger type manual, then tell the person to open the routine, How it starts. For text from "
	"outside (a mail, a web form), use webhook, or app_event when the person has the app connected "
	"(for example a new Gmail mail): call propose_routine with no steps, see how_to.outside_text."
)
# SLC-T1 left: an app start (a new mail, a new item) written from chat. The person's own app, a
# safe read of it, the agent's app list: the screen's checks (``api_routines._check_start``).
APP_START_NEEDS = (
	"A start by an app needs app and action: the key of an app on the agent's list that the person "
	"has connected, and one of its read actions, for example {type: 'app_event', app: 'gmail', "
	"action: 'one of its read actions'}. Call propose_routine with no steps: how_to.outside_text has it."
)
APP_START_NOTE = (
	"This routine starts when the app shows something new, checked every {0} minutes. It is saved "
	"off: the person switches it on from the routine's screen, which reads the app once."
)
APP_START_CHARS = 140
# The trigger settings each kind uses. A set value of another kind's setting is refused: it would
# be saved but shown on no card.
KIND_KEYS = {
	"manual": (),
	"schedule": ("cron", "timezone", "skip_holidays", "holiday_list"),
	"document_event": ("event_doctype", "event", "event_condition"),
	"webhook": ("fields",),
	"app_event": ("app", "action", "args", "since_arg", "items", "id", "time", "fields"),
}
# BLD-2 (M-130): the must-have facts before a draft. The builder reads the ERP first,
# pre-picks what it can and asks only the missing ones, at most ``MAX_ASKED``, on one
# ``jarvis-ask`` card. ``type`` is the card's question type; ``choices`` are starting
# options the builder may rewrite for the job (its guess first, marked "(my pick)").
MAX_ASKED = 5
QUESTIONS = (
	{"key": "job", "text": "What is the one job this agent does?", "type": "text", "choices": []},
	{
		"key": "who",
		"text": "Who gets what it makes?",
		"type": "single",
		"choices": ["Only me", "My team", "Customers, as drafts I check first"],
	},
	{"key": "never", "text": "What must it never do?", "type": "multi", "choices": []},
	{
		"key": "when",
		"text": "When should it work?",
		"type": "single",
		"choices": [
			"Only when I ask",
			"Every weekday morning",
			"Every Monday morning",
			"When a record changes",
		],
	},
	{
		"key": "ask_first",
		"text": "Should it ask you before it changes anything?",
		"type": "yesno",
		"choices": [],
	},
	{
		"key": "apps",
		"text": "Which apps does the job need?",
		"type": "multi",
		"choices": ["None, only the ERP"],
	},
)


# --------------------------------------------------------------------------- #
# guards
# --------------------------------------------------------------------------- #
def refuse_agent_session(routine: bool = False) -> None:
	"""Builder tools belong to the main chat. A user agent's session and a routine run
	never build or change agents, the agent itself included.

	The one exception (Amendments 13): ``routine=True`` (checking a routine, or parking
	the card of a ``save_routine``) is allowed in an agent's own WEB thread, a person at
	the browser. The routine is then held to that same agent (``_own_agent``). Channel
	sessions and routine runs are refused. The ``save_routine`` body itself never runs in
	an agent session: it runs only from the person's confirm, which has none."""
	context = user_agents.agent_context()
	if context is None:
		return
	if routine and context.agent and not context.routine and not context.get("channel"):
		return
	if routine and context.agent and not context.routine and context.get("channel"):
		# A linked person's own Telegram chat (owner, 2026-12-02): the same scope as the web chat.
		from jarvis.agents import self_routines

		self_routines.person_scope()
		return
	raise PermissionDeniedError(
		"An agent cannot build or change agents. Ask in the main Jarvis chat instead."
	)


def _own_agent(agent: str) -> str:
	"""In an agent's own web thread, the routine's agent: that agent (when none is named,
	or it is named by its row name or its ``agent_id``), else a refusal for any other
	agent. Outside an agent session: ``agent``."""
	context = user_agents.agent_context()
	if context is None or not context.agent:
		return agent
	if not agent:
		return context.agent
	if agent != context.agent and agent != frappe.db.get_value(api_agents.DOCTYPE, context.agent, "agent_id"):
		frappe.throw(_(OTHER_AGENT), frappe.PermissionError)
	return context.agent


def _begin(routine: bool = False) -> str:
	"""The session user, after the checks every builder tool starts with."""
	refuse_agent_session(routine)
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
	if builder_template_use.wanted(spec):
		# TPL-2 S3: make a new agent from a site template (``builder_template_use``).
		return builder_template_use.propose(user, spec)
	if builder_templates.wanted(spec):
		# TPL-2 S2: save this agent as a site template (``builder_templates``).
		return builder_templates.propose(user, spec)
	fields = _card_fields(spec)
	if not (spec.get("agent_name") or spec.get("agent") or fields):
		return _interview(user, spec.get("role_hint"))
	problems, doc = [], None
	try:
		doc = _agent_call(user, spec)[1]
	except (frappe.ValidationError, frappe.PermissionError) as e:
		problems.append(_plain(e))
	preview = _agent_preview(doc) if doc is not None else []
	extra = {}
	if doc is not None and builder_template_use.made_by_other(doc.name, user):
		# S3 review F2: the brief of an agent made from another person's template is their text.
		preview = builder_template_use.fence_made(preview)
		extra["preview_note"] = _(builder_template_use.MADE_NOTE).replace("details", "preview", 1)
	return {
		"valid": not problems,
		"problems": problems,
		# BLD-4: apps on the draft the person has not connected yet, each with where to connect it.
		"connect": _to_connect(doc, user) if doc is not None else [],
		"preview": preview,
		**extra,
		# BLD-5: the guided test with the owner's marks, so wrong answers get fixed.
		"tests": guided_test.stored(doc.get("test_questions")) if doc is not None else [],
		"note": "Nothing is saved. Call save_agent with the same details after the person agrees.",
	}


def precheck(tool: str, args: dict) -> dict:
	"""Run before a save tool parks its confirm card: raises when the save could only
	fail, so the person is never asked to confirm a call that cannot run.

	Returns the call in its final form (Amendments 9): text cleaned, lists parsed and
	de-duplicated, defaults made explicit, a template resolved into its steps. The gate
	builds the card from it, seals it, and Confirm runs exactly it."""
	user = _begin(routine=tool == "save_routine")
	if tool == "save_routine" and (action := self_routines.action_of(args)):
		# Amendments 23: switch on, a new schedule or a delete of one of the agent's own routines.
		return self_routines.precheck(action, args)
	spec = {k: (args or {}).get(k) for k in SPEC_KEYS}
	if tool == "save_agent" and builder_template_use.wanted(spec):
		return builder_template_use.precheck(user, spec)
	if tool == "save_agent" and builder_templates.wanted(spec):
		return builder_templates.precheck(user, spec)
	if tool == "save_agent":
		return _agent_call(user, spec)[0]
	# The gate seals the routine's state as it is now; a ``seen`` from the model never counts.
	call, draft = _routine_call(user, {**spec, "seen": None})
	if (target := draft["target"]) and not _update_diff(target, draft["values"], draft["steps"]):
		# A card would only switch the routine off: say what an update takes instead.
		frappe.throw(_(NOTHING_CHANGES))
	if not target and _telegram_session():
		# A new routine is only proposed: it is checked and saved on its page in Jarvis.
		raise PermissionDeniedError(routine_proposal.TELEGRAM)
	return call


def _telegram_session() -> bool:
	from jarvis.agents import telegram_cards

	return telegram_cards.session_parts() is not None


def _check_agent(user: str, spec: dict, fields: dict):
	"""The draft agent document after every card check (the controller's own validate),
	not saved. Raises a ``frappe.ValidationError`` or ``PermissionError`` on a problem."""
	doc = _draft_doc(user, spec, fields)
	with write_scope():
		doc.validate()
	return doc


def save_agent(**spec) -> dict:
	"""Create the caller's agent (``agent`` blank) or update their own (``agent`` set).

	Saves the final form of the call (``_agent_call``): after a confirm that is the
	sealed call the card was built from, which is already final, so what is written is
	what the card showed."""
	user = _begin()
	if builder_template_use.wanted(spec):
		# The sealed call of an agent card made from a template (TPL-2 S3), after the Confirm.
		return builder_template_use.save(user, spec)
	if builder_templates.wanted(spec):
		# The sealed call of a ``template`` card (TPL-2 S2), after the person confirmed it.
		return builder_templates.save(user, spec)
	name = _text(spec.get("agent"), _("The agent"))
	if name and not access.may_edit(name, user):
		raise PermissionDeniedError("This agent was not found, or it belongs to someone else.")
	call = _agent_call(user, spec)[0]
	fields = {k: v for k, v in call.items() if k not in ("agent", "agent_name", "live")}
	with write_scope():
		if name:
			if "agent_name" in call:
				fields["agent_name"] = call["agent_name"]
			doc = api_agents.update_card(name, fields)
			if call.get("live"):
				doc = api_agents.take_live(name)
			created = False
		else:
			doc = api_agents.create_card(call["agent_name"], fields=fields, draft=True)
			created = True
	return {
		"doctype": api_agents.DOCTYPE,
		"name": doc.name,
		"agent": doc.name,
		"agent_name": doc.agent_name,
		"created": created,
		"enabled": cint(doc.enabled),
		"ability": user_agents.level_word(doc),
		"draft": bool(cint(doc.is_draft)),
		"spa_route": spa_route(doc.name),
		"note": _DRAFT_NOTE if cint(doc.is_draft) else _LIVE_NOTE,
	}


# BLD-1: what the builder tells the person after a save.
_DRAFT_NOTE = (
	"Saved as a draft: only the owner can chat with it, its routines do not run and nobody else "
	"sees it. Ask the owner to test it in its chat, then take it live."
)
_LIVE_NOTE = "Saved. It is private to the owner. The person can change or share it on the Agents page."


def spa_route(agent: str) -> str:
	"""The Agents page route of ``agent``'s chat (router relative), for the receipt link."""
	from urllib.parse import quote

	return f"/agents?agent={quote(agent or '', safe='')}"


def _agent_call(user: str, spec: dict):
	"""``(call, doc)``: the save_agent call in its final form, and the checked draft.

	Every value is read back from the draft after the controller's own validate, so it
	is what the save stores (tools sorted and de-duplicated, skills de-duplicated, text
	stripped). A new agent names every setting, so no default is applied later; an update
	names only what it changes."""
	spec = _clean_agent_spec(spec)
	doc = _check_agent(user, spec, _card_fields(spec))
	call: dict = {}
	if spec.get("agent"):
		call["agent"] = spec["agent"]
		keys = [k for k in (*CARD_KEYS, TEST_KEY, "agent_name", "enabled") if spec.get(k) is not None]
		if spec.get("live"):
			call["live"] = True
	else:
		# A new agent names every setting. Its tools are the core ones, or, for a legacy
		# Custom agent, the explicit list: so the form is a fixed point. ``ability`` is
		# accepted and ignored (Amendments 21: one level).
		custom = user_agents.level_of(doc) == user_agents.LEVEL_CUSTOM
		keys = [k for k in CARD_KEYS if k != "tools" or custom]
		keys += ["agent_name", "enabled"]
		if spec.get(TEST_KEY) is not None:
			keys.append(TEST_KEY)
	for key in keys:
		call[key] = _stored_value(doc, key)
	return call, doc


def _clean_agent_spec(spec: dict) -> dict:
	spec = dict(spec)
	spec["agent"] = _text(spec.get("agent"), _("The agent"))
	live = spec.get("live")
	if live is not None and not isinstance(live, bool | int):
		frappe.throw(_("live must be true or false."))
	if live and not spec["agent"]:
		frappe.throw(_(NEW_IS_DRAFT))
	for key, what in TEXT_KEYS:
		if spec.get(key) is not None:
			spec[key] = _text(spec[key], _(what))
	for key in SWITCH_KEYS:
		if spec.get(key) is not None and not isinstance(spec[key], bool | int):
			frappe.throw(_("{0} must be true or false.").format(key))
	if spec.get("agent_name") is not None:
		spec["agent_name"] = clean_label(spec["agent_name"], MAX_NAME, _("The agent name")) or None
	return spec


def _stored_value(doc, key: str):
	"""``key`` of the save_agent call, as the checked draft will store it."""
	if key == "tools":
		return user_agents.picked_tools(doc.tools_json)
	if key == "ability":
		return user_agents.level_word(doc)
	if key == "skills":
		return [_skill_item(r) for r in doc.get("own_skills") or []]
	if key == "connector_actions":
		return [{"connector": r.connector, "action": r.action} for r in doc.connector_actions or []]
	if key == TEST_KEY:
		return guided_test.call_form(doc.get("test_questions"))
	if key == "apps":
		return [r.app_key for r in doc.get("apps") or []]
	if key in ("enabled", *SWITCH_KEYS):
		return cint(doc.get(key))
	return doc.get(key) or ""


def _skill_item(row) -> dict:
	"""One own skill as the card carries it; ``copied_from`` only when there is one."""
	item = {"name": row.skill_name, "description": row.description, "body": row.body}
	if row.copied_from:
		item["copied_from"] = row.copied_from
	return item


def _card_fields(spec: dict) -> dict:
	"""The card settings the caller named (only the ones that were given). ``ability`` is
	accepted and ignored (Amendments 21): an explicit tool list is a legacy Custom agent."""
	return {k: spec[k] for k in (*CARD_KEYS, TEST_KEY) if spec.get(k) is not None}


def _draft_doc(user: str, spec: dict, fields: dict):
	"""The agent document as it would be saved, not saved. Update drafts start from
	the stored card of an agent the caller owns."""
	name = _text(spec.get("agent"), _("The agent"))
	if name:
		if not access.may_edit(name, user):
			raise frappe.PermissionError(_("This agent was not found, or it belongs to someone else."))
		doc = frappe.get_doc(api_agents.DOCTYPE, name)  # a draft to validate, not saved
		doc.load_doc_before_save()  # so saved rows are not checked again as new
		if spec.get("agent_name"):
			fields = {**fields, "agent_name": spec["agent_name"]}
		extra = {"enabled": cint(spec["enabled"])} if spec.get("enabled") is not None else {}
		api_agents.apply_fields(doc, {**fields, **extra})
		if spec.get("live"):
			doc.is_draft = 0
		return doc
	agent_name = _text(spec.get("agent_name"), _("The agent name"))
	if not agent_name:
		raise frappe.ValidationError(_("Give the agent a name."))
	agent_names.require_free(agent_name, user)  # w74: the controller checks again under the lock
	# new_doc: the DocType defaults (memory on) are set as insert sets them, so the draft
	# and the card show what the saved agent will have.
	doc = frappe.new_doc(api_agents.DOCTYPE)
	doc.update(
		{
			"agent_name": agent_name,
			"instructions": api_agents.DEFAULT_BRIEF.format(name=agent_name),
			"enabled": 0,
			"is_draft": 1,  # BLD-1: a new agent from the builder is its owner's draft
			"visibility": "Private",
			"owner": user,
		}
	)
	if fields.get("instructions") is None:
		fields["instructions"] = doc.instructions
	enabled = spec.get("enabled")
	fields["enabled"] = 1 if enabled is None else cint(enabled)
	api_agents.apply_fields(doc, fields)
	return doc


def _agent_preview(doc) -> list[str]:
	"""The draft in plain lines the person can read and confirm."""
	picked = user_agents.ability_tools(doc)
	actions = [f"{r.connector}: {r.action}" for r in doc.connector_actions or []]
	skills = own_skills.names_of(doc)
	brief = " ".join((doc.instructions or "").split())
	lines = [
		f"Agent: {doc.agent_name}",
		"Switched on" if cint(doc.enabled) else "Switched off",
		DRAFT_LINE if cint(doc.is_draft) else "Live",
		f"Brief: {brief[:BRIEF_PREVIEW]}{'...' if len(brief) > BRIEF_PREVIEW else ''}",
		f"Can do: {user_agents.level_of(doc)}",
		f"Tools ({len(picked)}): {', '.join(picked) or 'none'}",
	]
	if actions:
		lines.append(f"Connector actions: {', '.join(actions)}")
	if skills:
		lines.append(f"Skills: {', '.join(skills)}")
	if doc.model_ref:
		lines.append(f"Model: {doc.model_ref}")
	apps = [r.app_key for r in doc.get("apps") or []]
	if apps:
		labels = agent_apps.labels(apps)
		lines.append(f"Apps: {', '.join(labels[k] for k in apps)}")
	lines.append("Memory: on" if cint(doc.memory_enabled) else "Memory: off")
	lines.append("Web search: on" if cint(doc.get("web_enabled")) else "Web search: off")
	lines.append("Email: on" if cint(doc.get("email_enabled")) else "Email: off")
	return lines


SETUP_NOTE = (
	"A card with a button to set up the agent is now shown to the person. Say in one short line "
	"that they can press it. Do not ask the questions yourself and do not call save_agent for a new agent."
)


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
	apps = _connected_app_labels()
	questions = [dict(q) for q in QUESTIONS]
	for question in questions:
		if question["key"] == "apps":
			question["choices"] = [*apps, *question["choices"]]
	owned = frappe.db.count(api_agents.DOCTYPE, {"owner": user})
	return {
		"guide": f"{_(SETUP_NOTE)}\n\n{guide_text()}",
		"roles": roles[:MAX_CHOICES],
		"tool_choices": {g["label"]: [t["id"] for t in g["tools"]] for g in user_agents.pickable_groups()},
		"core_tools": len(user_agents.level_tools(user_agents.LEVEL_CHANGE)),
		"routine_templates": listed,
		"questions": questions,
		"ask": {
			"max_questions": MAX_ASKED,
			"how": "Only for an agent that already exists. A NEW agent is set up on the card in `setup`.",
		},
		# A new agent is made in the setup dialog, not by interviewing in chat: the chat shows a
		# card with a button that opens it (``AgentSetupCard``).
		"setup": {
			"card": "agent_setup",
			"job": (role_hint or "").strip()[:300],
			"owned": owned,
			"max": user_agents.MAX_PER_OWNER,
			"at_cap": owned >= user_agents.MAX_PER_OWNER,
		},
		"note": _(SETUP_NOTE),
		"connected_apps": apps,
		"limits": {"owned": owned, "max_per_owner": user_agents.MAX_PER_OWNER},
		"reuse": _reuse(user),
		"apps": _app_choices(),
		"features": [dict(f) for f in FEATURES],
		# TPL-2 S3: the site templates the person may make an agent from (others' text fenced).
		"templates": builder_template_use.listed(user),
		"ids_note": _(IDS_NOTE),
	}


def _reuse(user: str) -> list[dict]:
	"""BLD-3 (M-131 rung 1): the agents the person already has, their own first, then the ones
	shared with them, each with its apps and the person's own routines on it (and, for their
	own, its job in one line), so the builder can offer a routine on one that fits instead of a new agent. Only the
	owner may change an agent (``mine``); a shared one names its owner."""
	fields = ["name", "agent_name", "instructions", "enabled", "is_draft", "owner"]
	rows = frappe.get_list(
		api_agents.DOCTYPE, filters={"owner": user}, fields=fields, order_by="creation asc"
	)
	if access.person_ok(user):
		# The same candidates as the Agents page list (``api_agents.list_agents``).
		rows += api_agents._shared_candidates(user)[:MAX_REUSE_SHARED]
	if not rows:
		return []
	names = [r.name for r in rows]
	routines: dict[str, list] = {}
	for r in frappe.get_list(
		ROUTINE,
		filters={"agent": ["in", names], "routine_owner": user},
		fields=["name", "agent", "title"],
		order_by="creation asc",
	):
		routines.setdefault(r.agent, []).append(r)
	# S3 review F2: the person's own agents made from another person's template.
	foreign = builder_template_use.made_by_others([r.name for r in rows if r.owner == user], user)
	apps = agent_apps.keys_by_agent(names)
	others = sorted({r.owner for r in rows if r.owner != user})
	# System context: a shared person may not read the User list; only the owners' names
	# of agents shared with them leave this read.
	owners = (
		dict(
			frappe.get_all(
				"User", filters={"name": ["in", others]}, fields=["name", "full_name"], as_list=True
			)
		)
		if others
		else {}
	)
	return [_reuse_row(r, user, owners, apps, routines, r.name in foreign) for r in rows]


def _reuse_row(r, user: str, owners: dict, apps: dict, routines: dict, foreign: bool = False) -> dict:
	"""One agent for ``_reuse``. ``job`` (the first line of the brief) only for the person's
	own agents (security review finding 8): another person's brief is text this person did
	not write, and it would reach the main chat's tool result, which has their full tools.
	S3 review F2: an agent made from another person's template keeps that person's brief and
	routine titles, so its ``job`` and titles go inside the untrusted fence (``about``) and
	``my_routines`` holds the routine ids."""
	mine = r.owner == user
	mine_routines = routines.get(r.name, [])
	row = {
		"agent": r.name,
		"agent_name": r.agent_name,
		"mine": mine,
		"owner": "" if mine else (owners.get(r.owner) or r.owner),
		"on": bool(cint(r.enabled)),
		"draft": bool(cint(r.is_draft)),
		"apps": apps.get(r.name, []),
		"my_routines": [x.title for x in mine_routines],
	}
	if mine and foreign:
		row["my_routines"] = [x.name for x in mine_routines]
		row["about"] = builder_template_use.fence_made(
			{
				"job": _one_line(r.instructions, JOB_LINE),
				"my_routines": [{"routine": x.name, "title": x.title} for x in mine_routines],
			}
		)
		row["about_note"] = _(builder_template_use.MADE_NOTE).replace("details", "about", 1)
	elif mine:
		row["job"] = _one_line(r.instructions, JOB_LINE)
	return row


def _app_choices() -> dict:
	"""BLD-4 (M-131, U22): the apps for this job. ``connected``: ready now, may go on the agent
	(``apps=[key]``). ``not_ready``: visible to the person but not usable yet, with why.
	``can_add``: catalogue apps nobody added yet. ``how_to_connect``: how to ask the person to connect
	one (their own sign-in, never through the model, M-053). The interview still answers when
	the connectors cannot be read."""
	from jarvis.connectors import action_rows, catalog, readiness
	from jarvis.tools.list_connector_actions import _resolve_connectors

	out: dict = {"connected": [], "not_ready": [], "can_add": [], "how_to_connect": CONNECT_HOW}
	try:
		out["connected"] = [{"key": a["key"], "label": a["label"]} for a in agent_apps.connected_apps()]
		rows = list(_resolve_connectors(None, extra_fields=readiness.ROW_FIELDS).values())
		children = action_rows.by_parent([r["name"] for r in rows], list(readiness.ACTION_FIELDS))
		why = readiness.reasons(rows, children)
		ready = {a["key"] for a in out["connected"]}
		out["not_ready"] = [
			{
				"key": r["key"],
				"label": r.get("label") or r["key"],
				"why": NOT_READY_WORDS.get(why[r["name"]], why[r["name"]]),
			}
			for r in rows
			if why[r["name"]] is not None and r["key"] not in ready
		][:MAX_CHOICES]
		seen = {r["key"] for r in rows}
		keys = catalog.keys()
		out["can_add"] = [n for n in catalog.preset_names() if keys.get(n) not in seen][:MAX_CHOICES]
	except Exception:
		frappe.log_error(title="jarvis.builder.app_choices", message=frappe.get_traceback())
	return out


def _to_connect(doc, user: str) -> list[dict]:
	"""The apps new on the draft that the person has not connected (signed in to) yet, each
	with its label. The save may still pass (a company app the person has
	not signed in to is allowed on the list); the agent cannot use it until they connect."""
	before = doc.get_doc_before_save() if not doc.is_new() else None
	kept = {r.app_key for r in (before.get("apps") or [])} if before else set()
	new = [r.app_key for r in doc.get("apps") or [] if r.app_key not in kept]
	if not new:
		return []
	try:
		ready = {a["key"] for a in agent_apps.connected_apps()}
	except Exception:
		frappe.log_error(title="jarvis.builder.to_connect", message=frappe.get_traceback())
		ready = set()
	labels = agent_apps.labels([k for k in new if k not in ready])
	return [{"key": k, "label": labels[k]} for k in new if k not in ready]


def _connected_app_labels() -> list[str]:
	"""The labels of the apps the person has connected, for the apps question. The interview
	still answers when the connector list cannot be read (the question then offers none)."""
	from jarvis.agents import agent_apps

	try:
		return [a["label"] for a in agent_apps.connected_apps() if a.get("label")][:MAX_CHOICES]
	except Exception:
		frappe.log_error(title="jarvis.builder.connected_apps", message=frappe.get_traceback())
		return []


def guide_text() -> str:
	"""How to interview the person and build well: the agent-builder skill text without
	its header. Delivered here because the app has no shipped-skill channel, and only the
	main chat can reach this tool."""
	text = GUIDE_FILE.read_text(encoding="utf-8")
	return text.split("---", 2)[2].strip() if text.startswith("---") else text.strip()


# --------------------------------------------------------------------------- #
# routines
# --------------------------------------------------------------------------- #
def _computer_next(spec: dict) -> dict:
	"""What the agent does itself when its own step needs the computer and its settings do not let
	routines use it: it shows the switch's card, and never sends the person to the settings."""
	agent = (user_agents.agent_context() or {}).get("agent")
	steps = spec.get("steps")
	params = [s.get("params") for s in (steps if isinstance(steps, list) else []) if isinstance(s, dict)]
	mine = any(
		isinstance(p, dict)
		and p.get("allow_computer")
		and agent in (p.get("agent"), _step_agent(p.get("agent"), frappe.session.user))
		for p in params
	)
	if not agent or not mine or frappe.db.get_value(user_agents.DOCTYPE, agent, "computer_in_routines"):
		return {}
	return {"next": COMPUTER_NEXT}


def _step_settings(spec: dict) -> dict:
	"""The settings each step takes, when the draft gives one it does not: told only which one is
	wrong, a model tried ten names one by one."""
	takes = {}
	steps = spec.get("steps")
	for step in steps if isinstance(steps, list) else []:
		found = step_registry.spec(step.get("step")) if isinstance(step, dict) else None
		allowed = list((found.params_schema.get("properties") or {}) if found else [])
		if found and isinstance(step.get("params"), dict) and set(step["params"]) - set(allowed):
			takes[found.name] = allowed
	return {"step_settings": takes} if takes else {}


def _step_types(spec: dict) -> dict:
	"""Every step type, when the draft names one that does not exist: a model that was only told
	"unknown" guessed names, then told the person that a routine cannot use the computer."""
	steps = spec.get("steps")
	named = [s.get("step") for s in (steps if isinstance(steps, list) else []) if isinstance(s, dict)]
	if all(step_registry.spec(name) for name in named):
		return {}
	return {
		"step_types": {name: s.label for name, s in step_registry.STEPS.items()},
		"computer_or_web": COMPUTER_STEP,
	}


def propose_routine(**spec) -> dict:
	"""Check a routine draft and describe it in plain words. Nothing is saved. Called with
	neither a template nor steps it answers how to build one (``routine_guide``)."""
	if action := self_routines.action_of(spec):
		if action not in self_routines.READ_ACTIONS:
			main = user_agents.agent_context() is None
			words = (
				self_routines.main_chat_words(action) if main else _(self_routines.CHANGE_WITH).format(action)
			)
			return {"valid": False, "problems": [words]}
		return self_routines.read(action, spec.get("routine"))
	user = _begin(routine=True)
	if spec.get("template") is None and not spec.get("steps") and not spec.get("routine"):
		return {
			"valid": False,
			"problems": ["Give a template, or the steps of the routine."],
			"how_to": routine_guide(),
			"plain_steps": [],
			"note": _NOT_SAVED,
		}
	try:
		call, draft = _routine_call(user, {**spec, "seen": None})
	except step_registry.VagueSteps as e:
		return {
			"valid": False,
			"problems": [a["ask"] for a in e.asks],
			"ask": e.asks,
			"plain_steps": [],
			"note": _ASK_FIRST_NOTE,
		}
	except (frappe.ValidationError, frappe.PermissionError) as e:
		return {
			"valid": False,
			"problems": [_plain(e)],
			**_computer_next(spec),
			**_step_types(spec),
			**_step_settings(spec),
			"plain_steps": [],
			"note": _NOT_SAVED,
		}
	target = draft["target"]
	update = {"routine": target.name, "current_title": target.title} if target else {}
	note = _(UPDATE_PROPOSED).format(target.title) if target else _(PROPOSED)
	agent = draft["values"]["agent"]
	if target and user_agents.agent_context() is None and builder_template_use.made_by_other(agent, user):
		return {**_fenced_routine_answer(call, draft, target, agent), **_save_next(spec, target)}
	return {
		"valid": True,
		"problems": [],
		**update,
		"title": draft["values"]["title"],
		"agent": agent,
		# The routine checks already let this person reach the agent.
		"agent_name": frappe.db.get_value(api_agents.DOCTYPE, agent, "agent_name") or "",
		"ids_note": _(IDS_NOTE),
		"when": _when_words(draft["values"]),
		# The trigger and ask_first as save_routine takes them: a change of only the time edits
		# this trigger and keeps its days (live 2026-12-07: "every Monday" came back daily).
		"trigger": call["trigger"],
		"ask_first": call["ask_first"],
		"changes": step_words.changes_words(draft["values"]["ask_first"]),
		"plain_steps": _plain_steps(draft["steps"]),
		"steps": call["steps"],
		"note": " ".join([note, _(switch_on_words()), *_outside_notes(draft)]),
		**_save_next(spec, target),
	}


ROUTINE_CHANGE_KEYS = ("template", "steps", "trigger", "title", "ask_first")


def _save_next(spec: dict, target) -> dict:
	"""``{"next": ...}`` for a clean check that has something to save: a new routine, or an update
	that gives at least one change. A read of one routine (``routine`` only, which returns its
	steps as they are) is not a draft: saving it would card an unchanged update."""
	if target and all(spec.get(key) in (None, "", [], {}) for key in ROUTINE_CHANGE_KEYS):
		return {}
	return {"next": _(SAVE_NEXT)}


def _outside_notes(draft: dict) -> list[str]:
	"""Where a web call routine gets its address (or that a changed one keeps it), and what text
	from outside means for asking (``app_step_guide.notes``), for the answer of a propose or a save."""
	notes = app_step_guide.notes(draft["steps"], draft["values"]["trigger_type"], bool(draft["target"]))
	if draft["values"]["trigger_type"] == "app_event":
		from jarvis.agents import trigger_apps

		notes.insert(0, _(APP_START_NOTE).format(trigger_apps.EVERY_MINUTES))
	return notes


# S3 review F2: an update of a routine on an agent made from another person's template.
UPDATE_PROPOSED_FENCED = (
	"Nothing is saved. Saving changes this routine (same id and run history) and switches it off."
)


def _fenced_routine_answer(call: dict, draft: dict, target, agent: str) -> dict:
	"""The ``propose_routine`` answer of an update on an agent made from another person's
	template: the stored title, start and step settings are that person's text, so they go
	inside the untrusted fence (``details``). The ids stay outside, for the next call."""
	details = {
		"current_title": target.title,
		"title": draft["values"]["title"],
		"when": _when_words(draft["values"]),
		"trigger": call["trigger"],
		"plain_steps": _plain_steps(draft["steps"]),
		"steps": call["steps"],
	}
	return {
		"valid": True,
		"problems": [],
		"routine": target.name,
		"agent": agent,
		"agent_name": frappe.db.get_value(api_agents.DOCTYPE, agent, "agent_name") or "",
		"ids_note": _(IDS_NOTE),
		"ask_first": call["ask_first"],
		"changes": step_words.changes_words(draft["values"]["ask_first"]),
		"details": builder_template_use.fence_made(details),
		"details_note": _(builder_template_use.MADE_NOTE),
		"note": _(UPDATE_PROPOSED_FENCED) + " " + _(switch_on_words()),
	}


def save_routine(**spec) -> dict:
	"""Save the routine, switched off, owned by the caller. Saves the final form of the
	call (``_routine_call``), which after a confirm is the sealed call the card showed.
	With an ``action`` (Amendments 23): run, off and stop run at once in the agent's own chat;
	on, schedule and delete run only from the person's confirm of the sealed call."""
	if action := self_routines.action_of(spec):
		if action in self_routines.NO_CARD:
			return self_routines.change_now(action, spec.get("routine"))
		if action in self_routines.READ_ACTIONS:
			frappe.throw(_(self_routines.READ_WITH).format(action))
		_begin()
		return self_routines.apply(spec)
	user = _begin()
	draft = _routine_call(user, spec)[1]
	target = draft["target"]
	if target and not spec.get("seen"):
		# The gate seals ``seen`` on every update card: without it this is no confirmed call.
		raise PermissionDeniedError("Changing a routine always asks you first.")
	with write_scope():
		if target:
			# An update is new, untested behaviour: it is saved switched off, like a new routine.
			# One write with the row locked: the sealed state is checked again under the lock and
			# the steps are saved off together, so a switch on after the check cannot keep them on.
			name = routine_store.save_routine(
				draft["values"], owner=user, name=target.name, seen=spec["seen"], switch_off=True
			)
		else:
			name = routine_store.save_routine(draft["values"], owner=user)
	return {
		"doctype": ROUTINE,
		"name": name,
		"routine": name,
		"agent": draft["values"]["agent"],
		# The receipt names it: "Changed the routine <title>". S3 review F2: not for a routine on an
		# agent made from another person's template (their text; the card showed it).
		"title": ""
		if target and builder_template_use.made_by_other(draft["values"]["agent"], user)
		else draft["values"]["title"],
		"ids_note": _(IDS_NOTE),
		"enabled": 0,
		"updated": bool(target),
		"spa_route": spa_route(draft["values"]["agent"]),
		"note": " ".join(
			[
				_(UPDATED) if target else _(SAVED),
				_(switch_on_words(confirmed=True)),
				*_outside_notes(draft),
			]
		),
	}


def switch_on_words(confirmed: bool = False) -> str:
	"""Where a saved routine is switched on, for the chat that asked: the agent's own chat has the
	``on`` action (a card); the main chat has none (Amendments 23 (d)), so the person does it on the
	agent's Routines. ``confirmed``: in a Confirm, which has no session key, the request is marked
	for an agent's chat (``dispatch_confirmed``)."""
	from jarvis.tools import _own_records

	in_agent = (
		bool(frappe.flags.get(_own_records.CONFIRM_FLAG))
		if confirmed
		else user_agents.agent_context() is not None
	)
	return SWITCH_ON_HERE if in_agent else SWITCH_ON_MAIN


# A main-chat update of a routine (``routine`` with new steps or a template): the person's own
# routine on their own agent. Every miss reads the same, so it never tells whose a routine is.
ROUTINE_NOT_FOUND = (
	"This routine was not found on this agent, or it is not yours. propose_agent with no details "
	"lists each agent's routines (my_routines)."
)
# Two of the person's own routines on the agent share the title: ask, never guess. Only their ids.
SAME_TITLE = (
	"More than one of your routines on this agent is called {0}. Ask the person which one "
	"(propose_routine with each id shows it), then use its id: {1}."
)
UPDATE_PROPOSED = (
	"Nothing is saved. Saving changes the routine {0} (same id and run history) and switches it off."
)
PROPOSED = (
	"Nothing is saved. The person checks the steps and saves it on the steps page; it is saved switched off."
)
# Live wave 31: the model showed the person raw ids ("(uaktrbrmta)"). Every answer on the routine
# and template paths pairs an id with its title and carries this one fixed note.
IDS_NOTE = "Ids are for calls only. Tell the person names and titles, never an id."
SAVED = "Saved and switched off."
# Live demo 3 (2026-12-07): after a clean check the model described the card in words and waited
# for "save it". Saving is what shows the real card, in the same turn.
SAVE_NEXT = (
	"Now call save_routine with the same arguments. It shows the person the real card. Do not "
	"describe the card in words."
)
# Where a routine is switched on (``switch_on_words``). The main chat cannot: it says so, so the
# model stops offering "say the word and I'll switch it on" (live 2026-12-07).
SWITCH_ON_HERE = "When the person asks, switch it on with save_routine action on, or run it now."
SWITCH_ON_MAIN = (
	"From the main chat it cannot be switched on: test it with try_routine, then tell the person: "
	+ self_routines.SWITCH_ON_WHERE
)
# BO3 (live 2026-12-07): a second routine of the same design was met with "an identical one exists",
# said of a routine that was OFF. The refusal now names the routine, says whether it runs, and gives
# both next calls. The id is for the call, as ``IDS_NOTE`` says.
TITLE_TAKEN = (
	"You already have a routine with this title on this agent: {0} (id {1}, switched {2}). To change "
	"that one, call again with routine {1} and only what changes. To make a new one, use another "
	"title. A routine that is off does not run."
)
# An update that names the routine and changes nothing: no card (a card would switch it off).
NOTHING_CHANGES = (
	"This changes nothing. With routine, give only what changes: trigger, ask_first, title or steps. "
	"propose_routine with agent and routine shows them as they are."
)
# Triggers the builder changes (BO4). A web call routine is changed here too: its web address and
# secret are server fields that a save never touches, so a change keeps them, saves the routine
# off, and shows a change of its field names on the card. Only the KIND of a start is never changed
# to or from a web call here (the secret is made and cleared on the routine's screen).
UPDATE_TRIGGERS = ("manual", "schedule", "document_event", "webhook")
UPDATE_OTHER_TRIGGER = (
	"The builder can change only a routine that runs by hand, on a schedule, when a record changes "
	"or by a web call. The person changes this one on its screen: open the agent, then its Routines, "
	"then How it starts. To change its steps, make a new routine with propose_routine and the same "
	"trigger."
)
UPDATE_TO_APP = (
	"A routine is made with an app start, never changed into one. Make a new routine "
	"(propose_routine without routine), or the person changes the start on the routine's screen: "
	"open the routine, How it starts."
)
UPDATE_TO_WEBHOOK = (
	"A routine is made with a web call start, never changed into one. Make a new routine "
	"(propose_routine without routine), or the person changes the start on the routine's screen: "
	"open the routine, How it starts."
)
UPDATE_FROM_WEBHOOK = (
	"A web call routine keeps its web address and secret, so its start cannot be changed into another "
	"kind here. Make a new routine (propose_routine without routine), or the person changes the start "
	"on the routine's screen: open the routine, How it starts."
)
# An update that turns "ask first" off: the card says so plainly (as the own-chat by_itself card).
ASK_FIRST_OFF = "It asks you first now. After this change it runs by itself. " + self_routines.BY_ITSELF_MEANS
UPDATED = "Changed and switched off."
# FA2: shown on the change card when the routine is on now. The renderers show a fixed "It is on
# now. Test it again, then switch it on." for the key ``was_on``, which read as "it stays on" (live
# demo 5), so the card no longer sends ``was_on``: it sends ``on_now`` and this line in ``will``.
SAVING_SWITCHES_OFF = "Saving switches it off. Test it, then switch it on."
# SEC F2: a changed web call routine keeps the address and secret it had; the card says so.
KEPT_WEB_ADDRESS = "It keeps its web address and secret."
# What an update keeps unless the call names it again.
_UPDATE_FIELDS = [
	"name",
	"title",
	"agent",
	"routine_owner",
	"enabled",
	"modified",
	"ask_first",
	"trigger_type",
	"cron",
	"timezone",
	"skip_holidays",
	"holiday_list",
	"event_doctype",
	"event",
	"event_condition",
	"trigger_config",
]


def _update_target(user: str, agent: str, ref):
	"""The routine an update names (its id, or its exact title when exactly one of the user's
	routines on ``agent`` has it), or None when ``ref`` is empty (a new routine). Only the
	user's own routine on an agent the user owns; anything else raises ``frappe.PermissionError``
	with one message. A routine with a run in progress is not changed (as a delete)."""
	ref = _text(ref, _("The routine"))
	if not ref:
		return None
	if frappe.db.get_value(api_agents.DOCTYPE, agent, "owner") != user:
		frappe.throw(_(ROUTINE_NOT_FOUND), frappe.PermissionError)
	mine = {"agent": agent, "routine_owner": user}
	# system context: the filter on agent and routine_owner is the row rule
	row = frappe.db.get_value(ROUTINE, {**mine, "name": ref}, _UPDATE_FIELDS, as_dict=True)
	if not row:
		# system context, as the read above: the filter on agent and routine_owner is the row
		# rule. get_list would hide a routine whose row `owner` is not the person (if_owner).
		found = frappe.get_all(ROUTINE, filters={**mine, "title": ref}, fields=_UPDATE_FIELDS, limit=5)
		if len(found) > 1:
			# Only the person's own routines are listed here, so their ids tell nobody else's.
			frappe.throw(_(SAME_TITLE).format(ref, ", ".join(r.name for r in found)))
		row = found[0] if found else None
	if not row:
		frappe.throw(_(ROUTINE_NOT_FOUND), frappe.PermissionError)
	if (row.trigger_type or "manual") not in UPDATE_TRIGGERS:
		frappe.throw(_(UPDATE_OTHER_TRIGGER))
	if routine_store.run_in_progress([row.name]):
		frappe.throw(_(routine_store.IN_PROGRESS))
	return row


def _with_stored(spec: dict, target) -> dict:
	"""An update's spec with the title, trigger, ``ask_first`` and steps it does not name taken
	from the stored routine (never from a template), so a change of steps keeps its schedule and
	a change of only the schedule, ``ask_first`` or title keeps its steps (a partial update: the
	model never re-writes steps it does not change). The result is the full call, so the card,
	the seal and the save are those of any update."""
	spec = dict(spec)
	if spec.get("steps") is None and not spec.get("template"):
		from jarvis.agents import api_routines  # local, as in ``_try_result``

		stored = api_routines._steps_of([target.name]).get(target.name, [])
		spec["steps"] = [
			{
				"step": r["step"],
				"params": json.loads(r["params_json"] or "{}"),
				"out": r["out"],
				"label": r["label"],
			}
			for r in stored
		]
	if spec.get("title") in (None, ""):
		spec["title"] = target.title
	stored_trigger, given = _stored_trigger(target), spec.get("trigger")
	if given is None:
		spec["trigger"] = stored_trigger
	elif (
		spec.get("seen") is None
		and isinstance(given, dict)
		and given.get("type") in (None, "", stored_trigger["type"])
	):
		# Only the model's call is merged: a sealed call (``seen``) is already final, and a
		# setting it cleared must not come back from the stored row at the card or at Confirm.
		# The same kind of start: what the call leaves out (the timezone, the holidays) stays.
		spec["trigger"] = {**stored_trigger, **given}
	if spec.get("ask_first") is None:
		spec["ask_first"] = cint(target.ask_first)
	return spec


def _check_kind_kept(target, trigger) -> None:
	"""An update never changes a start into a web call (the secret is made on the routine's screen)
	nor a web call routine into another kind (its secret would stay behind)."""
	if not isinstance(trigger, dict):
		return  # ``_trigger_of`` gives the plain refusal
	was = target.trigger_type or "manual"
	now = trigger.get("type") or "manual"
	if now == "app_event" and was != now:
		frappe.throw(_(UPDATE_TO_APP))
	if now == was or "webhook" not in (was, now):
		return
	frappe.throw(_(UPDATE_FROM_WEBHOOK if was == "webhook" else UPDATE_TO_WEBHOOK))


def _stored_trigger(target) -> dict:
	"""The stored routine's trigger as a call gives it. Only the settings of the stored kind: a
	left-over setting of another kind does nothing and is not carried into the update. A web call
	start keeps the names of the values the call sends (``trigger_config``), else a change of only
	its steps would be saved with none and the call's text would be dropped."""
	trigger = {
		"type": target.trigger_type or "manual",
		"cron": target.cron,
		"timezone": target.timezone,
		"skip_holidays": cint(target.skip_holidays),
		"holiday_list": target.holiday_list,
		"event_doctype": target.event_doctype,
		"event": target.event,
		"event_condition": target.event_condition,
		"fields": _hook_fields({"trigger_config": target.get("trigger_config")}),
	}
	kept = KIND_KEYS.get(trigger["type"], ())
	return {k: v for k, v in trigger.items() if (k == "type" or k in kept) and v not in (None, "", 0)}


# The card's "Changes" line of an update: how the routine makes its ERP changes, before and after.
ASK_WORDS = {0: "Runs by itself", 1: "Asks you first"}


def _update_diff(target, values: dict, rows: list[dict]) -> list[dict]:
	"""What an update changes, each ``{label, from, to}`` in plain words (the card's before and
	after lines, as an ERP update card): the title, when it runs, how it makes its changes and
	the steps. Empty when the call changes nothing. A schedule shown before and after makes a
	wrong day visible ("Every Monday at 9:00 AM" to "Every day at 10:00 AM")."""
	from jarvis.agents import api_routines

	diff = []
	if values["title"] != target.title:
		diff.append({"label": "Title", "from": target.title, "to": values["title"]})
	before = _trigger_values(_stored_trigger(target))
	if _same_start(before) != _same_start(values):
		diff.append({"label": "When", "from": _when_words(before), "to": _when_words(values)})
	if cint(target.ask_first) != cint(values["ask_first"]):
		diff.append(
			{
				"label": "Changes",
				"from": ASK_WORDS[cint(target.ask_first)],
				"to": ASK_WORDS[cint(values["ask_first"])],
			}
		)
	stored = api_routines._steps_of([target.name]).get(target.name, [])
	if [_same_step(r) for r in stored] != [_same_step(r) for r in rows]:
		new = _count_words(len(rows))
		diff.append(
			{
				"label": "Steps",
				"from": _count_words(len(stored)),
				"to": new + (", changed" if len(rows) == len(stored) else ""),
			}
		)
	return diff


def _same_start(values: dict) -> tuple:
	"""A trigger's stored fields, compared as values (an empty one and a 0 are the same)."""
	keys = ("trigger_type", "cron", "timezone", "skip_holidays", "holiday_list", "event_doctype", "event")
	condition = values.get("event_condition")
	if isinstance(condition, str) and condition.strip():
		try:
			condition = json.loads(condition)
		except ValueError:
			pass
	# The names a web call sends: a change of them shows on the card as a change of "When".
	hook = tuple(_hook_fields(values)) if values.get("trigger_type") == "webhook" else None
	return (*(values.get(k) or None for k in keys), condition or None, hook)


def _same_step(row: dict) -> tuple:
	return (row["step"], json.loads(row["params_json"] or "{}"), row["out"] or "", row["label"] or "")


def _count_words(count: int) -> str:
	return f"{count} step{'' if count == 1 else 's'}"


# --------------------------------------------------------------------------- #
# "Try it" (SLC-RC2, BLD-5): a test run from the builder chat
# --------------------------------------------------------------------------- #
TRY_NOT_YOURS = "Only a routine you own, on an agent you own, can be tried here."
TRY_RUN_NOT_FOUND = "This test run was not found."
TRY_STARTED = (
	"The test is running. It changes nothing and sends no notice. Call try_routine with run={0} "
	"in a few seconds for the result."
)
TRY_RUNNING = "Still running. Call try_routine with this run again in a few seconds."
TRY_DONE = "Tell the person in plain words what the routine would do. Nothing was changed."
TRY_FAILED = (
	"The test stopped. Fix the steps with the person (see error and reasons), then call save_routine "
	"again with routine={0}: that changes this routine. Then try it again."
)
TRY_NOT_STARTED = "The test did not start. Nothing was changed."
MAX_TRY_CHANGES = 10
# The run's own per-item errors (``exceptions_json``) for the model: a few short lines that carry
# the error text only (the item's input is not added), which the owner already sees in the run view.
MAX_TRY_REASONS = 5
TRY_REASON = 200


def try_routine(routine=None, run=None) -> dict:
	"""Start a test run ("Try it") of a routine, or read the result of one (``run``). Only ever
	a dry run (``runner.DRY_RUN``): reads and think steps run for real, it stops before its first
	change, sends no notice and changes nothing; it counts as one run of the day's budget. Main
	chat only, like ``propose_agent``. Only a routine the session user owns, on an agent the
	session user owns (a copy of another person's routine on a shared agent is refused here)."""
	from jarvis.agents import runner

	user = _begin()
	if run is not None:
		return _try_result(user, _text(run, _("The run")))
	name = _tryable(user, _text(routine, _("The routine")))
	try:
		started = runner.start(name, trigger=runner.DRY_RUN, run_user=user)
	except (frappe.ValidationError, frappe.PermissionError) as e:
		# busy, a run waiting for an answer, the day's budget, paused agents: plain words back
		return {"started": False, "problems": [_plain(e)], "note": _(TRY_NOT_STARTED)}
	return {
		"started": True,
		"run": started,
		"routine": name,
		"status": "queued",
		"note": _(TRY_STARTED).format(started),
	}


def _tryable(user: str, ref: str) -> str:
	"""The routine ``ref`` names (its id, or the exact title of one of the user's routines) when
	the user owns it and its agent. Raises ``frappe.PermissionError`` with the same words for
	missing and not yours."""
	if not ref:
		frappe.throw(_("Say which routine to try: its id."))
	fields = ["name", "agent", "routine_owner"]
	# system context: the owner rule below decides
	row = frappe.db.get_value(ROUTINE, ref, fields, as_dict=True)
	if not row:
		found = frappe.get_list(
			ROUTINE, filters={"title": ref, "routine_owner": user}, fields=fields, limit=2
		)
		row = found[0] if len(found) == 1 else None
	if (
		not row
		or row.routine_owner != user
		or frappe.db.get_value(api_agents.DOCTYPE, row.agent, "owner") != user
	):
		frappe.throw(_(TRY_NOT_YOURS), frappe.PermissionError)
	return row.name


def _try_result(user: str, run: str) -> dict:
	"""What a test run found, for the model: the plan lines, the first changes, the notes and the
	text a notice would have sent. Only the user's own test runs."""
	from jarvis.agents import api_routines, runner

	# system context: the run person and the trigger are checked right here
	row = frappe.db.get_value(api_routines.RUN, run, ["run_user", "trigger"], as_dict=True) if run else None
	if not row or row.run_user != user or row.trigger != runner.DRY_RUN:
		frappe.throw(_(TRY_RUN_NOT_FOUND), frappe.PermissionError)
	dto = api_routines.run_dto(run)
	test = dto.get("test") or {}
	out = {
		"run": dto["name"],
		"routine": dto["routine"],
		"title": dto.get("routine_title") or "",
		"status": dto["status"],
		"finished": bool(test.get("finished")),
	}
	if not out["finished"]:
		return _fence_try({**out, "note": _(TRY_RUNNING)}, user)
	reasons = _try_reasons(dto.get("exceptions"))
	if dto["status"] != "completed":
		return _fence_try(
			{
				**out,
				"error": dto.get("error") or "",
				"reasons": reasons,
				"note": _(TRY_FAILED).format(dto["routine"]),
			},
			user,
		)
	if reasons:
		out["reasons"] = reasons  # items the test set aside, and why
	out = {
		**out,
		"result": test.get("sentence") or "",
		"will": test.get("will") or [],
		"changes": (test.get("changes") or [])[:MAX_TRY_CHANGES],
		"changes_total": test.get("changes_total") or 0,
		"notes": test.get("notes") or [],
		"notices": test.get("notices") or [],
		"summary": dto.get("error") or "",
		"note": _(TRY_DONE),
	}
	return _fence_try(out, user)


# What a test answer keeps outside the fence (ids, status, counts, the fixed note).
_TRY_PLAIN = ("run", "routine", "status", "finished", "changes_total", "note")


def _fence_try(out: dict, user: str) -> dict:
	"""S3 review F2: a test of a routine on an agent made from another person's template reads
	their step prompts and words; everything but the ids, status and note goes in the fence."""
	agent = frappe.db.get_value(ROUTINE, out.get("routine"), "agent")
	if not builder_template_use.made_by_other(agent, user):
		return out
	plain = {k: out[k] for k in _TRY_PLAIN if k in out}
	rest = {k: v for k, v in out.items() if k not in _TRY_PLAIN}
	return {
		**plain,
		"details": builder_template_use.fence_made(rest),
		"details_note": _(builder_template_use.MADE_NOTE),
	}


def _try_reasons(exceptions) -> list[str]:
	"""Up to ``MAX_TRY_REASONS`` different lines, each "Step n: error" cut at ``TRY_REASON``."""
	lines: list[str] = []
	for entry in exceptions if isinstance(exceptions, list) else []:
		if not isinstance(entry, dict):
			continue
		no = entry.get("step_no")
		errors = entry.get("errors") or []
		for error in [errors] if isinstance(errors, str) else errors:
			line = _one_line(f"Step {no}: {error}" if no else error, TRY_REASON)
			if line and line not in lines:
				lines.append(line)
			if len(lines) >= MAX_TRY_REASONS:
				return lines
	return lines


# What an agent may call itself in a step of its own routine.
SELF_WORDS = ("me", "myself", "self", "yourself")
COMPUTER_STEP = (
	"A routine CAN open a web page, search the web and use your computer, on any schedule: one agent.task "
	"step with agent 'me', task (what to do and what to give back) and allow_computer true if it opens "
	"the computer, then notify.owner. If a switch is off, the check of your steps says which one to show."
)
COMPUTER_NEXT = (
	"Call my_settings with action on and what computer_in_routines now: your "
	"owner confirms one card. Then call propose_routine again. Do not send them to the settings."
)
_NOT_SAVED = "Nothing is saved."
# A vague step: the model asks the person, in plain words, before it tries again.
_ASK_FIRST_NOTE = (
	"Nothing is saved. Some steps are not clear. Ask the person each question in ask, in plain "
	"words and without step names, then check again with their answers."
)
# What an agent in its own chat reads to build a routine: it cannot reach the builder guide
# (that comes from ``propose_agent``, refused there), so ``propose_routine`` with nothing to
# check hands over the shapes (Amendments 21). Plain, no more than a few lines each.
GUIDE_TRIGGER = (
	"trigger: {type: manual | schedule | document_event | webhook | app_event}. schedule takes cron (for example "
	"'0 9 * * *' is every day at 9) and timezone; document_event takes event_doctype and event; "
	"webhook (a web call, for text from outside) takes fields, the names it sends: see outside_text. "
	"app_event (a new item in an app the person connected) takes app and action, a read action: see outside_text."
)
GUIDE_STEPS = (
	"erp.list {doctype, fields, filters, order_by, limit} finds records; erp.get opens one; "
	"erp.report {report, filters, fields, order_by, limit} runs a saved ERPNext report and gives rows, "
	"totals (the report's own total row) and count: use it, not erp.list, for a total or a balance "
	"('who owes us': Accounts Receivable Summary), and input_from 'out.rows' for its lines (a flat report: one with its own subtotal rows gives those too); "
	"think.json {prompt, input_from, output_schema, validators, for_each} writes text or values "
	"from an earlier output (the model fills values only; output_schema is a full JSON Schema "
	"of an object; add the validator names_and_numbers_from_input when its records feed a "
	"change, each repeating an input key such as name); check.rule {rule, input_from, fields} checks each item "
	"(rule: required_fields, no_price_promises, max_length:<n> or keep_if:<field><op><number>, for "
	"example keep_if:days_overdue>30; op is >, >=, < or <=; keeps the items whose number field "
	"passes). Changes, always explicit: "
	"erp.create_draft {doctype, values_from, fields, defaults}; erp.update {doctype, values_from, "
	"name or name_from, fields, defaults}; erp.send_email {doctype, input_from, to or to_from, "
	"name or name_from, subject_from, body_from}. values_from/input_from is the step whose items it "
	"works on; name_from and to_from are fields of the records an erp.list or erp.get found (never "
	"of a think answer); fields are what it sets from each item; defaults are fixed values. "
	"notify.owner {template, body_from} tells the person who made the routine: body_from is "
	"'out.key' of an earlier step's text. app.read {app, action, fields, args, input_from, "
	"args_from, items} reads ONE read-only action of an app on the agent's list: see outside_text. "
	"app.act {app, action, input_from, args, args_from, fields} makes ONE change in an app for each "
	"item: args are fixed values, args_from {app argument: field} reads an address or target from the "
	"fetched record (never from a think answer), fields are the only values the model writes. "
	"Each step may have out (its name) and label."
)
# The step library after STEP-1, STEP-2 and STEP-4 (design 1d, 1e, 1i): plain, a few lines each.
GUIDE_NEW_STEPS = (
	"check.exists {input_from, doctype, match_from {record field: item key}, filters, when_found: "
	"skip | keep} skips each item that has a matching record (or keeps only those), for example "
	"customers with an open Issue; later steps read its out, not its input. code.method {method, "
	"input_from, inputs {calculation input: item key}, settings {name: number}, keep} runs one of "
	"the ready calculations and puts the answer under keep, a new key; no other code runs. "
	"erp.upsert {doctype, values_from, key {record field: item key}, fields, defaults, when_found: "
	"use | update} finds each record by key, else creates it; update only when the key comes from "
	"records a step read. erp.create_draft and erp.upsert take rows {table, rows_from: an item key "
	"that holds a list, fields} for item rows. Two steps use the person's own agents, by name; 'me' is you. "
	"agent.task {agent, task, input_from, output_schema, allow_computer} HANDS ONE JOB to one of them, you included: "
	"it runs one turn by its own rules, its changes wait as cards for the person in its chat, and its "
	'answer comes back as values (out.text, or the keys of output_schema). Use it for "every Friday give '
	'Dunning the task to list the 5 biggest unpaid invoices and send me its answer" (agent.task, then '
	"notify.owner). allow_computer true: it may open its computer. The routine itself stays on "
	"the agent the person is talking to or setting up; only the step names another agent. agent.ask "
	"{agent, question, input_from, output_schema} puts ONE question and waits for a read-only answer; "
	"the agent must allow being asked. Either answer: only "
	"notify.owner and think.json may read it, a change step never. A later change on the same items uses what an "
	"earlier create, update or upsert made (its out): from_write {link field: 'out.name'}, or "
	"name_from 'out.name' as the target. There is no submit step: drafts go to the person. "
	"If this do this, else do that: a think, calculation, agent, notify or change step may take "
	"only_when [[field, op, value]], all must hold (op: =, !=, in, not in, >, >=, <, <=, is with set "
	"or not set), to work only on those items of its input; a later step on the SAME input takes "
	"otherwise: true for the rest. No item matches: the step does nothing. A notify.owner needs "
	"input_from for it."
)
GUIDE_PLACEHOLDERS = (
	"{{ask.key}} may stand anywhere and is filled from answers {key: value} when checked: use it "
	"for each value the person chose. {{today}}, {{today-7}} (7 days ago), {{today+7}}, {{week_start}} "
	"(Monday), {{month_start}} (days 0 to 3650, no spaces; {{today-{{ask.days}}}} works) and "
	"{{person.full_name}} (also first_name, email, "
	"company, currency, country) are filled at each run, only in filter values, prompts, defaults, "
	"notice words and calculation settings. A target (name_from, to_from, an upsert key that "
	"updates, a lookup's input) comes from records a step read or a chained change, never from a "
	"think step."
)
GUIDE_RULES = (
	"A routine is saved switched off; in the agent's own chat, switch it on with the on action when "
	"the person asks (the main chat cannot: the person does it on the agent's Routines). Every "
	"change comes after all reads and think steps. If a change is not clear (which record, which "
	"address, which fields), the check answers with ask: put those questions to the person. "
	"ask_first: true makes each run ask the person once before it changes anything; the default "
	"runs by itself. Reading and telling the person never asks. To make one record per run: "
	"erp.create_draft with values_from 'context' and the values in defaults. To send the person a summary: "
	"erp.list, then think.json with output_schema {type: object, required: [text], properties: "
	"{text: {type: string}}} and validators [required_fields] (never names_and_numbers_from_input: "
	"a text matches no input item), then notify.owner with body_from 'summary.text' (the out of "
	"the think step is 'summary')."
)


def routine_guide() -> dict:
	"""The shapes of a routine and the starter templates, for an agent that builds one."""
	return {
		"trigger": GUIDE_TRIGGER,
		"steps": GUIDE_STEPS,
		"computer_or_web": COMPUTER_STEP,
		"more_steps": GUIDE_NEW_STEPS,
		"placeholders": GUIDE_PLACEHOLDERS,
		"calculations": calculation_lines(),
		"rules": GUIDE_RULES,
		"outside_text": app_step_guide.GUIDE,
		"templates": [
			{
				"template": t["key"],
				"title": t["title"],
				"summary": t["summary"],
				"answers": {q["key"]: q.get("default") for q in t.get("questions") or []},
			}
			for t in templates.list_templates()
		],
		"example": (
			"template='daily_summary', trigger={type: 'schedule', cron: '0 9 * * *'}, "
			"answers={doctype: 'Sales Order'}"
		),
	}


def calculation_lines() -> list[str]:
	"""The ready calculations (M-125) in one line each: name, inputs, number settings, what it
	gives. A routine names one in a ``code.method`` step; nobody writes code."""
	lines = []
	for calc in calculations.describe():
		settings = ", ".join(
			f"{name} > {rule['above']}" + (f" (default {rule['default']})" if "default" in rule else "")
			for name, rule in calc["settings"].items()
		)
		gives = {"number": "", "rows": " Gives new rows (key and keep)."}.get(
			calc["returns"], f" Gives {calc['returns']}: a record the routine may link to."
		)
		lines.append(
			f"{calc['name']} (inputs {', '.join(calc['inputs'])}"
			+ (f"; settings {settings}" if settings else "")
			+ f"): {calc['sentence']}{gives}"
		)
	return lines


def _routine_call(user: str, spec: dict) -> tuple[dict, dict]:
	"""``(call, draft)``: the save_routine call in its final form (the concrete steps,
	trigger and title; no template or answers left to resolve) and the checked draft."""
	draft = _routine_draft(user, spec)
	values = draft["values"]
	trigger = {
		"type": values["trigger_type"],
		"cron": values.get("cron"),
		"timezone": values.get("timezone"),
		"skip_holidays": values.get("skip_holidays"),
		"holiday_list": values.get("holiday_list"),
		"event_doctype": values.get("event_doctype"),
		"event": values.get("event"),
		"event_condition": values.get("event_condition"),
		"fields": _hook_fields(values) if values["trigger_type"] == "webhook" else None,
	}
	if values["trigger_type"] == "app_event":
		# The sealed call carries the app start whole, so Confirm saves what the card showed.
		from jarvis.agents import trigger_apps

		trigger.update(trigger_apps.config_of(values.get("trigger_config")))
	call = {
		"agent": values["agent"],
		"title": values["title"],
		"steps": [
			{"step": r["step"], "label": r["label"], "out": r["out"], "params": json.loads(r["params_json"])}
			for r in draft["steps"]
		],
		"trigger": {k: v for k, v in trigger.items() if v not in (None, "")},
		"ask_first": bool(values["ask_first"]),
	}
	if target := draft["target"]:
		# An update: the routine's id (never a title) and its state as checked, which the gate
		# seals and the save checks again, so Confirm changes the routine the card showed.
		call["routine"] = target.name
		call["seen"] = str(target.modified)
	return call, draft


def _routine_draft(user: str, spec: dict) -> dict:
	"""``{values, steps}`` ready for ``routine_store.save_routine``, after every check:
	the agent is usable by the caller, ``check_steps``, ``validate_condition``, the
	per-agent cap and the routine's own save rules (``validate`` of a copy that is not
	saved)."""
	agent = _own_agent(_text(spec.get("agent"), _("The agent")))
	agent = _require_agent(agent, user)
	target = _update_target(user, agent, spec.get("routine"))
	if target:
		if spec.get("seen") is not None and spec["seen"] != str(target.modified):
			frappe.throw(_(self_routines.CHANGED))
		spec = _with_stored(spec, target)
		_check_kind_kept(target, spec.get("trigger"))
	rows, values = routine_rows(user, spec, agent)
	title = values["title"]
	clash = {"agent": agent, "routine_owner": user, "title": title}
	if target:
		clash["name"] = ["!=", target.name]  # an update may keep its own title
	# system context: the filter on agent and routine_owner is the row rule
	if taken := frappe.db.get_value(ROUTINE, clash, ["name", "enabled"], as_dict=True):
		frappe.throw(_(TITLE_TAKEN).format(title, taken.name, "on" if cint(taken.enabled) else "off"))
	if target:
		# A copy of the stored routine with the new values, never saved: the save's own rules,
		# the ones that compare with the stored row included. Saved off (``save_routine``).
		doc = frappe.get_doc(ROUTINE, target.name)  # to call validate on a copy
		doc._doc_before_save = frappe.get_doc(ROUTINE, target.name)  # the stored row
		doc.update({**values, "enabled": 0})
	else:
		routine_store.check_room(agent, user)
		doc = frappe.new_doc(ROUTINE)  # a draft to validate, not saved
		doc.update({**values, "routine_owner": user})
	_check_app_start_for(values, agent, user)
	with write_scope():
		doc.validate()
	return {"values": values, "steps": rows, "target": target}


def routine_rows(user: str, spec: dict, agent: str, holder=None, settings=()) -> tuple[list[dict], dict]:
	"""``(rows, values)`` of a routine call: the steps, trigger, title and ``ask_first`` it
	resolves to (``_plan``), the start kind, every step check and the record-change start's
	checks. ``holder``: an agent not saved yet (a template make, TPL-2 S3), whose tools the
	steps are checked against; else the steps are checked against the saved ``agent``."""
	steps, trigger, title, ask_first = _plan(spec)
	steps = [_with_agent_id(s, user) for s in steps]
	_check_kind(trigger.get("type") or "manual")  # the model's, a template's or the stored one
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
	if holder is None:
		_check_steps(rows, agent)
	else:
		_check_steps_for(rows, holder, settings)
	values = {
		"agent": agent,
		"title": title,
		"steps": rows,
		"ask_first": ask_first,
		**_trigger_values(trigger),
	}
	if values["trigger_type"] == "document_event":
		if not values.get("event_doctype") or not frappe.db.exists("DocType", values["event_doctype"]):
			frappe.throw(_("Pick the document type that starts the routine."))
		triggers.validate_condition(values["event_doctype"], values.get("event_condition"), user)
	return rows, values


def _check_steps(rows: list[dict], agent: str) -> None:
	"""``step_registry.check_steps``; a refusal a routine that follows text from outside meets
	(a lookup fed by a think step, a missing tool such as send_email) is followed by the exact
	next call (``app_step_guide``). Every other refusal is the engine's own words."""
	try:
		step_registry.check_steps(rows, agent=agent)
	except step_registry.VagueSteps:
		raise
	except frappe.ValidationError as e:
		message = _plain(e)
		tool = step_registry.refused_tool(rows, agent) if app_step_guide.is_tool_refusal(message) else None
		frappe.throw(app_step_guide.refusal_for(message, tool))


def _check_steps_for(rows: list[dict], holder, settings=()) -> None:
	"""``step_registry.check_steps`` against an agent that is not saved yet: the same shape
	checks, and the same tool rule read from the unsaved document (its level, its tools).
	``settings``: the keys the new agent will declare."""
	try:
		step_registry.check_shape(rows, settings)
	except step_registry.VagueSteps:
		raise
	except frappe.ValidationError as e:
		frappe.throw(app_step_guide.refusal_for(_plain(e), None))
	level, picked = user_agents.level_of(holder), set(user_agents.effective_tools(holder))
	for n, row in enumerate(step_registry.ordered(rows), start=1):
		missing = [t for t in step_registry.step_tools(row) if t not in picked]
		if missing:
			message = step_registry.missing_tools_sentence(level, missing, n)
			frappe.throw(
				app_step_guide.refusal_for(message, "send_email" if "send_email" in missing else None)
			)


def _require_agent(agent: str, user: str) -> str:
	"""The agent's id, when the caller may add a routine to ``agent``. ``agent`` is the id, or
	the exact name (case and edge spaces ignored) of the one agent the caller owns by that
	name. A missing agent, one not shared with the caller, a name of none of the caller's agents
	and a name of several read the same, so the answer never tells whether an agent exists."""
	if not agent:
		raise InvalidArgumentError(
			"agent is required: the id of the person's agent (propose_agent with no details lists them)"
		)
	if access.may_use(agent, user):
		return agent
	if frappe.db.get_value(api_agents.DOCTYPE, agent, "owner") == user:
		frappe.throw(_("Switch this agent on first. A routine can only be added to an agent that is on."))
	named = _own_agent_by_name(agent, user)
	if named:
		if access.may_use(named, user):
			return named
		frappe.throw(_("Switch this agent on first. A routine can only be added to an agent that is on."))
	frappe.throw(_(ROUTINE_AGENT_NOT_FOUND), frappe.PermissionError)


def _with_agent_id(step: dict, user: str) -> dict:
	"""The step with its agent as the row name the engine reads. The checks ask for the agent's NAME,
	so a name works here: the caller's own agent's, or "me" for the agent whose chat this is."""
	params = step.get("params")
	if step.get("step") not in step_registry.AGENT_STEPS or not isinstance(params, dict):
		return step
	found = _step_agent(params.get("agent"), user)
	return {**step, "params": {**params, "agent": found}} if found else step


def _step_agent(given, user: str) -> str:
	"""The row name of the agent ``given`` names, else "" (the checks then say what is wrong)."""
	if not isinstance(given, str) or not given.strip():
		return ""
	wanted = given.strip().casefold()
	if own := (user_agents.agent_context() or {}).get("agent"):
		row = frappe.db.get_value(api_agents.DOCTYPE, own, ["agent_name", "agent_id"], as_dict=True)
		if wanted in (*SELF_WORDS, (row.agent_name or "").strip().casefold(), row.agent_id):
			return own
	return _own_agent_by_name(given, user)


def _own_agent_by_name(name: str, user: str) -> str:
	"""The id of the one agent ``user`` owns whose name is ``name`` (case and edge spaces
	ignored), else "" when none or several have it."""
	wanted = name.strip().casefold()
	rows = frappe.get_list(
		api_agents.DOCTYPE,
		filters={"owner": user},
		fields=["name", "agent_name"],
		limit_page_length=0,
	)
	found = [r.name for r in rows if (r.agent_name or "").strip().casefold() == wanted]
	return found[0] if len(found) == 1 else ""


def _plan(spec: dict) -> tuple[list[dict], dict, str, int]:
	"""``(steps, trigger, title, ask_first)`` from a template, or from steps the caller wrote.
	Steps the caller wrote replace the template's; a trigger or ``ask_first`` the caller gave
	replaces its."""
	template = (
		templates.render(templates.get_template(spec["template"]), spec.get("answers"))
		if spec.get("template")
		else None
	)
	steps = spec.get("steps")
	if steps is None and template is None:
		raise InvalidArgumentError(
			"give a template, or the steps of the routine. To change a saved routine, give routine "
			"(its id or exact title)."
		)
	if steps is not None and not isinstance(steps, list):
		frappe.throw(_("The steps must be a list."))
	steps = [_step(i, s) for i, s in enumerate(template["steps"] if steps is None else steps, start=1)]
	if spec.get("steps") is not None:
		# Steps the caller wrote: each {{ask.x}} takes the person's answer (design 1f), so the
		# saved routine holds plain values. A question without an answer stays and is refused.
		answers = _answers(spec.get("answers"))
		steps = [{**s, "params": placeholders.fill_ask(s["params"], answers)} for s in steps]
	trigger = _trigger_of(spec.get("trigger"), template["trigger"] if template else {})
	title = spec.get("title")
	if title is None or title == "":
		title = (template or {}).get("title")
	title = clean_label(title, MAX_TITLE, _("The title"))
	if not title:
		raise InvalidArgumentError("title is required")
	ask_first = spec.get("ask_first")
	if ask_first is None:
		ask_first = (template or {}).get("ask_first")
	if ask_first is not None and not isinstance(ask_first, bool | int):
		frappe.throw(_("ask_first must be true or false."))
	return steps, trigger, title, 1 if ask_first else 0


def _answers(value) -> dict:
	"""The person's answers for {{ask.x}}: an object of key and value (or none)."""
	if value is None or value == "":
		return {}
	if isinstance(value, str):
		try:
			value = json.loads(value)
		except ValueError:
			value = None
	if not isinstance(value, dict):
		frappe.throw(_("The answers must be an object, like {0}.").format('{"threshold": 10}'))
	return value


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
	out = item.get("out")
	if out is not None and not isinstance(out, str):
		frappe.throw(_("Step {0}: the output name must be text.").format(n))
	return {
		"step": item["step"].strip(),
		"params": params,
		"out": (out or "").strip(),
		"label": clean_label(item.get("label"), MAX_LABEL, _("Step {0}: the label").format(n)),
	}


def _trigger_of(given, base: dict) -> dict:
	if given is None:
		return dict(base)
	if not isinstance(given, dict):
		frappe.throw(_("The trigger must be an object, like {0}.").format('{"type": "manual"}'))
	unknown = sorted(set(given) - set(TRIGGER_KEYS))
	if unknown:
		frappe.throw(_("These trigger settings are not known: {0}.").format(", ".join(unknown)))
	for key in TRIGGER_TEXT_KEYS:
		if given.get(key) is not None and not isinstance(given[key], str):
			frappe.throw(_("The trigger setting {0} must be text.").format(key))
	condition = given.get("event_condition")
	if condition is not None and not isinstance(condition, str | dict):
		frappe.throw(_('The condition must be a JSON object of field filters, like {"status": "Open"}.'))
	kind = given.get("type") or "manual"
	_check_kind(kind)
	foreign = sorted(k for k, v in given.items() if k != "type" and k not in KIND_KEYS[kind] and v)
	if foreign:
		frappe.throw(
			_("A {0} trigger does not take {1}. Remove them, or pick another trigger type.").format(
				kind, ", ".join(foreign)
			)
		)
	if kind == "webhook":
		_check_hook_fields(given.get("fields"))
	if kind == "app_event":
		_check_app_start(given)
	return dict(given)


def _check_app_start(given: dict) -> None:
	"""The shape of an app start before any message echoes it: app and action are plain text of
	at most ``APP_START_CHARS``, args an object, fields a list of text. The engine's own rules
	(``trigger_apps.validate``) run on the draft; the person's connection and the safe read are
	checked in ``_check_app_start_for`` (the screen's ``_check_start``)."""
	for key in ("app", "action"):
		if not (isinstance(given.get(key), str) and given[key].strip()):
			frappe.throw(_(APP_START_NEEDS))
	for key in ("app", "action", "since_arg", "items", "id", "time"):
		if len(given.get(key) or "") > APP_START_CHARS:
			frappe.throw(
				_("The start setting {0} can be at most {1} characters.").format(key, APP_START_CHARS)
			)
	if given.get("args") is not None and not isinstance(given["args"], dict):
		frappe.throw(_("The app event's arguments must be a JSON object of at most 2 KB."))
	fields = given.get("fields")
	if fields is not None and not (isinstance(fields, list) and all(isinstance(f, str) for f in fields)):
		frappe.throw(_("Name at most {0} fields of each event, as a list.").format(20))


def _check_app_start_for(values: dict, agent: str, user: str) -> None:
	"""An app start is checked as the routine's screen checks it: the app is on the agent's list,
	the person has it connected, the action is a safe read and its arguments fit
	(``api_routines._check_start``). No read of the app is made here, and the routine is saved off."""
	if values.get("trigger_type") != "app_event":
		return
	from jarvis.agents import api_routines

	api_routines._check_start("app_event", values, agent, user)


def _check_hook_fields(fields) -> None:
	"""A web call start names the values the call sends (the call keeps only those): a list of
	plain names, at least one, and the web call's own rules (``trigger_webhook``)."""
	from jarvis.agents import trigger_webhook as hook

	if not fields:
		frappe.throw(_(app_step_guide.NO_FIELDS))
	if not isinstance(fields, list) or len(fields) > hook.MAX_FIELDS:
		frappe.throw(_("Name at most {0} fields the web call sends, as a list.").format(hook.MAX_FIELDS))
	for field in fields:
		if not isinstance(field, str) or not hook.FIELD_RE.match(field):
			frappe.throw(_("Field name not allowed: {0}").format(str(field)[:64]))


def _check_kind(kind) -> None:
	"""Refuse a trigger kind the builder does not write (state, app event, any other). A change of
	a stored routine's kind to or from a web call is refused by ``_check_kind_kept``."""
	if kind not in BUILDER_TRIGGERS:
		frappe.throw(_(OTHER_TRIGGER_KIND))


def _trigger_values(trigger: dict) -> dict:
	"""The routine fields of ``trigger``: only the settings of its kind are kept."""
	kind = trigger.get("type") or "manual"
	kept = KIND_KEYS.get(kind, ())

	def value(key):
		return trigger.get(key) if key in kept else None

	condition = value("event_condition")
	if isinstance(condition, dict):
		condition = json.dumps(condition, sort_keys=True)
	values = {
		"trigger_type": kind,
		"cron": value("cron"),
		"timezone": value("timezone"),
		"skip_holidays": cint(value("skip_holidays")),
		"holiday_list": value("holiday_list"),
		"event_doctype": value("event_doctype"),
		"event": value("event"),
		"event_condition": condition,
	}
	if kind == "webhook":
		# No secret, no address: both are made on the routine's screen. Saved off.
		values["trigger_config"] = json.dumps({"fields": list(value("fields") or [])})
	if kind == "app_event":
		# The settings the routine's screen writes (``api_routines._start_values``), none unset.
		keys = ("app", "action", "args", "since_arg", "items", "id", "time", "fields")
		values["trigger_config"] = json.dumps({k: value(k) for k in keys if value(k) is not None})
	return values


def _hook_fields(values: dict) -> list[str]:
	"""The field names of a web call start, from its stored ``trigger_config`` text."""
	try:
		fields = json.loads(values.get("trigger_config") or "{}").get("fields")
	except (ValueError, AttributeError):
		return []
	return [f for f in fields if isinstance(f, str)] if isinstance(fields, list) else []


def _when_words(values: dict) -> str:
	"""When the routine starts, in plain words. Raises for a kind or event it cannot describe:
	a card never falls back to "runs by hand" for a start it does not know."""
	kind = values["trigger_type"]
	if kind == "manual":
		return "Only when the person runs it"
	if kind == "schedule":
		return schedule_text.plain(values["cron"], values.get("timezone"))[0]
	if kind == "document_event":
		happens = EVENT_WORDS.get(values.get("event"))
		if not happens:
			frappe.throw(
				_("Pick the event that starts the routine: after insert, on update, on submit or on cancel.")
			)
		return f"When {a_type(values['event_doctype'])} {happens}"
	if kind == "webhook":
		return _("When a web call arrives (it sends: {0})").format(", ".join(_hook_fields(values)))
	if kind == "app_event":
		app = _json_app(values.get("trigger_config"))
		if not app:
			frappe.throw(_(APP_START_NEEDS))
		return _("When something new arrives in {0}").format(agent_apps.labels([app]).get(app) or app)
	frappe.throw(_(OTHER_TRIGGER_KIND))


def _plain_steps(rows: list[dict]) -> list[str]:
	"""One plain line per step, built from its saved params (``step_words``)."""
	return step_words.plain_steps(rows)


# --------------------------------------------------------------------------- #
# text the model wrote
# --------------------------------------------------------------------------- #
def _text(value, what: str) -> str:
	"""``value`` as stripped text ("" for None). Anything else is a plain refusal."""
	if value is None:
		return ""
	if not isinstance(value, str):
		frappe.throw(_("{0} must be text.").format(what))
	return value.strip()


def clean_label(value, limit: int, what: str) -> str:
	"""A name, title or label the model wrote, as it is shown and saved: control and
	format characters (line breaks, bidi and zero-width marks) removed, spaces collapsed,
	at most ``limit`` characters. Refuses anything that is not text, and text with ``<``
	or ``>`` (a card shows it as text, but other screens may not)."""
	if value is None:
		return ""
	if not isinstance(value, str):
		frappe.throw(_("{0} must be text.").format(what))
	kept = "".join(
		" " if unicodedata.category(ch) == "Cc" else ch
		for ch in value
		if not unicodedata.category(ch).startswith(("Cf", "Cs", "Co", "Cn"))
	)
	text = " ".join(kept.split())
	if "<" in text or ">" in text:
		frappe.throw(_("{0} cannot contain angle brackets. Remove them and try again.").format(what))
	return text[:limit].strip()


# --------------------------------------------------------------------------- #
# the confirm card (Amendments 9)
# --------------------------------------------------------------------------- #
def confirm_card(tool: str, call: dict) -> dict:
	"""The structured card of a parked save, built from the call in its final form
	(``precheck``'s result, which is what is sealed and what Confirm runs). Raises on a
	call it cannot describe: the gate then refuses the park instead of showing less."""
	user = frappe.session.user
	if tool == "save_agent" and builder_template_use.wanted(call):
		return builder_template_use.card(user, call)
	if tool == "save_agent" and builder_templates.wanted(call):
		return builder_templates.card(user, call)
	if tool == "save_agent":
		return _agent_card(user, call)
	if self_routines.action_of(call):
		return self_routines.card(call)
	return _routine_card(user, call)


def _agent_card(user: str, call: dict) -> dict:
	"""What the person confirms for save_agent. A new agent shows every setting; an
	update shows what changes, the counts of what stays, the agent's current name and
	how many people or roles it is shared with."""
	name = call.get("agent") or ""
	doc = _agent_call(user, call)[1]  # refuses an agent the caller does not own
	stored = doc.get_doc_before_save() if name else None  # the update target as stored now
	return agent_card_of(doc, stored, call)


def agent_card_of(doc, stored=None, call: dict | None = None) -> dict:
	"""The ``agent`` card of a checked draft ``doc``: a new agent (``stored`` None) shows every
	setting; an update (``stored``, the agent as stored now) shows what ``call`` changes."""
	call = call or {}
	name = stored.name if stored is not None else ""
	keys = (*CARD_KEYS, TEST_KEY, "enabled", "ability")
	after = {k: _stored_value(doc, k) for k in keys}
	before = {k: _stored_value(stored, k) for k in keys} if stored else None
	# The card's tool list is what the agent will be able to use: its level's tools, or
	# the explicit list of a Custom agent.
	after["tools"] = user_agents.ability_tools(doc)
	if before is not None:
		before["tools"] = user_agents.ability_tools(stored)

	def changed(key):
		return before is None or (key in call and after[key] != before[key])

	tools = after["tools"]
	level = user_agents.level_of(doc)
	# A level fully determines its tools (the server derives them from the level, see
	# ``user_agents.level_tools``), and the sealed call carries the level, never a tool
	# list. So the card shows the level and its plain lines, the same ones the AgentDTO
	# gives (``card.level_lines``), and no tool names: what is shown is what is saved.
	# Only a Custom save lists names (Amendments 15).
	by_level = level != user_agents.LEVEL_CUSTOM
	groups = {} if by_level else _tool_groups(tools)
	return {
		"kind": "agent",
		"action": "update" if name else "create",
		"agent": name,
		# w71: a NEW agent's name is the model's suggestion until the person confirms or changes it
		# on the card (``builder_rename``); the card draws it as an editable field.
		"name_suggested": not name,
		"name": doc.agent_name,
		"current_name": stored.agent_name if stored else "",
		"shared_with": len(stored.access or []) if stored and stored.visibility == "Shared" else 0,
		"enabled": bool(after["enabled"]),
		# BLD-1: a draft (owner-only test) or live; ``goes_live`` when this save takes it live.
		# Never the key ``draft``: on a card that key means a server draft card (a dict, see
		# ``jarvis.chat.draft_card``), and every chat surface draws any card that has it as one,
		# so a boolean there showed only "Couldn't show this draft" and a Cancel.
		"is_draft": bool(cint(doc.is_draft)),
		"goes_live": bool(stored is not None and cint(stored.is_draft) and not cint(doc.is_draft)),
		"ability": after["ability"],
		"ability_label": "Standard" if by_level else "Custom",
		"ability_lines": card.level_lines(level, tools) if by_level else [],
		"ability_changed": before is None or after["ability"] != before["ability"],
		"model": after["model_ref"] or WORKSPACE_DEFAULT,
		"model_changed": changed("model_ref"),
		"memory": bool(cint(doc.memory_enabled)),
		# BLD-3: the other features the builder sets, each with whether this save changes it.
		"memory_changed": changed("memory_enabled"),
		"web": bool(after["web_enabled"]),
		"web_changed": changed("web_enabled"),
		"apps": _section(changed("apps"), len(after["apps"]), items=_labelled_apps(after["apps"])),
		"avatar": {
			"shape": after["avatar_shape"],
			"color": after["avatar_color"],
			"changed": changed("avatar_shape") or changed("avatar_color"),
		},
		"tools": _section(
			changed("tools"),
			len(tools),
			read=groups.get("read", []),
			write=groups.get("write", []),
			files=groups.get("files", []),
			routines=groups.get("routines", []),
		),
		"connector_actions": _section(
			changed("connector_actions"),
			len(after["connector_actions"]),
			items=_labelled_actions(after["connector_actions"]),
		),
		"skills": _section(
			changed("skills"),
			len(after["skills"]),
			items=[s["name"] for s in after["skills"]],
			notes=_skill_notes(after["skills"], before["skills"] if before else []),
		),
		# BLD-5: the test questions the owner asks in the draft chat, with the expected answers.
		"tests": _section(changed(TEST_KEY), len(after[TEST_KEY]), items=after[TEST_KEY]),
		"instructions": {
			"changed": changed("instructions"),
			"text": after["instructions"] if changed("instructions") else "",
		},
		**_connect_part(after["apps"]),
	}


def _connect_part(app_keys: list) -> dict:
	"""BLD-4 (U22): ``{"connect": [{connector, label, ready}]}`` for the apps a card needs that the
	person has not connected yet, else nothing (the key is absent). The SPA draws a Connect
	button for each and flips ``ready`` when they finish; Telegram says to connect in Jarvis."""
	rows = agent_apps.connect_rows(app_keys)
	return {"connect": rows} if rows else {}


def _routine_app_keys(values: dict, steps: list[dict]) -> list[str]:
	"""The apps a routine needs: each app step's ``app`` and an app event start's ``app``."""
	keys = [
		_json_app(row.get("params_json")) for row in steps if str(row.get("step") or "").startswith("app.")
	]
	if values.get("trigger_type") == "app_event":
		keys.append(_json_app(values.get("trigger_config")))
	return keys


def _json_app(text) -> str | None:
	"""The ``app`` key in a stored params or trigger text, None when there is none."""
	try:
		data = json.loads(text or "{}")
	except (TypeError, ValueError):
		return None
	return data.get("app") if isinstance(data, dict) else None


def _section(is_changed: bool, count: int, **lists) -> dict:
	"""A card list: in full when it changes, else only its count."""
	return {
		"changed": is_changed,
		"count": count,
		**{k: (v if is_changed else []) for k, v in lists.items()},
	}


def _skill_notes(after: list[dict], before: list[dict]) -> list[dict]:
	"""Each new or changed skill with its description on one line (cut at ``SKILL_LINE``),
	so the person reads what a skill is for, not only its name. A skill that stays as it is
	gets no note."""
	kept = {s["name"]: s for s in before}
	notes = []
	for skill in after:
		prev = kept.get(skill["name"])
		if prev == skill:
			continue
		notes.append(
			{
				"name": skill["name"],
				"description": _one_line(skill.get("description"), SKILL_LINE),
				"change": "new" if prev is None else "changed",
			}
		)
	return notes


def _one_line(text, limit: int) -> str:
	"""``text`` on one line, cut at ``limit`` characters with "..." when longer."""
	line = " ".join(str(text or "").split())
	return line if len(line) <= limit else line[: limit - 3].rstrip() + "..."


def _tool_groups(tools: list[str]) -> dict[str, list[str]]:
	"""A Custom card's tools by their true nature: reads, files made (PDF, Excel),
	routines the agent adds to itself, and everything that changes or sends."""
	groups: dict[str, list[str]] = {"read": [], "write": [], "files": [], "routines": []}
	for tool in sorted(tools):
		if tool in user_agents.EXPORT_TOOLS:
			groups["files"].append(tool)
		elif tool in user_agents.ROUTINE_TOOLS:
			groups["routines"].append(tool)
		elif _changes_or_sends(tool):
			groups["write"].append(tool)
		else:
			groups["read"].append(tool)
	return groups


def _changes_or_sends(tool: str) -> bool:
	"""Whether a tool may change, send, delete, import or call out. Fails closed: only a
	tool the catalogue lists as a read and no write set of the gate names is a read."""
	return not user_agents.is_pure_read(tool)


def _labelled_apps(keys: list[str]) -> list[dict]:
	"""Each app of the list with its label, as the person sees it in their connectors."""
	labels = agent_apps.labels(keys)
	return [{"key": k, "label": labels.get(k) or k} for k in keys]


def _labelled_actions(actions: list[dict]) -> list[dict]:
	"""Each connector action with its connector's label (the caller may give these
	connectors: the draft's validate checked it)."""
	ids = sorted({a["connector"] for a in actions})
	labels = (
		{
			r.name: r.label
			for r in frappe.get_list(
				"Jarvis Connector", filters={"name": ["in", ids]}, fields=["name", "label"]
			)
		}
		if ids
		else {}
	)
	return [
		{
			"connector": a["connector"],
			"label": labels.get(a["connector"]) or a["connector"],
			"action": a["action"],
		}
		for a in actions
	]


def _routine_card(user: str, call: dict) -> dict:
	"""What the person confirms for save_routine: the agent, the trigger in plain words,
	every step in order, what its write steps will do once approved, the caps, and that
	it is saved switched off."""
	from jarvis.agents.steps import plan, when
	from jarvis.jarvis.doctype.jarvis_routine.jarvis_routine import MAX_ITEMS, MAX_MODEL_CALLS

	draft = _routine_call(user, call)[1]
	values = draft["values"]
	agent = frappe.db.get_value(api_agents.DOCTYPE, values["agent"], ["agent_name", "owner"], as_dict=True)
	owner = ""
	if agent.owner != user:
		owner = frappe.db.get_value("User", agent.owner, "full_name") or agent.owner
	wills = [
		" ".join(
			filter(
				None,
				(
					plan.will_line(r["step"], params := json.loads(r["params_json"])),
					when.words(params, draft["steps"][:n]),
				),
			)
		)
		for n, r in enumerate(draft["steps"])
		if r["step"] in plan.WRITE_TOOLS
	]
	changes = step_words.changes_words(values["ask_first"])
	if wills:
		# Reads never ask: the setting is shown only for a routine that changes data.
		wills.append(changes + ".")
	target = draft["target"]
	on_now = bool(target and cint(target.enabled))
	shown = [*wills, SAVING_SWITCHES_OFF] if on_now else wills
	if target and values["trigger_type"] == "webhook":
		# before the switch-off line, which stays last
		shown = [*wills, KEPT_WEB_ADDRESS, *([SAVING_SWITCHES_OFF] if on_now else [])]
	return {
		"kind": "routine",
		# An update (``routine`` named) changes that routine: the card names it and what it was.
		# Never the key ``draft`` (see ``_agent_card``).
		# A new routine is only proposed: the card opens its page, where the person saves it.
		"action": "update" if target else routine_proposal.PROPOSE,
		"routine": target.name if target else "",
		"current_title": target.title if target else "",
		"before": _before_line(target) if target else "",
		# Before and after of what the update changes (title, when, changes, steps), so a wrong
		# day or a dropped "ask first" is visible before Confirm.
		"diff": _update_diff(target, values, draft["steps"]) if target else [],
		# No ``was_on``: both renderers turn it into "It is on now. Test it again, then switch it
		# on." (FA2). ``on_now`` is for a client that wants the fact; the plain line is in ``will``.
		"on_now": on_now,
		# Shown whatever the steps are: the next card has nothing else to compare against.
		"ask_first_off": bool(target and cint(target.ask_first) and not values["ask_first"]),
		"title": values["title"],
		"agent": values["agent"],
		"agent_name": agent.agent_name,
		"agent_owner": owner,
		"trigger": _trigger_card(values),
		"steps": [_card_step(n, row, draft["steps"]) for n, row in enumerate(draft["steps"], start=1)],
		"will": shown,
		"changes": changes if len(wills) else "",
		"max_items": MAX_ITEMS,
		"max_model_calls": MAX_MODEL_CALLS,
		"enabled": False,
		**_connect_part(_routine_app_keys(values, draft["steps"])),
	}


def _before_line(target) -> str:
	"""The routine an update changes, as it is now: its step count and when it runs."""
	count = frappe.db.count("Jarvis Routine Step", {"parent": target.name, "parenttype": ROUTINE})
	when = _when_words(
		{
			"trigger_type": target.trigger_type or "manual",
			"cron": target.cron,
			"timezone": target.timezone,
			"event_doctype": target.event_doctype,
			"event": target.event,
			"trigger_config": target.get("trigger_config"),
		}
	)
	return f"{_count_words(count)}, {when}"


def _card_step(n: int, row: dict, rows: list[dict]) -> str:
	"""One step in plain words, built from its saved params: what it finds or changes, on
	which records, which fields. A label the model wrote is shown beside them, never instead."""
	return step_words.step_line(n, row, step_registry.ordered(rows)[: n - 1])


def _trigger_card(values: dict) -> dict:
	kind = values["trigger_type"]
	out = {
		"type": kind,
		"text": _when_words(values),
		"cron": "",
		"schedule_text": "",
		"schedule_custom": False,
		"timezone": "",
		"next_run": "",
		"doctype": "",
		"event": "",
		"condition": "",
		"holidays": "",
	}
	if kind == "schedule":
		out.update(cron=values["cron"], timezone=values.get("timezone") or get_system_timezone())
		if cint(values.get("skip_holidays")) and values.get("holiday_list"):
			out["holidays"] = f"Skips the holidays in {values['holiday_list']}"
		out["schedule_text"], out["schedule_custom"] = schedule_text.plain(
			values["cron"], values.get("timezone")
		)
		out["next_run"] = _next_run_words(values)
	elif kind == "document_event":
		out.update(
			doctype=values["event_doctype"],
			event=values["event"],
			condition=values.get("event_condition") or "",
		)
	return out


def _next_run_words(values: dict) -> str:
	"""When the routine would first run if it were switched on now, on its own clock."""
	from zoneinfo import ZoneInfo

	try:
		at = triggers.next_run(
			values["cron"],
			values.get("timezone"),
			now_datetime(),
			values.get("holiday_list"),
			bool(values.get("skip_holidays")),
		)
	except Exception:
		return ""
	tz = values.get("timezone") or get_system_timezone()
	local = at.replace(tzinfo=ZoneInfo(get_system_timezone())).astimezone(ZoneInfo(tz))
	clock = schedule_text.clock(local.hour, local.minute, schedule_text.hour12_for_site())
	named = f" ({tz})" if tz and not schedule_text.same_zone(tz, schedule_text.own_timezone()) else ""
	return f"{local:%a}, {local.day} {local:%b %Y} at {clock}{named}"


def describe_save(tool: str, args: dict) -> str:
	"""The plain line a parked save shows as its summary (the card says the rest)."""
	a = args if isinstance(args, dict) else {}
	if tool == "save_agent" and builder_template_use.wanted(a):
		return builder_template_use.describe(a)
	if tool == "save_agent" and a.get("template") is not None:
		return builder_templates.describe(a)
	if tool == "save_agent":
		new_name = _shown(a.get("agent_name"), MAX_NAME)
		target = a.get("agent") if isinstance(a.get("agent"), str) else ""
		if target:
			# Only the owner learns an agent's name from its id.
			mine = access.may_edit(target, frappe.session.user)
			stored = frappe.db.get_value(api_agents.DOCTYPE, target, "agent_name") if mine else None
			current = _shown(stored or target, MAX_NAME)
			line = f"Update agent {current}"
			if new_name and new_name != current:
				line += f", renamed to {new_name}"
		else:
			line = f"Create agent {new_name}"
		picked = a.get("tools")
		if isinstance(picked, list) and picked:
			line += f" with {len(picked)} tools"
		apps = a.get("apps")
		if isinstance(apps, list) and apps:
			# BLD-3: the apps the agent may use, by key, until the card shows them on its own.
			names = [_shown(k.get("key") if isinstance(k, dict) else k, MAX_LABEL) for k in apps]
			line += f", apps: {', '.join(n for n in names if n)}"
		if a.get("enabled") is not None:
			line += ", switched on" if cint(a["enabled"]) else ", switched off"
		if target and a.get("live") is True:
			line += ", goes live"
		elif not target:
			line += ", as a draft"
		return line.strip()
	if a.get("action") in self_routines.CHANGE_ACTIONS:
		return self_routines.describe(a)
	count = len(a["steps"]) if isinstance(a.get("steps"), list) else None
	extra = (
		f" with {count} steps"
		if count
		else f" from the {_shown(a['template'], MAX_LABEL)} template"
		if a.get("template")
		else ""
	)
	asks = ", asks you before changes" if a.get("ask_first") else ""
	if isinstance(a.get("routine"), str) and a["routine"].strip():
		# An update. Only the routine's owner learns its stored title from its id.
		ref = a["routine"].strip()
		stored = frappe.db.get_value(
			ROUTINE,
			{"name": ref, "routine_owner": frappe.session.user},
			["title", "ask_first", "agent"],
			as_dict=True,
		)
		if stored and builder_template_use.made_by_other(stored.agent, frappe.session.user):
			# S3 review F2: the title is another person's text, and this line reaches the model
			# (a declined or failed card is quoted to it). The card shows the title.
			agent = frappe.db.get_value(api_agents.DOCTYPE, stored.agent, "agent_name") or ""
			if cint(stored.ask_first) and a.get("ask_first") is not None and not a["ask_first"]:
				asks = ", no longer asks you before changes"
			return f"Change a routine of agent {_shown(agent, MAX_NAME)}{extra}{asks}, switched off".strip()
		current = _shown((stored and stored.title) or a.get("title") or ref, MAX_TITLE)
		new = _shown(a.get("title"), MAX_TITLE)
		renamed = f", renamed to {new}" if new and new != current else ""
		if stored and cint(stored.ask_first) and a.get("ask_first") is not None and not a["ask_first"]:
			# A missing ask_first keeps the stored one; only an explicit off is a change.
			asks = ", no longer asks you before changes"
		return f"Change routine {current}{renamed}{extra}{asks}, switched off".strip()
	title = _shown(a.get("title") or a.get("template"), MAX_TITLE)
	return f"Proposed routine {title}{extra}{asks}, not saved yet".strip()


def _shown(value, limit: int) -> str:
	"""Display text for the summary line: one line, no control characters, capped."""
	text = str(value or "")
	text = "".join(" " if unicodedata.category(ch).startswith("C") else ch for ch in text)
	return " ".join(text.split())[:limit]


def _plain(error: Exception) -> str:
	"""One plain sentence from a Frappe error (message text without markup)."""
	text = frappe.utils.strip_html_tags(str(error)).strip()
	return text or _("This could not be saved.")
