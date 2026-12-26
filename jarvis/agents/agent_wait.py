"""A routine run that waits for an agent turn (``agent.task`` and ``agent.ask``).

The step hands ONE job to one of the owner's agents. The run does not hold a worker while the
agent works: it saves its place, enters ``waiting_agent`` and frees its slot. The agent's turn is an
ordinary chat turn in a chat of its own (opened for this step, hidden from the sidebar); when that
turn settles, ``chat.finalize`` calls ``turn_ended`` here, which records the answer ONCE and sets
the run going again at the same step. The step then finds the answer and goes on.

One row per task (``Jarvis Routine Agent Task``) holds everything: the turn, the chat, whether the
computer is allowed, what the run waits for, the deadline and the answer.

* Never twice. The row's ``unique_key`` is the run lineage and the step number (a retry is a new run
  of the same lineage, ``S.ORIGIN_KEY``). The row is committed BEFORE the turn starts, and the turn
  has a fixed id, so a retry or a second job never starts the task again. A retry of a step whose
  turn is still working waits for that same turn; one whose turn failed fails the same way.
* The answer is recorded once. ``deliver`` and ``fail`` take the row lock and do nothing unless the
  row is still ``started``; ``settle`` takes the run lock and does nothing unless the run is
  ``waiting_agent``. Finalize and the one-minute ``tick`` may both call them.
* Time. The agent has ``TURN_MINUTES`` (``COMPUTER_TURN_MINUTES`` when the computer is allowed, the
  same time a pay or sign-in card waits). A pay or sign-in card parked in the turn is a wait for the
  owner: the deadline moves to the card's own time, the run shows "Waiting for your approval", and
  the owner's answer sets the clock for the rest of the turn. At the deadline the step fails in
  plain words, the waiting card is cancelled (a late Pay clicks nothing) and the box is closed.
* What the agent turn may do. It is a chat turn like any other: every change it makes goes to a card
  for the owner (no auto mode, no armed macro, no skill run), unless the agent's own rules say it may.
  Nothing here approves, applies or confirms a change. The changes that are still open when the turn
  ends become one question of the run (``task_changes``); a card that is answered on its own page (a
  new routine) stays in the chat, and the run says so.
* ``kind="ask"`` (``agent.ask``): the turn is a teamwork ask (``teamwork.open_ask``): a ``Jarvis Agent
  Ask`` row (asker: this run) and a one-turn answering chat, read only by the chat's marker, so every
  rule of an agent asking an agent holds (one hop, read tools, closed and dropped once answered). The
  answer is the Ask row's, recorded by ``teamwork.settled`` BEFORE ``turn_ended`` runs (finalize's
  order); the deadline is ``teamwork.EXPIRE_MINUTES``, the time after which ``teamwork.sweep`` fails
  the ask anyway. No card, no computer.
* No agent state of the schedule is touched: ``last_run_*`` of the agent row belong to its scheduled
  runs, never to a task.
"""

from __future__ import annotations

import hashlib
import json

import frappe
from frappe import _
from frappe.utils import add_to_date, cint, get_datetime, now_datetime

from jarvis.agents import steps as S
from jarvis.chat import user_agents

DOCTYPE = "Jarvis Routine Agent Task"
ASK_DOC = "Jarvis Agent Ask"
RUN = "Jarvis Routine Run"
RUN_STEP = "Jarvis Routine Run Step"
PENDING = "Jarvis Pending Action"
MSG = "Jarvis Chat Message"
TURN = "Jarvis Chat Turn"

TURN_MINUTES = 10
COMPUTER_TURN_MINUTES = 30
CARD_MINUTES = 30  # a pay or sign-in card of a routine chat waits this long (``computer``)
MAX_REPLY_CHARS = 20_000
FIELDS = [
	"name",
	"unique_key",
	"run",
	"step_no",
	"kind",
	"agent",
	"status",
	"conversation",
	"turn_id",
	"allow_computer",
	"wait_note",
	"wait_host",
	"deadline",
	"result_json",
	"error",
]

NO_ANSWER = "{0} did not answer in {1} minutes, so this step stopped."
TURN_FAILED = "{0} could not finish the task, so this step stopped."
ASK_FAILED = "{0} could not answer the question, so this step stopped."
NOT_STARTED = "{0} could not be reached just now, so this step stopped. Run it again in a few minutes."
UNKNOWN = (
	"{0} may already have been given this task, and a task is never given twice. Open the agent's "
	"chat to see how far it got, then start the routine again."
)
GIVEN = "{0} was already given this task and it did not finish. A task is never given twice. Start the routine again."
CANCELLED = "You stopped this run, so the task for {0} was cancelled."
STOPPED_PAY = "Stopped at checkout, nothing was paid."
STOPPED_LOGIN = "Stopped at the sign-in, nothing was typed."
STOPPED_CHANGE = "Nobody answered the card in time, so nothing was changed."
WAITING_APPROVAL = "Waiting for your approval"
CHANGES_WAIT = "{0} left {1} for your approval in its chat ({2}). Nothing was changed yet."
COMPUTER_BUSY = "{0} is already using its computer for another run that waits for you. Answer that first, then run this again."
NOT_FOUND = "{0} has no task for this step."


