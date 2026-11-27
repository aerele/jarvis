"""Jarvis Routine: a stored list of steps an agent runs as a person.

Jarvis User may read and write their own routines (``if_owner``). The query hook
and ``has_permission`` below scope every read to ``routine_owner``, so the agent's
generic read tools never reach another person's routine."""

import frappe
from frappe.model.document import Document

from jarvis.permissions import NotRenamable

DOCTYPE = "Jarvis Routine"


class JarvisRoutine(NotRenamable, Document):
	pass


def get_permission_query_conditions(user=None, doctype=None) -> str:
	user = user or frappe.session.user
	if user == "Administrator":
		return ""
	return f"`tab{DOCTYPE}`.`routine_owner` = {frappe.db.escape(user)}"


def has_permission(doc, ptype: str = "read", user: str | None = None) -> bool:
	user = user or frappe.session.user
	if user == "Administrator" or ptype == "create":
		# ``create`` is governed by the role row; the routine API sets routine_owner.
		return True
	return doc.get("routine_owner") == user
