"""Jarvis Channel Button: one next-step button on a Telegram message (Run again, Show more,
Run now). Server-written only; ``jarvis.agents.telegram_buttons`` reads and writes it with
``frappe.db``."""

from frappe.model.document import Document

from jarvis.permissions import NotRenamable


class JarvisChannelButton(NotRenamable, Document):
	pass
