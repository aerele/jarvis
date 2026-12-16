"""The agent's settings screen: what its routines read as ``{{settings.key}}`` (step library 1f).

Owner only, both ways (``agent_settings.owner_view`` and ``set_values``): a person an agent is
shared with does not see or change them, and no agent tool reaches this. Every endpoint returns
``{"ok": True, "data": ...}`` or throws."""

import frappe

from jarvis.agents import agent_settings
from jarvis.chat import user_agents
from jarvis.permissions import refuse_in_tool_dispatch, require_jarvis_user


def _ok(data) -> dict:
	return {"ok": True, "data": data}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def get_agent_settings(agent: str) -> dict:
	"""``data``: ``[{key, label, type, default, value, choices?, doctype?, min?, max?}]``, the
	settings of one agent the caller owns. ``value`` is None while the default stands."""
	refuse_in_tool_dispatch()
	user_agents.require_enabled()
	return _ok(agent_settings.owner_view(agent, frappe.session.user))


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def set_agent_settings(agent: str, values: dict) -> dict:
	"""Set answers: ``values`` is ``{key: value}`` (an empty value puts the default back). Each is
	checked by the type of its setting. ``data``: the settings as ``get_agent_settings`` gives
	them. Routines read the new value at their next run."""
	refuse_in_tool_dispatch()
	user_agents.require_enabled()
	return _ok(agent_settings.set_values(agent, values, frappe.session.user))
