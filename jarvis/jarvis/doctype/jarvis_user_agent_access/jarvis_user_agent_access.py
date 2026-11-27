"""Jarvis User Agent Access: child row of Jarvis User Agent, one user or role that may use a shared agent."""

from frappe.model.document import Document

from jarvis.permissions import NotRenamable


class JarvisUserAgentAccess(NotRenamable, Document):
	pass
