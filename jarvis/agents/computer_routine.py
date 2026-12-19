"""The computer in a scheduled run (owner 2026-12-16): the person's own press, up to 30 minutes later.

A scheduled run of an agent (``user_agent_scheduler``) is a chat with nobody at the screen. While
the agent's ``computer_in_routines`` switch is on it may use the computer; every guard of the live
chat stays (click guard, Enter guard, sign-in consent, the pay card). What changes is the wait:

* a pay or sign-in card parked in such a chat lives 30 minutes (``computer.PAY_CARD_TTL_ROUTINE_S``,
  ``LOGIN_CARD_TTL_ROUTINE_S``; a live chat keeps 5 and 15 minutes);
* the run shows "Waiting for your approval" (the agent row's ``last_run_status``) and the owner gets
  a bell notice with a link to the run's chat, and a Telegram line when the agent's bot is linked.
  Telegram only tells: the line has no Approve button and no card, so an approval cannot be given
  there; the press is the Pay button on the card in the web chat;
* the box stays open while the card waits: the pool closes a box after 10 minutes with no call, so
  the one-minute ``tick`` asks the pool for one page read (a call the pool counts as use) whenever
  the box has been quiet for 4 minutes. The pool's own time limit (``ttl_s``, 60 minutes after the
  box opened) cannot be extended from this site;
* a card nobody answered in 30 minutes, one the person turned down, or a box the pool took away
  ends the run's wait: the card is cancelled (a late Pay clicks nothing), the box is closed, and
  the run says "Stopped at checkout, nothing was paid." The cart stays on the site. The box has a
  hard limit the site cannot move: the pool destroys it 60 minutes after it opened.

State lives on the agent row (``last_run_status``, ``last_run_message``, ``last_run_conversation``)
and in the card rows; nothing here reads a flag or a tool argument from the model.
"""

from __future__ import annotations

import frappe
from frappe.utils import cint, get_datetime, get_url, now_datetime

from jarvis.chat import user_agents

AGENT = user_agents.DOCTYPE
PENDING = "Jarvis Pending Action"
WAITING = "Waiting for your approval"
STARTED = "Started"
DONE = "Done"
STOPPED = "Stopped"
STOPPED_PAY = "Stopped at checkout, nothing was paid."
STOPPED_LOGIN = "Stopped at the sign-in, nothing was typed."
KEEP_AFTER_IDLE_S = 240  # a quiet box gets one page read at this age (the pool closes at 600)
GAP_KEY = "jarvis:computer_routine_gap:{agent}"
GAP_TTL_S = 600
BELL_PAY = "Approve payment on {host}"
BELL_LOGIN = "Approve the sign-in on {host}"
BELL_BODY = "{agent} is waiting for you. Open the run's chat to approve it. It waits 30 minutes."
TELEGRAM_PAY = "Open Jarvis to approve this payment"
TELEGRAM_LOGIN = "Open Jarvis to approve this sign-in"
WAITING_PAY = "Waiting for you to approve the payment on {host}."
WAITING_LOGIN = "Waiting for you to approve the sign-in on {host}."


def _kinds() -> dict[str, tuple[str, int]]:
	"""Card kind -> (what it asks, how long it waits), for the cards that stop a run."""
	from jarvis.agents import computer

	waits = {computer.KIND_PAY: ("pay", computer.PAY_CARD_TTL_ROUTINE_S)}
	for kind in (computer.KIND_REQUEST, computer.KIND_CONSENT):
		waits[kind] = ("login", computer.LOGIN_CARD_TTL_ROUTINE_S)
	return waits


def _card_kind(card) -> str:
	"""The kind a stored card shows: ``pay_approval`` -> pay, ``login_*`` -> consent or request."""
	from jarvis.agents import computer

	shown = (card or {}).get("kind")
	if shown in computer.PAY_CARD_KINDS:
		return computer.KIND_PAY
	if shown == "login_consent":
		return computer.KIND_CONSENT
	if shown == "login_request":
		return computer.KIND_REQUEST
	return ""


# --------------------------------------------------------------------------- #
# a card is parked
# --------------------------------------------------------------------------- #
def card_parked(tool: str, args: dict, conversation: str | None) -> None:
	"""Called by ``jarvis.api`` after a ``computer_act`` card is stored. For a card parked in a
	scheduled run's chat: show the status, ring the bell, tell Telegram. Never raises."""
	if tool != "computer_act" or not conversation or not isinstance(args, dict):
		return
	try:
		kind = args.get("kind")
		if kind not in _kinds():
			return
		_parked(args, conversation, kind)
	except Exception:
		frappe.log_error(title="jarvis computer routine: card notice failed")


