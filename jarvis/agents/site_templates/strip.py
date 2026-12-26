"""The strip table (templates design 3c) and the allow-list every stored template passes.

When an agent becomes a template, each field of the agent, of each routine and of each step's
settings gets one result:

- ``KEEP``: copied into the template.
- ``STRIP``: left out. Some leave one plain line in ``stripped`` (what the owner sees in U8).
- ``ASK``: copied, and offered as a question candidate (a value the person chose).
- ``PROBLEM``: copied only as a question (``{{ask.<key>}}``); a literal value is a problem, and
  ``store.save`` refuses a template with any problem.

The tables are the rules. One function per table walks it (``strip_agent``, ``strip_routine``,
``strip_params``). The snapshot is built here from STORED rows, never from model text.

``clean`` is the second, independent guard: an allow-list of keys at every level of the
snapshot. Whatever builds a snapshot, ``store.save`` passes it through ``clean`` first, so an
unknown key (a token, a chat id, a run) is dropped, never stored.

``portable_findings`` is the portable check L6 of stacks (``stacks/lint.py``), run on EVERY text
of the template. The store runs it STRICT (design D13): any finding blocks the save.
"""

from __future__ import annotations

import json
import math
import re
import unicodedata
import zoneinfo
from dataclasses import dataclass, field
from functools import lru_cache

import frappe
from frappe.query_builder import Case, Order
from frappe.utils import cint, flt

from jarvis.agents import calculations, contract, date_forms, step_registry
from jarvis.agents.stacks import lint, model, semver

AGENT = "Jarvis User Agent"
ROUTINE = "Jarvis Routine"
ROUTINE_STEP = "Jarvis Routine Step"
CONNECTOR = "Jarvis Connector"
FORMAT = 1

KEEP = "keep"
STRIP = "strip"
ASK = "ask"
PROBLEM = "problem"

# The three start kinds the builder writes (``builder.BUILDER_TRIGGERS``); any other kind
# becomes manual, with a line in ``stripped``.
TRIGGER_KINDS = ("manual", "schedule", "document_event")
# What each kept start kind carries (routine field -> snapshot trigger key).
TRIGGER_FIELDS = {
	"manual": (),
	"schedule": ("cron", "timezone", "skip_holidays", "holiday_list"),
	"document_event": ("event_doctype", "event", "event_condition"),
}


@dataclass(frozen=True)
class Rule:
	fields: tuple[str, ...]
	result: str
	# The plain line for ``stripped`` when any field of ``when`` (default: ``fields``) holds a
	# value ("" = no line). ``when`` skips fields that always hold a default.
	line: str = ""
	when: tuple[str, ...] = ()


EMAIL_LEFT_OUT = "Email is left out. Switch it on in the agent's settings."
TEAMMATES_AS_SLOTS = (
	"Teammates travel as roles ({count}), never as agents. Whoever uses the template picks who fills each."
)
STEPS_AGENT_LEFT_OUT = "A step names an agent that cannot be carried. It is left empty."
SLOT_SELF = "self"
SLOT_PREFIX = "slot:"
MAX_SLOTS = 5
MAX_ROLE = 80
SLOT_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,29}$")
SLOT_REF_RE = re.compile(r"^slot:([a-z][a-z0-9_]{0,29})$")
# The steps whose ``agent`` setting names one of the person's agents (a row name on a site).
AGENT_STEPS = ("agent.task", "agent.ask")
MAX_STACKS = 6
PRIVATE_STACKS_LEFT_OUT = (
	"{count} private stack(s) left out: only stacks everyone can use travel with a template."
)

# --------------------------------------------------------------------------- #
# the strip table (design 3c), one tuple per row
# --------------------------------------------------------------------------- #
AGENT_RULES = (
	Rule(("agent_name", "description"), KEEP),
	Rule(("instructions",), KEEP),  # the brief, after L6; chosen values become questions (S2)
	Rule(("company_notes",), STRIP, "Company notes are left out."),
	# 3c: "keep (derived again for the installer)": the installer's own level is used, so the
	# stored word is not copied. A legacy Custom agent's own tool list is (``tools_json``).
	Rule(("ability_level",), STRIP),
	Rule(("tools_json",), KEEP),  # only for a legacy Custom agent; checked again at make (S3)
	Rule(("avatar_shape", "avatar_color"), KEEP),
	Rule(("model_ref",), STRIP, "The chosen model is left out. A new agent uses the workspace default."),
	Rule(("thinking_level",), STRIP),
	Rule(("memory_enabled", "web_enabled", "files_enabled", "routines_enabled"), KEEP),
	Rule(("apps",), KEEP),  # app keys, kept as needs; the installer's own connection is used
	Rule(("apps_enabled",), STRIP),
	# W70: a made agent never sends mail until its new owner switches email on in Settings.
	Rule(("email_enabled",), STRIP, EMAIL_LEFT_OUT),
	# Kept by the app's key, never the connector record (a Personal connector is a person's
	# account). At make, dropped with a Connect line when the installer cannot use it (S3).
	Rule(("connector_actions",), KEEP),
	Rule(("money_cap",), ASK),
	# Teamwork: the list names the sharer's own agents, so it never travels by name. It becomes
	# SLOTS (a role word and a flag, ``agent.teammates``); the installer fills each slot with one of
	# their OWN agents, or leaves it empty. The mode is never carried (the installer's agent starts
	# at "Only these"); "Can be asked" is carried and only ever set on the new agent itself.
	Rule(("teammates_mode",), STRIP),
	Rule(("teammates_json",), KEEP),
	Rule(("can_be_asked",), KEEP),
	Rule(("own_skills",), KEEP),  # name, description, body; ``copied_from`` is left out
	Rule(("skills_json",), STRIP),
	# Carried as ``{id, version}`` (``agent.stacks``): the stack's id and the version the maker
	# used, never a row name. At make each is pinned again when the installer may use it. A count
	# only (F6): ``stripped`` is shown to every sharee, so it never names a stack.
	Rule(("stack_pins",), KEEP),
	Rule(
		("test_questions",),
		STRIP,
		"The test questions are left out. Jarvis writes new ones from the new owner's records.",
	),
	Rule(("visibility", "access"), STRIP, "Sharing is left out. A new agent is private.", ("access",)),
	Rule(("enabled", "is_draft"), STRIP),  # a made agent is a draft
	Rule(("agent_id", "template_id", "template_version"), STRIP),
	Rule(("allow_shell",), STRIP, "The shell is left out. It is switched on in Settings only."),
	Rule(
		(
			"telegram_enabled",
			"telegram_bot_token",
			"telegram_bot_username",
			"telegram_bot_name",
			"telegram_changes",
			"telegram_groups",
		),
		STRIP,
		"Telegram is left out. It is set up in Settings only.",
		("telegram_enabled", "telegram_bot_token", "telegram_bot_username"),
	),
	Rule(
		("allow_browser", "browser_mode", "browser_sites"),
		STRIP,
		"The web browser is left out. It is switched on in Settings only.",
		("allow_browser", "browser_sites"),
	),
	Rule(
		("computer", "computer_ask_first", "computer_in_routines", "computer_sites_mode", "computer_sites"),
		STRIP,
		"The computer is left out. It is switched on in Settings only.",
		("computer", "computer_sites"),
	),
	Rule(("sync_status", "sync_error", "sync_error_message", "synced_at"), STRIP),
	Rule(
		("work_parts", "needs_practice", "practice_json"), STRIP
	),  # the maker's own work parts and practice; a made agent practises again
	Rule(
		("suggested_routines", "routine_suggestion_state"), STRIP
	),  # the maker's own routine ideas; a made agent gets its own
	Rule(
		(
			"schedule_enabled",
			"schedule_frequency",
			"schedule_weekday",
			"schedule_day_of_month",
			"schedule_time",
			"schedule_prompt",
			"next_run_at",
		),
		STRIP,
	),
	Rule(
		("last_run_at", "last_run_status", "last_run_error", "last_run_message", "last_run_conversation"),
		STRIP,
	),
)
# Memory, chats, runs, ``Jarvis Agent Write``, saved logins and kept files are never read.

