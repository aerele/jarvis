"""Routines API: routines, runs, run steps, copies and the step registry.

Frozen contract (docs/agents-framework-contract.md); Task 5 fills the bodies.
Every endpoint returns ``{"ok": True, "data": ...}`` or throws."""

import frappe

from jarvis.permissions import require_jarvis_user

_TODO = "Not built yet (agents framework, Task 5)."


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def list_routines(agent: str) -> dict:
	"""``data``: [RoutineDTO], the caller's own routines plus the owner's routine
	templates when the agent is shared with the caller."""
	raise NotImplementedError(_TODO)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def get_routine(name: str) -> dict:
	"""``data``: RoutineDTO."""
	raise NotImplementedError(_TODO)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def copy_routine(name: str) -> dict:
	"""A shared user's own disabled copy. ``data``: RoutineDTO of the copy."""
	raise NotImplementedError(_TODO)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def set_routine_enabled(name: str, enabled: int | str | bool) -> dict:
	"""Routine owner only. ``data``: RoutineDTO."""
	raise NotImplementedError(_TODO)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def delete_routine(name: str) -> dict:
	"""Routine owner only. ``data``: ``{"name": name}``."""
	raise NotImplementedError(_TODO)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def run_routine_now(name: str) -> dict:
	"""``data``: RunDTO of the queued run."""
	raise NotImplementedError(_TODO)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def list_runs(routine: str, limit: int = 20) -> dict:
	"""``data``: [RunDTO] of one routine, newest first."""
	raise NotImplementedError(_TODO)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def list_agent_runs(agent: str, limit: int = 50) -> dict:
	"""``data``: [RunDTO] of the caller's runs of every routine of one agent, newest first."""
	raise NotImplementedError(_TODO)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def get_run(name: str) -> dict:
	"""``data``: RunDTO."""
	raise NotImplementedError(_TODO)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def retry_run(name: str) -> dict:
	"""A failed or stopped run starts again as a new run. ``data``: RunDTO of the new run."""
	raise NotImplementedError(_TODO)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def list_steps() -> dict:
	"""``data``: the step registry, [{step, label, kind, params_schema}]. Empty until Task 5."""
	return {"ok": True, "data": []}
