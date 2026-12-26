"""The agent card: what the Agents API shows and what a card may hold.

``agent_dto`` builds the ``AgentDTO`` of the frozen contract. The checks the Jarvis User
Agent controller shares with the API live here too: the models the workspace offers, the
connector actions an owner may give and the site skills an owner may read.
"""

from __future__ import annotations

import frappe
from frappe import _
from frappe.query_builder.functions import Count, Max
from frappe.utils import cint, flt

from jarvis.agents import access, guided_test
from jarvis.agents.stacks import pins as stack_pins
from jarvis.chat import user_agents

DOCTYPE = user_agents.DOCTYPE
ACCESS = "Jarvis User Agent Access"
CONNECTOR_ACTION = "Jarvis User Agent Connector Action"
OWN_SKILL = "Jarvis User Agent Skill"
CONNECTOR = "Jarvis Connector"
CONNECTOR_CHILD = "Jarvis Connector Action"
SKILL = "Jarvis Custom Skill"
ROUTINE = "Jarvis Routine"
CHANNEL_LINK = "Jarvis Channel Link"
MAX_SKILL_PICKS = 500


# --------------------------------------------------------------------------- #
# models, skills and connector actions an owner may give
# --------------------------------------------------------------------------- #
def models_offered() -> list[dict]:
	"""``[{ref, label, is_default}]`` for the models the chat picker offers (one list for both,
	``chat.api.chat_picker_models``), in its order, the primary first. ``[]`` when that list
	cannot be read: nothing is then offered, so a model change is refused (fail closed)."""
	from jarvis.agents import contract
	from jarvis.chat import api as chat_api

	try:
		picks = chat_api.chat_picker_models()
	except Exception:
		frappe.logger("jarvis.agents").warning("model list could not be read", exc_info=True)
		return []
	out: list[dict] = []
	for item in picks:
		ref = f"{item['provider']}/{item['model']}"
		if contract.model_ref_ok(ref) and all(ref != m["ref"] for m in out):
			out.append({"ref": ref, "label": item.get("label") or item["model"], "is_default": not out})
	return out


def model_problem(ref: str) -> str | None:
	"""A sentence when ``ref`` is not a model the workspace offers (blank is the default)."""
	if not ref or any(ref == m["ref"] for m in models_offered()):
		return None
	return _("This model is not available on this workspace. Pick one from the list, or leave it blank.")


def readable_skills() -> list[dict]:
	"""``[{name, title, description}]``: the enabled site skills the session user may read."""
	rows = frappe.get_list(
		SKILL,
		filters={"enabled": 1},
		fields=["skill_name", "description"],
		order_by="skill_name asc",
		limit_page_length=MAX_SKILL_PICKS,
	)
	held = held_skill_names([r.skill_name for r in rows])
	return [
		{"name": r.skill_name, "title": r.skill_name, "description": r.description or ""}
		for r in rows
		if r.skill_name not in held
	]


def held_skill_names(names: list[str]) -> set[str]:
	"""Which of ``names`` an admin holds back. System context: ``admin_hold`` is not
	readable by every skill reader; only the names of skills the caller already listed
	are looked up, and only to leave held ones out."""
	if not names:
		return set()
	return set(
		frappe.get_all(SKILL, filters={"admin_hold": 1, "skill_name": ["in", names]}, pluck="skill_name")
	)


def skills_problem(names: list[str]) -> str | None:
	"""A sentence naming the skills that are not on this site (or not readable by the
	session user), else None."""
	if not names:
		return None
	have = {s["name"] for s in readable_skills()}
	missing = [n for n in names if n not in have]
	if not missing:
		return None
	return _("These skills are not on this site: {0}. Remove them and save again.").format(", ".join(missing))


