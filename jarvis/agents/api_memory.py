"""Agent memory API: the caller's own memory with one agent.

Frozen contract (docs/agents-framework-contract.md); Task 4 fills the bodies.
Every endpoint returns ``{"ok": True, "data": ...}`` or throws."""

import frappe

from jarvis.permissions import require_jarvis_user

_TODO = "Not built yet (agents framework, Task 4)."


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def get_my_memory(agent: str) -> dict:
	"""``data``: ``{agent, content, version, bytes, max_bytes}``."""
	raise NotImplementedError(_TODO)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def set_my_memory(agent: str, content: str, base_version: str | None = None) -> dict:
	"""Compare and set on ``base_version``. ``data``: same shape as get_my_memory."""
	raise NotImplementedError(_TODO)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def clear_my_memory(agent: str) -> dict:
	"""``data``: same shape as get_my_memory, content empty."""
	raise NotImplementedError(_TODO)
