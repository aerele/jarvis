"""Jarvis Turn Usage DocType controller.

One append-only row per completed turn's usage attribution (role-labelled,
cache-aware usage-dashboard Part A, task U1, extended in Phase 3 for historical
provider attribution, reasoning tokens, and historical pricing snapshots).
Written best-effort inside ``jarvis.chat.usage.record_turn_usage`` on the
RECORDED and VALID_ZERO paths, try/except-wrapped so a write failure here can
never change that function's returned outcome or raise into the turn (the
module's NEVER-raises contract). There is no end-user create/write/delete;
every insert goes through a server path with ``ignore_permissions=True``.
"""

import frappe
from frappe.model.document import Document

from jarvis.permissions import NotRenamable


class JarvisTurnUsage(NotRenamable, Document):
	pass


def on_doctype_update() -> None:
	"""Composite indexes supporting personal and workspace dashboard date-range scans."""
	frappe.db.add_index("Jarvis Turn Usage", ["user", "day"], index_name="user_day_idx")
	frappe.db.add_index("Jarvis Turn Usage", ["day", "model"], index_name="day_model_idx")
	frappe.db.add_index("Jarvis Turn Usage", ["attribution_scope", "day"], index_name="scope_day_idx")