def now_plus(minutes: int):
	return add_to_date(now_datetime(), minutes=minutes)


def turn_minutes(allow_computer, kind: str | None = None) -> int:
	"""How long the agent has: a question, ``teamwork.EXPIRE_MINUTES`` (then the ask is failed
	anyway); a task, ``TURN_MINUTES`` (``COMPUTER_TURN_MINUTES`` with the computer)."""
	if kind == "ask":
		from jarvis.agents import teamwork

		return teamwork.EXPIRE_MINUTES
	return COMPUTER_TURN_MINUTES if cint(allow_computer) else TURN_MINUTES


def key_of(state: dict, run: str, step_no: int) -> str:
	"""The never-twice key: the run lineage (a retry keeps it) and the step."""
	return f"{state.get(S.ORIGIN_KEY) or run}:{step_no}"


def turn_id_of(key: str) -> str:
	"""A fixed turn id (12 hex characters, the shape of a random one): a second dispatch of the same
	task meets this row and is told ``duplicate`` (``admission.accept_or_queue``)."""
	return hashlib.sha1(f"agent-task:{key}".encode()).hexdigest()[:12]


def agent_name(agent: str | None) -> str:
	return frappe.db.get_value(user_agents.DOCTYPE, agent, "agent_name") or _("The agent")


# --------------------------------------------------------------------------- #
# the step starts the turn and parks the run
# --------------------------------------------------------------------------- #
def run_or_wait(ctx, *, kind: str, agent, prompt: str, allow_computer: bool, question: str = "") -> dict:
	"""The one entry of a step that waits for an agent turn. Returns the stored answer when the turn
	already answered (the step ran again after the wake-up), else starts the turn and raises
	``S.AgentParked`` so the runner parks the run. ``agent`` is the agent's row (``name``,
	``agent_id``, ``agent_name``, ``owner``; the whole row for ``kind="ask"``, whose ``question`` is the
	text stored on the Ask row, ``prompt`` the words the answering turn starts with)."""
	key = key_of(ctx.state, ctx.run, ctx.step_no)
	found = frappe.db.get_value(DOCTYPE, {"unique_key": key}, FIELDS, as_dict=True, for_update=True)
	if found:
		return _again(ctx, found, agent)
	_check_computer_free(agent, allow_computer)
	receipt = _admit_ask(agent, ctx.run_user) if kind == "ask" else _admit(agent.name, ctx.run_user)
	task = _mark(ctx, key, kind, agent, allow_computer)
	if task is None:
		return _again(
			ctx,
			frappe.db.get_value(DOCTYPE, {"unique_key": key}, FIELDS, as_dict=True, for_update=True),
			agent,
		)
	_start_turn(ctx, task, agent, prompt, receipt, question)
	raise S.AgentParked(task)


def _admit(agent: str, run_user: str):
	"""``door.admit`` for the task's turn, as the run person: the plan gate, the pause switch, access
	and the day's runs of that agent. Its refusal is one plain sentence."""
	from jarvis.agents import door

	try:
		return door.admit(agent, run_user, kind="routine")
	except (frappe.ValidationError, frappe.PermissionError) as exc:
		text = str(exc)
		frappe.clear_messages()
		raise S.StepError("not_admitted", text or _("The agent cannot run now.")) from exc


def _admit_ask(agent, run_user: str):
	"""The asked agent's own gates for one chat turn of the run person (``teamwork.admit``: usable,
	plan, pause, share, the day's budget). Its refusal is one plain sentence."""
	from jarvis.agents import teamwork
	from jarvis.exceptions import PermissionDeniedError

	try:
		return teamwork.admit(agent, run_user)
	except PermissionDeniedError as exc:
		raise S.StepError("not_admitted", str(exc) or _("The agent cannot answer now.")) from exc


