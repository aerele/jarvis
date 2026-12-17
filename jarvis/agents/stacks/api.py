"""Stacks API: list, read, save, check, share, publish and copy site stacks, and the stacks
an agent uses (``*_agent_stack``: pins, M-126).

Every endpoint returns ``{"ok": True, "data": ...}`` or throws, as the agents API does. Writes
need the OWNER (``sharing.may_edit``). A person a stack is shared with reads only its newest
published version (the frozen snapshot), never the owner's working copy. Nothing here runs
from inside a tool call.
"""

from __future__ import annotations

import json

import frappe
from frappe import _

from jarvis.agents import access as agent_access
from jarvis.agents.stacks import aerele, fork, model, pins, semver, sharing, store
from jarvis.chat import user_agents
from jarvis.permissions import refuse_in_tool_dispatch, require_jarvis_user

STACK = sharing.STACK
VERSION = sharing.VERSION
_LIST_FIELDS = [
	"name",
	"owner",
	"stack_id",
	"stack_name",
	"description",
	"status",
	"version",
	"latest_version",
	"has_changes",
	"forked_from",
	"visibility",
	"cost_json",
	"creation",
]


def _ok(data) -> dict:
	return {"ok": True, "data": data}


def _json(raw, default):
	if not raw:
		return default
	try:
		return json.loads(raw) if isinstance(raw, str) else raw
	except ValueError:
		return default


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def list_stacks() -> dict:
	"""``data``: [StackCard], the caller's own stacks and the published stacks shared with them
	(oldest first), then the Aerele stacks (read only, ``aerele`` true). An empty list while
	custom agents are off."""
	if not user_agents.is_enabled():
		return _ok([])
	user = frappe.session.user
	own = frappe.get_list(STACK, filters={"owner": user}, fields=_LIST_FIELDS, order_by="creation asc")
	cards = [_own_card(row) for row in own]
	if agent_access.person_ok(user):
		cards += [_shared_card(row) for row in sharing.shared_rows(user)]
		cards += [_shared_card(row) for row in aerele.listed()]
		cards += _unavailable_cards(cards)
	return _ok(cards)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def get_stack(name: str) -> dict:
	"""``data``: the owner's full working copy (with the check findings), or, for a person it
	is shared with, the newest published version."""
	user_agents.require_enabled()
	user = frappe.session.user
	if sharing.may_edit(name, user):
		return _ok(_working_copy(frappe.get_cached_doc(STACK, name)))
	row = sharing.stack_row(name)
	if not sharing.row_allows(row, user):
		_not_found()
	return _ok({**_shared_card(row), **_snapshot_view(store.read_snapshot(row.latest_version))})


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def save_stack(name: str | None = None, values: dict | str | None = None) -> dict:
	"""Make a stack (no ``name``) or change the caller's stack. ``values``: see
	``store.save``. ``data``: the working copy, with the findings of the checks."""
	refuse_in_tool_dispatch()
	user_agents.require_enabled()
	doc = store.save(frappe.session.user, _object(values), name or None)
	return _ok(_working_copy(doc))


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def check_stack(name: str) -> dict:
	"""``data``: ``{findings, errors, warnings, cost}``, the checks L1 to L9 run now (owner)."""
	user_agents.require_enabled()
	if not sharing.may_edit(name, frappe.session.user):
		frappe.throw(_("This stack was not found, or it belongs to someone else."), frappe.PermissionError)
	result, cost = store.check(frappe.get_cached_doc(STACK, name))
	return _ok(
		{
			"findings": result.as_list(),
			"errors": len(result.errors),
			"warnings": len(result.warnings),
			"cost": cost,
		}
	)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def set_stack_access(name: str, visibility: str, access: list | str | None = None) -> dict:
	"""Private, or Shared with ``access`` = ``[{principal_type: User|Role, principal}]``."""
	refuse_in_tool_dispatch()
	user_agents.require_enabled()
	rows = _json(access, []) if isinstance(access, str) else access or []
	doc = store.set_access(frappe.session.user, name, visibility, rows)
	return _ok(_working_copy(doc))


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def publish_stack(name: str, level: str = store.DEFAULT_LEVEL) -> dict:
	"""Publish a new frozen version (owner, zero errors). ``level``: major, minor or patch
	(the first Publish is 1.0.0). ``data``: ``{version, changes, warnings, stack}``."""
	refuse_in_tool_dispatch()
	user_agents.require_enabled()
	doc, version, result = store.publish(frappe.session.user, name, level)
	return _ok(
		{
			"version": version.version,
			"changes": _json(version.changes_json, []),
			"warnings": [f.as_dict() for f in result.warnings],
			"stack": _working_copy(doc),
		}
	)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def list_stack_versions(name: str) -> dict:
	"""``data``: ``[{version, published_on, changes}]``, newest first: the owner, or a person
	the stack is shared with."""
	user_agents.require_enabled()
	_readable(name)
	# system context: the stack rule above decided; a shared person reads the owner's rows.
	rows = frappe.get_all(
		VERSION,
		filters={"stack": name},
		fields=["version", "creation", "changes_json"],
		order_by="creation desc",
	)
	rows.sort(key=lambda r: semver.parse(r.version) or (0, 0, 0), reverse=True)
	return _ok(
		[
			{"version": r.version, "published_on": r.creation, "changes": _json(r.changes_json, [])}
			for r in rows
		]
	)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def get_stack_version(name: str, version: str) -> dict:
	"""``data``: one frozen version: card, skills, rules, routines and changes."""
	user_agents.require_enabled()
	_readable(name)
	# system context: the stack rule above decided.
	row = frappe.db.get_value(
		VERSION, {"stack": name, "version": version}, ["snapshot_json", "changes_json"], as_dict=True
	)
	if not row:
		frappe.throw(_("This stack has no version {0}.").format(frappe.bold(str(version)[:20])))
	view = _snapshot_view(_json(row.snapshot_json, {}))
	return _ok({**view, "version": version, "changes": _json(row.changes_json, [])})


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def delete_stack(name: str) -> dict:
	"""Delete the caller's stack and its versions."""
	refuse_in_tool_dispatch()
	user_agents.require_enabled()
	store.owned_doc(name, frappe.session.user).delete()
	return _ok({"name": name})


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def copy_aerele_stack(stack_id: str) -> dict:
	"""Copy and change an Aerele stack (STK-9): a new site stack the caller owns, with
	``forked_from`` set. ``data``: its working copy."""
	refuse_in_tool_dispatch()
	user_agents.require_enabled()
	return _ok(_working_copy(fork.fork(frappe.session.user, stack_id)))


