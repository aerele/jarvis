"""Jarvis Agent Stack Access: child row of Jarvis Agent Stack."""

from frappe.model.document import Document

from jarvis.permissions import NotRenamable


class JarvisAgentStackAccess(NotRenamable, Document):
	pass
