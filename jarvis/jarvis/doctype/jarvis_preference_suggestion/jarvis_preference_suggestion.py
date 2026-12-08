"""Jarvis Preference Suggestion DocType controller.

A habit noticed by chat mining (``jarvis.learning.chat_mining``) for one user,
waiting to be offered as an in-chat card. One row per (user, pref_type, value).
Only types on the closed list in ``jarvis.learning.preference_types`` are
accepted. ``owner`` is stamped from ``user`` (mining runs as Administrator).
"""

import frappe
from frappe import _
from frappe.model.document import Document

from jarvis.learning import preference_types
from jarvis.permissions import NotRenamable


class JarvisPreferenceSuggestion(NotRenamable, Document):
	def before_insert(self):
		if self.user:
			self.owner = self.user

	def validate(self):
		if not self.user:
			frappe.throw(_("User is required."))
		if not preference_types.is_valid(self.pref_type, self.value):
			frappe.throw(_("This preference type or value is not allowed."))
		self.statement = preference_types.statement(self.pref_type, self.value)
