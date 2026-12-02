"""Jarvis Site Login Agent: one agent a person allowed to use one of their saved logins
(B4 of the saved logins review). Server state, like ``Jarvis Site Login``: the person may
read their own rows, nobody writes through a generic door. ``no_ask`` is set only from the
person's own sign-in card in the app (``api_computer.confirm_site_login``)."""

import frappe
from frappe.model.document import Document

from jarvis.permissions import NotRenamable

DOCTYPE = "Jarvis Site Login Agent"


class JarvisSiteLoginAgent(NotRenamable, Document):
	pass


def get_permission_query_conditions(user=None, doctype=None) -> str:
	"""List and report reads see the caller's own rows only, System Manager included."""
	user = user or frappe.session.user
	if user == "Administrator":
		return ""
	return f"`tab{DOCTYPE}`.`person` = {frappe.db.escape(user)}"


def has_permission(doc, ptype: str = "read", user: str | None = None) -> bool:
	"""Only reading, and only the person's own row."""
	from jarvis.permissions import person_only

	user = user or frappe.session.user
	return ptype == "read" and person_only(doc.get("person"), user)


def on_doctype_update():
	"""One row per login and agent."""
	frappe.db.add_unique(DOCTYPE, ["login", "agent"], constraint_name="login_agent")
