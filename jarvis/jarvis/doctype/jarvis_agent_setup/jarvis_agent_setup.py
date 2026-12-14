"""Jarvis Agent Setup: saved progress of making one agent (steps 1-7, M-156).

The agent record is made only after the gate passes; this row keeps the steps done, answers and
results so any door (Jarvis chat, Agents page, Agents home) can resume it. Owner only."""

import frappe
from frappe.model.document import Document
from frappe.utils import add_days, now_datetime

from jarvis.permissions import NotRenamable

DOCTYPE = "Jarvis Agent Setup"
ABANDON_AFTER_DAYS = 30  # M-161 (Q8)


class JarvisAgentSetup(NotRenamable, Document):
	pass


def get_permission_query_conditions(user=None, doctype=None) -> str:
	user = user or frappe.session.user
	if user == "Administrator":
		return ""
	return f"`tab{DOCTYPE}`.`owner_user` = {frappe.db.escape(user)}"


def has_permission(doc, ptype: str = "read", user: str | None = None) -> bool:
	from jarvis.permissions import person_only

	return person_only(doc.get("owner_user"), user)


def abandon_stale() -> None:
	"""Daily: an open setup untouched for 30 days is marked abandoned (kept, not deleted)."""
	cutoff = add_days(now_datetime(), -ABANDON_AFTER_DAYS)
	# system context: scheduler job over every person's setups
	stale = frappe.get_all(
		DOCTYPE, filters={"status": ("in", ("open", "gate_failed")), "modified": ("<", cutoff)}, pluck="name"
	)
	for name in stale:
		frappe.db.set_value(DOCTYPE, name, "status", "abandoned", update_modified=False)
