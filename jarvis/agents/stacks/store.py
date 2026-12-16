"""Site stacks: save, check, publish, share and copy (design 2f "Site stacks", 2g, 2h; M-124,
M-126, M-127).

The plain functions here are what the API (``jarvis.agents.stacks.api``) and the builder call.
Each takes the acting person and checks them; nothing here trusts the caller.

- ``save``: make or change a stack (owner). The checks run on every save; warnings and errors
  are stored on the stack and returned.
- ``publish``: zero errors, then a frozen ``Jarvis Agent Stack Version`` with the next version
  number. A published version never changes.
- ``set_access``: Private or Shared with users or roles, as agents.
"""

from __future__ import annotations

import json

import frappe
from frappe import _
from frappe.utils import escape_html

from jarvis.agents import own_skills
from jarvis.agents.stacks import lint, model, semver, sharing

STACK = sharing.STACK
VERSION = sharing.VERSION
SKILL_FIELD = "skills"
PLAYBOOK_FIELD = "playbooks"
# What the content of a stack is (a change marks a published stack as changed). Sharing is not
# content: it does not change what an agent gets.
CONTENT_FIELDS = ("stack_name", "description", "principles", "tools_json", "needs_json", "settings_json")
# What ``save`` accepts from a person. Anything else is refused.
SAVE_KEYS = frozenset(
	{"stack_name", "description", "principles", "tools", "needs", "settings", "skills", "playbooks"}
)
# Storage limits a save never passes (the stack checks are stricter and block Publish). They
# keep a draft in progress saveable while holding the row to a sane size.
MAX_ROWS = 20
MAX_TEXT = 4000
# The version part a Publish raises when the caller does not say (ASSUMED: the design says only
# "version raised by the platform"; the first Publish is 1.0.0).
DEFAULT_LEVEL = "minor"


# --------------------------------------------------------------------------- #
# controller helpers
# --------------------------------------------------------------------------- #
def refuse_tool_write() -> None:
	from jarvis.tools.registry import in_tool_dispatch

	# The one exception: the root agent's save tools, after the person confirmed the card
	# (``jarvis.agents.builder.write_scope``), as for agents and routines.
	if in_tool_dispatch() and not frappe.flags.get("agent_builder_save"):
		frappe.throw(
			_("Stacks can only be changed on the Stacks page, not from a chat."), frappe.PermissionError
		)


def new_stack_id(stack_name) -> str:
	"""``site.<name>``, unique on the site, the name at most ``model.MAX_STACK_NAME`` long.
	``jarvis-`` is kept for Jarvis, so it is dropped from the front of a name."""
	slug = own_skills.slugify(stack_name)
	while slug.startswith(model.RESERVED_NAME_PREFIX):
		slug = slug[len(model.RESERVED_NAME_PREFIX) :]
	while model.stack_key(f"{model.SITE}.{slug}").startswith(model.AERELE):
		slug = f"my-{slug}"  # ``aerele`` keys are Aerele's: see ``model.stack_key``
	slug = slug[: model.MAX_STACK_NAME].strip("-") or "stack"
	# system context: ids of every owner's stacks. Two stacks never share a wire key
	# (``model.stack_key``: ``site.a-b`` and ``site.ab`` would), so one agent can pin both.
	taken = {model.stack_key(i) for i in frappe.get_all(STACK, pluck="stack_id") if i}
	candidate, n = f"{model.SITE}.{slug}", 1
	while model.stack_key(candidate) in taken:
		n += 1
		tail = f"-{n}"
		candidate = f"{model.SITE}.{slug[: model.MAX_STACK_NAME - len(tail)].strip('-')}{tail}"
	return candidate


def tidy(doc) -> None:
	"""Tidy the row in place and refuse what a stack row must never hold."""
	doc.stack_name = " ".join(str(doc.stack_name or "").split())
	if not doc.stack_name:
		frappe.throw(_("Give the stack a name."))
	if len(doc.stack_name) > model.MAX_NAME:
		frappe.throw(_("The name can be at most {0} characters.").format(model.MAX_NAME))
	doc.description = " ".join(str(doc.description or "").split())
	doc.principles = str(doc.principles or "").strip()
	for label, value in ((_("The description"), doc.description), (_("The rules"), doc.principles)):
		if len(value) > MAX_TEXT:
			frappe.throw(_("{0} can be at most {1} characters.").format(label, MAX_TEXT))
	doc.tools_json = _json_field(doc.tools_json, list, _("Tools must be a list of tool names."))
	doc.needs_json = _json_field(doc.needs_json, dict, _("Needs must be an object."))
	doc.settings_json = _json_field(doc.settings_json, list, _("Install questions must be a list."))
	_tidy_skills(doc)
	_tidy_playbooks(doc)


