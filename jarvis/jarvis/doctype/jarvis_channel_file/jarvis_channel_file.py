"""Jarvis Channel File: one file a channel carried in or out (Amendments 31). An audit row only:
who, which agent, where, which way, the cleaned name, size and kind, and whether it was allowed
(with the reason when not). Never the content. Server-written only; ``jarvis.agents.channel_files``
writes it."""

from frappe.model.document import Document

from jarvis.permissions import NotRenamable


class JarvisChannelFile(NotRenamable, Document):
	pass
