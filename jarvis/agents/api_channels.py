"""Channels API: link the caller's Telegram account to an agent's bot.

Frozen contract (docs/agents-framework-contract.md); Task 6 fills the bodies.
Every endpoint returns ``{"ok": True, "data": ...}`` or throws."""

import frappe

from jarvis.permissions import require_jarvis_user

_TODO = "Not built yet (agents framework, Task 6)."


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def start_channel_link(agent: str) -> dict:
	"""``data``: ``{code, expires_at, bot_username}``."""
	raise NotImplementedError(_TODO)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def unlink_channel(agent: str) -> dict:
	"""``data``: ``{"agent": agent, "linked": False}``."""
	raise NotImplementedError(_TODO)
