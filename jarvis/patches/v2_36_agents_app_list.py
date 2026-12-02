"""Each agent gets its own app list (Amendments 34, M-098); the list replaces ``apps_enabled``.

So that an agent which used apps keeps working, every agent that is not Custom and had the
old switch on gets the apps its OWNER has connected now (ready: a passing test, an allowed
action, the owner's own sign-in for a sign-in app), in one row per connector key. A new
agent made after this has no app. A Custom agent keeps its own picks and gets no list.

``apps_enabled`` then follows the list (the controller keeps it so on every save): off for
every agent left without an app. A level agent that loses its app tools that way is marked
Pending and one push is queued, so the runtime drops the two app tools too.

Safe to run again: an agent that already has a list, or whose switch is already off, is
not touched. No ``doc.save()`` (the save path refuses a write that is not the owner's and
pushes the runtime), and no commit: the migrate commits.
"""

import frappe

from jarvis._session import impersonate

AGENT = "Jarvis User Agent"
CHILD = "Jarvis User Agent App"
LEVELS = ("Read only", "Can make changes")


def execute():
	if not frappe.get_meta(AGENT).has_field("apps") or not frappe.db.table_exists(CHILD):
		return
	agent, child = frappe.qb.DocType(AGENT), frappe.qb.DocType(CHILD)
	listed = (
		frappe.qb.from_(child)
		.select(child.parent)
		.where((child.parenttype == AGENT) & (child.parentfield == "apps"))
	)
	rows = (
		frappe.qb.from_(agent)
		.select(agent.name, agent.owner, agent.enabled)
		.where((agent.apps_enabled == 1) & agent.ability_level.isin(list(LEVELS)))
		.where(agent.name.notin(listed))
		.orderby(agent.creation)
		.run(as_dict=True)
	)
	lost = []
	for owner, names in _by_owner(rows).items():
		keys = _owner_app_keys(owner)
		for row in names:
			for idx, key in enumerate(keys, start=1):
				_add(row.name, owner, key, idx)
			if not keys and row.enabled:
				lost.append(row.name)
	# Every agent without a list now (Custom ones included) has the switch off.
	(
		frappe.qb.update(agent)
		.set(agent.apps_enabled, 0)
		.where((agent.apps_enabled == 1) & agent.name.notin(listed))
	).run()
	if lost:
		(frappe.qb.update(agent).set(agent.sync_status, "Pending").where(agent.name.isin(lost))).run()
		from jarvis.chat import user_agent_sync

		user_agent_sync.request_sync()


def _by_owner(rows) -> dict:
	out: dict = {}
	for row in rows:
		out.setdefault(row.owner, []).append(row)
	return out


def _owner_app_keys(owner: str) -> list[str]:
	"""The connector keys ``owner`` has ready now, read as ``owner`` (their own Personal rows
	and the Shared ones they can see). A person who cannot read connectors has none."""
	from jarvis.agents import agent_apps

	try:
		with impersonate(owner):
			return [app["key"] for app in agent_apps.connected_apps()][: agent_apps.MAX_APPS]
	except frappe.PermissionError:
		return []


def _add(parent: str, owner: str, key: str, idx: int) -> None:
	frappe.get_doc(
		{
			"doctype": CHILD,
			"parent": parent,
			"parenttype": AGENT,
			"parentfield": "apps",
			"idx": idx,
			"app_key": key,
			"added_by": owner,
		}
	).db_insert()