def connector_action_problem(connector: str, action: str) -> str | None:
	"""A sentence when the session user may not give ``action`` of ``connector``: they
	cannot read the connector (a colleague's personal one), or the action is not on, or
	not known to, the connector. Raises ``PermissionError`` for the first."""
	if not frappe.has_permission(CONNECTOR, "read", connector):
		frappe.throw(
			_("You cannot use this connector, so you cannot give it to an agent."), frappe.PermissionError
		)
	allowed = frappe.db.get_value(
		CONNECTOR_CHILD,
		{"parent": connector, "parenttype": CONNECTOR, "parentfield": "allowed_actions", "action": action},
		"allowed",
	)
	if not cint(allowed):
		return _("The action {0} is not turned on for this connector.").format(frappe.bold(action))
	return None


def action_options() -> list[dict]:
	"""``[{connector, connector_label, action, action_label}]`` for the enabled connectors
	the session user can read, with the actions switched on."""
	from jarvis.connectors import action_rows

	rows = frappe.get_list(
		CONNECTOR,
		filters={"enabled": 1},
		fields=["name", "label"],
		order_by="scope asc, label asc",
		limit_page_length=200,
	)
	children = action_rows.by_parent([r.name for r in rows], ["action", "allowed"])
	return [
		{
			"connector": row.name,
			"connector_label": row.label,
			"action": child["action"],
			"action_label": child["action"].replace("_", " ").capitalize(),
		}
		for row in rows
		for child in children.get(row.name, [])
		if cint(child["allowed"])
	]


# --------------------------------------------------------------------------- #
# the AgentDTO
# --------------------------------------------------------------------------- #
def agent_dto(row, user: str) -> dict:
	"""``AgentDTO`` of ``row`` (a full row) for ``user``, who owns it or may use it.

	A person who only uses the agent gets its brief and tools, read only. Everything the
	owner keeps to themselves (who it is shared with, the schedule message, the last
	run, sync error text) keeps its key and loses its value."""
	return agent_dtos([row], user)[0]


def agent_dtos(rows: list, user: str) -> list[dict]:
	"""``agent_dto`` for many rows with a fixed number of queries."""
	extras = _extras(rows, user)
	return [_build(row, user, extras) for row in rows]


def _group_fields(row, is_owner: bool) -> dict:
	from jarvis.agents import telegram_groups

	offered = telegram_groups.site_on()
	groups = (
		[{"name": g.name, "title": g.title or ""} for g in telegram_groups.agent_groups(row.name)]
		if is_owner and offered
		else []
	)
	return {
		"groups_enabled": bool(cint(row.get("telegram_groups"))),
		"groups_offered": offered,
		"groups": groups,
	}


