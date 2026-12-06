"""Simple controls for how a routine starts, for its screen (U11, wave 18).

The builder chat writes only manual, schedule and document_event starts
(``builder.BUILDER_TRIGGERS``). A person sets every kind on the routine's screen, so the
server gives the screen plain shapes and turns them into what the engine stores:

* Record conditions (document_event and state_reached): rows ``[{field, op, value}]``,
  all must hold, at most ``MAX_ROWS``. ``fields_view`` lists the fields a row may use for
  the caller (``triggers._check_field`` decides, plus a narrower type list); ``OPS`` maps
  each screen operator to the engine's grammar (``triggers.OPERATORS``).
* Schedules: ``{repeat, time, days, day_of_month}`` to and from a five field cron.
* App events: ``apps_view`` lists the agent's connected apps and their safe read actions,
  with the arguments a person fills.

What the simple shapes cannot say (a condition or cron written another way) is shown as
``{custom: True, text}`` and kept as stored when the person saves other settings.
"""

from __future__ import annotations

import json
import math
import re

import frappe
from frappe import _
from frappe.utils import cint, get_datetime, getdate

from jarvis.agents import schedule_text, triggers

# Record conditions

MAX_ROWS = 5
MAX_FIELDS = 60
MAX_OPTIONS = 50
MAX_LIST_VALUES = 20
MAX_TEXT = 140
MAX_LABEL = 80
# The screen's operator ids. ``engine``: the operator stored; ``none``: the value the
# engine compares with when the row takes no value (set / not set / changed).
OPS = {
	"is": {"engine": "=", "value": "one"},
	"is_not": {"engine": "!=", "value": "one"},
	"is_one_of": {"engine": "in", "value": "list"},
	"is_not_one_of": {"engine": "not in", "value": "list"},
	"greater_than": {"engine": ">", "value": "one"},
	"at_least": {"engine": ">=", "value": "one"},
	"less_than": {"engine": "<", "value": "one"},
	"at_most": {"engine": "<=", "value": "one"},
	"is_set": {"engine": "!=", "value": "none", "none": None},
	"is_not_set": {"engine": "=", "value": "none", "none": None},
	"changed": {"engine": "changed", "value": "none", "none": True},
}
_EQUAL = ("is", "is_not", "is_one_of", "is_not_one_of")
_ORDER = ("greater_than", "at_least", "less_than", "at_most")
_EMPTY = ("is_set", "is_not_set")
# Which operators each field kind takes. ``changed`` only for a record change start.
KIND_OPS = {
	"text": (*_EQUAL, *_EMPTY, "changed"),
	"link": (*_EQUAL, *_EMPTY, "changed"),
	"choice": (*_EQUAL, *_EMPTY, "changed"),
	"number": ("is", "is_not", *_ORDER, *_EMPTY, "changed"),
	"date": ("is", "is_not", *_ORDER, *_EMPTY, "changed"),
	"check": ("is", "changed"),
}
CHANGED_KINDS = ("document_event",)
OP_WORDS = {
	"is": "is",
	"is_not": "is not",
	"is_one_of": "is one of",
	"is_not_one_of": "is not one of",
	"greater_than": "is more than",
	"at_least": "is at least",
	"less_than": "is less than",
	"at_most": "is at most",
	"is_set": "is set",
	"is_not_set": "is empty",
	"changed": "changed",
}
DATE_OP_WORDS = {
	"greater_than": "is after",
	"at_least": "is on or after",
	"less_than": "is before",
	"at_most": "is on or before",
}
OP_LABELS = {
	"is": "is",
	"is_not": "is not",
	"is_one_of": "is one of",
	"is_not_one_of": "is not one of",
	"greater_than": "more than / after",
	"at_least": "at least / on or after",
	"less_than": "less than / before",
	"at_most": "at most / on or before",
	"is_set": "is set",
	"is_not_set": "is empty",
	"changed": "changed in this save",
}
# Field types a simple row may test, by kind. Everything else (long text, tables, files,
# code, HTML, passwords, breaks, Dynamic Link, Time, ...) is left out.
_TYPE_KINDS = {
	"Select": "choice",
	"Check": "check",
	"Link": "link",
	"Date": "date",
	"Datetime": "date",
	"Int": "number",
	"Long Int": "number",
	"Float": "number",
	"Currency": "number",
	"Percent": "number",
	"Data": "text",
	"Autocomplete": "text",
}
# Most useful first: status style choices, then choices and ticks, links, dates, numbers, text.
_RANK = {"choice": 1, "check": 1, "link": 2, "date": 3, "number": 4, "text": 5}
_STATUS_NAMES = ("status", "workflow_state")
DOCSTATUS_OPTIONS = (
	{"value": 0, "label": "Draft"},
	{"value": 1, "label": "Submitted"},
	{"value": 2, "label": "Cancelled"},
)
NO_TYPE = "You cannot start a routine from that kind of record."
NOT_A_FIELD = "The condition cannot use {0} of {1}. Pick a field from the list."
CUSTOM_WORDS = "A condition set another way"


