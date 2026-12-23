"""Jarvis Ask Count: how often a person asked one agent the same kind of thing.

Only ``jarvis.agents.routine_offer`` writes rows (``flags.from_routine_offer``, a server flag
Frappe never takes from a client). A row says what a person keeps asking an agent, so nobody
but Administrator reads one: System Manager has the role row for Desk, and the hooks below
still scope it to nothing."""

import frappe
from frappe import _
from frappe.model.document import Document

from jarvis.permissions import NotRenamable


class JarvisAskCount(NotRenamable, Document):
	def validate(self):
		if not self.flags.from_routine_offer:
			frappe.throw(_("Ask counts are kept by Jarvis only."), frappe.PermissionError)


def get_permission_query_conditions(user=None, doctype=None) -> str:
	user = user or frappe.session.user
	return "" if user == "Administrator" else "1=0"


def has_permission(doc, ptype: str = "read", user: str | None = None) -> bool:
	return (user or frappe.session.user) == "Administrator"
