"""The end of a turn in a WhatsApp chat: nothing may stop without the user seeing it."""

import frappe
from frappe.query_builder import Order
from frappe.query_builder.functions import Min
from frappe.utils import cint

from jarvis._redis_lock import claim
from jarvis.chat import filebox_cards
from jarvis.chat.live_draft import ACTION_RE
from jarvis.chat.pending_actions._store import DISCARDED, EXECUTED, EXECUTING, PENDING, WHATSAPP
from jarvis.whatsapp.assistant import answer, card, chat

_SENT = "The draft is waiting for you on the Approval Board."
_WORKING = "Sending this draft to the Approval Board."
_UNREADABLE = "The draft could not be read. Say what to change, and Jarvis will try again."
_ONCE_S = 86400  # one turn can end through two paths
_PA = "Jarvis Pending Action"
_TURN = "Jarvis Chat Turn"
_NOT_ENDED = ("queued", "preparing", "ready", "dispatching", "streaming")


def on_turn_end(conversation: str | None, run_id: str | None = None) -> None:
	"""Safe to run twice for one turn. A no-op read for every other chat."""
	if not chat.is_assistant_chat(conversation):
		return
	asked, reply, cards = _of_turn(conversation, run_id) or _guessed(conversation)
	# Text is saved while it streams: a reply still marked as streaming was cut off.
	done = bool(reply and reply.content and not (reply.error or reply.stopped or cint(reply.streaming)))
	if done:
		_card_to_board(conversation, reply.name, reply.content)
	if asked and _came_from_whatsapp(conversation, asked):
		_tell(conversation, asked, reply.name if done else None, cards)


def _of_turn(conversation: str, run_id: str | None):
	"""(request, reply, when its cards were made) of the turn that ended, from the turn itself.
	The next turn may have started already, so the newest rows of the chat can be its rows."""
	turn = run_id and frappe.db.get_value(
		_TURN,
		{"run_id": run_id, "conversation": conversation},
		["seed_message", "assistant_message"],
		as_dict=True,
	)
	asked = _last_message(conversation, name=turn.seed_message) if turn and turn.seed_message else None
	if not asked:
		return None
	reply = _last_message(conversation, name=turn.assistant_message) if turn.assistant_message else None
	# A turn makes its reply row before it can call a tool. Its request can be much older: it
	# may have waited while the turn before it put up a card.
	return asked, reply, (reply.creation if reply else asked.creation, _next_reply_began(conversation, reply))


def _guessed(conversation: str):
	"""For an end that does not name its turn."""
	asked = _asked(conversation)
	reply = _last_message(conversation, role="assistant", seq=(">", asked.seq if asked else 0))
	return asked, reply, (asked.creation if asked else None, None)


def _next_reply_began(conversation: str, reply):
	if not reply:
		return None
	turn, message = frappe.qb.DocType(_TURN), frappe.qb.DocType(chat.MSG)
	return (
		frappe.qb.from_(turn)
		.join(message)
		.on(message.name == turn.assistant_message)
		.select(Min(message.creation))
		.where((turn.conversation == conversation) & (message.seq > reply.seq))
	).run()[0][0]


def _asked(conversation: str):
	"""The user message of the turn that ended. A later one may already wait in the queue."""
	turn, message = frappe.qb.DocType(_TURN), frappe.qb.DocType(chat.MSG)
	name = (
		frappe.qb.from_(message)
		.left_join(turn)
		.on((turn.seed_message == message.name) & turn.state.isin(_NOT_ENDED))
		.select(message.name)
		.where((message.conversation == conversation) & (message.role == "user") & turn.name.isnull())
		.orderby(message.seq, order=Order.desc)
		.limit(1)
	).run()
	return _last_message(conversation, name=name[0][0]) if name else None


def _last_message(conversation: str, **filters):
	return frappe.db.get_value(
		chat.MSG,
		{"conversation": conversation, **filters},
		["name", "content", "error", "stopped", "streaming", "origin", "creation", "seq"],
		order_by="seq desc",
		as_dict=True,
	)


def _came_from_whatsapp(conversation: str, asked) -> bool:
	"""Someone who types in the app reads the answer there. The turn after an approval goes
	where the request came from."""
	if asked.origin == "continuation":
		asked = _last_message(conversation, role="user", origin=("!=", "continuation"))
	return bool(asked and asked.origin == chat.ORIGIN)


def _tell(conversation: str, asked, reply: str | None, cards: tuple) -> None:
	waiting = _card_of(conversation, cards)
	if waiting and waiting.status != PENDING:
		return  # decided before the turn ended: the decision has its own message
	sent = answer.send(conversation, asked.name, waiting.name if waiting else reply)
	if waiting and waiting.kind == WHATSAPP:
		return  # the gate rang when it was parked
	if sent and reply and not waiting:
		return
	if not claim(f"whatsapp_waiting:{asked.name}", _ONCE_S):
		return
	_ring(conversation, waiting, reply)


def _card_of(conversation: str, cards: tuple):
	"""The newest card this turn put up, unless it came to nothing."""
	since, before = cards
	made = [["creation", ">=", since]] + ([["creation", "<", before]] if before else [])
	return frappe.db.get_value(
		_PA,
		[
			["conversation", "=", conversation],
			["status", "in", (PENDING, EXECUTING, EXECUTED, DISCARDED)],
			*made,
		],
		["name", "kind", "status", "summary"],
		order_by="creation desc",
		as_dict=True,
	)


def _ring(conversation: str, waiting, reply: str | None) -> None:
	subject = "Your WhatsApp request is waiting"
	if waiting:
		subject = f"Approval needed: {card.waiting_line(waiting.name)}"
		text = "A WhatsApp request is ready. Check it on the Approval Board."
	elif reply:
		text = "Jarvis answered, but could not send the answer on WhatsApp. Open the chat to read it."
	else:
		text = "Jarvis could not finish it. Open the chat to try again. Nothing was saved or sent."
	chat.notify(frappe.db.get_value(chat.CONV, conversation, "owner"), subject, text, conversation)


def _card_to_board(conversation: str, message: str, content: str) -> None:
	"""The model sometimes ends with a card block instead of the tool call. Run it as that
	call, through the same gate, and leave a line in its place."""
	found = ACTION_RE.search(content)
	if not found:
		return
	claimed = content.replace(found.group(0), _WORKING)
	if not filebox_cards._swap(message, content, claimed):
		return  # a second run of this effect
	try:
		line = _propose(conversation, found.group(0))
	except Exception:
		frappe.db.rollback()
		chat.log("whatsapp assistant: card not read")
		line = _UNREADABLE
	filebox_cards._swap(message, claimed, claimed.replace(_WORKING, line))


def _propose(conversation: str, block: str) -> str:
	from jarvis import api
	from jarvis._session import impersonate

	owner = frappe.db.get_value(chat.CONV, conversation, "owner")
	with impersonate(owner):
		action = filebox_cards.parse_action(block)
		call = filebox_cards.tool_call(action) if action else None
		if not call:
			return _UNREADABLE
		had = _waiting_cards(conversation)
		result = api._run_tool(*call, conversation=conversation)
	# An older card that still waits is not this proposal: it has the old values.
	if result.get("ok") or _waiting_cards(conversation) - had:
		return _SENT
	return f"Not ready yet: {(result.get('error') or {}).get('message') or _UNREADABLE}"


def _waiting_cards(conversation: str) -> set[str]:
	filters = {"conversation": conversation, "kind": WHATSAPP, "status": ("in", (PENDING, EXECUTING))}
	return set(frappe.get_all(_PA, filters=filters, pluck="name"))
