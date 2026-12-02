"""Jarvis Site Login Limit: one person's sign-in attempts on one website (S1 and S2 of the
saved logins review, and the one-time sign-in cards). Kept in the database so the periodic
cache clear cannot reset it; ``computer._claim_attempt`` locks the row so parallel sign-ins
queue. Server state: the person may read their own row, nobody writes through a door."""

import frappe
from frappe.model.document import Document

from jarvis.permissions import NotRenamable

DOCTYPE = "Jarvis Site Login Limit"


class JarvisSiteLoginLimit(NotRenamable, Document):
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
