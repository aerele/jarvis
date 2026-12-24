"""Each routine step in plain words, built from its saved params (never from a label alone).

Used by the save card, ``propose_routine`` and the routine listing in the chat, so the person
reads what the step really does: what it finds or changes, on which records, and which fields,
with no tool names. A label the model wrote is shown beside these words, never instead of them.
"""

from __future__ import annotations

import json

from frappe import _

from jarvis.agents import calculations, checks, step_registry
from jarvis.agents.steps import a_type, placeholders

CHANGES_BY_ITSELF = "Changes: runs by itself"
CHANGES_ASKS_FIRST = "Changes: asks you first"
MAX_VALUE = 60


def changes_words(ask_first) -> str:
	return _(CHANGES_ASKS_FIRST) if ask_first else _(CHANGES_BY_ITSELF)


def plain_steps(rows: list[dict]) -> list[str]:
	"""``["1. Find ToDo records: name, description.", ...]`` in run order."""
	rows = step_registry.ordered(rows)
	return [f"{n}. {step_line(n, row, rows[: n - 1])}" for n, row in enumerate(rows, start=1)]


def step_line(n: int, row: dict, before: list[dict]) -> str:
	params = step_registry.params_of(row) or {}
	step = row.get("step")
	words = _words(step, params, before)
	label = (row.get("label") or "").strip()
	text = f"{label}: {words}" if label and label.rstrip(".") != words.rstrip(".") else words
	from jarvis.agents.steps import when

	return " ".join(filter(None, (text, when.words(params, before))))


def step_cards(rows: list[dict]) -> dict[int, dict]:
	"""``{step_no: {words, calc}}`` for a routine's steps, for the routine screen (STEP-7).
	``words`` is the step in plain words (``step_line``); ``calc`` is the calculation card of a
	``code.method`` step, else None. One step that cannot be worded never hides the others: it
	gets its own label (or "Unknown step.")."""
	rows = step_registry.ordered(rows)
	out: dict[int, dict] = {}
	for n, row in enumerate(rows, start=1):
		try:
			words, calc = step_line(n, row, rows[: n - 1]), calculation_card(row)
		except Exception:
			words, calc = (row.get("label") or "").strip() or _("Unknown step."), None
		out[int(row.get("step_no") or n)] = {"words": words, "calc": calc}
	return out


def calculation_card(row: dict) -> dict | None:
	"""The card of a ``code.method`` step (U15): the calculation's name and plain sentence, the
	number settings the step uses (its own value, else the default), and one worked example. No
	code and no way to edit the logic. None for any other step or a method the app does not have."""
	if row.get("step") != "code.method":
		return None
	params = step_registry.params_of(row) or {}
	calc = calculations.get(params.get("method"))
	if calc is None:
		return None
	given = params.get("settings") if isinstance(params.get("settings"), dict) else {}
	settings = [
		{"label": _humanise(name), "value": given.get(name, spec.get("default"))}
		for name, spec in calc.settings.items()
	]
	return {
		"name": _humanise(calc.name),
		"sentence": calc.sentence,
		"settings": [s for s in settings if s["value"] is not None],
		"example": calc.example,
	}


def _humanise(key: str) -> str:
	text = str(key).replace("_", " ").strip()
	return text[:1].upper() + text[1:]


