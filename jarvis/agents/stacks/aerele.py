"""Aerele stacks on a site (STK-4): the stacks of ``jarvis-agent-stacks``, read-only.

They come from a local folder (``jarvis.agents.content_bundle``; nothing is fetched). A person
sees them in the stacks list as read-only "Aerele" stacks, adds one to an agent, and copies one
to change it (``fork``). They are NOT ``Jarvis Agent Stack`` rows: nobody owns them, so no
save, share, publish or delete path finds one (``sharing.may_edit`` is False for an id that
starts with ``aerele.``).

Versions: the newest version in the folder is frozen once into a ``Jarvis Agent Stack Version``
row (its ``stack`` is the Aerele id, a plain name, not a link), the same frozen copy site
stacks use. An agent pins one such row, so what it gets never changes under it, and it keeps
working when the folder is later removed or the stack is dropped from it.

Owner decision (2026-12-17): an Aerele pin always follows the newest valid version in the folder,
any version (major too), with no Accept step. ``auto_update`` moves the pins on a release (after
migrate and hourly); ``pins`` never offers an Accept for an Aerele stack. A site stack still
waits for its owner's Accept.

A stack is listed only when its folder name equals its id, it has no lint ERROR (the same
checks CI runs, with this site's tools) and the apps it needs are installed.
"""

from __future__ import annotations

import functools
import json

import frappe

from jarvis.agents import content_bundle
from jarvis.agents.stacks import model, semver

VERSION = "Jarvis Agent Stack Version"
OWNER = "Aerele"
PREFIX = model.AERELE + "."


def is_id(name) -> bool:
	"""True for ``aerele.<name>``: the id AND the name of an Aerele stack on this site."""
	return isinstance(name, str) and name.startswith(PREFIX) and model.split_id(name) is not None


# --------------------------------------------------------------------------- #
# reading the folder
# --------------------------------------------------------------------------- #
def available() -> dict[str, dict]:
	"""``{id: stack}`` of the stacks the folder holds that this site can use, newest content.
	Empty when no folder is set. Parsed once per change of the folder (per site)."""
	folder = content_bundle.stacks_dir()
	if folder is None:
		return {}
	found = _scan(str(folder), content_bundle.signature(folder), frappe.local.site)
	installed = set(frappe.get_installed_apps())
	return {
		stack_id: stack
		for stack_id, stack in found.items()
		if set(model.card_of(stack).get("needs", {}).get("apps") or []) <= installed
	}


def refusals() -> dict[str, tuple[str, str]]:
	"""``{id: (version, why)}`` of the stacks the folder holds that this site does not offer: a
	lint error, a wrong folder name or version, or an app this site lacks. Same cache as
	``available``."""
	folder = content_bundle.stacks_dir()
	if folder is None:
		return {}
	site = frappe.local.site
	found = _scan(str(folder), content_bundle.signature(folder), site)
	out = dict(_REFUSED.get((str(folder), site), {}))
	installed = set(frappe.get_installed_apps())
	for stack_id, stack in found.items():
		missing = sorted(set(model.card_of(stack).get("needs", {}).get("apps") or []) - installed)
		if missing:
			out[stack_id] = (str(model.card_of(stack).get("version")), f"it needs the app {missing[0]}")
	return out


# What the last scan of each (folder, site) turned away; written by ``_scan`` on a cache miss.
_REFUSED: dict[tuple, dict] = {}


@functools.lru_cache(maxsize=8)
def _scan(folder: str, _signature: tuple, _site: str) -> dict[str, dict]:
	from pathlib import Path

	from jarvis.agents.stacks import env, lint

	out: dict[str, dict] = {}
	refused: dict[str, tuple[str, str]] = {}
	_REFUSED[(folder, _site)] = refused
	ctx = None
	for path in sorted(Path(folder).iterdir()):
		if not path.is_dir() or path.name.startswith("."):
			continue
		stack = model.from_folder(path)
		card = model.card_of(stack)
		if card.get("id") != f"{PREFIX}{path.name}" or not semver.is_version(card.get("version")):
			_warn(path.name, "the folder name and the id differ, or the version is not like 1.2.0")
			refused[f"{PREFIX}{path.name}"] = (str(card.get("version")), "the folder name or version is bad")
			continue
		ctx = ctx or env.site_context(kind=model.AERELE, private_names=False)
		result = lint.lint(stack, ctx)
		if result.errors:
			_warn(path.name, result.errors[0].message)
			refused[card["id"]] = (card["version"], result.errors[0].message)
			continue
		out[card["id"]] = stack
	return out


def _warn(folder_name: str, why: str) -> None:
	frappe.logger("jarvis").warning(f"Aerele stack {folder_name} is not offered: {why}")