def fields_view(doctype, user: str) -> dict:
	"""The fields of ``doctype`` a simple condition may use, for ``user``. Raises
	``frappe.PermissionError`` with ``NO_TYPE`` for a type that is missing, a child or single
	type, refused for routines, or one ``user`` cannot read (one sentence for all). No value of
	any record is read."""
	meta = readable_meta(doctype, user)
	return {
		"doctype": meta.name,
		"label": _(meta.name),
		"submittable": cint(meta.is_submittable),
		"fields": list(fields_of(meta, user).values()),
		"operators": [
			{
				"op": op,
				"label": OP_LABELS[op],
				"value": spec["value"],
				"kinds": [k for k, ops in KIND_OPS.items() if op in ops],
				"starts": list(CHANGED_KINDS) if op == "changed" else ["document_event", "state_reached"],
			}
			for op, spec in OPS.items()
		],
		"max_rows": MAX_ROWS,
		"max_list_values": MAX_LIST_VALUES,
		"max_text": MAX_TEXT,
	}


def readable_meta(doctype, user: str):
	if not isinstance(doctype, str) or not doctype.strip() or len(doctype) > MAX_TEXT:
		frappe.throw(_(NO_TYPE), frappe.PermissionError)
	doctype = doctype.strip()
	row = frappe.db.get_value("DocType", doctype, ["name", "istable", "issingle", "is_virtual"], as_dict=True)
	if (
		not row
		or cint(row.istable)
		or cint(row.issingle)
		or cint(row.is_virtual)
		or triggers.event_doctype_denied(row.name)
		or not frappe.has_permission(row.name, "read", user=user)
	):
		frappe.throw(_(NO_TYPE), frappe.PermissionError)
	return frappe.get_meta(row.name)


def fields_of(meta, user: str) -> dict[str, dict]:
	"""``{fieldname: FieldDTO}`` in screen order, at most ``MAX_FIELDS``. A field is listed
	only when the engine would let ``user`` test it (``triggers._check_field``: readable
	permlevel, not hidden unless it is the workflow state, not a password or table) and its
	type is a simple one (``_TYPE_KINDS``)."""
	state_field = triggers.workflow_state_field(meta.name)
	found = []
	for position, df in enumerate(meta.fields):
		kind = _TYPE_KINDS.get(df.fieldtype)
		if not kind or not df.fieldname or df.fieldname.startswith("_"):
			continue
		try:
			triggers._check_field(meta, df.fieldname, user)
		except triggers.ConditionError:
			continue
		item = {
			"fieldname": df.fieldname,
			"label": _short(_(df.label or df.fieldname), MAX_LABEL),
			"kind": kind,
		}
		if df.fieldname == state_field:
			item.update(kind="choice", options=_workflow_options(meta.name))
		elif kind == "choice":
			item["options"] = _select_options(df.options)
		elif kind == "link":
			item["link_doctype"] = df.options
		if item["kind"] == "choice" and not item["options"]:
			continue
		first = 0 if df.fieldname in _STATUS_NAMES or df.fieldname == state_field else _RANK[item["kind"]]
		found.append((first, position, item))
	if cint(meta.is_submittable):
		item = {
			"fieldname": "docstatus",
			"label": "Document status",
			"kind": "choice",
			"options": [dict(o) for o in DOCSTATUS_OPTIONS],
		}
		found.append((0, -1, item))
	found.sort(key=lambda t: (t[0], t[1]))
	return {item["fieldname"]: item for _rank, _pos, item in found[:MAX_FIELDS]}


