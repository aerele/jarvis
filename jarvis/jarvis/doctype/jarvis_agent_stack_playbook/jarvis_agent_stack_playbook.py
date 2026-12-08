"""Jarvis Agent Stack Playbook: child row of Jarvis Agent Stack."""

from frappe.model.document import Document

from jarvis.permissions import NotRenamable


class JarvisAgentStackPlaybook(NotRenamable, Document):
	pass