def _json_field(raw, kind: type, sentence: str) -> str:
	if raw is None or (isinstance(raw, str) and not raw.strip()):
		value = kind()
	elif isinstance(raw, str):
		try:
			value = json.loads(raw)
		except ValueError:
			value = None
	else:
		value = raw
	if not isinstance(value, kind):
		frappe.throw(sentence)
	return json.dumps(value, sort_keys=True, ensure_ascii=False)


def _tidy_skills(doc) -> None:
	rows = doc.get(SKILL_FIELD) or []
	if len(rows) > MAX_ROWS:
		frappe.throw(_("A stack can hold at most {0} skills.").format(model.MAX_SKILLS))
	seen = set()
	for row in rows:
		row.skill_name = own_skills.slugify(row.skill_name)
		if not row.skill_name:
			frappe.throw(_("Every skill needs a name, with letters or digits."))
		if row.skill_name in seen:
			frappe.throw(_("Two skills are named {0}. Give each skill its own name.").format(row.skill_name))
		seen.add(row.skill_name)
		row.description = " ".join(str(row.description or "").split())
		row.body = own_skills.strip_front_matter(str(row.body or "")).strip()
		if len(row.body) > model.MAX_SKILL_BODY or len(row.description) > MAX_TEXT:
			frappe.throw(
				_("The skill {0} is too long: at most {1} characters of instructions.").format(
					row.skill_name, model.MAX_SKILL_BODY
				)
			)


def _tidy_playbooks(doc) -> None:
	rows = doc.get(PLAYBOOK_FIELD) or []
	if len(rows) > MAX_ROWS:
		frappe.throw(_("A stack can hold at most {0} ready routines.").format(MAX_ROWS))
	seen = set()
	for row in rows:
		row.playbook_key = own_skills.slugify(row.playbook_key).replace("-", "_")
		if not row.playbook_key:
			frappe.throw(_("Every ready routine needs a key, with letters or digits."))
		if row.playbook_key in seen:
			frappe.throw(_("Two ready routines use the key {0}.").format(row.playbook_key))
		seen.add(row.playbook_key)
		raw = row.playbook_json
		try:
			value = json.loads(raw) if isinstance(raw, str) else raw
		except ValueError:
			value = None
		if not isinstance(value, dict):
			frappe.throw(_("The ready routine {0} must be a JSON object.").format(row.playbook_key))
		value["key"] = row.playbook_key
		row.title = str(value.get("title") or "")[:140]
		row.playbook_json = json.dumps(value, sort_keys=True, ensure_ascii=False)


def check(doc) -> tuple[lint.Result, dict]:
	"""L1 to L9 on the row as the next Publish would see it, and its cost. Changes nothing."""
	stack = model.from_doc(doc, version=semver.bump(doc.version, DEFAULT_LEVEL) if doc.version else None)
	return lint.lint(stack, _context()), model.cost_of(stack)


def check_into(doc) -> lint.Result:
	"""Run L1 to L9 on the row (soft: nothing here blocks the save) and store the findings and
	the cost on it."""
	result, cost = check(doc)
	doc.lint_json = json.dumps(result.as_list(), ensure_ascii=False)
	doc.cost_json = json.dumps(cost, sort_keys=True)
	return result


def _context() -> lint.Context:
	from jarvis.agents.stacks import env

	return env.site_context()


def content_signature(doc) -> tuple:
	"""Everything an agent would get from the row, to tell whether a save changed it."""
	return (
		tuple(str(doc.get(f) or "") for f in CONTENT_FIELDS),
		tuple((r.get("skill_name"), r.get("description"), r.get("body")) for r in doc.get(SKILL_FIELD) or []),
		tuple(
			(r.get("playbook_key"), str(r.get("playbook_json") or "")) for r in doc.get(PLAYBOOK_FIELD) or []
		),
	)


def delete_versions(stack: str) -> None:
	# system context: the owner's delete of their own stack takes its frozen versions with it.
	for name in frappe.get_all(VERSION, filters={"stack": stack}, pluck="name"):
		frappe.delete_doc(VERSION, name, ignore_permissions=True, flags=frappe._dict(from_stack_delete=True))


# --------------------------------------------------------------------------- #
# the person's actions
# --------------------------------------------------------------------------- #
def owned_doc(name: str, user: str):
	if not sharing.may_edit(name, user):
		frappe.throw(_("This stack was not found, or it belongs to someone else."), frappe.PermissionError)
	return frappe.get_doc(STACK, name)


