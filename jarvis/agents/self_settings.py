"""An agent reads and changes its own settings from its chat (Amendments 24).

One tool, ``my_settings``, with an ``action``:

* reads, no card: ``show`` (its settings in plain words) and ``apps`` (the person's connected apps,
  whether this agent may use them, and the link where the person connects one);
* narrowing, no card, owner only: ``off`` (switch off an extra: routines, apps, memory, the
  computer, the web) and ``sites`` when the new list only removes sites;
* the person's own sign-in, no card: ``disconnect`` (end their sign-in to one app);
* widening or changing what later chats do, a confirm card for the owner: ``on`` (an extra),
  ``sites`` that adds a site or opens every public site, ``change`` (name, instructions, model).

Every change goes through ``api_agents.update_card``, the settings dialog's path, so the same
validation, caps and sync apply. Who may: the agent's own interactive web chat
(``self_routines.chat_scope``); a change of a setting also needs the owner (``access.may_edit``).
Person only, never from the chat: connecting an app (its sign-in), the Telegram bot and its token,
linking Telegram, sharing, deleting the agent, a saved login, taking control of the computer.
"""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import cint

from jarvis.agents import access, api_agents, self_routines
from jarvis.chat import user_agents
from jarvis.exceptions import PermissionDeniedError

DOCTYPE = user_agents.DOCTYPE
READ_ACTIONS = ("show", "apps")
NO_CARD = ("off", "disconnect")
CARD = ("on", "change")
# ``sites`` is either: no card when it only takes sites away (``sites_need_card``).
ACTIONS = READ_ACTIONS + NO_CARD + CARD + ("sites",)
# The extras an agent may switch, by the word the model uses.
SWITCHES = {
	"routines": "routines_enabled",
	"apps": "apps_enabled",
	"memory": "memory_enabled",
	"computer": "computer",
	"web": "web_enabled",
	"groups": "telegram_groups",
}
SWITCH_WORDS = {
	"routines": "Routines",
	"apps": "Connected apps",
	"memory": "Memory",
	"computer": "The computer",
	"web": "Web search",
	"groups": "Answer in Telegram groups",
}
CHANGE_FIELDS = {"agent_name": "Name", "instructions": "Instructions", "model_ref": "Model"}
CONNECT_LINK = api_agents.CATALOGUE_ROUTE
OWNER_ONLY = "Only my owner can change my settings."
NOT_HERE = "I can change my settings only in my own chat in Jarvis, with the person at the screen."
CUSTOM_EXTRA = (
	"My owner picked my abilities one by one, so this switch does nothing for me. "
	"They can ask the main Jarvis chat."
)
UNKNOWN = "Unknown action {0}. Use one of: {1}."
UNKNOWN_SWITCH = "Say which: {0}."
FILES_ALWAYS = "Files are always on for every agent, so there is nothing to switch."
NO_CHANGE = "Give at least one of: agent_name, instructions, model_ref."
CHANGED = "My settings changed after the card was made, so nothing was done. Ask me again."
NOT_AN_APP = "You have no connected app by that name."
CONNECT_ON_TELEGRAM = (
	"Connecting an app needs the person's own sign-in in the browser. Open Jarvis to connect it."
)
CONNECT_NOTE = (
	"Connecting an app needs your own sign-in, so only you can do it: open this link and pick the app."
)


def action_of(args) -> str:
	action = (args or {}).get("action") if isinstance(args, dict) else None
	if action not in ACTIONS and action != "connect":
		frappe.throw(_(UNKNOWN).format(action, ", ".join((*ACTIONS, "connect"))))
	return action


def no_card(args) -> bool:
	"""True only for a narrowing call in the agent's own web chat by its owner, or the
	person's own disconnect. Any doubt is False: the call parks or is refused."""
	try:
		action = action_of(args)
		if action in READ_ACTIONS or action == "connect":
			return True
		agent, user = self_routines.chat_scope(NOT_HERE)
		if action == "disconnect":
			return True
		if not access.may_edit(agent, user):
			return False
		if action == "off":
			if args.get("what") == "files":
				return True  # runs and answers plainly that files are always on
			return _switch(args, agent) is not None
		if action == "sites":
			return not sites_need_card(agent, args)
	except Exception:
		return False
	return False


