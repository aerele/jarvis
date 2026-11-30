"""Clean up what deleted user agents left behind.

Deleting an agent used to leave its Jarvis Chat Session rows, and some of its threads
Active. This removes the session rows whose key is a user agent key of an agent that no
longer exists, and archives the Active threads of such agents (their open cards stop
waiting). Root and role-agent sessions never match: only ``agent:agent-u-<10 hex>:``
keys are looked at. Safe to run again, and on a site with none of these. No commit:
the migrate commits.
"""

import frappe

from jarvis.chat import pending_actions, user_agents

CONV = "Jarvis Conversation"
SESSION = "Jarvis Chat Session"
PA = "Jarvis Pending Action"


def execute():
	if not frappe.db.table_exists(SESSION) or not frappe.db.table_exists("Jarvis User Agent"):
		return
	# system context: a patch has no user.
	live = set(frappe.get_all("Jarvis User Agent", pluck="agent_id"))
	_delete_orphan_sessions(live)
	_archive_orphan_threads(live)


def _delete_orphan_sessions(live: set) -> None:
	keys = frappe.db.sql(
		"SELECT name, session_key FROM `tabJarvis Chat Session` WHERE session_key LIKE %s",
		(user_agents.SESSION_PREFIX + "%",),
	)
	for name, key in keys:
		match = user_agents.SESSION_RE.match(key or "")
		if match and match.group(1) not in live:
			frappe.db.delete(SESSION, {"name": name})


def _archive_orphan_threads(live: set) -> None:
	rows = frappe.get_all(
		CONV,
		filters={
			"status": "Active",
			"agent_initiated": 0,
			"user_agent": ["like", user_agents.ID_PREFIX + "%"],
		},
		fields=["name", "user_agent"],
	)
	for row in rows:
		if not user_agents.ID_RE.fullmatch(row.user_agent or "") or row.user_agent in live:
			continue
		frappe.db.set_value(CONV, row.name, "status", "Archived", update_modified=False)
		_cancel_cards(row.name)


def _cancel_cards(conversation: str) -> None:
	if not pending_actions._store.table_ready():
		return
	pending = frappe.db.sql_list(
		f"SELECT name FROM `tab{PA}` WHERE conversation=%s AND kind='chat' AND status='Pending'",
		(conversation,),
	)
	for name in pending:
		pending_actions._terminal_update(name, ["Pending"], "Cancelled", reason_code="archived")
