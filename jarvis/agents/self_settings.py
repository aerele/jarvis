"""An agent reads and changes its own settings from its chat (Amendments 24).

One tool, ``my_settings``, with an ``action``:

* reads, no card: ``show`` (its settings in plain words) and ``apps`` (the apps on this agent's
  list, the person's connected apps that are not on it, and the link where the person connects one);
* narrowing, no card, owner only: ``off`` (a switch of ``SWITCHES``; ``off`` ``apps`` with ``app``
  takes that app off the list, without ``app`` every app) and ``sites`` when the new list only
  removes sites. A switch of ``OFF_ASKS`` protects the person, so its ``off`` asks on a card;
* the person's own sign-in, no card: ``disconnect`` (end their sign-in to one app);
* widening or changing what later chats do, a confirm card for the owner: ``on`` (an extra;
  ``on`` ``apps`` with ``app`` adds one of the person's connected apps to the list, Amendments 34),
  ``sites`` that adds a site or opens every public site, ``change`` (the values of
  ``CHANGE_FIELDS``: name, instructions, model, effort, company notes, money cap, teammates, look).

Every setting of the settings page has a row in ``parity.TABLE`` that says who may change it; a
test holds the page's keys to it, so a new setting cannot be left out of the chat unseen.

Every change goes through ``api_agents.update_card``, the settings dialog's path, so the same
validation, caps and sync apply. Who may: the agent's own interactive web chat
(``self_routines.chat_scope``); a change of a setting also needs the owner (``access.may_edit``).
Person only, never from the chat: connecting an app (its sign-in), the Telegram bot and its token,
linking Telegram, sharing, switching the agent off, deleting it, a saved login, taking control of
the computer.
"""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import cint

