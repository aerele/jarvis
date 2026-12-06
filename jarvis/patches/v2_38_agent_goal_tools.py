"""BASE-11 (wave 15): the goal tools and house rule 13 now go out only on an all Claude plan
pool (``user_agents.goals_runtime_ok``), and HR-13 has new words. What the runtime holds for
every agent changes, but nothing re-pushes an agent that is already Synced.

So every enabled agent is marked Pending and one push is queued, as the agent saves do. Only
while user agents are on (off, the runtime has none). Safe to run again: it only asks for one
more push. No commit: the migrate commits.
"""

import frappe

AGENT = "Jarvis User Agent"


def execute():
	from jarvis.chat import user_agent_sync, user_agents

	if not frappe.db.table_exists(AGENT) or not user_agents.is_enabled():
		return
	agent = frappe.qb.DocType(AGENT)
	names = frappe.qb.from_(agent).select(agent.name).where(agent.enabled == 1).run(pluck=True)
	if not names:
		return
	(frappe.qb.update(agent).set(agent.sync_status, "Pending").where(agent.name.isin(names))).run()
	user_agent_sync.request_sync()