# --------------------------------------------------------------------------- #
# an agent's stacks (M-126 pins, M-139 Abilities tab)
# --------------------------------------------------------------------------- #
@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def list_agent_stacks(agent: str) -> dict:
	"""``data``: [StackPin] of the caller's agent ``agent`` (``pins.views_by_agent``)."""
	user_agents.require_enabled()
	user = frappe.session.user
	if not agent_access.may_edit(agent, user):
		frappe.throw(_("This agent was not found, or it belongs to someone else."), frappe.PermissionError)
	return _ok(pins.view(agent, user))


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def add_agent_stack(agent: str, stack: str, version: str | None = None) -> dict:
	"""Add the stack ``stack`` (its ``name`` from ``list_stacks``) to the caller's agent at
	``version`` (default: the newest published). ``data``: the agent's [StackPin]."""
	refuse_in_tool_dispatch()
	user_agents.require_enabled()
	user = frappe.session.user
	pins.add(user, agent, stack, version or None)
	return _ok(pins.view(agent, user))


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def change_agent_stack(
	agent: str, stack: str, version: str | None = None, enabled: str | int | bool | None = None
) -> dict:
	"""Accept an update (``version``: ``"latest"`` or ``"1.2.0"``) and/or switch the stack on
	or off for the agent (``enabled``). ``data``: the agent's [StackPin]."""
	refuse_in_tool_dispatch()
	user_agents.require_enabled()
	user = frappe.session.user
	pins.change(user, agent, stack, version or None, None if enabled in (None, "") else enabled)
	return _ok(pins.view(agent, user))


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def remove_agent_stack(agent: str, stack: str) -> dict:
	"""Take the stack off the caller's agent. ``data``: the agent's [StackPin]."""
	refuse_in_tool_dispatch()
	user_agents.require_enabled()
	user = frappe.session.user
	pins.remove(user, agent, stack)
	return _ok(pins.view(agent, user))


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def _not_found():
	frappe.throw(_("This stack was not found, or it is not shared with you."), frappe.PermissionError)


