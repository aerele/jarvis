"""Shipped templates: ``aerele.<slug>`` rows that arrive with the app (TPL-2 slice S5; design
plans/2026-12-07-templates-via-builder-design.md sections 2, 5a and 7).

A template made in the builder chat on Aerele's maker site is exported to a file
(``export``: the portable form with the id ``aerele.<slug>``), committed under
``jarvis/agents/agent_templates/<slug>.json`` and imported on every site by ``sync_shipped``,
from ``after_migrate`` and from ``install.after_install`` (a fresh install never runs
``after_migrate``).

The import is the ONLY writer of an ``aerele.`` id or of origin Aerele (the controller turns
any other new row into a Site row and refuses any other save of an Aerele row). Each file is
checked like a save: its checksum, the allow-list, then ``store.check_snapshot`` (the checks of
"Save as template", except the names of the site it lands on). A file that fails is skipped
and logged; nothing else is touched. The row is owned by Administrator, read only, Shared with
the role Jarvis User, and never replaces a Site row. Its text is foreign to everyone
(``store.foreign_templates``): fenced for every reader, Administrator included.
"""

from __future__ import annotations

import json
import re
from contextlib import contextmanager
from pathlib import Path

import frappe
from frappe import _
from frappe.utils import cint

from jarvis._session import impersonate
from jarvis.agents import content_bundle, own_skills
from jarvis.agents.site_templates import modules, sharing, store, strip

TEMPLATE = sharing.TEMPLATE
FOLDER = Path(__file__).resolve().parents[1] / "agent_templates"
SKIPPED = "Shipped template skipped"
SYNC_FAILED = "Shipped templates sync failed"
OWNER = "Administrator"
SETTINGS = "Jarvis Settings"
# A hidden, read-only Long Text field of Jarvis Settings: the JSON list of the ids a Jarvis admin
# took down. Written only here, with ``set_single_value`` (a settings save keeps what is stored).
REMOVED_FIELD = "removed_shipped_templates"
MAX_REMOVED = 200
NOT_REMOVED = "This template was not taken down."
NOT_SHIPPED = "This app does not ship that template."
RESTORE_FAILED = "This shipped template cannot be put back on this site. The Error Log has the reason."
AUDIENCE_ROLE = "Jarvis User"
ID_PREFIX = store.AERELE + "."
ID_RE = re.compile(r"\Aaerele\.[a-z0-9][a-z0-9-]{0,%d}\Z" % (store.MAX_ID_SLUG - 1))
FILE_KEYS = frozenset(
	{
		"format",
		"template_id",
		"template_name",
		"summary",
		"version",
		"framework_version",
		"checksum",
		"snapshot",
	}
)


def files() -> dict[str, Path]:
	"""``{file stem: path}`` of every template file this site can import: the app's own folder
	(``FOLDER``) and, when ``jarvis_agent_templates_path`` or ``jarvis_agent_content_path`` is set,
	the content repo's folder. The same stem in both: the content repo's file wins (it is the newer
	content; a bad one is skipped and the stored row stays as it is). Read fresh on each call."""
	found: dict[str, Path] = {}
	folders = [FOLDER if FOLDER.is_dir() else None, content_bundle.templates_dir()]
	for folder in folders:
		if folder is None:
			continue
		for path in sorted(folder.glob("*.json")):
			if path.is_file() and not path.is_symlink():
				found[path.stem] = path
	return found


# --------------------------------------------------------------------------- #
# export (a System Manager, from a template they can read)
# --------------------------------------------------------------------------- #
def shipped_id(template_name) -> str:
	"""``aerele.<slug>``: the slug of the template's name, no random suffix (the file name is
	the same slug)."""
	return ID_PREFIX + (own_skills.slugify(template_name)[: store.MAX_ID_SLUG].strip("-") or "template")


def export(user: str, name: str) -> dict:
	"""The file content: ``store.export`` (the role and read checks, the portable form, no
	owner, sharing or source agent) with the id rewritten to ``aerele.<slug>``. The checksum
	is of the snapshot alone, so the new id does not change it."""
	data = store.export(user, name)
	data["template_id"] = shipped_id(data["template_name"])
	return data


def file_text(data: dict) -> str:
	"""The text a dev tool writes to ``agent_templates/<slug>.json`` (stable, one change per line)."""
	return json.dumps(data, sort_keys=True, ensure_ascii=False, indent=1) + "\n"


