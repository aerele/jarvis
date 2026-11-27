"""Channels API: link the caller's Telegram account to an agent's bot.

Frozen contract (docs/agents-framework-contract.md). Every endpoint returns
``{"ok": True, "data": ...}`` or throws. The rules live in ``jarvis.agents.channels``."""

import frappe

from jarvis.agents import channels
from jarvis.permissions import require_jarvis_user


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def start_channel_link(agent: str) -> dict:
	"""``data``: ``{code, expires_at, bot_username}``. The caller sends ``/link <code>``
	to the agent's bot within 10 minutes. Needs ``may_use`` and Telegram on."""
	return {"ok": True, "data": channels.start_link(agent, frappe.session.user)}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def unlink_channel(agent: str) -> dict:
	"""``data``: ``{"agent": agent, "linked": False}``. Revokes the caller's own link to
	this agent's bot; their next Telegram message gets the link hint."""
	return {"ok": True, "data": channels.unlink(agent, frappe.session.user)}