ROUTINE_RULES = (
	Rule(("title",), KEEP),
	Rule(("agent", "routine_owner"), STRIP),
	Rule(("enabled",), STRIP),  # a made routine is saved off
	Rule(("ask_first",), KEEP),  # forced on at make when the installer is not the maker (S3)
	# The owner's own allowance for outside text (routine app steps D1) and the web calls already
	# handled: never in a template, off on every routine made from one (the controller and
	# ``routine_store`` also refuse them from any values dict).
	Rule(("apps_by_itself", "outside_seen_json"), STRIP),
	Rule(("ask_on_telegram",), STRIP),  # each owner's own choice
	Rule(("deliver_to_group",), STRIP, "{title}: sending to a Telegram group is left out."),
	Rule(("needs_fix", "failed_runs", "version", "next_run_at", "trigger_state"), STRIP),
	Rule(("trigger_type",), KEEP),  # manual, schedule, document_event; other kinds become manual
	Rule(("cron",), ASK),
	Rule(("timezone", "skip_holidays"), KEEP),
	Rule(("holiday_list",), PROBLEM),  # a record name: only as a link question
	Rule(("event_doctype", "event"), KEEP),
	Rule(("event_condition",), KEEP),  # after L6; a literal value is a question candidate (S2)
	Rule(("trigger_config",), STRIP, "{title}: the app or web call start settings are left out."),
	Rule(("webhook_id", "webhook_secret_hash"), STRIP),
	Rule(("max_items", "max_model_calls"), KEEP),
	Rule(("golden_json",), STRIP),
	Rule(("steps",), KEEP),
)

# Step settings. Any setting the step's own schema lists is KEEP unless a row below says more
# (``{{today}}`` and ``{{person.*}}`` stay as they are). A setting the schema does not list is
# dropped. ``filters`` has two rows in design 3c: its numbers and dates are question
# candidates (ASK), and a literal record name in it (a link field, ``name``, ``owner``) is a
# PROBLEM (``FILTER_PROBLEMS``, ``problems_of``); an email or a person's name anywhere is also
# caught by the portable check.
PARAM_RULES = (
	Rule(("limit", "settings"), ASK),
	Rule(("filters", "only_when"), ASK),
	Rule(("to", "name"), PROBLEM),  # a fixed address or a fixed record target
	Rule(("defaults",), PROBLEM),  # only the values of link fields (a company, a person)
)
FILTER_PROBLEMS = ("filters", "only_when")
# Fields that hold a record name though the meta has no Link row for them.
_RECORD_FIELDS = ("name", "owner", "modified_by")
# Filter operators whose value is never a record name.
_NO_RECORD_OPS = ("is", "between", ">", "<", ">=", "<=", "timespan")
PROBLEM_WORDS = {
	"to": "Step {n} sends to a fixed address. Make it a question, or send to the address from a record.",
	"name": "Step {n} changes one fixed record. Make it a question.",
	"defaults": "Step {n} sets {field} to a fixed record. Make it a question.",
	"filters": "Step {n} looks for one fixed record in {field}. Make it a question.",
	"holiday_list": "{title} uses a fixed holiday list. Make it a question.",
}

# --------------------------------------------------------------------------- #
# the allow-list (``clean``): what a stored snapshot may hold, at every level
# --------------------------------------------------------------------------- #
TOP_KEYS = ("format", "agent", "skills", "routines", "questions")
AGENT_KEYS = (
	"agent_name",
	"description",
	"instructions",
	"avatar_shape",
	"avatar_color",
	"memory_enabled",
	"web_enabled",
	"files_enabled",
	"routines_enabled",
	"money_cap",
	"apps",
	"tools",
	"connector_actions",
	"stacks",
	"teammates",
	"can_be_asked",
)
STACK_KEYS = ("id", "version")
TEAMMATE_KEYS = ("slot", "role", "team")
SKILL_KEYS = ("name", "description", "body")
CONNECTOR_ACTION_KEYS = ("app", "action")
ROUTINE_KEYS = ("key", "title", "ask_first", "max_items", "max_model_calls", "trigger", "steps")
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
STEP_KEYS = ("step", "label", "out", "params")
QUESTION_KEYS = ("key", "text", "type", "default", "min", "max", "choices", "doctype", "used_in", "setting")

# A whole ``{{ask.key}}`` (the only placeholder a template may hold for a person's answer).
ASK_RE = re.compile(r"\{\{\s*ask\.([A-Za-z0-9_]+)\s*\}\}")
WHOLE_ASK_RE = re.compile(r"^\{\{\s*ask\.([A-Za-z0-9_]+)\s*\}\}$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}")
# Shapes of the values the portable check may skip (F4). Each is skipped ONLY at its own place
# in the snapshot (``SHAPES``) and only when it passes its check there; anywhere else, or when
# it fails, it is scanned like any text. Dict keys are always scanned.
APP_KEY_RE = re.compile(r"^[a-z0-9_-]{1,60}$")
TOOL_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,100}$")
ACTION_RE = re.compile(r"^[A-Za-z0-9_.-]{1,100}$")
ROUTINE_KEY_RE = re.compile(r"^r[1-9]$")
QUESTION_KEY_RE = re.compile(r"^[a-z0-9_]{1,40}$")
FIELD_RE = re.compile(r"^[a-z_][a-z0-9_]{0,63}$")
ORDER_BY_RE = re.compile(r"^[a-z_][a-z0-9_]{0,63}( (asc|desc))?(, ?[a-z_][a-z0-9_]{0,63}( (asc|desc))?)*$")
REF_RE = re.compile(r"^[a-z][a-z0-9_.]{0,79}$")
# ``used_in`` is a list of dotted places in the snapshot (``routines.r1.steps.2.params.limit``).
USED_IN_RE = re.compile(r"^[A-Za-z0-9_.]{1,160}$")
MAX_USED_IN = 20
QUESTION_TYPES = ("number", "text", "choice", "yesno", "link")
# Characters that hide inside a word: soft hyphen, zero-width, direction marks, BOM.
_INVISIBLE_RE = re.compile("[\u00ad\u180e\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff]")


