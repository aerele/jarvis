"""User agents: agents a Jarvis user builds for themselves (v1).

An agent is one ``Jarvis User Agent`` row. Each chat or run acts as the person
using it, with only the tools its ability level gives (the owner's picks for a Custom
agent). The owner, and the people and roles it is shared with
(``jarvis.agents.access.may_use``), may chat with it and run it; only the owner may
edit it (``get_owned``). Everything is off unless ``Jarvis Settings.enable_user_agents``
is on.

The runtime knows an agent by its ``agent_id`` (``agent-u-<10 hex>``). A web chat
addresses it with the session key ``agent:<agent_id>:dashboard:jarvis-chat-...``
(the same self-addressing shape a role profile uses), and its conversation
carries ``user_agent`` so a session minted again later still reaches the agent. A
channel chat (Telegram) uses ``agent:<agent_id>:<channel>:...``.

This module holds the rules every entry point shares: the flag, the tool
catalogue, who may use an agent, the session key and the ``call_tool`` limiter.
The runtime sync is ``user_agent_sync``; the schedule is ``user_agent_scheduler``.
"""

from __future__ import annotations

import ipaddress
import json
import re
import secrets
import time

import frappe
from frappe import _
from frappe.utils import cint

DOCTYPE = "Jarvis User Agent"
CONV = "Jarvis Conversation"
CHAT_SESSION = "Jarvis Chat Session"
SETTINGS = "Jarvis Settings"
FLAG = "enable_user_agents"
BROWSER_FLAG = "enable_user_agent_browser"
# BASE-7: "Pause all agents" for the site. Unlike FLAG it removes nothing from the
# runtime: every run is refused at the door and every agent tool call is refused.
PAUSE_FLAG = "agents_paused"
PAUSED_SENTENCE = "All agents are paused on this site. Ask your Jarvis admin to turn them back on."
PAUSED_TOOLS_SENTENCE = "All agents are paused on this site, so this agent cannot use tools now."

ID_PREFIX = "agent-u-"
# ``\Z``, not ``$``: ``$`` accepts a trailing newline, also for callers that use ``match``.
ID_RE = re.compile(r"^agent-u-[0-9a-f]{10}\Z")
# Every session of a user agent (web chat ``:dashboard:``, channel ``:telegram:``)
# starts ``agent:<agent_id>:``. A key that starts with ``agent:agent-u-`` but has no
# valid id after it was not minted here and is refused outright. Marketplace agents
# (``agent:agent-<slug>:``) and role profiles never use the ``agent-u-`` prefix.
SESSION_RE = re.compile(r"agent:(agent-u-[0-9a-f]{10}):")
# A web chat key (and nothing else) on the agent prefix; a channel key is the full
# Telegram shape (``channels.TELEGRAM_KEY_RE``). Any other ``agent:agent-u-`` key is invalid.
DASHBOARD_RE = re.compile(r"agent:(agent-u-[0-9a-f]{10}):dashboard:\S+")
SESSION_PREFIX = "agent:" + ID_PREFIX

MAX_PER_OWNER = 5
# The runtime takes at most 20 agents per workspace (fleet contract 1.71, its own 1.57 before the renumber).
MAX_PER_SITE = 20
MAX_TOOLS = 64
# Browser option (fleet contract 1.71, its own 1.58 before the renumber): at most 3 enabled agents with a browser per
# site, and 1 to 30 listed sites each.
MAX_BROWSER_PER_SITE = 3
MAX_BROWSER_SITES = 30
BROWSER_LISTED = "Listed sites only"
BROWSER_PUBLIC = "Any public site"
# API word <-> stored Select value <-> fleet contract word.
BROWSER_MODES = {"listed": BROWSER_LISTED, "public": BROWSER_PUBLIC}
_FLEET_BROWSER_MODE = {BROWSER_LISTED: "allowlist", BROWSER_PUBLIC: "public"}
# The shared site pattern (fleet and control plane use the same one): a host name of
# at most 253 characters whose last label is an alphabetic or punycode (xn--...)
# top-level label, so no IP address. Punycode labels pass anywhere.
SITE_RE = re.compile(
	r"^(?=.{1,253}$)[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*\.([a-z]{2,63}|xn--[a-z0-9]{1,59})$"
)
# Names that never reach a public website. Defence in depth and a clearer message:
# the exit proxy already refuses every non-public address when it connects.
_PRIVATE_SUFFIXES = ("local", "localhost", "internal", "lan", "home", "corp", "svc", "cluster.local")
SITE_FORMAT = "format"
SITE_NOT_PUBLIC = "not_public"
_SCHEME_RE = re.compile(r"^[a-z][a-z0-9+.-]*://")
BROWSER_LIMIT_SENTENCE = f"Only {MAX_BROWSER_PER_SITE} agents per workspace can have a browser. Turn it off on another agent first."
TOOL_PREFIX = "jarvis__"
# Never picked and never stored in ``tools_json``: they follow ``memory_enabled``.
MEMORY_TOOLS = ("recall", "remember")
# The root agent's builder tools (Amendments 13). The agent tools are never picked and
# refused in every agent session and routine run: an agent must not build or change
# agents, itself included. The routine tools are allowed in an agent's own web thread and in
# a linked person's own Telegram chat (private, or their own group turn), for routines on
# that same agent only (``builder.refuse_agent_session``); every agent has them while its
# routines switch is on; refused for an allowed-request key, an unlinked sender and in a
# routine run.
AGENT_BUILDER_TOOLS = ("propose_agent", "save_agent", "try_routine")
ROUTINE_TOOLS = ("propose_routine", "save_routine")
BUILDER_TOOLS = AGENT_BUILDER_TOOLS + ROUTINE_TOOLS
# Amendments 24: every agent reads and changes its own settings from its own web chat. Never
# picked, never stored in ``tools_json``; a reserved block like the memory pair.
SETTINGS_TOOLS = ("my_settings",)
# Teamwork (base design 6a, M-113): ``ask_agent`` lets an agent ask another agent the person may
# use. Never picked, never stored in ``tools_json``: a reserved block that follows the agent's
# Teammates setting (``teamwork_on``). Web chat only; ``jarvis.agents.teamwork`` enforces the rest.
TEAM_TOOLS = ("ask_agent",)
TEAMMATES_ONLY = "Only these"
TEAMMATES_ANY = "Any agent I can use"
TEAMMATES_NONE = "None"
TEAMMATES_MODES = {"only": TEAMMATES_ONLY, "any": TEAMMATES_ANY, "none": TEAMMATES_NONE}
MAX_TEAMMATES = 20
# BASE-11 (M-120, base design 6b "Task goals", wave 15): the runtime's own goal tools, in the self
# group of an agent on the claude-cli runtime only (``goal_tools``, ``goals_runtime_ok``). They are
# NOT Jarvis tools: never prefixed, never in ``effective_tools`` (so never in ``tool_refusal`` or a
# routine), they ride beside the list like the web names. House rule HR-13
# (``agent_persona.GOALS``) goes out with them. The site config switch ``jarvis_agent_goals``
# turns them off at the next push (default on).
GOAL_TOOLS = ("get_goal", "create_goal", "update_goal")
GOALS_CONF = "jarvis_agent_goals"
# Wave 15: goals ship on the claude-cli runtime only (``goals_runtime_ok``). A Claude plan row's
# upstream, and the provider of the model refs fleet renders for it (``anthropic/<model>``); an
# Anthropic API key renders as ``anthropic-<n>/...`` and runs on the built-in runtime.
CLAUDE_PLAN_PROVIDER = "anthropic"

