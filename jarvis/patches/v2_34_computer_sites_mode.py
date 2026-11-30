"""RC19: an agent's computer opens any public website, or only its listed sites.

Every agent saved before the mode existed keeps what its owner set: a non-empty list of
sites becomes ``list`` (it still opens only those), and an agent with no list becomes
``any``. The schema sync fills the new column with its default (``any``) first, so the
rows with a list are set back to ``list`` here. Runs once (Patch Log): a later owner's
choice is never touched again. No commit: the migrate commits.
"""

import frappe


def execute():
	if not frappe.get_meta("Jarvis User Agent").has_field("computer_sites_mode"):
		return
	agent = frappe.qb.DocType("Jarvis User Agent")
	has_sites = agent.computer_sites.isnotnull() & (agent.computer_sites != "")
	(frappe.qb.update(agent).set(agent.computer_sites_mode, "list").where(has_sites)).run()
	(
		frappe.qb.update(agent)
		.set(agent.computer_sites_mode, "any")
		.where(~has_sites & (agent.computer_sites_mode.isnull() | (agent.computer_sites_mode == "")))
	).run()
