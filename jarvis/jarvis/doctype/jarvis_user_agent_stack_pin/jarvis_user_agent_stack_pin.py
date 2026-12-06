"""Jarvis User Agent Stack Pin: child row of Jarvis User Agent, one site stack version the
agent uses (M-126: a pinned version, changed only by the owner's Accept).

Written only by ``jarvis.agents.stacks.pins``. The stack and its version are plain names, not
links, so the stack's owner can still delete or unshare it: the agent then goes without it
and says so (``pins.delivery``)."""

from frappe.model.document import Document

from jarvis.permissions import NotRenamable


class JarvisUserAgentStackPin(NotRenamable, Document):
	pass