def _words(step: str, params: dict, before: list[dict]) -> str:
	doctype = params.get("doctype") or ""
	if step == "erp.list":
		limit = f" (at most {params['limit']})" if params.get("limit") else ""
		text = _("Find {0} records: {1}{2}").format(doctype, _list(params.get("fields")), limit)
		return _stop(text + _only_where(params))
	if step == "erp.get":
		which = params.get("name") or _from(params.get("name_from"), before)
		return _("Open the {0} {1}: {2}.").format(doctype, which, _list(params.get("fields")))
	if step == "erp.report":
		limit = f" (at most {params['limit']} lines)" if params.get("limit") else ""
		text = _("Run the report {0}: {1}{2}").format(
			params.get("report") or "?", _list(params.get("fields")), limit
		)
		# A report's filters are its settings (a company, a date), not a test on records.
		chosen = _report_filter_words(params["filters"]) if params.get("filters") else ""
		return _stop(text + (_(", with {0}").format(chosen) if chosen else ""))
	if step == "think.json":
		props = list(((params.get("output_schema") or {}).get("properties") or {}).keys())
		each = (
			_(" for each item of {0}").format(_out(params.get("input_from"), before))
			if params.get("for_each")
			else _(" from {0}").format(_out(params.get("input_from"), before))
		)
		return _("The model writes {0}{1} (values only).").format(_list(props), each)
	if step == "check.rule" and checks.keep_if_words(params.get("rule")):
		return _("Keep the items of {0} with {1}.").format(
			_out(params.get("input_from"), before), checks.keep_if_words(params["rule"])
		)
	if step == "check.rule":
		return _("Keep the items of {0} that pass the check {1}.").format(
			_out(params.get("input_from"), before), params.get("rule") or ""
		)
	if step == "check.exists":
		match = ", ".join(f"{field} = {key}" for field, key in (params.get("match_from") or {}).items())
		verb = _("Keep only") if params.get("when_found") == "keep" else _("Skip")
		text = _("{0} the items of {1} that have {2} with {3}").format(
			verb, _out(params.get("input_from"), before), a_type(doctype), match
		)
		return _stop(text + _only_where(params))
	if step == "code.method":
		inputs = ", ".join(f"{name} = {key}" for name, key in (params.get("inputs") or {}).items())
		settings = ", ".join(f"{k} {v}" for k, v in (params.get("settings") or {}).items())
		extra = _(" with {0}").format(settings) if settings else ""
		if params.get("join_from"):
			extra += _(" against the items of {0}").format(_out(params.get("join_from"), before))
		return _("Calculate {0} for the items of {1} ({2}){3}, as {4}.").format(
			params.get("method") or "?",
			_out(params.get("input_from"), before),
			inputs,
			extra,
			params.get("keep") or "?",
		)
	if step == "app.read":
		return _("Read {0} from {1}, keeping {2}.").format(
			params.get("action") or "?", params.get("app") or "?", _list(params.get("fields"))
		)
	if step == "app.act":
		from jarvis.agents.steps import app_act

		return app_act.words(params, _out(params.get("input_from"), before))
	if step == "file.read":
		if params.get("from_record"):
			return _("Read the text of the file attached to the record that started the run.")
		return _("Read the text of the file in {0}.").format(_out(params.get("input_from"), before))
	if step == "erp.create_draft":
		return _("Create a draft {0} for each item of {1}{2}.").format(
			doctype, _out(params.get("values_from"), before), _sets(params)
		)
	if step == "erp.upsert":
		key = ", ".join(f"{field} = {k}" for field, k in (params.get("key") or {}).items())
		then = _("update it") if params.get("when_found") == "update" else _("use it as it is")
		return _("For each item of {0}, find the {1} with {2}: when found, {3}; else create it{4}.").format(
			_out(params.get("values_from"), before), doctype, key, then, _sets(params)
		)
	if step == "erp.update":
		target = (
			_("the {0} {1}").format(doctype, params["name"])
			if params.get("name")
			else _("the {0} named by {1} of each record of {2}").format(
				doctype, params.get("name_from") or "?", _root(params.get("values_from"), before)
			)
		)
		return _("Update {0}{1}.").format(target, _sets(params))
	if step == "erp.send_email":
		to = params.get("to") or _("the {0} of each record of {1}").format(
			params.get("to_from") or "?", _root(params.get("input_from"), before)
		)
		about = (
			_("{0} {1}").format(doctype, params["name"])
			if params.get("name")
			else _("its {0}").format(doctype)
		)
		return _("Send an email to {0}, about {1}: subject {2} and text {3} from {4}.").format(
			to,
			about,
			params.get("subject_from") or "?",
			params.get("body_from") or "?",
			_out(params.get("input_from"), before),
		)
	if step == "agent.task":
		from jarvis.agents.steps import agent_task

		return agent_task.words(params, _out(params.get("input_from"), before))
	if step == "agent.ask":
		from jarvis.agents.steps import agent_ask

		return agent_ask.words(params, _out(params.get("input_from"), before))
	if step == "notify.owner":
		text = params.get("template") or ""
		if params.get("body_from"):
			text = (text + " " if text else "") + _("the text of {0}").format(
				_out(params.get("body_from"), before)
			)
		if params.get("review_drafts"):
			text = (text + " " if text else "") + _("and the drafts to review and submit")
		text = _short(text) or _("a summary")
		return _stop(_("Tell you: {0}").format(text))
	if step in step_registry.RETIRED:
		return _("An approval step (no longer used).")
	return _("Unknown step.")


