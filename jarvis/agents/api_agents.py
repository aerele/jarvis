"""Agents API: the agent card, sharing, model, connector actions and skills.

Frozen contract (docs/agents-framework-contract.md, with Amendments 1 and 4). Every
endpoint returns ``{"ok": True, "data": ...}`` or throws. Every write needs the OWNER
(``access.may_edit``); every read needs the caller to own the agent or be allowed to use
it (``access.may_use``). Nothing here runs from inside a tool call.
"""

import json

import frappe
from frappe import _
from frappe.utils import cint

from jarvis.agents import access, agent_names, card, guided_test, own_skills, routine_store, teamwork
from jarvis.chat import user_agents
from jarvis.permissions import JARVIS_ACCESS_ROLES, refuse_in_tool_dispatch, require_jarvis_user

DOCTYPE = user_agents.DOCTYPE
# The model a NEW agent gets from ``create_agent`` when the workspace offers it (the owner's
# choice, Amendments 21); an agent made without it uses the workspace default.
DEFAULT_NEW_MODEL = "anthropic/claude-sonnet-5"
DEFAULT_BRIEF = "You are {name}. Help the person who uses you with their work in Jarvis."
# The brief ``create_agent`` writes when the person describes the agent's job. The job
# text is theirs; the rules around it are fixed.
JOB_BRIEF = (
	"You are {name}. Help the person who uses you with their work in Jarvis.\n\n"
	"Your job, in the words of the person who made you:\n{job}\n\n"
	"Answer only from data you read. Never guess names, numbers or dates."
)
MAX_JOB = 2000
# The connector catalogue: the Settings pane, opened by its deep link (router relative,
# like ``spa_route``).
CATALOGUE_ROUTE = "/?settings=connectors"
# What the model is told when the person must connect an app: a block the chat draws as a
# Connect card (frontend ``lib/chatConnect.js``). It never gets an address or a settings path.
CONNECT_HOW = (
	"To ask the person to connect an app, end your reply with a jarvis-connect block, for example:\n"
	'```jarvis-connect\n{"app": "gmail"}\n```\n'
	"(the app key). On Telegram, say they can connect it in their Jarvis chat. Never write a link, "
	"a web address or a settings path."
)
# What ``update_agent`` accepts (Amendments 1). Anything else is refused.
UPDATE_KEYS = frozenset(
	{
		"agent_name",
		"instructions",
		# TPL-1: the owner's company notes (facts and preferences), at most
		# ``agent_persona.COMPANY_NOTES_CAP`` characters (checked here and on save).
		"company_notes",
		"enabled",
		"avatar_shape",
		"avatar_color",
		"model_ref",
		"thinking_level",
		"tools",
		"ability",
		"connector_actions",
		"skills",
		"tests",
		"memory_enabled",
		"routines_enabled",
		"apps",
		"apps_enabled",
		"files_enabled",
		"web_enabled",
		"email_enabled",
		"money_cap",
		# Teamwork (base design 6a): who this agent may ask, and whether others may ask it.
		"teammates_mode",
		"teammates_json",
		"can_be_asked",
		"telegram_enabled",
		"telegram_bot_token",
		"telegram_groups",
		"computer",
		"computer_ask_first",
		"computer_in_routines",
		"computer_sites",
		"computer_sites_mode",
	}
)
# Keys frappe adds to a request that are not fields of the agent.
_TRANSPORT_KEYS = frozenset({"cmd"})
_NEVER_TARGETS = ("Guest", "All", "Administrator")
_MAX_TARGETS = 50
_MIN_SEARCH = 2
_SEARCHES_PER_MINUTE = 30
_SEARCH_KEY = "jarvis:agent_share_search:{user}:{minute}"


def _may_build_agents(user: str) -> bool:
	"""A person who owns an agent, or may still create one (the same people the card
	pick lists are for)."""
	if frappe.db.exists(DOCTYPE, {"owner": user}):
		return True
	return bool(frappe.has_permission(DOCTYPE, "create", user=user)) and (
		frappe.db.count(DOCTYPE, {"owner": user}) < user_agents.MAX_PER_OWNER
	)


