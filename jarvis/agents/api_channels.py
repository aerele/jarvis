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


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def remove_channel_group(agent: str, group: str) -> dict:
	"""``data``: ``{"agent": agent, "group": group, "removed": True}``. The agent's owner removes
	a registered Telegram group (as ``/group off`` there): the bot goes quiet in it, its waiting
	asks close and its grants end (Amendments 29)."""
	from jarvis.agents import telegram_groups

	telegram_groups.remove_group(agent, group, frappe.session.user)
	return {"ok": True, "data": {"agent": agent, "group": group, "removed": True}}