def _check_computer_free(agent, allow_computer: bool) -> None:
	"""One computer per agent and person: no task with the computer while a scheduled run of the agent
	waits for the owner's approval, or another task of the agent that may use the computer works."""
	if not allow_computer:
		return
	from jarvis.agents import computer_routine

	status = frappe.db.get_value(user_agents.DOCTYPE, agent.name, "last_run_status")
	busy = frappe.db.exists(
		DOCTYPE, {"agent": agent.name, "allow_computer": 1, "status": ["in", ["starting", "started"]]}
	)
	if status == computer_routine.WAITING or busy:
		raise S.StepError("computer_busy", _(COMPUTER_BUSY).format(agent.agent_name or _("The agent")))


def _mark(ctx, key: str, kind: str, agent, allow_computer: bool) -> str | None:
	"""Insert and COMMIT the never-twice row before anything starts. None when another job made it."""
	from jarvis.agents import runner

	doc = frappe.new_doc(DOCTYPE)
	doc.update(
		{
			"unique_key": key,
			"run": ctx.run,
			"step_no": ctx.step_no,
			"kind": kind,
			"agent": agent.name,
			"status": "starting",
			"allow_computer": 1 if allow_computer else 0,
			"turn_id": turn_id_of(key),
			"started_at": now_datetime(),
		}
	)
	try:
		# system context: the runner's own row for a run whose owner and agent access it checked
		doc.insert(ignore_permissions=True)
	except (frappe.DuplicateEntryError, frappe.UniqueValidationError):
		frappe.db.rollback()
		return None
	runner._commit()
	return doc.name


def _start_turn(ctx, task: str, agent, prompt: str, receipt, question: str = "") -> None:
	"""Open the task's chat, store it on the row, then queue the turn. The turn is a background turn
	of the agent as the run person: ``origin="macro"`` like a scheduled run, never armed. For an ask
	the chat is teamwork's answering chat (read only, one turn) and the turn is its ``answering`` one."""
	from jarvis.agents import door, runner
	from jarvis.chat import api as chat_api

	allow = cint(frappe.db.get_value(DOCTYPE, task, "allow_computer"))
	turn = frappe.db.get_value(DOCTYPE, task, "turn_id")
	kind = frappe.db.get_value(DOCTYPE, task, "kind")
	conversation = None
	previous = (frappe.flags.in_agent_routine, frappe.flags.agent_routine_agent)
	# The routine flags say "this call is a routine step": the new chat is an agent chat, not a step.
	frappe.flags.in_agent_routine = frappe.flags.agent_routine_agent = None
	try:
		if not user_agents.is_ready(agent):
			raise S.StepError("not_ready", _(NOT_STARTED).format(agent.agent_name or _("The agent")))
		if kind == "ask":
			conversation = _open_ask(ctx, agent, question)[1]
		else:
			conversation = user_agents.open_conversation(agent, agent_initiated=True)
		# the chat and the clock are on the row before the turn can end
		frappe.db.set_value(
			DOCTYPE,
			task,
			{
				"conversation": conversation,
				"status": "started",
				"deadline": now_plus(turn_minutes(allow, kind)),
			},
			update_modified=False,
		)
		if kind != "ask":
			# the durable mark of a task chat: the computer gate fails closed on it (``computer_allowed``)
			frappe.db.set_value(user_agents.CONV, conversation, "routine_task", 1, update_modified=False)
		runner._commit()
		out = (
			chat_api._enqueue_turn(
				conversation, prompt, origin="macro", interactive=False, run_id=turn, answering=kind == "ask"
			)
			or {}
		)
		if out.get("ok") is False:
			raise S.StepError("not_started", _(NOT_STARTED).format(agent.agent_name or _("The agent")))
	except Exception as exc:
		frappe.db.rollback()
		door.refund(receipt)
		_start_failed(task, conversation, turn, exc, kind)
		if isinstance(exc, S.StepError):
			raise
		frappe.log_error(title=f"Routine agent task did not start: {task}")
		raise S.StepError("not_started", _(NOT_STARTED).format(agent.agent_name or _("The agent"))) from exc
	finally:
		frappe.flags.in_agent_routine, frappe.flags.agent_routine_agent = previous


def _open_ask(ctx, agent, question: str) -> tuple[str, str]:
	"""The teamwork ask of this run (asker: the run, for its person) and the chat the agent answers in."""
	from jarvis.agents import teamwork

	return teamwork.open_ask(
		ctx.run_user, agent, question, ctx.title or _("A routine"), asker_routine=ctx.run
	)


