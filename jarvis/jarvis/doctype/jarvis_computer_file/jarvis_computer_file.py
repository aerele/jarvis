"""Jarvis Computer File: one file of a person's kept work folder with an agent.

The bytes live in a private File owned by the person; this row is the index the site reads
to list the folder without a computer, to restore it into the next computer and to purge it.
Person-only, like ``Jarvis Computer Session``; only the server writes (``computer_keep``)."""

from frappe.model.document import Document

from jarvis.permissions import NotRenamable

DOCTYPE = "Jarvis Computer File"


class JarvisComputerFile(NotRenamable, Document):
	pass


def get_permission_query_conditions(user=None, doctype=None) -> str:
	"""List and report reads see the caller's own rows only, System Manager included."""
	import frappe

	user = user or frappe.session.user
	if user == "Administrator":
		return ""
	return f"`tab{DOCTYPE}`.`person` = {frappe.db.escape(user)}"


def has_permission(doc, ptype: str = "read", user: str | None = None) -> bool:
	"""Only reading, and only the person's own rows. Deletes go through the server."""
	import frappe

	from jarvis.permissions import person_only

	user = user or frappe.session.user
	if user == "Administrator":
		return True
	return ptype == "read" and person_only(doc.get("person"), user)