# Any ``{{...}}`` span (a question, ``{{today}}``, ``{{person.x}}``): never matched as a value.
# A scanner, not ``\{\{.*?\}\}``: that regex re-reads the whole tail for every unclosed ``{{`` (quadratic).
# Same spans: from a ``{{`` to the first ``}}`` after it, so ``{{today-{{ask.k}}}}`` is
# ``{{today-{{ask.k}}`` and a stray ``}}`` is left over.
def placeholder_spans(text: str) -> list[tuple[int, int]]:
	spans, pos = [], 0
	while (start := text.find("{{", pos)) >= 0:
		close = text.find("}}", start + 2)
		if close < 0:
			break  # no ``}}`` left, so no later ``{{`` can close either
		spans.append((start, close + 2))
		pos = close + 2
	return spans


def blank_placeholders(text: str) -> str:
	"""``text`` with every placeholder span replaced by one space."""
	parts, last = [], 0
	for start, end in placeholder_spans(text):
		parts += [text[last:start], " "]
		last = end
	parts.append(text[last:])
	return "".join(parts)


# Phone versus amount (TB6): how the portable check reads a NUMBER (not a boolean).
# NUMERIC: a count or an amount (``limit``, ``money_cap``, the run caps, a filter on a Currency,
#   Float, Int, Long Int or Percent field, a default that stands only there): only a number of
#   15 or more digits (an account or card) is a finding.
# LOOSE: any other number in a step setting: a fraction or a whole number ending in 000 is an
#   amount; 10 to 14 digits is a phone.
# STRICT: a question's ``min`` / ``max`` and a default with no number place: its whole part is
#   read (``123456789012.5`` is a phone).
NUMERIC, LOOSE, STRICT = "numeric", "loose", "strict"
NUMBER_FIELD_TYPES = ("Currency", "Float", "Int", "Long Int", "Percent")
# The largest number a template may hold; a larger one, NaN or infinity is refused (store).
MAX_NUMBER = 10**18


@lru_cache(maxsize=1)
def _timezones() -> frozenset:
	return frozenset(zoneinfo.available_timezones())


def is_doctype(value) -> bool:
	return isinstance(value, str) and 0 < len(value) <= 140 and bool(frappe.db.exists("DocType", value))


def is_standard_report(value) -> bool:
	"""A report that comes with an app: another site has it too, and its name is nobody's text."""
	return (
		isinstance(value, str)
		and 0 < len(value) <= 140
		and bool(frappe.db.exists("Report", {"name": value, "is_standard": "Yes"}))
	)


def is_timezone(value) -> bool:
	return isinstance(value, str) and value in _timezones()


def is_step(value) -> bool:
	return isinstance(value, str) and step_registry.spec(value) is not None


def is_event(value) -> bool:
	from jarvis.agents import triggers

	return value in triggers.EVENTS


def _re(regex):
	return lambda value: isinstance(value, str) and bool(regex.fullmatch(value))


# Place in the snapshot ("*" = any list item) -> the check a value there must pass to be
# skipped by the portable check. The store refuses a value that fails at these places.
NUMBER_LIST_RE = re.compile(r"\A\d{1,6}(\s*,\s*\d{1,6})*\Z")
SHAPES = {
	("agent", "avatar_shape"): lambda v: v in contract.AVATAR_SHAPES,
	("agent", "avatar_color"): _re(contract.AVATAR_COLOR_RE),
	("agent", "apps", "*"): _re(APP_KEY_RE),
	("agent", "tools", "*"): _re(TOOL_RE),
	("agent", "connector_actions", "*", "app"): _re(APP_KEY_RE),
	("agent", "connector_actions", "*", "action"): _re(ACTION_RE),
	("agent", "stacks", "*", "id"): lambda v: bool(model.split_id(v)),
	("agent", "stacks", "*", "version"): lambda v: semver.is_version(v) or semver.is_range(v),
	("agent", "teammates", "*", "slot"): _re(SLOT_KEY_RE),
	("routines", "*", "key"): _re(ROUTINE_KEY_RE),
	("routines", "*", "trigger", "type"): lambda v: v in TRIGGER_KINDS,
	("routines", "*", "trigger", "timezone"): is_timezone,
	("routines", "*", "trigger", "event"): is_event,
	("routines", "*", "trigger", "event_doctype"): is_doctype,
	("routines", "*", "steps", "*", "step"): is_step,
	("routines", "*", "steps", "*", "out"): _re(step_registry.OUT_RE),
	("routines", "*", "steps", "*", "params", "doctype"): is_doctype,
	("routines", "*", "steps", "*", "params", "report"): is_standard_report,
	("routines", "*", "steps", "*", "params", "fields", "*"): _re(FIELD_RE),
	("routines", "*", "steps", "*", "params", "order_by"): _re(ORDER_BY_RE),
	("routines", "*", "steps", "*", "params", "key"): _re(FIELD_RE),
	("questions", "*", "key"): _re(QUESTION_KEY_RE),
	("questions", "*", "type"): lambda v: v in QUESTION_TYPES,
	("questions", "*", "doctype"): is_doctype,
	("questions", "*", "used_in", "*"): _re(USED_IN_RE),
}


def shape_ok(place: tuple, value) -> bool:
	"""True when ``value`` at ``place`` (keys, "*" for a list item) is a checked shape, not
	text a person wrote. A step setting ``<x>_from`` names an earlier step's output."""
	check = SHAPES.get(place)
	if check is None and len(place) == 6 and place[4] == "params" and str(place[5]).endswith("_from"):
		check = _re(REF_RE)
	return check is not None and bool(check(value))


@dataclass
class Built:
	"""What ``build`` gives the store: the snapshot and what the owner is told about it."""

	snapshot: dict
	stripped: list[str] = field(default_factory=list)
	candidates: list[dict] = field(default_factory=list)
	problems: list[dict] = field(default_factory=list)
	# The agent slots (design 6 teammates): ``{row name: slot key}`` of the maker's agent
	# itself (``self``), its teammates and every agent a step names; ``{slot key: role}``; and the
	# slots that are teammates (the rest are named by a step only).
	slot_of: dict = field(default_factory=dict)
	roles: dict = field(default_factory=dict)
	team: set = field(default_factory=set)


# --------------------------------------------------------------------------- #
# build: an agent and its routines, from the stored rows
# --------------------------------------------------------------------------- #
def build(agent: str, user: str, routines: list[str] | tuple = ()) -> Built:
	"""The snapshot of the agent ``agent`` and the routines ``routines`` (names, in this
	order), owned by ``user``. The caller has checked that ``user`` owns the agent."""
	doc = frappe.get_cached_doc(AGENT, agent)
	out = Built(snapshot={"format": FORMAT})
	rows = read_routines(agent, user, routines)
	find_slots(doc, user, rows, out)
	agent_part, skills = strip_agent(doc, out)
	out.snapshot.update({"agent": agent_part, "skills": skills, "routines": [], "questions": []})
	for n, row in enumerate(rows, start=1):
		out.snapshot["routines"].append(strip_routine(row, f"r{n}", out))
	out.problems = problems_of(out.snapshot)
	return out


