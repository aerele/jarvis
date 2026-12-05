"""The person's own web searches and page reads with an agent, for the SPA (step 1 of the web).

The endpoint names the agent only: the person is always the session user, so nobody sees another
person's searches, the agent's owner included. No panel shows it yet; the endpoint is there for one.
"""

import frappe
from frappe import _

from jarvis.agents import access, web
from jarvis.chat import user_agents
from jarvis.permissions import refuse_in_tool_dispatch, require_jarvis_user

_FIELDS = ["name", "agent_id", "owner", "enabled", "visibility"]
_NOT_FOUND = "This agent was not found, or it is not shared with you."


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def list_web_activity(name: str, limit: int | None = 50) -> dict:
	"""``data``: ``[{at, kind: search | read, target, allowed}]``, the caller's own recent web
	searches and page reads with this agent, newest first (at most 200). ``target``: the search
	words or the page's host and path (never a query string or page text). A person who lost the
	share still sees their own past rows."""
	refuse_in_tool_dispatch()
	user_agents.require_enabled()
	row = frappe.db.get_value(user_agents.DOCTYPE, name, _FIELDS, as_dict=True) if name else None
	user = frappe.session.user
	if not row or not (
		access.row_allows(row, user) or frappe.db.exists(web.ACTION, {"agent": row.name, "person": user})
	):
		frappe.throw(_(_NOT_FOUND), frappe.PermissionError)
	return {"ok": True, "data": web.activity(row.name, user, limit)}