# Tools a user agent may be given, by the app that must be installed for them to
# work. Built from the closed shared-chat policy (permission-checked reads and
# explicit writes), so private memory, delegate-only sources and assistant
# authoring tools can never be picked.
_APP_TOOLS = {
	"erpnext": frozenset(
		"""get_stock_balance get_valuation_rate scan_barcode get_balance_on
		get_customer_outstanding get_party_dashboard_info get_exchange_rate get_fiscal_year
		get_itemised_tax_breakup preview_landed_cost_voucher""".split()
	),
	"hrms": frozenset(
		"""get_leave_balance_on get_leaves_for_period get_leave_details
		get_holidays_for_employee get_employee_shift""".split()
	),
	"india_compliance": frozenset({"get_gstr1_summary"}),
}
_CONNECTOR_TOOLS = frozenset({"call_connector", "list_connector_actions"})
CONNECTOR_CALL = "call_connector"

# Ability levels (Amendments 13). The stored Select value, its API word and its label.
LEVEL_READ = "Read only"
LEVEL_CHANGE = "Can make changes"
LEVEL_CUSTOM = "Custom"
ABILITY_LEVELS = {"read": LEVEL_READ, "change": LEVEL_CHANGE}
_LEVEL_WORDS = {LEVEL_READ: "read", LEVEL_CHANGE: "change", LEVEL_CUSTOM: "custom"}
# The core tools (Amendments 20, one level since Amendments 21): every agent gets the six reading
# tools and the six changing tools, each of which parks a confirm card
# (``jarvis.api._GATED_WRITES``) in every mode of an agent chat (``api._agent_always_card``).
# Everything else an agent can do is an add-on, switched per agent. One source of truth:
# ``level_tools`` reads these.
CORE_READ = ("get_schema", "get_list", "get_doc", "query", "run_report", "get_report_filters")
CORE_CHANGE = CORE_READ + ("create_doc", "update_doc", "delete_doc", "submit_doc", "cancel_doc", "run_method")
# The per-agent switches (Amendments 20): the Jarvis User Agent field, the tools it adds
# to a level agent, and whether it is on for an agent made before the field existed or
# without it. A Custom agent gets only the routines switch (Amendments 21): the other add-ons are
# not for it, its owner's picks are its list. ``memory`` and ``computer`` have their own switches
# and blocks (``MEMORY_TOOLS``, ``COMPUTER_TOOLS``).
ADDON_ROUTINES = "routines_enabled"
ADDON_APPS = "apps_enabled"
ADDON_FILES = "files_enabled"
# W70 (PICK-2): the email extra. Off by default; while on, a level agent and its routines get
# ``send_email``. Every send asks first: in a chat (``api._AGENT_ALWAYS_CARD``) and in a
# routine (``runner._prepare`` always parks the run's card when the plan sends mail).
ADDON_EMAIL = "email_enabled"
# ``apps_enabled`` is set by the agent's controller from its app list (Amendments 34): on while
# the list has an app. A row read without it has no app tools: a new agent has no app.
ADDON_DEFAULTS = {ADDON_ROUTINES: True, ADDON_APPS: False, ADDON_FILES: True, ADDON_EMAIL: False}
# Role-domain packs (a later change): ``{domain: (tool, ...)}``. Empty on purpose.
DOMAIN_TOOLS: dict[str, tuple] = {}
# The tools that make a file (PDF, Excel) for the caller. They are audited file writes
# (``api._WRITE_TOOLS``, never gated: no card), so not pure reads, but they only turn data
# the caller can read into a file and change nothing in the ERP: both levels get them.
# A channel session still refuses them (not pure reads, see ``tool_refusal``).
EXPORT_TOOLS = ("download_pdf", "export_excel", "export_query", "export_document", "report_pdf")
# What the "files" add-on gives a level agent (Amendments 20): read an uploaded file, and make
# an Excel or PDF file. Always on (OWNER 2026-12-02, Amendments 32): no switch any more.
FILES_TOOLS = ("read_file", "export_excel", "download_pdf")
# What the email extra gives a level agent (W70). A Custom agent keeps its own picks.
EMAIL_TOOLS = ("send_email",)
EMAIL_OFF = "Email is switched off for this agent. Its owner can switch it on in the agent's settings."
TELEGRAM_READ_ONLY = "Open Jarvis to make changes. On Telegram this agent can only read."
# The agent's private computer (Amendments 17): a browser and a shell on the shared pool,
# one per agent and person. The tools follow the agent's ``computer`` switch and the site
# switch, never a level or a pick, and sit as a reserved block on top of the others like
# the memory pair. Never picked, never stored in ``tools_json``.
COMPUTER_TOOLS = (
	"computer_open",
	"computer_browse",
	"computer_look",
	"computer_act",
	"computer_screenshot",
	"computer_shell",
	"computer_file",
	"computer_save",
	"computer_close",
)
COMPUTER_WEB_ONLY = "The computer works only in your chat with this agent in Jarvis, not here."
# Amendments 24: the owner can switch it on from the agent's own chat too (a card).
COMPUTER_OFF = "This agent's computer is off. Its owner can switch it on, from this chat or in its settings."
COMPUTER_SITE_OFF = "The computer is not available on this site."
ROUTINES_NO_ROOM = (
	"This agent can do too many other things to also set up routines. Its owner can pick fewer "
	"tools, or ask the main Jarvis chat to make room."
)
COMPUTER_NO_ROOM = (
	"This agent can do too many other things to also have a computer. Its owner can set it to "
	"Read only, or pick fewer tools, in the agent's settings."
)
# Read tools in the shared policy that only a marketplace delegate run can use.
_DELEGATE_ONLY = frozenset({"get_engagement_config", "get_bank_recon_inputs"})
_GROUP_LABELS = {
	"frappe": "Records and reports",
	"erpnext": "ERPNext",
	"hrms": "HR",
	"india_compliance": "India Compliance",
	"connectors": "Connectors",
	"routines": "Routines",
}


class UserAgentUnavailableError(frappe.ValidationError):
	"""The agent cannot be used right now; the message says why and what to do."""


class UserAgentNotReadyError(UserAgentUnavailableError):
	"""The agent is on but still syncing (Pending). Its class name is the stable code the
	SPA reads (``exc_type``) to keep asking until the agent is ready."""


class UserAgentDeletedError(UserAgentUnavailableError):
	"""The agent row is gone: the thread can only be read."""


class UserAgentOffError(UserAgentUnavailableError):
	"""The agent is switched off by its owner."""


class UserAgentUnsharedError(frappe.PermissionError):
	"""The person can no longer use the agent (it was unshared or belongs to someone else)."""


class UserAgentsSwitchedOffError(frappe.PermissionError):
	"""The site's custom agents switch is off."""


class AgentsPausedError(frappe.PermissionError):
	"""The site's "Pause all agents" switch is on (BASE-7)."""


def is_enabled() -> bool:
	"""The site flag, read fresh (a switch-off applies to the next call). False on
	any read failure (a site that has not migrated yet)."""
	try:
		return bool(cint(frappe.db.get_single_value(SETTINGS, FLAG, cache=False)))
	except Exception:
		return False


def is_paused() -> bool:
	"""BASE-7: the site's "Pause all agents" switch, read fresh (a pause applies to the
	next call). Fails CLOSED: a site whose schema lacks the field (code before migrate)
	or any read error counts as paused, with a log line, so no run starts on a guess."""
	try:
		if not frappe.get_meta(SETTINGS).has_field(PAUSE_FLAG):
			frappe.logger("jarvis.agents").error(
				"agents pause switch missing (migrate pending): every agent run is refused"
			)
			return True
		return bool(cint(frappe.db.get_single_value(SETTINGS, PAUSE_FLAG, cache=False)))
	except Exception:
		frappe.logger("jarvis.agents").error(
			"agents pause switch unreadable: every agent run is refused", exc_info=True
		)
		return True


def require_not_paused() -> None:
	if is_paused():
		frappe.throw(_(PAUSED_SENTENCE), AgentsPausedError)


def browser_switch_on() -> bool:
	"""Both switches: the browser option exists only while user agents are on too."""
	if not is_enabled():
		return False
	try:
		return bool(cint(frappe.db.get_single_value(SETTINGS, BROWSER_FLAG, cache=False)))
	except Exception:
		return False