def find_slots(doc, user: str, rows: list, out: Built) -> None:
	"""Fill ``out.slot_of`` / ``roles`` / ``team``: the maker's agent is ``self``; each teammate and
	each other agent a step names gets a slot named from the agent's own name (never its row name).
	Only the person's own agents get one; any other name is left out (``strip_params``)."""
	from jarvis.chat import user_agents

	team = user_agents.teammate_names(doc) if doc.get("teammates_json") else []
	named = []
	for row in rows:
		for step in row.get("steps") or []:
			if step.get("step") in AGENT_STEPS:
				params = step_registry.params_of(step)
				value = params.get("agent") if isinstance(params, dict) else None
				if isinstance(value, str) and value and value not in named:
					named.append(value)
	out.slot_of[doc.name] = SLOT_SELF
	wanted = [n for n in dict.fromkeys([*team, *named]) if n != doc.name]
	if not wanted:
		return
	table = frappe.qb.DocType(AGENT)
	found = (
		frappe.qb.from_(table)
		.select(table.name, table.agent_name)
		.where(table.name.isin(wanted) & (table.owner == user))
		.run(as_dict=True)
	)
	names = {r.name: r.agent_name for r in found}
	used = {SLOT_SELF}
	for row_name in wanted:
		if row_name not in names:
			continue
		key = slot_key(names[row_name], used)
		used.add(key)
		out.slot_of[row_name] = key
		out.roles[key] = label_text(names[row_name])[:MAX_ROLE]
		if row_name in team:
			out.team.add(key)


def slot_key(text: str, taken) -> str:
	"""A slot key from a role word: lower case letters, digits and ``_``; its own."""
	base = re.sub(r"[^a-z0-9]+", "_", fold(text or "").lower()).strip("_")[:24]
	if not base or not base[0].isalpha():
		base = "agent_" + base
	key, n = base, 2
	while key in taken or key == SLOT_SELF:
		key, n = f"{base}_{n}", n + 1
	return key[:30]


def read_routines(agent: str, user: str, names) -> list[dict]:
	"""The routines ``names`` of ``agent`` that ``user`` owns, each with its ``steps`` in
	order, in the order of ``names``. A name that is not one of them is refused."""
	names = [n for n in dict.fromkeys(names or ()) if isinstance(n, str) and n]
	if not names:
		return []
	routine, step = frappe.qb.DocType(ROUTINE), frappe.qb.DocType(ROUTINE_STEP)
	# Only the kept columns (F12); a left-out field with a ``stripped`` line is read as 1 / 0,
	# never its value (a secret hash, a run state, golden cases are never selected).
	kept = sorted({f for r in ROUTINE_RULES if r.result != STRIP for f in r.fields if f != "steps"})
	flags = sorted({f for r in ROUTINE_RULES if r.result == STRIP and r.line for f in r.when or r.fields})
	rows = (
		frappe.qb.from_(routine)
		.select(
			routine.name,
			*(routine[f] for f in kept),
			*(Case().when(routine[f].isnull() | (routine[f] == ""), 0).else_(1).as_(f) for f in flags),
		)
		.where(routine.name.isin(names))
		.where((routine.agent == agent) & (routine.routine_owner == user))
		.run(as_dict=True)
	)
	if len(rows) != len(names):
		frappe.throw(frappe._("A routine was not found on this agent."), frappe.PermissionError)
	steps = (
		frappe.qb.from_(step)
		.join(routine)
		.on(step.parent == routine.name)
		.select(step.parent, step.step_no, step.step, step.label, step.out, step.params_json)
		.where((step.parenttype == ROUTINE) & (step.parentfield == "steps"))
		.where(routine.name.isin(names))
		.orderby(step.parent)
		.orderby(step.step_no, order=Order.asc)
		.run(as_dict=True)
	)
	by_name = {r.name: {**r, "steps": []} for r in rows}
	for s in steps:
		by_name[s.parent]["steps"].append(s)
	return [by_name[n] for n in names]


def strip_agent(doc, out: Built) -> tuple[dict, list[dict]]:
	"""``(agent part, skills)`` of the snapshot, by ``AGENT_RULES``."""
	agent: dict = {}
	skills: list[dict] = []
	for rule in AGENT_RULES:
		if rule.result == STRIP:
			_strip_line(rule, doc, out)
			continue
		for name in rule.fields:
			if name == "own_skills":
				skills = [
					{"name": r.skill_name, "description": r.description or "", "body": r.body or ""}
					for r in doc.get("own_skills") or []
				]
			elif name == "tools_json":
				from jarvis.chat import user_agents

				tools = _custom_tools(doc)
				if tools is not None:
					# W72: a template never carries the mail tool (the email extra is not shown
					# or asked for by a template), so a legacy Custom pick is left out too.
					agent["tools"] = [t for t in tools if t not in user_agents.EMAIL_TOOLS]
					if len(agent["tools"]) < len(tools):
						out.stripped.append(EMAIL_LEFT_OUT)
			elif name == "apps":
				agent["apps"] = [r.app_key for r in doc.get("apps") or [] if r.app_key]
			elif name == "connector_actions":
				agent["connector_actions"] = _connector_actions(doc)
			elif name == "stack_pins":
				stacks = _stacks(doc, out)
				if stacks:
					agent["stacks"] = stacks
			elif name == "teammates_json":
				teammates = [
					{"slot": key, "role": out.roles[key], "team": key in out.team}
					for key in sorted(out.roles)
				]
				if teammates:
					agent["teammates"] = teammates
					out.stripped.append(TEAMMATES_AS_SLOTS.format(count=len(teammates)))
			elif name == "can_be_asked":
				agent["can_be_asked"] = 0 if doc.get("can_be_asked") in (0, "0", False) else 1
			elif name == "money_cap":
				agent["money_cap"] = flt(doc.get("money_cap"))
				if agent["money_cap"]:
					out.candidates.append({"where": "agent.money_cap", "value": agent["money_cap"]})
			elif name in ("memory_enabled", "web_enabled", "files_enabled", "routines_enabled"):
				agent[name] = cint(doc.get(name))
			else:
				agent[name] = doc.get(name) or ""
	return agent, skills


def strip_routine(row, key: str, out: Built) -> dict:
	"""One routine of the snapshot, by ``ROUTINE_RULES``. ``row`` has its ``steps``."""
	title = row.get("title") or ""
	routine: dict = {"key": key}
	where = f"routines.{key}"
	for rule in ROUTINE_RULES:
		if rule.result == STRIP:
			_strip_line(rule, row, out, title=title)
			continue
		for name in rule.fields:
			if name == "title":
				routine["title"] = title
			elif name == "ask_first":
				routine["ask_first"] = bool(cint(row.get("ask_first")))
			elif name in ("max_items", "max_model_calls"):
				routine[name] = cint(row.get(name))
			elif name == "steps":
				routine["steps"] = [
					strip_step(s, f"{where}.steps.{n}", out) for n, s in enumerate(row["steps"], start=1)
				]
	routine["trigger"] = _trigger(row, where, title, out)
	return routine