def _sets(params: dict) -> str:
	key = params.get("name_from")
	fields = [f for f in params.get("fields") or [] if f != key]
	fixed = [f"{k} = {_short(json.dumps(v, default=str))}" for k, v in (params.get("defaults") or {}).items()]
	parts = []
	if fields:
		parts.append(_("sets {0} from the item").format(_list(fields)))
	if fixed:
		parts.append(_("sets {0}").format(", ".join(fixed)))
	chained = [f"{k} = {v}" for k, v in (params.get("from_write") or {}).items()]
	if chained:
		parts.append(_("sets {0} from what an earlier change made").format(", ".join(chained)))
	rows = params.get("rows") if isinstance(params.get("rows"), dict) else None
	if rows:
		parts.append(
			_("adds rows to {0} from {1}: {2}").format(
				rows.get("table") or "?", rows.get("rows_from") or "?", _list(rows.get("fields"))
			)
		)
	return ": " + "; ".join(parts) if parts else ""


def _out(ref, before: list[dict]) -> str:
	""" "step N" for an output name, or the run's start for ``context``."""
	head = (ref or "").split(".", 1)[0]
	if head == step_registry.CONTEXT:
		return _("the record that started the run")
	for n, row in enumerate(before, start=1):
		if (row.get("out") or "").strip() == head:
			return _("step {0}").format(n)
	return _("an earlier step")


def _root(ref, before: list[dict]) -> str:
	root = step_registry.item_source(before, ref or "").get("root")
	return _("step {0}").format(root["no"]) if root else _out(ref, before)


def _from(ref, before: list[dict]) -> str:
	if not ref:
		return ""
	head, _sep, key = str(ref).partition(".")
	return _("named by {0} of {1}").format(key or head, _out(head, before))


def _list(values) -> str:
	values = [str(v) for v in values or [] if isinstance(v, str)]
	return ", ".join(values) if values else _("no fields")


def _only_where(params: dict) -> str:
	"""A step's filters for its sentence, never cut: a person approves what they can read."""
	filters = params.get("filters")
	return _(", only records where {0}").format(filter_words(filters)) if filters else ""


def _stop(text: str) -> str:
	return text if text.endswith((".", "!", "?")) else f"{text}."


def _short(text) -> str:
	text = " ".join(str(text or "").split())
	return text if len(text) <= MAX_VALUE else text[: MAX_VALUE - 3].rstrip() + "..."


# --------------------------------------------------------------------------- #
# the full settings of each step, for a confirm card only (S3 review F1)
# --------------------------------------------------------------------------- #
# Per step, the params ``step_line`` prints in full (no cut). Every other param is printed in
# full below (``DETAIL_WORDS``) or, when there are no words for it, as its raw value: nothing
# is hidden. Keyed by step, because ``_words`` prints different params for each.
WORDED_PARAMS = {
	"erp.list": frozenset({"doctype", "fields", "limit", "filters"}),
	"erp.get": frozenset({"doctype", "name", "name_from", "fields"}),
	"erp.report": frozenset({"report", "fields", "limit", "filters"}),
	"think.json": frozenset({"input_from", "for_each"}),
	"check.rule": frozenset({"input_from"}),
	"check.exists": frozenset({"input_from", "doctype", "match_from", "when_found", "filters"}),
	"code.method": frozenset({"method", "input_from", "inputs", "keep", "join_from"}),
	"app.read": frozenset({"app", "action", "fields", "input_from", "args_from", "items"}),
	"app.act": frozenset(
		{"app", "action", "input_from", "values_from", "args", "args_from", "fields", "bound"}
	),
	"file.read": frozenset({"input_from", "from_record"}),
	"erp.create_draft": frozenset({"doctype", "values_from", "fields", "name_from", "from_write"}),
	"erp.upsert": frozenset(
		{"doctype", "values_from", "key", "when_found", "fields", "name_from", "from_write"}
	),
	"erp.update": frozenset({"doctype", "name", "name_from", "values_from", "fields", "from_write"}),
	"erp.send_email": frozenset({"doctype", "name", "to_from", "input_from", "subject_from", "body_from"}),
	"notify.owner": frozenset({"body_from", "review_drafts"}),
}
# Params with their own full line on the card.
DETAIL_WORDS = {
	"prompt": "the prompt",
	"template": "the message",
	"rule": "the check",
	"filters": "only records where",
	"order_by": "in the order",
	"to": "to",
	"defaults": "sets",
	"settings": "settings",
	"validators": "checks",
}