def _start_failed(task: str, conversation: str | None, turn: str, exc: Exception, kind: str = "task") -> None:
	"""A turn that never existed leaves nothing behind (the row goes, so a retry may start the task).
	One that may exist stays marked, so it is never given twice."""
	from jarvis.agents import runner
	from jarvis.chat import user_agent_scheduler

	# A turn may exist without a Turn row (the id is honoured only where Turn rows are written), so a
	# chat that holds any message counts as started: its mark stays and the task is never given again.
	started = frappe.db.exists(TURN, turn) or (
		conversation and frappe.db.exists(MSG, {"conversation": conversation})
	)
	if conversation and not started:
		user_agent_scheduler.discard_conversation(conversation)
	if kind == "ask" and conversation and not started:
		frappe.db.delete(ASK_DOC, {"asked_conversation": conversation})
	if not started:
		frappe.db.delete(DOCTYPE, {"name": task})
	else:
		_close_ask(conversation)
		frappe.db.set_value(
			DOCTYPE, task, {"status": "failed", "error": S.plain(str(exc))}, update_modified=False
		)
	runner._commit()


def _again(ctx, found, agent) -> dict:
	"""The step ran again for a task that has a row: after the wake-up (the answer), or in a retry."""
	name = agent.agent_name or _("The agent")
	if found.status == "answered":
		# the "waiting" row of the run view is replaced by this step's own result row
		frappe.db.delete(RUN_STEP, {"run": ctx.run, "step_no": ctx.step_no, "status": "waiting"})
		if found.kind == "task":
			from jarvis.agents import task_changes

			task_changes.ask_open(ctx, found, name)  # the changes still open: one question, then on
		return json.loads(found.result_json or "{}")
	if found.status == "started" and found.conversation:
		# a retry of a run that stopped waiting: wait for the SAME turn, never start another
		frappe.db.set_value(
			DOCTYPE,
			found.name,
			{"run": ctx.run, "deadline": _retry_deadline(found)},
			update_modified=False,
		)
		raise S.AgentParked(found.name)
	if found.status == "starting":
		raise S.StepError("task_unknown", _(UNKNOWN).format(name))
	raise S.StepError("task_given", found.error or _(GIVEN).format(name))


def _retry_deadline(found):
	"""The clock of a retry that waits for the same turn. A question never gets more than its
	``EXPIRE_MINUTES`` from the moment it was asked: ``teamwork.sweep`` fails it then anyway."""
	later = now_plus(turn_minutes(found.allow_computer, found.kind))
	if found.kind != "ask" or not found.conversation:
		return later
	created = frappe.db.get_value(ASK_DOC, {"asked_conversation": found.conversation}, "creation")
	if not created:
		return later
	return min(later, add_to_date(get_datetime(created), minutes=turn_minutes(0, "ask")))


def parked(ctx) -> None:
	"""After the runner stored the waiting run: an answer that arrived while it was parking wakes it."""
	settle(ctx.run)


# --------------------------------------------------------------------------- #
# the turn ends
# --------------------------------------------------------------------------- #
def turn_ended(conversation: str, run_id: str | None, errored: bool) -> None:
	"""Called by ``chat.finalize`` for every settled turn. One indexed read for a chat that is no
	task's. A turn that errored fails the step; one that parked a pay or sign-in card keeps waiting
	(the owner's answer starts the turn that ends it); any other turn is the answer."""
	row = frappe.db.get_value(DOCTYPE, {"conversation": conversation}, FIELDS, as_dict=True)
	if not row or row.status != "started":
		return
	name = agent_name(row.agent)
	if row.kind == "ask":
		_ask_ended(row, name, errored)
		return
	if errored:
		fail(row.name, _(TURN_FAILED).format(name))
		return
	person = frappe.db.get_value(RUN, row.run, "run_user")
	if cint(row.allow_computer) and person:
		from jarvis.agents import computer_routine

		card = computer_routine.waiting_card(conversation, person, row.agent)
		if card:
			note(conversation, computer_routine._kinds()[card.kind][0], card.host, since=card.creation)
			return
	reply = _reply_of(run_id)
	if reply is None:
		fail(row.name, _(TURN_FAILED).format(name))
		return
	from jarvis.agents.steps import agent_task

	try:
		output = agent_task.output_of(reply, _schema_of(row), name)
	except S.StepError as exc:
		fail(row.name, exc.message)
		return
	deliver(row.name, output, changes=_open_changes(conversation, person))


def _ask_ended(row, name: str, errored: bool) -> None:
	"""The answering turn of a question ended. The answer is the Ask row's: ``teamwork.settled`` ran
	first (finalize's order) and wrote it, once, under the ask's lock. Still asking means nothing was
	recorded (an errored turn whose record failed fails the step now; any other waits for its time)."""
	ask = frappe.db.get_value(
		ASK_DOC, {"asked_conversation": row.conversation}, ["status", "answer"], as_dict=True
	)
	if ask and ask.status == "Answered":
		from jarvis.agents.steps import agent_task

		try:
			output = agent_task.output_of(ask.answer or "", _schema_of(row), name)
		except S.StepError as exc:
			fail(row.name, exc.message)
			return
		deliver(row.name, output)
	elif (ask and ask.status == "Failed") or errored:
		fail(row.name, _(ASK_FAILED).format(name))


