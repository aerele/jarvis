"""Jarvis Agent Template Access: child row of Jarvis Agent Template."""

from frappe.model.document import Document

from jarvis.permissions import NotRenamable


class JarvisAgentTemplateAccess(NotRenamable, Document):
	pass
