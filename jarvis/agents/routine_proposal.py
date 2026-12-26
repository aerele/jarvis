"""A new routine from chat is only proposed (owner, 2026-12-23).

``save_routine`` for a NEW routine parks its card as before: a ``Jarvis Pending Action`` with the
call ``builder.precheck`` checked, sealed. That row is the proposal; its name is the proposal id.
The card has no Confirm: its Review steps button opens the routine page filled from the sealed
call (``/agents/<agent>/routines/new?proposal=<id>``). The person changes what they want and
presses Save. ``save`` then makes the routine, switched off, and marks the row Executed, in one
transaction. Every other confirm route refuses the row (``refusal``), so it stays waiting.

The agent and how the routine starts come only from the seal; the title, the steps and "ask first"
come from the page and are judged again here, as the page's own save judges them. A used proposal
answers with the routine it made, so a second Save never makes a second routine."""

from __future__ import annotations

import json
from functools import partial

import frappe
from frappe import _
from frappe.utils import cint

from jarvis.agents import access, api_routine_editor, api_routines, routine_forms, routine_store

ROUTINE = "Jarvis Routine"
TOOL = "save_routine"
# The card's ``action`` of a new routine (``builder._routine_card``).
PROPOSE = "propose"
NOT_OPEN = "This proposal is not open any more. Ask the agent to propose the routine again."
CLOSED = {
	"Discarded": "This proposal was discarded. Ask the agent to propose the routine again.",
	"Superseded": "A newer proposal replaced this one. Open it from the chat.",
}
BUSY = "This proposal is being saved right now. Try again in a moment."
# Every confirm route but the page (a typed yes, the Approval Board, Telegram, Approve & run).
USE_PAGE = "This routine is not saved yet. Press Review steps on its card, check the steps and save it there."
TAKEN = "You already have a routine called {0} on this agent. Give this one another name."
# What the agent reads when its new routine was parked (``jarvis.api`` adds it to the result).
MODEL_NOTE = (
	"Nothing is saved yet. The person sees a card with a Review steps button: it opens the steps "
	"page with this routine filled in. They check or change the steps and press Save there; only "
	"then is it saved, switched off. Do not say it is saved. Tell them to press Review steps."
)
# A new routine is not made from Telegram: the steps page is in Jarvis.
TELEGRAM = (
	"A new routine is checked and saved on its steps page in Jarvis, not here. Tell the person to "
	"ask for it in the agent's chat in Jarvis."
)
SAVED_NOTE = "the user saved the routine {title} on its steps page, switched off (id {name})"


def is_new(tool: str, call) -> bool:
	"""A ``save_routine`` call that makes a new routine: no routine named, no action."""
	if tool != TOOL or not isinstance(call, dict):
		return False
	return call.get("action") in (None, "", "check", "save") and not call.get("routine")


def is_proposal(row) -> bool:
	"""A parked ``save_routine`` row whose stored card is a new routine's proposal."""
	if not row or row.get("tool") != TOOL:
		return False
	card = row.get("card")
	try:
		card = json.loads(card) if isinstance(card, str) else card
	except ValueError:
		return False
	return isinstance(card, dict) and card.get("kind") == "routine" and card.get("action") == PROPOSE


def page_route(agent: str, routine: str) -> str:
	from urllib.parse import quote

	return f"/agents/{quote(agent or '', safe='')}/routines/{quote(routine or '', safe='')}"


# --------------------------------------------------------------------------- #
# reads
# --------------------------------------------------------------------------- #
def view(proposal: str) -> dict:
	"""``{editor, lists, start, saved_as}``: the shapes of ``get_routine_editor``,
	``get_step_lists`` and ``get_routine_start`` for a routine not made yet. ``saved_as``: the
	routine a used proposal made ("" while it is open); the other keys are then None."""
	user = frappe.session.user
	row = _mine(proposal, user)
	if row.status == "Executed":
		return {"editor": None, "lists": None, "start": None, "saved_as": _made(row, user)}
	call = _open(row, user)
	stand_in, steps = _stand_in(call, user)
	routine = api_routines._routine_dto(stand_in, steps, None, user)
	routine["practice"] = None
	return {
		"editor": {"routine": routine, "seen": "", "busy": 0, "proposal": row.name},
		# The page's own lists, from the same function (``get_step_lists``).
		"lists": routine_forms.lists_for(call["agent"], user),
		"start": api_routines._start_dto(stand_in),
		"saved_as": "",
	}