def normalise_sites(raw) -> tuple[list[str], str | None]:
	"""``(sites, bad_line)`` from what a user typed or pasted: a list, or text with
	one site per line. Each line loses its scheme, path, query, port and spaces and
	is lower-cased; a leading "www." stays as typed. Blank lines and repeats are
	dropped. ``bad_line`` is the first line (as typed) that is not a public host
	name; ``site_problem`` says why."""
	lines = raw if isinstance(raw, list | tuple) else str(raw or "").splitlines()
	sites: list[str] = []
	for line in lines:
		typed = str(line or "").strip()
		if not typed:
			continue
		host, problem = _host_of(typed)
		if problem:
			return sites, typed
		if host not in sites:
			sites.append(host)
	return sites, None


def site_problem(line: str) -> str | None:
	"""``SITE_NOT_PUBLIC`` (an IP address or a local name), ``SITE_FORMAT`` (not a
	host name at all), or None for a public site."""
	return _host_of(str(line or "").strip())[1]


def _host_of(typed: str) -> tuple[str, str | None]:
	host = _SCHEME_RE.sub("", typed.lower())
	host = re.split(r"[/?#]", host, maxsplit=1)[0]
	host = host.rsplit("@", 1)[-1]
	if host.startswith("["):
		# A bracketed IPv6 literal, with or without a port after it.
		host = host[1 : host.find("]")] if "]" in host else host[1:]
	if _is_ip(host):
		return host, SITE_NOT_PUBLIC
	host = re.sub(r":\d*$", "", host).rstrip(".")
	if _is_ip(host):
		return host, SITE_NOT_PUBLIC
	if host == "localhost" or any(host == s or host.endswith("." + s) for s in _PRIVATE_SUFFIXES):
		return host, SITE_NOT_PUBLIC
	if not SITE_RE.match(host):
		return host, SITE_FORMAT
	return host, None


def _is_ip(host: str) -> bool:
	try:
		ipaddress.ip_address(host)
	except ValueError:
		return False
	return True


def browser_payload(row) -> dict | None:
	"""The contract's ``browser`` object for an agent row, or None when the agent
	has no browser (the key is then left out of the push)."""
	if not cint(row.get("enabled")) or not cint(row.get("allow_browser")):
		return None
	mode = row.get("browser_mode") or BROWSER_LISTED
	sites = normalise_sites(row.get("browser_sites"))[0] if mode == BROWSER_LISTED else []
	return {"mode": _FLEET_BROWSER_MODE.get(mode, "allowlist"), "sites": sites}


def browser_view(row) -> dict:
	"""The Agent payload's ``browser``: ``{enabled, mode: "listed" | "public", sites}``."""
	mode = "public" if row.get("browser_mode") == BROWSER_PUBLIC else "listed"
	return {
		"enabled": bool(cint(row.get("allow_browser"))),
		"mode": mode,
		"sites": normalise_sites(row.get("browser_sites"))[0],
	}


def require_enabled() -> None:
	if not is_enabled():
		frappe.throw(
			_("Custom agents are turned off on this site. Ask your Jarvis admin to turn them on."),
			UserAgentsSwitchedOffError,
		)


def new_agent_id() -> str:
	"""A fresh ``agent-u-<10 hex>`` id no row holds yet."""
	for _attempt in range(5):
		candidate = ID_PREFIX + secrets.token_hex(5)
		if not frappe.db.exists(DOCTYPE, {"agent_id": candidate}):
			return candidate
	frappe.throw(_("Could not pick an id for this agent. Try again."))


def pickable_tools() -> dict[str, str]:
	"""``{tool: group}`` for every tool an agent may be given on this site."""
	from jarvis.chat.collaboration_tools import READ_TOOLS, WRITE_TOOLS
	from jarvis.tools.registry import list_tools

	installed = set(frappe.get_installed_apps())
	registered = set(list_tools())
	out = {}
	for tool in sorted(((READ_TOOLS | WRITE_TOOLS) & registered) - _DELEGATE_ONLY - set(BUILDER_TOOLS)):
		app = next((a for a, tools in _APP_TOOLS.items() if tool in tools), None)
		if app and app not in installed:
			continue
		out[tool] = "connectors" if tool in _CONNECTOR_TOOLS else app or "frappe"
	for tool in ROUTINE_TOOLS:
		if tool in registered:
			out[tool] = "routines"
	return out


def pickable_groups() -> list[dict]:
	"""The catalogue the editor shows, grouped by app (see ``list_pickable_tools``)."""
	from jarvis.chat.collaboration_tools import tool_kind

	groups: dict[str, list] = {}
	for tool, group in pickable_tools().items():
		kind = {"propose_routine": "read", "save_routine": "write"}.get(tool) or tool_kind(tool)
		groups.setdefault(group, []).append({"id": tool, "label": tool_label(tool), "kind": kind})
	return [
		{"app": key, "label": _GROUP_LABELS[key], "tools": groups[key]}
		for key in _GROUP_LABELS
		if key in groups
	]


def tool_label(tool: str) -> str:
	return tool.replace("_", " ").capitalize()


def normalize_tool(tool) -> str:
	value = str(tool or "").strip()
	return value[len(TOOL_PREFIX) :] if value.startswith(TOOL_PREFIX) else value


def picked_tools(raw) -> list[str]:
	"""The stored ``tools_json`` as a list of bare tool names (empty when unreadable)."""
	try:
		value = frappe.parse_json(raw) if isinstance(raw, str) else raw
	except Exception:
		return []
	if not isinstance(value, list):
		return []
	return [normalize_tool(t) for t in value if isinstance(t, str) and normalize_tool(t)]


def is_pure_read(tool: str) -> bool:
	"""A tool the catalogue lists as a read that no write set of the gate names. Fails
	closed: an unknown tool is not a read."""
	from jarvis import api
	from jarvis.chat.collaboration_tools import tool_kind

	return tool_kind(tool) == "read" and tool not in api._WRITE_TOOLS and tool not in api._GATED_WRITES


def level_of(row) -> str:
	"""The agent's ability level. Amendments 21: there is ONE level now (the core 12 tools), so
	a stored "Read only" reads as "Can make changes" and nothing keeps an agent from changing
	records but the confirm card. Blank, missing or unknown reads as Custom (a legacy agent
	with the owner's own picks), so a row read without the field never gains a tool."""
	value = row.get("ability_level") if row is not None else None
	return LEVEL_CHANGE if value in (LEVEL_READ, LEVEL_CHANGE) else LEVEL_CUSTOM


def level_word(row) -> str:
	"""``change`` or ``custom``."""
	return _LEVEL_WORDS[level_of(row)]


def level_tools(level: str) -> list[str]:
	"""The core tools of an agent, sorted: ``CORE_CHANGE`` (the 12) for any agent that is not
	Custom, the ones registered on this site. Add-ons are not here (``addon_tools``). Custom
	has no derived list: ``[]``."""
	if level not in (LEVEL_READ, LEVEL_CHANGE):
		return []
	pickable = pickable_tools()
	return sorted(t for t in CORE_CHANGE if t in pickable)


def addon_on(row, field: str) -> bool:
	"""Whether the add-on switch ``field`` is on for ``row``. A row read without the field
	(or a stand-in dict) gets the default, so a default-on switch never reads as off."""
	if field == ADDON_FILES:
		# OWNER 2026-12-02: files are always on, whatever the stored value (the column stays).
		return True
	value = row.get(field) if row is not None else None
	return ADDON_DEFAULTS[field] if value is None else bool(cint(value))


def connectors_available() -> bool:
	"""The site has at least one enabled connector. The agent's allowlist is built from the
	agent row and the site, never from the person who chats (the sync pushes one list per
	agent), so this is the site side of "connected apps". The broker still checks, per
	call, which apps the chatting person has connected."""
	return bool(frappe.db.exists("Jarvis Connector", {"enabled": 1}))


