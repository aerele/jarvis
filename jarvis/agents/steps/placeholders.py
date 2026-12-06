"""The one placeholder syntax of routine steps (step library design 1f, template 0c).

| Placeholder | Filled by | When |
|---|---|---|
| ``{{ask.x}}`` | the builder, from the person's answer | at save: the saved routine holds the value |
| ``{{settings.x}}`` | the runner, from the routine's settings | at run |
| ``{{person.x}}`` | the runner, from the run person (``PERSON_KEYS``) | at run |
| ``{{today}}`` | the runner, the site's date | at run |

Rules:

* ``{{ask.x}}`` is filled before the step checks, so it may sit anywhere. A saved routine never
  holds one (``check`` refuses it).
* A run-time placeholder may stand only in a VALUE position: a filter value, the prompt of a
  think step, a fixed field value (``defaults``), the words of a notice (``template``) and a
  calculation's number settings. Never in a record type, a record name, an address, a field
  list, a filter's field or operator, or any ``*_from`` key. So a run-time value never picks a
  target or a field (M-102).
* A placeholder that is the WHOLE value keeps its type (a number stays a number). Inside text it
  becomes text.
* The runner fills every run-time placeholder ONCE, when the run starts (``fill_run``), into the
  run's own copy of the steps. The plan, the "Ask me first" card and the writes all read that
  copy, so a run approved the next day writes what the card showed.

No routine has settings yet (no store exists for them), so ``{{settings.x}}`` is refused at save
with a plain sentence until one does.
"""

from __future__ import annotations

import json
import re

import frappe
from frappe import _

# ``{{ name }}`` or ``{{ root.key }}``. Text in double braces that is not such a name (a JSON
# sample in a prompt) stays plain text.
PLACEHOLDER_RE = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)?)\s*\}\}")
ROOTS = ("ask", "settings", "person")
TODAY = "today"
# What ``{{person.x}}`` may read: a fixed list, never any field of the User.
PERSON_KEYS = ("full_name", "first_name", "email", "company", "currency", "country")
_DEFAULT_KEYS = ("company", "currency", "country")
# Params whose value (or, for ``defaults`` and ``settings``, whose values) may hold a run-time
# placeholder, per step type. ``filters`` is handled on its own (values only).
VALUE_PARAMS = {
	"think.json": ("prompt",),
	"notify.owner": ("template",),
	"erp.create_draft": ("defaults",),
	"erp.update": ("defaults",),
	"erp.upsert": ("defaults",),
	"code.method": ("settings",),
}
FILTER_STEPS = ("erp.list", "check.exists")
UNKNOWN = "Step {0} has a placeholder Jarvis does not know: {1}."
UNANSWERED = "Step {0} still has the question {1}. Answer it before you save."
NO_SETTINGS = "Step {0} uses the setting {1}, but this routine has no settings."
NOT_A_VALUE = (
	"Step {0} uses {1} in {2}. A value filled at run time may stand only in a filter value, "
	"a prompt, a fixed field value, the words of a notice or a calculation setting."
)


def tokens(text: str) -> list[str]:
	"""The placeholder names in ``text``: ``["today", "person.full_name"]``."""
	return [m.group(1) for m in PLACEHOLDER_RE.finditer(text)] if isinstance(text, str) else []


def is_known(name: str) -> bool:
	if name == TODAY:
		return True
	root, _sep, key = name.partition(".")
	if root == "person":
		return key in PERSON_KEYS
	return root in ROOTS and bool(key)


# The builder: {{ask.x}} at save


def fill_ask(node, answers: dict):
	"""``node`` with every ``{{ask.x}}`` replaced by ``answers[x]`` (a whole value keeps its
	type). A question with no answer is left as it is, so the save refuses it."""
	values = {f"ask.{k}": v for k, v in (answers or {}).items()}
	return _fill(node, lambda name: name in values, values)


# The save check


def check(n: int, step: str, params: dict) -> None:
	"""Refuse an unknown placeholder, an unanswered question, a setting this routine does
	not have, and a run-time placeholder outside a value position. ``n`` is the step's place."""
	for text, value_position, where in _strings(step, params):
		for name in tokens(text):
			_check_one(n, name, value_position, where)


def _check_one(n: int, name: str, value_position: bool, where: str) -> None:
	shown = "{{" + name + "}}"
	if not is_known(name):
		frappe.throw(_(UNKNOWN).format(n, shown))
	root = name.partition(".")[0]
	if root == "ask":
		frappe.throw(_(UNANSWERED).format(n, shown))
	if root == "settings":
		frappe.throw(_(NO_SETTINGS).format(n, name.partition(".")[2]))
	if not value_position:
		frappe.throw(_(NOT_A_VALUE).format(n, shown, where))