def _select_options(raw) -> list[dict]:
	values = [v.strip() for v in str(raw or "").split("\n") if v.strip()]
	return [{"value": v, "label": _short(_(v), MAX_TEXT)} for v in values[:MAX_OPTIONS] if len(v) <= MAX_TEXT]


def _workflow_options(doctype: str) -> list[dict]:
	from frappe.model.workflow import get_workflow_name

	name = get_workflow_name(doctype)
	if not name:
		return []
	# a Workflow is site setup read for its state names only (get_cached_doc: a read, no change)
	states = [s.state for s in frappe.get_cached_doc("Workflow", name).states if s.state]
	unique = list(dict.fromkeys(states))[:MAX_OPTIONS]
	return [{"value": s, "label": _short(_(s), MAX_TEXT)} for s in unique]


def condition_from_rows(doctype, rows, start: str, user: str) -> str | None:
	"""The stored condition text for ``rows`` (None for no rows). Raises
	``frappe.ValidationError`` for a row the screen would not offer."""
	if not isinstance(rows, list):
		frappe.throw(_("The condition rows must be a list."))
	if len(rows) > MAX_ROWS:
		frappe.throw(_("A condition can have at most {0} rows.").format(MAX_ROWS))
	if not rows:
		return None
	meta = readable_meta(doctype, user)
	fields = fields_of(meta, user)
	condition: dict[str, dict] = {}
	for row in rows:
		field, op, operand = _row_test(row, fields, meta.name, start)
		tests = condition.setdefault(field, {})
		if OPS[op]["engine"] in tests:
			frappe.throw(_("Two rows test {0} the same way. Keep one.").format(fields[field]["label"]))
		tests[OPS[op]["engine"]] = operand
	# A single plain "is" stays in the short form, like {"status": "Overdue"}.
	short = {
		f: next(iter(t.values())) if list(t) == ["="] and t["="] is not None else t
		for f, t in condition.items()
	}
	return json.dumps(short)


def _row_test(row, fields: dict, doctype: str, start: str) -> tuple[str, str, object]:
	if not isinstance(row, dict) or set(row) - {"field", "op", "value"}:
		frappe.throw(_("Each condition row is {field, op, value}."))
	field, op = row.get("field"), row.get("op")
	if not isinstance(field, str) or field not in fields:
		frappe.throw(_(NOT_A_FIELD).format(str(field)[:MAX_LABEL], _(doctype)))
	item = fields[field]
	if (
		not isinstance(op, str)
		or op not in OPS
		or op not in KIND_OPS[item["kind"]]
		or (op == "changed" and start not in CHANGED_KINDS)
	):
		frappe.throw(_("{0} cannot use the test {1}.").format(item["label"], str(op)[:40]))
	spec = OPS[op]
	if spec["value"] == "none":
		return field, op, spec["none"]
	value = row.get("value")
	if spec["value"] == "list":
		if not isinstance(value, list) or not value or len(value) > MAX_LIST_VALUES:
			frappe.throw(_("{0} needs 1 to {1} values.").format(item["label"], MAX_LIST_VALUES))
		return field, op, [_typed(item, v) for v in value]
	if item["kind"] in ("text", "link", "choice") and op in _ORDER:
		frappe.throw(_("{0} cannot use the test {1}.").format(item["label"], op))
	return field, op, _typed(item, value)


