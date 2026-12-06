"""Jarvis Routine Pending: a start of a routine kept while the routine was busy (SLC-T1).

Only ``jarvis.agents.trigger_pending`` inserts and removes rows (``flags.from_triggers``,
a server flag Frappe never takes from a client). A row holds the record or event a
routine was started for, so nobody but Administrator reads one: System Manager has the
role row for Desk, and the hooks below still scope it to nothing."""

import frappe
from frappe import _
from frappe.model.document import Document

from jarvis.permissions import NotRenamable

DOCTYPE = "Jarvis Routine Pending"


class JarvisRoutinePending(NotRenamable, Document):
	def validate(self):
		if not self.flags.from_triggers:
			frappe.throw(_("Pending routine starts are kept by Jarvis only."), frappe.PermissionError)


def get_permission_query_conditions(user=None, doctype=None) -> str:
	"""Administrator only: a row names a record the routine's owner was started for."""
	user = user or frappe.session.user
	return "" if user == "Administrator" else "1=0"


def has_permission(doc, ptype: str = "read", user: str | None = None) -> bool:
	return (user or frappe.session.user) == "Administrator"