def _trigger(row, where: str, title: str, out: Built) -> dict:
	"""The start of a routine (the trigger rows of ``ROUTINE_RULES``)."""
	kind = row.get("trigger_type") or "manual"
	if kind not in TRIGGER_KINDS:
		out.stripped.append(f"{title}: its start ({kind}) is left out. It starts by hand.")
		return {"type": "manual"}
	trigger: dict = {"type": kind}
	for name in TRIGGER_FIELDS[kind]:
		value = row.get(name)
		if value in (None, ""):
			continue
		trigger[name] = cint(value) if name == "skip_holidays" else value
		if _rule_of(ROUTINE_RULES, name).result == ASK:
			out.candidates.append({"where": f"{where}.trigger.{name}", "value": value})
	return trigger


def strip_step(row, where: str, out: Built) -> dict:
	params = step_registry.params_of(row)
	return {
		"step": row.get("step") or "",
		"label": row.get("label") or "",
		"out": row.get("out") or "",
		"params": strip_params(row.get("step"), params if isinstance(params, dict) else {}, where, out),
	}


def strip_params(step: str, params: dict, where: str, out: Built) -> dict:
	"""A step's settings, by ``PARAM_RULES``: only the settings the step's schema lists. A
	PROBLEM setting is kept here; ``problems_of`` then refuses a literal value in it."""
	allowed = _param_names(step)
	kept: dict = {}
	for name, value in params.items():
		if name not in allowed:
			continue
		kept[name] = value
		if name == "agent" and step in AGENT_STEPS:
			kept[name] = _slot_ref(value, params, where, out)
		rule = _rule_of(PARAM_RULES, name)
		if rule is not None and rule.result == ASK:
			for value_where, leaf in _number_or_date_leaves(value, f"{where}.{name}"):
				out.candidates.append({"where": value_where, "value": leaf})
	return kept


def _slot_ref(value, params: dict, where: str, out: Built) -> str:
	"""An agent step's ``agent`` as ``slot:<key>`` (``slot:self`` for the maker's own agent). An agent
	that is not the maker's own gives an empty setting and a line: a row name never travels."""
	key = out.slot_of.get(value) if isinstance(value, str) else None
	if key:
		return SLOT_PREFIX + key
	out.stripped.append(STEPS_AGENT_LEFT_OUT)
	return ""


def problems_of(snapshot: dict) -> list[dict]:
	"""The PROBLEM rows of the strip table, on a snapshot as it would be stored: a literal
	value where only a question may stand (``{"where", "message"}`` each). Run on the snapshot
	after the questions are put in (S2), so a value that became ``{{ask.key}}`` is no problem."""
	found: list[dict] = []
	for routine in snapshot.get("routines") or []:
		where = f"routines.{routine.get('key')}"
		title = routine.get("title") or ""
		trigger = routine.get("trigger") or {}
		for name in TRIGGER_KEYS:
			rule = _rule_of(ROUTINE_RULES, name)
			value = trigger.get(name)
			if rule is not None and rule.result == PROBLEM and _is_literal(value):
				found.append(
					{"where": f"{where}.trigger.{name}", "message": PROBLEM_WORDS[name].format(title=title)}
				)
		for n, step in enumerate(routine.get("steps") or [], start=1):
			params = step.get("params") or {}
			for name, value in params.items():
				step_where = f"{where}.steps.{n}.{name}"
				if name in FILTER_PROBLEMS:
					found += [
						{
							"where": f"{step_where}.{fieldname}",
							"message": PROBLEM_WORDS["filters"].format(n=n, field=fieldname),
						}
						for fieldname in _tested_records(routine, n, name, params)
					]
					continue
				rule = _rule_of(PARAM_RULES, name)
				if rule is None or rule.result != PROBLEM:
					continue
				if name == "defaults":
					found += [
						{
							"where": f"{step_where}.{fieldname}",
							"message": PROBLEM_WORDS["defaults"].format(n=n, field=fieldname),
						}
						for fieldname in _link_defaults(params.get("doctype"), value)
					]
				elif _is_literal(value):
					found.append({"where": step_where, "message": PROBLEM_WORDS[name].format(n=n)})
	return found


# --------------------------------------------------------------------------- #
# clean: the allow-list
# --------------------------------------------------------------------------- #
def clean(snapshot) -> dict:
	"""``snapshot`` with only the allowed keys, at every level. Unknown keys are dropped;
	a list item that is not an object is dropped. Values are not judged here (``store``)."""
	snapshot = snapshot if isinstance(snapshot, dict) else {}
	agent = _only(snapshot.get("agent"), AGENT_KEYS)
	if "connector_actions" in agent:
		agent["connector_actions"] = _items(agent["connector_actions"], CONNECTOR_ACTION_KEYS)
	if "stacks" in agent:
		agent["stacks"] = _items(agent["stacks"], STACK_KEYS)
	if "teammates" in agent:
		agent["teammates"] = _items(agent["teammates"], TEAMMATE_KEYS)
	routines = []
	for routine in _items(snapshot.get("routines"), ROUTINE_KEYS):
		routine["trigger"] = _only(routine.get("trigger"), TRIGGER_KEYS)
		routine["steps"] = [_clean_step(s) for s in _items(routine.get("steps"), STEP_KEYS)]
		routines.append(routine)
	return {
		"format": FORMAT,
		"agent": agent,
		"skills": _items(snapshot.get("skills"), SKILL_KEYS),
		"routines": routines,
		"questions": _items(snapshot.get("questions"), QUESTION_KEYS),
	}


def _clean_step(step: dict) -> dict:
	allowed = _param_names(step.get("step"))
	params = step.get("params") if isinstance(step.get("params"), dict) else {}
	step["params"] = {k: v for k, v in params.items() if k in allowed}
	return step


def _only(value, keys) -> dict:
	return {k: value[k] for k in keys if k in value} if isinstance(value, dict) else {}