def addon_tools(row) -> list[str]:
	"""The tools the add-on switches give an agent, sorted: the routine tools
	(``routines_enabled``), the connected-app tools (an app on the agent's list, which the
	controller mirrors into ``apps_enabled``, and a connector on the site) and the file tools
	(``files_enabled``), the email tool (``email_enabled``, off by default), then
	``DOMAIN_TOOLS`` (none yet).
	Custom: only the routine tools, while the routines switch is on (Amendments 21).
	``recall``, ``remember`` and the computer tools follow their own switches in
	``effective_tools``."""
	pickable = pickable_tools()
	routines = [t for t in ROUTINE_TOOLS if t in pickable] if addon_on(row, ADDON_ROUTINES) else []
	if level_of(row) == LEVEL_CUSTOM:
		return sorted(routines)
	tools: set[str] = set(routines)
	if addon_on(row, ADDON_APPS) and connectors_available():
		tools.update(t for t in _CONNECTOR_TOOLS if t in pickable)
	if addon_on(row, ADDON_FILES):
		tools.update(t for t in FILES_TOOLS if t in pickable)
	if addon_on(row, ADDON_EMAIL):
		tools.update(t for t in EMAIL_TOOLS if t in pickable)
	tools.update(t for t in DOMAIN_TOOLS.get(row.get("domain") or "", ()) if t in pickable)
	return sorted(tools)


def ability_tools(row) -> list[str]:
	"""The agent's tools without the memory pair and the computer: the level's core tools
	plus its add-ons, or for Custom the owner's picks and then the routine tools while the
	routines switch is on (the switch decides them, not the picks). What the card shows as
	``tools``."""
	level = level_of(row)
	if level != LEVEL_CUSTOM:
		return sorted({*level_tools(level), *addon_tools(row)})
	return [*custom_picks(row), *addon_tools(row)]


def custom_picks(row) -> list[str]:
	"""A Custom agent's picked tools, without the ones that follow a switch of their own
	(the memory pair, the agent builders and the routine tools)."""
	skip = MEMORY_TOOLS + AGENT_BUILDER_TOOLS + ROUTINE_TOOLS + SETTINGS_TOOLS + TEAM_TOOLS
	return [t for t in picked_tools(row.get("tools_json")) if t not in skip]


def effective_tools(row, *, team: bool = True) -> list[str]:
	"""The tools an agent may call: its level's tools (or the owner's picks for Custom),
	plus ``recall`` and ``remember`` while ``memory_enabled`` is on, plus the computer
	tools while the agent and the site have the computer on (``computer_on``). The runtime
	allowlist, ``tool_refusal``, the builder card and ``step_registry`` all use this, so
	they never differ. At most ``MAX_TOOLS``, the memory tools kept. When the computer
	block does not fit, the computer gives way, never a level tool (the controller refuses
	to switch it on in that case, ``computer_fits``). ``ask_agent`` is in the list only while the
	agent has someone it may ask (``teamwork.has_teammates``), so the model never sees a tool
	that always refuses; ``team=False`` leaves it out without that look-up (the askability check
	of another agent uses it, so two agents that list each other cannot recurse)."""
	picked = ability_tools(row)
	memory = list(MEMORY_TOOLS) if cint(row.get("memory_enabled")) else []
	team = list(TEAM_TOOLS) if team and teamwork_on(row) and _teamwork().has_teammates(row) else []
	reserved = memory + list(SETTINGS_TOOLS) + team
	base = picked[: MAX_TOOLS - len(reserved)]
	if computer_on(row) and len(base) + len(COMPUTER_TOOLS) + len(reserved) <= MAX_TOOLS:
		base = base + list(COMPUTER_TOOLS)
	return base + list(SETTINGS_TOOLS) + team + memory


def teammates_mode(row) -> str:
	"""The agent's Teammates setting: ``TEAMMATES_ANY`` (the default, also for an empty value or
	a row read without the field), ``TEAMMATES_ONLY`` or ``TEAMMATES_NONE``. Anything else reads
	as None (fail closed)."""
	value = row.get("teammates_mode") if row is not None else None
	if not value:
		return TEAMMATES_ANY
	return value if value in (TEAMMATES_ONLY, TEAMMATES_ANY, TEAMMATES_NONE) else TEAMMATES_NONE


def teammate_names(row) -> list[str]:
	"""The agent row names on the Teammates list (``teammates_json``), clean: strings only,
	no repeat, at most ``MAX_TEAMMATES``. A bad value reads as an empty list."""
	raw = row.get("teammates_json") if row is not None else None
	if isinstance(raw, str):
		try:
			raw = json.loads(raw)
		except ValueError:
			return []
	if not isinstance(raw, list):
		return []
	names = []
	for item in raw:
		if isinstance(item, str) and item and item not in names:
			names.append(item)
	return names[:MAX_TEAMMATES]


def teamwork_on(row) -> bool:
	"""Whether the agent gets ``ask_agent``: Teammates is not None, the site switch is on, and
	there is someone it may ask (any agent the person may use, or a non-empty list). Root
	Jarvis is not an ask target in this build, so "Only these" with an empty list leaves the
	tool off, and the ``teamwork`` base skill with it."""
	mode = teammates_mode(row)
	if mode == TEAMMATES_NONE or not is_enabled():
		return False
	return mode == TEAMMATES_ANY or bool(teammate_names(row))


def team_fields() -> list[str]:
	"""The teamwork columns to read, once the site has them (a bench on this code before its
	migrate reads none, so every agent reads as the default, "Any agent I can use")."""
	return [
		f for f in ("teammates_mode", "teammates_json", "can_be_asked") if frappe.db.has_column(DOCTYPE, f)
	]


def addon_fields() -> list[str]:
	"""The add-on switch columns to read: ``ADDON_DEFAULTS`` without ``email_enabled`` until the
	site has the column (a bench running this code before its migrate reads email as off)."""
	return [f for f in ADDON_DEFAULTS if f != ADDON_EMAIL or frappe.db.has_column(DOCTYPE, f)]


def _web_field() -> list[str]:
	"""``web_enabled`` once the site has the column (a bench running this code before its
	migrate still answers: the switch then reads as its default, on)."""
	return ["web_enabled"] if frappe.db.has_column(DOCTYPE, "web_enabled") else []


def computer_fits(row) -> bool:
	"""True when the agent's other tools leave room for the nine computer tools under
	``MAX_TOOLS`` (the runtime's cap; admin and fleet refuse more)."""
	memory = len(MEMORY_TOOLS) if cint(row.get("memory_enabled")) else 0
	return len(ability_tools(row)) + memory + len(SETTINGS_TOOLS) + len(COMPUTER_TOOLS) <= MAX_TOOLS


def routines_fit(row) -> bool:
	"""True when a Custom agent's picks leave room for the two routine tools under
	``MAX_TOOLS`` (with the memory pair and, when it has one, the computer block). A level
	agent always fits (Amendments 20, T5)."""
	if level_of(row) != LEVEL_CUSTOM:
		return True
	memory = len(MEMORY_TOOLS) if cint(row.get("memory_enabled")) else 0
	block = len(COMPUTER_TOOLS) if cint(row.get("computer")) else 0
	settings = len(SETTINGS_TOOLS)
	return len(custom_picks(row)) + len(ROUTINE_TOOLS) + memory + settings + block <= MAX_TOOLS


def computer_on(row) -> bool:
	"""The agent has its ``computer`` switch on and the site offers the computer (admin's
	switch, ``computer_fleet.enabled``). The agent's field is read first, so an agent
	without a computer costs no settings read."""
	if row is None or not cint(row.get("computer")):
		return False
	from jarvis.agents import computer

	return computer.available()


def goals_on() -> bool:
	"""The site switch ``jarvis_agent_goals`` (site config): missing means on; ``0``, ``false``,
	``no`` or ``off`` means off."""
	value = frappe.conf.get(GOALS_CONF)
	return value is None or str(value).strip().lower() not in ("0", "false", "no", "off")


