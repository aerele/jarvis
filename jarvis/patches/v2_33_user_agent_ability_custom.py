"""Every agent saved before ability levels keeps exactly its tools: it becomes Custom.

A blank ``ability_level`` already reads as Custom (``user_agents.level_of``), so the
agent never gains a tool, also between the schema sync and this patch. This only makes
the stored value say so. Safe to run again: only blank rows are touched. No commit:
the migrate commits.
"""

import frappe


def execute():
	if not frappe.get_meta("Jarvis User Agent").has_field("ability_level"):
		return
	agent = frappe.qb.DocType("Jarvis User Agent")
	(
		frappe.qb.update(agent)
		.set(agent.ability_level, "Custom")
		.where(agent.ability_level.isnull() | (agent.ability_level == ""))
	).run()