# --------------------------------------------------------------------------- #
# the tool body
# --------------------------------------------------------------------------- #
def run(args: dict) -> dict:
	"""Reads and no-card changes in the agent's chat; a carded change only from Confirm."""
	action = action_of(args)
	if action in CARD or (action == "sites" and args.get("seen")):
		return apply(args)
	agent, user = self_routines.chat_scope(NOT_HERE)
	if action == "show":
		return show(agent, user)
	if action == "apps":
		return apps(agent, user)
	if action == "connect":
		context = user_agents.agent_context()
		if context is not None and context.get("channel"):
			# Telegram (owner, 2026-12-02): connecting needs the person's own sign-in in the browser.
			return {"note": CONNECT_ON_TELEGRAM}
		return {"link": CONNECT_LINK, "note": CONNECT_NOTE}
	if action == "disconnect":
		return disconnect(user, args.get("app"))
	_require_owner(agent, user)
	if action == "off":
		field = _switch(args, agent)
		_save(agent, {field: 0})
		return {"note": f"{SWITCH_WORDS[args['what']]} switched off."}
	if sites_need_card(agent, args):
		raise PermissionDeniedError("Adding a site asks your owner on a card first.")
	_save(agent, _sites_fields(args))
	return {"note": "Sites changed."}


def show(agent: str, user: str) -> dict:
	row = frappe.db.get_value(DOCTYPE, agent, "*", as_dict=True)
	owner = row.owner == user
	out = {
		"name": row.agent_name,
		"you_are": "the owner" if owner else "a person it is shared with (only the owner changes settings)",
		"switches": {word: bool(_on(row, field)) for word, field in _switches().items()},
		"telegram": bool(cint(row.telegram_enabled)),
		"shared": (row.visibility or "Private") == "Shared",
	}
	if owner:
		out.update(
			{
				"instructions": (row.instructions or "")[:600],
				"model": row.model_ref or "workspace default",
				"computer_sites": "any public website" if _any(row) else _sites_of(row),
			}
		)
	return out


def apps(agent: str, user: str) -> dict:
	row = frappe.db.get_value(DOCTYPE, agent, "*", as_dict=True)
	listed = api_agents.list_my_apps()["data"]["apps"]
	return {
		"connected": [a["label"] for a in listed],
		"this_agent_uses_them": bool(
			set(user_agents._CONNECTOR_TOOLS) & set(user_agents.effective_tools(row))
		),
		"connect_link": CONNECT_LINK,
		"note": CONNECT_NOTE,
	}


def disconnect(user: str, ref) -> dict:
	from jarvis.connectors import mcp_oauth_store
	from jarvis.tools.list_connector_actions import _resolve_connectors

	ref = str(ref or "").strip().casefold()
	rows = _resolve_connectors(None).values()
	found = next(
		(
			r
			for r in rows
			if ref and ref in (str(r.get("key") or "").casefold(), str(r.get("label") or "").casefold())
		),
		None,
	)
	if not found:
		frappe.throw(_(NOT_AN_APP))
	label = found.get("label") or found.get("key")
	if not mcp_oauth_store.delete_token(found["name"], user):
		return {"note": f"You were not signed in to {label}."}
	return {"note": f"Signed out of {label}. Connect it again from the link when you need it."}


