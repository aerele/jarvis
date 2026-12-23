"""The one placeholder syntax of routine steps (step library design 1f, template 0c).

| Placeholder | Filled by | When |
|---|---|---|
| ``{{ask.x}}`` | the builder, from the person's answer | at save: the saved routine holds the value |
| ``{{settings.x}}`` | the runner, from the routine's settings | at run |
| ``{{person.x}}`` | the runner, from the run person (``PERSON_KEYS``) | at run |
| ``{{today}}`` | the runner, the site's date | at run |
| ``{{today-7}}``, ``{{today+7}}`` | the runner, the site's date 7 days back or ahead (0 to 3650) | at run |
| ``{{week_start}}``, ``{{month_start}}`` | the runner, the Monday of this week, the 1st of this month | at run |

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

A date placeholder keeps the form of ``{{today}}`` (``2026-12-07``). Every date of a run comes from
the one ``today`` the run started with. A form that is not exactly one of these (``{{today - 7}}``,
``{{today-7.5}}``, ``{{today-9999}}``, ``{{week_start+1}}``) is refused at save. A question can
give the number at make time: ``{{today-{{ask.days}}}}`` becomes ``{{today-7}}`` (``fill_ask``).

``{{settings.x}}`` names a setting the routine's agent declares (``agent_settings``: the owner's
answer, else the default). The save check takes the declared keys (``check(..., settings=...)``);
a name the agent does not declare is refused. The runner reads the values once, when the run
starts (``fill_run``, system context: they are the agent's), and a run whose setting has no value
stops there with a plain sentence. A setting may stand only in a value position, like every
run-time placeholder: it never picks a record type, a record, an address, a field, an app or an
action.
"""

from __future__ import annotations

import datetime
import json
import re

import frappe
from frappe import _

from jarvis.agents.date_forms import (
	DATE_LIKE,
	DATE_SHIFT_RE,
	MONTH_START,
	TODAY,
	WEEK_START,
	date_like,
	is_date,
)

# ``{{ name }}`` or ``{{ root.key }}``. Text in double braces that is not such a name (a JSON
# sample in a prompt) stays plain text.
# A date placeholder is captured with whatever follows ``today`` (or ``week_start``,
# ``month_start``), so a wrong form is refused at save instead of staying plain text.
# The date part is one greedy class (``date_forms.DATE_LIKE``) that takes the trailing spaces
# itself, and ``\}\}`` follows it with no ``\s*`` between: ``_name`` strips. A lazy class or a
# ``\s*`` beside the greedy one is quadratic on a run of spaces (ReDoS).
PLACEHOLDER_RE = re.compile(
	r"\{\{\s*(" + DATE_LIKE + r"|[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)?\s*)\}\}"
)
ROOTS = ("ask", "settings", "person")
# One step text longer than this is refused (``check``): a placeholder scan stays cheap.
MAX_TEXT = 100_000
DATE_FORMS = "{{today-7}}, {{today+7}}, {{week_start}} or {{month_start}} (days 0 to 3650, no spaces)"
# What ``{{person.x}}`` may read: a fixed list, never any field of the User.
PERSON_KEYS = ("full_name", "first_name", "email", "company", "currency", "country")
_DEFAULT_KEYS = ("company", "currency", "country")
# Params whose value (or, for ``defaults`` and ``settings``, whose values) may hold a run-time
# placeholder, per step type. ``filters`` is handled on its own (values only).
VALUE_PARAMS = {
	"think.json": ("prompt",),
	"agent.task": ("task",),
	"agent.ask": ("question",),
	"notify.owner": ("template",),
	"erp.create_draft": ("defaults",),
	"erp.update": ("defaults",),
	"erp.upsert": ("defaults",),
	"code.method": ("settings",),
}
FILTER_STEPS = ("erp.list", "check.exists", "erp.report")
UNKNOWN = "Step {0} has a placeholder Jarvis does not know: {1}."
BAD_DATE = (
	"Step {0} has a date placeholder Jarvis does not know: {1}. The date forms are "
	+ DATE_FORMS.replace("{", "{{").replace("}", "}}")
	+ ". Write one of them exactly."
)
TOO_LONG = "Step {0} has a text in {1} that is too long. Shorten it."
UNANSWERED = "Step {0} still has the question {1}. Answer it before you save."
NO_SETTINGS = "Step {0} uses the setting {1}, but this agent has no setting with that name."
NO_SETTING_VALUE = (
	"The setting {0} has no value, so this routine did not start. Set it in the agent's settings."
)
NOT_A_VALUE = (
	"Step {0} uses {1} in {2}. A value filled at run time may stand only in a filter value, "
	"a prompt, a fixed field value, the words of a notice or a calculation setting."
)


def tokens(text: str) -> list[str]:
	"""The placeholder names in ``text``: ``["today", "person.full_name"]``."""
	return [_name(m) for m in PLACEHOLDER_RE.finditer(text)] if isinstance(text, str) else []


def _name(match) -> str:
	return match.group(1).strip()


def date_value(name: str, today: str) -> str:
	"""The date text of the date placeholder ``name``, counted from ``today`` (``2026-12-07``)."""
	base = datetime.date.fromisoformat(str(today)[:10])
	if name == WEEK_START:
		base -= datetime.timedelta(days=base.weekday())
	elif name == MONTH_START:
		base = base.replace(day=1)
	elif name != TODAY:
		match = DATE_SHIFT_RE.match(name)
		days = int(match.group(2)) * (-1 if match.group(1) == "-" else 1)
		base += datetime.timedelta(days=days)
	return base.isoformat()