def _items(value, keys) -> list[dict]:
	return [_only(v, keys) for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def _param_names(step) -> frozenset:
	spec = step_registry.spec(step) if isinstance(step, str) else None
	if spec is None:
		return frozenset()  # an unknown step keeps no setting; the step check then refuses it
	return frozenset((spec.params_schema or {}).get("properties") or ())


# --------------------------------------------------------------------------- #
# the portable check (L6), on every text of a template
# --------------------------------------------------------------------------- #
def texts_of(snapshot: dict, *, name: str = "", summary: str = "") -> list[tuple[str, str]]:
	"""Every text of the template a person wrote, as ``(where, text)``: every string value
	and every dict key, except a checked shape at its own place (``shape_ok``), and every
	number (not a boolean) as the digits the phone versus amount rule reads (``number_text``)."""
	found = [("template_name", name or ""), ("summary", summary or "")]
	numbers: list[tuple[str, tuple, int | float]] = []
	_walk_texts(snapshot, "", (), found, numbers)
	texts = [(w, t) for w, t in found if isinstance(t, str) and t.strip()]
	if numbers:
		numeric = numeric_places(snapshot)
		asks = ask_places(texts)
		for where, place, value in numbers:
			text = number_text(value, _number_mode(where, place, numeric, asks))
			if text:
				texts.append((where, text))
	return texts


def _walk_texts(node, where: str, place: tuple, found: list, numbers: list | None = None) -> None:
	if isinstance(node, dict):
		for key, value in node.items():
			key_where = f"{where}.{key}" if where else str(key)
			found.append((key_where, str(key)))  # a key can hold a name too (F4)
			_walk_texts(value, key_where, (*place, key), found, numbers)
	elif isinstance(node, list):
		for n, value in enumerate(node, start=1):
			# A routine or a question is named by its key (``routines.r1``), as ``problems_of``
			# names it; anything else by its place, from 1.
			key = value.get("key") if isinstance(value, dict) else None
			_walk_texts(
				value, f"{where}.{key if isinstance(key, str) and key else n}", (*place, "*"), found, numbers
			)
	elif isinstance(node, str) and not shape_ok(place, node):
		found.append((where, node))
	elif numbers is not None and isinstance(node, int | float) and not isinstance(node, bool):
		numbers.append((where, place, node))


def number_text(value, mode: str = STRICT) -> str:
	"""The digits the portable check reads for a number, or "" (nothing to check). ``abs``
	first: a minus sign hides a phone number from the pattern. Never raises (NaN, infinity and
	a number too long to print give ""; the store refuses them, ``check_numbers``)."""
	if isinstance(value, bool) or not isinstance(value, int | float):
		return ""
	try:
		if isinstance(value, float) and not math.isfinite(value):
			return ""
		digits = str(abs(int(value)))
		fraction = isinstance(value, float) and not value.is_integer()
	except (OverflowError, ValueError):
		return ""
	if len(digits) >= 15 or mode == STRICT:
		return digits
	if mode == NUMERIC or fraction or digits.endswith("000"):
		return ""
	return digits


def _number_mode(where: str, place: tuple, numeric: set, asks: dict) -> str:
	if place[:1] == ("questions",):
		if place[-1] == "default":
			# A default may use the number context of the places its ``{{ask.key}}`` stands in.
			spots = asks.get(where.split(".")[1], []) if where.count(".") >= 2 else []
			if spots and all(whole and under(w, numeric) for w, whole in spots):
				return NUMERIC
		return STRICT
	return NUMERIC if under(where, numeric) else LOOSE


def under(where: str, prefixes) -> bool:
	"""Whether the dotted place ``where`` is one of ``prefixes`` or inside one."""
	return any(where == p or where.startswith(p + ".") for p in prefixes)


def ask_places(texts: list[tuple[str, str]]) -> dict[str, list[tuple[str, bool]]]:
	"""``{key: [(where, whole)]}``: where each ``{{ask.key}}`` really stands in ``texts`` (never
	the ``used_in`` a caller wrote), and whether it is the whole value there."""
	out: dict[str, list[tuple[str, bool]]] = {}
	for where, text in texts:
		if where.startswith("questions."):
			continue
		whole = bool(WHOLE_ASK_RE.match(text.strip()))
		for key in ASK_RE.findall(text):
			out.setdefault(key, []).append((where, whole))
	return out


def numeric_places(snapshot: dict) -> set[str]:
	"""The places that hold a count or an amount (``NUMERIC``), as dotted prefixes."""
	out = {"agent.money_cap"}
	for routine in snapshot.get("routines") or []:
		where = f"routines.{routine.get('key')}"
		out.update((f"{where}.max_items", f"{where}.max_model_calls"))
		for n, step in enumerate(routine.get("steps") or [], start=1):
			params = step.get("params") if isinstance(step.get("params"), dict) else {}
			base = f"{where}.steps.{n}.params"
			out.add(f"{base}.limit")
			for name in FILTER_PROBLEMS:
				for fieldname, _value, path in _filter_items(params.get(name)):
					meta = _meta(_filter_doctype(routine, n, name, params, fieldname))
					df = meta.get_field(fieldname) if meta and isinstance(fieldname, str) else None
					if df is not None and df.fieldtype in NUMBER_FIELD_TYPES:
						out.add(f"{base}.{name}.{path}")
	return out


def record_places(snapshot: dict) -> set[str]:
	"""The places where only a record of this site may stand (the PROBLEM rows: a holiday
	list, a step's ``to`` and ``name``, a link field in ``defaults``, a record field in
	``filters``), as dotted prefixes, whatever they hold now. A question used there keeps no
	default (H3): the new owner picks their own record."""
	out: set[str] = set()
	for routine in snapshot.get("routines") or []:
		where = f"routines.{routine.get('key')}"
		out.add(f"{where}.trigger.holiday_list")
		for n, step in enumerate(routine.get("steps") or [], start=1):
			params = step.get("params") if isinstance(step.get("params"), dict) else {}
			base = f"{where}.steps.{n}.params"
			out.update((f"{base}.to", f"{base}.name"))
			doctype = params.get("doctype")
			out.update(
				f"{base}.defaults.{f}"
				for f in _link_defaults(doctype, params.get("defaults"), fixed_only=False)
			)
			for name in FILTER_PROBLEMS:
				found = _tested_records(routine, n, name, params, paths=True)
				out.update(f"{base}.{name}.{p}" for p in found)
	return out


def leaves(node, where: str = ""):
	"""``(where, value)`` for EVERY string, number and dict key in ``node`` (shapes too), named
	as ``texts_of`` names them. Booleans and None are left out: they carry nothing."""
	if isinstance(node, dict):
		for key, value in node.items():
			key_where = f"{where}.{key}" if where else str(key)
			yield key_where, str(key)
			yield from leaves(value, key_where)
	elif isinstance(node, list):
		for n, value in enumerate(node, start=1):
			key = value.get("key") if isinstance(value, dict) else None
			yield from leaves(value, f"{where}.{key if isinstance(key, str) and key else n}")
	elif isinstance(node, str) or (isinstance(node, int | float) and not isinstance(node, bool)):
		yield where, node


def fold(text: str) -> str:
	"""``text`` as values are compared (H2, M2): ``plain_text``, then casefold."""
	return plain_text(text).casefold()


def label_text(value: str) -> str:
	"""A one-line label as it is stored: control and format characters (bidi, zero-width,
	tag characters) removed, spaces collapsed. The same strip as ``builder.clean_label``."""
	kept = "".join(
		" " if unicodedata.category(ch) == "Cc" else ch
		for ch in value
		if not unicodedata.category(ch).startswith(("Cf", "Cs", "Co", "Cn"))
	)
	return " ".join(kept.split())


def names_pattern(private_names):
	"""One pattern for the real names of the site (case-insensitive, whole words), or None."""
	names = [plain_text(n) for n in private_names or () if isinstance(n, str)]
	names = [n for n in names if len(n) >= 3]
	if not names:
		return None
	return re.compile(
		r"(?<![\w])(" + "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True)) + r")(?![\w])",
		re.IGNORECASE,
	)