# --------------------------------------------------------------------------- #
# carded changes
# --------------------------------------------------------------------------- #
def precheck(args: dict) -> dict:
	"""The sealed call of a carded change, checked now on a copy with the dialog's own rules."""
	action = action_of(args)
	agent, user = self_routines.chat_scope(NOT_HERE)
	_require_owner(agent, user)
	if action not in CARD and action != "sites":
		# Reads and narrowing changes never park; one that reaches here was refused above.
		raise PermissionDeniedError(NOT_HERE)
	if action == "on":
		field = _switch(args, agent)
		fields = {field: 1}
		call = {"action": "on", "what": args["what"]}
	elif action == "sites":
		fields = _sites_fields(args)
		sites = fields["computer_sites"].splitlines() if fields["computer_sites"] else []
		call = {"action": "sites", "mode": fields["computer_sites_mode"], "sites": sites}
	else:
		fields = {k: args[k] for k in CHANGE_FIELDS if args.get(k) is not None}
		if not fields:
			frappe.throw(_(NO_CHANGE))
		for key, value in fields.items():
			if not isinstance(value, str):
				frappe.throw(_("{0} must be text.").format(CHANGE_FIELDS[key]))
		call = {"action": "change", **fields}
	_draft(agent, fields)
	call.update({"agent": agent, "seen": str(frappe.db.get_value(DOCTYPE, agent, "modified"))})
	return call


def apply(call: dict) -> dict:
	"""Run a confirmed change. Only from Confirm: an agent session is refused here."""
	from jarvis.agents.builder import refuse_agent_session, write_scope

	refuse_agent_session()
	user = frappe.session.user
	agent = call.get("agent")
	if not isinstance(agent, str) or not access.may_edit(agent, user):
		frappe.throw(_(OWNER_ONLY), frappe.PermissionError)
	if str(frappe.db.get_value(DOCTYPE, agent, "modified")) != call.get("seen"):
		frappe.throw(_(CHANGED))
	fields = _fields_of(call)
	with write_scope():
		api_agents.update_card(agent, fields)
	return {
		"name": agent,
		"note": "Done. My settings are updated; I may take a few seconds to be ready again.",
	}


def card(call: dict) -> dict:
	row = frappe.db.get_value(DOCTYPE, call.get("agent"), "*", as_dict=True)
	if not row or row.owner != frappe.session.user:
		frappe.throw(_(OWNER_ONLY), frappe.PermissionError)
	rows, text = [], None
	if call["action"] == "on":
		headline = f"Switch on {SWITCH_WORDS[call['what']].lower()} for {row.agent_name}"
	elif call["action"] == "sites":
		headline = f"Change the websites {row.agent_name} may open"
		rows.append(
			{
				"label": "Now",
				"value": "Any public website" if _any(row) else "\n".join(_sites_of(row)) or "No websites",
			}
		)
		rows.append(
			{
				"label": "New",
				"value": "Any public website"
				if call["mode"] == "any"
				else "\n".join(call["sites"]) or "No websites",
			}
		)
	else:
		headline = f"Change the settings of {row.agent_name}"
		for key in ("agent_name", "model_ref"):
			if key in call:
				rows.append({"label": CHANGE_FIELDS[key], "value": call[key] or "Workspace default"})
		if "instructions" in call:
			text = {"label": "New instructions", "body": call["instructions"]}
	out = {
		"kind": "change",
		"headline": headline,
		"doctype": "",
		"count": 1,
		"targets": [],
		"extra": 0,
		"rows": rows,
	}
	if text:
		out["text"] = text
	return out


def describe(call: dict) -> str:
	"""The one-line summary of a settings call (the card's summary and the receipt)."""
	action = call.get("action")
	if action in ("on", "off"):
		word = "Switch on" if action == "on" else "Switch off"
		return f"{word} {SWITCH_WORDS.get(call.get('what'), '').lower()}".strip()
	if action == "disconnect":
		return "Sign out of a connected app"
	if action in READ_ACTIONS or action == "connect":
		return "Read the agent's settings"
	if action == "sites":
		return "Change the websites the agent may open"
	return "Change the agent's settings"