def _readable(name: str):
	"""The stack row for a read of its versions: the owner, or a person it is shared with."""
	user = frappe.session.user
	row = sharing.stack_row(name)
	if not row or not (sharing.may_edit(name, user) or sharing.row_allows(row, user)):
		_not_found()
	return row


def _object(values) -> dict:
	if values is None:
		return {}
	if isinstance(values, str):
		values = _json(values, None)
	if not isinstance(values, dict):
		frappe.throw(_("Send the stack's fields as an object."))
	return values


def _own_card(row) -> dict:
	return {
		"name": row.name,
		"stack_id": row.stack_id,
		"stack_name": row.stack_name,
		"description": row.description or "",
		"status": row.status,
		"version": row.version or None,
		"has_changes": bool(row.has_changes),
		"visibility": row.visibility,
		"forked_from": row.forked_from or None,
		"upstream_version": fork.upstream_version(row.forked_from),
		"cost": _json(row.cost_json, {}),
		"mine": True,
		"owner": row.owner,
		**_facts(model.card_of(store.read_snapshot(row.latest_version) or {}) if row.latest_version else {}),
	}


def _shared_card(row) -> dict:
	"""What a person a stack is shared with sees: the published card only."""
	card = model.card_of(store.read_snapshot(row.latest_version) or {})
	return {
		"name": row.name,
		"stack_id": card.get("id"),
		"stack_name": card.get("name"),
		"description": card.get("description") or "",
		"status": sharing.PUBLISHED,
		"version": card.get("version"),
		"cost": card.get("cost") or {},
		"mine": False,
		"owner": row.owner,
		"aerele": aerele.is_id(row.name),
		**_facts(card),
	}


def _facts(card: dict) -> dict:
	"""What the Browse stacks cards show, read from a published card: the category (its
	``domain``), how many skills it brings and the apps it needs."""
	return {
		"category": card.get("domain") or None,
		"skill_count": len(card.get("skills") or []),
		"apps": (card.get("needs") or {}).get("apps") or [],
	}


def _unavailable_cards(cards: list[dict]) -> list[dict]:
	"""The Aerele stacks this site does not offer because it lacks an app they need, as greyed
	cards with the reason (``unavailable``). Other refusals (a lint error) stay hidden."""
	listed = {c["name"] for c in cards}
	out = []
	for stack_id, (version, why) in sorted(aerele.refusals().items()):
		if stack_id in listed or not why.startswith("it needs the app "):
			continue
		app = why.removeprefix("it needs the app ")
		out.append(
			{
				"name": stack_id,
				"stack_id": stack_id,
				"stack_name": stack_id.split(".", 1)[-1].replace("_", " ").title(),
				"description": "",
				"status": sharing.PUBLISHED,
				"version": version,
				"mine": False,
				"owner": aerele.OWNER,
				"aerele": True,
				"category": None,
				"skill_count": 0,
				"apps": [app],
				"unavailable": f"This site does not have the app {app}.",
			}
		)
	return out


def _snapshot_view(snapshot: dict | None) -> dict:
	stack = snapshot or {}
	card = model.card_of(stack)
	return {
		"skills": [{k: s[k] for k in ("name", "description", "body")} for s in model.skills_of(stack)],
		"principles": model.principles_of(stack),
		"playbooks": [book for _path, book in model.playbooks_of(stack) if book],
		"tools": card.get("tools") or [],
		"needs": card.get("needs") or {},
		"settings": card.get("settings") or [],
	}


def _working_copy(doc) -> dict:
	return {
		**_own_card(doc),
		"principles": doc.principles or "",
		"tools": _json(doc.tools_json, []),
		"needs": _json(doc.needs_json, {}),
		"settings": _json(doc.settings_json, []),
		"skills": [
			{"name": r.skill_name, "description": r.description, "body": r.body}
			for r in doc.get("skills") or []
		],
		"playbooks": [_json(r.playbook_json, {}) for r in doc.get("playbooks") or []],
		"access": [
			{"principal_type": r.principal_type, "principal": r.principal} for r in doc.get("access") or []
		],
		"findings": _json(doc.lint_json, []),
	}
