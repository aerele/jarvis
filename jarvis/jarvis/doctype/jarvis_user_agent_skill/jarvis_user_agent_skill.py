"""Jarvis User Agent Skill: child row of Jarvis User Agent, one skill the agent owns (its own copy)."""

from frappe.model.document import Document

from jarvis.permissions import NotRenamable


class JarvisUserAgentSkill(NotRenamable, Document):
	pass
