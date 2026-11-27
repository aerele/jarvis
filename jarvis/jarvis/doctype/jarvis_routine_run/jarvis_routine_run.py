"""Jarvis Routine Run: one run of a routine.

System Manager only at the role level. The routines API reads runs with
``frappe.db`` / ``frappe.qb`` after its own access check, so no generic read
reaches them."""

import frappe
from frappe.model.document import Document

from jarvis.permissions import NotRenamable

DOCTYPE = "Jarvis Routine Run"


class JarvisRoutineRun(NotRenamable, Document):
	pass


def get_permission_query_conditions(user=None, doctype=None) -> str:
	"""List and report reads see the caller's own runs only, System Manager included."""
	user = user or frappe.session.user
	if user == "Administrator":
		return ""
	return f"`tab{DOCTYPE}`.`run_user` = {frappe.db.escape(user)}"