def name_hits(text: str, pattern) -> list[str]:
	"""Every real name of the site in ``text`` (outside placeholders), as written there."""
	if pattern is None or not isinstance(text, str):
		return []
	plain = lint.PLACEHOLDER_RE.sub(" ", plain_text(text))
	return [m.group(1) for m in pattern.finditer(plain)]


def portable_findings(texts: list[tuple[str, str]], private_names) -> list[dict]:
	"""The L6 findings of ``texts``: a password, key or token; an email, phone, chat handle or
	record number; a real name on this site (``private_names``). One finding per text and kind."""
	names_re = names_pattern(private_names)
	out: list[dict] = []
	for where, raw in texts:
		text = plain_text(raw)
		if any(r.search(text) for r in lint._SECRET_RES):
			out.append(_finding(where, "This looks like a password, key or token. Remove it."))
		plain = lint.PLACEHOLDER_RE.sub(" ", text)
		for regex, what in (
			(lint._EMAIL_RE, "an email address"),
			(lint._PHONE_RE, "a phone number"),
			(lint._HANDLE_RE, "a chat handle or channel"),
			(lint._RECORD_ID_RE, "a record number"),
			(lint._ID_NUMBER_RE, "an account, card or chat number"),
		):
			if regex.search(plain):
				out.append(_finding(where, f"This holds {what}. A template must work for anyone: remove it."))
		match = names_re.search(plain) if names_re else None
		if match:
			out.append(
				_finding(
					where,
					f"This names {match.group(1)}, a real name on this site. Remove it, or make it a question.",
				)
			)
	return out


def plain_text(text: str) -> str:
	"""``text`` as the portable check reads it (F5): NFKC (full-width digits and letters
	become plain ones), hidden characters removed, every run of spaces, tabs, line breaks and
	no-break spaces made one space. Names of the site are read the same way."""
	text = unicodedata.normalize("NFKC", text)
	return " ".join(_INVISIBLE_RE.sub("", text).split())


def _finding(where: str, message: str) -> dict:
	return {"rule": "L6", "level": lint.ERROR, "where": where, "message": message}


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def _rule_of(rules, name: str) -> Rule | None:
	return next((r for r in rules if name in r.fields), None)


def _has_value(value) -> bool:
	if isinstance(value, list | tuple):
		return bool(value)
	if isinstance(value, int | float) and not isinstance(value, bool):
		return bool(value)
	return value not in (None, "", 0, "0", "[]", "{}")


def _strip_line(rule: Rule, row, out: Built, **words) -> None:
	if rule.line and any(_has_value(row.get(f)) for f in rule.when or rule.fields):
		out.stripped.append(rule.line.format(**{k: v or "" for k, v in words.items()}))


def _stacks(doc, out: Built) -> list[dict]:
	"""The agent's switched-on stack pins as ``{id, version}`` (the stack's id and the version it
	is pinned at; never a row name), in pin order. A template can be read by everyone it is shared
	with, so a pin travels only when every possible reader may use that stack: an Aerele stack, or a
	site stack published site-wide. A private or narrowly shared site stack is left out with a count
	only (its id and name would show to people who cannot see the stack)."""
	found, private = [], 0
	for pin in doc.get("stack_pins") or []:
		stack_id, version = pin.get("stack_id"), pin.get("version")
		if (
			pin.get("enabled") in (0, "0", False)
			or not model.split_id(stack_id)
			or not semver.is_version(version)
		):
			continue
		if stack_id in [p["id"] for p in found]:
			continue
		if not _readable_by_all(stack_id):
			private += 1
			continue
		found.append({"id": stack_id, "version": version})
	if private:
		out.stripped.append(PRIVATE_STACKS_LEFT_OUT.format(count=private))
	return found[:MAX_STACKS]


def _readable_by_all(stack_id: str) -> bool:
	"""True for an Aerele stack, or a published site stack shared with a site-wide role (the same set
	a template needs a Jarvis admin to share with, ``sharing.SITE_WIDE_ROLES``)."""
	from jarvis.agents.site_templates import sharing as template_sharing
	from jarvis.agents.stacks import aerele
	from jarvis.agents.stacks import sharing as stack_sharing

	if aerele.is_id(stack_id):
		return True
	# system context: the stack row and its access list are read for their sharing only; nothing of
	# the stack but this yes or no leaves here.
	row = frappe.db.get_value(
		stack_sharing.STACK,
		{"stack_id": stack_id},
		["name", "visibility", "status", "latest_version"],
		as_dict=True,
	)
	if (
		not row
		or row.status != stack_sharing.PUBLISHED
		or not row.latest_version
		or row.visibility != stack_sharing.SHARED
	):
		return False
	principals = frappe.get_all(
		stack_sharing.ACCESS,
		filters={"parent": row.name, "parenttype": stack_sharing.STACK, "parentfield": "access"},
		fields=["principal_type", "principal"],
	)
	return any(template_sharing.is_site_wide(p.principal_type, p.principal) for p in principals)


def _custom_tools(doc) -> list[str] | None:
	"""A legacy Custom agent's own tool list; None for an agent on the one level."""
	from jarvis.chat import user_agents

	if user_agents.level_of(doc) != user_agents.LEVEL_CUSTOM:
		return None
	return sorted(set(user_agents.picked_tools(doc.get("tools_json"))))


def _connector_actions(doc) -> list[dict]:
	rows = [r for r in doc.get("connector_actions") or [] if r.connector and r.action]
	if not rows:
		return []
	# system context: the app key of the connectors the owner's own agent names; only the key
	# (``github``) is copied, never the connector record, its scope or its owner.
	keys = dict(
		frappe.get_all(
			CONNECTOR,
			filters={"name": ["in", sorted({r.connector for r in rows})]},
			fields=["name", "key"],
			as_list=True,
		)
	)
	return [{"app": keys[r.connector], "action": r.action} for r in rows if keys.get(r.connector)]


def _meta(doctype):
	if not isinstance(doctype, str) or not doctype:
		return None
	try:
		return frappe.get_meta(doctype)
	except frappe.DoesNotExistError:
		return None


def _is_record_field(meta, fieldname) -> bool:
	if not isinstance(fieldname, str):
		return False
	if fieldname in _RECORD_FIELDS:
		return True
	df = meta.get_field(fieldname)
	return df is not None and df.fieldtype in ("Link", "Dynamic Link")


def _fixed(value) -> bool:
	"""A literal record name (or a list holding one): not a question, not filled per run."""
	if isinstance(value, list | tuple):
		return any(_fixed(v) for v in value)
	return isinstance(value, str) and _is_literal(value) and not _is_run_time(value)


