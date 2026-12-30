"""From stored WhatsApp messages to a chat.

After every pull, each sender with New messages gets one job. It looks again until the
sender is quiet, so several forwards and "Priya, draft this" become ONE request, then sends it to a
chat: the one the person is in, or a new one. The messages turn Handled in the transaction
that saves the chat message, so each one is sent at most once, whatever runs twice or dies
half way.
"""

import time

import frappe
from frappe.query_builder.functions import Count
from frappe.utils import add_to_date, cint, now_datetime

from jarvis._redis_lock import redis_lock
from jarvis.whatsapp import queue, senders, sync
from jarvis.whatsapp.assistant import chat, names, prompt, reply, taps
from jarvis.whatsapp.db import committed

INBOUND_DT = "Jarvis WhatsApp Inbound"
USER_DT = "Jarvis WhatsApp User"
SETTINGS_DT = "Jarvis WhatsApp Settings"
CONTEXT_MIN = 15
CONTINUE_MIN = 6 * 60
NO_NAME_MIN = 10
SETTLE_S = 10
MAX_WAIT_S = 30
LOCK_WAIT_S = 5
STEP_S = 1  # the longest a worker is held just to wait
_WAIT = "wait"
MAX_REQUESTS_PER_HOUR = 30
MAX_ATTEMPTS = 5
RETRY_EVERY_S = 50  # a little less than the minute between two runs of the cron
_MAX_ROWS = 200
_TEXT_ONLY = "Jarvis can only read text messages from WhatsApp for now. Send it again as text."
_NO_EDITS = "Jarvis does not read changes to a WhatsApp message. Send the change as a new message."


def queue_waiting() -> None:
	"""One job per sender with New messages, unless one still waits to start."""
	taps.queue_waiting()
	for number in _waiting_senders():
		_queue(number)


def handle_sender(number: str) -> None:
	"""One look. Chat runs on the same workers, so a sender who is still writing is not waited
	for here: ``wait_for_quiet`` does that for the whole site."""
	queue.started(_mark(number))
	with redis_lock(_lock_name(number), timeout_s=240, blocking_timeout_s=LOCK_WAIT_S) as got:
		ready = got and _settled(number)
		if ready:
			_handle_all(number)
	if not ready:
		_since(number)  # another job held the lock, and its look ended the wait
		_queue_wait()


def wait_for_quiet() -> None:
	"""One wait for all senders of the site. With a wait each, ten people who write at the same
	time held every worker, and chat waited behind them."""
	left = [_left_s(n) for n in _unsettled()]
	if left:
		time.sleep(min(STEP_S, max(0.2, min(left))))
	# Given back after the sleep, or a second wait could start beside this one and never end
	# before it. The look below still sees whoever was turned away meanwhile.
	queue.started(_WAIT)
	frappe.db.rollback()  # see what was stored during the sleep
	still_writing = False
	for number in _unsettled():
		if _left_s(number) > 0:
			still_writing = True
		else:
			_queue(number)
	if still_writing:
		_queue_wait()


def _queue_wait() -> None:
	queue.enqueue_once(_WAIT, "jarvis.whatsapp.assistant.intake.wait_for_quiet", queue="short")


def _queue(number: str) -> None:
	# short, as chat: every cron job of the bench runs on default, and a person waits here.
	queue.enqueue_once(
		_mark(number), "jarvis.whatsapp.assistant.intake.handle_sender", queue="short", number=number
	)


def _handle_all(number: str) -> None:
	rows = _new_rows(number)
	user = usable_user(number)
	if not user:
		return _ignore(rows)
	_ignore([r for r in rows if r.user != user])  # the number was linked to someone else
	rows = [r for r in rows if r.user == user]
	requests, rest = split(rows, names.assistant_names())
	for request in requests:
		_handle(number, user, request)
	_leftovers(number, user, rest)


def split(rows: list, wanted: list[str]) -> tuple[list[list], list]:
	"""``(requests, rest)``. A request is a message that names the assistant or replies to one
	of its messages, with what the sender sent in the 15 minutes before it. What follows the
	last one belongs to it: people also forward after they ask. While the two are talking, no
	name is needed: all that waits is then one request."""
	requests, current = [], []
	for row in rows:
		current.append(row)
		if _is_trigger(row, wanted):
			requests.append(current)
			current = []
	if requests:
		requests[-1].extend(current)
	elif any(_goes_on(r) for r in current):
		requests = [current]
	else:
		return [], current
	rest = []
	for request in requests:
		since = add_to_date(_asked_at(request, wanted), minutes=-CONTEXT_MIN)
		rest += [r for r in request if r.received_at < since]
		request[:] = [r for r in request if r.received_at >= since]
	return requests, rest


