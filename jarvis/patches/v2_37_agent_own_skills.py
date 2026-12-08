"""An agent now owns its skills (the child table ``own_skills``); the old ``skills_json``
list of Jarvis skill names is no longer used.

Each agent that has old names and no rows yet gets one row per name: a COPY of the
Jarvis skill's text as it is now (name, one-line description, instructions), read as the
agent's OWNER. A name the owner cannot read now (gone, off, held, no access) is skipped
and logged. ``skills_json`` is left as it is: nothing is deleted.

An agent that got rows is marked Pending and one push is queued, so the runtime gets the
skill files. Safe to run again: an agent that already has rows is not touched. No
``doc.save()`` (the save path pushes and checks the owner) and no commit: the migrate commits.
"""

import frappe

from jarvis._session import impersonate
from jarvis.agents import card, contract, own_skills

AGENT = "Jarvis User Agent"
CHILD = "Jarvis User Agent Skill"


def execute():
	if not frappe.get_meta(AGENT).has_field("own_skills") or not frappe.db.table_exists(CHILD):
		return
	agent, child = frappe.qb.DocType(AGENT), frappe.qb.DocType(CHILD)
	has_rows = (
		frappe.qb.from_(child)
		.select(child.parent)
		.where((child.parenttype == AGENT) & (child.parentfield == own_skills.FIELD))
	)
	rows = (
		frappe.qb.from_(agent)
		.select(agent.name, agent.owner, agent.skills_json)
		.where(agent.skills_json.isnotnull() & (agent.skills_json != "") & (agent.skills_json != "[]"))
		.where(agent.name.notin(has_rows))
		.orderby(agent.creation)
		.run(as_dict=True)
	)
	moved = []
	for row in rows:
		copies = _copies(row)
		for idx, copy in enumerate(copies, start=1):
			_add(row.name, idx, copy)
		if copies:
			moved.append(row.name)
	if moved:
		(frappe.qb.update(agent).set(agent.sync_status, "Pending").where(agent.name.isin(moved))).run()
		from jarvis.chat import user_agent_sync

		user_agent_sync.request_sync()


def _copies(row) -> list[dict]:
	"""The checked copies for one agent, read as its owner; skipped names are logged."""
	names = card.skill_list(row.skills_json)[: contract.MAX_OWN_SKILLS]
	out: list[dict] = []
	total = 0
	for name in dict.fromkeys(names):
		try:
			with impersonate(row.owner):
				copy = own_skills.clean_row(own_skills.copy_of(name=name))
		except (frappe.ValidationError, frappe.PermissionError) as exc:
			frappe.logger("jarvis.agents").warning(
				"own skills patch: skipped %s on agent %s (owner %s): %s", name, row.name, row.owner, exc
			)
			continue
		if total + len(copy["body"]) > contract.MAX_OWN_SKILLS_BODY_TOTAL:
			frappe.logger("jarvis.agents").warning(
				"own skills patch: skipped %s on agent %s: its skills would be too long", name, row.name
			)
			continue
		total += len(copy["body"])
		out.append(copy)
	return out


def _add(parent: str, idx: int, copy: dict) -> None:
	frappe.get_doc(
		{
			"doctype": CHILD,
			"parent": parent,
			"parenttype": AGENT,
			"parentfield": own_skills.FIELD,
			"idx": idx,
			**copy,
		}
	).db_insert()
