"""Jarvis Channel Link Code: a one-time code (stored as its sha256) that links a
channel sender to a person. System Manager only; the channel API reads it with
``frappe.db`` after its own check."""

import frappe
from frappe.model.document import Document

from jarvis.permissions import NotRenamable

DOCTYPE = "Jarvis Channel Link Code"


class JarvisChannelLinkCode(NotRenamable, Document):
	pass


def get_permission_query_conditions(user=None, doctype=None) -> str:
	"""List and report reads see the caller's own codes only, System Manager included."""
	user = user or frappe.session.user
	if user == "Administrator":
		return ""
	return f"`tab{DOCTYPE}`.`user` = {frappe.db.escape(user)}"


def has_permission(doc, ptype: str = "read", user: str | None = None) -> bool:
	"""Own rows only, every ptype; System Manager included (Administrator exempt)."""
	from jarvis.permissions import person_only

	return person_only(doc.get("user"), user)
