"""The apps an agent may use: its own list, one tick per app (M-098, Amendments 34).

An app is a connector KEY (``Jarvis Connector.key``), never a connector row name: the
person who chats resolves their OWN row of that key, or the one the company shared
(``broker._resolve_row``), so a shared person uses their own connection of a listed app.
A new agent has no app, and a newly connected app is given to no agent by itself.

The list replaces the old ``apps_enabled`` switch. The column stays, set by the agent's
controller from the list (on while the list has an app), so every reader of the add-on
switches (the tool list, the sync, the routine check) keeps working without the child
table. A legacy Custom agent keeps its own per-action picks and has no list.
"""

from __future__ import annotations

import frappe

CHILD = "Jarvis User Agent App"
FIELD = "apps"
CONNECTOR = "Jarvis Connector"
MAX_APPS = 20  # ASSUMED (design section 5)
NOT_ON_LIST_CODE = "app_not_on_agent"
NOT_ON_LIST = "{app} is not set up for this agent. Its owner can add it, from this chat or in its settings."


def not_on_list(label: str) -> tuple[str, str]:
	"""The broker's ``(code, message)`` for an app that is not on the agent's list."""
	return NOT_ON_LIST_CODE, NOT_ON_LIST.format(app=label)


def keys(agent: str | None) -> list[str]:
	"""The app keys on agent ``agent`` (its row name), in list order. System context: the
	callers already decided the person may use the agent (the broker, the turn, the
	settings tool), and a child table has no permission of its own."""
	if not agent:
		return []
	return frappe.get_all(
		CHILD,
		filters={"parent": agent, "parenttype": "Jarvis User Agent", "parentfield": FIELD},
		pluck="app_key",
		order_by="idx asc",
	)


def keys_by_agent(names: list[str]) -> dict[str, list[str]]:
	"""``{agent row name: [app key, ...]}`` for ``names`` in one query (system context, as
	``keys``)."""
	if not names:
		return {}
	rows = frappe.get_all(
		CHILD,
		filters={"parent": ["in", names], "parenttype": "Jarvis User Agent", "parentfield": FIELD},
		fields=["parent", "app_key"],
		order_by="idx asc",
	)
	out: dict[str, list[str]] = {}
	for row in rows:
		out.setdefault(row.parent, []).append(row.app_key)
	return out


def labels(app_keys: list[str]) -> dict[str, str]:
	"""``{key: label}`` from the connectors the CALLER can see (permission checked), their
	own Personal row first. A key they cannot see keeps its key as its label."""
	if not app_keys:
		return {}
	rows = frappe.get_list(
		CONNECTOR,
		filters={"key": ["in", list(app_keys)]},
		fields=["key", "label"],
		order_by="scope asc",
		limit_page_length=0,
	)
	found: dict[str, str] = {}
	for row in rows:
		found.setdefault(row.key, row.label or row.key)
	return {k: found.get(k, k) for k in app_keys}


def connected_apps() -> list[dict]:
	"""The session user's apps that are ready now: ``[{connector, key, label}]``. The rows a
	call would resolve for them (their own Personal row, else a Shared one) with a passing
	test, an allowed action and, for a sign-in app, their own sign-in (``readiness``,
	which never refreshes a token)."""
	from jarvis.connectors import action_rows, readiness
	from jarvis.tools.list_connector_actions import _resolve_connectors

	rows = list(_resolve_connectors(None, extra_fields=readiness.ROW_FIELDS).values())
	children = action_rows.by_parent([row["name"] for row in rows], list(readiness.ACTION_FIELDS))
	why_not = readiness.reasons(rows, children)
	return [
		{"connector": row["name"], "key": row["key"], "label": row.get("label") or row["key"]}
		for row in rows
		if why_not[row["name"]] is None
	]


def connect_rows(app_keys: list) -> list[dict]:
	"""BLD-4 (U22): the apps in ``app_keys`` the session user cannot use yet, as
	``[{connector, label, ready: False}]`` for a confirm card. ``connector`` is the app KEY
	(the same one an agent's list and ``list_my_apps`` use), never a connector row name, so the
	card never names another person's connection. Readiness is the caller's own
	(``connected_apps``). It never raises: a card that cannot read the connectors shows none."""
	wanted = list(dict.fromkeys(k for k in app_keys or [] if isinstance(k, str) and k))[:MAX_APPS]
	if not wanted:
		return []
	try:
		ready = {app["key"] for app in connected_apps()}
		missing = [k for k in wanted if k not in ready]
		names = labels(missing)
	except Exception:
		frappe.log_error(title="jarvis.agent_apps.connect_rows", message=frappe.get_traceback())
		return []
	return [{"connector": k, "label": names[k], "ready": False} for k in missing]


def agent_scope(agent: str | None) -> set[str] | None:
	"""The keys the agent ``agent`` (row name) may use, or None when no list applies (a
	legacy Custom agent: its picks decide, in the broker). An agent that cannot be found
	gets an empty set: fail closed."""
	from jarvis.chat import user_agents

	row = (
		frappe.db.get_value(user_agents.DOCTYPE, agent, ["name", "ability_level"], as_dict=True)
		if agent
		else None
	)
	if not row:
		return set()
	if user_agents.level_of(row) == user_agents.LEVEL_CUSTOM:
		return None
	return set(keys(agent))


def context_scope() -> set[str] | None:
	"""The keys the current call may use: None for an ordinary call (no agent), else the
	agent's list (``agent_scope``). An agent session whose agent cannot be resolved gets
	an empty set."""
	from jarvis.chat import user_agents

	context = user_agents.agent_context()
	if context is None:
		return None
	return agent_scope(context.agent)


def scope_for_agent_id(agent_id: str | None) -> set[str] | None:
	"""``agent_scope`` for a conversation's bound agent id (``Jarvis Conversation.user_agent``):
	None for a normal chat."""
	from jarvis.chat import user_agents

	if not agent_id:
		return None
	name = frappe.db.get_value(user_agents.DOCTYPE, {"agent_id": agent_id}, "name")
	return agent_scope(name)


def keep(rows_by_key: dict, scope: set[str] | None) -> dict:
	"""``rows_by_key`` narrowed to ``scope`` (unchanged when ``scope`` is None)."""
	if scope is None:
		return rows_by_key
	return {k: v for k, v in rows_by_key.items() if k in scope}
