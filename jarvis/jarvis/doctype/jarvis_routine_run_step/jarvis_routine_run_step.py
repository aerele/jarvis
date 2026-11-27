"""Jarvis Routine Run Step: one step of a routine run.

System Manager only at the role level. The routines API reads steps with
``frappe.db`` / ``frappe.qb`` after its own access check, so no generic read
reaches them."""

import frappe
from frappe.model.document import Document

from jarvis.permissions import NotRenamable

DOCTYPE = "Jarvis Routine Run Step"


class JarvisRoutineRunStep(NotRenamable, Document):
	pass


def get_permission_query_conditions(user=None, doctype=None) -> str:
	"""List and report reads see steps of the caller's own runs, or steps that
	ran as the caller (an approver's commit step), System Manager included."""
	user = user or frappe.session.user
	if user == "Administrator":
		return ""
	esc = frappe.db.escape(user)
	return (
		f"(`tab{DOCTYPE}`.`run_as` = {esc} or exists (select 1 from `tabJarvis Routine Run` r "
		f"where r.name = `tab{DOCTYPE}`.`run` and r.run_user = {esc}))"
	)


def has_permission(doc, ptype: str = "read", user: str | None = None) -> bool:
	"""A step belongs to the person its run ran for (the run's ``run_user``), every
	ptype; System Manager included (Administrator exempt)."""
	from jarvis.permissions import person_only

	run = doc.get("run")
	return person_only(frappe.db.get_value("Jarvis Routine Run", run, "run_user") if run else None, user)