from jarvis.agents import access, agent_apps, api_agents, contract, self_routines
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
	"computer_in_routines": "computer_in_routines",
	"ask_before_computer": "computer_ask_first",
	"web": "web_enabled",
	"email": "email_enabled",
	"asked_by_agents": "can_be_asked",
	"groups": "telegram_groups",
}
# A switch that protects the person: switching it OFF widens what the agent does, so that asks.
OFF_ASKS = frozenset({"ask_before_computer"})
SWITCH_WORDS = {
	"routines": "Routines",
	"apps": "Connected apps",
	"memory": "Memory",
	"computer": "The computer",
	"computer_in_routines": "The computer in routines",
	"ask_before_computer": "The question before the computer opens",
	"web": "Web search",
	"email": "Email",
	"asked_by_agents": "Questions from your other agents",
	"groups": "Answer in Telegram groups",
}
# What a switch does, on its card: (on, off).
SWITCH_MEANS = {
	"computer_in_routines": (
		"Scheduled runs can open the computer. Every payment still waits up to 30 minutes for your press.",
		"",
	),
	"ask_before_computer": (
		"It asks you each time before the computer opens.",
		"The computer opens when you ask for it, with no question. People you share me with are always asked.",
	),
	"email": ("It can send emails. Each one asks you first.", ""),
	"asked_by_agents": ("Your other agents can ask me questions. I only read and answer.", ""),
}
# The values ``change`` takes, by the word the model uses, with their label on the card.
CHANGE_FIELDS = {
	"agent_name": "Name",
	"instructions": "Instructions",
	"model_ref": "Model",
	"effort": "Effort",
	"company_notes": "Company notes",
	"money_cap": "Money cap",
	"teammates_mode": "Teammates",
	"teammates": "Teammates",
	"avatar_shape": "Avatar shape",
	"avatar_color": "Avatar color",
}
# The field a word of ``CHANGE_FIELDS`` saves, where the two differ.
CHANGE_KEYS = {"effort": "thinking_level", "teammates": "teammates_json"}
EFFORTS = ("default", "low", "medium", "high")
TEAM_WORDS = {"any": "Any of your agents", "only": "Only these", "none": "None"}
LONG_TEXT = ("instructions", "company_notes")
CONNECT_HOW = api_agents.CONNECT_HOW
OWNER_ONLY = "Only my owner can change my settings."
NOT_HERE = "I can change my settings only in my own chat in Jarvis, with the person at the screen."
CUSTOM_EXTRA = (
	"My owner picked my abilities one by one, so this switch does nothing for me. "
	"They can ask the main Jarvis chat."
)
UNKNOWN = "Unknown action {0}. Use one of: {1}."
UNKNOWN_SWITCH = "Say which: {0}."
FILES_ALWAYS = "Files are always on for every agent, so there is nothing to switch."
NO_CHANGE = "Give at least one of: {0}."
ALREADY = "{0} is already {1}, so there is nothing to change.{2}"
ROUTINES_COMPUTER = " To use the computer in a routine, switch on computer_in_routines."
ONE_OF = "{0} is one of: {1}."
NO_TEAMMATE = "The owner has no other agent named {0}. Their other agents: {1}."
WHICH_TEAMMATES = "Say which agents: give their names in teammates."
CHANGED = "My settings changed after the card was made, so nothing was done. Ask me again."
NOT_AN_APP = "You have no connected app by that name."
# Amendments 34: the agent's own app list, changed from its chat with ``on`` / ``off`` ``apps``.
APP_WHICH = "Say which app to add: {0}."
APP_NONE_CONNECTED = "You have no connected apps yet. Connect one first. {0}"
APP_NONE_TO_ADD = (
	"Every app you have connected is already on my list. To use another app, connect it first. {0}"
)
APP_NOT_CONNECTED = "{0} is not one of your connected apps. Connect it first. {1}"
APP_ALREADY = "{0} is already on my list."
APP_NOT_LISTED = "{0} is not on my list."
APPS_NOTE = (
	"To add one of the person's connected apps, switch on apps with its name in app (the owner "
	"confirms a card). To take one off, switch off apps with its name in app (at once)."
)
CONNECT_ON_TELEGRAM = (
	"Connecting an app needs the person's own sign-in in the browser. Open Jarvis to connect it."
)
CONNECT_NOTE = (
	"Connecting an app needs the person's own sign-in, so only they can do it, with a Connect button. "
	+ CONNECT_HOW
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
			return _switch(args, agent) is not None and args.get("what") not in OFF_ASKS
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
	if action in CARD or (action in ("sites", "off") and args.get("seen")):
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
		return {"note": CONNECT_NOTE}
	if action == "disconnect":
		return disconnect(user, args.get("app"))
	_require_owner(agent, user)
	if action == "off":
		field = _switch(args, agent)
		if field == user_agents.ADDON_APPS:
			return remove_app(agent, args.get("app"))
		if args["what"] in OFF_ASKS:
			raise PermissionDeniedError("Switching this off asks your owner on a card first.")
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
		"switches": {word: bool(_on(row, field)) for word, field in _switches().items() if word != "apps"},
		"apps": list(agent_apps.labels(agent_apps.keys(agent)).values()),
		"telegram": bool(cint(row.telegram_enabled)),
		"shared": (row.visibility or "Private") == "Shared",
	}
	if owner:
		out.update(
			{
				# in full: ``change`` replaces the whole text, so a cut one would lose its end
				"instructions": row.instructions or "",
				"model": row.model_ref or "workspace default",
				"effort": row.thinking_level or "default",
				"company_notes": row.company_notes or "",
				"money_cap": float(row.money_cap or 0),
				"teammates": _team_words(row),
				"computer_sites": "any public website" if _any(row) else _sites_of(row),
			}
		)
	return out


def apps(agent: str, user: str) -> dict:
	"""The agent's own list, which of the PERSON's connected apps it does not have, and how to
	ask them to connect more. A legacy Custom agent has its owner's picked actions instead."""
	if agent_apps.agent_scope(agent) is None:
		return {"custom": CUSTOM_EXTRA, "note": CONNECT_NOTE}
	connected = agent_apps.connected_apps()
	ready = {a["key"] for a in connected}
	listed = agent_apps.keys(agent)
	names = agent_apps.labels(listed)
	return {
		"my_apps": [{"app": names[k], "connected_for_you": k in ready} for k in listed],
		"your_apps_not_on_my_list": [a["label"] for a in connected if a["key"] not in listed],
		"note": f"{APPS_NOTE} {CONNECT_NOTE}",
	}


def remove_app(agent: str, ref) -> dict:
	"""Narrowing, no card, owner only (checked by the caller): take ``ref`` (a key or a
	label) off the list, or every app when ``ref`` is empty."""
	listed = agent_apps.keys(agent)
	if not str(ref or "").strip():
		if not listed:
			return {"note": "My list has no apps."}
		_save(agent, {"apps": []})
		return {"note": "All apps taken off my list."}
	key = _match(ref, agent_apps.labels(listed))
	if key is None:
		frappe.throw(_(APP_NOT_LISTED).format(str(ref)[:80]))
	label = agent_apps.labels([key])[key]
	_save(agent, {"apps": [k for k in listed if k != key]})
	return {"note": f"{label} taken off my list."}


