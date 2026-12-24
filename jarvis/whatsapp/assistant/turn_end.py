"""The end of a turn in a WhatsApp chat: nothing may stop without the user seeing it."""

import frappe

from jarvis._redis_lock import claim
from jarvis.chat import filebox_cards
from jarvis.chat.live_draft import ACTION_RE
from jarvis.chat.pending_actions._store import DISCARDED, EXECUTED, EXECUTING, PENDING, WHATSAPP
from jarvis.whatsapp.assistant import chat

_SENT = "The draft is waiting for you on the Approval Board."
_WORKING = "Sending this draft to the Approval Board."
_UNREADABLE = "The draft could not be read. Say what to change, and Jarvis will try again."
_ONCE_S = 86400  # one turn can end through two paths


def on_turn_end(conversation: str | None) -> None:
	"""Safe to run twice for one turn. A no-op read for every other chat."""
	if not chat.is_assistant_chat(conversation):
		return
	reply = _last_reply(conversation)
	done = bool(reply and reply.content and not (reply.error or reply.stopped))
	if done:
		_card_to_board(conversation, reply.name, reply.content)
	if not _has_card(conversation, (PENDING, EXECUTING, EXECUTED, DISCARDED)):
		_say_waiting(conversation, done)


def _last_reply(conversation: str):
	return frappe.db.get_value(
		chat.MSG,
		{"conversation": conversation, "role": "assistant"},
		["name", "content", "error", "stopped"],
		order_by="seq desc",
		as_dict=True,
	)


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
		result = api._run_tool(*call, conversation=conversation)
	if result.get("ok") or _has_card(conversation, (PENDING, EXECUTING)):
		return _SENT
	return f"Not ready yet: {(result.get('error') or {}).get('message') or _UNREADABLE}"


def _has_card(conversation: str, statuses: tuple) -> bool:
	filters = {"conversation": conversation, "kind": WHATSAPP, "status": ("in", statuses)}
	return bool(frappe.db.exists("Jarvis Pending Action", filters))


def _say_waiting(conversation: str, done: bool) -> None:
	"""Only for the turn the WhatsApp message started: later, the user is in the chat."""
	asked = frappe.db.get_value(
		chat.MSG,
		{"conversation": conversation, "role": "user"},
		["name", "origin"],
		order_by="seq desc",
		as_dict=True,
	)
	if not asked or asked.origin != chat.ORIGIN or not claim(f"whatsapp_waiting:{asked.name}", _ONCE_S):
		return
	owner = frappe.db.get_value(chat.CONV, conversation, "owner")
	if done:
		text = "Jarvis needs an answer from you before it can prepare the draft."
	else:
		text = "Jarvis could not finish it. Open the chat to try again. Nothing was saved or sent."
	chat.notify(owner, "Your WhatsApp request is waiting", text, conversation)
