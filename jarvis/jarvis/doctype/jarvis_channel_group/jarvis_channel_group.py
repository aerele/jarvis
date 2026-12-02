"""Jarvis Channel Group: one Telegram group switched on for an agent (Amendments 29). Server-written only;
``jarvis.agents.telegram_groups`` reads and writes it with ``frappe.db``."""

from frappe.model.document import Document

from jarvis.permissions import NotRenamable


class JarvisChannelGroup(NotRenamable, Document):
	pass
