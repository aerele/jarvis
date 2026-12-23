"""Routine suggestions on an agent: read them, dismiss them, or start one in chat.

Owner only. The suggestions are written by ``creation.routine_suggest``; nothing here creates a
routine. Every endpoint returns ``{"ok": True, "data": ...}`` or throws."""

import json

import frappe
from frappe import _
from frappe.utils import cint

from jarvis.agents import access
from jarvis.chat import user_agents
from jarvis.permissions import require_jarvis_user

DOCTYPE = user_agents.DOCTYPE


def _own(agent: str) -> dict:
	"""The agent's suggestion fields, for its owner only."""
	if not access.may_edit(agent, frappe.session.user):
		frappe.throw(_("This agent was not found, or it belongs to someone else."), frappe.PermissionError)
	return frappe.db.get_value(
		DOCTYPE, agent, ["suggested_routines", "routine_suggestion_state"], as_dict=True
	)


def _routines(row) -> list[dict]:
	try:
		items = json.loads(row.suggested_routines or "[]")
	except ValueError:
		return []
	return [i for i in items if isinstance(i, dict)] if isinstance(items, list) else []


def _set_state(agent: str, state: str) -> None:
	frappe.db.set_value(DOCTYPE, agent, "routine_suggestion_state", state, update_modified=False)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def get_routine_suggestions(agent: str) -> dict:
	"""``data``: ``{"state", "routines": [{title, when, steps, outcome, needs}]}``. No routines once dismissed."""
	user_agents.require_enabled()
	row = _own(agent)
	state = row.routine_suggestion_state or ""
	return {"ok": True, "data": {"state": state, "routines": [] if state == "dismissed" else _routines(row)}}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def dismiss_routine_suggestions(agent: str) -> dict:
	user_agents.require_enabled()
	_own(agent)
	_set_state(agent, "dismissed")
	return {"ok": True, "data": {"state": "dismissed", "routines": []}}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def start_routine_suggestion(agent: str, index: int | str = 0) -> dict:
	"""``data``: ``{"state": "started", "message"}``. The message is what the chat sends as the person."""
	user_agents.require_enabled()
	row = _own(agent)
	routines = [] if row.routine_suggestion_state == "dismissed" else _routines(row)
	i = cint(index)
	if not 0 <= i < len(routines):
		frappe.throw(_("This suggestion was not found."))
	_set_state(agent, "started")
	return {"ok": True, "data": {"state": "started", "message": start_message(routines[i])}}


def start_message(routine: dict) -> str:
	"""The person's own request, with the step-by-step way to build it."""
	steps = "; ".join(routine.get("steps") or [])
	needs = ", ".join(routine.get("needs") or [])
	when = routine.get("when") or ""
	return (
		f'Set up the routine "{routine.get("title", "")}" with me step by step. '
		f"{'When: ' + when + '. ' if when else ''}Steps: {steps}. "
		"First confirm these steps with me. "
		f"{'Then ask me to connect ' + needs + ' with a Connect card. ' if needs else ''}"
		"Then propose the routine with your routine tools: I check the steps on its steps page and "
		"save it there, switched off. Once it is saved, try it once (a dry run) on a sample I paste "
		"or upload, and offer to switch it on."
	)