def sites_need_card(agent: str, args: dict) -> bool:
	"""A new site list that adds a site, or every public website, asks the owner."""
	row = frappe.db.get_value(DOCTYPE, agent, ["computer_sites", "computer_sites_mode"], as_dict=True)
	new = _sites_fields(args)
	if new["computer_sites_mode"] == "any":
		return not _any(row)
	if _any(row):
		return False  # from any public website to a list: narrower
	return not set(new["computer_sites"].splitlines()) <= set(_sites_of(row))


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def _fields_of(call: dict) -> dict:
	action = call.get("action")
	if action == "on":
		return {SWITCHES[call["what"]]: 1}
	if action == "sites":
		return {"computer_sites_mode": call["mode"], "computer_sites": "\n".join(call.get("sites") or [])}
	if action == "change":
		return {k: call[k] for k in CHANGE_FIELDS if k in call}
	raise PermissionDeniedError(self_routines.NOT_HERE)


def _switches() -> dict:
	"""The extras of this site: the web only while the operator offers it."""
	from jarvis.agents import telegram_groups, web

	hidden = set() if web.enabled() else {"web"}
	if not telegram_groups.site_on():
		# Amendments 29: the group switch only while the operator offers groups.
		hidden.add("groups")
	return {k: v for k, v in SWITCHES.items() if k not in hidden}


def _switch(args, agent: str) -> str:
	what = args.get("what") if isinstance(args, dict) else None
	if what == "files":
		# OWNER 2026-12-02: files are always on; answer plainly instead of switching.
		frappe.throw(_(FILES_ALWAYS))
	switches = _switches()
	if what not in switches:
		frappe.throw(_(UNKNOWN_SWITCH).format(", ".join(switches)))
	field = SWITCHES[what]
	if field == user_agents.ADDON_APPS:
		# A Custom agent has only the routines switch of the extras (Amendments 21).
		level = frappe.db.get_value(DOCTYPE, agent, "ability_level")
		if user_agents.level_of({"ability_level": level}) == user_agents.LEVEL_CUSTOM:
			frappe.throw(_(CUSTOM_EXTRA))
	return field


def _any(row) -> bool:
	"""Every public website: the computer's own reading of the mode (blank is the list)."""
	from jarvis.agents import computer

	return computer.sites_mode(row) == computer.MODE_ANY


def _sites_fields(args: dict) -> dict:
	mode = args.get("mode") or "list"
	if mode not in ("list", "any"):
		frappe.throw(_("The sites mode is list or any."))
	sites = args.get("sites") or []
	if isinstance(sites, str):
		sites = [s for s in sites.replace(",", "\n").splitlines()]
	if not isinstance(sites, list) or not all(isinstance(s, str) for s in sites):
		frappe.throw(_("The sites must be a list of website names."))
	clean = sorted({s.strip().lower() for s in sites if s.strip()})
	return {"computer_sites_mode": mode, "computer_sites": "\n".join(clean) if mode == "list" else ""}


def _sites_of(row) -> list[str]:
	return [s.strip() for s in str(row.computer_sites or "").splitlines() if s.strip()]


def _on(row, field: str) -> int:
	if field in user_agents.ADDON_DEFAULTS:
		return int(user_agents.addon_on(row, field))
	if field == "web_enabled":
		from jarvis.agents import web

		return int(web.switch_on(row))
	return cint(row.get(field))


def _require_owner(agent: str, user: str) -> None:
	if not access.may_edit(agent, user):
		frappe.throw(_(OWNER_ONLY), frappe.PermissionError)


def _draft(agent: str, fields: dict) -> None:
	"""Check ``fields`` on an unsaved copy with the settings dialog's own rules."""
	doc = frappe.get_doc(DOCTYPE, agent)  # to call its validate on a copy that is never saved
	doc._doc_before_save = frappe.get_doc(DOCTYPE, agent)
	api_agents.apply_fields(doc, api_agents._checked_fields(fields))
	with self_routines.store_scope():
		doc.validate()


def _save(agent: str, fields: dict) -> None:
	"""A narrowing change in the agent's chat (no card): the dialog's path, owner checked."""
	with self_routines.store_scope():
		api_agents.update_card(agent, fields)
