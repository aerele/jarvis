"""The step library of routines: every step a routine may use, and the save checks.

A routine is a list of typed steps. Each step names a registry entry, its params
(a JSON object checked against ``params_schema``) and an optional ``out`` name that
later steps read with ``input_from``, ``values_from`` and similar params. A param
that reads an earlier output names it as ``out`` or ``out.key`` (``context`` is what
the trigger passed: ``doctype``, ``docname``, ``event``, ``slot``).

Routine steps do not pass through ``call_tool``, so its tool limiter does not see
them. ``check_steps`` is that limiter for routines: each step maps to the tools it
calls (``StepSpec.tools``), and every one of them must be among the agent's effective
tools (its ability level, or the owner's picks for a Custom agent).
``check_steps`` runs when a routine is saved with changed steps or agent, or switched
on (``Jarvis Routine._validate_steps``), and again when a run starts or is retried.
Every execute and resume re-checks only the tools (``refused_tool``) and the run
person's access (``may_use``).

Routines are deterministic (M-102, Amendments 35): every write step names its record type,
its exact target and the exact fields it sets, and ``vague_steps`` lists, as questions for the
person, every part that is missing or comes from the model. A vague step is never saved. Writes
come last: no read or think step after the first write, so a run can prepare all its changes
before it makes one (the per-routine "Ask me first" setting, M-104, then asks once). The old
``gate.approval`` step is retired; the setting replaces it.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

import frappe
from frappe import _
from frappe.utils import cint

from jarvis.agents import checks
from jarvis.agents.steps import placeholders

MAX_STEPS = 30
OUT_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
# ``out`` or ``out.key``: what a step reads from the outputs before it.
REF_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}(\.[A-Za-z_][A-Za-z0-9_]{0,63})?$")
CONTEXT = "context"
# Params that name an earlier output (``out`` or ``out.key``).
REF_PARAMS = ("input_from", "values_from")
# Params that name a key of each item.
ITEM_KEY_PARAMS = ("name_from", "to_from", "subject_from", "body_from")
# check.rule judges one item on its own; names_and_numbers needs the think input.
ITEM_RULES = ("required_fields", "no_price_promises")
# The text of a refusal reaches the model with HTML tags stripped (``builder._plain``): no
# angle-bracket placeholder here, and the signs come last, so no ``>`` after a ``<`` follows.
BAD_RULE = (
	"Step {0} uses a check that cannot judge one item: {1}. The checks for one item are "
	"required_fields, no_price_promises, max_length:30 (any number) and keep_if with a field, a "
	"sign and a number, no spaces, for example {2}. The sign can be >, >=, <, <=."
)
# A think step whose output reaches a write step must carry one of these validators: the names
# check (the answer repeats a key of fetched records) or, for text from outside, ``found_in_text``
# (every value is in the text the run started with; only on a step that reads ``context``).
NAMES_RULE = "names_and_numbers_from_input"
FOUND_RULE = checks.FOUND_RULE
# Check steps: their output is the items of their input that passed, one to one.
CHECK_STEPS = ("check.rule", "check.exists")
# The field types that hold a number (``keep_if`` compares only these).
NUMBER_FIELD_TYPES = ("Currency", "Float", "Int", "Long Int", "Percent", "Rating", "Duration", "Check")
# check.exists: at most this many record field and item key pairs.
MAX_MATCH_PAIRS = 3
FIELD_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
REPORT_ORDER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}( (asc|desc))?$", re.IGNORECASE)

_STR = {"type": "string"}
_STRS = {"type": "array", "items": {"type": "string"}}
_OBJ = {"type": "object"}
_INT = {"type": "integer"}
_BOOL = {"type": "boolean"}


# "Only when" and "Otherwise" (``steps.when``): the steps that work on the items of a list.
_WHEN = {"only_when": {"type": "array"}, "otherwise": _BOOL}


def _params(required: tuple, **props) -> dict:
	return {"type": "object", "required": list(required), "properties": props, "additionalProperties": False}


@dataclass(frozen=True)
class StepSpec:
	"""One step type. ``kind`` is one of fetch, think, check, agent, gate, commit, notify.
	``tools`` are the agent tools the step calls (checked against the agent's list),
	``writes`` marks a step that changes ERP data, ``required_ptype`` the permission the
	run person needs on ``doctype`` (the tool checks it as that person)."""

	name: str
	kind: str
	label: str
	params_schema: dict
	out_type: str
	writes: bool = False
	required_ptype: str | None = None
	tools: tuple[str, ...] = field(default_factory=tuple)


STEPS: dict[str, StepSpec] = {
	spec.name: spec
	for spec in (
		StepSpec(
			"erp.list",
			"fetch",
			"Find records",
			_params(
				("doctype",),
				doctype=_STR,
				filters={"type": ["object", "array"]},
				fields=_STRS,
				order_by=_STR,
				limit=_INT,
			),
			"list",
			required_ptype="read",
			tools=("get_list",),
		),
		StepSpec(
			"erp.get",
			"fetch",
			"Open one record",
			_params(("doctype",), doctype=_STR, name=_STR, name_from=_STR, fields=_STRS),
			"object",
			required_ptype="read",
			tools=("get_doc",),
		),
		StepSpec(
			"erp.report",
			"fetch",
			"Run a report",
			_params(
				("report", "fields"),
				report=_STR,
				filters=_OBJ,
				fields=_STRS,
				order_by=_STR,
				limit=_INT,
			),
			"object",
			tools=("run_report",),
		),
		StepSpec(
			"think.json",
			"think",
			"Think and write",
			_params(
				("prompt", "input_from", "output_schema"),
				prompt=_STR,
				input_from=_STR,
				output_schema=_OBJ,
				validators=_STRS,
				for_each=_BOOL,
				**_WHEN,
			),
			"list",
		),
		StepSpec(
			"check.rule",
			"check",
			"Check each item",
			_params(("rule", "input_from"), rule=_STR, input_from=_STR, fields=_STRS),
			"list",
		),
		StepSpec(
			"check.exists",
			"check",
			"Skip items that have a record",
			_params(
				("input_from", "doctype", "match_from"),
				input_from=_STR,
				doctype=_STR,
				filters={"type": ["object", "array"]},
				match_from=_OBJ,
				when_found={"type": "string", "enum": ["skip", "keep"]},
			),
			"list",
			required_ptype="read",
			tools=("get_list",),
		),
		StepSpec(
			"code.method",
			"fetch",
			"Calculate",
			_params(
				("method", "input_from", "inputs", "keep"),
				method=_STR,
				input_from=_STR,
				inputs=_OBJ,
				settings=_OBJ,
				keep=_STR,
				join_from=_STR,
				**_WHEN,
			),
			"list",
		),
		StepSpec(
			"app.read",
			"fetch",
			"Read an app",
			_params(
				("app", "action", "fields"),
				app=_STR,
				action=_STR,
				args=_OBJ,
				input_from=_STR,
				args_from=_OBJ,
				items=_STR,
				fields=_STRS,
				max_chars=_INT,
			),
			"list",
			tools=("call_connector",),
		),
		StepSpec(
			"file.read",
			"fetch",
			"Read a file",
			_params((), input_from=_STR, file_key=_STR, from_record=_BOOL, max_pages=_INT, max_chars=_INT),
			"list",
			tools=("read_file",),
		),
		StepSpec(
			"erp.create_draft",
			"commit",
			"Create drafts",
			_params(
				(),
				doctype=_STR,
				values_from=_STR,
				fields=_STRS,
				defaults=_OBJ,
				rows=_OBJ,
				from_write=_OBJ,
				**_WHEN,
			),
			"list",
			writes=True,
			required_ptype="create",
			tools=("create_doc",),
		),
		StepSpec(
			"erp.update",
			"commit",
			"Update records",
			_params(
				(),
				doctype=_STR,
				name=_STR,
				name_from=_STR,
				values_from=_STR,
				fields=_STRS,
				defaults=_OBJ,
				from_write=_OBJ,
				**_WHEN,
			),
			"list",
			writes=True,
			required_ptype="write",
			tools=("update_doc",),
		),
		StepSpec(
			"erp.upsert",
			"commit",
			"Find or create records",
			_params(
				("doctype", "values_from", "key"),
				doctype=_STR,
				values_from=_STR,
				key=_OBJ,
				fields=_STRS,
				defaults=_OBJ,
				when_found={"type": "string", "enum": ["use", "update"]},
				rows=_OBJ,
				from_write=_OBJ,
				**_WHEN,
			),
			"list",
			writes=True,
			required_ptype="create",
			tools=("get_list", "create_doc"),
		),
		StepSpec(
			"app.act",
			"commit",
			"Change an app",
			_params(
				("app", "action", "input_from"),
				app=_STR,
				action=_STR,
				input_from=_STR,
				values_from=_STR,
				args=_OBJ,
				args_from=_OBJ,
				fields=_STRS,
				bound=_STR,
				**_WHEN,
			),
			"list",
			writes=True,
			tools=("call_connector",),
		),
		StepSpec(
			"erp.send_email",
			"commit",
			"Send emails",
			_params(
				(),
				input_from=_STR,
				to=_STR,
				to_from=_STR,
				subject_from=_STR,
				body_from=_STR,
				doctype=_STR,
				name=_STR,
				name_from=_STR,
				**_WHEN,
			),
			"list",
			writes=True,
			tools=("send_email",),
		),
		StepSpec(
			"agent.task",
			"agent",
			"Give an agent a task",
			_params(
				("agent", "task"),
				agent=_STR,
				task=_STR,
				input_from=_STR,
				output_schema=_OBJ,
				allow_computer=_BOOL,
				**_WHEN,
			),
			"object",
		),
		StepSpec(
			"agent.ask",
			"agent",
			"Ask an agent a question",
			_params(
				("agent", "question"), agent=_STR, question=_STR, input_from=_STR, output_schema=_OBJ, **_WHEN
			),
			"object",
		),
		StepSpec(
			"notify.owner",
			"notify",
			"Tell the owner",
			_params((), template=_STR, input_from=_STR, body_from=_STR, review_drafts=_BOOL, **_WHEN),
			"object",
		),
	)
}


def spec(name) -> StepSpec | None:
	return STEPS.get(name) if isinstance(name, str) else None


def describe() -> list[dict]:
	"""The registry for the UI: ``[{step, label, kind, params_schema}]``."""
	return [
		{"step": s.name, "label": s.label, "kind": s.kind, "params_schema": s.params_schema}
		for s in STEPS.values()
	]


def params_of(row) -> dict:
	"""A step row's params as a dict (``params_json`` text or ``params``)."""
	raw = row.get("params") if row.get("params") is not None else row.get("params_json")
	if isinstance(raw, dict):
		return raw
	if not raw or not str(raw).strip():
		return {}
	try:
		value = json.loads(raw)
	except (TypeError, ValueError):
		return None
	return value if isinstance(value, dict) else None


def ordered(rows) -> list:
	"""Step rows in run order: ``step_no``, then their place in the table."""
	return sorted(rows or [], key=lambda r: (int(r.get("step_no") or 0), int(r.get("idx") or 0)))


def check_steps(rows, *, agent: str, owner: str | None = None, open_agents: bool = False) -> None:
	"""Refuse a step list a routine cannot run, with plain sentences: a vague write step
	(``VagueSteps``, every question at once), an unknown or retired step type, bad params, an
	input that no earlier step makes, a read or think step after a write, a tool that is not on
	``agent``'s tool list, or an app step whose app is not on the agent's list. ``owner``: the
	person who saves the routine; only then is the app step's connection and action checked
	(``steps.app.check_agent``) and a fixed Warehouse or Company default of a write step is looked
	up (``_check_link_defaults``), never at a run's start (the run checks it itself)."""
	rows = ordered(rows)
	from jarvis.agents import agent_settings

	check_shape(rows, agent_settings.keys_of(agent), open_agents)
	level, picked = _agent_level_and_tools(agent)
	for n, row in enumerate(rows, start=1):
		missing = [t for t in step_tools(row) if t not in picked]
		if missing:
			frappe.throw(missing_tools_sentence(level, missing, n))
		if row.get("step") == "app.read":
			from jarvis.agents.steps import app

			app.check_agent(n, params_of(row), agent, owner)
		if row.get("step") == "app.act":
			from jarvis.agents.steps import app_act

			app_act.check_agent(n, params_of(row), agent, owner)
		if row.get("step") == "agent.task":
			from jarvis.agents.steps import agent_task

			if not (open_agents and not (params_of(row) or {}).get("agent")):
				agent_task.check_agent(n, params_of(row), agent, owner)
		if row.get("step") == "agent.ask":
			from jarvis.agents.steps import agent_ask

			if not (open_agents and not (params_of(row) or {}).get("agent")):
				agent_ask.check_agent(n, params_of(row), agent, owner)
		# Only with an owner (the save and the switch-on): a run's own check (``runner``) has none.
		if owner and (found := spec(row.get("step"))) is not None and found.writes:
			_check_link_defaults(n, params_of(row) or {}, owner)


# A fixed value of these Links is looked up when the routine is saved (BO1).
LINK_DEFAULTS = ("Warehouse", "Company")
NO_LINK = (
	"Step {0}: {1} is set to {2}, but there is no {3} with that name. Read the {3} list for the "
	"right name. Never guess one."
)
GROUP_WAREHOUSE = "Step {0}: the warehouse {1} is a group. Pick a warehouse that is not a group (is_group 0)."
OTHER_COMPANY = (
	"Step {0}: the warehouse {1} does not belong to the company this step makes its record for ({2}). "
	"Look up a Warehouse of that company with is_group 0, and use its exact name."
)


def _plain_value(value) -> str:
	"""``value`` when it is a fixed text (no run-time placeholder), else an empty text."""
	return value.strip() if isinstance(value, str) and "{{" not in value else ""


def _check_link_defaults(n: int, params: dict, owner: str) -> None:
	"""BO1 (live 2026-12-07, a Sales Order with ``set_warehouse`` "Stores - AT" of another company):
	a fixed Warehouse or Company in ``defaults`` must exist, a Warehouse must not be a group and
	must belong to the company the record is made for (the step's own ``company`` default, else the
	saving person's default company; unknown: only the first two checks). A run-time placeholder is
	not looked at. Only at save and switch-on, with an ``owner`` (``check_steps``); a run does not
	repeat it. The record is read with ``owner``'s permission: a record that is missing and one
	``owner`` may not read get the same sentence, and the company of another record is never
	named."""
	defaults = params.get("defaults")
	doctype = params.get("doctype")
	if not isinstance(defaults, dict) or not isinstance(doctype, str):
		return
	if not frappe.db.exists("DocType", doctype):
		return
	meta = frappe.get_meta(doctype)
	company = _plain_value(defaults.get("company"))
	if not company and "company" not in defaults:
		company = frappe.defaults.get_user_default("Company", owner) or ""
	wanted = []  # (key, value, link type), in the order of the defaults
	for key, value in defaults.items():
		df = meta.get_field(key)
		value = _plain_value(value)
		if df is None or df.fieldtype != "Link" or df.options not in LINK_DEFAULTS or not value:
			continue
		wanted.append((key, value, df.options))
	rows = _link_rows(wanted)
	for key, value, options in wanted:
		found = rows[options].get(value)
		if not found or not frappe.has_permission(options, "read", doc=value, user=owner):
			frappe.throw(_(NO_LINK).format(n, key, value, options))
		if options != "Warehouse":
			continue
		if cint(found.get("is_group")):
			frappe.throw(_(GROUP_WAREHOUSE).format(n, value))
		if company and found.get("company") and found.company != company:
			frappe.throw(_(OTHER_COMPANY).format(n, value, company))


def _link_rows(wanted: list) -> dict:
	"""``{link type: {name: row}}`` for the fixed values of ``wanted``: ONE read per link type
	(at most two), not one per key."""
	out = {}
	for options in {w[2] for w in wanted}:
		names = sorted({w[1] for w in wanted if w[2] == options})
		fields = ["name", "company", "is_group"] if options == "Warehouse" else ["name"]
		# system context to find the rows; the owner's read permission decides, per row, whether
		# each is answered (``_check_link_defaults``)
		rows = frappe.get_all(options, filters={"name": ["in", names]}, fields=fields)
		out[options] = {r.name: r for r in rows}
	return out


def check_shape(rows, settings=(), open_agents: bool = False) -> None:
	"""Every check of ``check_steps`` that does not depend on the agent: what a routine says,
	not who runs it. The migration patch uses it to find routines that need a clearer step.
	``settings``: the keys of the settings the agent declares (``{{settings.x}}`` may name only
	those)."""
	from jarvis.agents.steps import when

	rows = ordered(rows)
	if len(rows) > MAX_STEPS:
		frappe.throw(_("A routine can have at most {0} steps.").format(MAX_STEPS))
	_check_unique_numbers(rows)
	for n, row in enumerate(rows, start=1):
		if row.get("step") in RETIRED:
			frappe.throw(_(RETIRED[row.get("step")]).format(n))
	asks = vague_steps(rows)
	if open_agents:
		# Only the missing agent of an agent step may stay open (a routine made from a template,
		# saved off); every other question still stands.
		asks = [a for a in asks if a.get("missing") != "agent"]
	if asks:
		raise VagueSteps(asks)
	outs = {CONTEXT}
	# Outputs that come from a think step without the names check (directly or through
	# a check step): a write step may not read them.
	unchecked: set[str] = set()
	# Outputs that come from an agent's turn, and from every step that reads one: model text, never
	# a source of a change (a think step over it does not clear it, whatever its checks).
	agent_outs: set[str] = set()
	wrote = False
	for n, row in enumerate(rows, start=1):
		step = spec(row.get("step"))
		if step is None:
			frappe.throw(_("Step {0} uses an unknown step type: {1}.").format(n, row.get("step")))
		params = params_of(row)
		if params is None:
			frappe.throw(_("Step {0} has settings that are not a JSON object.").format(n))
		problems = checks.schema_errors(params, step.params_schema, "settings")
		if problems:
			frappe.throw(_("Step {0} has a wrong setting: {1}.").format(n, problems[0]))
		placeholders.check(n, step.name, params, settings)
		_check_refs(n, params, outs, step)
		when.check(n, params, rows[: n - 1])
		_check_step_specifics(n, step, params)
		if step.name == "check.exists":
			_check_exists_keys(n, params, rows[: n - 1])
		if step.name == "check.rule":
			_check_keep_if(n, params, rows[: n - 1])
		if step.name == "think.json":
			_check_think(n, params, rows[: n - 1])
		if step.name == "notify.owner":
			_check_notice_key(n, params, rows[: n - 1])
		if step.name == "code.method":
			_check_calculation(n, params, rows[: n - 1])
		if step.name == "app.read":
			from jarvis.agents.steps import app

			app.check_shape(n, params, rows[: n - 1])
		if step.name == "app.act":
			from jarvis.agents.steps import app_act

			app_act.check_shape(n, params, rows[: n - 1])
		if step.name == "file.read":
			from jarvis.agents.steps import files

			files.check_shape(n, params, rows[: n - 1])
		if step.name == "agent.task":
			from jarvis.agents.steps import agent_task

			agent_task.check_shape(n, params, rows[: n - 1])
		if step.name == "agent.ask":
			from jarvis.agents.steps import agent_ask

			agent_ask.check_shape(n, params, rows[: n - 1])
		if step.writes:
			_check_chain(n, step.name, params, rows[: n - 1])
		if params.get("rows") is not None:
			_check_rows(n, params, rows[: n - 1])
		if step.name == "erp.upsert":
			_check_upsert(n, params, rows[: n - 1])
		if wrote and step.kind in ("fetch", "think", "check", "agent"):
			frappe.throw(_(WRITES_LAST).format(n))
		if step.writes:
			wrote = True
			source = (params.get("values_from") or params.get("input_from") or "").split(".", 1)[0]
			if any(h in agent_outs for h in _ref_heads(params)):
				frappe.throw(_(AGENT_WRITE).format(n))
			if source in unchecked:
				frappe.throw(
					_(
						"Step {0} writes what a think step wrote, so that think step must use the {1} check."
					).format(n, NAMES_RULE)
				)
		out = (row.get("out") or "").strip()
		reads = (params.get("input_from") or "").split(".", 1)[0]
		tainted = step.name in AGENT_STEPS or any(h in agent_outs for h in _ref_heads(params))
		if out and tainted:
			agent_outs.add(out)
			unchecked.add(out)
		if out and (
			(step.name == "think.json" and not _checked_think(params))
			or ((step.kind == "check" or step.name == "code.method") and reads in unchecked)
		):
			unchecked.add(out)
		if out:
			if not OUT_RE.match(out) or out == CONTEXT:
				frappe.throw(
					_("Step {0} has a bad output name. Use lower case letters, digits and _.").format(n)
				)
			if out in outs:
				frappe.throw(_("Step {0} uses the output name {1} again.").format(n, out))
			outs.add(out)


class VagueSteps(frappe.ValidationError):
	"""A routine with a step that is not explicit. ``asks`` is the machine-readable list:
	``[{step, missing, ask}]``, one plain question for the person per missing part."""

	def __init__(self, asks: list[dict]):
		self.asks = asks
		lines = [a["ask"] for a in asks]
		super().__init__(_("This routine is not clear yet. {0}").format(" ".join(lines)))


WRITE_STEPS = ("erp.create_draft", "erp.update", "erp.send_email", "erp.upsert", "app.act")
# The steps that hand a task (``steps.agent_task``) or a question (``steps.agent_ask``) to an agent
# and wait for its turn. Both are taint sources: their answer is model text.
AGENT_STEPS = ("agent.task", "agent.ask")
AGENT_OUTSIDE = (
	"Step {0} gives an agent text that came from outside (a web call, an app message or a record's "
	"text). Anyone who can send that text could steer the agent. Give the agent a fixed task, or "
	"start this routine another way."
)
AGENT_WRITE = (
	"Step {0} takes records, targets or values from what an agent answered. A routine only shows an "
	"agent's answer to you or lets a think step read it. Let the agent make the change in its own "
	"chat, where you approve it."
)
FETCH_STEPS = ("erp.list", "erp.get")
# Not a fetch step: its rows are lines of a report, no records, so no change may take its target
# from them. They are the owner's own data all the same, never text from outside.
REPORT_STEP = "erp.report"
RETIRED = {
	"gate.approval": (
		"Step {0} is an old approval step, which routines no longer have. Save the routine again "
		'without it, and choose "Ask me first" to be asked before its changes.'
	)
}
WRITES_LAST = (
	"Step {0} reads or thinks after a step that changes data. Put every change at the end, after "
	"all the reads and think steps."
)
_CONTEXT_KEYS = frozenset(("doctype", "docname", "event", "slot"))
# Context keys the engine sets from a record event, never from what a caller sent.
TRUSTED_CONTEXT_KEYS = frozenset(("doctype", "docname"))


def _ref_heads(params: dict) -> set[str]:
	"""The output names a step reads through ANY reference it has: its input, the records it takes a
	target, an address or a text from, a chained write, the rows of a table, a join."""
	refs = [params.get(k) for k in (*REF_PARAMS, *ITEM_KEY_PARAMS, "join_from")]
	for key in ("from_write", "rows"):
		node = params.get(key)
		if isinstance(node, dict):
			refs.extend(node.values())
	return {r.split(".", 1)[0] for r in refs if isinstance(r, str) and REF_RE.match(r)}


def agent_outside_refusal(rows, start: str | None) -> str | None:
	"""The sentence for an agent step whose data follows text from outside (a web call, an app
	message, the text of a record event): anyone who can send it could steer an agent that may
	have the computer. Static, so it holds at save and at every start."""
	rows = ordered(rows)
	for index, row in enumerate(rows):
		if row.get("step") not in AGENT_STEPS:
			continue
		params = params_of(row) or {}
		ref = params.get("input_from")
		if ref and outside_fed(rows[:index], ref, start):
			return _(AGENT_OUTSIDE).format(row.get("step_no") or index + 1)
	return None


def vague_steps(rows) -> list[dict]:
	"""Every part of a write step that is missing or not explicit, as a question for the person:
	``[{step, missing, ask}]``. Explicit means: the record type; the items it works on (each item
	of a named earlier step); the target (a named record, or the field of the records an earlier
	step found that names it, never what the model writes); the exact fields it sets, each from a
	fixed value, a field the records have, or a named think step's answer. ``missing`` is one of
	``items``, ``doctype``, ``target``, ``fields``, ``to``, ``text`` or ``about``."""
	rows = ordered(rows)
	asks: list[dict] = []
	for n, row in enumerate(rows, start=1):
		if row.get("step") not in (*WRITE_STEPS, *AGENT_STEPS):
			continue
		params = params_of(row)
		if not isinstance(params, dict):
			continue
		if row["step"] == "agent.task":
			from jarvis.agents.steps import agent_task

			asks.extend(agent_task.vague_asks(n, params))
			continue
		if row["step"] == "agent.ask":
			from jarvis.agents.steps import agent_ask

			asks.extend(agent_ask.vague_asks(n, params))
			continue
		before = rows[: n - 1]
		_Vague(n, row["step"], params, before, asks).run()
	return asks


class _Vague:
	"""The questions for one write step (``vague_steps``)."""

	def __init__(self, n: int, step: str, params: dict, before: list, asks: list):
		self.n, self.step, self.params, self.before, self.asks = n, step, params, before, asks
		self.doctype = params.get("doctype") if isinstance(params.get("doctype"), str) else ""
		self.source = params.get("input_from" if step == "erp.send_email" else "values_from")

	def ask(self, missing: str, text: str) -> None:
		self.asks.append({"step": self.n, "missing": missing, "ask": text})

	def run(self) -> None:
		if self.step == "app.act":
			self._act()
			return
		if not self._doctype_ok():
			return
		if not isinstance(self.source, str) or not self.source.strip():
			self.ask("items", _(ASK_ITEMS).format(self.n, self._verb()))
			return
		found = item_source(self.before, self.source)
		if self.step == "erp.send_email":
			self._email(found)
		else:
			self._fields(found)
			if self.step == "erp.update":
				self._target(found, "name_from", "target")

	# parts

	def _doctype_ok(self) -> bool:
		if not self.doctype:
			self.ask("doctype", _(ASK_DOCTYPE).format(self.n, self._verb()))
			return False
		if not frappe.db.exists("DocType", self.doctype):
			self.ask("doctype", _(ASK_NO_DOCTYPE).format(self.n, self.doctype))
			return False
		return True

	def _fields(self, found: dict) -> None:
		fields = _strings(self.params.get("fields"))
		defaults = self.params.get("defaults") if isinstance(self.params.get("defaults"), dict) else {}
		chained = self.params.get("from_write") if isinstance(self.params.get("from_write"), dict) else {}
		target_key = self.params.get("name_from")
		more = chained or self.params.get("rows") or self.params.get("key")
		if not [f for f in fields if f != target_key] and not defaults and not more:
			self.ask("fields", _(ASK_FIELDS).format(self.n, self._where(found)))
			return
		meta = frappe.get_meta(self.doctype)
		for f in [*fields, *defaults, *chained]:
			if f != target_key and not meta.has_field(f):
				self.ask("fields", _(ASK_NOT_A_FIELD).format(self.n, f, self.doctype))
		keys = found.get("keys")
		for f in fields:
			if f != target_key and keys is not None and f not in keys:
				self.ask("fields", _(ASK_NOT_GIVEN).format(self.n, f, found.get("label")))

	def _act(self) -> None:
		"""``app.act``: no record type; it needs the app, the action, its items and, for each argument
		that names an address or a target, a fixed value or a field of the fetched records."""
		from jarvis.agents.steps import app_act

		source = self.params.get("input_from")
		if (
			isinstance(self.params.get("app"), str)
			and self.params["app"].strip()
			and (not isinstance(source, str) or not source.strip())
		):
			self.ask("items", _(ASK_ITEMS).format(self.n, _("change an app for")))
			return
		app_act.vague(self, item_source(self.before, source) if isinstance(source, str) else {})

	def _target(self, found: dict, param: str, missing: str) -> None:
		"""A fixed record ``name`` or the field ``param`` of the fetched record that names it."""
		if isinstance(self.params.get("name"), str) and self.params["name"].strip():
			return
		key = self.params.get(param)
		root = found.get("root")
		if not isinstance(key, str) or not key.strip():
			question = ASK_ABOUT if missing == "about" else ASK_TARGET
			self.ask(missing, _(question).format(self.n, self.doctype, self._root_words(found)))
			return
		if "." in key and _chain_producer(self.before, key) is not None:
			return  # the record an earlier write made for this item (``_check_chain``)
		if root is None or "." in key:
			self.ask(missing, _(ASK_TARGET_FROM_MODEL).format(self.n, self.doctype))
			return
		if key not in root["fields"]:
			self.ask(missing, _(ASK_TARGET_FIELD).format(self.n, self.doctype, root["no"], key))
			return
		if not _names(root["doctype"], key, self.doctype):
			self.ask(missing, _(ASK_TARGET_TYPE).format(self.n, key, root["doctype"], self.doctype))

	def _email(self, found: dict) -> None:
		from jarvis.agents.steps import plan

		to, to_from, root = self.params.get("to"), self.params.get("to_from"), found.get("root")
		if isinstance(to, str) and to.strip():
			if not plan.plain_address(to.strip()):
				self.ask("to", _(ASK_BAD_ADDRESS).format(self.n, to))
		elif not isinstance(to_from, str) or not to_from.strip():
			self.ask("to", _(ASK_TO).format(self.n, self._root_words(found)))
		elif root is None or "." in to_from or to_from not in root["fields"]:
			self.ask("to", _(ASK_TO_FROM_MODEL).format(self.n, self._root_words(found)))
		keys = found.get("keys")
		for param in ("subject_from", "body_from"):
			value = self.params.get(param)
			if not isinstance(value, str) or not value.strip():
				self.ask("text", _(ASK_TEXT).format(self.n, self._where(found)))
				break
			if keys is not None and value not in keys:
				self.ask("text", _(ASK_NOT_GIVEN).format(self.n, value, found.get("label")))
		self._target(found, "name_from", "about")

	# words

	def _verb(self) -> str:
		return {
			"erp.create_draft": _("create"),
			"erp.update": _("update"),
			"erp.send_email": _("send"),
			"erp.upsert": _("find or create"),
		}[self.step]

	def _where(self, found: dict) -> str:
		return found.get("label") or _("an earlier step")

	def _root_words(self, found: dict) -> str:
		root = found.get("root")
		return _("step {0}").format(root["no"]) if root else _("an earlier step")


ASK_ITEMS = "Step {0}: which records should it {1} for? Say which earlier step finds them."
ASK_DOCTYPE = "Step {0}: which kind of record should it {1}, for example ToDo or Sales Invoice?"
ASK_NO_DOCTYPE = "Step {0}: there is no record type called {1}. Which kind of record did you mean?"
ASK_FIELDS = (
	"Step {0}: which fields should it set, and to what? For each field say if the value is fixed, "
	"comes from the records, or is written by the model in {1}."
)
ASK_NOT_A_FIELD = "Step {0}: {2} has no field {1}. Which field did you mean?"
ASK_NOT_GIVEN = "Step {0}: {2} does not give {1}. Where should {1} come from?"
ASK_TARGET = (
	"Step {0}: which {1} should it update? Name one record, or the field of the records from {2} "
	"that names it."
)
ASK_ABOUT = "Step {0}: which {1} is the email about? Name one record, or the field of the records from {2}."
ASK_TARGET_FROM_MODEL = (
	"Step {0}: which {1} each item is cannot be told from what the model writes. Which records "
	"should a step find first, and which of their fields names the {1}?"
)
ASK_TARGET_FIELD = (
	"Step {0}: step {2} does not read the field {3}. Which field of those records names the {1}?"
)
ASK_TARGET_TYPE = "Step {0}: the field {1} of {2} does not name a {3}. Which field does?"
ASK_TO = (
	"Step {0}: which email address should it send to? Give one address, or the field of the "
	"records from {1} that holds it."
)
ASK_TO_FROM_MODEL = (
	"Step {0}: the address must not come from what the model writes. Which field of the records "
	"from {1} holds the address?"
)
ASK_BAD_ADDRESS = "Step {0}: {1} is not one plain email address. Which address should it use?"
ASK_TEXT = "Step {0}: what should the email say? Name the subject and the text, for example from {1}."


def item_source(rows_before: list, ref) -> dict:
	"""What the items of ``ref`` are, from the steps before: ``{keys, root, label}``. ``keys``:
	the keys each item has (None when unknown). ``root``: ``{no, doctype, fields}`` of the fetch
	step each item comes from one to one (through check steps and think steps that run for each
	item), else None. ``label``: "step N" of the producer."""
	head, _sep, key = (ref or "").partition(".")
	if head == CONTEXT:
		# What the trigger passed: its own keys are known; a value under a key is not a record.
		keys = None if key else set(_CONTEXT_KEYS)
		return {"keys": keys, "root": None, "label": _("the start of the run")}
	found = _producer_row(rows_before, head)
	if found is None:
		return {"keys": None, "root": None, "label": None}
	no, row = found
	params = params_of(row) or {}
	label = _("step {0}").format(no)
	step = row.get("step")
	if step in FETCH_STEPS:
		fields = set(_strings(params.get("fields"))) | {"name"}
		if key:
			return {"keys": None, "root": None, "label": label}
		root = {"no": no, "doctype": params.get("doctype"), "fields": fields}
		return {"keys": fields, "root": root, "label": label}
	if step == REPORT_STEP:
		fields = set(_strings(params.get("fields")))
		keys = {"": {"rows", "totals", "count"}, "rows": fields, "totals": fields}.get(key)
		return {"keys": keys, "root": None, "label": label}
	if step == "file.read":
		# One item with fixed keys; the text is no record of the site (no root).
		return {"keys": None if key else set(FILE_READ_KEYS), "root": None, "label": label}
	if step == "app.read":
		# The kept fields are the keys; an app's answer is no record of the site (no root).
		return {"keys": None if key else set(_strings(params.get("fields"))), "root": None, "label": label}
	if step in CHECK_STEPS and not key:
		return {**item_source(rows_before[: no - 1], params.get("input_from")), "label": label}
	if step == "code.method" and not key:
		return _calculation_source(rows_before, no, params, label)
	if step == "think.json":
		return _think_source(rows_before, no, params, key, label)
	return {"keys": None, "root": None, "label": label}


def _strings(value) -> list[str]:
	return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


def _producer_row(rows: list, out: str):
	for no, row in enumerate(rows, start=1):
		if (row.get("out") or "").strip() == out:
			return no, row
	return None


def _think_source(rows_before: list, no: int, params: dict, key: str, label: str) -> dict:
	schema = params.get("output_schema") if isinstance(params.get("output_schema"), dict) else {}
	props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
	if key:
		inner = props.get(key) if isinstance(props.get(key), dict) else {}
		items = inner.get("items") if isinstance(inner.get("items"), dict) else {}
		keys = set((items.get("properties") or {}).keys()) or None
		return {"keys": keys, "root": None, "label": label}
	keys = set(props.keys()) or None
	root = None
	if params.get("for_each"):
		root = item_source(rows_before[: no - 1], params.get("input_from")).get("root")
	return {"keys": keys, "root": root, "label": label}


def _names(source_doctype: str | None, key: str, doctype: str) -> bool:
	"""True when ``key`` of a ``source_doctype`` record names a ``doctype`` record: its own
	``name`` (same type), or a Link to that type (a Dynamic Link is taken at its word)."""
	if not source_doctype:
		return False
	if key == "name":
		return source_doctype == doctype
	df = frappe.get_meta(source_doctype).get_field(key)
	if not df:
		return False
	if df.fieldtype == "Link":
		return df.options == doctype
	return df.fieldtype == "Dynamic Link"


def refused_tool(rows, agent: str) -> str | None:
	"""The first tool a step needs that the agent does not have now, or None."""
	picked = agent_tools(agent)
	for row in ordered(rows):
		for tool in step_tools(row):
			if tool not in picked:
				return tool
	return None


def step_tools(row) -> tuple[str, ...]:
	"""The agent tools one saved step calls: its type's, plus a calculation's own (a lookup
	reads with ``get_list``)."""
	from jarvis.agents import calculations

	step = spec(row.get("step"))
	if step is None:
		return ()
	if step.name == "erp.upsert" and (params_of(row) or {}).get("when_found") == "update":
		return (*step.tools, "update_doc")
	if step.name != "code.method":
		return step.tools
	calc = calculations.get((params_of(row) or {}).get("method"))
	return calc.tools if calc else ()


def agent_tools(agent: str) -> set[str]:
	"""The agent's effective tools (its ability level, or the owner's picks for a Custom
	agent), read fresh."""
	return _agent_level_and_tools(agent)[1]


def agent_level(agent: str) -> str:
	"""The agent's ability level, read fresh (Custom for a missing agent)."""
	return _agent_level_and_tools(agent)[0]


def missing_tools_sentence(level: str, missing: list[str], step_no: int | None = None) -> str:
	"""Why a routine cannot use ``missing`` on an agent of ``level``. A level agent hears
	about its level; a Custom agent hears which tool to add."""
	from jarvis.chat import user_agents

	if level != user_agents.LEVEL_CUSTOM and set(missing) <= set(user_agents.EMAIL_TOOLS):
		# W70: the one missing tool is the email extra's, so say which switch to turn on.
		return _(user_agents.EMAIL_OFF)
	if level != user_agents.LEVEL_CUSTOM:
		return _(
			"This agent is not set up for what this routine does. Make the routine in the main Jarvis chat instead."
		)
	if step_no is None:
		return _("This routine needs the {0} tool, which the agent no longer has.").format(", ".join(missing))
	return _("Step {0} needs the {1} tool. Add it to the agent first.").format(step_no, ", ".join(missing))


def _agent_level_and_tools(agent: str) -> tuple[str, set[str]]:
	from jarvis.chat import user_agents

	row = (
		frappe.db.get_value(
			user_agents.DOCTYPE,
			agent,
			["tools_json", "ability_level", "memory_enabled", *user_agents.addon_fields()],
			as_dict=True,
		)
		if agent
		else None
	)
	if not row:
		return user_agents.LEVEL_CUSTOM, set()
	return user_agents.level_of(row), set(user_agents.effective_tools(row))


def _check_written_fields(n: int, params: dict) -> None:
	from jarvis.agents.steps import plan

	system = [
		f for f in [*(params.get("fields") or []), *(params.get("defaults") or {})] if plan.is_system_field(f)
	]
	if system:
		frappe.throw(_("Step {0} cannot set the system field {1}.").format(n, system[0]))
	for key, value in (params.get("defaults") or {}).items():
		if not isinstance(value, str | int | float | bool | type(None)):
			frappe.throw(
				_("Step {0} has a fixed value for {1} that is not plain text or a number.").format(n, key)
			)
		if isinstance(value, str) and ("<" in value or ">" in value):
			frappe.throw(_("Step {0} has a fixed value for {1} with < or >. Remove them.").format(n, key))
		if isinstance(value, str) and len(value) > plan.FIELD_MAX:
			frappe.throw(
				_("Step {0} has a fixed value for {1} over {2} characters.").format(n, key, plan.FIELD_MAX)
			)


def _check_refs(n: int, params: dict, outs: set, step: StepSpec | None = None) -> None:
	# ``notify.owner`` reads the text it sends from an earlier output (``out.key``).
	refs = REF_PARAMS + (("body_from",) if step is not None and step.name == "notify.owner" else ())
	for key in refs:
		ref = params.get(key)
		if ref is None:
			continue
		if not REF_RE.match(ref) or ref.split(".", 1)[0] not in outs:
			frappe.throw(_("Step {0} reads {1}, but no step before it makes that output.").format(n, ref))
	for ref in (
		(params.get("from_write") or {}).values() if isinstance(params.get("from_write"), dict) else ()
	):
		if not isinstance(ref, str) or not REF_RE.match(ref) or ref.split(".", 1)[0] not in outs:
			frappe.throw(_("Step {0} reads {1}, but no step before it makes that output.").format(n, ref))
	name_from = params.get("name_from")
	if isinstance(name_from, str) and "." in name_from:
		if not REF_RE.match(name_from) or name_from.split(".", 1)[0] not in outs:
			frappe.throw(
				_("Step {0} reads {1}, but no step before it makes that output.").format(n, name_from)
			)


def _check_unique_numbers(rows: list) -> None:
	"""Two steps with one number would share their committed keys and resume point."""
	seen = set()
	for row in rows:
		number = int(row.get("step_no") or 0) or int(row.get("idx") or 0)
		if number in seen:
			frappe.throw(_("Two steps have the number {0}. Give each step its own number.").format(number))
		seen.add(number)


def _check_step_specifics(n: int, step: StepSpec, params: dict) -> None:
	doctype = params.get("doctype")
	if doctype is not None and not frappe.db.exists("DocType", doctype):
		frappe.throw(_("Step {0} names a document type that does not exist: {1}.").format(n, doctype))
	if step.name in FETCH_STEPS:
		fields = params.get("fields") or []
		if not fields or any("*" in f for f in fields):
			frappe.throw(_("Step {0} must list the fields it reads, by name.").format(n))
	if step.name == REPORT_STEP:
		_check_report(n, params)
	if step.writes and step.name not in ("erp.send_email", "app.act"):
		_check_written_fields(n, params)
	words = params.get("template") or params.get("body_from") or params.get("review_drafts")
	if step.name == "notify.owner" and not words:
		frappe.throw(_("Step {0} needs the words to send, or the output that holds them.").format(n))
	if step.name == "erp.get" and not (params.get("name") or params.get("name_from")):
		frappe.throw(_("Step {0} needs the record name, or the output that holds it.").format(n))
	if step.name == "think.json":
		bad = [v for v in params.get("validators") or [] if not checks.rule_ok(v)]
		if bad:
			frappe.throw(_("Step {0} uses an unknown check: {1}.").format(n, bad[0]))
	if step.name == "check.exists":
		_check_exists(n, params)
	if step.name == "check.rule":
		rule = params.get("rule")
		if not (
			rule in ITEM_RULES
			or (checks.rule_ok(rule) and rule.startswith("max_length:"))
			or checks.parse_keep_if(rule)
		):
			shown = str(rule).replace("<", " less than ").replace(">", " more than ")
			frappe.throw(_(BAD_RULE).format(n, shown, checks.KEEP_IF_EXAMPLE))
	for key in ITEM_KEY_PARAMS:
		value = params.get(key)
		if value is not None and not REF_RE.match(value):
			frappe.throw(_("Step {0} has a bad field name in {1}.").format(n, key))


def _check_report(n: int, params: dict) -> None:
	from jarvis.agents.steps import report

	if problem := report.problem(params.get("report")):
		frappe.throw(_("Step {0}: {1}").format(n, problem))
	fields = params.get("fields") or []
	if not fields or not all(FIELD_RE.match(f) for f in fields):
		frappe.throw(_("Step {0} must list the report columns it reads, by name.").format(n))
	order_by = params.get("order_by")
	if order_by and not REPORT_ORDER_RE.match(order_by):
		frappe.throw(_("Step {0}: order_by is one column and asc or desc.").format(n))


NOT_A_NUMBER_FIELD = (
	"Step {0}: {1} of {2} is not a number (it is {3}), so {4} cannot compare it. "
	"Judge a number field instead, or make one with a Calculate step."
)
KEEP_IF_NO_KEY = (
	"Step {0}: {1} does not give {2}, so {3} cannot judge it. Send this step again with a "
	"field {1} gives ({4}), or add a Calculate step before it that makes {2} (code.method with "
	"keep {2}), then use {3} with the same field."
)


def _check_keep_if(n: int, params: dict, before: list) -> None:
	"""``check.rule`` with ``keep_if:<field><op><number>``: the field is one the items of the input
	have (a read field or a key a calculation made) and, where the steps before say what it is,
	a number. Unknown items are let through; the run sets aside an item that has no number."""
	from jarvis.agents import calculations

	rule = params.get("rule")
	parsed = checks.parse_keep_if(rule)
	if parsed is None:
		return
	field = parsed[0]
	found = item_source(before, params.get("input_from"))
	keys = found.get("keys")
	if keys is not None and field not in keys:
		shown = ", ".join(sorted(k for k in keys if isinstance(k, str))[:12]) or "-"
		frappe.throw(
			_(KEEP_IF_NO_KEY).format(n, found.get("label") or _("an earlier step"), field, rule, shown)
		)
	kind = _field_kind(before, params.get("input_from"), field, calculations)
	if kind:
		frappe.throw(_(NOT_A_NUMBER_FIELD).format(n, field, kind[0], kind[1], rule))


def _field_kind(rows_before: list, ref, field: str, calculations) -> tuple[str, str] | None:
	"""``(where, what)`` when the steps before say ``field`` of the items of ``ref`` is NOT a
	number: a read field that is not a number field, or a calculation that answers with records.
	None when it is a number or nothing is known."""
	for _hop in range(len(rows_before) + 1):
		head, _sep, key = (ref or "").partition(".")
		found = _producer_row(rows_before, head)
		if found is None or key:
			return None
		row = found[1]
		params = params_of(row) or {}
		step = row.get("step")
		if step in FETCH_STEPS:
			return _fetch_field_kind(params.get("doctype"), field)
		if step == "code.method":
			calc = calculations.get(params.get("method"))
			if params.get("keep") == field:
				if calc is not None and calc.returns not in ("number", "rows"):
					return (_("the calculation {0}").format(calc.name), _("a record name"))
				return None
			if calc is None or not calc.per_item:
				return None
		elif step not in CHECK_STEPS:
			return None
		ref = params.get("input_from")
	return None


def _fetch_field_kind(doctype, field: str) -> tuple[str, str] | None:
	if not isinstance(doctype, str) or not frappe.db.exists("DocType", doctype):
		return None
	df = frappe.get_meta(doctype).get_field(field)
	if df is None or df.fieldtype in NUMBER_FIELD_TYPES:
		return None
	return (doctype, df.fieldtype)


def _check_exists(n: int, params: dict) -> None:
	"""``check.exists``: a record type that is not a table inside another record, and at most
	``MAX_MATCH_PAIRS`` pairs of a field of that record type and a key of each item."""
	doctype = params.get("doctype")
	if frappe.get_meta(doctype).istable:
		frappe.throw(
			_("Step {0} cannot look up {1}: it is a table inside another record.").format(n, doctype)
		)
	pairs = params.get("match_from")
	if not pairs or len(pairs) > MAX_MATCH_PAIRS:
		frappe.throw(
			_("Step {0} must match 1 to {1} fields of {2} with the items.").format(
				n, MAX_MATCH_PAIRS, doctype
			)
		)
	meta = frappe.get_meta(doctype)
	for fieldname, key in pairs.items():
		if not FIELD_RE.match(fieldname) or not (fieldname == "name" or meta.has_field(fieldname)):
			frappe.throw(_("Step {0}: {1} has no field {2}.").format(n, doctype, fieldname))
		if not isinstance(key, str) or not FIELD_RE.match(key):
			frappe.throw(_("Step {0} has a bad item key for {1}.").format(n, fieldname))


def _check_exists_keys(n: int, params: dict, before: list) -> None:
	"""Each item key ``match_from`` reads must be one the items have, when that is known."""
	found = item_source(before, params.get("input_from"))
	keys = found.get("keys")
	for key in (params.get("match_from") or {}).values():
		if keys is not None and key not in keys:
			frappe.throw(_(ASK_NOT_GIVEN).format(n, key, found.get("label") or _("an earlier step")))


def _checked_think(params: dict) -> bool:
	"""True when a think step carries a check that lets a write use its answer."""
	return any(rule in (params.get("validators") or []) for rule in (NAMES_RULE, FOUND_RULE))


def _check_think(n: int, params: dict, before: list) -> None:
	"""``think.json``: ``output_schema`` is the full JSON Schema of an object (a short form such
	as ``{text: string}`` shows the model no keys and checks nothing, so ``summary.text`` is
	empty), and the names check is used only on an answer that repeats a key of its input
	(``checks._names_and_numbers`` matches each record to an input item by a shared key: with
	none it fails on every run)."""
	schema = params.get("output_schema") or {}
	if schema and "type" not in schema and "properties" not in schema:
		bare = [k for k, v in schema.items() if isinstance(v, str)]
		key = bare[0] if bare else "text"
		full = f"{{type: object, required: [{key}], properties: {{{key}: {{type: string}}}}}}"
		frappe.throw(
			_("Step {0} has output_schema in short form. Write it in full, for example {1}.").format(n, full)
		)
	kind = schema.get("type")
	if kind is not None and "object" not in (kind if isinstance(kind, list) else [kind]):
		frappe.throw(_("Step {0} must answer with an object: give output_schema type object.").format(n))
	props = schema.get("properties")
	if props is not None and (
		not isinstance(props, dict) or not all(isinstance(v, dict) for v in props.values())
	):
		frappe.throw(
			_(
				"Step {0} has output_schema properties in short form. Give each key a schema, such as {1}."
			).format(n, "{type: string}")
		)
	if NAMES_RULE in (params.get("validators") or []) and props:
		_check_names_rule(n, params, props, before)
	if FOUND_RULE in (params.get("validators") or []) and not _context_only(before, params.get("input_from")):
		frappe.throw(
			_(
				"Step {0} uses the check {1}, which judges a text the run started with. Give it input "
				"from the run's own context (a web call's or an app message's data), not from another step."
			).format(n, FOUND_RULE)
		)


def _check_names_rule(n: int, params: dict, props: dict, before: list) -> None:
	found = item_source(before, params.get("input_from"))
	keys = found.get("keys")
	if not keys or not all(isinstance(k, str) and FIELD_RE.match(k) for k in keys):
		return  # unknown input keys (or a field list with aliases): nothing certain to say
	answers = [set(props)]
	for sub in props.values():
		items = sub.get("items") if isinstance(sub.get("items"), dict) else {}
		if isinstance(items.get("properties"), dict):
			answers.append(set(items["properties"]))
	if any(answer & keys for answer in answers):
		return
	frappe.throw(
		_(
			"Step {0} uses the check {1}, but its answer ({2}) has no key of the items of {3}, so "
			"the check fails on every run. For a text the person reads, use the validator "
			"required_fields instead. To keep {1}, answer with records that repeat a key such as name."
		).format(n, NAMES_RULE, ", ".join(sorted(props)), found.get("label") or _("an earlier step"))
	)


def _check_notice_key(n: int, params: dict, before: list) -> None:
	"""``notify.owner`` with ``body_from`` ``out.key`` on a think step: the key is one that step's
	schema gives (its closed schema lets the model give no other)."""
	head, _sep, key = (params.get("body_from") or "").partition(".")
	found = _producer_row(before, head)
	if not key or found is None or found[1].get("step") != "think.json":
		return
	schema = (params_of(found[1]) or {}).get("output_schema")
	props = schema.get("properties") if isinstance(schema, dict) else None
	if isinstance(props, dict) and props and key not in props:
		frappe.throw(
			_("Step {0} sends {1}, but step {2} answers only with {3}. Use one of those keys.").format(
				n, params.get("body_from"), found[0], ", ".join(sorted(props))
			)
		)


def check_filled(rows) -> None:
	"""After the run-time placeholders are filled (``placeholders.fill_run``): every fixed
	value a write step sets passes the save checks again (plain, no < or >, not too long)."""
	for row in ordered(rows):
		step = spec(row.get("step"))
		if step is not None and step.writes and step.name not in ("erp.send_email", "app.act"):
			_check_written_fields(int(row.get("step_no") or 0), params_of(row) or {})


def _calculation_source(rows_before: list, no: int, params: dict, label: str) -> dict:
	"""A per-item calculation gives back its input items with one more key (``keep``): the same
	records. ``total_per`` makes new rows (``key`` and ``keep``), from no one record."""
	from jarvis.agents import calculations

	calc = calculations.get(params.get("method"))
	keep = params.get("keep")
	inputs = params.get("inputs") if isinstance(params.get("inputs"), dict) else {}
	added = calculations.added_keys(calc.name, inputs, keep) if calc else None
	if calc is None or not calc.per_item:
		return {"keys": {k for k in added or () if isinstance(k, str)} or None, "root": None, "label": label}
	found = item_source(rows_before[: no - 1], params.get("input_from"))
	keys = found.get("keys")
	return {
		"keys": ({*keys, *added} if keys is not None and added else None),
		"root": found.get("root"),
		"label": label,
	}


def _check_calculation(n: int, params: dict, before: list) -> None:
	"""``code.method``: a ready calculation by name (M-125), every input it needs mapped to a
	key the items have, number settings it knows (each above its bound), a new key for the
	answer, and for a lookup (``records_of``) input from read data only, never from a think
	step (a model must not choose the record, SQ4)."""
	from jarvis.agents import calculations
	from jarvis.agents.steps import plan

	calc = calculations.get(params.get("method"))
	if calc is None:
		frappe.throw(
			_("Step {0} uses a calculation Jarvis does not have: {1}.").format(n, params.get("method"))
		)
	inputs = params.get("inputs") or {}
	if set(inputs) != set(calc.inputs):
		frappe.throw(
			_("Step {0}: the calculation {1} needs these inputs: {2}.").format(
				n, calc.name, ", ".join(calc.inputs)
			)
		)
	found = item_source(before, params.get("input_from"))
	other = _check_join_from(n, calc, params, before)
	for name, key in inputs.items():
		source = other if name in calc.other_inputs else found
		keys = source.get("keys")
		if not isinstance(key, str) or not FIELD_RE.match(key):
			frappe.throw(_("Step {0} has a bad item key in its inputs.").format(n))
		if keys is not None and key not in keys:
			frappe.throw(_(ASK_NOT_GIVEN).format(n, key, source.get("label") or _("an earlier step")))
	keys = found.get("keys")
	_check_calculation_settings(n, calc, params.get("settings") or {})
	problem = calculations.settings_problem(calc.name, params.get("settings") or {})
	if problem:
		frappe.throw(_("Step {0}: {1}").format(n, problem))
	keep = params.get("keep")
	made = (calculations.added_keys(calc.name, inputs, keep) or set()) - {keep}
	if (
		not FIELD_RE.match(keep or "")
		or plan.is_system_field(keep)
		or (keys is not None and keep in keys)
		or keep in made
		or calculations.clashes(calc.name, inputs, keep)
		or (calc.per_item and keys is not None and made & keys)
	):
		frappe.throw(_("Step {0}: put the answer under a new key, not {1}.").format(n, keep))
	if (
		calc.returns.startswith("records_of")
		and not _from_read_data(before, params.get("input_from"))
		and not (calc.from_text and _text_fed(before, params.get("input_from")))
	):
		frappe.throw(
			_("Step {0}: {1} must look up codes the routine read, not codes a think step wrote.").format(
				n, calc.name
			)
		)


def _check_join_from(n: int, calc, params: dict, before: list) -> dict:
	"""``join_from`` of ``join_rows``: a whole earlier output (no ``.key``) that an ``erp.list``
	read (through checks and calculations; never a think step, an app's answer, what a web call
	sent, or an ``erp.get`` whose record an earlier output picked), because the taint walks follow
	``input_from`` alone. Any other calculation has none. Returns ``item_source`` of it (``{}``
	when the calculation takes none)."""
	join_from = params.get("join_from")
	if not calc.other_inputs:
		if join_from is not None:
			frappe.throw(_("Step {0}: the calculation {1} takes no join_from.").format(n, calc.name))
		return {}
	if not isinstance(join_from, str) or not OUT_RE.match(join_from) or not listed(before, join_from):
		frappe.throw(
			_("Step {0}: {1} needs join_from, the output of an earlier step that lists records.").format(
				n, calc.name
			)
		)
	return item_source(before, join_from)


def listed(rows_before: list, ref) -> bool:
	"""True when the items of ``ref`` (a whole output) are rows an ``erp.list`` read, through check
	steps and calculations only."""
	for _hop in range(len(rows_before) + 1):
		head, _sep, key = (ref or "").partition(".")
		found = _producer_row(rows_before, head)
		if found is None or key:
			return False
		step = found[1].get("step")
		if step == "erp.list":
			return True
		if step not in (*CHECK_STEPS, "code.method"):
			return False
		ref = (params_of(found[1]) or {}).get("input_from")
	return False


def _check_calculation_settings(n: int, calc, settings: dict) -> None:
	for name, value in settings.items():
		rule = calc.settings.get(name)
		if rule is None:
			frappe.throw(_("Step {0}: the calculation {1} has no setting {2}.").format(n, calc.name, name))
		if isinstance(value, bool) or not isinstance(value, int | float):
			frappe.throw(_("Step {0}: the setting {1} must be a number.").format(n, name))
		if "above" in rule and not value > rule["above"]:
			frappe.throw(_("Step {0}: the setting {1} must be more than {2}.").format(n, name, rule["above"]))
	for name, rule in calc.settings.items():
		if name not in settings and "default" not in rule:
			frappe.throw(_("Step {0}: the calculation {1} needs the setting {2}.").format(n, calc.name, name))


def _from_read_data(rows_before: list, ref) -> bool:
	"""True when the items of ``ref`` come from read data: the trigger's record, a fetch step,
	through check steps and calculations, never through a think step.

	From the run's context only what the engine itself set from a record event counts
	(``TRUSTED_CONTEXT_KEYS``: ``context.doctype`` and ``context.docname``). What a caller
	sent (a webhook's or an app event's ``context.data``, ``context.app``, the whole
	``context``) is outside data: a lookup on it must not record what it finds as read
	(security review finding 4), so its codes cannot pick a Link target."""
	for _hop in range(len(rows_before) + 1):
		head, _sep, key = (ref or "").partition(".")
		if head == CONTEXT:
			return key in TRUSTED_CONTEXT_KEYS
		found = _producer_row(rows_before, head)
		if found is None:
			return False
		step = found[1].get("step")
		if step in FETCH_STEPS:
			return True
		if step not in (*CHECK_STEPS, "code.method") or key:
			return False
		ref = (params_of(found[1]) or {}).get("input_from")
	return False


def _text_fed(rows_before: list, ref) -> bool:
	"""True when the items of ``ref`` may feed a text match (``match_customer``, ``match_supplier``,
	``match_rows_to_items``): the run's own context (what a web call or an app message sent),
	fetched data, or a think step that checks every value against that text (``found_in_text``),
	through check steps and calculations. A think step without that check never counts: the
	model must not choose the record. ``match_items_by_code`` never takes this way."""
	for _hop in range(len(rows_before) + 1):
		head, _sep, _key = (ref or "").partition(".")
		if head == CONTEXT:
			return True
		found = _producer_row(rows_before, head)
		if found is None:
			return False
		step = found[1].get("step")
		if step in FETCH_STEPS or step in OUTSIDE_STEPS:
			return True
		if step == "think.json":
			return FOUND_RULE in ((params_of(found[1]) or {}).get("validators") or [])
		if step not in (*CHECK_STEPS, "code.method"):
			return False
		ref = (params_of(found[1]) or {}).get("input_from")
	return False


def _context_only(rows_before: list, ref) -> bool:
	"""True when ``ref`` is the run's own context (or items of it that check steps kept)."""
	for _hop in range(len(rows_before) + 1):
		head, _sep, key = (ref or "").partition(".")
		if head == CONTEXT:
			return key not in TRUSTED_CONTEXT_KEYS
		found = _producer_row(rows_before, head)
		if found is not None and found[1].get("step") in OUTSIDE_STEPS:
			return True  # an app's answer is text from outside too (``outside_text.raw_text``)
		if found is None or found[1].get("step") not in CHECK_STEPS:
			return False
		ref = (params_of(found[1]) or {}).get("input_from")
	return False


# The keys of the one item a ``file.read`` step makes (``steps.files.file_read``).
FILE_READ_KEYS = ("file", "file_name", "text", "pages", "truncated")
# What a value is made of when it comes from text outside the site (routine app steps design 4).
OUTSIDE_STEPS = ("app.read", "file.read")
# ``context.data`` is what a web call or an app message sent. Nothing else in the context is
# outside text: the doc of a document event, the run person, a schedule's time are the site's own.
OUTSIDE_CONTEXT_KEYS = ("data",)
# The starts whose context can carry outside text, so the whole context (key "") may hold it.
OUTSIDE_STARTS = ("webhook", "app_event")
# OD2: the starts that hand the routine a record (``context.doctype`` and ``context.docname``). The
# record's own text may have been written by outside people (an Issue from a mail, a Lead from a
# web form), so an ``erp.get`` of it counts as outside text (``outside_text.OUTSIDE_DOCTYPES``).
RECORD_STARTS = ("document_event", "state_reached")


def text_source(rows: list, ref) -> str | None:
	"""Where the text of ``ref`` was read, through check steps (they keep items as they are): the
	output name of an ``app.read`` step, ``"context.data"``, ``"context"`` (the whole context), or
	None (anything else, a think step included). A think step per item (``for_each``) over
	``context.data`` or over an app answer judges each item against that item's own text, also
	when a check step keeps some of the items first (``outside_text.raw_text``)."""
	for _hop in range(len(rows) + 1):
		head, _sep, key = (ref or "").partition(".")
		if head == CONTEXT:
			return f"{CONTEXT}.data" if key == "data" else (CONTEXT if not key else None)
		found = _producer_row(rows, head)
		if found is None:
			return None
		if found[1].get("step") in OUTSIDE_STEPS:
			return head
		if found[1].get("step") not in CHECK_STEPS:
			return None
		ref = (params_of(found[1]) or {}).get("input_from")
	return None


def is_app_read(rows: list, ref) -> bool:
	"""True when ``ref`` (an output name) is the answer of an ``app.read`` step, or items of it that
	check steps kept: each item is a text from outside by itself (a think step per item judges
	against that item)."""
	return text_source(rows, ref) not in (None, CONTEXT, f"{CONTEXT}.data")


def web_fed(rows: list, ref) -> bool:
	"""True when ``ref`` follows the run's own context (what a web call sent), through think steps,
	check steps, calculations and the ``name_from`` of an ``erp.get``. An ``app.read`` answer or
	any other fetch stops the walk: that is the owner's own data. Static, so it holds at save, at
	every call and at the start of a run (``trigger_webhook.steps_refusal``)."""
	for _hop in range(len(rows) + 1):
		head, _sep, _key = (ref or "").partition(".")
		if head == CONTEXT:
			return True
		found = _producer_row(rows, head)
		if found is None:
			return False
		step = found[1].get("step")
		params = params_of(found[1]) or {}
		if step == "erp.get":
			name_from = params.get("name_from")
			if not isinstance(name_from, str) or "." not in name_from:
				return False
			ref = name_from
			continue
		if step in (*FETCH_STEPS, REPORT_STEP, *OUTSIDE_STEPS):
			# The owner's own records, or an app's answer: not what the call sent.
			return False
		if step not in ("think.json", *CHECK_STEPS, "code.method"):
			# Fail closed: a step this walk does not know (a write, a flow step, a new kind) may
			# carry what the call sent.
			return True
		ref = params.get("input_from")
	return True


def reads_record_text(params: dict, start: str | None) -> bool:
	"""OD2: True for an ``erp.get`` (its ``params``) that opens the record a record event started
	the run for (``name_from`` is ``context.docname``) when that record type takes text from
	outside people (``outside_text.is_outside_doctype``). Static apart from the type's own meta."""
	if start not in RECORD_STARTS or params.get("name_from") != f"{CONTEXT}.docname":
		return False
	doctype = params.get("doctype")
	if not isinstance(doctype, str) or not doctype:
		return False
	from jarvis.agents import outside_text

	return outside_text.is_outside_doctype(doctype)


def outside_fed(rows: list, ref, start: str | None = None) -> bool:
	"""True when the items of ``ref`` follow text from outside: the run's context ``data`` (what a
	web call or an app message sent), the whole context when ``start`` is a web call or an app
	event (it holds that data; for any other start it is the site's own), or the answer of an app
	read, through think steps, check steps and calculations. For a record event (``RECORD_STARTS``)
	an ``erp.get`` of the started record is outside text when its type takes text from outside
	people (OD2, ``reads_record_text``). An ``erp.get`` follows its
	``name_from`` when that is an earlier output (the record to open was chosen by that output);
	any other fetch stops the walk (the owner's own records). A producer step it does not know
	counts as outside (fail closed, SE8). Static, so it holds at save and at run."""
	for _hop in range(len(rows) + 1):
		head, _sep, key = (ref or "").partition(".")
		if head == CONTEXT:
			return key in OUTSIDE_CONTEXT_KEYS or (key == "" and start in OUTSIDE_STARTS)
		found = _producer_row(rows, head)
		if found is None:
			return False
		step = found[1].get("step")
		if step in OUTSIDE_STEPS:
			return True
		params = params_of(found[1]) or {}
		# A think step checked against the text (found_in_text) picks values out of text, and only
		# such a step may feed a match to a record (``_text_fed``). That power always asks, whatever
		# the start: a record event's own text (an Issue from a mail, a Lead from a web form) was
		# written outside the site too.
		if step == "think.json" and FOUND_RULE in (params.get("validators") or []):
			return True
		if step == "erp.get":
			if reads_record_text(params, start):
				return True
			name_from = params.get("name_from")
			if not isinstance(name_from, str) or "." not in name_from:
				return False
			ref = name_from
			continue
		if step in (*FETCH_STEPS, REPORT_STEP):
			return False  # the owner's own records
		if step not in ("think.json", *CHECK_STEPS, "code.method"):
			# SE8, fail closed as ``web_fed`` does: a step this walk does not know (a write step
			# with an ``out``, a flow step, a kind added later) may carry outside text.
			return True
		ref = params.get("input_from")
	return False


# Action routine writes (1i-2 to 1i-4)

CHAIN_STEPS = ("erp.create_draft", "erp.update", "erp.upsert")


def _source_ref(step: str, params: dict) -> str:
	return (params.get("input_from") if step == "erp.send_email" else params.get("values_from")) or ""


def _chain_producer(before: list, ref: str):
	"""``(step number, row)`` of the earlier write step whose ``out`` is the head of ``ref``."""
	found = _producer_row(before, (ref or "").partition(".")[0])
	if found is None or found[1].get("step") not in CHAIN_STEPS:
		return None
	return found


def _check_chain(n: int, step: str, params: dict, before: list) -> None:
	"""Chained writes (1i-2): a value from an earlier write step's result (``from_write``, or a
	dotted ``name_from`` as the target) must be ``<out>.name`` of an earlier create, update or
	upsert step that works on the SAME items (item 3 uses item 3's record). A field it fills
	must be a Link to that step's record type; a target must be of this step's type. A record an
	upsert FOUND by values the routine did not read may be linked to, never changed or written
	about (SQ18): only an upsert with ``when_found: update`` (its key bound to the fetched
	record) may give a target."""
	refs = dict(params.get("from_write") or {})
	name_from = params.get("name_from")
	target = name_from if isinstance(name_from, str) and "." in name_from else None
	if target and step in ("erp.update", "erp.send_email"):
		refs["__target__"] = target
	if not refs:
		return
	from jarvis.agents.steps import when

	doctype = params.get("doctype")
	meta = frappe.get_meta(doctype)
	plain_fields = set(_strings(params.get("fields"))) | set(params.get("defaults") or {})
	for fieldname, ref in refs.items():
		found = _chain_producer(before, ref)
		if found is None or ref.partition(".")[2] != "name":
			frappe.throw(
				_("Step {0} reads {1}, but that is not a record an earlier change made.").format(n, ref)
			)
		no, producer = found
		pparams = params_of(producer) or {}
		if _source_ref(producer.get("step"), pparams) != _source_ref(step, params):
			frappe.throw(
				_("Step {0} must work on the same items as step {1} to use what step {1} made.").format(n, no)
			)
		when.same_path(n, params, no, producer, before)
		made = pparams.get("doctype")
		if fieldname == "__target__":
			if made != doctype:
				frappe.throw(_("Step {0}: step {1} makes a {2}, not a {3}.").format(n, no, made, doctype))
			# Only ``when_found: update`` binds the key to the fetched record (``plan._key_values``
			# reads it from the record and refuses a model value that differs); with ``use`` the
			# key may be what a think step wrote, even when the items came from a fetch.
			if producer.get("step") == "erp.upsert" and pparams.get("when_found") != "update":
				frappe.throw(
					_(
						"Step {0} cannot change or write about the record step {1} finds, because step {1} "
						'may find it by values the routine did not read. Set step {1} to "update".'
					).format(n, no)
				)
			continue
		df = meta.get_field(fieldname)
		if _is_system_field(fieldname) or fieldname in plain_fields:
			frappe.throw(_("Step {0} sets {1} twice.").format(n, fieldname))
		if not df or not ((df.fieldtype == "Link" and df.options == made) or df.fieldtype == "Dynamic Link"):
			frappe.throw(_("Step {0}: {1} of {2} does not name a {3}.").format(n, fieldname, doctype, made))


def _is_system_field(field: str) -> bool:
	from jarvis.agents.steps import plan

	return plan.is_system_field(field)


def _check_rows(n: int, params: dict, before: list) -> None:
	"""Item rows (1i-3): a table of the record type, the key of each item that holds the rows,
	and the row fields, each a field of that table and no system field."""
	spec_ = params.get("rows") or {}
	doctype = params.get("doctype")
	table, key, fields = spec_.get("table"), spec_.get("rows_from"), spec_.get("fields")
	if set(spec_) - {"table", "rows_from", "fields"}:
		frappe.throw(_("Step {0}: rows take only table, rows_from and fields.").format(n))
	df = frappe.get_meta(doctype).get_field(table) if isinstance(table, str) else None
	if not df or df.fieldtype != "Table":
		frappe.throw(_("Step {0}: {1} has no table {2}.").format(n, doctype, table))
	if not isinstance(key, str) or not FIELD_RE.match(key):
		frappe.throw(_("Step {0}: say which key of each item holds the rows (rows_from).").format(n))
	if not isinstance(fields, list) or not fields or not all(isinstance(f, str) for f in fields):
		frappe.throw(_("Step {0}: list the fields each row sets.").format(n))
	child = frappe.get_meta(df.options)
	for fieldname in fields:
		if _is_system_field(fieldname) or not child.has_field(fieldname):
			frappe.throw(_("Step {0}: the table {1} has no field {2}.").format(n, table, fieldname))
	if table in set(_strings(params.get("fields"))) | set(params.get("defaults") or {}) | set(
		params.get("from_write") or {}
	):
		frappe.throw(_("Step {0} sets {1} twice.").format(n, table))
	found = item_source(before, params.get("values_from"))
	if found.get("keys") is not None and key not in found["keys"]:
		frappe.throw(_(ASK_NOT_GIVEN).format(n, key, found.get("label") or _("an earlier step")))


def _check_upsert(n: int, params: dict, before: list) -> None:
	"""``erp.upsert`` (1i-4): 1 to ``MAX_MATCH_PAIRS`` key pairs of a record field and a key of
	each item; a record type that is not a table. ``when_found: update`` only with a key the
	routine read (the record to change must not be picked by the model, SQ14 and SQ18)."""
	doctype = params.get("doctype")
	meta = frappe.get_meta(doctype)
	if meta.istable:
		frappe.throw(_("Step {0} cannot make {1}: it is a table inside another record.").format(n, doctype))
	key = params.get("key") or {}
	if not key or len(key) > MAX_MATCH_PAIRS:
		frappe.throw(_("Step {0} must find each {1} by 1 to {2} fields.").format(n, doctype, MAX_MATCH_PAIRS))
	found = item_source(before, params.get("values_from"))
	for fieldname, item_key in key.items():
		if not FIELD_RE.match(fieldname) or _is_system_field(fieldname) or not meta.has_field(fieldname):
			frappe.throw(_("Step {0}: {1} has no field {2}.").format(n, doctype, fieldname))
		if not isinstance(item_key, str) or not FIELD_RE.match(item_key):
			frappe.throw(_("Step {0} has a bad item key for {1}.").format(n, fieldname))
		if found.get("keys") is not None and item_key not in found["keys"]:
			frappe.throw(_(ASK_NOT_GIVEN).format(n, item_key, found.get("label") or _("an earlier step")))
	if params.get("when_found") == "update" and not _key_from_read(before, params):
		frappe.throw(
			_(
				"Step {0} may update a {1} only when it finds it by fields of the records the routine read. "
				'Use "use" to only find it.'
			).format(n, doctype)
		)


def _key_from_read(before: list, params: dict) -> bool:
	"""True when every key value of an upsert comes from the fetched record each item came from."""
	root = item_source(before, params.get("values_from")).get("root")
	return root is not None and all(k in root["fields"] for k in (params.get("key") or {}).values())
