"""The person's own computer with an agent, for the SPA (Amendments 17).

Every endpoint names the agent only: the person is always the session user, so nobody
sees, takes or closes another person's computer, the agent's owner included. The same
access rule as a chat applies (``access.may_use``), except that a person may always
close their own computer. Each returns ``{"ok": True, "data": ...}`` or throws.
"""

import frappe
from frappe import _

from jarvis.agents import access, computer
from jarvis.chat import user_agents
from jarvis.permissions import refuse_in_tool_dispatch, require_jarvis_user

_FIELDS = ["name", "agent_id", "owner", "enabled", "visibility", "computer"]
_NOT_FOUND = "This agent was not found, or it is not shared with you."
_OFF = {"available": False, "enabled": False, "state": "off", "control": "agent", "url": "", "title": ""}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def get_computer(name: str) -> dict:
	"""``data``: ``{available, enabled, state: off | closed | ready, control: agent | person,
	url, title}``. ``off`` while the site or the agent has no computer."""
	if not user_agents.is_enabled():
		return _ok(dict(_OFF))
	return _ok(computer.view(_usable(name), frappe.session.user))


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def take_control(name: str) -> dict:
	"""``data``: ``{view_url, expires_at, control: "person"}``. The agent's computer actions
	wait until ``hand_back``. ``view_url`` opens once, within a minute."""
	refuse_in_tool_dispatch()
	user_agents.require_enabled()
	return _ok(computer.take_control(_usable(name), frappe.session.user))


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def hand_back(name: str) -> dict:
	"""``data``: the ``get_computer`` shape after the agent has the computer again."""
	refuse_in_tool_dispatch()
	user_agents.require_enabled()
	return _ok(computer.hand_back(_usable(name), frappe.session.user))


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def close_computer(name: str) -> dict:
	"""``data``: the ``get_computer`` shape after the computer is destroyed. A person who
	lost the share can still close their own computer."""
	refuse_in_tool_dispatch()
	user_agents.require_enabled()
	row = frappe.db.get_value(user_agents.DOCTYPE, name, _FIELDS, as_dict=True) if name else None
	user = frappe.session.user
	# Without the share, only a person who has an open computer with the agent gets past.
	if not row or not (access.row_allows(row, user) or computer.has_live(row.name, user)):
		frappe.throw(_(_NOT_FOUND), frappe.PermissionError)
	return _ok(computer.close_for(row, user))


def _usable(name: str) -> frappe._dict:
	"""The agent row when the caller may use it, else a PermissionError."""
	row = frappe.db.get_value(user_agents.DOCTYPE, name, _FIELDS, as_dict=True) if name else None
	if not row or not access.row_allows(row, frappe.session.user):
		frappe.throw(_(_NOT_FOUND), frappe.PermissionError)
	return row


def _ok(data) -> dict:
	return {"ok": True, "data": data}
