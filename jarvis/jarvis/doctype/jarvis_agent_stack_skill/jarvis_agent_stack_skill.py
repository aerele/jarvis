"""Jarvis Agent Stack Skill: child row of Jarvis Agent Stack."""

from frappe.model.document import Document

from jarvis.permissions import NotRenamable


class JarvisAgentStackSkill(NotRenamable, Document):
	pass