def _typed(item: dict, value):
	"""``value`` as the field's kind holds it, or ``frappe.ValidationError``."""
	kind, label = item["kind"], item["label"]
	bad = _("The value for {0} does not fit.").format(label)
	if isinstance(value, (list, dict)) or value is None:
		frappe.throw(bad)
	if kind == "choice":
		for option in item["options"]:
			if str(option["value"]) == str(value) and not isinstance(value, bool):
				return option["value"]
		frappe.throw(_("Pick a value for {0} from its list.").format(label))
	if kind == "check":
		if value in (True, False, 0, 1, "0", "1"):
			return cint(value)
		frappe.throw(bad)
	if isinstance(value, bool):
		frappe.throw(bad)
	if kind == "number":
		try:
			number = float(value if isinstance(value, (int, float)) else str(value).strip())
		except (ValueError, OverflowError):  # an int too big for a float: not a usable number
			number = math.nan
		if not math.isfinite(number):
			frappe.throw(bad)
		return value if isinstance(value, (int, float)) else int(number) if number.is_integer() else number
	if not isinstance(value, (str, int, float)) or not str(value).strip():
		frappe.throw(bad)
	text = str(value).strip()
	if len(text) > MAX_TEXT:
		frappe.throw(_("The value for {0} can be at most {1} characters.").format(label, MAX_TEXT))
	if kind == "date":
		try:
			(get_datetime if " " in text or "T" in text else getdate)(text)
		except Exception:
			frappe.throw(_("The value for {0} must be a date like 2026-12-31.").format(label))
	return text


def condition_view(doctype, raw, start: str, user: str) -> dict | None:
	"""The stored condition for the screen: ``{custom: False, rows, text}`` when the simple
	rows can say it (for ``user``), else ``{custom: True, text}``; None when there is none."""
	if not raw or not str(raw).strip():
		return None
	try:
		with triggers._keep_messages():  # a refusal here only means "not simple"
			meta = readable_meta(doctype, user)
			fields = fields_of(meta, user)
			rows = _rows_of(triggers.parse_condition(raw), fields, meta.name, start)
	except Exception:
		return {"custom": True, "text": _custom_words(doctype, raw)}
	return {"custom": False, "rows": rows, "text": rows_words(rows, fields)}


_FROM_ENGINE = {"in": "is_one_of", "not in": "is_not_one_of", ">": "greater_than", ">=": "at_least"}
_FROM_ENGINE.update({"<": "less_than", "<=": "at_most"})


def _rows_of(condition: dict, fields: dict, doctype: str, start: str) -> list[dict]:
	rows = []
	for field, test in triggers._clauses(condition):
		for op, operand in test:
			rows.append(_row_from_engine(field, op, operand))
	if not rows or len(rows) > MAX_ROWS:
		raise ValueError("not simple")
	for row in rows:  # raises for anything the screen would refuse
		_row_test(row, fields, doctype, start)
	return rows


def _row_from_engine(field: str, op: str, operand) -> dict:
	if op == "=":
		return (
			{"field": field, "op": "is_not_set"}
			if operand is None
			else {"field": field, "op": "is", "value": operand}
		)
	if op == "!=":
		return (
			{"field": field, "op": "is_set"}
			if operand is None
			else {"field": field, "op": "is_not", "value": operand}
		)
	if op == "changed":
		if operand is not True:
			raise ValueError("not simple")
		return {"field": field, "op": "changed"}
	return {"field": field, "op": _FROM_ENGINE[op], "value": operand}


def rows_words(rows: list[dict], fields: dict) -> str:
	"""The rows in words, like: Status is Overdue and Grand Total is more than 10000."""
	return " and ".join(_row_words(row, fields[row["field"]]) for row in rows)


def _row_words(row: dict, item: dict) -> str:
	op, kind = row["op"], item["kind"]
	if kind == "check" and op == "is":
		return f"{item['label']} is {'on' if cint(row.get('value')) else 'off'}"
	words = DATE_OP_WORDS.get(op, OP_WORDS[op]) if kind == "date" else OP_WORDS[op]
	if OPS[op]["value"] == "none":
		return f"{item['label']} {words}"
	values = row["value"] if isinstance(row["value"], list) else [row["value"]]
	shown = [_value_words(item, v) for v in values]
	joined = shown[0] if len(shown) == 1 else ", ".join(shown[:-1]) + " or " + shown[-1]
	return f"{item['label']} {words} {joined}"