def _build(row, user: str, extras: dict) -> dict:
	is_owner = row.owner == user
	from jarvis.chat import user_agents_api  # lazy: user_agent_sync imports this module

	dto = user_agents_api._shape(row)
	if not is_owner:
		dto["schedule"] = {
			"enabled": False,
			"frequency": "daily",
			"weekday": "",
			"day_of_month": None,
			"time": None,
			"prompt": "",
			"next_run_at": None,
		}
		dto["last_run"] = {"at": None, "status": "", "error": "", "message": "", "conversation": None}
		dto["sync"] = {**dto["sync"], "error": "", "message": ""}
		dto["browser"] = {**dto["browser"], "sites": []}
	dto.update(
		{
			"avatar": {"shape": row.avatar_shape or "circle", "color": row.avatar_color or ""},
			"model_ref": row.model_ref or "",
			"thinking_level": row.get("thinking_level") or "",
			"visibility": row.visibility or "Private",
			"access": extras["access"].get(row.name, []) if is_owner else [],
			"connector_actions": extras["actions"].get(row.name, []),
			# Amendments 34: the apps this agent may use, by connector key, in list order.
			"apps": [
				{"key": key, "label": extras["app_labels"].get(key, key)}
				for key in extras["apps"].get(row.name, [])
			],
			"skills": extras["skills"].get(row.name, []),
			"memory_enabled": bool(cint(row.memory_enabled)),
			# Amendments 20: the add-on switches. A row without the field gets the default.
			**{key: user_agents.addon_on(row, key) for key in user_agents.ADDON_DEFAULTS},
			"telegram": {
				"enabled": bool(cint(row.telegram_enabled)),
				"bot_username": row.telegram_bot_username or "",
				# The bot's display name as Telegram shows it (set to the agent's name by the site).
				"bot_name": row.get("telegram_bot_name") or "",
				"linked": row.agent_id in extras["linked"],
				# The owner approves changes there too, and whether the site offers that.
				"changes": bool(cint(row.get("telegram_changes"))),
				"changes_offered": _changes_offered(),
				# Only whether the owner saved a bot token, never the token (owner only).
				"token_set": is_owner and row.name in extras["tokens"],
				# Amendments 29: the group switch, whether the site offers groups, and the
				# registered groups (owner only: titles, never chat ids).
				**_group_fields(row, is_owner),
			},
			"is_owner": is_owner,
			# TPL-2 left: "Made from <template>", the owner's only; None when not made from one.
			"made_from": extras["made_from"].get(row.name),
			# BLD-1: a draft is seen by its owner only ("Draft, only you"; Go live).
			"draft": bool(cint(row.get("is_draft"))),
			# M-164: the agent has routines to practise before they are switched on.
			"needs_practice": bool(cint(row.get("needs_practice"))) and is_owner,
			"practice_passed": _practice_passed(row) and is_owner,
			# BLD-5: the guided test, the owner's only (questions, expected answers, marks).
			"tests": guided_test.stored(row.get("test_questions")) if is_owner else [],
			# TPL-1: the owner's company notes, the owner's only ("" for anyone else).
			"company_notes": (row.get("company_notes") or "") if is_owner else "",
			"stacks": extras["stacks"].get(row.name, []) if is_owner else [],
			"can_edit": is_owner and access.may_edit(row.name, user),
			"routines_count": extras["routines"].get(row.name, 0),
			# the checklist's "N routines right": the ON routines of the practice and those marked right
			**(_practice_counts(row) if is_owner else {"routines_on": 0, "routines_right": 0}),
			# Amendments 17: the agent's computer switch, and whether the site offers one.
			"computer": bool(cint(row.get("computer"))),
			# Amendments 21 (F): ask on a card before the owner's own chat opens it.
			"computer_ask_first": bool(cint(row.get("computer_ask_first"))),
			# Computer in routines: a scheduled run may use it; each payment still waits for the owner.
			"computer_in_routines": bool(cint(row.get("computer_in_routines"))),
			"computer_available": extras["computer_available"],
			# Saved logins need the computer and the operator's switch.
			"logins_available": extras["computer_available"] and _logins_enabled(),
			"computer_sites": _computer_sites(row),
			# Round 2 (RC19): "any" public website, or only the "list".
			"computer_sites_mode": _computer_sites_mode(row),
			# Step 1 of the web: the agent's own switch (on by default), whether the site offers
			# the web, and whether this agent can also search (else it only reads pages).
			"web_enabled": _web_switch(row),
			"money_cap": flt(row.get("money_cap")) if is_owner else 0,
			# Teamwork (base design 6a), the owner's only: the Teammates mode as stored, its list of
			# agent row names, and whether other agents may ask this one.
			"teammates_mode": user_agents.teammates_mode(row) if is_owner else None,
			"teammates": user_agents.teammate_names(row) if is_owner else [],
			"can_be_asked": bool(cint(row.get("can_be_asked", 1))) if is_owner else None,
			# W70: the owner's only. False when no outgoing email account can send for them, so
			# the settings can say so in plain words; None for anyone else.
			"email_ready": extras["email_ready"] if is_owner else None,
			"web_available": extras["web"]["available"],
			"web_search_available": extras["web"]["available"] and _web_search_for(row),
			# The caller's own thread with the agent and when it last replied (Amendments 14).
			"thread": extras["threads"].get(row.agent_id, {}).get("thread", ""),
			"last_reply_at": extras["threads"].get(row.agent_id, {}).get("last_reply_at"),
			**ability_view(row, dto["tools"]),
		}
	)
	return dto


