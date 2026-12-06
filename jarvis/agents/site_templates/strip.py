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
import re
from dataclasses import dataclass, field

import frappe
from frappe.query_builder import Order
from frappe.utils import cint, flt

from jarvis.agents import step_registry
from jarvis.agents.stacks import lint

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
	Rule(("memory_enabled", "web_enabled", "files_enabled", "routines_enabled"), KEEP),
	Rule(("apps",), KEEP),  # app keys, kept as needs; the installer's own connection is used
	Rule(("apps_enabled",), STRIP),
	# Kept by the app's key, never the connector record (a Personal connector is a person's
	# account). At make, dropped with a Connect line when the installer cannot use it (S3).
	Rule(("connector_actions",), KEEP),
	Rule(("money_cap",), ASK),
	Rule(("own_skills",), KEEP),  # name, description, body; ``copied_from`` is left out
	Rule(("skills_json",), STRIP),
	Rule(("stack_pins",), STRIP, "Stacks are left out: {stacks}. Add them again on the new agent."),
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
		("computer", "computer_ask_first", "computer_sites_mode", "computer_sites"),
		STRIP,
		"The computer is left out. It is switched on in Settings only.",
		("computer", "computer_sites"),
	),
	Rule(("sync_status", "sync_error", "sync_error_message", "synced_at"), STRIP),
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
# dropped. ``filters`` is KEEP with its numbers and dates offered as question candidates; a
# literal record name, person or email in it is caught by the portable check.
PARAM_RULES = (
	Rule(("limit", "settings"), ASK),
	Rule(("filters",), ASK),
	Rule(("to", "name"), PROBLEM),  # a fixed address or a fixed record target
	Rule(("defaults",), PROBLEM),  # only the values of link fields (a company, a person)
)
PROBLEM_WORDS = {
	"to": "Step {n} sends to a fixed address. Make it a question, or send to the address from a record.",
	"name": "Step {n} changes one fixed record. Make it a question.",
	"defaults": "Step {n} sets {field} to a fixed record. Make it a question.",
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
)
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
QUESTION_KEYS = ("key", "text", "type", "default", "min", "max", "choices", "doctype", "used_in")

# A whole ``{{ask.key}}`` (the only placeholder a template may hold for a person's answer).
ASK_RE = re.compile(r"\{\{\s*ask\.([A-Za-z0-9_]+)\s*\}\}")
WHOLE_ASK_RE = re.compile(r"^\{\{\s*ask\.([A-Za-z0-9_]+)\s*\}\}$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}")
# Settings that name a step's own shape, not a value a person wrote: the portable check skips
# them (a field named ``customer_name`` is not the name of a customer).
_SHAPE_KEYS = frozenset(
	{
		"step",
		"out",
		"doctype",
		"event_doctype",
		"event",
		"type",
		"timezone",
		"key",
		"fields",
		"order_by",
		"used_in",
		"avatar_shape",
		"avatar_color",
		"apps",
	}
)


@dataclass
class Built:
	"""What ``build`` gives the store: the snapshot and what the owner is told about it."""

	snapshot: dict
	stripped: list[str] = field(default_factory=list)
	candidates: list[dict] = field(default_factory=list)
	problems: list[dict] = field(default_factory=list)


# --------------------------------------------------------------------------- #
# build: an agent and its routines, from the stored rows
# --------------------------------------------------------------------------- #
def build(agent: str, user: str, routines: list[str] | tuple = ()) -> Built:
	"""The snapshot of the agent ``agent`` and the routines ``routines`` (names, in this
	order), owned by ``user``. The caller has checked that ``user`` owns the agent."""
	doc = frappe.get_cached_doc(AGENT, agent)
	out = Built(snapshot={"format": FORMAT})
	agent_part, skills = strip_agent(doc, out)
	out.snapshot.update({"agent": agent_part, "skills": skills, "routines": [], "questions": []})
	rows = read_routines(agent, user, routines)
	for n, row in enumerate(rows, start=1):
		out.snapshot["routines"].append(strip_routine(row, f"r{n}", out))
	out.problems = problems_of(out.snapshot)
	return out