def _app_to_add(agent: str, ref) -> tuple[str, str]:
	"""``(key, label)`` of one of the person's connected apps that is not on the list yet."""
	if agent_apps.agent_scope(agent) is None:
		frappe.throw(_(CUSTOM_EXTRA))
	listed = set(agent_apps.keys(agent))
	connected = {a["key"]: a["label"] for a in agent_apps.connected_apps()}
	addable = {k: v for k, v in connected.items() if k not in listed}
	if not str(ref or "").strip():
		if not connected:
			frappe.throw(_(APP_NONE_CONNECTED).format(CONNECT_HOW))
		if not addable:
			frappe.throw(_(APP_NONE_TO_ADD).format(CONNECT_HOW))
		frappe.throw(_(APP_WHICH).format(", ".join(addable.values())))
	key = _match(ref, connected)
	if key is None:
		frappe.throw(_(APP_NOT_CONNECTED).format(str(ref)[:80], CONNECT_HOW))
	if key in listed:
		frappe.throw(_(APP_ALREADY).format(connected[key]))
	return key, connected[key]


def _match(ref, names: dict[str, str]) -> str | None:
	"""The key in ``names`` ({key: label}) that ``ref`` names, by key or label, any case."""
	want = str(ref or "").strip().casefold()
	return next((k for k, label in names.items() if want in (k.casefold(), str(label).casefold())), None)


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
	asks_off = action == "off" and args.get("what") in OFF_ASKS
	if action not in CARD and action != "sites" and not asks_off:
		# Reads and narrowing changes never park; one that reaches here was refused above.
		raise PermissionDeniedError(NOT_HERE)
	if action in ("on", "off"):
		field = _switch(args, agent)
		if field == user_agents.ADDON_APPS:
			key, label = _app_to_add(agent, args.get("app"))
			fields = {"apps": [*agent_apps.keys(agent), key]}
			call = {"action": "on", "what": "apps", "app": key, "label": label}
		else:
			_refuse_same(agent, args["what"], field, action)
			fields = _switch_fields(agent, args["what"], action)
			call = {"action": action, "what": args["what"]}
	elif action == "sites":
		fields = _sites_fields(args)
		sites = fields["computer_sites"].splitlines() if fields["computer_sites"] else []
		call = {"action": "sites", "mode": fields["computer_sites_mode"], "sites": sites}
	else:
		values = _change_values(agent, args)
		fields = _change_fields(values)
		call = {"action": "change", **values}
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
	if call["action"] == "on" and call.get("what") == "apps":
		headline = f"Let {row.agent_name} use {call.get('label') or call.get('app')}?"
	elif call["action"] in ("on", "off"):
		what, on = call["what"], call["action"] == "on"
		headline = f"Switch {call['action']} {SWITCH_WORDS[what].lower()} for {row.agent_name}"
		if what == "computer_in_routines" and on and not cint(row.computer):
			rows.append({"label": "Also", "value": "Switches on the computer"})
		if means := SWITCH_MEANS.get(what, ("", ""))[0 if on else 1]:
			rows.append({"label": "What it does", "value": means})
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
		rows += _change_rows(call)
		long = [k for k in LONG_TEXT if k in call]
		if long:
			text = {"label": f"New {CHANGE_FIELDS[long[0]].lower()}", "body": call[long[0]]}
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
	if action in ("on", "off") and call.get("what") == "apps":
		label = call.get("label") or call.get("app")
		if action == "on":
			return f"Let the agent use {label}" if label else "Let the agent use an app"
		return f"Take {label} off the agent's apps" if label else "Take apps off the agent"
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
	if action == "on" and call.get("what") == "apps":
		# The card's app, added to the list as it is now (``apply`` checked nothing changed since).
		listed = agent_apps.keys(call.get("agent"))
		return {"apps": listed if call.get("app") in listed else [*listed, call.get("app")]}
	if action in ("on", "off"):
		return _switch_fields(call.get("agent"), call["what"], action)
	if action == "sites":
		return {"computer_sites_mode": call["mode"], "computer_sites": "\n".join(call.get("sites") or [])}
	if action == "change":
		return _change_fields({k: call[k] for k in CHANGE_FIELDS if k in call})
	raise PermissionDeniedError(self_routines.NOT_HERE)


def _switch_fields(agent: str, what: str, action: str) -> dict:
	"""What the switch saves. The computer in routines needs the computer, so one card does both."""
	fields = {SWITCHES[what]: int(action == "on")}
	if what == "computer_in_routines" and action == "on":
		if not cint(frappe.db.get_value(DOCTYPE, agent, "computer")):
			fields["computer"] = 1
	return fields


