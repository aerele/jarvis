import re

import frappe
from frappe import _
from frappe.model.document import Document

from jarvis.permissions import NotRenamable, WrittenByServerOnly
from jarvis.whatsapp import senders

_UNVERIFIED = {
	"verified": 0,
	"verified_at": None,
	"code_hash": None,
	"code_expires_at": None,
	"code_attempts": 0,
}


class JarvisWhatsAppUser(WrittenByServerOnly, NotRenamable, Document):
	def validate(self):
		super().validate()
		if not re.fullmatch(r"[0-9]{8,15}", self.number or ""):
			frappe.throw(_("Write the number as digits only, with its country code."))
		moved = not self.is_new() and self.has_value_changed("user")
		if moved:
			self.update(_UNVERIFIED)  # the new user has not shown that the phone is theirs
		# Turning a number off must work even when its user has left.
		if (self.is_new() or moved or self.enabled) and not senders.is_linkable(self.user):
			frappe.throw(_("Choose an active user who can use Jarvis. Administrator cannot be linked."))

	def on_update(self):
		before = self.get_doc_before_save()
		if before and (before.user != self.user or not self.enabled):
			senders.ignore_waiting(self.name)

	def on_trash(self):
		super().on_trash()
		senders.ignore_waiting(self.name)
