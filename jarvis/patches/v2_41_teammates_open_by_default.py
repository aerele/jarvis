"""Agents may ask each other with no setup: an agent still on the old default ("Only these" with
an empty list) moves to "Any agent I can use". An agent whose owner made a list keeps it.

The setting decides whether an agent gets ``ask_agent``, so the changed agents that are on wait
for a push again, as a save of each would do. Safe to run again. No commit: the migrate commits.
"""

import frappe

from jarvis.chat import user_agent_sync, user_agents

AGENT = "Jarvis User Agent"


def execute():
	if not frappe.db.table_exists(AGENT):
		return
	# A patch runs in system context, so get_all (no permission check) is right here.
	rows = frappe.get_all(AGENT, fields=["name", "enabled", "teammates_mode", "teammates_json"])
	old = (None, "", user_agents.TEAMMATES_ONLY)
	opened = [r for r in rows if r.teammates_mode in old and not user_agents.teammate_names(r)]
	if not opened:
		return
	frappe.db.set_value(
		AGENT,
		{"name": ("in", [r.name for r in opened])},
		"teammates_mode",
		user_agents.TEAMMATES_ANY,
		update_modified=False,
	)
	enabled = [r.name for r in opened if r.enabled]
	if enabled and user_agents.is_enabled():
		user_agent_sync._set(enabled, "Pending", "")
		user_agent_sync.request_sync()
