"""Jarvis User Agent Connector Action: child row of Jarvis User Agent, one connector action the agent may call."""

from frappe.model.document import Document

from jarvis.permissions import NotRenamable


class JarvisUserAgentConnectorAction(NotRenamable, Document):
	pass