def goals_runtime_ok(settings=None, *, fresh: bool = False) -> bool:
	"""BASE-11 (wave 15): True only when EVERY enabled model of the workspace pool is a Claude
	plan. A Claude plan always runs on the claude-cli runtime (fleet binds ``anthropic/*`` to
	it), where a goal never continues by itself: each goal turn is a person's message through
	the door (admission, usage count, Pause all agents). Any other leg (an API key, ChatGPT, a
	failover leg of a mixed pool) runs on the built-in runtime, whose automatic goal turns go
	through the runtime's own queue and skip all three, so then no agent gets goal tools. A
	pool that cannot be read counts as not ok (fail closed).

	``fresh`` (the sync job): drop the cached settings first and read them from the database.
	``get_cached_doc`` keeps its copy in ``frappe.local`` for the whole job, so without it a
	push running while someone saves the pool would build on the pool it read at its start."""
	from jarvis.jarvis.pool_serialize import _credential_type, _enabled_models, _subscription_upstream

	try:
		if settings is None and fresh:
			frappe.clear_document_cache(SETTINGS, SETTINGS)
		rows = _enabled_models(settings if settings is not None else frappe.get_cached_doc(SETTINGS))
		return bool(rows) and all(
			_credential_type(m) == "subscription" and _subscription_upstream(m) == CLAUDE_PLAN_PROVIDER
			for m in rows
		)
	except Exception:
		frappe.logger("jarvis.agents").warning("goal gate: model pool could not be read", exc_info=True)
		return False


# The goal gate's record of the pool on the runtime, on the Jarvis Settings Single (hidden,
# read only, no copy; written with ``frappe.db.set_single_value`` beside the pool stamps, never
# by a save: ``JarvisSettings._keep_goal_pool_fields``). In the database, so a redis restart, a
# ``bench build`` (flushdb) or an eviction cannot strip the goal tools.
PUSHED_FP = "goal_pool_pushed_fp"  # the pool admin last accepted from a push; "" in flight
APPLIED_FP = "goal_pool_applied_fp"  # the pool the runtime holds, only when all Claude plan
GOAL_POOL_FIELDS = (PUSHED_FP, APPLIED_FP)


def pool_fp(settings) -> str:
	"""A fingerprint of what the goal gate needs to know about the pool: per enabled model
	its provider, model, credential type, Claude plan upstream and base URL, in order. No
	secret goes in; a change of account inside the same plan does not move it."""
	import hashlib
	import json

	from jarvis.jarvis.pool_serialize import _credential_type, _enabled_models, _field, _subscription_upstream

	rows = []
	for m in _enabled_models(settings):
		kind = _credential_type(m)
		rows.append(
			[
				str(_field(m, "provider") or ""),
				str(_field(m, "model") or ""),
				kind,
				_subscription_upstream(m) if kind == "subscription" else "",
				str(_field(m, "base_url") or ""),
			]
		)
	return "v1:" + hashlib.sha256(json.dumps(rows).encode()).hexdigest()[:32]


def _stored(field: str) -> str:
	return frappe.db.get_single_value(SETTINGS, field, cache=False) or ""


def goal_push_starting(settings) -> dict:
	"""The fields a pool push writes BEFORE it posts: nothing is known to be accepted
	(``PUSHED_FP`` empty), and a runtime about to take another pool no longer holds the
	recorded one (``APPLIED_FP`` empty unless the push is the same pool)."""
	fields = {PUSHED_FP: ""}
	if _stored(APPLIED_FP) != pool_fp(settings):
		fields[APPLIED_FP] = ""
	return fields


def goal_push_answered(settings) -> dict:
	"""The field a pool push writes once admin answered it (it holds this pool as desired)."""
	return {PUSHED_FP: pool_fp(settings)}


def goal_pool_fields(settings, *, pushed: bool) -> dict:
	"""The goal gate fields a stamp of a converged or applied pool writes in its own write.

	``pushed``: ``settings`` is the very doc the push was built from (the pool worker, the
	inline apply): the runtime holds it. Otherwise (a reconcile, a poller, the account and
	onboarding checks, a switch) ``settings`` is read later and may be newer than the apply:
	it says "applied" only when it is the pool admin last accepted (``PUSHED_FP``), and may
	always say "not all Claude plan". Unreadable: lower (fail closed)."""
	try:
		if not goals_runtime_ok(settings):
			return {APPLIED_FP: ""}
		fp = pool_fp(settings)
		if pushed:
			return {PUSHED_FP: fp, APPLIED_FP: fp}
		return {APPLIED_FP: fp} if _stored(PUSHED_FP) == fp else {}
	except Exception:
		frappe.logger("jarvis.agents").warning("goal gate: applied pool not worked out", exc_info=True)
		return {APPLIED_FP: ""}


def forget_pool_applied() -> None:
	"""Inside a Jarvis Settings save that takes the pool off all Claude plan: the runtime is
	not known to hold an all Claude plan pool until an apply says so. Same transaction as the
	save, so a save that rolls back rolls this back. Never fails the save: the fingerprint
	check in ``pool_applied_ok`` already refuses a record of another pool, so a failed write
	here is logged, not unsafe."""
	from jarvis.chat import txn

	try:
		frappe.db.set_single_value(SETTINGS, APPLIED_FP, "", update_modified=False)
	except Exception as e:
		if txn.is_write_conflict(e):
			raise  # the save's transaction is gone: the save fails with it
		frappe.log_error(title="Jarvis: goal gate record not lowered", message=frappe.get_traceback())


def pool_applied_ok(settings=None) -> bool:
	"""The runtime is known to hold an all Claude plan pool and it is the current pool: the
	stored ``APPLIED_FP`` (read from the database now) equals the current pool's fingerprint.
	Not known or not readable is False."""
	try:
		applied = _stored(APPLIED_FP)
		if not applied:
			return False
		if settings is None:
			frappe.clear_document_cache(SETTINGS, SETTINGS)
			settings = frappe.get_cached_doc(SETTINGS)
		return applied == pool_fp(settings)
	except Exception:
		frappe.logger("jarvis.agents").warning("goal gate: applied pool not readable", exc_info=True)
		return False


def goal_tools(row, others: list[str], *, runtime_ok: bool | None = None) -> list[str]:
	"""The runtime goal tool names this agent gets (``GOAL_TOOLS``), unprefixed, for the runtime
	allowlist beside ``others`` (everything else the agent gets on the wire: its prefixed tools
	and the web names). None while the site switch is off, for a switched off agent, when the
	workspace pool is not all Claude plan (``goals_runtime_ok``; ``runtime_ok`` passes a verdict
	read once per push), for an agent pinned to a model of another provider, or when they would
	push the list past ``MAX_TOOLS`` (admin and fleet refuse more)."""
	if row is None or not cint(row.get("enabled", 1)) or not goals_on():
		return []
	pinned = (row.get("model_ref") or "").strip()
	if pinned and pinned.split("/", 1)[0] != CLAUDE_PLAN_PROVIDER:
		return []
	if not (goals_runtime_ok() if runtime_ok is None else runtime_ok):
		return []
	if len(others or ()) + len(GOAL_TOOLS) > MAX_TOOLS:
		return []
	return list(GOAL_TOOLS)


def agent_context() -> frappe._dict | None:
	"""Which agent the current call acts for, or None for an ordinary call.

	An agent session (web or channel key, parsed with ``SESSION_RE``) and a routine run
	(``frappe.flags.in_agent_routine``, with the agent's row name in
	``frappe.flags.agent_routine_agent``) both answer ``{agent, routine}``. ``agent`` is
	the row name, or None when it cannot be resolved (a malformed key, a deleted agent,
	a routine that did not say which agent): a caller must then fail closed."""
	from jarvis.tools._agent_run_ctx import get_session_key

	if frappe.flags.get("in_agent_routine"):
		name = frappe.flags.get("agent_routine_agent")
		known = isinstance(name, str) and bool(name) and frappe.db.exists(DOCTYPE, name)
		return frappe._dict(agent=name if known else None, routine=True, channel=False)
	key = get_session_key()
	if not isinstance(key, str) or not key.lower().startswith(SESSION_PREFIX):
		return None
	# A key that is not in canonical lower-case form never matches: the agent is None.
	match = SESSION_RE.match(key) if key == key.lower() else None
	name = frappe.db.get_value(DOCTYPE, {"agent_id": match.group(1)}, "name") if match else None
	return frappe._dict(agent=name, routine=False, channel=DASHBOARD_RE.fullmatch(key) is None)


