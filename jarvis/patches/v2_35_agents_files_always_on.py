"""Files are always on for every user agent (owner decision, 2026-12-02).

The code ignores the stored ``files_enabled`` value now; this sets it to 1 on every
existing row so the column agrees with what the agent does. Idempotent: a row that is
already 1 is not touched. No commit: the migrate commits.
"""

import frappe


def execute():
	if not frappe.get_meta("Jarvis User Agent").has_field("files_enabled"):
		return
	agent = frappe.qb.DocType("Jarvis User Agent")
	(frappe.qb.update(agent).set(agent.files_enabled, 1).where(agent.files_enabled != 1)).run()
