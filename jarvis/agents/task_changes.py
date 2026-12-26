"""The changes an agent makes inside a routine's agent step, answered as ONE card.

While the agent works on its task, every change it asks for is parked as its own sealed
``Jarvis Pending Action`` in the task's chat (nothing runs). A normal chat holds one card at a
time; a task chat holds up to ``MAX_CHANGES`` (``room``), so the agent can finish its work. When
the agent's turn ended and the run comes back to the step, the open changes become one question of
the run (``ask_open``, through ``routine_ask``): one card on the Approval Board, in Jarvis and on
Telegram, with the same reminder, end time and "a newer run replaces it" as any other run card.

* While the run is under way a change of the group cannot be confirmed or discarded alone, from any
  route (``refusal``, read in ``pending_actions._execute._preflight`` and ``discard``): the owner
  answers the card.
* Approve: the run's job (``runner.resume``) runs each ticked change as the owner through the normal
  executor (sealed call, stale targets, fences, audit), and discards the ones left out. The agent gets
  no follow-up turn: its task is over (``silent``).
* Any other end of the run (reject, no answer, a newer run, stop, a failure) cancels what is still open
  (``close_open``), so an old change can never be confirmed later.

The result of each change is read from its Pending Action row, never from the run's status.
"""

from __future__ import annotations

import json

import frappe
from frappe import _
from frappe.utils import cint, now_datetime

from jarvis.agents import steps as S

PENDING = "Jarvis Pending Action"
TASK = "Jarvis Routine Agent Task"
CONV = "Jarvis Conversation"
RUN = "Jarvis Routine Run"
MAX_CHANGES = 20
# Cards that are never part of the group: a pay or sign-in card is answered while the agent works,
# a new routine is saved on its own page.
OWN_CARD = ("computer_act", "save_routine")
UNDER_WAY = ("queued", "running", "waiting_agent", "waiting_approval")
FLAG = "jarvis_task_changes_running"
MASKED = "******"

GO_ON = (
	"Kept for the owner, not made yet. The owner answers all changes of this task on one card after "
	"your reply. Go on with the task: make the next change if there is one, do not wait and do not send "
	"this one again."
)
FULL = (
	"This task already has {0} changes that wait for the owner. Add no more: end your work now and say "
	"in your reply what is left to do."
)
ONE_CARD = "This change is part of a routine run. Answer it on the run's card, with the other changes."
NOT_RUN = "This change was not made."


# --- while the agent works ---------------------------------------------------------------------


def room(conversation: str | None, tool: str | None = None) -> str | None:
	"""``"open"``: a change may be added beside the ones that wait in this chat; ``"full"``: the task has
	``MAX_CHANGES`` already; None: the normal rule (one card at a time) holds. Read from stored rows."""
	if not conversation or tool in OWN_CARD:
		return None
	if not cint(frappe.db.get_value(CONV, conversation, "routine_task")):
		return None
	task = frappe.db.get_value(TASK, {"conversation": conversation}, ["kind", "status"], as_dict=True)
	if not task or task.kind != "task" or task.status != "started":
		return None
	live = frappe.get_all(  # system context: the cards of one task chat, server-written
		PENDING,
		filters={"conversation": conversation, "kind": "chat", "status": ["in", ["Pending", "Executing"]]},
		fields=["status", "tool"],
	)
	if any(c.status == "Executing" or c.tool in OWN_CARD for c in live):
		return None
	return "full" if len(live) >= MAX_CHANGES else "open"


def noted(conversation: str | None, out: dict) -> dict:
	"""The tool result of a change kept in a task chat, with the line that tells the agent to go on."""
	data = out.get("data") if isinstance(out, dict) else None
	if isinstance(data, dict) and room(conversation):
		data["note"] = _(GO_ON)
	return out


# --- the question ------------------------------------------------------------------------------


def ask_open(ctx, task, name: str) -> None:
	"""The run is back at its agent step with the agent's answer: ask about the changes that are still
	open, once per step. Raises ``GateParked`` (through ``routine_ask.ask``) when there are any."""
	gates = ctx.state.get(S.TASK_GATE_KEY) or {}
	if str(ctx.step_no) in gates:
		return
	items = [item(row, ctx.step_no, i) for i, row in enumerate(_open_rows(task.conversation, ctx.run_user))]
	if not items:
		return
	from jarvis.agents import routine_ask

	gate = {
		"kind": "task",
		"run": ctx.run,
		"ask": True,
		"request": None,
		"digest": None,
		"agent": task.agent,
		"items": items,
		"will": [_("{0} wants to make these changes. Nothing is changed yet.").format(name)],
		"skipped": [],
	}
	ctx.state.setdefault(S.TASK_GATE_KEY, {})[str(ctx.step_no)] = gate
	routine_ask.ask(ctx, gate, 0)