def _value_words(item: dict, value) -> str:
	for option in item.get("options") or []:
		if str(option["value"]) == str(value):
			return str(option["label"])
	return str(value)


_ENGINE_WORDS = {"=": "is", "!=": "is not", "in": "is one of", "not in": "is not one of", ">": "is more than"}
_ENGINE_WORDS.update({">=": "is at least", "<": "is less than", "<=": "is at most"})


def _custom_words(doctype, raw) -> str:
	"""Plain words for a stored condition the rows cannot say, with field labels."""
	try:
		meta = frappe.get_meta(doctype) if doctype and frappe.db.exists("DocType", doctype) else None
		parts = []
		for field, tests in triggers._clauses(triggers.parse_condition(raw)):
			df = meta.get_field(field) if meta else None
			label = _(df.label) if df and df.label else field
			for op, operand in tests:
				if op == "changed":
					parts.append(f"{label} {'changed' if operand else 'did not change'}")
				elif operand is None:
					parts.append(f"{label} {'is empty' if op == '=' else 'is set'}")
				else:
					shown = ", ".join(map(str, operand)) if isinstance(operand, list) else str(operand)
					parts.append(f"{label} {_ENGINE_WORDS[op]} {_short(shown, MAX_TEXT)}")
		return " and ".join(parts) or CUSTOM_WORDS
	except Exception:
		return CUSTOM_WORDS


def same_condition(stored, new) -> bool:
	"""Whether two stored conditions test the same thing ({"a": 1} is {"a": {"=": 1}})."""

	def canonical(raw):
		if not raw or not str(raw).strip():
			return None
		try:
			return {f: dict(t) for f, t in triggers._clauses(triggers.parse_condition(raw))}
		except Exception:
			return raw

	return canonical(stored) == canonical(new)


# Schedules

REPEATS = ("daily", "weekdays", "weekly", "monthly")
SCHEDULE_KEYS = ("repeat", "time", "days", "day_of_month")
_TIME = re.compile(r"([01][0-9]|2[0-3]):([0-5][0-9])")
_DAY_OF_MONTH = re.compile(r"[0-9]{1,2}")
_DAY_NUMBERS = {name: n for n, name in enumerate(schedule_text.DAYS)}


def cron_from_simple(settings: dict) -> str:
	"""The cron for ``{repeat, time, days, day_of_month}``. Raises ``frappe.ValidationError``
	with a plain sentence for any value, of any JSON type (never a TypeError)."""
	repeat, at = settings.get("repeat"), settings.get("time")
	if not isinstance(repeat, str) or repeat not in REPEATS:
		frappe.throw(_("Pick how often: every day, weekdays, chosen days or monthly."))
	match = _TIME.fullmatch(at) if isinstance(at, str) else None
	if not match:
		frappe.throw(_("Write the time as HH:MM, like 09:30."))
	hour, minute = int(match.group(1)), int(match.group(2))
	days, dom = settings.get("days"), settings.get("day_of_month")
	if repeat != "weekly" and days not in (None, []):
		frappe.throw(_("Pick days only for chosen days."))
	if repeat != "monthly" and dom not in (None, ""):
		frappe.throw(_("Pick a day of the month only for monthly."))
	if repeat == "weekly":
		if (
			not isinstance(days, list)
			or not days
			or not all(isinstance(d, str) and d in _DAY_NUMBERS for d in days)
		):
			frappe.throw(_("Pick one or more days, like Monday."))
		numbers = sorted({_DAY_NUMBERS[d] for d in days})
		if len(numbers) == 7:
			repeat = "daily"
		elif numbers == [1, 2, 3, 4, 5]:
			repeat = "weekdays"
		else:
			return f"{minute} {hour} * * {','.join(map(str, numbers))}"
	if repeat == "monthly":
		# ASCII digits only, at most two: "²" and a string of thousands of digits pass isdigit
		# and then fail int().
		if isinstance(dom, bool) or not (
			isinstance(dom, int) or (isinstance(dom, str) and _DAY_OF_MONTH.fullmatch(dom))
		):
			frappe.throw(_("Pick a day of the month from 1 to 31."))
		if not 1 <= int(dom) <= 31:
			frappe.throw(_("Pick a day of the month from 1 to 31."))
		return f"{minute} {hour} {int(dom)} * *"
	return f"{minute} {hour} * * {'1-5' if repeat == 'weekdays' else '*'}"


