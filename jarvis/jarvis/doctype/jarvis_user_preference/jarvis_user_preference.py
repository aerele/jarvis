"""Jarvis User Preference DocType controller.

One row per personal presentation preference (report format, answer length,
tone...) for one ``user``. Writers are ``jarvis.chat.preferences``
(``save_preference`` / ``remove_preference``); the chat turn reads Active rows
through ``user_preferences_clause``.

Rules enforced here, whichever path writes the row:
  * ``pref_type`` / ``value`` must be on the closed list in
	``jarvis.learning.preference_types`` (no ERP, company or transaction values);
  * at most one Active row per (user, pref_type);
  * ``owner`` is stamped from ``user`` so owner-visibility holds even when the
	row is inserted by backend code running as Administrator (the
	``Jarvis Personalise Question`` idiom).
"""

import frappe
from frappe import _
from frappe.model.document import Document

from jarvis.learning import preference_types
from jarvis.permissions import NotRenamable

DOCTYPE = "Jarvis User Preference"


class JarvisUserPreference(NotRenamable, Document):
	def before_insert(self):
		if self.user:
			self.owner = self.user

	def validate(self):
		if not self.user:
			frappe.throw(_("User is required."))
		if not preference_types.is_valid(self.pref_type, self.value):
			frappe.throw(_("This preference type or value is not allowed."))
		self.statement = preference_types.statement(self.pref_type, self.value)
		if self.status == "Active":
			clash = frappe.db.exists(
				DOCTYPE,
				{
					"user": self.user,
					"pref_type": self.pref_type,
					"status": "Active",
					"name": ["!=", self.name or ""],
				},
			)
			if clash:
				frappe.throw(_("There is already an active preference of this type."))

	def on_update(self):
		_clear_cache(self.user)

	def on_trash(self):
		_clear_cache(self.user)


def _clear_cache(user):
	try:
		from jarvis.chat import preferences

		preferences.clear_cache(user)
	except Exception:
		# A stale cached clause keeps applying the old preference: make it visible.
		frappe.log_error(title="preferences: cache clear failed", message=frappe.get_traceback())
