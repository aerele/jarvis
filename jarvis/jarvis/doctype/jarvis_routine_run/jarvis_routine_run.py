"""Jarvis Routine Run: one run of a routine.

System Manager only at the role level. The routines API reads runs with
``frappe.db`` / ``frappe.qb`` after its own access check, so no generic read
reaches them.

Only the runner writes a run. It inserts with ``flags.from_runner`` (a server flag:
Frappe never takes ``flags`` from a client) and changes rows with ``frappe.db``. Any
other insert, and any other save that changes a runner field, is refused, so a person
(a System Manager editing their own run from Desk or a generic tool included) cannot
forge an approval, a status or the approved-values snapshot."""

import json

import frappe
from frappe import _
from frappe.model.document import Document

from jarvis.permissions import NotRenamable

DOCTYPE = "Jarvis Routine Run"
RUNNER_FIELDS = (
	"routine",
	"run_user",
	"status",
	"state_json",
	"approval_request",
	"model_calls",
	"current_step",
	"dedupe_key",
	"job_token",
	"heartbeat_at",
)


class JarvisRoutineRun(NotRenamable, Document):
	def validate(self):
		if self.flags.from_runner:
			return
		if self.is_new():
			frappe.throw(_("Routine runs are started from the Agents page."), frappe.PermissionError)
		before = self.get_doc_before_save()
		changed = [f for f in RUNNER_FIELDS if before and _norm(f, before.get(f)) != _norm(f, self.get(f))]
		if changed:
			frappe.throw(
				_("Only the routine runner can change {0}.").format(changed[0]), frappe.PermissionError
			)


def _norm(field: str, value):
	if value in (None, ""):
		return None
	if field == "heartbeat_at":
		return frappe.utils.get_datetime(value)
	if isinstance(value, str):
		try:
			return json.loads(value)
		except ValueError:
			return value
	return value


def get_permission_query_conditions(user=None, doctype=None) -> str:
	"""List and report reads see the caller's own runs only, System Manager included."""
	user = user or frappe.session.user
	if user == "Administrator":
		return ""
	return f"`tab{DOCTYPE}`.`run_user` = {frappe.db.escape(user)}"


def has_permission(doc, ptype: str = "read", user: str | None = None) -> bool:
	"""Own rows only, every ptype; System Manager included (Administrator exempt)."""
	from jarvis.permissions import person_only

	return person_only(doc.get("run_user"), user)