# The plain lines of the core tools and the add-ons, in display order (Amendments 20):
# (line, tools that grant it). A line shows when the agent has ANY of its tools.
_CORE_LINES = (("Read records and run reports", user_agents.CORE_READ),)
_CHANGE_LINES = (
	(
		"Create, update, delete, submit and cancel records, and run record actions",
		("create_doc", "update_doc", "delete_doc", "submit_doc", "cancel_doc", "run_method"),
	),
)
_ADDON_LINES = (
	("Add routines to itself in its own chat", user_agents.ROUTINE_TOOLS),
	("Use your connected apps", tuple(sorted(user_agents._CONNECTOR_TOOLS))),
	("Read uploaded files and make Excel and PDF files", user_agents.FILES_TOOLS),
	("Send emails from your own email account, each one after you say yes", user_agents.EMAIL_TOOLS),
	("Ask other agents a question; they only read and answer", user_agents.TEAM_TOOLS),
)


def ability_view(row, tools: list[str]) -> dict:
	"""The AgentDTO's level keys (Amendments 13): ``ability`` (read, change, custom),
	``ability_label``, ``can_change`` and ``abilities``, a short list of plain lines for
	display. ``tools`` is the agent's effective list without the memory pair."""
	level = user_agents.level_of(row)
	if level == user_agents.LEVEL_CUSTOM:
		count = len(tools)
		lines = [f"A custom set of {count} tool{'' if count == 1 else 's'}"]
		can_change = any(not user_agents.is_pure_read(t) for t in tools if t not in user_agents.ROUTINE_TOOLS)
	else:
		can_change = True
		lines = level_lines(level, tools)
	return {
		"ability": user_agents.level_word(row),
		# One level since Amendments 21: the label is kept for older screens, with no level word.
		"ability_label": "Custom" if level == user_agents.LEVEL_CUSTOM else "Standard",
		"can_change": can_change,
		"abilities": lines,
	}


def level_lines(level: str, tools: list[str] | None = None) -> list[str]:
	"""The plain lines of what a level lets an agent do. The one source: the AgentDTO's
	``abilities`` and the create-agent confirm card both use it, so they cannot drift.
	``tools`` is the agent's tool list (the level's core tools when not given), so an
	add-on that is switched on adds its line and one that is off adds none."""
	have = set(user_agents.level_tools(level) if tools is None else tools)
	groups = _CORE_LINES + _CHANGE_LINES + _ADDON_LINES
	lines = [line for line, grants in groups if have.intersection(grants)]
	if user_agents.level_of({"ability_level": level}) != user_agents.LEVEL_CUSTOM:
		lines.append("Asks you before it changes anything")
	return lines


def skill_list(raw) -> list[str]:
	try:
		value = frappe.parse_json(raw) if isinstance(raw, str) and raw.strip() else raw or []
	except Exception:
		return []
	return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


def _extras(rows: list, user: str) -> dict:
	"""Child rows, routine counts and channel links for ``rows``, one query each. System
	context: the rows are agents the caller already owns or may use; the routine count
	and the link are the CALLER's own only."""
	names = [r.name for r in rows]
	owned = [r.name for r in rows if r.owner == user]
	ids = [r.agent_id for r in rows]
	return {
		"access": _children(owned, ACCESS, "access", ["principal_type", "principal"], _access_item),
		"actions": _children(names, CONNECTOR_ACTION, "connector_actions", ["connector", "action"], dict),
		"skills": _children(names, OWN_SKILL, "own_skills", ["skill_name", "description"], _skill_item),
		"stacks": stack_pins.views_by_agent(owned, user),
		**_apps_of(names),
		"routines": _routine_counts(names, user),
		"linked": _linked(ids, user),
		"tokens": _tokens_set(owned),
		"threads": _threads(ids, user),
		"computer_available": _computer_available(rows),
		"web": _web_available(rows),
		"email_ready": _email_ready(rows),
		"made_from": _made_from(rows, user),
	}