def _parked(args: dict, conversation: str, kind: str) -> None:
	from jarvis.agents import agent_wait, computer

	agent = str(args.get("agent") or "")
	row = frappe.db.get_value(
		AGENT, agent, ["name", "agent_id", "agent_name", "owner", "last_run_conversation"], as_dict=True
	)
	conv = frappe.db.get_value(user_agents.CONV, conversation, computer.CONV_FIELDS, as_dict=True)
	if not row or not computer.routine_chat(conv, row):
		return
	host = str(args.get("host") or "")
	what = _kinds()[kind][0]
	text = (WAITING_PAY if what == "pay" else WAITING_LOGIN).format(host=host)
	# The chat of a routine's agent task: the TASK shows "Waiting for your approval" (its run), never
	# the agent row's own scheduled-run status.
	agent_wait.note(conversation, what, host)
	if row.last_run_conversation == conversation:
		frappe.db.set_value(
			AGENT,
			row.name,
			{"last_run_status": WAITING, "last_run_message": text, "last_run_error": ""},
			update_modified=False,
		)
	_bell(row, conversation, host, what)
	frappe.enqueue(
		"jarvis.agents.computer_routine.tell_telegram",
		queue="short",
		enqueue_after_commit=True,
		agent=row.name,
		owner=row.owner,
		host=host,
		what=what,
		conversation=conversation,
	)


def chat_link(conversation: str) -> str:
	return f"/jarvis/c/{conversation}"


def _bell(row, conversation: str, host: str, what: str) -> None:
	"""The in-app bell, as ``routine_ask`` rings it: one Notification Log row for the owner."""
	subject = (BELL_PAY if what == "pay" else BELL_LOGIN).format(host=host)
	doc = frappe.new_doc("Notification Log")
	doc.update(
		{
			"for_user": row.owner,
			"type": "Alert",
			"subject": frappe.utils.escape_html(subject[:140]),
			"email_content": frappe.utils.escape_html(BELL_BODY.format(agent=row.agent_name or "The agent")),
			"link": chat_link(conversation),
		}
	)
	doc.insert(ignore_permissions=True)  # system context: the owner's own notice


def tell_telegram(agent: str, owner: str, host: str, what: str, conversation: str) -> None:
	"""One line to the owner's private Telegram chat with the agent's bot, when it is linked. It only
	points to the chat in Jarvis: no card, no Approve button, so nothing can be approved there."""
	from jarvis.agents import telegram_layouts as layout
	from jarvis.agents import telegram_out

	place = telegram_out.chat_of(agent, owner)
	if not place:
		return
	_account, chat = place
	url = get_url(chat_link(conversation))
	lines = [
		layout.bold(TELEGRAM_PAY if what == "pay" else TELEGRAM_LOGIN),
		layout.text(host),
		layout.text(url),
	]
	button = telegram_out.url_button("Open Jarvis", chat_link(conversation))
	telegram_out.send(agent, chat, lines, [[button]] if button else None)


# --------------------------------------------------------------------------- #
# the run goes on
# --------------------------------------------------------------------------- #
def resumed(agent: str, conversation: str) -> None:
	"""The person answered: the run is going on again. Only the run this chat belongs to, and only
	while it waits."""
	from jarvis.agents import agent_wait

	agent_wait.answered(conversation)
	row = frappe.db.get_value(AGENT, agent, ["last_run_conversation", "last_run_status"], as_dict=True)
	if not row or row.last_run_conversation != conversation or row.last_run_status != WAITING:
		return
	frappe.db.set_value(
		AGENT,
		agent,
		{"last_run_status": STARTED, "last_run_message": "", "last_run_error": ""},
		update_modified=False,
	)


def turn_finished(conversation: str) -> None:
	"""A turn of this chat settled without error: the run it belongs to is done, unless a pay or
	sign-in card still waits (it keeps "Waiting for your approval"; the answer sets the run going
	again, and the turn that follows ends it). Called by the turn's finalize; one indexed read
	for a chat that is no run's."""
	row = frappe.db.get_value(
		AGENT,
		{"last_run_conversation": conversation, "last_run_status": STARTED},
		["name", "owner"],
		as_dict=True,
	)
	if not row or waiting_card(conversation, row.owner, row.name):
		return
	frappe.db.set_value(
		AGENT,
		row.name,
		{"last_run_status": DONE, "last_run_message": "", "last_run_error": ""},
		update_modified=False,
	)


# --------------------------------------------------------------------------- #
# the one-minute check
# --------------------------------------------------------------------------- #
def tick() -> None:
	"""Every minute: queue one check per run waiting for an approval (the pool calls of a check
	never run inside the cron). One indexed query when none wait."""
	from jarvis.agents import agent_wait

	agent_wait.tick()  # the tasks that routines handed to agents (their time, their waiting cards)
	# system context: the scheduler looks at every owner's waiting run.
	for name in frappe.get_all(AGENT, filters={"last_run_status": WAITING}, pluck="name", limit=100):
		try:
			frappe.enqueue(
				"jarvis.agents.computer_routine.check_job",
				queue="short",
				job_id=f"jarvis-computer-routine-{name}",
				deduplicate=True,
				enqueue_after_commit=True,
				agent=name,
			)
		except Exception as exc:
			frappe.logger("jarvis.computer").warning(
				"computer routine check not queued (%s)", type(exc).__name__
			)


