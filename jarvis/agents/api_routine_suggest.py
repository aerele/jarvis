"""Routine suggestions on an agent: read them, dismiss them, or start one in chat.

Owner only. The suggestions are written by ``creation.routine_suggest`` (which also builds the
starters shown when none are stored); nothing here creates a routine. Every endpoint returns ``{"ok": True, "data": ...}`` or throws."""

import json

import frappe
from frappe import _
from frappe.utils import cint

from jarvis.agents import access, routine_offer
from jarvis.agents.creation import routine_suggest
from jarvis.chat import user_agents
from jarvis.permissions import require_jarvis_user

DOCTYPE = user_agents.DOCTYPE
OWN_JOB_MESSAGE = (
	"I want you to do a job on your own for me. Ask me what the job is and when it should run, "
	"then set it up with me step by step."
)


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


def _offered(agent: str, row) -> list[dict]:
	"""What the person can pick from: the stored suggestions, else the starters. None once dismissed."""
	if row.routine_suggestion_state == "dismissed":
		return []
	return routine_suggest.only_apps(_routines(row)) or routine_suggest.starters(agent)


def _set_state(agent: str, state: str) -> None:
	frappe.db.set_value(DOCTYPE, agent, "routine_suggestion_state", state, update_modified=False)


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def get_routine_suggestions(agent: str) -> dict:
	"""``data``: ``{"state", "has_routine", "routines": [{title, when, steps, outcome, needs,
	starter?}]}``. No routines once dismissed."""
	user_agents.require_enabled()
	row = _own(agent)
	has_routine = frappe.db.exists("Jarvis Routine", {"agent": agent, "routine_owner": frappe.session.user})
	return {
		"ok": True,
		"data": {
			"state": row.routine_suggestion_state or "",
			"has_routine": bool(has_routine),
			"routines": _offered(agent, row),
		},
	}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def dismiss_routine_suggestions(agent: str) -> dict:
	user_agents.require_enabled()
	_own(agent)
	_set_state(agent, "dismissed")
	return {"ok": True, "data": {"state": "dismissed", "routines": []}}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def start_routine_suggestion(agent: str, index: int | str = 0, title: str | None = None) -> dict:
	"""``data``: ``{"state": "started", "message"}``. The message is what the chat sends as the person.
	``title`` is the routine the person saw: the stored suggestions can replace the starters while
	the card is open, so the place in the list alone could start another one."""
	user_agents.require_enabled()
	row = _own(agent)
	routines = _offered(agent, row)
	i = cint(index)
	if title and routines:
		seen = [r for r in (*routines, *routine_suggest.starters(agent)) if r.get("title") == title]
		routines, i = seen, 0
	if not 0 <= i < len(routines):
		frappe.throw(_("This suggestion was not found."))
	_set_state(agent, "started")
	return {"ok": True, "data": {"state": "started", "message": start_message(routines[i])}}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def describe_own_routine(agent: str) -> dict:
	"""The person wants to name the job. ``data``: ``{"state": "started", "message"}``."""
	user_agents.require_enabled()
	_own(agent)
	_set_state(agent, "started")
	return {"ok": True, "data": {"state": "started", "message": OWN_JOB_MESSAGE}}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def get_repeat_offer(agent: str) -> dict:
	"""The offer made after the person asked the same kind of thing 3 times (``routine_offer``).
	``data``: ``{"offer": bool}``."""
	user_agents.require_enabled()
	_own(agent)
	return {"ok": True, "data": {"offer": bool(routine_offer.pending(agent, frappe.session.user))}}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def start_repeat_offer(agent: str) -> dict:
	"""``data``: ``{"offer": False, "message"}``. The message is what the chat sends as the person."""
	user_agents.require_enabled()
	_own(agent)
	row = routine_offer.answer(agent, frappe.session.user, "started")
	return {"ok": True, "data": {"offer": False, "message": routine_offer.start_message(row)}}


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def decline_repeat_offer(agent: str) -> dict:
	"""Not now: this kind is never offered again for this agent and person."""
	user_agents.require_enabled()
	_own(agent)
	routine_offer.answer(agent, frappe.session.user, "declined")
	return {"ok": True, "data": {"offer": False}}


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
		"save it there, switched off. Once it is saved, use Try it once on a sample I paste "
		"or upload, and offer to switch it on."
	)