def _open_rows(conversation: str, person: str) -> list:
	from jarvis.chat.pending_actions._store import get_row

	names = frappe.get_all(  # system context: the run person's own cards in the task's chat
		PENDING,
		filters={
			"conversation": conversation,
			"kind": "chat",
			"status": "Pending",
			"owner_user": person,
			"tool": ["not in", OWN_CARD],
		},
		pluck="name",
		order_by="creation asc, name asc",
	)
	return [row for row in (get_row(n) for n in names) if row]


def item(row, step_no: int, index: int) -> dict:
	"""One change as the card shows it, from the sealed call itself. ``partial``: something is not
	shown word for word, so it is never approved outside Jarvis."""
	from jarvis.chat.pending_actions import _seal

	try:
		args = _seal.unseal_call(row).get("args") or {}
	except _seal.SealError:
		args = None  # the executor refuses it as tampered; the card says what little is known
	shown, partial, where = _shown(row, args)
	return {
		"step": step_no,
		"i": index,
		"card": row.name,
		"tool": row.tool,
		"args": {"doctype": (args or {}).get("doctype")},
		"where": where,
		"partial": partial,
		"why": _why(args),
		"shown": shown,
	}


def _why(args: dict | None) -> str:
	"""The agent's own reason for an app change (``call_connector`` ``why``): plain words, one line."""
	why = (args or {}).get("why")
	return S.plain(why) if isinstance(why, str) else ""


def _shown(row, args: dict | None) -> tuple[dict, bool, dict]:
	card = frappe.parse_json(row.card) if isinstance(row.card, str) else (row.card or {})
	title = (card.get("title") if isinstance(card, dict) else "") or row.summary or row.tool
	if args is None:
		return {"change": title}, True, {}
	if row.tool == "call_connector":
		inner = args.get("args") if isinstance(args.get("args"), dict) else {}
		values, partial = _masked(inner)
		where = {"app": card.get("connector_label") or args.get("connector") or ""}
		if inner.get("owner") and inner.get("repo"):
			where["target"] = f"{inner['owner']}/{inner['repo']}"
		return {"change": title, **values}, partial, where
	if row.tool in ("create_doc", "update_doc") and not _is_bulk(args):
		values = args.get("values") if row.tool == "create_doc" else args.get("changes")
		if isinstance(values, dict):
			what = _("Create {0}") if row.tool == "create_doc" else _("Change {0} {1}")
			return (
				{"change": what.format(args.get("doctype"), args.get("name")), **values},
				False,
				{"app": "ERPNext", "target": args.get("doctype") or ""},
			)
	return {"change": title, **args}, False, {}


def _is_bulk(args: dict) -> bool:
	from jarvis import api

	return api._is_bulk_call(args)


def _masked(values: dict) -> tuple[dict, bool]:
	from jarvis.connectors import broker

	out = {k: (MASKED if broker.is_secret_key(k) else v) for k, v in values.items()}
	return out, any(broker.is_secret_key(k) for k in values)


# --- the answer --------------------------------------------------------------------------------


def gate_of(state: dict, request: str | None) -> dict | None:
	"""The agent step's question that ``request`` asked, else None."""
	for gate in (state.get(S.TASK_GATE_KEY) or {}).values():
		if request and isinstance(gate, dict) and gate.get("request") == request:
			return gate
	return None


def apply(run: str, gate: dict, approver: str) -> str:
	"""Run the ticked changes of an approved question as ``approver``, one by one, and discard the ones
	left out. Commits per change (the executor does). Returns one plain line for the run's result."""
	from jarvis.chat.pending_actions import execute, settle_batch

	left = set(gate.get("left_out") or [])
	batch = frappe.generate_hash(length=12)
	before_user, before_flag = frappe.session.user, frappe.flags.get(FLAG)
	# The executor reads who approved from the session: the person of the stored answer.
	frappe.set_user(approver)
	try:
		for k, entry in enumerate(gate["items"]):
			if k in left:
				continue
			frappe.db.set_value(RUN, run, "heartbeat_at", now_datetime())
			# Only this very change may run: the guard of ``refusal`` stays on for every other one.
			frappe.flags[FLAG] = entry["card"]
			try:
				execute(entry["card"], defer_continuation=True, batch_id=batch)
			except Exception:
				frappe.db.rollback()
				frappe.log_error(title="Routine agent change failed")
		settle_batch(batch)
	finally:
		frappe.flags[FLAG] = before_flag
		frappe.set_user(before_user)
	close_open([gate], discarded=True)
	gate["results"] = results(gate)
	return line(gate)