def record_fields(proposal: str, doctype: str) -> dict:
	"""``get_record_fields`` for a step of an open proposal of the caller."""
	check_open(proposal)
	return routine_forms.record_fields(doctype, frappe.session.user)


def check_open(proposal: str) -> None:
	"""Refuses a proposal that is not open or not the caller's."""
	user = frappe.session.user
	_open(_mine(proposal, user), user)


# --------------------------------------------------------------------------- #
# Save
# --------------------------------------------------------------------------- #
def save(proposal: str, title, steps, ask_first, ask_on_telegram=None) -> dict:
	"""Make the routine of ``proposal`` from the page's title, steps and ``ask_first``, switched
	off, and mark the proposal used, in one transaction. ``{saved: 0, problems}`` when the engine
	refuses a step (nothing written, the proposal stays open); a used proposal answers with the
	routine it made. The answer is the page's EditorDTO plus ``saved``, ``problems``, ``start``."""
	from jarvis.agents import builder, triggers
	from jarvis.chat import txn
	from jarvis.chat.pending_actions import _seal, _store

	user = frappe.session.user
	values = {
		"title": api_routine_editor._title(title),
		"steps": api_routine_editor._rows(steps),
		"ask_first": int(api_routines._truthy(ask_first)),
	}
	if ask_on_telegram is not None:
		values["ask_on_telegram"] = int(api_routines._truthy(ask_on_telegram))
	row = _mine(proposal, user)  # owner first, with no lock
	# The lock order of every card: its conversation, then the row.
	with txn.current_reads():
		_store.lock_conversation(row.conversation)
		row = _store.get_row(row.name, lock="update")
	row = _checked(row, user)
	if row.status == "Executed":
		return _answer(_made(row, user))
	call = _open(row, user)
	agent = call["agent"]
	_refuse_paused(agent)
	if problems := api_routine_editor.problems_of(values["steps"], agent, user):
		return {"saved": 0, "problems": problems}
	# system context: the filter on agent and routine_owner is the row rule
	if frappe.db.exists(ROUTINE, {"agent": agent, "routine_owner": user, "title": values["title"]}):
		frappe.throw(_(TAKEN).format(values["title"]))
	values = {"agent": agent, **values, **builder._trigger_values(call.get("trigger") or {})}
	builder._check_app_start_for(values, agent, user)
	if values["trigger_type"] == "document_event":
		triggers.validate_condition(values["event_doctype"], values.get("event_condition"), user)
	name = routine_store.save_routine(values, owner=user)
	ran = {
		"agent": agent,
		"title": values["title"],
		"steps": [
			{"step": r["step"], "label": r["label"], "out": r["out"], "params": json.loads(r["params_json"])}
			for r in values["steps"]
		],
		"trigger": call.get("trigger") or {},
		"ask_first": bool(values["ask_first"]),
	}
	result = {
		"ok": True,
		"data": {
			"doctype": ROUTINE,
			"name": name,
			"routine": name,
			"agent": agent,
			"title": values["title"],
			"enabled": 0,
			"updated": False,
			"from_page": True,
			"spa_route": page_route(agent, name),
		},
	}
	settlement = _seal.seal_settlement(row.name, {"result": result, "outcome": "confirmed", "args": ran})
	done = _store._terminal_update(
		row.name,
		[_store.PENDING],
		_store.EXECUTED,
		decided_by=user,
		result_doctype=ROUTINE,
		result_name=name,
		edited=1,
		sealed_settlement=settlement,
	)
	if not done:
		frappe.throw(_(NOT_OPEN), frappe.PermissionError)  # rolls the routine back with it
	# The card turns into its receipt once this request has committed (settling commits itself).
	frappe.db.after_commit.add(partial(_settle, row.name))
	return _answer(name)


