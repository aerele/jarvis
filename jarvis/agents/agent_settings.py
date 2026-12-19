"""The settings of one user agent: what a routine reads as ``{{settings.key}}`` at run time.

Design: step library 1f and 2 (a setting may change a number or a word, never which record, field
or app: ``steps.placeholders`` allows it only in a value position), agent template part 6 (typed
questions with a default, at most 5, answered at install, edited later by the owner), SQ9 (read
fresh at every run, so one edit reaches every routine of the agent).

Where it lives: one ``Jarvis Agent Setting`` row per agent and key (a standalone DocType, not a
field of ``Jarvis User Agent``: the table is shared with the teammate work). A row holds the
declaration (key, label, type, choices, record type, lowest and highest, default) and the owner's
value. A value or default is JSON text, so a number stays a number and yes or no stays a flag.

Who may change a value: the agent's owner only (``access.may_edit``). A person who only uses the
agent never reads or changes them here; a routine of theirs still READS the value at run time
(system context: the value is the agent's, not the person's).
"""

from __future__ import annotations

import json
import math
import re

import frappe
from frappe import _

DOCTYPE = "Jarvis Agent Setting"
# At most this many settings on one agent (template TQ3: at most 5 install questions).
MAX_SETTINGS = 5
KINDS = ("number", "text", "choice", "yesno", "link")
# A stack names its yes or no type ``boolean`` (``stacks.model.SETTING_TYPES``).
KIND_ALIASES = {"boolean": "yesno"}
KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
MAX_LABEL = 140
MAX_TEXT = 500
MAX_CHOICES = 12
MAX_CHOICE = 60
SPEC_KEYS = ("key", "label", "type", "default", "choices", "doctype", "min", "max")

NOT_A_LIST = "Settings must be a list."
TOO_MANY = "An agent can have at most {0} settings."
BAD_KEY = "A setting needs a key of lowercase letters, digits and _, starting with a letter."
KEY_TWICE = "The setting {0} is named twice."
BAD_LABEL = "The setting {0} needs its words, at most {1} characters."
BAD_KIND = "The setting {0} must be a number, text, choice, yes or no, or a record."
BAD_CHOICES = "The setting {0} needs 2 to {1} short choices."
BAD_DOCTYPE = "The setting {0} needs a record type that exists on this site."
NOT_THE_AGENTS = "Only the owner of this agent can see or change its settings."
UNKNOWN = "This agent has no setting named {0}."
BAD_VALUE = "The answer to {0} is not valid: {1}"
NEEDS_NUMBER = "it must be a number"
NEEDS_RANGE = "it must be from {0} to {1}"
NEEDS_TEXT = "it must be text of at most {0} characters"
NEEDS_CHOICE = "it must be one of: {0}"
NEEDS_YESNO = "it must be yes or no"
NEEDS_RECORD = "there is no {0} with that name"
NO_AGENT = "Agent not found."


# Declarations


def check_specs(specs) -> list[dict]:
	"""The normalized declarations of ``specs`` (a list of dicts), or a plain refusal. Each is
	``{key, label, type, default, choices?, doctype?, min?, max?}``. A stack's ``boolean`` is
	``yesno``; a template question's ``text`` is the ``label``. The default must fit the type;
	only a record setting may have none."""
	if specs in (None, ""):
		return []
	if not isinstance(specs, list):
		frappe.throw(_(NOT_A_LIST))
	if len(specs) > MAX_SETTINGS:
		frappe.throw(_(TOO_MANY).format(MAX_SETTINGS))
	out, seen = [], set()
	for item in specs:
		spec = _one(item if isinstance(item, dict) else {})
		if spec["key"] in seen:
			frappe.throw(_(KEY_TWICE).format(spec["key"]))
		seen.add(spec["key"])
		out.append(spec)
	return out