def simple_from_cron(cron) -> dict | None:
	"""``{repeat, time, days, day_of_month}`` when ``cron_from_simple`` makes exactly this
	cron again, else None (a custom schedule)."""
	fields = str(cron or "").split()
	if len(fields) != 5 or not all(f.isdigit() for f in fields[:2]):
		return None
	minute, hour, dom, month, dow = fields
	out = {"repeat": None, "time": f"{int(hour):02d}:{int(minute):02d}", "days": [], "day_of_month": None}
	if month != "*":
		return None
	if dom == "*" and dow == "*":
		out["repeat"] = "daily"
	elif dom == "*" and dow == "1-5":
		out["repeat"] = "weekdays"
	elif dom == "*" and re.fullmatch(r"[0-6](,[0-6])*", dow):
		out.update(repeat="weekly", days=[schedule_text.DAYS[int(d)] for d in dow.split(",")])
	elif dow == "*" and dom.isdigit():
		out.update(repeat="monthly", day_of_month=int(dom))
	else:
		return None
	try:
		with triggers._keep_messages():
			again = cron_from_simple({k: v for k, v in out.items() if v not in (None, [])})
	except Exception:
		return None
	return out if again == " ".join(fields) else None


def schedule_view(cron, tz) -> dict:
	"""The stored schedule for the screen: the simple shape plus its words, or custom."""
	text, custom = schedule_text.plain(cron, tz)
	simple = simple_from_cron(cron)
	if simple is None:
		return {"custom": True, "text": text}
	if custom and simple["repeat"] == "weekly":
		text = _days_words(simple, tz)
	return {"custom": False, **simple, "text": text}


def _days_words(simple: dict, tz) -> str:
	"""Chosen week days in words ("Every Monday, Wednesday and Friday at 7:00 AM").
	``schedule_text`` does not say a day list yet: its table must stay equal to the SPA's
	(``agentRoutineWhen.js``), so the routine list still says "On a custom schedule"."""
	hour, minute = (int(x) for x in simple["time"].split(":"))
	at = schedule_text.clock(hour, minute, schedule_text.hour12_for_site())
	days = simple["days"]
	text = f"Every {', '.join(days[:-1])} and {days[-1]} at {at}"
	own = schedule_text.own_timezone()
	return text + (f" ({tz})" if tz and not schedule_text.same_zone(tz, own) else "")


# App events

MAX_ACTIONS = 50
MAX_ARGS = 20
MAX_DESCRIPTION = 200
_ARG_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]{0,63}")
_JSON_KINDS = {"string": "text", "integer": "number", "number": "number", "boolean": "check"}


def apps_view(agent: str, user: str) -> dict:
	"""``{apps: [{key, label, actions: [{id, label, description, args}]}], ...}``: the apps on
	the agent's list that ``user`` has connected and ready now (``agent_apps.connected_apps``)
	and, for each, the actions a routine may poll (a safe read, ``broker.is_safe_read``) whose
	required arguments the screen can fill. Runs as the session user, who must be ``user``."""
	from jarvis.agents import agent_apps, trigger_apps

	ready = {a["key"]: a for a in agent_apps.connected_apps()} if frappe.session.user == user else {}
	listed = [ready[key] for key in agent_apps.keys(agent) if key in ready]
	rows = _connector_rows([app["connector"] for app in listed])
	apps = []
	for app in listed:
		row = rows.get(app["connector"]) or {}
		schemas = _schemas_of(row.get("tools_cache"))  # parsed once per app, not once per action
		actions = [a for a in (_action_view(row, c, schemas) for c in row.get("allowed_actions") or []) if a]
		if actions:
			apps.append(
				{
					"key": app["key"],
					"label": _short(app["label"], MAX_LABEL),
					"actions": actions[:MAX_ACTIONS],
				}
			)
	return {
		"apps": apps,
		"every_minutes": trigger_apps.EVERY_MINUTES,
		"max_on_per_person": trigger_apps.MAX_ENABLED_PER_OWNER,
	}