def saved_note(item: dict) -> str | None:
	"""The agent's note for a routine saved on its page (``actions_api.on_chat_settled``): no
	turn is started for it. None for any other settled card."""
	result = item.get("result") if isinstance(item.get("result"), dict) else {}
	data = result.get("data") if isinstance(result.get("data"), dict) else {}
	if item.get("tool") != TOOL or item.get("status") != "Executed" or data.get("from_page") is not True:
		return None
	from jarvis.chat.turn_handler import _safe_label_name

	title = _safe_label_name(str(data.get("title") or ""))
	for ch in ";[]":
		title = title.replace(ch, " ")
	return SAVED_NOTE.format(title=" ".join(title.split()), name=data.get("name") or "")


def refusal(row) -> str | None:
	"""``USE_PAGE`` for a proposal row reached by a confirm route, else None."""
	return _(USE_PAGE) if is_proposal(row) else None


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def _mine(proposal, user: str):
	from jarvis.chat.pending_actions import _store

	if not isinstance(proposal, str) or not proposal.strip():
		frappe.throw(_(NOT_OPEN), frappe.PermissionError)
	return _checked(_store.get_row(proposal.strip()), user)


def _checked(row, user: str):
	"""The row when it is the caller's own new-routine proposal in a chat; a refusal in plain
	words when it is closed. Every miss of another person reads the same, and a shared chat's
	card is never one (as ``pending_actions.authorize``)."""
	from jarvis.chat.collaboration import is_collaborative

	if not (
		row
		and row.kind == "chat"
		and row.owner_user == user
		and row.exec_user == user
		and is_proposal(row)
		and not is_collaborative(row.conversation)
	):
		frappe.throw(_(NOT_OPEN), frappe.PermissionError)
	if row.status == "Executing":
		frappe.throw(_(BUSY))
	if row.status not in ("Pending", "Executed"):
		frappe.throw(_(CLOSED.get(row.status, NOT_OPEN)))
	return row


def _open(row, user: str) -> dict:
	"""The sealed call of an open proposal, when the caller may still use its agent."""
	from jarvis.chat.agent_closure import confirmation_is_current
	from jarvis.chat.pending_actions import _seal

	if row.status != "Pending" or not confirmation_is_current(row):
		frappe.throw(_(NOT_OPEN))
	try:
		call = _seal.unseal_call(row).get("args") or {}
	except _seal.SealError:
		frappe.throw(_(NOT_OPEN))
	agent = call.get("agent")
	if not isinstance(agent, str) or not access.may_use(agent, user):
		frappe.throw(_(api_routines.LOST_AGENT), frappe.PermissionError)
	return call


def _made(row, user: str) -> str:
	"""The routine a used proposal made, while it is still the caller's."""
	name = row.result_name if row.result_doctype == ROUTINE else None
	# system context: the owner check is right here
	if not name or frappe.db.get_value(ROUTINE, name, "routine_owner") != user:
		frappe.throw(_(NOT_OPEN))
	return name


def _refuse_paused(agent: str) -> None:
	from jarvis.chat.pending_actions._execute import agent_paused_refusal

	if refused := agent_paused_refusal(agent):
		frappe.throw(refused["error"]["message"])


def _stand_in(call: dict, user: str) -> tuple[frappe._dict, list[dict]]:
	"""A routine row and its step rows as the sealed call would save them, never saved: what the
	page's DTO builders read."""
	from jarvis.agents import builder

	row = frappe._dict(
		name="",
		agent=call["agent"],
		routine_owner=user,
		title=call.get("title") or "",
		enabled=0,
		version=0,
		ask_first=cint(call.get("ask_first")),
		ask_on_telegram=1,
		apps_by_itself=0,
		needs_fix="",
		next_run_at=None,
		webhook_id=None,
		webhook_secret_hash=None,
		**builder._trigger_values(call.get("trigger") or {}),
	)
	steps = [
		{
			"step_no": n,
			"step": s.get("step") or "",
			"params_json": json.dumps(s.get("params") or {}, sort_keys=True),
			"out": s.get("out") or "",
			"label": s.get("label") or "",
		}
		for n, s in enumerate(call.get("steps") or [], start=1)
		if isinstance(s, dict)
	]
	return row, steps


def _answer(name: str) -> dict:
	start = api_routines._start_dto(api_routines._own_start_row(name, frappe.session.user))
	return {**api_routine_editor._editor(name), "saved": 1, "problems": [], "start": start}


def _settle(name: str) -> None:
	from jarvis.chat.pending_actions import settle

	settle(name)