def _link_defaults(doctype, defaults, prefix: str = "", fixed_only: bool = True) -> list[str]:
	"""The fields of ``defaults`` that set a link field to a fixed record (not a question),
	in child table rows too (``items.1.item_code``). ``fixed_only=False``: every link field,
	whatever it holds (``record_places``)."""
	meta = _meta(doctype)
	if meta is None or not isinstance(defaults, dict):
		return []
	found = []
	for fieldname, value in defaults.items():
		df = meta.get_field(fieldname) if isinstance(fieldname, str) else None
		if df is not None and df.fieldtype in ("Table", "Table MultiSelect") and isinstance(value, list):
			for n, row in enumerate(value, start=1):
				found += _link_defaults(df.options, row, f"{prefix}{fieldname}.{n}.", fixed_only)
		elif _is_record_field(meta, fieldname) and (_fixed(value) or not fixed_only):
			found.append(f"{prefix}{fieldname}")
	return found


def _filter_doctype(routine: dict, n: int, name: str, params: dict, fieldname=None):
	"""The record type ``fieldname`` of ``filters`` or ``only_when`` of step ``n`` belongs to: the
	step's own, or for a condition that of the read its list comes from. None when a step on the way
	made the field (an answer of the model, a looked up customer) or the list (a report, a child
	table): the record type does not know what such a field holds."""
	if name != "only_when":
		return params.get("doctype")
	steps = [s for s in (routine.get("steps") or [])[: n - 1] if isinstance(s, dict)]
	ref = params.get("input_from") or params.get("values_from")
	for _hop in steps:
		made = next((s for s in steps if isinstance(ref, str) and ref and s.get("out") == ref), None)
		before = made.get("params") if made and isinstance(made.get("params"), dict) else {}
		step = made.get("step") if made else None
		if step in step_registry.FETCH_STEPS:
			meta = _meta(before.get("doctype"))
			known = meta and (fieldname in _RECORD_FIELDS or meta.get_field(fieldname))
			return before["doctype"] if known else None
		calc = calculations.get(before.get("method")) if step == "code.method" else None
		if step not in step_registry.CHECK_STEPS and not (
			calc and calc.per_item and before.get("keep") != fieldname
		):
			return None
		ref = before.get("input_from")
	return None


def _tested_records(routine: dict, n: int, name: str, params: dict, paths: bool = False) -> list[str]:
	"""``_record_filters`` for ``filters``, and the same for ``only_when``. A field that is of no
	record type (``_filter_doctype``) cannot be asked what it holds, so every text a condition
	compares it with may name a record."""
	tests = params.get(name)
	if name != "only_when":
		return _record_filters(params, tests, paths=paths)
	found = []
	for fieldname, (op, value), path in _filter_items(tests if isinstance(tests, list) else []):
		if not isinstance(fieldname, str):
			continue
		if doctype := _filter_doctype(routine, n, name, params, fieldname):
			hit = _link_filters(doctype, {fieldname: [op, value]}, paths=paths)
		else:
			values = value if isinstance(value, list) else [value]
			hit = op not in _NO_RECORD_OPS and any(isinstance(v, str) for v in values)
			hit = hit and (paths or (_fixed(value) and not _says_no_record(value)))
		if hit:
			found.append(path if paths else fieldname)
	return found


def _filter_items(filters):
	"""``(fieldname, value, path)`` of each filter: ``{field: value}``, ``{field: [op, value]}``,
	``[[field, op, value]]`` or ``[[doctype, field, op, value]]``. ``path`` is the filter's place
	under ``filters`` (the field, or the row number from 1)."""
	if isinstance(filters, dict):
		for fieldname, value in filters.items():
			yield fieldname, value, str(fieldname)
	elif isinstance(filters, list):
		for n, f in enumerate(filters, start=1):
			if isinstance(f, list | tuple) and len(f) in (3, 4):
				yield f[-3], list(f[-2:]), str(n)


def _record_filters(params: dict, filters, paths: bool = False) -> list[str]:
	"""``_link_filters`` of a step's record type. A report's filters have no record type to ask, so
	every one may name a record (``party``, ``item_code``) unless the report declares it as a date, a
	number or a choice (``report.plain_filters``)."""
	if not params.get("report"):
		return _link_filters(params.get("doctype"), filters, paths=paths)
	from jarvis.agents.steps import report

	named = filters if isinstance(filters, dict) else {}
	plain = report.plain_filters(params["report"]) if named else set()
	return [
		str(name)
		for name, value in named.items()
		if name not in plain and (paths or (_fixed(value) and not _says_no_record(value)))
	]


def _says_no_record(value) -> bool:
	"""A record type (``party_type: Customer``) or numbers (``range: 30, 60``): the same on every site."""
	return isinstance(value, str) and (bool(NUMBER_LIST_RE.match(value)) or is_doctype(value))


def _link_filters(doctype, filters, paths: bool = False) -> list[str]:
	"""The fields of a step's ``filters`` that match a fixed record (design 3c: "filters
	literal record names, people" is a PROBLEM). ``paths=True``: the place of every filter on a
	record field, whatever it holds (``record_places``)."""
	meta = _meta(doctype)
	if meta is None:
		return []
	found = []
	for fieldname, value, path in _filter_items(filters):
		op = None
		if isinstance(value, list | tuple) and len(value) == 2 and isinstance(value[0], str):
			op, value = value[0].strip().lower(), value[1]
		if op in _NO_RECORD_OPS or not _is_record_field(meta, fieldname):
			continue
		if paths:
			found.append(path)
		elif _fixed(value) and fieldname not in found:
			found.append(fieldname)
	return found


def _is_literal(value) -> bool:
	"""A value that is set and is not a whole question placeholder."""
	return value not in (None, "") and not _is_whole_ask(value)


def _is_whole_ask(value) -> bool:
	return isinstance(value, str) and bool(WHOLE_ASK_RE.match(value.strip()))


def _is_run_time(value) -> bool:
	"""A whole ``{{today}}`` or ``{{person.x}}``: filled per run, for the installer."""
	if not isinstance(value, str):
		return False
	text = value.strip()
	if text.startswith("{{") and text.endswith("}}") and date_forms.is_date(text[2:-2].strip()):
		return True
	match = lint.WHOLE_PLACEHOLDER_RE.match(text)
	return bool(match) and match.group(1) == "person"


def _number_or_date_leaves(value, where: str):
	"""``(where, value)`` for each number and date in ``value`` (a question candidate)."""
	if isinstance(value, dict):
		for key, item in value.items():
			yield from _number_or_date_leaves(item, f"{where}.{key}")
	elif isinstance(value, list):
		for n, item in enumerate(value, start=1):
			yield from _number_or_date_leaves(item, f"{where}.{n}")
	elif isinstance(value, int | float) and not isinstance(value, bool):
		yield where, value
	elif isinstance(value, str) and _DATE_RE.match(value):
		yield where, value


def canonical(snapshot: dict) -> str:
	"""The one text form of a snapshot: what is stored, measured and summed."""
	return json.dumps(snapshot, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