# --------------------------------------------------------------------------- #
# import
# --------------------------------------------------------------------------- #
def after_migrate() -> None:
	"""The hook: a fault here is logged and never breaks the migrate."""
	try:
		sync_shipped()
	except Exception:
		frappe.log_error(title=SYNC_FAILED)


def sync_shipped() -> dict:
	"""Import every ``agent_templates/*.json``; idempotent. Returns the counts
	``{imported, updated, unchanged, skipped}``.

	System context: this runs from migrate or install with no person; the rows are read by
	their id with ``db.get_value`` and written as Administrator through the controller."""
	counts = {"imported": 0, "updated": 0, "unchanged": 0, "skipped": 0}
	found = files()
	if not found:
		return counts
	removed = removed_ids()
	with _as_owner():
		for stem in sorted(found):
			path = found[stem]
			if ID_PREFIX + path.stem in removed:
				# A Jarvis admin took it down: it stays down (``restore`` brings it back). Not an
				# error, so no Error Log row and no count.
				continue
			try:
				counts[_import_file(path)] += 1
			except Exception as exc:
				counts["skipped"] += 1
				_skip(path, exc)
	return counts


# --------------------------------------------------------------------------- #
# removed ids: a template a Jarvis admin took down is not imported again
# --------------------------------------------------------------------------- #
def removed_ids() -> set[str]:
	"""The ids (``aerele.<slug>``) an admin took down. System context; read fresh (no cache)."""
	raw = frappe.db.get_single_value(SETTINGS, REMOVED_FIELD, cache=False)
	try:
		value = json.loads(raw) if isinstance(raw, str) and raw else []
	except ValueError:
		value = []
	return {i for i in value if isinstance(i, str)} if isinstance(value, list) else set()


def _write_removed(ids) -> None:
	frappe.db.set_single_value(SETTINGS, REMOVED_FIELD, json.dumps(sorted(ids)[:MAX_REMOVED]))


def mark_removed(template_id: str) -> None:
	"""Called when an Aerele row is deleted (``on_trash``), in the delete's own transaction."""
	if isinstance(template_id, str) and ID_RE.match(template_id):
		_write_removed(removed_ids() | {template_id})


def restore(template_id) -> dict:
	"""A Jarvis admin brings a removed shipped template back: the id leaves the list and its file
	is imported now (not at the next migrate). ``{template_id, result}``; ``result`` is what the
	import did (``imported``). A refusal is one sentence; an import that fails changes nothing."""
	removed = removed_ids()
	if not isinstance(template_id, str) or template_id not in removed:
		frappe.throw(_(NOT_REMOVED))
	path = files().get(template_id[len(ID_PREFIX) :]) if ID_RE.match(template_id) else None
	if path is None:
		frappe.throw(_(NOT_SHIPPED))
	try:
		with _as_owner():
			result = _import_file(path)
	except Exception as exc:
		_skip(path, exc)
		frappe.throw(_(RESTORE_FAILED))
	_write_removed(removed - {template_id})
	return {"template_id": template_id, "result": result}


def _import_file(path: Path) -> str:
	data = _read(path)
	snapshot = data["snapshot"]
	row = frappe.db.get_value(
		TEMPLATE,
		{"template_id": data["template_id"]},
		["name", "origin", "version", "checksum", "template_name", "summary", "framework_version"],
		as_dict=True,
	)
	if row and row.origin != store.ORIGIN_AERELE:
		raise ShippedError("a template of this site holds this id; it is never overwritten")
	if row and _same(row, data):
		return "unchanged"
	# The save checks of "Save as template" (the strip allow-list ran in ``_read``). The names of
	# THIS site are not checked: the text is Aerele's, and a customer called like a word in it
	# would otherwise lose the template.
	store.tidy(frappe._dict(template_name=data["template_name"], summary=data["summary"]))
	store.check_snapshot(snapshot, data["template_name"], data["summary"], private_names=[])
	if not frappe.db.exists("Role", AUDIENCE_ROLE):
		raise ShippedError(f"the role {AUDIENCE_ROLE} does not exist")
	savepoint = "shipped_template"
	frappe.db.savepoint(savepoint)
	try:
		_write(row, data)
	except Exception:
		frappe.db.rollback(save_point=savepoint)
		raise
	return "updated" if row else "imported"


