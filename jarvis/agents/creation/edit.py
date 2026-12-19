"""Change the rules of an agent she already has (name, face, "It will never" list).

It reuses the setup row and the dialog's Name and rules step. The row only holds the typed
answers; ``apply`` writes them to the agent. Workflows are NOT edited here: they live on her work
parts, which her other agents share, so changing them for one agent would change them for all."""

import json

import frappe
from frappe import _

from jarvis.agents.creation import engine

AGENT = "Jarvis User Agent"
ALWAYS = "Never submit, pay, post or file without the person's approval."
HEADING = "## Never"


def own_agent(agent: str) -> dict:
	"""The session person's own agent row; the same words for missing and not yours."""
	row = frappe.db.get_value(AGENT, agent, ["name", "owner"], as_dict=True) if agent else None
	if not row or row.owner != frappe.session.user:
		frappe.throw(_("This agent was not found, or it belongs to someone else."), frappe.PermissionError)
	return row


def read_never(instructions: str) -> list[str]:
	"""The bullets under "## Never" of an agent's instructions, without the line every agent has."""
	out, inside = [], False
	for line in (instructions or "").splitlines():
		if line.strip().lower() == HEADING.lower():
			inside = True
		elif line.startswith("## "):
			inside = False
		elif inside and line.strip().startswith("- "):
			text = line.strip()[2:].strip()
			if text and text != ALWAYS:
				out.append(text)
	return out


def write_never(instructions: str, never: list[str]) -> str:
	"""The instructions with their Never section replaced (or added at the end)."""
	block = [HEADING, *[f"- {r}" for r in never], f"- {ALWAYS}"]
	lines, out, skipping, done = (instructions or "").splitlines(), [], False, False
	for line in lines:
		if line.strip().lower() == HEADING.lower():
			out += block
			skipping = done = True
		elif skipping and line.startswith("## "):
			skipping = False
			out += ["", line]
		elif not skipping:
			out.append(line)
	if not done:
		out += ["", *block] if out else block
	return "\n".join(out)


def start(agent: str) -> str:
	"""A fresh edit row for her agent, on the Name and rules step. An older open edit of it is closed."""
	own_agent(agent)
	user = frappe.session.user
	for row in frappe.get_all(  # system context: her own open setups, owner filtered
		engine.SETUP,
		filters={"owner_user": user, "status": ("in", engine.OPEN)},
		fields=["name", "answers_json"],
	):
		if engine._json(row.answers_json).get("edit_agent") == agent:
			frappe.db.set_value(engine.SETUP, row.name, "status", "abandoned")
	values = frappe.db.get_value(
		AGENT, agent, ["agent_name", "avatar_shape", "avatar_color", "instructions"], as_dict=True
	)
	doc = frappe.get_doc(
		{
			"doctype": engine.SETUP,
			"owner_user": user,
			"door": "page",
			"step": 5,
			"status": "open",
			"identity_json": json.dumps(
				{
					"agent_name": values.agent_name,
					"avatar_shape": values.avatar_shape or "",
					"avatar_color": values.avatar_color or "",
				}
			),
			"answers_json": json.dumps(
				{"edit_agent": agent, "never": read_never(values.instructions), "never_confirmed": True}
			),
		}
	)
	doc.flags.ignore_permissions = True  # the person's own row; ownership is the gate
	doc.insert()
	return doc.name


def _face_changed(identity: dict, row) -> bool:
	"""True only when the setup holds a shape or colour that differs from the stored one. A blank
	value means "not chosen", so an agent stored without a colour keeps it that way."""
	return any(
		identity.get(key) and identity[key] != (row.get(key) or "")
		for key in ("avatar_shape", "avatar_color")
	)


def preview(doc) -> dict | None:
	"""``{agent, agent_name, changes}`` for an edit row (what Save will change), else None."""
	answers = engine._json(doc.answers_json)
	agent = answers.get("edit_agent")
	if not agent or frappe.db.get_value(AGENT, agent, "owner") != doc.owner_user:
		return None
	row = frappe.db.get_value(
		AGENT, agent, ["agent_name", "avatar_shape", "avatar_color", "instructions"], as_dict=True
	)
	if not row:
		return None
	identity = engine._json(doc.identity_json)
	changes = []
	if identity.get("agent_name") and identity["agent_name"] != row.agent_name:
		changes.append(_("Name: {0} to {1}").format(row.agent_name, identity["agent_name"]))
	if _face_changed(identity, row):
		changes.append(_("New face"))
	old, new = read_never(row.instructions), answers.get("never") or []
	changes += [_("Will never: {0}").format(r) for r in new if r not in old]
	changes += [_("No longer on the never list: {0}").format(r) for r in old if r not in new]
	return {"agent": agent, "agent_name": row.agent_name, "changes": changes}


def apply(name: str) -> dict:
	"""Write the setup's name, face and never list to the agent, and close the row."""
	from jarvis.agents import agent_names

	doc = engine.load(name)
	answers = engine._json(doc.answers_json)
	agent_name = answers.get("edit_agent")
	if not agent_name:
		frappe.throw(_("This setup does not change an agent."))
	own_agent(agent_name)
	identity = engine._json(doc.identity_json)
	new_name = (identity.get("agent_name") or "").strip()
	if not new_name:
		frappe.throw(_("Give your agent a name."))
	never = answers.get("never") or []
	if not never or not answers.get("never_confirmed"):
		frappe.throw(_("Confirm what the agent must never do."))
	agent_names.require_free(new_name, doc.owner_user, agent_name)
	row = frappe.db.get_value(
		AGENT, agent_name, ["agent_name", "avatar_shape", "avatar_color", "instructions"], as_dict=True
	)
	shape = identity.get("avatar_shape") or row.avatar_shape
	color = identity.get("avatar_color") or row.avatar_color
	instructions = write_never(row.instructions, never)
	same = (new_name, shape or "", color or "", instructions) == (
		row.agent_name,
		row.avatar_shape or "",
		row.avatar_color or "",
		row.instructions or "",
	)
	if not same:
		# One save, which asks for ONE background push to the runtime (``request_sync`` enqueues
		# after the commit), so the request never waits for it. A save with nothing changed is skipped.
		agent = frappe.get_doc(AGENT, agent_name)  # changed and saved below
		agent.agent_name = new_name
		agent.avatar_shape = shape
		agent.avatar_color = color
		agent.instructions = instructions
		agent.save()
	frappe.db.set_value(
		engine.SETUP, name, "status", "abandoned"
	)  # closed; it made no agent and no practice reads it
	return {"saved": True, "agent": agent_name, "agent_name": new_name}
