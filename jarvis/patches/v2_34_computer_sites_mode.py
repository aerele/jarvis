"""RC19: an agent's computer opens only its listed sites, or any public website.

Nothing widens for an agent saved before the mode existed: every such row is ``list`` and
keeps its list, an empty list still meaning no site. The schema sync already fills the new
column with its default (``list``); this sets any row it left blank. Idempotent: it never
touches a row that has a mode, so an owner's later ``any`` stays. No commit: the migrate
commits.
"""

import frappe


def execute():
	if not frappe.get_meta("Jarvis User Agent").has_field("computer_sites_mode"):
		return
	agent = frappe.qb.DocType("Jarvis User Agent")
	(
		frappe.qb.update(agent)
		.set(agent.computer_sites_mode, "list")
		.where(agent.computer_sites_mode.isnull() | (agent.computer_sites_mode == ""))
	).run()