def check_job(agent: str) -> None:
	"""Keep the waiting run's computer open while its card waits, or stop the run when the card
	cannot be answered any more."""
	row = frappe.db.get_value(
		AGENT,
		agent,
		["name", "owner", "last_run_conversation", "last_run_status", "last_run_message"],
		as_dict=True,
	)
	if not row or row.last_run_status != WAITING:
		return
	try:
		_check(row)
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- a scheduled job, one run per job
	except Exception:
		frappe.db.rollback()
		frappe.log_error(title=f"jarvis computer routine check failed: {agent}")


def waiting_card(conversation: str, person: str, agent: str):
	"""The oldest pay or sign-in card of this run's chat still waiting, as
	``{name, creation, kind, host}``, or None."""
	import json

	# system context: the owner's own pending cards, read by the server.
	rows = frappe.get_all(
		PENDING,
		filters={
			"kind": "chat",
			"status": "Pending",
			"tool": "computer_act",
			"owner_user": person,
			"conversation": conversation,
		},
		fields=["name", "preview", "creation"],
		order_by="creation asc",
	)
	for r in rows:
		try:
			card = (json.loads(r.preview) if isinstance(r.preview, str) else r.preview or {}).get(
				"card"
			) or {}
		except (TypeError, ValueError):
			continue
		kind = _card_kind(card)
		if kind and card.get("agent") == agent:
			return frappe._dict(name=r.name, creation=r.creation, kind=kind, host=card.get("host") or "")
	return None


def _check(row) -> None:
	conversation = row.last_run_conversation
	if not conversation:
		return
	card = waiting_card(conversation, row.owner, row.name)
	if card is None:
		_no_card(row)
		return
	frappe.cache.delete_value(GAP_KEY.format(agent=row.name))
	wait = _kinds()[card.kind][1]
	if (now_datetime() - get_datetime(card.creation)).total_seconds() >= wait:
		_expire(row, card)
		return
	if not keep_open(row.name, row.owner):
		# The box is gone (the pool took it, or it was closed): a Pay now could click nothing.
		_expire(row, card)


def _no_card(row) -> None:
	"""A run that says it waits but has no card: the card was turned down, cancelled or archived
	(an answer sets the run going again at once). Two checks in a row before the run is stopped,
	so the moment between a failed answer and the agent's next card is not mistaken for it."""
	key = GAP_KEY.format(agent=row.name)
	if not frappe.cache.get_value(key):
		frappe.cache.set_value(key, 1, expires_in_sec=GAP_TTL_S)
		return
	frappe.cache.delete_value(key)
	login = (row.last_run_message or "").startswith(WAITING_LOGIN.split("{")[0])
	stop(row.name, row.owner, STOPPED_LOGIN if login else STOPPED_PAY)


def _expire(row, card) -> None:
	"""Cancel the card so a late Pay clicks nothing, then stop the run. A card the person is
	answering right now (no longer Pending) is left alone."""
	from jarvis.agents import telegram_cards

	telegram_cards.close_action(card.name, "expired")  # commits
	if frappe.db.get_value(PENDING, card.name, "status") == "Cancelled":
		stop(row.name, row.owner, STOPPED_PAY if card.kind == "pay" else STOPPED_LOGIN)


def stop(agent: str, owner: str, sentence: str) -> None:
	"""Close the owner's computer with the agent and record that the run stopped, nothing paid."""
	from jarvis.agents import computer

	computer.close_for_person_agent(agent, owner, "the approval was not given")
	frappe.db.set_value(
		AGENT,
		agent,
		{"last_run_status": STOPPED, "last_run_message": sentence, "last_run_error": ""},
		update_modified=False,
	)


def keep_open(agent: str, owner: str) -> bool:
	"""One page read on the waiting box when it has been quiet for ``KEEP_AFTER_IDLE_S``: the pool
	counts it as use, so its 10-minute idle close does not come. False when there is no box to
	keep: none is open for this person, or the pool no longer has it (closed here)."""
	from jarvis.agents import computer

	row = computer._live(agent, owner)
	if not row:
		return False
	try:
		status = computer.pool_status(row)
		if cint(status.get("idle_s")) >= KEEP_AFTER_IDLE_S:
			computer._snapshot(row)
	except computer.ComputerError as exc:
		if exc.status == 404:
			computer._close_gone(row)
			return False
		# busy or the person in control: the box is there, only not readable now
	except Exception:
		frappe.log_error(title="jarvis computer routine: keep open failed")
	return True