def _rate_limit(user: str) -> None:
	"""At most ``_SEARCHES_PER_MINUTE`` share searches per person per minute."""
	import time

	key = _SEARCH_KEY.format(user=user, minute=int(time.time() // 60))
	try:
		count = cint(frappe.cache.get_value(key, expires=True)) + 1
		frappe.cache.set_value(key, count, expires_in_sec=120)
	except Exception:
		return  # Redis trouble must not lock people out of sharing
	if count > _SEARCHES_PER_MINUTE:
		frappe.throw(_("Too many searches. Wait a minute and try again."), frappe.TooManyRequestsError)


def _ok(data) -> dict:
	return {"ok": True, "data": data}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def list_agents() -> dict:
	"""``data``: [AgentDTO], the agents the caller owns or may use (newest last). An empty
	list while the feature is off."""
	if not user_agents.is_enabled():
		return _ok([])
	user = frappe.session.user
	rows = frappe.get_list(DOCTYPE, filters={"owner": user}, fields=["*"], order_by="creation asc")
	# Each candidate already names the caller or one of their roles and is enabled and
	# Shared (the query), so the person is judged once, not once per candidate.
	if access.person_ok(user):
		rows += _shared_candidates(user)
	return _ok(card.agent_dtos(rows, user))


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def get_agent(name: str) -> dict:
	"""``data``: AgentDTO. The owner, or a person the agent is shared with."""
	user_agents.require_enabled()
	return _ok(card.agent_dto(_readable(name), frappe.session.user))


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def list_teammates(name: str) -> dict:
	"""``data``: {agents: [{agent, name, good_at}]}, the agents this one may ask for the caller
	(the chat's @ menu). The owner, or a person the agent is shared with."""
	user_agents.require_enabled()
	return _ok({"agents": teamwork.directory(_readable(name), frappe.session.user)})


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def create_agent(
	agent_name: str,
	avatar_shape: str | None = None,
	avatar_color: str | None = None,
	job: str | None = "",
	ability: str | None = None,
	enabled: int | str | bool | None = 1,
	computer: int | str | bool | None = None,
	model_ref: str | None = None,
) -> dict:
	"""``data``: AgentDTO of the new agent, complete without the main chat (Amendments 13).
	Private. ``ability`` is accepted and ignored (one level since Amendments 21). ``job`` is the person's own words for
	what the agent does (at most 2000 characters); the brief is a fixed template around
	it, or the default brief when it is empty. ``enabled`` (default on) switches it on at
	once, subject to the usual checks and caps. ``computer`` (Round 2, "no setup needed"):
	left out, the agent gets the computer when the site offers it and its tools leave room
	(``user_agents.computer_fits``), else none; 0 switches it off; 1 asks for it and is
	refused in plain words when it cannot have one."""
	refuse_in_tool_dispatch()
	user_agents.require_enabled()
	name = (agent_name or "").strip()
	agent_names.require_free(name, frappe.session.user)  # w74: the controller checks again under the lock
	fields = {
		"enabled": cint(enabled),
		"instructions": compose_brief(name, job),
	}
	# Amendments 21 (E): a new agent runs on Sonnet 5 when the workspace offers it, unless the
	# caller names a model (the controller checks that one against the pool).
	if model_ref:
		fields["model_ref"] = model_ref
	elif any(m["ref"] == DEFAULT_NEW_MODEL for m in card.models_offered()):
		fields["model_ref"] = DEFAULT_NEW_MODEL
	if computer is not None and computer != "":
		fields["computer"] = cint(computer)
	doc = create_card(agent_name, avatar_shape, avatar_color, fields=fields, computer_by_default=True)
	return _ok(_dto(doc.name))


def compose_brief(name: str, job) -> str:
	"""The brief for a new agent: ``DEFAULT_BRIEF`` when ``job`` is empty, else
	``JOB_BRIEF`` around the job text, cleaned like a label (control and format
	characters removed, spaces collapsed, no ``<`` or ``>``)."""
	from jarvis.agents.builder import clean_label  # lazy: builder imports this module

	if job is not None and not isinstance(job, str):
		frappe.throw(_("The job must be text."))
	if len((job or "").strip()) > MAX_JOB:
		frappe.throw(_("The job can be at most {0} characters. Shorten it and try again.").format(MAX_JOB))
	text = clean_label(job or "", MAX_JOB, _("The job"))
	return JOB_BRIEF.format(name=name, job=text) if text else DEFAULT_BRIEF.format(name=name)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def update_agent(name: str, **fields) -> dict:
	"""Owner only. ``data``: AgentDTO after the change. Accepts only ``UPDATE_KEYS``."""
	refuse_in_tool_dispatch()
	user_agents.require_enabled()
	update_card(name, fields)
	return _ok(_dto(name))


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def go_live(name: str) -> dict:
	"""Owner only (BLD-1): take a draft agent live. It can then be shared, connected to
	Telegram and have its routines switched on; its routines stay off. ``data``: AgentDTO."""
	refuse_in_tool_dispatch()
	user_agents.require_enabled()
	take_live(name)
	return _ok(_dto(name))


def take_live(name: str):
	"""Owner only: the draft agent ``name`` goes live (no change when it already is).
	Returns the document."""
	doc = _owned_doc(name)
	if cint(doc.is_draft):
		from jarvis.agents.creation import create

		create.take_live_check(doc)  # M-159: Try must pass before Go live
		doc.is_draft = 0
		doc.save()
		create.switch_on_routines(doc)  # M-164: the routines left ON in practice start now
	return doc


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def mark_test(name: str, index: int | str, verdict: str) -> dict:
	"""Owner only (BLD-5): mark the answer to test question ``index`` (from 0) "right" or
	"wrong" ("" clears the mark). ``data``: AgentDTO."""
	refuse_in_tool_dispatch()
	user_agents.require_enabled()
	doc = _owned_doc(name)
	doc.test_questions = guided_test.mark(doc.test_questions, index, verdict)
	doc.save()
	return _ok(_dto(name))


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def mark_chat_answer(name: str, question: str, verdict: str) -> dict:
	"""Owner only: mark the answer to ``question`` "right" or "wrong" while trying the agent in
	its chat. A question that is not a test question yet is added as one (within the cap of 5).
	``data``: AgentDTO."""
	refuse_in_tool_dispatch()
	user_agents.require_enabled()
	doc = _owned_doc(name)
	doc.test_questions = guided_test.mark_question(doc.test_questions, question, verdict)
	doc.save()
	return _ok(_dto(name))


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def correct_chat_answer(name: str, question: str, correction: str) -> dict:
	"""Owner only, while trying a draft: the answer to ``question`` was wrong, and
	``correction`` says what the agent should do instead. The line is added as a rule to
	this agent's own instructions (never to the template it was made from), and the wrong
	mark is cleared so the next answer is judged again. ``data``: AgentDTO."""
	refuse_in_tool_dispatch()
	user_agents.require_enabled()
	doc = _owned_doc(name)
	if not cint(doc.is_draft):
		frappe.throw(_("This agent is live. Change its rules in the agent settings."))
	doc.instructions = guided_test.with_correction(doc.instructions, question, correction)
	doc.test_questions = guided_test.unmark_question(doc.test_questions, question)
	doc.save()
	return _ok(_dto(name))


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def delete_agent(name: str) -> dict:
	"""Owner only. ``data``: ``{"name": name}``."""
	refuse_in_tool_dispatch()
	user_agents.require_enabled()
	doc = _owned_doc(name)
	_clear_own_routines(name, frappe.session.user)
	doc.delete()
	return _ok({"name": name})


def _clear_own_routines(agent: str, user: str) -> None:
	"""Delete the routines of the agent (with their runs) before the agent goes: the
	caller's own, and those of people who can no longer use the agent (unshared, disabled
	or deleted). Refuse, changing nothing, while a person who still has access has a
	routine on it or a run is in progress."""
	# system context: other people's routines on the caller's own agent. Those of people
	# who lost access go with the agent; they could never delete it themselves.
	others = frappe.get_all(
		"Jarvis Routine",
		filters={"agent": agent, "routine_owner": ["!=", user]},
		fields=["name", "routine_owner"],
	)
	agent_row = frappe.db.get_value(DOCTYPE, agent, ["name", "owner", "enabled", "visibility"], as_dict=True)
	reach: dict[str, bool] = {}
	for row in others:
		if row.routine_owner not in reach:
			reach[row.routine_owner] = access.reaches(agent_row, row.routine_owner)
	if any(reach.values()):
		frappe.throw(_("Other people still have routines on this agent. Unshare it first."))
	mine = frappe.get_list("Jarvis Routine", filters={"agent": agent, "routine_owner": user}, pluck="name")
	if routine_store.run_in_progress(mine + [r.name for r in others], working_only=True):
		frappe.throw(_(routine_store.IN_PROGRESS))
	for routine in mine:
		routine_store.delete_routine(routine, owner=user)
	for row in others:
		routine_store.delete_routine(row.name, owner=row.routine_owner)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def set_access(name: str, visibility: str, access: list | str | None = None) -> dict:
	"""Owner only. ``access``: [{type: "User" | "Role", principal}]. ``data``: AgentDTO.
	Sharing is refused while the agent has a shell or a browser."""
	refuse_in_tool_dispatch()
	user_agents.require_enabled()
	doc = _owned_doc(name)
	if visibility not in ("Private", "Shared"):
		frappe.throw(_("Choose Private or Shared."))
	doc.visibility = visibility
	doc.set("access", [_access_row(item) for item in _as_list(access, "access")])
	doc.save()
	return _ok(_dto(name))


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def list_models() -> dict:
	"""``data``: [{ref: "provider/model", label, is_default}], the models this workspace's
	pool offers, the default first. Empty when the pool cannot be read."""
	user_agents.require_enabled()
	if not _may_build_agents(frappe.session.user):
		frappe.throw(_("Create an agent first, then choose its model."), frappe.PermissionError)
	return _ok(card.models_offered())


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def list_connector_actions_for_pick() -> dict:
	"""``data``: [{connector, connector_label, action, action_label}] the caller may give."""
	user_agents.require_enabled()
	return _ok(card.action_options())


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def list_my_apps() -> dict:
	"""``data``: ``{apps: [{connector, key, label, connected: true}], catalogue_route}``.
	The caller's connected apps (``agent_apps.connected_apps``): the connectors a call would
	resolve for them that are ready now. An agent uses only the ones on its own list
	(``AgentDTO.apps``, by ``key``). ``catalogue_route`` opens the connector catalogue to
	connect more."""
	from jarvis.agents import agent_apps

	user_agents.require_enabled()
	apps = [{**app, "connected": True} for app in agent_apps.connected_apps()]
	return _ok({"apps": apps, "catalogue_route": CATALOGUE_ROUTE})


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def connect_card(app: str) -> dict:
	"""``data``: ``{app, label, connector, connected}`` for the chat's Connect card
	(```jarvis-connect```). ``connector`` is the row the caller signs in against ("" when no
	connector of that key is visible to them: the card then shows nothing). Read only; the
	SPA starts the sign-in itself (``oauthSignin.signIn``), so no address leaves here."""
	from jarvis.agents import agent_apps
	from jarvis.agents.creation import plan

	user_agents.require_enabled()
	key = str(app or "").strip().lower()[:80]
	link = plan.app_connect(key)
	connected = any(a["key"] == key for a in agent_apps.connected_apps())
	if link.get("connector") or connected:
		return _ok({**link, "connected": connected})
	# No connector of hers yet: a catalogue app opens the Connectors page to add it. Any other
	# key gets nothing (and is never echoed back).
	from jarvis.connectors import catalog

	provider = next((p for p in catalog.PROVIDERS if p.enabled and _catalogue_key(p.name) == key), None)
	if not provider:
		return _ok({})
	return _ok(
		{
			"app": key,
			"label": provider.name,
			"preset": provider.name,
			"connector": "",
			"connected": False,
			"browse": True,
		}
	)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def add_agent_app(name: str, app: str) -> dict:
	"""Connect card in an agent's chat: turn the app ``app`` on for agent ``name``, the same
	as ticking it in the agent's settings (the app list; the per-action approvals are the
	broker's, unchanged). Only that one agent, only for its owner, only for an app the caller
	has connected, and only for an agent that keeps an app list. Anything else changes
	nothing. ``data``: ``{granted, agent}`` (AgentDTO)."""
	from jarvis.agents import agent_apps

	refuse_in_tool_dispatch()
	user_agents.require_enabled()
	key = _app_key(app)
	if not access.may_edit(name, frappe.session.user):
		return _ok({"granted": False, "agent": None})
	if agent_apps.agent_scope(name) is None or not any(a["key"] == key for a in agent_apps.connected_apps()):
		return _ok({"granted": False, "agent": _dto(name)})
	doc = _owned_doc(name)
	if key not in agent_apps.keys(name):
		doc.append("apps", {"app_key": key, "added_by": frappe.session.user})
		doc.save()
	return _ok({"granted": True, "agent": _dto(name)})


def _catalogue_key(name: str) -> str:
	"""A catalogue name as an app key: "Google Calendar" -> "google_calendar"."""
	return "_".join(str(name).lower().replace("-", " ").replace(".", " ").split())


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def list_skills_for_pick() -> dict:
	"""``data``: [{name, title, description}] the caller may give."""
	user_agents.require_enabled()
	return _ok(card.readable_skills())


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def get_agent_limits() -> dict:
	"""``data``: ``{feature_enabled, can_create, owned, max_per_owner, computer_available,
	logins_available}``. ``computer_available``: the site offers the computer (the create
	wizard's switch). ``logins_available``: it also has saved logins switched on."""
	enabled = user_agents.is_enabled()
	owned = frappe.db.count(DOCTYPE, {"owner": frappe.session.user}) if enabled else 0
	room = owned < user_agents.MAX_PER_OWNER and frappe.db.count(DOCTYPE) < user_agents.MAX_PER_SITE
	return _ok(
		{
			"feature_enabled": enabled,
			"can_create": bool(enabled and room),
			"owned": owned,
			"max_per_owner": user_agents.MAX_PER_OWNER,
			"computer_available": bool(enabled) and _computer_available(),
			"logins_available": bool(enabled) and _logins_available(),
		}
	)


def _computer_available() -> bool:
	from jarvis.agents import computer

	return computer.available()


def _logins_available() -> bool:
	from jarvis.agents import computer

	return computer.logins_available()


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def search_share_targets(txt: str = "", limit: int | str = 10) -> dict:
	"""``data``: [{type: "User" | "Role", principal, label}]: enabled people with Jarvis
	access and roles, never Guest, All or Administrator. Only an agent owner may ask."""
	user_agents.require_enabled()
	if not frappe.db.exists(DOCTYPE, {"owner": frappe.session.user}):
		frappe.throw(_("Create an agent first, then choose who to share it with."), frappe.PermissionError)
	txt = (txt or "").strip()[:100]
	if len(txt) < _MIN_SEARCH:
		return _ok([])  # no browsing the whole directory
	_rate_limit(frappe.session.user)
	limit = max(1, min(cint(limit) or 10, _MAX_TARGETS))
	users, roles = _user_targets(txt, limit), _role_targets(txt, limit)
	# Half the room for each kind first, so a long list of people never hides every role.
	first = users[: (limit + 1) // 2]
	picked = first + roles[: limit - len(first)]
	return _ok((picked + users[len(first) :])[:limit])


# --------------------------------------------------------------------------- #
# the card write path (shared with the root agent's builder tools)
# --------------------------------------------------------------------------- #
def create_card(
	agent_name: str,
	avatar_shape: str | None = None,
	avatar_color: str | None = None,
	fields: dict | None = None,
	*,
	computer_by_default: bool = False,
	draft: bool = False,
	description: str | None = None,
	template_stamp: tuple[str, int] | None = None,
):
	"""Insert the caller's new agent and return the document. It starts switched off,
	private and standard (no tools named), unless ``fields`` (only ``UPDATE_KEYS``)
	say otherwise. The card controller enforces the caps. Callers check the feature flag.
	``computer_by_default``: when ``fields`` do not name ``computer``, the agent gets the
	computer if the site offers it and the computer tools fit under the cap. ``draft``
	(BLD-1, the builder): the agent starts as its owner's draft. ``description`` and
	``template_stamp`` (``(template_id, template_version)``): set only by the builder's make from
	a site template (TPL-2 S3); the stamp is a display stamp the controller keeps only on this
	insert (``flags.template_stamp``)."""
	name = (agent_name or "").strip()
	fields = _checked_fields(fields or {})
	doc = frappe.get_doc(
		{
			"doctype": DOCTYPE,
			"agent_name": name,
			"instructions": DEFAULT_BRIEF.format(name=name),
			# No tool list: the controller makes the agent "Read only" (Amendments 13).
			"enabled": 0,
			"visibility": "Private",
			"avatar_shape": avatar_shape or "",
			"avatar_color": avatar_color or "",
		}
	)
	apply_fields(doc, fields)
	if draft:
		doc.is_draft = 1
	if description is not None:
		doc.description = description
	if template_stamp is not None:
		doc.template_id, doc.template_version = template_stamp
		doc.flags.template_stamp = True
	if computer_by_default and "computer" not in fields:
		from jarvis.agents import computer

		# Judged as the row will be saved: insert fills the field defaults only later.
		memory = doc.get("memory_enabled")
		if memory is None:
			memory = frappe.get_meta(DOCTYPE).get_field("memory_enabled").default
		row = frappe._dict(
			ability_level=doc.get("ability_level"), tools_json=doc.get("tools_json"), memory_enabled=memory
		)
		doc.computer = 1 if computer.available() and user_agents.computer_fits(row) else 0
	if (
		cint(doc.get("computer"))
		and "computer_sites_mode" not in fields
		and not (doc.computer_sites or "").strip()
	):
		# RC19 (owner): a NEW agent with the computer on and no list opens any public
		# website. Every other insert keeps the DocType default, ``list``.
		doc.computer_sites_mode = "any"
	doc.insert()
	return doc


def update_card(name: str, fields: dict):
	"""Owner only: apply ``fields`` (only ``UPDATE_KEYS``) to agent ``name`` and save.
	Returns the document."""
	fields = _checked_fields(fields)
	doc = _owned_doc(name)
	apply_fields(doc, fields)
	doc.save()
	return doc


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def _dto(name: str) -> dict:
	row = frappe.db.get_value(DOCTYPE, name, "*", as_dict=True)
	return card.agent_dto(row, frappe.session.user)


def _readable(name: str):
	"""The agent row for a read: the owner (switched off or on), or a person it is shared
	with while it is on. Anything else is a PermissionError."""
	user = frappe.session.user
	row = frappe.db.get_value(DOCTYPE, name, "*", as_dict=True) if name else None
	if not row or not ((row.owner == user and access.reaches(row, user)) or access.row_allows(row, user)):
		frappe.throw(_("This agent was not found, or it is not shared with you."), frappe.PermissionError)
	return row


def _owned_doc(name: str):
	if not access.may_edit(name, frappe.session.user):
		frappe.throw(_("This agent was not found, or it belongs to someone else."), frappe.PermissionError)
	return frappe.get_doc(DOCTYPE, name)


def _shared_candidates(user: str) -> list:
	"""Rows of other people's enabled, Shared agents that name ``user`` or one of their
	roles. System context: the caller cannot read another owner's row; ``row_allows``
	then decides each one."""
	agent, child = frappe.qb.DocType(DOCTYPE), frappe.qb.DocType(access.ACCESS)
	roles = list(set(frappe.get_roles(user)) - set(_NEVER_TARGETS))
	named = (child.principal_type == "User") & (child.principal == user)
	if roles:
		named = named | ((child.principal_type == "Role") & child.principal.isin(roles))
	ids = (
		frappe.qb.from_(child)
		.select(child.parent)
		.where((child.parenttype == DOCTYPE) & (child.parentfield == "access") & named)
	)
	return (
		frappe.qb.from_(agent)
		.select(agent.star)
		.where((agent.visibility == "Shared") & (agent.enabled == 1) & (agent.owner != user))
		.where(agent.is_draft == 0)  # BLD-1: a draft is its owner's only
		.where(agent.name.isin(ids))
		.orderby(agent.creation)
		.run(as_dict=True)
	)


def _checked_fields(fields: dict) -> dict:
	fields = {k: v for k, v in fields.items() if k not in _TRANSPORT_KEYS}
	unknown = sorted(set(fields) - UPDATE_KEYS)
	if unknown:
		frappe.throw(_("These settings cannot be changed here: {0}.").format(", ".join(unknown)))
	# Files are always on (OWNER 2026-12-02), and the app list replaced the apps switch
	# (Amendments 34): an old caller may still send either; accepted, ignored.
	return {k: v for k, v in fields.items() if k not in ("files_enabled", "apps_enabled")}


def apply_fields(doc, fields: dict) -> None:
	"""Apply checked ``fields`` to ``doc``. ``tools`` makes the agent Custom (a legacy agent
	with its own list). ``ability`` is accepted and ignored: there is one level
	(Amendments 21)."""
	for key, value in fields.items():
		if key != "ability":
			_apply(doc, key, value)
	if (
		"computer_sites" in fields
		and "computer_sites_mode" not in fields
		and (doc.computer_sites or "").strip()
	):
		# An owner who types a list means it: the computer opens only those sites.
		doc.computer_sites_mode = "list"
	if "tools" in fields:
		doc.ability_level = user_agents.LEVEL_CUSTOM


def _apply(doc, key: str, value) -> None:
	if key == "tools":
		doc.tools_json = json.dumps(_as_list(value, "tools"))
	elif key == "skills":
		doc.set("own_skills", own_skills.rows_from(_as_list(value, "skills"), doc.get("own_skills")))
	elif key == "tests":
		# BLD-5: a question that stays keeps the owner's mark.
		doc.test_questions = json.dumps(guided_test.clean(value, doc.get("test_questions")))
	elif key == "company_notes":
		doc.company_notes = _company_notes(value)
	elif key == "thinking_level":
		doc.thinking_level = _thinking_level(value)
	elif key == "money_cap":
		# BASE-6: 0 switches the cap off; a negative or non-number value is refused.
		doc.money_cap = _money_cap(value)
	elif key == "teammates_json":
		doc.teammates_json = json.dumps(_as_list(value, "teammates_json")) if value else None
	elif key == "computer_sites":
		doc.computer_sites = "\n".join(str(v) for v in value) if isinstance(value, list | tuple) else value
	elif key == "connector_actions":
		doc.set("connector_actions", [_action_row(i) for i in _as_list(value, "connector_actions")])
	elif key == "apps":
		# A key already on the list keeps who added it; the controller checks the rest.
		added = {r.app_key: r.added_by for r in doc.get("apps") or []}
		keys = [_app_key(i) for i in _as_list(value, "apps")]
		doc.set("apps", [{"app_key": k, "added_by": added.get(k)} for k in keys])
	elif key in (
		"enabled",
		"memory_enabled",
		"telegram_enabled",
		"computer",
		"computer_ask_first",
		"computer_in_routines",
		"web_enabled",
		"can_be_asked",
		*user_agents.ADDON_DEFAULTS,
	):
		doc.set(key, cint(value))
	else:
		doc.set(key, value)


def _thinking_level(value) -> str:
	"""The agent's effort as saved: "" (the default), low, medium or high."""
	from jarvis.chat.turn_handler import CHAT_THINKING_LEVELS

	level = "" if value is None else value
	if level not in ("", *CHAT_THINKING_LEVELS):
		frappe.throw(_("Choose Low, Medium or High."), frappe.ValidationError)
	return level


def _money_cap(value) -> float:
	"""The money cap as saved: a number, 0 (off) or above."""
	try:
		cap = float(value or 0)
	except (TypeError, ValueError):
		cap = -1
	if isinstance(value, bool) or cap < 0 or cap != cap or cap == float("inf"):
		frappe.throw(_("Money cap must be a number, 0 or above."), frappe.ValidationError)
	return cap


def _company_notes(value) -> str:
	"""The company notes as saved: text, trimmed, at most ``COMPANY_NOTES_CAP`` characters (the
	TPLD 0a cap the controller also checks, ``agent_persona.owner_part_problems``)."""
	from jarvis.chat import agent_persona

	if value is None:
		return ""
	if not isinstance(value, str):
		frappe.throw(_("The company notes must be text."))
	text = value.strip()
	if len(text) > agent_persona.COMPANY_NOTES_CAP:
		frappe.throw(
			_("The company notes can be at most {0} characters. Shorten them and save again.").format(
				agent_persona.COMPANY_NOTES_CAP
			)
		)
	return text


def _as_list(value, label: str) -> list:
	if value is None or value == "":
		return []
	if isinstance(value, str):
		try:
			value = frappe.parse_json(value)
		except Exception:
			value = None
	if not isinstance(value, list):
		frappe.throw(_("{0} must be a list.").format(label))
	return value


def _app_key(item) -> str:
	"""One app of the list: its key, or ``{key}``."""
	key = item.get("key") if isinstance(item, dict) else item
	if not isinstance(key, str) or not key.strip():
		frappe.throw(_("Each app needs its key."))
	return key.strip()


def _action_row(item) -> dict:
	if not isinstance(item, dict):
		frappe.throw(_("Each connector action needs a connector and an action."))
	return {"connector": item.get("connector"), "action": item.get("action")}


def _access_row(item) -> dict:
	if not isinstance(item, dict):
		frappe.throw(_("Share with a user or a role."))
	return {"principal_type": item.get("type"), "principal": item.get("principal")}


def _user_targets(txt: str, limit: int, exact: str = "", roles: list | None = None) -> list[dict]:
	"""System context: ``tabUser`` is not readable by every Jarvis user, and only name and
	email of enabled people with Jarvis access come out."""
	user, has_role = frappe.qb.DocType("User"), frappe.qb.DocType("Has Role")
	holders = (
		frappe.qb.from_(has_role)
		.select(has_role.parent)
		.where((has_role.parenttype == "User") & has_role.role.isin(list(JARVIS_ACCESS_ROLES)))
	)
	query = (
		frappe.qb.from_(user)
		.select(user.name, user.full_name)
		.where((user.enabled == 1) & (user.user_type == "System User"))
		.where(user.name.notin(list(_NEVER_TARGETS)) & user.name.isin(holders))
		.orderby(user.full_name)
		.limit(limit)
	)
	if txt:
		query = query.where(user.name.like(f"%{txt}%") | user.full_name.like(f"%{txt}%"))
	if exact:
		query = query.where(user.name == exact)
	if roles:
		holders = (
			frappe.qb.from_(has_role)
			.select(has_role.parent)
			.where((has_role.parenttype == "User") & has_role.role.isin(list(roles)))
		)
		query = query.where(user.name.isin(holders))
	return [
		{"type": "User", "principal": r["name"], "label": r["full_name"] or r["name"]}
		for r in query.run(as_dict=True)
	]


def is_user_target(name: str) -> bool:
	"""True when ``name`` is a person the share and approver pickers may list (same filters)."""
	return bool(name) and bool(_user_targets("", 1, exact=name))


def _role_targets(txt: str, limit: int) -> list[dict]:
	role = frappe.qb.DocType("Role")
	query = (
		frappe.qb.from_(role)
		.select(role.name)
		.where((role.disabled == 0) & role.name.notin(list(_NEVER_TARGETS)))
		.orderby(role.name)
		.limit(limit)
	)
	if txt:
		query = query.where(role.name.like(f"%{txt}%"))
	return [{"type": "Role", "principal": r["name"], "label": r["name"]} for r in query.run(as_dict=True)]


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def rename_agent_card(token: str, name: str) -> dict:
	"""The person's own name for the NEW agent on their waiting builder card ``token`` (the card
	shows the model's name as a suggestion). Changes only the name; the checks are those of a
	proposal. ``data``: ``{card, name}``."""
	from jarvis.agents import builder_rename

	refuse_in_tool_dispatch()
	return _ok(builder_rename.rename(token, name, frappe.session.user))
