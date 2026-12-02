"""Jarvis Channel Ask: a guest's turn in a Telegram group and its ask-the-owner card (Amendments 29).
Server-written only; ``jarvis.agents.telegram_groups`` reads and writes it with ``frappe.db``."""

from frappe.model.document import Document

from jarvis.permissions import NotRenamable


class JarvisChannelAsk(NotRenamable, Document):
	pass