def get_owned(name: str, user: str | None = None) -> frappe._dict:
	"""The agent row ``name`` if ``user`` (default: the caller) owns it, else a
	PermissionError. System Managers are not exempt: agents are owner-only in v1."""
	user = user or frappe.session.user
	row = frappe.db.get_value(DOCTYPE, name, "*", as_dict=True)
	if not row or row.owner != user:
		frappe.throw(_("This agent was not found, or it belongs to someone else."), frappe.PermissionError)
	return row


def get_usable(name: str, user: str) -> frappe._dict:
	"""The agent row ``name`` if ``user`` may use it (``access.may_use`` without the
	enabled check), else a PermissionError. The caller then runs ``refuse_unusable``,
	which says why a switched off or unsynced agent cannot run."""
	from jarvis.agents import access

	row = frappe.db.get_value(DOCTYPE, name, "*", as_dict=True) if name else None
	if not row or not access.reaches(row, user):
		frappe.throw(_("This agent was not found, or it is not shared with you."), UserAgentUnsharedError)
	return row


def is_ready(row) -> bool:
	"""Enabled, and the runtime holds its CURRENT content: every definition change
	sets Pending, and only a push that carried this exact content sets Synced."""
	return bool(cint(row.get("enabled")) and row.get("sync_status") == "Synced")


def first_sync_pending(row) -> bool:
	"""The agent is on, has never reached the runtime, and its first push is on the way (a
	new agent). Not an agent that is catching up after an edit: that one has ``synced_at``."""
	return bool(cint(row.get("enabled")) and row.get("sync_status") == "Pending" and not row.get("synced_at"))


def first_sync_pending_id(agent_id: str) -> bool:
	"""``first_sync_pending`` for an agent id, one read."""
	row = frappe.db.get_value(
		DOCTYPE, {"agent_id": agent_id}, ["enabled", "sync_status", "synced_at"], as_dict=True
	)
	return bool(row and first_sync_pending(row))


def may_wait_for_sync(row, user: str) -> bool:
	"""A new agent's OWNER may open its chat and send before the first push lands: the turn
	waits for it (``sync_gate``). Everyone else, and an edited agent, is still refused."""
	return first_sync_pending(row) and row.get("owner") == user


def sync_gate(agent_id: str) -> str:
	"""What a queued turn of this agent's chat does: ``"hold"`` (a first push is still on its
	way: leave the turn queued), ``"fail"`` (it will not be there on its own: the push failed;
	the turn ends with the error card), ``""`` (go).
	A Pending row holds only while a push is in flight or none was refused: a retryable refusal
	leaves the row Pending for the 5 minute sweep, which a waiting person should not sit out."""
	row = frappe.db.get_value(
		DOCTYPE,
		{"agent_id": agent_id},
		["enabled", "sync_status", "synced_at", "sync_error"],
		as_dict=True,
	)
	if not row or not cint(row.enabled):
		return ""  # gone or off: the send rules decide, as before
	if row.sync_status == "Synced":
		return ""
	if row.sync_status == "Failed":
		return "fail"
	if row.synced_at:
		# An edit still syncing: the old send rules apply (refuse_unusable at send).
		return ""
	from frappe.utils.background_jobs import is_job_enqueued

	from jarvis.chat import user_agent_sync as sync

	in_flight = sync.push_started() or is_job_enqueued(sync.JOB_ID)
	if not row.sync_error or row.sync_error in (sync.PUSH_AGAIN, "changed_during_sync") or in_flight:
		return "hold"
	return "fail"


def refuse_unusable(row, *, user: str | None = None) -> None:
	"""Throw when ``row`` cannot chat or run now: switched off, or its current
	content is not on the runtime (Pending or Failed). ``user``: the person asking; the owner
	of a new agent is let through while its first push is on the way (``may_wait_for_sync``)."""
	if not cint(row.enabled):
		frappe.throw(_("This agent is switched off. Turn it on to use it."), UserAgentOffError)
	if user and may_wait_for_sync(row, user):
		return
	if not is_ready(row):
		# Only a Pending agent will become ready by itself; a Failed one needs Retry sync.
		pending = row.get("sync_status") == "Pending"
		frappe.throw(
			_("This agent is not ready yet. Wait for its sync to finish, or use Retry sync."),
			UserAgentNotReadyError if pending else UserAgentUnavailableError,
		)


def mint_session(agent_id: str, user: str) -> str:
	"""Mint a session key addressing ``agent_id`` and insert its Chat Session row
	(the key -> user map ``call_tool`` resolves). Not committed. The key is created
	by the runtime on first use, like a role profile's, so the agent must be on the
	runtime already: the caller checks ``refuse_unusable`` first."""
	from jarvis.chat import device
	from jarvis.chat.entities import scrub

	if not ID_RE.fullmatch(agent_id or ""):
		frappe.throw(_("This agent has no valid id. Save it again."), UserAgentUnavailableError)
	settings = frappe.get_single(SETTINGS)
	if not settings.agent_url or not device.has_paired_token(settings):
		frappe.throw(_("Jarvis isn't connected yet. Ask your workspace admin to finish the setup."))
	key = f"agent:{agent_id}:dashboard:jarvis-chat-{scrub(user)}-{int(time.time() * 1000)}"
	frappe.get_doc(
		{
			"doctype": CHAT_SESSION,
			"session_key": key,
			"user": user,
			"chat_device_id": (settings.chat_device_id or "").strip(),
		}
	).insert(ignore_permissions=True)
	return key


def mint_for_conversation(agent_id: str, user: str) -> str:
	"""A fresh key for an existing agent chat whose session was reclaimed or
	invalidated. Refuses, rather than falling back to the main agent, when the agent
	is gone, off, or ``user`` may not use it."""
	require_enabled()
	name = frappe.db.get_value(DOCTYPE, {"agent_id": agent_id}, "name")
	if not name:
		frappe.throw(_("This agent was deleted. Start a new chat."), UserAgentDeletedError)
	refuse_unusable(get_usable(name, user))
	return mint_session(agent_id, user)


def open_conversation(row, *, agent_initiated: bool = False) -> str:
	"""Create a conversation bound to agent ``row`` for the current user (its owner,
	or a person it is shared with; the caller checked ``may_use``) and return its
	name. The session key maps to the same user as the conversation, so every tool
	call runs as that person. ``session_key`` and ``user_agent`` are permlevel 1, so
	they are written straight to the row, as the chat worker writes ``session_key``."""
	key = mint_session(row.agent_id, frappe.session.user)
	conv = frappe.get_doc(
		{
			"doctype": CONV,
			"title": (row.agent_name or "Agent")[:140],
			"status": "Active",
			"agent_initiated": 1 if agent_initiated else 0,
		}
	)
	conv.insert()
	frappe.db.set_value(
		CONV, conv.name, {"session_key": key, "user_agent": row.agent_id}, update_modified=False
	)
	if not agent_initiated:
		_warm(conv.name)
	return conv.name


def _warm(conversation: str) -> None:
	# A new or started-over thread: start the agent's session now, so the first
	# message skips the cold start (about 14 s on agents). Never block the thread.
	from jarvis.chat.new_chat_warmup import Warmup

	try:
		Warmup(conversation).start()
	except Exception:
		frappe.log_error(title="jarvis.chat.user_agents warm", message=frappe.get_traceback())