def results(gate: dict) -> list[dict]:
	"""``[{state, reason, doctype, name}]`` per change, from the stored rows: ``made``, ``failed``,
	``left_out`` or ``waiting``. The stored copy stands once the rows are purged."""
	if gate.get("results"):
		return gate["results"]
	items = gate.get("items") or []
	rows = {
		r.name: r
		for r in frappe.get_all(  # system context: the cards of one run, shown to its own person
			PENDING,
			filters={"name": ["in", [e["card"] for e in items] or [""]]},
			fields=["name", "status", "reason", "result_doctype", "result_name"],
		)
	}
	left = set(gate.get("left_out") or [])
	out = []
	for k, entry in enumerate(items):
		row = rows.get(entry["card"])
		if k in left:
			out.append({"state": "left_out"})
		elif row and row.status == "Executed":
			out.append({"state": "made", "doctype": row.result_doctype, "name": row.result_name})
		elif row and row.status in ("Pending", "Executing"):
			out.append({"state": "waiting"})
		else:
			out.append({"state": "failed", "reason": S.plain((row and row.reason) or _(NOT_RUN))})
	return out


def landed(gate: dict) -> tuple[int, int]:
	"""``(changes made, changes approved)``: one left out by the owner is in neither."""
	states = [r["state"] for r in results(gate) if r["state"] != "left_out"]
	return states.count("made"), len(states)


def line(gate: dict) -> str:
	done, planned = landed(gate)
	if done == planned:
		return (
			_("You approved 1 change and it was made.")
			if done == 1
			else _("You approved {0} changes and all were made.").format(done)
		)
	return _("{0} of the {1} changes you approved were made.").format(done, planned)


# --- guards and clean-up -----------------------------------------------------------------------


def refusal(row) -> str | None:
	"""The plain sentence when this card belongs to a routine run that is under way: it is answered with
	the run's other changes only."""
	if not row or row.get("kind") != "chat" or row.get("tool") in OWN_CARD or not row.get("conversation"):
		return None
	if frappe.flags.get(FLAG) and frappe.flags.get(FLAG) == row.get("name"):
		return None
	task = frappe.db.get_value(TASK, {"conversation": row.conversation, "kind": "task"}, "run")
	if not task or frappe.db.get_value(RUN, task, "status") not in UNDER_WAY:
		return None
	return _(ONE_CARD)


def without_grouped(rows: list) -> list:
	"""``rows`` (``conversation``, ``tool``) without the changes that are answered on a run's card."""
	chats = {r.conversation for r in rows if r.conversation}
	if not chats:
		return rows
	task, run = frappe.qb.DocType(TASK), frappe.qb.DocType(RUN)
	busy = set(  # system context: which of the caller's own chats belong to a run under way
		frappe.qb.from_(task)
		.join(run)
		.on(run.name == task.run)
		.select(task.conversation)
		.where(task.conversation.isin(list(chats)) & (task.kind == "task") & run.status.isin(UNDER_WAY))
		.run(pluck=True)
	)
	return [r for r in rows if r.conversation not in busy or r.tool in OWN_CARD]


def silent(conversation: str | None, names: list[str]) -> bool:
	"""These settled cards were part of a run's question: the agent gets no follow-up turn or note, its
	task is over and its session is gone."""
	if not conversation or not names:
		return False
	run = frappe.db.get_value(TASK, {"conversation": conversation, "kind": "task"}, "run")
	if not run:
		return False
	grouped = {e.get("card") for gate in _gates(run) for e in gate.get("items") or []}
	return bool(grouped) and set(names) <= grouped


def _gates(run: str) -> list[dict]:
	raw = frappe.db.get_value(RUN, run, "state_json")
	try:
		state = json.loads(raw) if isinstance(raw, str) else (raw or {})
	except ValueError:
		return []
	return [g for g in (state.get(S.TASK_GATE_KEY) or {}).values() if isinstance(g, dict)]


def close_run(run: str) -> None:
	"""The run ended: every change of its questions that is still open is cancelled. Inside the caller's
	transaction."""
	close_open(_gates(run))


def close_open(gates: list[dict], *, discarded: bool = False) -> None:
	from jarvis.chat.pending_actions import _transition
	from jarvis.chat.pending_actions._store import CANCELLED, DISCARDED
	from jarvis.chat.pending_actions._store import PENDING as WAITS

	names = [e["card"] for gate in gates for e in gate.get("items") or [] if e.get("card")]
	if not names:
		return
	still = frappe.get_all(  # system context: the cards of this run
		PENDING, filters={"name": ["in", names], "status": "Pending"}, pluck="name"
	)
	to, reason = (DISCARDED, "discarded") if discarded else (CANCELLED, "cancelled")
	closed = [n for n in still if _transition(n, [WAITS], to, reason_code=reason) == "ok"]
	if closed:
		# The chips of the chat are written after the caller's commit; the reconciler repeats a lost job.
		frappe.enqueue(
			"jarvis.agents.task_changes.settle_closed", queue="short", enqueue_after_commit=True, names=closed
		)


def settle_closed(names: list[str]) -> None:
	from jarvis.chat.pending_actions import settle

	for name in names:
		settle(name)