# --------------------------------------------------------------------------- #
# frozen versions
# --------------------------------------------------------------------------- #
def _frozen(stack_id: str) -> list[frappe._dict]:
	# system context: the frozen copies of Aerele stacks; the callers decide who may use them.
	rows = frappe.get_all(VERSION, filters={"stack": stack_id}, fields=["name", "version", "snapshot_json"])
	rows.sort(key=lambda r: semver.parse(r.version) or (0, 0, 0), reverse=True)
	return rows


def freeze(stack: dict) -> str | None:
	"""The name of the frozen version row for this stack at its card's version; made once.
	System context: this is the platform's own copy of Aerele content, not a person's change."""
	card = model.card_of(stack)
	stack_id, number = card.get("id"), card.get("version")
	known = frappe.db.get_value(VERSION, {"stack": stack_id, "version": number}, "name")
	if known:
		return known
	older = _frozen(stack_id)
	snapshot = model.snapshot(stack)
	before = _snapshot_of(older[0]) if older else None
	doc = frappe.get_doc(
		{
			"doctype": VERSION,
			"stack": stack_id,
			"version": number,
			"snapshot_json": json.dumps(snapshot, sort_keys=True, ensure_ascii=False),
			"changes_json": json.dumps(model.changes_between(before, snapshot), ensure_ascii=False),
		}
	)
	doc.flags.from_stack_publish = True
	doc.flags.ignore_links = True  # the stack is a folder, not a row: nothing to link to
	try:
		doc.insert(ignore_permissions=True)
	except frappe.ValidationError:
		# another request froze it at the same moment
		return frappe.db.get_value(VERSION, {"stack": stack_id, "version": number}, "name")
	return doc.name


def _snapshot_of(row) -> dict | None:
	raw = row.get("snapshot_json")
	value = json.loads(raw) if isinstance(raw, str) else raw
	return value if isinstance(value, dict) else None


# --------------------------------------------------------------------------- #
# what the rest of the stacks code asks
# --------------------------------------------------------------------------- #
def row(stack_id) -> frappe._dict | None:
	"""A stack row in the shape ``sharing.stack_row`` returns (plus ``stack_id``, ``stack_name``
	and ``description``): Published, shared with every Jarvis user, owned by Aerele. From the
	folder when it still holds the stack, else from the newest frozen copy. None when there is
	neither."""
	if not is_id(stack_id):
		return None
	stack = available().get(stack_id)
	if stack is not None:
		latest, card = freeze(stack), model.card_of(stack)
	else:
		frozen = _frozen(stack_id)
		if not frozen:
			return None
		latest, card = frozen[0].name, model.card_of(_snapshot_of(frozen[0]) or {})
	return frappe._dict(
		name=stack_id,
		owner=OWNER,
		visibility="Shared",
		status="Published",
		latest_version=latest,
		stack_id=stack_id,
		stack_name=card.get("name") or stack_id,
		description=card.get("description") or "",
	)


def rows(stack_ids) -> dict[str, frappe._dict]:
	out = {}
	for stack_id in {s for s in stack_ids or [] if is_id(s)}:
		found = row(stack_id)
		if found:
			out[stack_id] = found
	return out


def listed() -> list[frappe._dict]:
	"""The rows of every Aerele stack the folder offers, by name (the stacks list)."""
	return [r for r in (row(i) for i in sorted(available())) if r]


def newest(stack_id: str) -> dict | None:
	"""The newest Aerele stack ``stack_id`` this site has, in the model shape, or None: the
	folder first, else the newest frozen copy. Never content a client sent."""
	stack = available().get(stack_id)
	if stack is not None:
		return stack
	frozen = _frozen(stack_id) if is_id(stack_id) else []
	return _snapshot_of(frozen[0]) if frozen else None


# --------------------------------------------------------------------------- #
# for CI
# --------------------------------------------------------------------------- #
def export_platform(path: str) -> None:
	"""Write what CI cannot read without a site (the tools an agent may be given, the tools
	every agent has, the routine steps and the tools each one calls) to ``path`` as JSON, for
	``jarvis-agent-stacks/ci/platform.json``. Run on a site:
	``bench --site <site> execute jarvis.agents.stacks.aerele.export_platform --kwargs '{"path": "..."}'``"""
	from jarvis.agents import step_registry
	from jarvis.chat import user_agents

	data = {
		"framework_version": model.FRAMEWORK_VERSION,
		"platform_tools": sorted(user_agents.pickable_tools()),
		"base_tools": sorted(user_agents.level_tools(user_agents.LEVEL_CHANGE)),
		"steps": {name: list(spec.tools) for name, spec in sorted(step_registry.STEPS.items())},
	}
	with open(path, "w", encoding="utf-8") as handle:
		json.dump(data, handle, indent=1)
		handle.write("\n")