def _same(row, data: dict) -> bool:
	"""The row holds this file: the version and the snapshot (checksum), and the words around it.
	The checksum covers the snapshot only, so a new name, summary or framework version without a
	version bump must land too (the row is then updated, not skipped)."""
	return (
		cint(row.version) == data["version"]
		and row.checksum == data["checksum"]
		and row.template_name == data["template_name"]
		and (row.summary or "") == data["summary"]
		and (row.framework_version or "") == data["framework_version"]
	)


def _write(row, data: dict) -> None:
	doc = store.locked_doc(row.name) if row else frappe.new_doc(TEMPLATE)
	doc.update(
		{
			"template_name": data["template_name"],
			"summary": data["summary"],
			"version": data["version"],
			"framework_version": data["framework_version"],
			"snapshot_json": strip.canonical(data["snapshot"]),
			"stripped_json": "[]",
			"lint_json": "[]",
			"checksum": data["checksum"],
			"source_agent": "",
			"visibility": sharing.SHARED,
		}
	)
	if not row:
		doc.update({"template_id": data["template_id"], "origin": store.ORIGIN_AERELE, "owner": OWNER})
	doc.set("access", [])
	doc.append("access", {"principal_type": "Role", "principal": AUDIENCE_ROLE})
	doc.flags.from_template_import = True
	if row:
		doc.save(ignore_permissions=True)
	else:
		doc.insert(ignore_permissions=True)


class ShippedError(Exception):
	"""A file that cannot be imported; the words go to the Error Log."""


def _read(path: Path) -> dict:
	"""The file's content, or ``ShippedError``: the shape, the id (and its file name), the
	allow-list and the checksum."""
	try:
		data = json.loads(path.read_text(encoding="utf-8"))
	except (OSError, ValueError) as exc:
		raise ShippedError("the file cannot be read as JSON") from exc
	# ``module``, ``color`` and ``roles`` are optional and sit outside the snapshot (the checksum does not
	# cover them)
	if not isinstance(data, dict) or set(data) - {"module", "color", "roles"} != FILE_KEYS:
		raise ShippedError("the file does not have the keys of an exported template")
	if "module" in data and not modules.valid(data["module"]):
		raise ShippedError("the module must be one of the ERPNext module names this app lists")
	if "color" in data and not modules.valid_color(data["color"]):
		raise ShippedError("the color must be a #rrggbb colour")
	if "roles" in data and not modules.valid_roles(data["roles"]):
		raise ShippedError("the roles must be a short list of role names")
	if data["format"] != strip.FORMAT:
		raise ShippedError("the file has a format this app does not read")
	tid = data["template_id"]
	if not isinstance(tid, str) or not ID_RE.match(tid) or tid != ID_PREFIX + path.stem:
		raise ShippedError("the template id must be aerele.<file name>")
	for key in ("template_name", "summary", "framework_version", "checksum"):
		if not isinstance(data[key], str):
			raise ShippedError(f"{key} must be text")
	if type(data["version"]) is not int or data["version"] < 1:
		raise ShippedError("the version must be a whole number from 1")
	snapshot = data["snapshot"]
	if not isinstance(snapshot, dict) or strip.canonical(strip.clean(snapshot)) != strip.canonical(snapshot):
		raise ShippedError("the snapshot holds keys the template form does not allow")
	if store.checksum(snapshot) != data["checksum"]:
		raise ShippedError("the checksum does not match the snapshot (the file was edited by hand)")
	from jarvis.agents.stacks import aerele

	if any(not aerele.is_id(s.get("id")) for s in (snapshot.get("agent") or {}).get("stacks") or []):
		raise ShippedError("a shipped template carries Aerele stacks only")
	return data


def _skip(path: Path, exc: Exception) -> None:
	"""One Error Log row per skipped file: its name and the reason, never the file's text."""
	frappe.log_error(title=SKIPPED, message=f"{path.name}: {type(exc).__name__}: {str(exc)[:300]}")


@contextmanager
def _as_owner():
	"""Run as Administrator (the owner of a shipped row), then back as who was there.
	``impersonate`` also puts the caller's session id and data back, so ``restore``, which runs
	inside a person's request, leaves their session as it was (a bare ``set_user`` round trip
	would replace both)."""
	with impersonate(OWNER):
		yield


__all__ = [
	"FOLDER",
	"REMOVED_FIELD",
	"SKIPPED",
	"after_migrate",
	"export",
	"file_text",
	"files",
	"mark_removed",
	"removed_ids",
	"restore",
	"shipped_id",
	"sync_shipped",
]
