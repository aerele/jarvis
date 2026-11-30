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

Writes in v1 always wait for a person: a step that writes (``writes``) or is ``gated`` must come
after a ``gate.approval`` step. ``notify.owner`` is not gated (Amendments 21): it only ever tells
the run's own person, with text that is escaped and capped, so a daily summary needs no approval.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

import frappe
from frappe import _

from jarvis.agents import checks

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
# A think step whose output reaches a write step must carry this validator.
NAMES_RULE = "names_and_numbers_from_input"

_STR = {"type": "string"}
_STRS = {"type": "array", "items": {"type": "string"}}
_OBJ = {"type": "object"}
_INT = {"type": "integer"}
_BOOL = {"type": "boolean"}


def _params(required: tuple, **props) -> dict:
	return {"type": "object", "required": list(required), "properties": props, "additionalProperties": False}


@dataclass(frozen=True)
class StepSpec:
	"""One step type. ``kind`` is one of fetch, think, check, gate, commit, notify.
	``tools`` are the agent tools the step calls (checked against the agent's list),
	``writes`` marks a step that changes ERP data, ``gated`` a step that must come
	after a gate, ``required_ptype`` the permission the run person needs on
	``doctype`` (the tool checks it as that person)."""

	name: str
	kind: str
	label: str
	params_schema: dict
	out_type: str
	writes: bool = False
	required_ptype: str | None = None
	tools: tuple[str, ...] = field(default_factory=tuple)
	gated: bool = False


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
			"gate.approval",
			"gate",
			"Ask for approval",
			_params(("show", "input_from"), show=_STRS, input_from=_STR),
			"list",
		),
		StepSpec(
			"erp.create_draft",
			"commit",
			"Create drafts",
			_params(("doctype", "values_from"), doctype=_STR, values_from=_STR, fields=_STRS, defaults=_OBJ),
			"list",
			writes=True,
			required_ptype="create",
			tools=("create_doc",),
			gated=True,
		),
		StepSpec(
			"erp.update",
			"commit",
			"Update records",
			_params(
				("doctype", "name_from", "values_from"),
				doctype=_STR,
				name_from=_STR,
				values_from=_STR,
				fields=_STRS,
			),
			"list",
			writes=True,
			required_ptype="write",
			tools=("update_doc",),
			gated=True,
		),
		StepSpec(
			"erp.send_email",
			"commit",
			"Send emails",
			_params(
				("input_from", "to_from", "subject_from", "body_from", "doctype", "name_from"),
				input_from=_STR,
				to_from=_STR,
				subject_from=_STR,
				body_from=_STR,
				doctype=_STR,
				name_from=_STR,
			),
			"list",
			writes=True,
			tools=("send_email",),
			gated=True,
		),
		StepSpec(
			"notify.owner",
			"notify",
			"Tell the owner",
			_params((), template=_STR, input_from=_STR, body_from=_STR),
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


def check_steps(rows, *, agent: str) -> None:
	"""Refuse a step list a routine cannot run, with one plain sentence: an unknown
	step type, bad params, an input that no earlier step makes, a write with no gate
	before it, a write that is not what the gate showed, or a tool that is not on
	``agent``'s tool list.

	What the approver saw is what is written: a write step reads the output its gate
	showed, and every field it writes (``fields``, ``name_from``, ``to_from``,
	``subject_from``, ``body_from``) is one of the gate's ``show`` fields."""
	rows = ordered(rows)
	if len(rows) > MAX_STEPS:
		frappe.throw(_("A routine can have at most {0} steps.").format(MAX_STEPS))
	_check_unique_numbers(rows)
	level, picked = _agent_level_and_tools(agent)
	outs = {CONTEXT}
	# Outputs that come from a think step without the names check (directly or through
	# a check step): a write step may not read them.
	unchecked: set[str] = set()
	gate_seen = False
	gate: dict | None = None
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
		_check_refs(n, params, outs, step)
		_check_step_specifics(n, step, params)
		if (step.writes or step.gated) and not gate_seen:
			frappe.throw(_("Step {0} changes data, so an approval step must come before it.").format(n))
		missing = [t for t in step.tools if t not in picked]
		if missing:
			frappe.throw(missing_tools_sentence(level, missing, n))
		if step.writes:
			_check_shown(n, params, gate)
			source = (params.get("values_from") or params.get("input_from") or "").split(".", 1)[0]
			if source in unchecked:
				frappe.throw(
					_(
						"Step {0} writes what a think step wrote, so that think step must use the {1} check."
					).format(n, NAMES_RULE)
				)
		if step.kind == "gate":
			gate_seen, gate = True, params
		out = (row.get("out") or "").strip()
		reads = (params.get("input_from") or "").split(".", 1)[0]
		if out and (
			(step.name == "think.json" and NAMES_RULE not in (params.get("validators") or []))
			or (step.kind == "check" and reads in unchecked)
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


def refused_tool(rows, agent: str) -> str | None:
	"""The first tool a step needs that the agent does not have now, or None."""
	picked = agent_tools(agent)
	for row in ordered(rows):
		step = spec(row.get("step"))
		for tool in step.tools if step else ():
			if tool not in picked:
				return tool
	return None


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

	if level != user_agents.LEVEL_CUSTOM:
		if level == user_agents.LEVEL_READ and any(not user_agents.is_pure_read(t) for t in missing):
			return _("This routine changes or sends things. Set the agent to Can make changes first.")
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
			["tools_json", "ability_level", "memory_enabled", *user_agents.ADDON_DEFAULTS],
			as_dict=True,
		)
		if agent
		else None
	)
	if not row:
		return user_agents.LEVEL_CUSTOM, set()
	return user_agents.level_of(row), set(user_agents.effective_tools(row))