def full_details(rows: list[dict]) -> tuple[list[str], str]:
	"""``(lines, raw)`` for a confirm card: each step's full text settings in words (a think
	step's prompt, a notice's words, filters, ``to``, values it sets), never cut; and, as JSON,
	every setting there are no words for (``raw``, "" when none). Not for the model: only the
	person reads a card."""
	rows = step_registry.ordered(rows)
	lines: list[str] = []
	raw: dict = {}
	for n, row in enumerate(rows, start=1):
		params = step_registry.params_of(row) or {}
		for key, value in params.items():
			if key in ("only_when", "otherwise"):
				continue  # every step line ends with its condition, in full
			if key in WORDED_PARAMS.get(row.get("step"), ()) or value in (None, "", [], {}):
				continue
			if key in DETAIL_WORDS:
				lines.append(_("Step {0}, {1}: {2}").format(n, DETAIL_WORDS[key], _detail_value(key, value)))
			else:
				raw.setdefault(_("Step {0}").format(n), {})[key] = value
	text = json.dumps(raw, indent=1, ensure_ascii=False, sort_keys=True, default=str) if raw else ""
	return lines, text


def _detail_value(key: str, value) -> str:
	if key == "filters":
		return filter_words(value)
	if key == "rule" and checks.keep_if_words(value):
		return checks.keep_if_words(value)
	if key in ("defaults", "settings") and isinstance(value, dict):
		return "; ".join(f"{k} = {_dated(v)}" for k, v in value.items())
	if isinstance(value, list):
		return ", ".join(_plain_value(v) for v in value)
	return _plain_value(value)


def filter_words(filters) -> str:
	"""Filters in words: ``status = Open; grand_total > 1000``. A shape with no words is shown
	as its JSON, never left out."""
	parts = []
	if isinstance(filters, dict):
		for field, cond in filters.items():
			if isinstance(cond, list | tuple) and len(cond) == 2 and isinstance(cond[0], str):
				parts.append(_test_words(field, *cond))
			else:
				parts.append(f"{field} = {_dated(cond)}")
	elif isinstance(filters, list):
		for item in filters:
			if isinstance(item, list | tuple) and len(item) in (3, 4):
				field, op, value = item[-3], item[-2], item[-1]
				parts.append(_test_words(field, op, value))
			else:
				parts.append(_dated(item))
	else:
		return _dated(filters)
	return "; ".join(parts)


def _report_filter_words(filters) -> str:
	"""A list in a report's filter holds the picked values, never a test and its value."""
	if not isinstance(filters, dict):
		return filter_words(filters)
	return "; ".join(
		_test_words(field, "in", value) if isinstance(value, list | tuple) else f"{field} = {_dated(value)}"
		for field, value in filters.items()
	)


def _test_words(field, op, value) -> str:
	said = {"in": _("is one of"), "not in": _("is not one of")}.get(str(op).lower())
	if said and isinstance(value, list | tuple):
		return f"{field} {said} {', '.join(_dated(v) for v in value)}"
	return f"{field} {op} {_dated(value)}"


def _dated(value) -> str:
	"""``_plain_value`` with a date placeholder in its words ("7 days ago"): for a value that is a
	date or a date in a sentence, never for a prompt, which is shown as written."""
	text = _plain_value(value)
	return placeholders.plain_words(text) if isinstance(value, str) else text


def _plain_value(value) -> str:
	if isinstance(value, str):
		return value
	return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