def _refuse_same(agent: str, what: str, field: str, action: str) -> None:
	"""A card that would change nothing is never made: the owner's press must do something."""
	row = frappe.db.get_value(DOCTYPE, agent, "*", as_dict=True)
	if bool(_on(row, field)) == (action == "on"):
		more = ROUTINES_COMPUTER if what in ("computer", "routines") and not row.computer_in_routines else ""
		frappe.throw(_(ALREADY).format(SWITCH_WORDS[what], action, more))


def _change_values(agent: str, args: dict) -> dict:
	"""The values of a ``change`` call, checked and in their final form (teammates as row names)."""
	values = {k: args[k] for k in CHANGE_FIELDS if args.get(k) is not None}
	if not values:
		frappe.throw(_(NO_CHANGE).format(", ".join(CHANGE_FIELDS)))
	for key, value in values.items():
		if key not in ("money_cap", "teammates") and not isinstance(value, str):
			frappe.throw(_("{0} must be text.").format(CHANGE_FIELDS[key]))
	for key, allowed in (
		("effort", EFFORTS),
		("teammates_mode", tuple(TEAM_WORDS)),
		("avatar_shape", contract.AVATAR_SHAPES),
	):
		if key in values and values[key] not in allowed:
			frappe.throw(_(ONE_OF).format(CHANGE_FIELDS[key], ", ".join(allowed)))
	if "money_cap" in values:
		values["money_cap"] = api_agents._money_cap(values["money_cap"])
	if "teammates" in values:
		values["teammates"] = _teammates(agent, values["teammates"])
		values.setdefault("teammates_mode", "only")
	if values.get("teammates_mode") == "only" and not values.get("teammates"):
		frappe.throw(_(WHICH_TEAMMATES))
	return values


def _change_fields(values: dict) -> dict:
	"""``values`` as the settings page saves them."""
	out = {CHANGE_KEYS.get(k, k): v for k, v in values.items()}
	if out.get("thinking_level") == "default":
		out["thinking_level"] = ""
	if "teammates_mode" in out:
		out["teammates_mode"] = user_agents.TEAMMATES_MODES[out["teammates_mode"]]
	return out


def _change_rows(call: dict) -> list[dict]:
	"""The card's lines of a ``change``; the first long text shows in full under them."""
	long = [k for k in LONG_TEXT if k in call]
	shown = [k for k in CHANGE_FIELDS if k in call and k not in long[:1] and k != "teammates"]
	said = {
		"model_ref": lambda v: v or "Workspace default",
		"money_cap": lambda v: frappe.format_value(v, {"fieldtype": "Float"}) if v else "No cap",
		"effort": str.capitalize,
		"teammates_mode": lambda v: TEAM_WORDS[v]
		+ (f": {', '.join(_names_of(call.get('teammates')))}" if v == "only" else ""),
	}
	return [{"label": CHANGE_FIELDS[k], "value": said.get(k, str)(call[k])} for k in shown]


def _teammates(agent: str, given) -> list[str]:
	"""The row names of the owner's OTHER agents that ``given`` (names or ids) names."""
	if not isinstance(given, list) or not all(isinstance(g, str) for g in given):
		frappe.throw(_(WHICH_TEAMMATES))
	mine = {
		r.name: r.agent_name
		for r in frappe.get_list(
			DOCTYPE,
			filters={"owner": frappe.session.user, "name": ["!=", agent]},
			fields=["name", "agent_name"],
		)
	}
	found = []
	for ref in given:
		name = _match(ref, mine)
		if name is None:
			frappe.throw(_(NO_TEAMMATE).format(ref[:80], ", ".join(mine.values()) or "none"))
		found.append(name)
	return list(dict.fromkeys(found))


def _names_of(agents) -> list[str]:
	"""The names of the person's own agents ``agents`` (row names), in that order."""
	if not agents:
		return []
	names = dict(
		frappe.get_list(
			DOCTYPE,
			filters={"name": ["in", agents], "owner": frappe.session.user},
			fields=["name", "agent_name"],
			as_list=True,
		)
	)
	return [names[a] for a in agents if a in names]


def _team_words(row) -> str:
	mode = user_agents.teammates_mode(row)
	word = next(w for w, stored in user_agents.TEAMMATES_MODES.items() if stored == mode)
	names = _names_of(user_agents.teammate_names(row)) if word == "only" else []
	return TEAM_WORDS[word] + (f": {', '.join(names)}" if names else "")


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