def _reply_of(run_id: str | None) -> str | None:
	"""The turn's final reply text, or None when it has none."""
	message = frappe.db.get_value(TURN, run_id, "assistant_message") if run_id else None
	if not message:
		return None
	row = frappe.db.get_value(MSG, message, ["content", "error"], as_dict=True) or {}
	if row.get("error"):
		return None
	text = (row.get("content") or "").strip()
	return text[:MAX_REPLY_CHARS] if text else None


def _schema_of(row) -> dict | None:
	"""The ``output_schema`` of the step that made this task, from the run's own copy of its steps."""
	raw = frappe.db.get_value(RUN, row.run, "state_json")
	try:
		state = json.loads(raw) if isinstance(raw, str) else (raw or {})
	except ValueError:
		return None
	for step in state.get(S.STEPS_KEY) or []:
		if int(step.get("step_no") or 0) == int(row.step_no):
			params = json.loads(step.get("params_json") or "{}") if step.get("params_json") else {}
			schema = params.get("output_schema")
			return schema if isinstance(schema, dict) else None
	return None


def _open_changes(conversation: str, person: str | None) -> int:
	"""How many cards that are answered on their own (not with the run) still wait in the task's chat."""
	from jarvis.agents import task_changes

	if not person:
		return 0
	return cint(
		frappe.db.count(
			PENDING,
			{
				"kind": "chat",
				"status": "Pending",
				"conversation": conversation,
				"owner_user": person,
				"tool": ["in", task_changes.OWN_CARD],
			},
		)
	)


def deliver(task: str, output: dict, *, changes: int = 0) -> None:
	"""Record the answer ONCE (row lock), then wake the run if it waits. A late answer, after the run
	failed or was stopped, is kept on the row and wakes nobody."""
	row = frappe.db.get_value(DOCTYPE, task, ["status", "run"], as_dict=True, for_update=True)
	if not row or row.status != "started":
		return
	frappe.db.set_value(
		DOCTYPE,
		task,
		{"status": "answered", "result_json": S.dumps(output), "wait_note": "", "wait_host": ""},
		update_modified=False,
	)
	if changes:
		_note_changes(row.run, task, changes)
	settle(row.run)


def _note_changes(run: str, task: str, count: int) -> None:
	"""One plain line on the run's closing words: changes of the agent wait for the owner's card."""
	from jarvis.agents import runner
	from jarvis.agents.steps import plan

	agent, conversation = frappe.db.get_value(DOCTYPE, task, ["agent", "conversation"])
	link = f"/jarvis/c/{conversation}"
	count_words = _("1 change") if count == 1 else _("{0} changes").format(count)
	state = runner._loads(frappe.db.get_value(RUN, run, "state_json")) or {}
	plan.note(state, S.plain(_(CHANGES_WAIT).format(agent_name(agent), count_words, link)))
	frappe.db.set_value(RUN, run, "state_json", S.dumps(state))


def fail(task: str, sentence: str) -> None:
	"""The task ended without an answer: record it ONCE, cancel what still waits, fail the run."""
	row = frappe.db.get_value(DOCTYPE, task, FIELDS, as_dict=True, for_update=True)
	if not row or row.status not in ("starting", "started"):
		return
	sentence = S.plain(sentence)
	frappe.db.set_value(
		DOCTYPE,
		task,
		{"status": "failed", "error": sentence, "wait_note": "", "wait_host": ""},
		update_modified=False,
	)
	_cancel_waiting(row)
	settle(row.run)


def close_chat(conversation: str | None, turn_id: str | None = None) -> None:
	"""A task chat whose run ended: its live turn is ended (queued turn cancelled, running turn
	aborted), it is archived, and its RUNTIME session is deleted through ``teamwork.drop_session``
	(any goal goes with it). When the runtime cannot drop it now (a run is still ending, the agent is
	unreachable) the row stays and ``drop_leftovers`` retries each minute."""
	if not conversation:
		return
	key = frappe.db.get_value(user_agents.CONV, conversation, "session_key")
	_end_turn(conversation, key, turn_id)
	frappe.db.set_value(user_agents.CONV, conversation, "status", "Archived", update_modified=False)
	from jarvis.agents import teamwork

	teamwork.drop_session(conversation)


