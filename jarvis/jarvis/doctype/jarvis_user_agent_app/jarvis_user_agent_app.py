"""Jarvis User Agent App: child row of Jarvis User Agent, one app (connector key) the agent may use."""

from frappe.model.document import Document

from jarvis.permissions import NotRenamable


class JarvisUserAgentApp(NotRenamable, Document):
	pass