def read_routines(agent: str, user: str, names) -> list[dict]:
	"""The routines ``names`` of ``agent`` that ``user`` owns, each with its ``steps`` in
	order, in the order of ``names``. A name that is not one of them is refused."""
	names = [n for n in dict.fromkeys(names or ()) if isinstance(n, str) and n]
	if not names:
		return []
	routine, step = frappe.qb.DocType(ROUTINE), frappe.qb.DocType(ROUTINE_STEP)
	fields = sorted({f for rule in ROUTINE_RULES for f in rule.fields if f != "steps"})
	rows = (
		frappe.qb.from_(routine)
		.select(routine.name, *(routine[f] for f in fields))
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
	stacks = _stack_names(doc)
	for rule in AGENT_RULES:
		if rule.result == STRIP:
			_strip_line(rule, doc, out, stacks=stacks)
			continue
		for name in rule.fields:
			if name == "own_skills":
				skills = [
					{"name": r.skill_name, "description": r.description or "", "body": r.body or ""}
					for r in doc.get("own_skills") or []
				]
			elif name == "tools_json":
				tools = _custom_tools(doc)
				if tools is not None:
					agent["tools"] = tools
			elif name == "apps":
				agent["apps"] = [r.app_key for r in doc.get("apps") or [] if r.app_key]
			elif name == "connector_actions":
				agent["connector_actions"] = _connector_actions(doc)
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
		rule = _rule_of(PARAM_RULES, name)
		if rule is not None and rule.result == ASK:
			for value_where, leaf in _number_or_date_leaves(value, f"{where}.{name}"):
				out.candidates.append({"where": value_where, "value": leaf})
	return kept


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
				rule = _rule_of(PARAM_RULES, name)
				if rule is None or rule.result != PROBLEM:
					continue
				step_where = f"{where}.steps.{n}.{name}"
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
	"""Every text of the template a person wrote, as ``(where, text)``."""
	found = [("template_name", name or ""), ("summary", summary or "")]
	_walk_texts(snapshot, "", found)
	return [(w, t) for w, t in found if isinstance(t, str) and t.strip()]


def _walk_texts(node, where: str, found: list) -> None:
	if isinstance(node, dict):
		for key, value in node.items():
			if key in _SHAPE_KEYS or (isinstance(key, str) and key.endswith("_from")):
				continue
			_walk_texts(value, f"{where}.{key}" if where else str(key), found)
	elif isinstance(node, list):
		for n, value in enumerate(node, start=1):
			# A routine or a question is named by its key (``routines.r1``), as ``problems_of``
			# names it; anything else by its place, from 1.
			key = value.get("key") if isinstance(value, dict) else None
			_walk_texts(value, f"{where}.{key if isinstance(key, str) and key else n}", found)
	elif isinstance(node, str):
		found.append((where, node))


def portable_findings(texts: list[tuple[str, str]], private_names) -> list[dict]:
	"""The L6 findings of ``texts``: a password, key or token; an email, phone, chat handle or
	record number; a real name on this site (``private_names``). One finding per text and kind."""
	names = [n.strip() for n in private_names or () if isinstance(n, str) and len(n.strip()) >= 3]
	names_re = (
		re.compile(
			r"(?<![\w])("
			+ "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True))
			+ r")(?![\w])",
			re.IGNORECASE,
		)
		if names
		else None
	)
	out: list[dict] = []
	for where, text in texts:
		if any(r.search(text) for r in lint._SECRET_RES):
			out.append(_finding(where, "This looks like a password, key or token. Remove it."))
		plain = lint.PLACEHOLDER_RE.sub(" ", text)
		for regex, what in (
			(lint._EMAIL_RE, "an email address"),
			(lint._PHONE_RE, "a phone number"),
			(lint._HANDLE_RE, "a chat handle or channel"),
			(lint._RECORD_ID_RE, "a record number"),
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


def _stack_names(doc) -> str:
	return ", ".join(r.stack_id or r.stack for r in doc.get("stack_pins") or [] if (r.stack_id or r.stack))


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


def _link_defaults(doctype, defaults) -> list[str]:
	"""The fields of ``defaults`` that set a link field to a fixed record (not a question)."""
	if not isinstance(defaults, dict) or not isinstance(doctype, str) or not doctype:
		return []
	try:
		meta = frappe.get_meta(doctype)
	except frappe.DoesNotExistError:
		return []
	found = []
	for fieldname, value in defaults.items():
		df = meta.get_field(fieldname) if isinstance(fieldname, str) else None
		if df is None or df.fieldtype not in ("Link", "Dynamic Link"):
			continue
		if _is_literal(value) and not _is_run_time(value):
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
	match = lint.WHOLE_PLACEHOLDER_RE.match(value.strip())
	return bool(match) and match.group(1) in ("today", "person")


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
