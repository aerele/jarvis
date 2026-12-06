"""Who may use and who may edit a user agent.

Every use path (a web chat, a routine run, a channel message, a tool call on an
agent session) asks ``may_use``; every edit path asks ``may_edit``. Both read the
database fresh on each call and keep no cache of their own, so an unshare, a
disabled user, a removed role or a disabled agent stops the next call at once.
Roles come from Frappe's own roles cache, which Frappe clears when a user's roles
change.
"""

from __future__ import annotations

import frappe
from frappe.utils import cint

DOCTYPE = "Jarvis User Agent"
ACCESS = "Jarvis User Agent Access"
SHARED = "Shared"
# Never a person who may use an agent, even when a row names them: Administrator has
# every role, and Guest or All reach everyone.
_NEVER = frozenset({"Administrator", "Guest", "All", ""})
_ROW_FIELDS = ("name", "owner", "enabled", "visibility", "is_draft")


def may_use(agent_name: str, user: str) -> bool:
	"""True when ``user`` may chat with, run or message the agent ``agent_name``.

	The user is enabled, has Jarvis access and is not Administrator or Guest; the
	agent is enabled; and the user owns it, or it is Shared, not a draft, and the user
	or one of their roles is in its ``access`` table."""
	if not agent_name or not isinstance(agent_name, str):
		return False
	row = frappe.db.get_value(DOCTYPE, agent_name, _ROW_FIELDS, as_dict=True)
	return row_allows(row, user)


def may_edit(agent_name: str, user: str) -> bool:
	"""True when ``user`` may change, share or delete the agent: its owner only."""
	if not agent_name or not isinstance(agent_name, str) or not _person_ok(user):
		return False
	return frappe.db.get_value(DOCTYPE, agent_name, "owner") == user


def row_allows(row, user: str) -> bool:
	"""``may_use`` on an agent row the caller has already read (``name``, ``owner``,
	``enabled``, ``visibility``), so a caller that needs the row anyway reads it once."""
	return bool(row) and bool(cint(row.get("enabled"))) and reaches(row, user)


def reaches(row, user: str) -> bool:
	"""``row_allows`` without the enabled check, for a caller that then says why a
	switched off agent cannot run. Never True on its own for a use: the caller must
	still refuse a disabled agent."""
	if not row or not _person_ok(user):
		return False
	if row.get("owner") == user:
		return True
	if row.get("visibility") != SHARED or is_draft(row):
		return False
	return _in_access(row.get("name"), user)


def is_draft(row) -> bool:
	"""Whether the agent is a draft (BLD-1): only its owner reaches it, and no routine or
	channel runs it (``door``). A row read without ``is_draft`` is read again, so a caller
	with an older field list never lets a shared person into a draft."""
	if not row:
		return False
	if "is_draft" in row:
		return bool(cint(row.get("is_draft")))
	return bool(cint(frappe.db.get_value(DOCTYPE, row.get("name"), "is_draft"))) if row.get("name") else False


def person_ok(user) -> bool:
	"""A real, enabled person with Jarvis access (the first test of ``may_use``)."""
	return _person_ok(user)


def _person_ok(user) -> bool:
	"""A real, enabled person with Jarvis access."""
	from jarvis.permissions import has_jarvis_access

	if not isinstance(user, str) or user in _NEVER:
		return False
	if not cint(frappe.db.get_value("User", user, "enabled")):
		return False
	return has_jarvis_access(user)


def _in_access(agent_name: str, user: str) -> bool:
	# system context: a child table read on a row the caller may not read; the rule
	# above it decides, and only a yes or no leaves this function.
	rows = frappe.get_all(
		ACCESS,
		filters={"parent": agent_name, "parenttype": DOCTYPE, "parentfield": "access"},
		fields=["principal_type", "principal"],
	)
	roles = None
	for row in rows:
		if row.principal in _NEVER:
			continue
		if row.principal_type == "User" and row.principal == user:
			return True
		if row.principal_type == "Role":
			roles = roles if roles is not None else set(frappe.get_roles(user))
			if row.principal in roles:
				return True
	return False