def _is_trigger(row, wanted: list[str]) -> bool:
	# A forwarded text never triggers: someone else wrote it.
	if row.message_type != "text" or cint(row.forwarded):
		return False
	return bool(row.get("replied_chat")) or names.mentions(row.text, wanted)


def _goes_on(row) -> bool:
	return row.message_type == "text" and not cint(row.forwarded) and bool(row.get("talking"))


def _asked_at(request: list, wanted: list[str]):
	named = next((r for r in request if _is_trigger(r, wanted)), None)
	return (named or next(r for r in request if _goes_on(r))).received_at


def _handle(number: str, user: str, request: list) -> None:
	texts = [r for r in request if r.message_type == "text"]
	others = [r for r in request if r.message_type != "text"]
	if frappe.cache().get_value(_rest_key(request), expires=True):
		return  # it failed a moment ago, and only other people's messages brought us here
	if _over_limit(user):
		return _refuse_over_limit(number, user, request)
	conversation, reason = _start(user, texts, _open_chat(number, user, texts))
	if conversation:
		if others:
			_text_only(conversation, others)
	elif reason:
		_retry_or_give_up(number, user, request, reason)


def _open_chat(number: str, user: str, rows: list) -> str | None:
	"""The chat this request goes on in: the one it replies to, else the one the person
	used in the last six hours."""
	replied = next((r.replied_chat for r in reversed(rows) if r.get("replied_chat")), None)
	name = replied or _recent_chat(number, user, CONTINUE_MIN)
	open_chat = {"name": name, "owner": user, "status": ("!=", "Archived"), chat.FLAG: 1}
	return frappe.db.get_value(chat.CONV, open_chat) if name else None


def _start(user: str, rows: list, conversation: str | None = None) -> tuple[str | None, str]:
	"""``(conversation, reason)``. No conversation and no reason: another worker has them."""
	from jarvis._session import impersonate
	from jarvis.chat.api import SEND_CLAIM_FLAG, send_message
	from jarvis.permissions import delegated_send, message_origin

	kept = prompt.newest(rows)
	created = not conversation
	conversation = conversation or chat.create(user, f"WhatsApp: {_title(kept)}")
	before = frappe.flags.get(SEND_CLAIM_FLAG)
	frappe.flags[SEND_CLAIM_FLAG] = lambda: _claim(rows, conversation)
	try:
		# delegated: a chat deleted meanwhile must raise, not move the text to a new chat.
		with impersonate(user), delegated_send(), message_origin(chat.ORIGIN):
			sent = send_message(conversation=conversation, message=prompt.visible_text(kept), background=1)
	except Exception:
		frappe.db.rollback()
		chat.log("whatsapp assistant: chat not started")
		sent = {"ok": False, "reason": "Something went wrong."}
	finally:
		frappe.flags[SEND_CLAIM_FLAG] = before
	if _started(rows, conversation):
		return conversation, ""
	_release(rows, conversation)
	if created:
		chat.drop(conversation)
	reason = str(sent.get("reason") or "Something went wrong.")
	return None, "" if reason == "already_claimed" else reason


def _started(rows: list, conversation: str) -> bool:
	"""The chat holds this request. An error after that is no reason to start again: the
	stale scan runs a message whose turn was lost."""
	message = frappe.db.get_value(
		INBOUND_DT, {"name": rows[0].name, "conversation": conversation}, "request_message"
	)
	return bool(message and frappe.db.exists(chat.MSG, message))


def _release(rows: list, conversation: str) -> None:
	"""A full queue removes the chat's message again after the claim, so nothing ran. Only
	this request's rows: the chat may hold earlier ones."""
	with committed():
		frappe.db.sql(
			"UPDATE `tabJarvis WhatsApp Inbound` SET state='New', conversation=NULL, request_message=NULL"
			" WHERE name IN %(n)s AND conversation=%(c)s",
			{"n": tuple(r.name for r in rows), "c": conversation},
		)