def _end_turn(conversation: str, key: str | None, turn_id: str | None) -> None:
	"""End the task's turn through the path the Stop button uses (``chat.api.stop_run``), each step
	best-effort and on its own: a queued turn is cancelled; a turn in flight is MARKED
	(``cancel_requested``, and the pump's cancel flag with a wake), so the pump and the watchdog go
	on enforcing the stop and finalize settles it, even when the gateway cannot be reached now;
	then ``chat.abort`` is sent once through the pool, the way ``stop_run`` sends it."""
	if not turn_id:
		return
	from jarvis.chat import admission

	try:
		if admission.cancel_queued_on_stop(conversation, turn_id):
			return
	except Exception:
		frappe.db.rollback()
		frappe.log_error(title="jarvis agent task: queued turn not cancelled")
	_mark_cancel(conversation, turn_id)
	if not key:
		return
	try:
		from jarvis.chat import agent_session_pool
		from jarvis.chat import api as chat_api

		url = (
			(frappe.get_cached_doc("Jarvis Settings").agent_url or "")
			.replace("http://", "ws://")
			.replace("https://", "wss://")
		)
		if url:
			with agent_session_pool.checkout(url) as sess:
				sess.chat_abort(key, chat_api._gateway_run_id(conversation, turn_id))
	except Exception:
		frappe.log_error(title="jarvis agent task: turn not aborted")


def _mark_cancel(conversation: str, turn_id: str) -> None:
	"""The stop marks on the Chat Turn row (what ``stop_run`` does before it calls the gateway)."""
	from jarvis.chat import admission

	try:
		admission.mark_cancel_requested(conversation, turn_id)
	except Exception:
		frappe.log_error(title="jarvis agent task: turn not marked")
	try:
		from jarvis.chat import pump

		if pump.pump_lifecycle_configured(admission.relay_target_id(conversation)):
			pump.request_cancel_conversation(conversation, turn_id)
	except Exception:
		frappe.log_error(title="jarvis agent task: pump cancel not requested")


def drop_leftovers() -> None:
	"""Task chats whose task ended but whose runtime session is still there (the turn was still
	running, the agent was unreachable): drop them, then the answering chats of asks the same way
	(``teamwork.drop_leftover_sessions``; a stopped ask is closed at once, not at the 5-minute
	sweep). Bounded."""
	from jarvis.agents import teamwork

	chat, session, task = (
		frappe.qb.DocType(user_agents.CONV),
		frappe.qb.DocType(user_agents.CHAT_SESSION),
		frappe.qb.DocType(DOCTYPE),
	)
	rows = (
		frappe.qb.from_(chat)
		.join(session)
		.on(session.session_key == chat.session_key)
		.left_join(task)
		.on(task.conversation == chat.name)
		.select(chat.name)
		.where(
			(chat.routine_task == 1)
			& ((chat.status == "Archived") | task.status.isin(["answered", "failed", "cancelled"]))
		)
		.limit(50)
		.run(as_dict=True)
	)
	for row in rows:
		teamwork.drop_session(row.name)
	teamwork.drop_leftover_sessions()  # the answering chats of a stopped or finished ask


def close_chats_of_runs(runs: list[str]) -> None:
	"""Runs are being deleted: their task chats are closed first (``routine_store.delete_runs``)."""
	for row in frappe.get_all(
		DOCTYPE, filters={"run": ["in", runs]}, fields=["conversation", "status", "turn_id", "kind"]
	):
		if row.status in ("starting", "started"):
			_cancel_waiting(frappe._dict(row, run=None, agent=None, allow_computer=0))
		else:
			close_chat(row.conversation, row.get("turn_id"))


def _close_ask(conversation: str | None) -> None:
	"""A question whose step ended (time, stop, a failed start) is closed as failed, once and under its
	lock, only while it still asks: a late answer is then recorded nowhere (``teamwork.settled``)."""
	if not conversation:
		return
	name = frappe.db.get_value(
		ASK_DOC, {"asked_conversation": conversation, "status": "Asking"}, "name", for_update=True
	)
	if name:
		frappe.db.set_value(ASK_DOC, name, {"status": "Failed", "error": "stopped"}, update_modified=False)


def _cancel_waiting(row) -> None:
	"""Cancel the cards that wait in the task's chat (a late Pay or Confirm clicks nothing) and close
	the computer the turn had."""
	if row.get("kind") == "ask":
		_close_ask(row.conversation)
	if row.conversation:
		try:
			from jarvis.chat import pending_actions

			pending_actions.cancel_for_conversation(row.conversation, reason="expired")
		except Exception:
			frappe.log_error(title="jarvis agent task: cards not cancelled")
	close_chat(row.conversation, row.get("turn_id"))
	person = frappe.db.get_value(RUN, row.run, "run_user")
	if cint(row.allow_computer) and person and row.agent:
		try:
			from jarvis.agents import computer

			computer.close_for_person_agent(row.agent, person, "the task ended")
		except Exception:
			frappe.log_error(title="jarvis agent task: computer not closed")


