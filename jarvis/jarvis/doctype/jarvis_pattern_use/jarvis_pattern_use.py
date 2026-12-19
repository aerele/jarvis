"""Jarvis Pattern Use - one auto-filled value on a chat draft, and whether the
saved document kept or changed it (jarvis.learning.draft_fills)."""

from frappe.model.document import Document

from jarvis.permissions import NotRenamable


class JarvisPatternUse(NotRenamable, Document):
	pass