def _claim(rows: list, conversation: str) -> bool:
	"""All or nothing: the caller rolls back when one of them was taken. It runs in the
	transaction that inserted the chat message, so the newest one is this request's."""
	from jarvis.chat.pending_actions._store import rowcount

	message = frappe.db.get_value(
		chat.MSG, {"conversation": conversation, "role": "user"}, "name", order_by="seq desc"
	)
	frappe.db.sql(
		"UPDATE `tabJarvis WhatsApp Inbound` SET state='Handled', conversation=%(c)s,"
		" request_message=%(m)s, modified=%(now)s WHERE name IN %(n)s AND state='New'",
		{"c": conversation, "m": message, "n": tuple(r.name for r in rows), "now": now_datetime()},
	)
	return rowcount() == len(rows)


def _title(rows: list) -> str:
	own = next((r.text for r in rows if not cint(r.forwarded)), "")
	return " ".join(str(own).split())[:60]


def _settled(number: str) -> bool:
	"""True once the sender has been quiet for SETTLE_S and admin holds nothing newer, or after
	MAX_WAIT_S in all."""
	late = time.time() - _since(number) >= MAX_WAIT_S
	if not late and _quiet_s(number) < SETTLE_S:
		return False
	before = _newest_name(number)
	sync.pull()
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- see rows stored since
	if not late and _newest_name(number) != before:
		return False
	frappe.cache().delete_value(_since_key(number))
	return True


def _since(number: str) -> float:
	"""When the first look at this sender's messages was. Set until they are settled."""
	since = frappe.cache().get_value(_since_key(number), expires=True)
	if not since:
		since = time.time()
		frappe.cache().set_value(_since_key(number), since, expires_in_sec=2 * MAX_WAIT_S)
	return since


def _since_key(number: str) -> str:
	return f"jarvis:whatsapp:assistant_since:{number}"


def _unsettled() -> list[str]:
	"""Not everyone with New messages: one without a request can stay New for 15 minutes."""
	return [n for n in _waiting_senders() if frappe.cache().get_value(_since_key(n), expires=True)]


def _left_s(number: str) -> float:
	"""Seconds until the next look at this sender can handle their messages."""
	return min(SETTLE_S - _quiet_s(number), MAX_WAIT_S - (time.time() - _since(number)))


def _quiet_s(number: str) -> float:
	last = frappe.db.get_value(INBOUND_DT, _waiting(number), "creation", order_by="creation desc")
	return (now_datetime() - last).total_seconds() if last else SETTLE_S


def _newest_name(number: str) -> str | None:
	return frappe.db.get_value(INBOUND_DT, _waiting(number), "name", order_by="creation desc")


def _waiting(number: str | None = None) -> dict:
	"""New messages. A tapped button is not one: ``taps`` has those."""
	filters = {"state": "New", "message_type": ("!=", taps.TYPE)}
	return {**filters, "whatsapp_user": number} if number else filters


def _mark(number: str) -> str:
	return f"sender:{number}"


def _lock_name(number: str) -> str:
	return f"whatsapp_assistant:{frappe.local.site}:{number}"  # a lock key has no site of its own


def _waiting_senders() -> list[str]:
	if not (chat.flag_ready() and cint(frappe.db.get_single_value(SETTINGS_DT, "assistant_enabled"))):
		return []
	return frappe.get_all(INBOUND_DT, filters=_waiting(), pluck="whatsapp_user", distinct=True)


def _new_rows(number: str) -> list:
	rows = frappe.get_all(
		INBOUND_DT,
		filters=_waiting(number),
		fields=["name", "user", "text", "message_type", "forwarded", "received_at", "reply_to"],
		order_by="received_at asc, creation asc",
		limit=_MAX_ROWS,
	)
	chats = reply.chats_of([r.reply_to for r in rows if r.reply_to], number)
	talked = _talked_at(number, rows)
	for row in rows:
		row.replied_chat = chats.get(row.reply_to)
		since = add_to_date(row.received_at, minutes=-NO_NAME_MIN)
		row.talking = any(since <= at <= row.received_at for at in talked)
	return rows


def _talked_at(number: str, rows: list) -> list:
	"""When this person last asked the assistant something or got a message from it."""
	if not rows:
		return []
	since = add_to_date(rows[0].received_at, minutes=-NO_NAME_MIN)
	asked = {
		"whatsapp_user": number,
		"user": rows[-1].user,
		"state": "Handled",
		"received_at": (">=", since),
	}
	return frappe.get_all(INBOUND_DT, filters=asked, pluck="received_at") + reply.sent_since(number, since)


