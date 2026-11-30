"""Jarvis Computer Action: one action an agent took on a person's computer.

The audit of the computer: who, which agent, what kind of action, the web host or the
first 200 characters of the command, how long and whether it worked. Never page text,
typed text or screenshots. Person-only, like ``Jarvis Computer Session``."""

from frappe.model.document import Document

from jarvis.permissions import NotRenamable

DOCTYPE = "Jarvis Computer Action"


class JarvisComputerAction(NotRenamable, Document):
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