def _made_from(rows: list, user: str) -> dict:
	"""``{agent row name: {name, version}}`` for the caller's OWN agents made from a site template
	(the stamp ``template_id`` / ``template_version``), one query for every row. ``name`` is the
	template's name while the caller can still read it, else "": a deleted or unshared template
	never gives its name away. Display only; a template change never changes the agent."""
	stamped = {r.name: r for r in rows if r.owner == user and r.get("template_id")}
	if not stamped:
		return {}
	from jarvis.agents.site_templates import sharing  # lazy: sharing reads the agent access rules

	table = frappe.qb.DocType(sharing.TEMPLATE)
	ids = sorted({r.template_id for r in stamped.values()})
	# system context: the caller cannot read a template that was unshared; ``row_allows`` decides
	# whether its name may be shown, and nothing else of the row is returned.
	found = (
		frappe.qb.from_(table)
		.select(table.template_id, table.template_name, table.name, table.owner, table.visibility)
		.where(table.template_id.isin(ids))
		.run(as_dict=True)
	)
	names = {f.template_id: f.template_name for f in found if sharing.row_allows(f, user)}
	return {
		name: {"name": names.get(r.template_id, ""), "version": cint(r.get("template_version"))}
		for name, r in stamped.items()
	}


def _skill_item(row: dict) -> dict:
	"""One own skill as the settings dialog lists it: its name and one-line description."""
	return {"name": row["skill_name"], "description": row["description"] or ""}


def _apps_of(names: list[str]) -> dict:
	"""``apps`` ({agent: [key]}) and ``app_labels`` ({key: label} as the caller sees the
	app), two queries for every row."""
	from jarvis.agents import agent_apps

	apps = agent_apps.keys_by_agent(names)
	keys = sorted({k for found in apps.values() for k in found})
	return {"apps": apps, "app_labels": agent_apps.labels(keys)}


def _computer_sites(row) -> list[str]:
	from jarvis.agents import computer

	return computer.normalise_sites(row.get("computer_sites"))[0]


def _computer_sites_mode(row) -> str:
	from jarvis.agents import computer

	return computer.sites_mode(row)


def _web_switch(row) -> bool:
	from jarvis.agents import web

	return web.switch_on(row)


def _web_search_for(row) -> bool:
	from jarvis.agents import web

	return web.search_for(row)


def _logins_enabled() -> bool:
	from jarvis.agents import computer

	return computer.logins_enabled()


def _computer_available(rows: list) -> bool:
	"""The site offers the computer. Read once per list, and only for a list that has rows."""
	from jarvis.agents import computer

	return bool(rows) and computer.available()


def _email_ready(rows: list) -> bool:
	"""An outgoing email account can send for the caller (the question Frappe asks before it
	sends, ``send_email.require_outgoing_account``). Read once per list, only for a list that
	has rows."""
	if not rows:
		return False
	from jarvis.tools.send_email import require_outgoing_account

	try:
		require_outgoing_account([None])
	except frappe.OutgoingEmailError:
		# Frappe may have queued a message with the error: it is not the person's to see.
		frappe.clear_messages()
		return False
	return True


def _web_available(rows: list) -> dict:
	"""``{available, search}``: the site offers the web to agents (the operator's switch), and
	whether it has a search source. Read once per list, and only for a list that has rows."""
	from jarvis.agents import web

	on = bool(rows) and web.enabled()
	return {"available": on, "search": on and bool(web.search_source())}


