"""Jarvis Work Profile: one person's org context and activity snapshot for agent creation.

Private to the person: list reads and every ptype are scoped to the person, System Manager
included (``person_only``). Code that builds the profile runs as that person."""

import frappe
from frappe.model.document import Document

from jarvis.permissions import NotRenamable

DOCTYPE = "Jarvis Work Profile"


class JarvisWorkProfile(NotRenamable, Document):
	pass


def get_permission_query_conditions(user=None, doctype=None) -> str:
	"""Own row only, System Manager included (Administrator exempt)."""
	user = user or frappe.session.user
	if user == "Administrator":
		return ""
	return f"`tab{DOCTYPE}`.`user` = {frappe.db.escape(user)}"


def has_permission(doc, ptype: str = "read", user: str | None = None) -> bool:
	from jarvis.permissions import person_only

	return person_only(doc.get("user"), user)