def save(user: str, values: dict, name: str | None = None):
	"""Make a stack (``name`` None) or change the owner's stack ``name`` with ``values`` (keys
	in ``SAVE_KEYS``: ``stack_name``, ``description``, ``principles``, ``tools`` (list),
	``needs`` (object), ``settings`` (list), ``skills`` ([{name, description, body}]),
	``playbooks`` ([routine object with a ``key``])). Returns the saved document."""
	unknown = sorted(set(values) - SAVE_KEYS)
	if unknown:
		frappe.throw(_("A stack has no field {0}.").format(escape_html(", ".join(unknown))))
	if name:
		doc = owned_doc(name, user)
	else:
		if not frappe.has_permission(STACK, "create", user=user):
			frappe.throw(_("You cannot make stacks on this site."), frappe.PermissionError)
		doc = frappe.new_doc(STACK)
	apply_values(doc, values)
	if doc.is_new():
		doc.insert()
	else:
		doc.save()
	return doc


def apply_values(doc, values: dict) -> None:
	for key in ("stack_name", "description", "principles"):
		if key in values:
			doc.set(key, values[key])
	for key, field in (("tools", "tools_json"), ("needs", "needs_json"), ("settings", "settings_json")):
		if key in values:
			doc.set(field, values[key] if isinstance(values[key], str) else json.dumps(values[key]))
	if "skills" in values:
		doc.set(SKILL_FIELD, [])
		for item in _items(values["skills"], _("skills")):
			doc.append(
				SKILL_FIELD,
				{
					"skill_name": item.get("skill_name") or item.get("name"),
					"description": item.get("description"),
					"body": item.get("body"),
				},
			)
	if "playbooks" in values:
		doc.set(PLAYBOOK_FIELD, [])
		for item in _items(values["playbooks"], _("ready routines")):
			doc.append(PLAYBOOK_FIELD, {"playbook_key": item.get("key"), "playbook_json": json.dumps(item)})


def _items(value, label: str) -> list[dict]:
	if isinstance(value, str):
		try:
			value = json.loads(value)
		except ValueError:
			value = None
	if not isinstance(value, list) or any(not isinstance(v, dict) for v in value):
		frappe.throw(_("The {0} must be a list of objects.").format(label))
	return value


def set_access(user: str, name: str, visibility: str, access: list):
	"""Private, or Shared with ``access`` = ``[{principal_type, principal}]``. Owner only."""
	doc = owned_doc(name, user)
	if visibility not in (sharing.PRIVATE, sharing.SHARED):
		frappe.throw(_("Choose Private or Shared."))
	doc.visibility = visibility
	doc.set("access", [])
	for row in _items(access or [], _("people to share with")):
		doc.append("access", {"principal_type": row.get("principal_type"), "principal": row.get("principal")})
	doc.save()
	return doc


def publish(user: str, name: str, level: str = DEFAULT_LEVEL):
	"""Publish the owner's stack as a new frozen version. Zero errors are needed; warnings are
	returned with the result. Returns ``(stack doc, version doc, result)``."""
	if level not in semver.LEVELS:
		frappe.throw(_("Raise the major, minor or patch number."))
	doc = owned_doc(name, user)
	if doc.status == sharing.PUBLISHED and not doc.has_changes:
		frappe.throw(_("Nothing changed since version {0}.").format(doc.version))
	number = semver.bump(doc.version, level) if doc.version else semver.FIRST
	stack = model.from_doc(doc, version=number)
	result = lint.lint(stack, _context())
	if result.errors:
		first = result.errors[0]
		frappe.throw(
			_("Fix the stack before you publish it ({0} to fix). First: {1}").format(
				len(result.errors), escape_html(first.message)
			)
		)
	before = previous_snapshot(doc)
	snapshot = model.snapshot(stack)
	version = frappe.get_doc(
		{
			"doctype": VERSION,
			"stack": doc.name,
			"version": number,
			"snapshot_json": json.dumps(snapshot, sort_keys=True, ensure_ascii=False),
			"changes_json": json.dumps(model.changes_between(before, snapshot), ensure_ascii=False),
		}
	)
	version.flags.from_stack_publish = True
	version.insert(ignore_permissions=True)
	doc.flags.from_stack_store = True
	doc.update(
		{"status": sharing.PUBLISHED, "version": number, "latest_version": version.name, "has_changes": 0}
	)
	doc.save()
	return doc, version, result


def previous_snapshot(doc) -> dict | None:
	if not doc.latest_version:
		return None
	return read_snapshot(doc.latest_version)


def read_snapshot(version_name: str) -> dict | None:
	raw = frappe.db.get_value(VERSION, version_name, "snapshot_json")
	if not raw:
		return None
	return json.loads(raw) if isinstance(raw, str) else raw