def _strings(step: str, params: dict):
	"""Every text in ``params`` as ``(text, is a value position, param name)``."""
	allowed = VALUE_PARAMS.get(step, ())
	for key, value in (params or {}).items():
		yield from _walk(key, False, key)
		if key == "filters" and step in FILTER_STEPS:
			yield from _filter_strings(value)
		elif key in allowed and key in ("defaults", "settings") and isinstance(value, dict):
			for field, fixed in value.items():
				yield from _walk(field, False, key)
				yield from _walk(fixed, True, key)
		elif key in allowed and not isinstance(value, dict | list):
			yield from _walk(value, True, key)
		else:
			yield from _walk(value, False, key)


def _filter_strings(filters):
	"""Filters as Frappe takes them: ``{field: value}``, ``{field: [op, value]}`` or a list
	of ``[field, op, value]`` (or ``[doctype, field, op, value]``). Only the value is a value
	position: never a field and never an operator (Frappe reads the first part of a list value
	in the dict form as the operator)."""
	if isinstance(filters, dict):
		for field, value in filters.items():
			yield from _walk(field, False, "filters")
			if isinstance(value, list) and value:
				yield from _walk(value[0], False, "filters")
				yield from _walk(value[1:], True, "filters")
			else:
				yield from _walk(value, True, "filters")
		return
	if isinstance(filters, list):
		for condition in filters:
			if isinstance(condition, list) and len(condition) >= 3:
				for part in condition[:-1]:
					yield from _walk(part, False, "filters")
				yield from _walk(condition[-1], True, "filters")
			else:
				yield from _walk(condition, False, "filters")
		return
	yield from _walk(filters, False, "filters")


def _walk(node, allowed: bool, where: str):
	if isinstance(node, str):
		yield node, allowed, where
	elif isinstance(node, list):
		for item in node:
			yield from _walk(item, allowed, where)
	elif isinstance(node, dict):
		for key, item in node.items():
			yield from _walk(key, False, where)
			yield from _walk(item, allowed, where)


# The runner: run-time placeholders, once per run


def fill_run(rows: list[dict], user: str) -> list[dict]:
	"""A copy of the step rows with every run-time placeholder filled for ``user``, today.
	Rows without one come back unchanged. The values are read only when a row needs them."""
	if not any(_run_time(row) for row in rows or []):
		return rows
	values = run_values(user)
	out = []
	for row in rows:
		if not _run_time(row):
			out.append(row)
			continue
		from jarvis.agents import step_registry

		params = step_registry.params_of(row) or {}
		filled = _fill(params, lambda name: name in values, values)
		out.append({**row, "params_json": json.dumps(filled, default=str)})
	return out


def _run_time(row: dict) -> bool:
	text = (
		row.get("params_json") if isinstance(row.get("params_json"), str) else json.dumps(row.get("params"))
	)
	return any(
		name.partition(".")[0] in ("person", "settings") or name == TODAY for name in tokens(text or "")
	)


def run_values(user: str) -> dict:
	"""``{"today": ..., "person.<key>": ...}`` for the run person. A value the person does
	not have is empty text."""
	person = frappe.db.get_value("User", user, ["full_name", "first_name"], as_dict=True) or frappe._dict()
	values = {
		TODAY: frappe.utils.today(),
		"person.full_name": person.full_name or "",
		"person.first_name": person.first_name or "",
		"person.email": user,
	}
	for key in _DEFAULT_KEYS:
		# Frappe defaults (M-114): the person's own default, else the site's.
		values[f"person.{key}"] = frappe.defaults.get_user_default(key, user) or ""
	return values


def _fill(node, wanted, values: dict):
	if isinstance(node, str):
		whole = PLACEHOLDER_RE.fullmatch(node)
		if whole and wanted(whole.group(1)):
			return values[whole.group(1)]
		return PLACEHOLDER_RE.sub(
			lambda m: _text(values[m.group(1)]) if wanted(m.group(1)) else m.group(0), node
		)
	if isinstance(node, list):
		return [_fill(item, wanted, values) for item in node]
	if isinstance(node, dict):
		return {key: _fill(item, wanted, values) for key, item in node.items()}
	return node


def _text(value) -> str:
	if value is None:
		return ""
	if isinstance(value, str):
		return value
	return json.dumps(value, default=str)
