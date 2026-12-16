"""Jarvis Routine Agent Task: one agent turn that a routine step handed to one of the owner's agents.

Written and read only by the runner (``jarvis.agents.agent_wait``). The unique ``unique_key``
(run lineage and step) is the never-twice mark: it is committed before the turn starts, so a retry
never starts the same task again. System Manager only at the role level; a list read sees only the
rows of the caller's own runs."""

import frappe
from frappe.model.document import Document

from jarvis.permissions import NotRenamable

DOCTYPE = "Jarvis Routine Agent Task"


class JarvisRoutineAgentTask(NotRenamable, Document):
	pass


def get_permission_query_conditions(user=None, doctype=None) -> str:
	user = user or frappe.session.user
	if user == "Administrator":
		return ""
	esc = frappe.db.escape(user)
	return (
		f"exists (select 1 from `tabJarvis Routine Run` r where r.name = `tab{DOCTYPE}`.`run` "
		f"and r.run_user = {esc})"
	)


def has_permission(doc, ptype: str = "read", user: str | None = None) -> bool:
	from jarvis.permissions import person_only

	run = doc.get("run")
	return person_only(frappe.db.get_value("Jarvis Routine Run", run, "run_user") if run else None, user)
