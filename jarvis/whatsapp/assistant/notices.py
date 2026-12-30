"""What a person hears when the assistant did not take their message.

A request that never started is told on WhatsApp, where the person waits, and on the bell. Messages
that were erased while this site was offline go to the bell alone: by then WhatsApp's 24 hours for
a free reply are nearly over. The phone gets fixed words, never the reason: others can read there.
"""

import frappe

from jarvis._redis_lock import claim
from jarvis.whatsapp.assistant import answer, chat, intake, names, reply

NOT_STARTED, OVER_LIMIT = "not_started", "over_limit"
_ONE_BELL_S = 3600


def not_started(number: str, user: str, request: list) -> None:
	_queue(number, user, request, NOT_STARTED)


def over_limit(number: str, user: str, request: list) -> None:
	_queue(number, user, request, OVER_LIMIT)


def deliver(message: str, kind: str) -> None:
	"""The job: one call to WhatsApp."""
	if answer._assistant_on():
		reply.deliver(message, _text(kind))
	else:
		reply.fail(message, "AssistantOff")


def missed(items: list[dict]) -> None:
	"""Tell the people whose messages were erased before this site could read them. Called once the
	page is saved, because the bell commits. Never raises: the pull must go on."""
	for number in sorted({str(i.get("from") or "") for i in items if _is_lost(i)}):
		try:
			_tell_missed(number)
		except Exception:
			frappe.db.rollback()
			chat.log("whatsapp assistant: missed messages not told")


def _tell_missed(number: str) -> None:
	user = intake.usable_user(number)
	if not user or not claim(f"jarvis:whatsapp:missed:{user}", _ONE_BELL_S):
		return
	name = next(iter(names.assistant_names()), "the assistant")
	chat.notify(
		user,
		"WhatsApp messages were missed",
		"Jarvis was offline for almost a day or longer, so some messages you sent to the business "
		f"number were not read. If you asked {name} for something, send it again.",
	)


def _queue(number: str, user: str, request: list, kind: str) -> None:
	"""Does not commit: it is saved together with the end of the request, or not at all."""
	message = reply.queue_notice(request[0].name, to=number, owner=user)
	if message:
		_later(message, kind)


def _later(message: str, kind: str) -> None:
	frappe.enqueue(
		"jarvis.whatsapp.assistant.notices.deliver",
		queue="short",
		message=message,
		kind=kind,
		enqueue_after_commit=True,
	)


def _text(kind: str) -> str:
	if kind == OVER_LIMIT:
		return (
			f"I can take {intake.MAX_REQUESTS_PER_HOUR} requests an hour, and you have reached that. "
			"I did not read this one. Please send it again in an hour, with my name in it."
		)
	return (
		"I could not start this request. Nothing was saved or sent. "
		"Please send it again, or open Jarvis to see why."
	)


def _is_lost(item) -> bool:
	return isinstance(item, dict) and item.get("kind") == "message_lost"
