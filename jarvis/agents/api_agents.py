"""Agents API: the agent card, sharing, model, connector actions and skills.

Frozen contract (docs/agents-framework-contract.md); Task 2 fills the bodies.
Every endpoint returns ``{"ok": True, "data": ...}`` or throws."""

import frappe

from jarvis.permissions import require_jarvis_user

_TODO = "Not built yet (agents framework, Task 2)."


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def list_agents() -> dict:
	"""``data``: [AgentDTO], the agents the caller owns or may use."""
	raise NotImplementedError(_TODO)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def get_agent(name: str) -> dict:
	"""``data``: AgentDTO."""
	raise NotImplementedError(_TODO)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def create_agent(agent_name: str, avatar_shape: str | None = None, avatar_color: str | None = None) -> dict:
	"""``data``: AgentDTO of the new agent."""
	raise NotImplementedError(_TODO)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def update_agent(name: str, **fields) -> dict:
	"""Owner only. ``data``: AgentDTO after the change."""
	raise NotImplementedError(_TODO)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def delete_agent(name: str) -> dict:
	"""Owner only. ``data``: ``{"name": name}``."""
	raise NotImplementedError(_TODO)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def set_access(name: str, visibility: str, access: list | str | None = None) -> dict:
	"""Owner only. ``access``: [{type: "User" | "Role", principal}]. ``data``: AgentDTO."""
	raise NotImplementedError(_TODO)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def list_models() -> dict:
	"""``data``: [{ref: "provider/model", label, is_default}]."""
	raise NotImplementedError(_TODO)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def list_connector_actions_for_pick() -> dict:
	"""``data``: [{connector, connector_label, action, action_label}] the caller may give."""
	raise NotImplementedError(_TODO)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def list_skills_for_pick() -> dict:
	"""``data``: [{name, title, description}] the caller may give."""
	raise NotImplementedError(_TODO)