def _connector_rows(names: list[str]) -> dict[str, dict]:
	"""``{connector name: {allowed_actions, tools_cache}}`` with only what the list needs: the
	action flags (``action_rows.by_parent``, one query) and the tools cache (one bounded
	``get_values``), never the whole row or its credential. ``names`` come from
	``connected_apps``, a permission-checked list for the session user."""
	from jarvis.connectors import action_rows

	if not names:
		return {}
	children = action_rows.by_parent(names, ["action", "allowed", "read_only", "destructive", "description"])
	caches = frappe.db.get_values(
		action_rows.CONNECTOR_DOCTYPE, {"name": ["in", names]}, ["name", "tools_cache"], as_dict=True
	)
	cache_of = {r.name: r.tools_cache for r in caches}
	return {n: {"allowed_actions": children.get(n, []), "tools_cache": cache_of.get(n)} for n in names}


def _schemas_of(cache) -> dict:
	"""``{action: inputSchema}`` from a connector's tools cache (the ``tools_cache`` contract
	``policy.input_schema`` reads: a list of tools, or ``{"tools": [...]}``; the first tool of a
	name wins, as there). Empty when the cache is missing or does not parse."""
	if not cache:
		return {}
	try:
		data = json.loads(cache) if isinstance(cache, str) else cache
	except (ValueError, TypeError, RecursionError):
		return {}
	tools = data.get("tools") if isinstance(data, dict) else data
	schemas = {}
	for tool in tools if isinstance(tools, list) else []:
		if isinstance(tool, dict) and isinstance(tool.get("name"), str):
			schemas.setdefault(tool["name"], tool.get("inputSchema"))
	return schemas


def _action_view(row, child, schemas: dict) -> dict | None:
	from jarvis.connectors import broker

	action = child.get("action")
	if (
		not isinstance(action, str)
		or not action
		or len(action) > MAX_TEXT
		or not broker.is_safe_read(row, action)
	):
		return None
	args = args_of(schemas.get(action))
	if args is None:
		return None
	return {
		"id": action,
		"label": _short(action.replace("_", " ").replace("-", " ").strip().capitalize(), MAX_LABEL),
		"description": _short(child.get("description") or "", MAX_DESCRIPTION),
		"args": args,
	}


def args_of(schema) -> list[dict] | None:
	"""The arguments a person fills, from the app's cached ``inputSchema`` (untrusted: only
	names, simple types, enums and titles are read, all capped). None when a required
	argument is not a simple one (the screen cannot fill it, so the action is not offered)."""
	if not isinstance(schema, dict):
		return []
	props = schema.get("properties")
	if not isinstance(props, dict):
		return []
	required = schema.get("required") if isinstance(schema.get("required"), list) else []
	out = []
	for name, prop in props.items():
		item = _arg_view(name, prop, name in required)
		if item is None:
			if name in required:
				return None
			continue
		out.append(item)
	out.sort(key=lambda a: not a["required"])
	if any(a["required"] for a in out[MAX_ARGS:]):
		return None
	return out[:MAX_ARGS]