def date_words(name: str) -> str | None:
	"""A date placeholder in plain words (``today-7`` is "7 days ago"), None for any other name."""
	if not is_date(name):
		return None
	if name == TODAY:
		return _("today")
	if name == WEEK_START:
		return _("the start of this week")
	if name == MONTH_START:
		return _("the start of this month")
	sign, days = DATE_SHIFT_RE.match(name).groups()
	days = int(days)
	if days == 0:
		return _("today")
	if sign == "-":
		return _("1 day ago") if days == 1 else _("{0} days ago").format(days)
	return _("1 day from now") if days == 1 else _("{0} days from now").format(days)


def plain_words(text: str) -> str:
	"""``text`` with each date placeholder made words: "created before {{today-7}}" reads
	"created before 7 days ago". Other placeholders stay as they are."""
	return PLACEHOLDER_RE.sub(lambda m: date_words(_name(m)) or m.group(0), text)


def is_known(name: str) -> bool:
	if is_date(name):
		return True
	root, _sep, key = name.partition(".")
	if root == "person":
		return key in PERSON_KEYS
	return root in ROOTS and bool(key)


# The builder: {{ask.x}} at save


def fill_ask(node, answers: dict):
	"""``node`` with every ``{{ask.x}}`` replaced by ``answers[x]`` (a whole value keeps its
	type). A question with no answer is left as it is, so the save refuses it."""
	values = {f"ask.{k}": _whole(v) for k, v in (answers or {}).items()}
	return _fill(node, lambda name: name in values, values)


def _whole(value):
	"""A whole float answer (7.0, as JSON may send a number) as an int, so a text fill gives
	``{{today-7}}`` and not ``{{today-7.0}}``, which the save refuses."""
	if isinstance(value, float) and value.is_integer() and abs(value) < 1e15:
		return int(value)
	return value


# The save check


def check(n: int, step: str, params: dict, settings=()) -> None:
	"""Refuse an unknown placeholder, an unanswered question, a setting the agent does not
	declare (``settings``: its keys) and a run-time placeholder outside a value position. ``n`` is
	the step's place."""
	for text, value_position, where in _strings(step, params):
		if len(text) > MAX_TEXT:
			frappe.throw(_(TOO_LONG).format(n, where))
		for name in tokens(text):
			_check_one(n, name, value_position, where, settings)


def _check_one(n: int, name: str, value_position: bool, where: str, settings=()) -> None:
	shown = "{{" + name + "}}"
	if not is_known(name):
		frappe.throw(_(BAD_DATE if date_like(name) else UNKNOWN).format(n, shown))
	root = name.partition(".")[0]
	if root == "ask":
		frappe.throw(_(UNANSWERED).format(n, shown))
	if root == "settings" and name.partition(".")[2] not in (settings or ()):
		frappe.throw(_(NO_SETTINGS).format(n, name.partition(".")[2]))
	if not value_position:
		frappe.throw(_(NOT_A_VALUE).format(n, shown, where))


def _strings(step: str, params: dict):
	"""Every text in ``params`` as ``(text, is a value position, param name)``."""
	allowed = VALUE_PARAMS.get(step, ())
	for key, value in (params or {}).items():
		yield from _walk(key, False, key)
		if (key == "filters" and step in FILTER_STEPS) or key == "only_when":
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


def fill_run(rows: list[dict], user: str, agent: str | None = None) -> list[dict]:
	"""A copy of the step rows with every run-time placeholder filled for ``user``, today, and
	the settings of ``agent``. Rows without one come back unchanged. The values are read only when
	a row needs them. A setting with no value stops the run's start with a plain sentence."""
	if not any(_run_time(row) for row in rows or []):
		return rows
	values = run_values(user)
	values.update(_setting_values(agent, rows))
	for row in rows:
		for name in tokens(_row_text(row)):
			if is_date(name) and name not in values:
				values[name] = date_value(name, values[TODAY])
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


def _setting_values(agent: str | None, rows: list[dict]) -> dict:
	"""``{"settings.<key>": value}`` for each setting the rows use, read now (design SQ9: one edit
	reaches every routine). A key with no value, or no agent to read it from, is refused: left as
	text it would reach a filter as the words ``{{settings.x}}``."""
	wanted = {name for row in rows for name in tokens(_row_text(row)) if name.startswith("settings.")}
	if not wanted:
		return {}
	from jarvis.agents import agent_settings

	have = agent_settings.values_of(agent) if agent else {}
	out = {}
	for name in sorted(wanted):
		key = name.partition(".")[2]
		if key not in have:
			frappe.throw(_(NO_SETTING_VALUE).format(key))
		out[name] = have[key]
	return out


def _row_text(row: dict) -> str:
	text = (
		row.get("params_json") if isinstance(row.get("params_json"), str) else json.dumps(row.get("params"))
	)
	return text or ""


def _run_time(row: dict) -> bool:
	return any(
		name.partition(".")[0] in ("person", "settings") or is_date(name) for name in tokens(_row_text(row))
	)


def run_values(user: str) -> dict:
	"""``{"today": ..., "person.<key>": ...}`` for the run person. A value the person does
	not have is empty text. The other dates (``today-7``, ``week_start``) are made from ``today``
	by ``fill_run``, so a run has one date."""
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
		if whole and wanted(_name(whole)):
			return values[_name(whole)]
		return PLACEHOLDER_RE.sub(lambda m: _text(values[_name(m)]) if wanted(_name(m)) else m.group(0), node)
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