def _one(item: dict) -> dict:
	key = item.get("key")
	if not isinstance(key, str) or not KEY_RE.match(key):
		frappe.throw(_(BAD_KEY))
	label = item.get("label", item.get("text"))
	if not isinstance(label, str) or not label.strip() or len(label) > MAX_LABEL:
		frappe.throw(_(BAD_LABEL).format(key, MAX_LABEL))
	kind = KIND_ALIASES.get(item.get("type"), item.get("type"))
	if kind not in KINDS:
		frappe.throw(_(BAD_KIND).format(key))
	spec = {"key": key, "label": label.strip(), "type": kind}
	if kind == "choice":
		choices = item.get("choices")
		if (
			not isinstance(choices, list)
			or not 2 <= len(choices) <= MAX_CHOICES
			or not all(isinstance(c, str) and c.strip() and len(c) <= MAX_CHOICE for c in choices)
		):
			frappe.throw(_(BAD_CHOICES).format(key, MAX_CHOICES))
		spec["choices"] = [c.strip() for c in choices]
	if kind == "link":
		doctype = item.get("doctype")
		if not isinstance(doctype, str) or not frappe.db.exists("DocType", doctype):
			frappe.throw(_(BAD_DOCTYPE).format(key))
		spec["doctype"] = doctype
	if kind == "number":
		for bound in ("min", "max"):
			if item.get(bound) is not None:
				spec[bound] = _number(item[bound], key)
	if "default" in item and item["default"] is not None:
		spec["default"] = _fits(spec, item["default"], system=True)
	elif kind != "link":
		frappe.throw(_("The setting {0} needs a default.").format(key))
	return spec


def _number(value, key: str):
	if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
		frappe.throw(_(BAD_VALUE).format(key, _(NEEDS_NUMBER)))
	return int(value) if float(value).is_integer() else value


def _fits(spec: dict, value, system: bool = False):
	"""``value`` as the type of the setting, or a plain refusal. ``system``: a default read at
	declaration (a record is not looked up: the person who answers picks their own record)."""
	key, kind = spec["key"], spec["type"]

	def refuse(why: str):
		frappe.throw(_(BAD_VALUE).format(spec.get("label") or key, why))

	if kind == "number":
		value = _number(value, key)
		low, high = spec.get("min"), spec.get("max")
		if (low is not None and value < low) or (high is not None and value > high):
			refuse(_(NEEDS_RANGE).format(low if low is not None else "-", high if high is not None else "-"))
		return value
	if kind == "yesno":
		if not isinstance(value, bool):
			refuse(_(NEEDS_YESNO))
		return value
	if not isinstance(value, str) or len(value) > MAX_TEXT or (kind != "text" and not value.strip()):
		refuse(_(NEEDS_TEXT).format(MAX_TEXT))
	if kind == "choice" and value not in spec.get("choices", []):
		refuse(_(NEEDS_CHOICE).format(", ".join(spec.get("choices", []))))
	if kind == "link" and not system and not frappe.db.exists(spec["doctype"], value):
		refuse(_(NEEDS_RECORD).format(spec["doctype"]))
	return value


# Reading (system context: the rows are the agent's; the callers check who asks)


def declared(agent: str) -> list[dict]:
	"""The declarations of ``agent`` with their values: ``[{key, label, type, default, value,
	choices?, doctype?, min?, max?}]``, in the order they were declared. ``value`` is the owner's
	answer, or None while the default stands."""
	# system context: the agent's own rows; the whitelisted callers check the owner first
	rows = frappe.get_all(
		DOCTYPE,
		filters={"agent": agent},
		fields=[
			"setting_key",
			"label",
			"kind",
			"choices_json",
			"link_doctype",
			"rules_json",
			"default_json",
			"value_json",
			"idx",
			"creation",
		],
		order_by="creation asc, setting_key asc",
	)
	return [_spec_of(r) for r in rows]


def _spec_of(row) -> dict:
	spec = {
		"key": row.setting_key,
		"label": row.label,
		"type": row.kind,
		"default": _load(row.default_json),
		"value": _load(row.value_json),
	}
	if row.kind == "choice":
		spec["choices"] = _load(row.choices_json) or []
	if row.kind == "link":
		spec["doctype"] = row.link_doctype
	if row.kind == "number":
		spec.update({k: v for k, v in (_load(row.rules_json) or {}).items() if k in ("min", "max")})
	return spec


def _load(text):
	if text in (None, ""):
		return None
	try:
		return json.loads(text)
	except (TypeError, ValueError):
		return None


def keys_of(agent: str) -> set[str]:
	"""The keys ``agent`` declares: what ``{{settings.key}}`` may name when a routine is saved."""
	if not agent or not isinstance(agent, str):
		return set()
	# system context: keys only, no values
	return set(frappe.get_all(DOCTYPE, filters={"agent": agent}, pluck="setting_key"))


def values_of(agent: str) -> dict:
	"""``{key: value}`` of ``agent``: the owner's answer, else the default. A setting with neither
	(a record setting nobody answered) is left out, so a routine that needs it stops at its start."""
	out = {}
	for spec in declared(agent):
		value = spec["value"] if spec["value"] is not None else spec["default"]
		if value is not None:
			out[spec["key"]] = value
	return out


