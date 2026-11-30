"""Jarvis Computer Session: one private computer of one agent for one person.

System Manager only at the role level. ``jarvis.agents.computer`` reads and writes the
rows with ``frappe.db`` after its own access check, so no generic read reaches them.
``live_key`` is set while the computer is open and NULL once it is closed: its unique
index keeps one open computer per (agent, person)."""

from frappe.model.document import Document

from jarvis.permissions import NotRenamable

DOCTYPE = "Jarvis Computer Session"


class JarvisComputerSession(NotRenamable, Document):
	pass


def get_permission_query_conditions(user=None, doctype=None) -> str:
	"""List and report reads see the caller's own rows only, System Manager included."""
	import frappe

	user = user or frappe.session.user
	if user == "Administrator":
		return ""
	return f"`tab{DOCTYPE}`.`person` = {frappe.db.escape(user)}"


def has_permission(doc, ptype: str = "read", user: str | None = None) -> bool:
	"""Server state: only reading, and only the person's own rows; System Manager included.
	Every write is the server's own (``ignore_permissions`` after its access check), so no
	create, write, delete, share or import for anyone but Administrator."""
	import frappe

	from jarvis.permissions import person_only

	user = user or frappe.session.user
	if user == "Administrator":
		return True
	return ptype == "read" and person_only(doc.get("person"), user)