def usable_user(number: str) -> str | None:
	"""The linked user when everything still allows a run, checked now, not when stored."""
	row = frappe.db.get_value(USER_DT, number, ["user", "enabled", "verified"], as_dict=True)
	if not (row and cint(row.enabled) and cint(row.verified)):
		return None
	if not cint(frappe.db.get_single_value(SETTINGS_DT, "assistant_enabled")):
		return None
	return row.user if senders.is_linkable(row.user) else None


def _leftovers(number: str, user: str, rows: list) -> None:
	"""Messages without a request: a photo sent just after one is answered, the rest wait
	for a request until they are too old to belong to it."""
	media = [r for r in rows if r.message_type != "text"]
	recent = _recent_chat(number, user, CONTEXT_MIN) if media else None
	if recent:
		_text_only(recent, media)
		rows = [r for r in rows if r.message_type == "text"]
	too_old = add_to_date(now_datetime(), minutes=-CONTEXT_MIN)
	_ignore([r for r in rows if r.received_at < too_old])


def _recent_chat(number: str, user: str, minutes: int) -> str | None:
	since = add_to_date(now_datetime(), minutes=-minutes)
	filters = {"whatsapp_user": number, "user": user, "state": "Handled", "received_at": (">=", since)}
	return frappe.db.get_value(INBOUND_DT, filters, "conversation", order_by="received_at desc")


def _text_only(conversation: str, rows: list) -> None:
	_ignore(rows)
	owner = frappe.db.get_value(chat.CONV, conversation, "owner")
	if not owner:
		return
	edits = [r for r in rows if r.message_type == "edit"]
	if edits:
		chat.notify(owner, "WhatsApp message not read", _NO_EDITS, conversation)
	if len(edits) < len(rows):
		chat.notify(owner, "WhatsApp message not read", _TEXT_ONLY, conversation)


def _ignore(rows: list) -> None:
	"""Nothing reads these again, so their text goes now, not after the retention time."""
	with committed():  # one job, many requests
		if rows:
			frappe.db.set_value(
				INBOUND_DT, {"name": ("in", [r.name for r in rows]), "state": "New"}, senders.IGNORED
			)


def _over_limit(user: str) -> bool:
	"""Counted on the stored messages: the user cannot delete those, but can delete a chat."""
	inbound = frappe.qb.DocType(INBOUND_DT)
	started = (
		frappe.qb.from_(inbound)
		.select(Count(inbound.request_message).distinct())
		.where((inbound.user == user) & (inbound.state == "Handled"))
		.where(inbound.modified >= add_to_date(now_datetime(), hours=-1))
	).run()[0][0]
	return started >= MAX_REQUESTS_PER_HOUR


def _refuse_over_limit(number: str, user: str, request: list) -> None:
	from jarvis.whatsapp.assistant import notices

	key = f"jarvis:whatsapp:assistant_limit:{user}"
<<<<<<< HEAD
<<<<<<< HEAD
	if frappe.cache().get_value(key, expires=True):
		return
=======
	if frappe.cache().get_value(key):
=======
	if frappe.cache().get_value(key, expires=True):
>>>>>>> 964f575 (fix(whatsapp): carry the version 15 fixes over from the backports)
		return _ignore(request)
>>>>>>> 672186c (feat(whatsapp): tell people when the assistant did not take their message)
	frappe.cache().set_value(key, 1, expires_in_sec=3600)
	notices.over_limit(number, user, request)
	_ignore(request)
	chat.notify(
		user,
		"Too many WhatsApp requests",
		f"Jarvis takes {MAX_REQUESTS_PER_HOUR} WhatsApp requests an hour. Later ones were not read. "
		"Send them again in an hour.",
	)


def _rest_key(request: list) -> str:
	return f"jarvis:whatsapp:assistant_rest:{request[0].name}"


def _retry_or_give_up(number: str, user: str, request: list, reason: str) -> None:
	"""The messages stay New, so the next minute tries again, a few times. Not sooner: every
	message to the site looks at all who wait, and a busy minute would use up the tries."""
	from jarvis.whatsapp.assistant import notices

	key = f"jarvis:whatsapp:assistant_attempts:{request[0].name}"
	attempts = cint(frappe.cache().get_value(key, expires=True)) + 1
	if attempts < MAX_ATTEMPTS:
		frappe.cache().set_value(key, attempts, expires_in_sec=86400)
		frappe.cache().set_value(_rest_key(request), 1, expires_in_sec=RETRY_EVERY_S)
		return
	notices.not_started(number, user, request)
	_ignore(request)
	chat.notify(user, "WhatsApp request not started", f"{reason} Nothing was saved or sent. Send it again.")