def _check_shown(n: int, params: dict, gate: dict | None) -> None:
	source = params.get("values_from") or params.get("input_from")
	if not gate or source != gate.get("input_from"):
		frappe.throw(_("Step {0} must write the items its approval step showed.").format(n))
	written = list(params.get("fields") or [])
	written += [params[k] for k in ITEM_KEY_PARAMS if params.get(k)]
	if "values_from" in params and not params.get("fields"):
		frappe.throw(_("Step {0} must list the fields it writes.").format(n))
	unseen = [f for f in written if f not in (gate.get("show") or [])]
	if unseen:
		frappe.throw(
			_("Step {0} writes {1}, so the approval step must show it.").format(n, ", ".join(unseen))
		)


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
	if step.kind == "fetch":
		fields = params.get("fields") or []
		if not fields or any("*" in f for f in fields):
			frappe.throw(_("Step {0} must list the fields it reads, by name.").format(n))
	if step.writes and step.name != "erp.send_email":
		_check_written_fields(n, params)
	if step.name == "notify.owner" and not (params.get("template") or params.get("body_from")):
		frappe.throw(_("Step {0} needs the words to send, or the output that holds them.").format(n))
	if step.name == "erp.get" and not (params.get("name") or params.get("name_from")):
		frappe.throw(_("Step {0} needs the record name, or the output that holds it.").format(n))
	if step.name == "think.json":
		bad = [v for v in params.get("validators") or [] if not checks.rule_ok(v)]
		if bad:
			frappe.throw(_("Step {0} uses an unknown check: {1}.").format(n, bad[0]))
	if step.name == "check.rule":
		rule = params.get("rule")
		if not (rule in ITEM_RULES or (checks.rule_ok(rule) and rule.startswith("max_length:"))):
			frappe.throw(_("Step {0} uses a check that cannot judge one item: {1}.").format(n, rule))
	for key in ITEM_KEY_PARAMS:
		value = params.get(key)
		if value is not None and not REF_RE.match(value):
			frappe.throw(_("Step {0} has a bad field name in {1}.").format(n, key))