def thread_query(agent_id: str, user: str):
	"""The query for ``user``'s thread of agent ``agent_id``: the most recently active
	Active conversation they own, bound to the agent and not made by a run
	(``agent_initiated`` 0). Older extra chats made before one-thread-per-agent are
	candidates too; the newest is the thread and the rest are left alone."""
	from frappe.query_builder import Order

	c = frappe.qb.DocType(CONV)
	return (
		frappe.qb.from_(c)
		.select(c.name)
		.where(c.owner == user)
		.where(c.user_agent == agent_id)
		.where(c.agent_initiated == 0)
		.where(c.status == "Active")
		.orderby(c.last_active_at, order=Order.desc)
		.orderby(c.creation, order=Order.desc)
		.limit(1)
	)


def thread_of(agent_id: str, user: str) -> str | None:
	"""The name of ``user``'s thread of the agent, or None. One cheap read."""
	rows = thread_query(agent_id, user).run()
	return rows[0][0] if rows else None


def get_or_open_thread(row) -> tuple[str, bool]:
	"""``(conversation, created)``: the caller's thread of agent ``row``, created when
	they have none. The caller checked every gate.

	Two tabs may call this at once. The agent row is locked (``FOR UPDATE``, held to
	the end of the request) so the calls queue per agent, then the thread is read again
	with a locking read, which sees what the first call committed. Under snapshot
	isolation that locking read can lose the race with a 1020; ``txn.replay_on_conflict``
	then runs the unit again on a fresh snapshot, which finds the thread. This is the
	row-lock idiom of ``jarvis.api`` and ``txn``, not a Redis lock: a Redis lock is
	released before the request commits, so the second call could not see the thread."""
	from jarvis.chat import txn

	user = frappe.session.user

	def unit() -> tuple[str, bool]:
		frappe.db.get_value(DOCTYPE, row.name, "name", for_update=True)
		found = thread_query(row.agent_id, user).for_update().run()
		if found:
			return found[0][0], False
		return open_conversation(row), True

	return txn.replay_on_conflict(unit, label=f"agent thread {row.name}")


def archive_thread(conversation: str) -> None:
	"""Archive an agent thread (system context: the caller owns it and checked the
	gates). Its open cards stop waiting, like an archive from the chat list."""
	frappe.db.set_value(CONV, conversation, "status", "Archived", update_modified=False)
	try:
		from jarvis.chat import pending_actions

		pending_actions.cancel_for_conversation(conversation, reason="archived")
	except Exception:
		frappe.log_error(title="jarvis.agent_thread.archive_cancel_failed", message=frappe.get_traceback())


def session_prefix(agent_id: str) -> str:
	"""``agent:<agent_id>:``, the start of every session key of the agent (web and
	Telegram). Ids have a fixed length, so the closing colon keeps one id from matching
	another that starts with the same characters."""
	if not ID_RE.fullmatch(agent_id or ""):
		raise ValueError(f"not a user agent id: {agent_id!r}")
	return f"agent:{agent_id}:"


def delete_sessions_of(agent_id: str) -> int:
	"""Delete the Chat Session rows of the agent, and only its own. Returns the count."""
	prefix = session_prefix(agent_id)
	rows = frappe.db.sql_list(
		"SELECT name FROM `tabJarvis Chat Session` WHERE LEFT(session_key, %(n)s) = %(p)s",
		{"n": len(prefix), "p": prefix},
	)
	for name in rows:
		frappe.db.delete(CHAT_SESSION, {"name": name})
	return len(rows)


def cleanup_deleted_agent(agent_id: str) -> None:
	"""A deleted agent leaves nothing to talk to: archive the people's threads with it
	(open cards stop waiting) and drop its session rows. A run's chat is left as it was.
	Each step is logged and skipped on error: the delete itself must go through. Not
	committed here; ``archive_thread`` commits, as it does everywhere."""
	try:
		# system context: the owner deletes, the threads belong to everyone who used it.
		threads = frappe.get_all(
			CONV,
			filters={"user_agent": agent_id, "agent_initiated": 0, "status": "Active"},
			pluck="name",
		)
	except Exception:
		frappe.log_error(title="jarvis.agent_delete.threads_failed", message=frappe.get_traceback())
		threads = []
	for conversation in threads:
		try:
			archive_thread(conversation)
		except Exception:
			frappe.log_error(
				title="jarvis.agent_delete.archive_failed",
				message=f"{conversation}\n{frappe.get_traceback()}",
			)
	try:
		delete_sessions_of(agent_id)
	except Exception:
		frappe.log_error(title="jarvis.agent_delete.sessions_failed", message=frappe.get_traceback())


def refuse_thread_change(conv) -> None:
	"""Throw when ``conv`` is the caller's agent thread: it cannot be archived, renamed
	or shared. A normal chat costs nothing here (no agent id, no query)."""
	agent_id = bound_agent(conv)
	if not agent_id or cint(conv.get("agent_initiated")):
		return
	if thread_of(agent_id, conv.owner) != conv.name:
		return
	name = frappe.db.get_value(DOCTYPE, {"agent_id": agent_id}, "agent_name") or _("your agent")
	frappe.throw(
		_("This is your chat with {0}. It stays with the agent. Delete the agent to remove it.").format(name)
	)


def usable_agents(agent_ids, user: str) -> dict[str, frappe._dict]:
	"""``{agent_id: row}`` for the agents among ``agent_ids`` that ``user`` may reach
	(owner, or shared with them), in one read. A switched off agent still counts: the
	person has not lost it. A gone or unshared agent is missing."""
	from jarvis.agents import access

	ids = sorted({i for i in agent_ids if isinstance(i, str) and i})
	if not ids:
		return {}
	# system context: access.reaches below decides what the person may see.
	rows = frappe.get_all(
		DOCTYPE,
		filters={"agent_id": ["in", ids]},
		fields=["name", "agent_id", "agent_name", "owner", "visibility", "enabled"],
		limit_page_length=len(ids),
	)
	return {r.agent_id: r for r in rows if access.reaches(r, user)}


def bound_agent(conv) -> str | None:
	"""The agent id a conversation is bound to, or None for a normal chat. Only a
	non-empty string counts, so a stand-in conversation object reads as unbound."""
	getter = getattr(conv, "get", None)
	value = getter("user_agent") if callable(getter) else getattr(conv, "user_agent", None)
	return value if isinstance(value, str) and value else None


def agent_names(agent_ids, owner: str) -> dict[str, str]:
	"""``{agent_id: agent_name}`` for the agents ``owner`` owns among ``agent_ids``,
	in one query. An id that is gone, or is not ``owner``'s, is simply missing."""
	ids = sorted({i for i in agent_ids if isinstance(i, str) and i})
	if not ids:
		return {}
	try:
		rows = frappe.get_list(
			DOCTYPE,
			filters={"agent_id": ["in", ids], "owner": owner},
			fields=["agent_id", "agent_name"],
			limit_page_length=len(ids),
		)
	except frappe.PermissionError:
		# A cosmetic label: a user who can no longer read agents must still open the chat.
		return {}
	return {r.agent_id: r.agent_name for r in rows}


def refuse_send(conv_doc, *, count: bool = False):
	"""``send_message`` guard: a chat bound to an agent only runs while the chat's
	owner may use that agent (an unshare stops the next message). Each message is one
	run through the admission door (plan gate and the person's daily budget). The
	early guard calls it without ``count`` (``door.check``, nothing used); the caller
	calls it again with ``count=True`` where the turn is really queued and gets the
	``AdmitReceipt`` (None for a chat with no agent) to ``door.refund`` if the turn is
	still rejected."""
	from jarvis.agents import door

	agent_id = bound_agent(conv_doc)
	if not agent_id:
		return
	require_enabled()
	name = frappe.db.get_value(DOCTYPE, {"agent_id": agent_id}, "name")
	if not name:
		frappe.throw(_("This agent was deleted. Start a new chat."), UserAgentDeletedError)
	refuse_unusable(get_usable(name, conv_doc.owner), user=conv_doc.owner)
	if count:
		return door.admit(name, conv_doc.owner, kind="chat")
	door.check(name, conv_doc.owner, kind="chat")
	return None


