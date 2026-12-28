"""A tap on Approve or Reject.

A tap comes in like any message, from Meta through admin, so its sender is proven the same way.
It decides a card only when it answers the very message that showed that card, from the number
that got it, in time, and while the card is still the one that was shown. No AI is involved.
"""

import frappe
from frappe.utils import add_to_date, now_datetime

from jarvis.chat.pending_actions._store import (
	DISCARDED,
	EXECUTED,
	EXECUTING,
	FAILED,
	PENDING,
	SUPERSEDED,
	WHATSAPP,
	get_row,
	rowcount,
)
from jarvis.whatsapp import queue, senders
from jarvis.whatsapp.assistant import buttons, card, chat, decide, reply
from jarvis.whatsapp.db import committed

INBOUND_DT = "Jarvis WhatsApp Inbound"
TYPE = "button"
_NOT_OPEN = "This button no longer works. Nothing was done. Open Jarvis to decide."
_EXPIRED = "These buttons have expired. Nothing was done. Open Jarvis to approve or reject it."
_REJECTED = "Rejected. Nothing was saved or sent."
_FAILED = "The draft was not created. Open Jarvis to see why."
_UNKNOWN = "Something went wrong. Open Jarvis and check whether the draft was created."
_STATES = {
	EXECUTING: "This is already being handled. Open Jarvis to see the result.",
	DISCARDED: "This was already rejected. Nothing was saved.",
	SUPERSEDED: "A newer draft replaced this one. Nothing was done.",
	FAILED: _FAILED,
}


def queue_waiting() -> None:
	numbers = frappe.get_all(
		INBOUND_DT, filters={"state": "New", "message_type": TYPE}, pluck="whatsapp_user", distinct=True
	)
	for number in numbers:
		queue.enqueue_once(
			_mark(number), "jarvis.whatsapp.assistant.taps.handle", queue="short", number=number
		)


def handle(number: str) -> None:
	queue.started(_mark(number))
	for tap in _new_taps(number):
		if _take(tap.name):
			_decide(number, tap)


def _decide(number: str, tap) -> None:
	from jarvis.whatsapp.assistant.intake import usable_user

	if usable_user(number) != tap.user:
		return
	wanted, sent = buttons.read(tap.text), _message_tapped(tap.reply_to, number)
	row = get_row(wanted[1]) if wanted else None
	if row and not sent:
		frappe.logger("jarvis.whatsapp").warning("whatsapp tap on a message this site did not send")
	# Without these there is no chat to answer in: a tap on nothing of ours.
	if not (row and sent and row.owner_user == tap.user and row.conversation == sent.reference_name):
		return
	started = now_datetime()
	text = _refusal(row, wanted[2], sent, tap) or _run(row, wanted[0], wanted[2], tap.user)
	if not _told_elsewhere(row, started):
		_say(tap, row, number, text)


def _refusal(row, mark: str, sent, tap) -> str | None:
	if row.status != PENDING:
		return _state_text(get_row(row.name))
	if row.creation > sent.creation or buttons.fingerprint(row) != mark or not buttons.offer(row.name):
		return _NOT_OPEN
	if buttons.carried_by(sent.name) != row.name:
		return _NOT_OPEN  # one of our messages, but not the one with these buttons
	# Meta's time of the tap: a slow site must not refuse a tap that was in time.
	if tap.received_at > add_to_date(sent.creation, minutes=buttons.VALID_MIN):
		return _EXPIRED
	return None


def _run(row, action: str, mark: str, user: str) -> str:
	before = frappe.session.user
	# The tap is this person's own act, proven by their verified number. ``impersonate`` would
	# record the worker's user as the one who decided.
	# nosemgrep: frappe-setuser
	frappe.set_user(user)
	try:
		_approve(row, mark) if action == buttons.APPROVE else _reject(row)
	except Exception:
		frappe.db.rollback()
		chat.log("whatsapp assistant: tap failed")
		return _UNKNOWN
	finally:
		# nosemgrep: frappe-setuser -- back to the worker's user
		frappe.set_user(before)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- read what the decision left
	return _REJECTED if _status(row) == DISCARDED else _state_text(get_row(row.name))


def _approve(row, mark: str) -> None:
	def changed(locked) -> dict | None:
		"""Under the row lock: the card must still be the one on the phone."""
		return None if buttons.fingerprint(locked) == mark else {"ok": False, "reason_code": "stale"}

	if row.kind == WHATSAPP:
		decide.approve(row.name, card.of(row).get("reply"), refuse=changed)
		return
	from jarvis.chat.actions_api import _run_pending_action
	from jarvis.chat.pending_actions import ArmHook

	hook = ArmHook(refuse=changed, apply=lambda _row: None)
	_run_pending_action(row.name, row.conversation, arm=hook)


def _reject(row) -> None:
	if row.kind == WHATSAPP:
		decide.reject(row.name)
		return
	from jarvis.chat.actions_api import _dismiss_core

	_dismiss_core(row.name, row.conversation)


def _state_text(row) -> str:
	if row.status == EXECUTED:
		return f"Created {row.result_doctype} {row.result_name}. It is a draft and is not submitted."
	if row.status == FAILED and row.reason_code in ("partial", "interrupted"):
		return _UNKNOWN
	return _STATES.get(row.status, _NOT_OPEN)


def _told_elsewhere(row, since) -> bool:
	"""An approved sales draft sends the reply on its card, and an approved change can start a
	turn whose answer goes out. One message is enough."""
	if row.kind == WHATSAPP and reply.status_of(row.name):
		return True
	turn = {"conversation": row.conversation, "origin": "continuation", "creation": (">=", since)}
	return bool(frappe.db.exists(chat.MSG, turn))


def _say(tap, row, number: str, text: str) -> None:
	with committed():
		message = reply.queue_answer(
			f"tap-{tap.name}", conversation=row.conversation, to=number, owner=tap.user
		)
	reply.deliver(message, text)


def _message_tapped(wamid: str, number: str):
	filters = {"wamid": wamid, "to_number": number, "reference_doctype": chat.CONV}
	fields = ["name", "reference_name", "creation"]
	return frappe.db.get_value(reply.MESSAGE_DT, filters, fields, as_dict=True) if wamid else None


def _new_taps(number: str) -> list:
	return frappe.get_all(
		INBOUND_DT,
		filters={"whatsapp_user": number, "state": "New", "message_type": TYPE},
		fields=["name", "user", "text", "reply_to", "received_at"],
		order_by="received_at asc, creation asc",
	)


def _take(name: str) -> bool:
	"""Once each. It is never a message of the chat, so it ends as Ignored."""
	with committed():
		frappe.db.sql(
			"UPDATE `tabJarvis WhatsApp Inbound` SET state='Ignored', modified=%(now)s"
			" WHERE name=%(n)s AND state='New'",
			{"n": name, "now": now_datetime()},
		)
		return rowcount() == 1


def _status(row) -> str:
	return frappe.db.get_value(reply.PA, row.name, "status")


def _mark(number: str) -> str:
	return f"taps:{number}"
