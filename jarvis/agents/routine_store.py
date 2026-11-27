"""The one sanctioned write path for Jarvis Routine rows.

Jarvis User has no write role on a routine on purpose, so every insert, update,
enable switch and delete goes through here (the routines API and the builder
tools call these; they never save a routine themselves). Each function acts for
``owner`` and refuses when the stored routine belongs to someone else.

The callers (``jarvis.agents.api_routines`` and the builder tools) have already
checked that ``owner`` is the session user and may use the agent. These functions
check the stored row's owner again, because that is the last line before a write.
"""

import frappe
from frappe import _
from frappe.utils import cint

# Fields a caller never sets through ``values``: identity, ownership, and the ones
# the server or ``set_enabled`` own.
_NOT_SETTABLE = ("name", "doctype", "owner", "routine_owner", "enabled", "version", "next_run_at")


def save_routine(values: dict, *, owner: str, name: str | None = None) -> str:
	"""Insert a routine for ``owner``, or update the routine ``name``; return its name.

	A new routine is always saved off (``validate`` forces it); turn it on with
	``set_enabled``. ``values`` never moves ownership, ``enabled``, ``version`` or
	``next_run_at``. Raises ``frappe.PermissionError`` when ``name`` belongs to
	another person."""
	fields = {k: v for k, v in (values or {}).items() if k not in _NOT_SETTABLE}
	if name:
		doc = _owned(name, owner)
		doc.update(fields)
	else:
		doc = frappe.new_doc("Jarvis Routine")
		doc.update(fields)
		doc.routine_owner = owner
	doc.owner = owner
	doc.flags.from_agents_api = True
	# system context: the caller (jarvis.agents.api_routines / the builder tools) has already checked
	# that `owner` is the session user and may use the agent; Jarvis User has no write role on purpose
	doc.save(ignore_permissions=True)
	return doc.name


def set_enabled(name: str, enabled: bool, *, owner: str) -> None:
	"""Turn the routine on or off. The only path that can switch a routine on:
	``validate`` saves every new routine off and the role row is read-only."""
	doc = _owned(name, owner)
	doc.enabled = 1 if cint(enabled) else 0
	doc.flags.from_agents_api = True
	# system context: owner checked by the caller and again by _owned; Jarvis User has no write role on purpose
	doc.save(ignore_permissions=True)


def delete_routine(name: str, *, owner: str) -> None:
	"""Delete the routine. Raises ``frappe.PermissionError`` for another person's."""
	_owned(name, owner)
	# system context: owner checked by the caller and again by _owned; Jarvis User has no write role on purpose
	frappe.delete_doc("Jarvis Routine", name, ignore_permissions=True)


def _owned(name: str, owner: str):
	"""The stored routine, when ``owner`` owns it."""
	stored = frappe.db.get_value("Jarvis Routine", name, "routine_owner")
	if stored is None:
		raise frappe.DoesNotExistError(_("Routine not found."))
	if stored != owner:
		frappe.throw(_("That routine belongs to someone else."), frappe.PermissionError)
	return frappe.get_doc("Jarvis Routine", name)  # to save or delete it