def _teamwork():
	from jarvis.agents import teamwork

	return teamwork


def tool_refusal(session_key: str | None, user: str, tool: str) -> str | None:
	"""The ``call_tool`` limiter. None for any key that is not a user agent's (one
	string check, no query). For a user agent key (web chat or channel): a refusal
	sentence unless the flag is on, the agent exists, the session ``user`` may use it
	(``access.may_use``) and the tool is one its owner picked. The row is read fresh
	on every call, so an unshare or a switch-off stops the next call."""
	from jarvis.agents import access, channels

	key = session_key if isinstance(session_key, str) else ""
	# Case-folded prefix: the session row lookup is case-insensitive (MariaDB), so a
	# mixed-case key must not slip past as "not an agent key".
	if not key.lower().startswith(SESSION_PREFIX):
		return None
	match = SESSION_RE.match(key)
	web = DASHBOARD_RE.fullmatch(key) is not None
	from jarvis.agents import telegram_groups

	group = telegram_groups.is_group_key(key)
	if not match or key != key.lower() or not (web or group or channels.TELEGRAM_KEY_RE.fullmatch(key)):
		return "This agent session is not valid. Start a new chat with the agent."
	if not is_enabled():
		return "Custom agents are turned off on this site, so this agent cannot use tools."
	if is_paused():
		# BASE-7: the brake also cuts in mid-turn and at a Telegram card press.
		return PAUSED_TOOLS_SENTENCE
	if group and (refusal := telegram_groups.tool_refusal(key, user, normalize_tool(tool))):
		# Amendments 29: what never runs in a group, and an allowed request's limits.
		return refusal
	row = frappe.db.get_value(
		DOCTYPE,
		{"agent_id": match.group(1)},
		[
			"name",
			"owner",
			"enabled",
			"visibility",
			"tools_json",
			"memory_enabled",
			*addon_fields(),
			"ability_level",
			"computer",
			*_web_field(),
			*team_fields(),
		],
		as_dict=True,
	)
	if not row:
		return "This agent was deleted, so it cannot use tools. Start a new chat."
	if not access.reaches(row, user):
		if row.owner == user:
			return "This user cannot use agents now, so this agent cannot act for them."
		return "This agent belongs to someone else, so it cannot act for this user."
	if not cint(row.enabled):
		return "This agent is switched off, so it cannot use tools. Its owner can turn it on."
	if web and (refusal := _teamwork().read_only_refusal(key, normalize_tool(tool))):
		# Teamwork (T1, T5): the chat an asked agent answers in only reads, and never asks onward.
		return refusal
	if normalize_tool(tool) in AGENT_BUILDER_TOOLS:
		return "An agent cannot build or change agents. Ask in the main Jarvis chat instead."
	if normalize_tool(tool) in TEAM_TOOLS and not web:
		return _teamwork().NOT_HERE
	# The agent's own routines and settings: its web chat and a linked person's own Telegram chat
	# (private, or their own turn in a group; owner, 2026-12-02). Their scope checks the person.
	own_chat = (
		web
		or channels.TELEGRAM_KEY_RE.fullmatch(key)
		or (group and not telegram_groups.GRANT_KEY_RE.fullmatch(key))
	)
	if normalize_tool(tool) in ROUTINE_TOOLS and not own_chat:
		return "An agent adds routines only in its own chat in Jarvis, not here."
	if (
		normalize_tool(tool) in ROUTINE_TOOLS
		and level_of(row) == LEVEL_CUSTOM
		and addon_on(row, ADDON_ROUTINES)
		and not routines_fit(row)
	):
		return ROUTINES_NO_ROOM
	if normalize_tool(tool) in COMPUTER_TOOLS:
		# Ahead of the level sentences: the computer is its own switch, and on a channel
		# it is refused in its own words (no confirm, no take over, nobody watching).
		if not web:
			return COMPUTER_WEB_ONLY
		if not cint(row.get("computer")):
			return COMPUTER_OFF
		if not computer_on(row):
			return COMPUTER_SITE_OFF
		if not computer_fits(row):
			return COMPUTER_NO_ROOM
	if normalize_tool(tool) == "web_search":
		# Step 2 of the web: its own switch, never a pick; a read, so a channel may search too.
		from jarvis.agents import web as web_module

		if refusal := web_module.search_refusal(row):
			return refusal
		return None if web else channels.link_refusal(key, user)
	# ``recall`` is read only and answers an empty memory while the agent keeps none, so the
	# session-start warm-up of every agent session passes quietly. The runtime allowlist
	# (``effective_tools``) still hands the model the tool only while memory is on.
	name = normalize_tool(tool)
	own_tool = name in ROUTINE_TOOLS or name in SETTINGS_TOOLS
	if name != "recall" and name not in set(effective_tools(row)):
		if not web and name not in MEMORY_TOOLS and not own_tool and not is_pure_read(name):
			# On a channel the Telegram sentence wins: whatever the picks, nothing that
			# changes, sends or makes a file runs there.
			return TELEGRAM_READ_ONLY
		return _not_allowed(row, name)
	if not web:
		# A channel key (Telegram): the sender must still be linked to this user (fresh
		# read), so an unlink stops the next tool call even if a session row was left behind.
		if refusal := channels.link_refusal(key, user):
			return refusal
		# Only reads (and the person's own memory of the agent) run, unless the site and
		# this agent let a change park a Telegram card (Amendments 26: Approve / Reject
		# buttons in the person's own chat; ``telegram_cards``). The switch is read first,
		# so the agent's column is read only while it is on.
		# The routine and settings tools decide themselves: reads and run / off / stop act at once,
		# a widening change parks a Telegram card (``telegram_cards.park`` checks the switches).
		if name not in MEMORY_TOOLS and not own_tool and not is_pure_read(name):
			from jarvis.agents import telegram_cards

			# Amendments 31: an export only turns what the linked person may read into a file;
			# its file then goes to this chat (a private chat at once, a group after the
			# person's card; ``channel_files.after_tool``). Never for an allowed request.
			if name in EXPORT_TOOLS and not telegram_groups.GRANT_KEY_RE.fullmatch(key):
				return None
			if not telegram_cards.may_card(row.name, name):
				return TELEGRAM_READ_ONLY
	return None


# Said when an agent is asked for something it has no tool for (Amendments 20, T3). It never
# names a tool, and it points the person to the main Jarvis chat or the agent's settings.
NOT_SET_UP = (
	"This agent is not set up for that. The person can ask the main Jarvis chat, or change "
	"what this agent can do in its settings."
)
# A Custom agent's owner picked its abilities one by one (Amendments 21: no tool name is said).
CUSTOM_NOT_SET_UP = (
	"This agent is not set up for that. Its owner can ask the main Jarvis chat to change what it can do."
)
ROUTINES_OFF = "Routines are switched off for this agent. Its owner can switch them on, from this chat or in its settings."


def _not_allowed(row, tool: str) -> str:
	"""Why an agent may not use ``tool``, in the words of its level. A level agent never
	hears a tool name: the model repeats what it is told, so the sentence speaks the
	product's words (Amendments 15). "Can only read" is said only when the tool is one a
	"Can make changes" agent has; anything else the level lacks, and an add-on that is
	switched off, gets ``NOT_SET_UP``; the routines switch has its own sentence. A Custom
	agent hears no tool name either (Amendments 21)."""
	level = level_of(row)
	if tool in ROUTINE_TOOLS and not addon_on(row, ADDON_ROUTINES):
		return ROUTINES_OFF
	if level == LEVEL_CUSTOM:
		return CUSTOM_NOT_SET_UP
	if tool in EMAIL_TOOLS and not addon_on(row, ADDON_EMAIL):
		return EMAIL_OFF
	return NOT_SET_UP