# --------------------------------------------------------------------------- #
# waking or ending the run
# --------------------------------------------------------------------------- #
def settle(run: str) -> None:
	"""Move a ``waiting_agent`` run on from what its task row says. Idempotent: it does nothing
	unless the run still waits (row lock), so finalize, the one-minute check and the park itself may
	all call it."""
	from jarvis.agents import runner

	current = frappe.db.get_value(RUN, run, ["status", "current_step"], as_dict=True, for_update=True)
	if not current or current.status != "waiting_agent":
		return
	task = frappe.db.get_value(
		DOCTYPE, {"run": run, "step_no": cint(current.current_step)}, FIELDS, as_dict=True
	)
	if not task or task.status in ("starting", "started"):
		return
	if task.status == "answered":
		frappe.db.set_value(RUN, run, {"status": "queued", "heartbeat_at": now_datetime()})
		runner._enqueue("jarvis.agents.runner.execute", run=run)
		return
	frappe.db.set_value(
		RUN_STEP,
		{"run": run, "step_no": cint(current.current_step), "status": "waiting"},
		{"status": "error", "error_code": "agent_" + task.status, "error_message": S.plain(task.error)},
	)
	runner._finish(run, "failed" if task.status == "failed" else "stopped", S.plain(task.error))


def cancel_for_run(run: str) -> None:
	"""The owner stopped the run: its tasks end (a task is never given again), their cards are
	cancelled and the computer is closed. The run row itself is the caller's."""
	# system context: the tasks of a run the caller (the run person, or the pause) already checked
	for name in frappe.get_all(
		DOCTYPE, filters={"run": run, "status": ["in", ["starting", "started"]]}, pluck="name"
	):
		row = frappe.db.get_value(DOCTYPE, name, FIELDS, as_dict=True, for_update=True)
		if not row or row.status not in ("starting", "started"):
			continue
		frappe.db.set_value(
			DOCTYPE,
			name,
			{"status": "cancelled", "error": S.plain(_(CANCELLED).format(agent_name(row.agent)))},
			update_modified=False,
		)
		_cancel_waiting(row)


# --------------------------------------------------------------------------- #
# a pay or sign-in card parks in the task's chat, the owner answers it
# --------------------------------------------------------------------------- #
def note(conversation: str, what: str, host: str, since=None) -> bool:
	"""A pay or sign-in card waits in this task's chat: the run says "Waiting for your approval" and
	its deadline is the card's own time (``since``, else now); the owner's answer starts the clock of
	the rest of the turn (``answered``). Repeating it changes nothing. True when the chat is a task's
	(the caller then rings the bell as for any scheduled run)."""
	row = frappe.db.get_value(DOCTYPE, {"conversation": conversation}, ["name", "status"], as_dict=True)
	if not row:
		return False
	if row.status == "started":
		frappe.db.set_value(
			DOCTYPE,
			row.name,
			{
				"wait_note": what if what in ("pay", "login") else "change",
				"wait_host": (host or "")[:140],
				"deadline": add_to_date(
					get_datetime(since) if since else now_datetime(), minutes=CARD_MINUTES
				),
			},
			update_modified=False,
		)
	return True


def answered(conversation: str) -> None:
	"""The owner answered the waiting card: the agent works on, with the rest of its time."""
	row = frappe.db.get_value(
		DOCTYPE, {"conversation": conversation, "status": "started"}, ["name", "allow_computer"], as_dict=True
	)
	if row:
		frappe.db.set_value(
			DOCTYPE,
			row.name,
			{"wait_note": "", "wait_host": "", "deadline": now_plus(turn_minutes(row.allow_computer))},
			update_modified=False,
		)


def computer_allowed(conversation: str) -> bool:
	"""False for the chat of a task that may not use the computer, or whose task is over. Fails closed:
	a chat marked as a task's (``routine_task``) whose row is gone is refused. True for every other chat
	(the agent's own rules decide there). Read from stored rows, never from an argument."""
	row = frappe.db.get_value(
		DOCTYPE, {"conversation": conversation}, ["allow_computer", "status"], as_dict=True
	)
	if row:
		return bool(cint(row.allow_computer)) and row.status == "started"
	return not cint(frappe.db.get_value(user_agents.CONV, conversation, "routine_task"))


def is_task_chat(conversation: str) -> bool:
	return bool(frappe.db.exists(DOCTYPE, {"conversation": conversation}))