# Writing


def declare(agent: str, specs, values: dict | None = None) -> list[dict]:
	"""Make the settings of ``agent`` exactly ``specs`` (checked: ``check_specs``), each with its
	``values`` answer when given (checked by type). A key that is no longer declared is removed;
	a key that stays keeps its answer unless a new one is given. For the person who makes the
	agent (an install, a save): the caller has checked that they own it."""
	specs = check_specs(specs)
	answers = _answers(specs, values)
	have = {
		r.setting_key: r.name
		for r in frappe.get_all(DOCTYPE, filters={"agent": agent}, fields=["name", "setting_key"])
	}
	for key in set(have) - {s["key"] for s in specs}:
		frappe.delete_doc(DOCTYPE, have[key], ignore_permissions=True, force=True)
	for spec in specs:
		fields = _fields_of(spec)
		if spec["key"] in answers:
			fields["value_json"] = json.dumps(answers[spec["key"]])
		if spec["key"] in have:
			doc = frappe.get_doc(DOCTYPE, have[spec["key"]])
			doc.update(fields)
			doc.save(ignore_permissions=True)
		else:
			doc = frappe.get_doc({"doctype": DOCTYPE, "agent": agent, "setting_key": spec["key"], **fields})
			doc.insert(ignore_permissions=True)
	return declared(agent)


def _fields_of(spec: dict) -> dict:
	return {
		"label": spec["label"],
		"kind": spec["type"],
		"choices_json": json.dumps(spec["choices"]) if spec.get("choices") else "",
		"link_doctype": spec.get("doctype") or "",
		"rules_json": json.dumps({k: spec[k] for k in ("min", "max") if k in spec})
		if spec["type"] == "number"
		else "",
		"default_json": json.dumps(spec["default"]) if "default" in spec else "",
	}


def _answers(specs: list[dict], values) -> dict:
	"""``{key: value}`` of the answers given for ``specs``, each fitted to its type. An answer for
	a key that is not declared is refused."""
	if not values:
		return {}
	if not isinstance(values, dict):
		frappe.throw(_(BAD_VALUE).format(_("the settings"), _(NOT_A_LIST)))
	by_key = {s["key"]: s for s in specs}
	out = {}
	for key, value in values.items():
		if key not in by_key:
			frappe.throw(_(UNKNOWN).format(key))
		if value is not None and value != "":
			out[key] = _fits(by_key[key], value)
	return out


def set_values(agent: str, values: dict, user: str) -> list[dict]:
	"""The owner's answers: ``{key: value}`` (None or empty puts the default back). Owner only."""
	if not frappe.db.exists("Jarvis User Agent", agent):
		frappe.throw(_(NO_AGENT), frappe.DoesNotExistError)
	if not _may_edit(agent, user):
		frappe.throw(_(NOT_THE_AGENTS), frappe.PermissionError)
	if not isinstance(values, dict):
		frappe.throw(_(BAD_VALUE).format(_("the settings"), _(NOT_A_LIST)))
	specs = {s["key"]: s for s in declared(agent)}
	for key in values:
		if key not in specs:
			frappe.throw(_(UNKNOWN).format(key))
	for key, value in values.items():
		row = frappe.db.get_value(DOCTYPE, {"agent": agent, "setting_key": key}, "name")
		# system context: the owner was checked above; the row is the agent's own
		stored = "" if value is None or value == "" else json.dumps(_fits(specs[key], value))
		frappe.db.set_value(DOCTYPE, row, "value_json", stored)
	return declared(agent)


def owner_view(agent: str, user: str) -> list[dict]:
	"""The settings of ``agent`` as the owner's screen shows them. Owner only."""
	if not _may_edit(agent, user):
		frappe.throw(_(NOT_THE_AGENTS), frappe.PermissionError)
	return declared(agent)


def _may_edit(agent: str, user: str) -> bool:
	from jarvis.agents import access

	return access.may_edit(agent, user)


def delete_for_agent(agent: str) -> None:
	"""The settings go with the agent (a link would block the delete)."""
	# system context: the person deleting the agent is its owner (checked by the agent's delete)
	for name in frappe.get_all(DOCTYPE, filters={"agent": agent}, pluck="name"):
		frappe.delete_doc(DOCTYPE, name, ignore_permissions=True, force=True)