def _threads(agent_ids: list[str], user: str) -> dict[str, dict]:
	"""``{agent_id: {thread, last_reply_at}}`` for the CALLER's own thread of each agent, in
	ONE query (Amendments 14). The thread is picked like ``user_agents.thread_query``: the
	most recently active Active conversation bound to the agent and not made by a run.
	``last_reply_at`` is when its latest finished assistant message was last written."""
	if not agent_ids:
		return {}
	conv = frappe.qb.DocType(user_agents.CONV)
	msg = frappe.qb.DocType("Jarvis Chat Message")
	rows = (
		frappe.qb.from_(conv)
		.left_join(msg)
		.on(
			(msg.conversation == conv.name)
			& (msg.role == "assistant")
			& (msg.hidden == 0)
			& (msg.streaming == 0)
		)
		.select(
			conv.name, conv.user_agent, conv.last_active_at, conv.creation, Max(msg.modified).as_("reply")
		)
		.where(conv.owner == user)
		.where(conv.user_agent.isin(agent_ids))
		.where(conv.agent_initiated == 0)
		.where(conv.status == "Active")
		.groupby(conv.name)
		.run(as_dict=True)
	)
	best: dict[str, dict] = {}
	for r in rows:
		key = (str(r.last_active_at or ""), str(r.creation))
		if r.user_agent not in best or key > best[r.user_agent]["key"]:
			best[r.user_agent] = {"key": key, "thread": r.name, "last_reply_at": r.reply}
	return {a: {"thread": v["thread"], "last_reply_at": v["last_reply_at"]} for a, v in best.items()}


def _access_item(row) -> dict:
	return {"type": row["principal_type"], "principal": row["principal"]}


def _children(parents: list[str], doctype: str, field: str, fields: list[str], shape) -> dict[str, list]:
	if not parents:
		return {}
	rows = frappe.get_all(
		doctype,
		filters={"parent": ["in", parents], "parenttype": DOCTYPE, "parentfield": field},
		fields=["parent", *fields],
		order_by="parent asc, idx asc",
	)
	grouped: dict[str, list] = {}
	for row in rows:
		grouped.setdefault(row["parent"], []).append(shape({k: row[k] for k in fields}))
	return grouped


def _routine_counts(names: list[str], user: str) -> dict[str, int]:
	if not names:
		return {}
	table = frappe.qb.DocType(ROUTINE)
	rows = (
		frappe.qb.from_(table)
		.select(table.agent, Count(table.name).as_("n"))
		.where(table.agent.isin(names))
		.where(table.routine_owner == user)
		.groupby(table.agent)
		.run(as_dict=True)
	)
	return {r["agent"]: r["n"] for r in rows}


def _tokens_set(names: list[str]) -> set[str]:
	"""The agents among ``names`` (the caller's own) that have a Telegram bot token saved. The
	token itself is never read: only whether the encrypted row exists. System context: the
	password store has no permission model and the names are the caller's own agents."""
	if not names:
		return set()
	auth = frappe.qb.Table("__Auth")
	rows = (
		frappe.qb.from_(auth)
		.select(auth.name)
		.where((auth.doctype == DOCTYPE) & (auth.fieldname == "telegram_bot_token") & auth.name.isin(names))
		.run(as_dict=True)
	)
	return {r["name"] for r in rows}


def _changes_offered() -> bool:
	from jarvis.agents import telegram_cards

	return telegram_cards.site_on()


def _linked(agent_ids: list[str], user: str) -> set[str]:
	if not agent_ids:
		return set()
	rows = frappe.get_all(
		CHANNEL_LINK,
		filters={"channel": "telegram", "account": ["in", agent_ids], "user": user, "status": "active"},
		pluck="account",
	)
	return set(rows)


def _practice_counts(row) -> dict:
	"""``routines_on`` (routines the practice will switch on) and ``routines_right`` (of those, marked right)."""
	import json

	try:
		items = json.loads(row.get("practice_json") or "{}").get("routines") or []
	except (ValueError, AttributeError):
		items = []
	on = [i for i in items if isinstance(i, dict) and i.get("enabled") and i.get("routine")]
	return {"routines_on": len(on), "routines_right": len([i for i in on if i.get("verdict") == "right"])}


def _practice_passed(row) -> bool:
	"""True when the agent needs no practice, or its practice passed (M-164)."""
	if not cint(row.get("needs_practice")):
		return True
	import json

	try:
		return bool(json.loads(row.get("practice_json") or "{}").get("passed"))
	except ValueError:
		return False