def wait_words(run: str) -> dict | None:
	"""``{agent, note, deadline}`` for the run view while a task of the run waits, else None. ``note``
	is "Waiting for your approval" while a card of the task waits for the owner."""
	row = frappe.db.get_value(
		DOCTYPE,
		{"run": run, "status": "started"},
		["agent", "wait_note", "wait_host", "deadline", "conversation", "kind"],
		as_dict=True,
	)
	if not row:
		return None
	name = agent_name(row.agent)
	if row.kind == "ask":
		# the answering chat is nobody's to open: no link
		return {
			"agent": name,
			"note": _("Waiting for {0} to answer").format(name),
			"deadline": str(row.deadline or ""),
			"chat": "",
		}
	if row.wait_note:
		text = _(WAITING_APPROVAL)
		if row.wait_host:
			text = f"{text}: {row.wait_host}"
	else:
		text = _("Waiting for {0}").format(name)
	return {
		"agent": name,
		"note": text,
		"deadline": str(row.deadline or ""),
		"chat": f"/jarvis/c/{row.conversation}" if row.conversation else "",
	}


# --------------------------------------------------------------------------- #
# the one-minute check
# --------------------------------------------------------------------------- #
def tick() -> None:
	"""Every minute (called by ``computer_routine.tick``): queue one check per task that is working
	and one per run that waits, so the pool calls and the commits happen in jobs, never in the cron.
	One indexed query each when nothing waits. Never raises."""
	try:
		for name in frappe.get_all(  # system context: the scheduler looks at every owner's tasks
			DOCTYPE, filters={"status": "started"}, pluck="name", limit=200
		):
			_queue("check_job", name)
		for run in frappe.get_all(RUN, filters={"status": "waiting_agent"}, pluck="name", limit=200):
			_queue("settle_job", run)
		drop_leftovers()
	except Exception:
		frappe.log_error(title="jarvis agent task: check failed")


def _queue(job: str, name: str) -> None:
	frappe.enqueue(
		f"jarvis.agents.agent_wait.{job}",
		queue="short",
		job_id=f"jarvis-agent-task-{job}-{name}",
		deduplicate=True,
		enqueue_after_commit=True,
		name=name,
	)


def check_job(name: str) -> None:
	"""One task: end it when its time ran out, keep the computer of a waiting card open."""
	row = frappe.db.get_value(
		DOCTYPE,
		name,
		["name", "deadline", "wait_note", "agent", "run", "allow_computer", "status", "kind", "conversation"],
		as_dict=True,
	)
	if not row or row.status != "started":
		return
	_guarded(_check, row)


def settle_job(name: str) -> None:
	_guarded(settle, name)


def _check(row) -> None:
	if row.kind == "ask" and _ask_failed(row.conversation):
		# ``teamwork.sweep`` (or a failed turn) closed the ask before our own deadline: do not wait for it
		fail(row.name, _(ASK_FAILED).format(agent_name(row.agent)))
		return
	if row.deadline and get_datetime(row.deadline) <= now_datetime():
		expire(row.name)
		return
	if row.wait_note in ("pay", "login") and cint(row.allow_computer):
		person = frappe.db.get_value(RUN, row.run, "run_user")
		if person:
			from jarvis.agents import computer_routine

			if not computer_routine.keep_open(row.agent, person):
				expire(row.name)


def _ask_failed(conversation: str | None) -> bool:
	return (
		bool(conversation)
		and frappe.db.get_value(ASK_DOC, {"asked_conversation": conversation}, "status") == "Failed"
	)


def expire(task: str) -> None:
	"""The time ran out, or the box of a waiting card is gone: fail the step in plain words."""
	row = frappe.db.get_value(
		DOCTYPE, task, ["status", "wait_note", "agent", "allow_computer", "kind"], as_dict=True
	)
	if not row or row.status != "started":
		return
	name = agent_name(row.agent)
	if row.wait_note == "pay":
		sentence = _(STOPPED_PAY)
	elif row.wait_note == "login":
		sentence = _(STOPPED_LOGIN)
	elif row.wait_note:
		sentence = _(STOPPED_CHANGE)
	else:
		sentence = _(NO_ANSWER).format(name, turn_minutes(row.allow_computer, row.kind))
	fail(task, sentence)


def _guarded(fn, arg) -> None:
	"""One task per job: a failure rolls that job back and logs it. The job's end commits (the
	runtime does), and ``runner._finish`` commits its own end of a run."""
	try:
		fn(arg)
	except Exception:
		frappe.db.rollback()
		frappe.log_error(title=f"jarvis agent task check failed: {arg}")
