"""Jarvis Web Action: one web search or page read of an agent, allowed or refused.

The audit of the web: who, which agent, search or read, the words or the page's host and path,
allowed or refused and why. Never a query string, page text or a long code. Person-only, like
``Jarvis Computer Action``."""

from frappe.model.document import Document

from jarvis.permissions import NotRenamable

DOCTYPE = "Jarvis Web Action"


class JarvisWebAction(NotRenamable, Document):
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
	Every write is the server's own (``ignore_permissions``), so no create, write, delete,
	share or import for anyone but Administrator."""
	import frappe

	from jarvis.permissions import person_only

	user = user or frappe.session.user
	if user == "Administrator":
		return True
	return ptype == "read" and person_only(doc.get("person"), user)