def _arg_view(name, prop, required: bool) -> dict | None:
	if not isinstance(name, str) or not _ARG_NAME.fullmatch(name) or not isinstance(prop, dict):
		return None
	kinds = prop.get("type") if isinstance(prop.get("type"), list) else [prop.get("type")]
	kind = next((_JSON_KINDS[k] for k in kinds if k in _JSON_KINDS), None)
	if kind is None:
		return None
	if kind == "text" and prop.get("format") in ("date", "date-time"):
		kind = "date"
	title = prop.get("title") if isinstance(prop.get("title"), str) else ""
	item = {
		"name": name,
		"label": _short(title or name.replace("_", " ").capitalize(), MAX_LABEL),
		"kind": kind,
		"required": bool(required),
		"help": _short(
			prop.get("description") if isinstance(prop.get("description"), str) else "", MAX_DESCRIPTION
		),
	}
	enum = prop.get("enum")
	if isinstance(enum, list) and enum:
		values = [v for v in enum if isinstance(v, (str, int, float)) and not isinstance(v, bool)]
		if not values:
			return None
		item.update(
			kind="choice",
			options=[{"value": v, "label": _short(str(v), MAX_TEXT)} for v in values[:MAX_OPTIONS]],
		)
	return item


def check_app_args(user: str, config: dict) -> None:
	"""The app event fits the list the screen shows (``apps_view``): the app is connected and
	ready for ``user`` now, and ``args`` hold only listed arguments, every required one, each
	value of its kind, then pass the app's own schema (``policy.argument_error``). An action
	with no known schema takes no arguments. Run after ``trigger_apps._check_app`` (the agent's
	list and the safe read)."""
	from jarvis._session import impersonate
	from jarvis.agents import agent_apps
	from jarvis.connectors import policy

	with impersonate(user):
		ready = {a["key"]: a["connector"] for a in agent_apps.connected_apps()}
		row = (
			_connector_rows([ready[config["app"]]]).get(ready[config["app"]])
			if config["app"] in ready
			else None
		)
	if row is None:
		frappe.throw(_("You have not connected {0} yet.").format(config["app"]))
	action = config["action"]
	args = config.get("args") or {}
	if not isinstance(args, dict):
		frappe.throw(_("The app event's arguments must be a JSON object of at most 2 KB."))
	schema = policy.input_schema(row, action)
	listed = args_of(schema)
	if listed is None:
		frappe.throw(
			_(
				"A routine cannot check {0} from this screen: it needs settings the screen cannot fill."
			).format(action)
		)
	if isinstance(schema, dict) and isinstance(schema.get("properties"), dict):
		names = {a["name"]: a for a in listed}
		since = config.get("since_arg")
		unknown = sorted(set(args) - set(names) - ({since} if isinstance(since, str) else set()))
		if unknown:
			frappe.throw(_("{0} does not take these settings: {1}.").format(action, ", ".join(unknown)[:200]))
		for arg in listed:
			value = args.get(arg["name"])
			if value in (None, ""):
				if arg["required"]:
					frappe.throw(_("Fill in {0}.").format(arg["label"]))
				continue
			_check_arg_value(arg, value)
	elif args:
		frappe.throw(_("{0} takes no settings here.").format(action))
	error = policy.argument_error(row, action, args, schema)
	if error:
		frappe.throw(_("The settings do not fit {0}: {1}").format(action, _short(error[1], MAX_DESCRIPTION)))


def _check_arg_value(arg: dict, value) -> None:
	bad = _("The value for {0} does not fit.").format(arg["label"])
	kind = arg["kind"]
	if kind == "choice":
		if isinstance(value, bool) or value not in [o["value"] for o in arg["options"]]:
			frappe.throw(_("Pick a value for {0} from its list.").format(arg["label"]))
	elif kind == "check":
		if not isinstance(value, bool):
			frappe.throw(bad)
	elif kind == "number":
		if isinstance(value, bool) or not isinstance(value, (int, float)) or not _finite(value):
			frappe.throw(bad)
	elif not isinstance(value, str) or len(value) > MAX_TEXT * 4:
		frappe.throw(bad)


def _finite(value) -> bool:
	"""A finite number; an int too big for a float is not one (``math.isfinite`` raises)."""
	try:
		return math.isfinite(value)
	except OverflowError:
		return False


def _short(text, limit: int) -> str:
	text = str(text or "").strip()
	return text if len(text) <= limit else text[: limit - 3].rstrip() + "..."
