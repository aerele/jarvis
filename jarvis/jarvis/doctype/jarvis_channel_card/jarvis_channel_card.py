"""Jarvis Channel Card: one Telegram change card (Amendments 26). Server-written only;
``jarvis.agents.telegram_cards`` reads and writes it with ``frappe.db``."""

from frappe.model.document import Document

from jarvis.permissions import NotRenamable


class JarvisChannelCard(NotRenamable, Document):
	pass
