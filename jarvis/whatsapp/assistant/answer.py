"""What the person hears on WhatsApp when a turn ends.

The answer goes out without approval, and only to the number that asked. Anything that waits
for approval is announced in Jarvis's own words: the model's may say that it is done. The text
is not stored on the message row, which more people can read than the chat.
"""

import re

import frappe
from frappe.utils import cint

from jarvis.chat.pending_actions._store import PENDING
from jarvis.whatsapp.assistant import buttons, card, chat, privacy, reply
from jarvis.whatsapp.db import committed

INBOUND_DT = "Jarvis WhatsApp Inbound"
SETTINGS_DT = "Jarvis WhatsApp Settings"
FAILED_TEXT = "I could not finish this. Please send it again, or open the chat in Jarvis."
_WAITS = "This is waiting for your approval in Jarvis: {0}\nNothing is saved or sent until you approve it."
_OPEN = "The answer is in your Jarvis chat. Open Jarvis to see it."
_MORE = "\n\nThe rest is in your Jarvis chat."
_MAX_INPUT = 20000

_CHAT_BLOCK = re.compile(r"```jarvis-[^\n]*\n.*?(?:```|\Z)", re.S)
_IMAGE = re.compile(r"!\[[^\]\n]{0,200}\]\([^)\n]{0,2000}\)")
_LINK = re.compile(r"\[([^\]\n]{1,200})\]\([^)\n]{0,2000}\)")
_BOLD = re.compile(r"(\*\*|__)([^*_\n]{1,500})\1")
_HEADING = re.compile(r"^#{1,6} +(.+)$", re.M)
_RULE_ROW = re.compile(r"^[ \t]*\|?[ \t:|-]*-{2,}[ \t:|-]*$\n?", re.M)
_TABLE_ROW = re.compile(r"^[ \t]*\|(.+)\|[ \t]*$", re.M)
_BULLET = re.compile(r"^([ \t]*)\* +", re.M)


def send(conversation: str, asked: str, source: str | None) -> bool:
	"""Queue the answer to the user message ``asked``: at most one, however often its turn
	ends. ``source`` is the row that holds the text, None for a turn that failed. False when
	it cannot go out, so the caller tells the user in Jarvis."""
	owner = frappe.db.get_value(chat.CONV, conversation, "owner")
	number = frappe.db.get_value(INBOUND_DT, {"conversation": conversation, "user": owner}, "whatsapp_user")
	if not (number and _assistant_on() and reply.still_theirs(number, owner)):
		return False
	if reply.answered(asked):
		return True
	with committed():
		message = reply.queue_answer(asked, conversation=conversation, to=number, owner=owner)
		_later(message, source)
	return True


def _later(message: str, source: str | None) -> None:
	frappe.enqueue(
		"jarvis.whatsapp.assistant.answer.deliver",
		queue="short",
		message=message,
		source=source,
		enqueue_after_commit=True,
	)


def deliver(message: str, source: str | None) -> None:
	"""The job: one call to WhatsApp, away from the turn that is ending."""
	if _assistant_on():
		text, choices = _content(source)
		if choices:
			buttons.sent_with(message, source)
		reply.deliver(message, privacy.mask(text), choices)
	else:
		reply.fail(message, "AssistantOff")


def card_line(name: str) -> str:
	summary = frappe.db.get_value(reply.PA, name, "summary") or ""
	return _WAITS.format(card.one_line(summary) or "a change")


def for_phone(content: str) -> str:
	"""Chat text as WhatsApp shows it: its own bold, and no tables, links or chat blocks."""
	text = _CHAT_BLOCK.sub("", str(content or "")[:_MAX_INPUT].replace("\r\n", "\n"))
	text = _LINK.sub(r"\1", _IMAGE.sub("", text))
	text = _HEADING.sub(lambda m: f"*{m[1].replace('*', '').strip()}*", _BOLD.sub(r"*\2*", text))
	text = _TABLE_ROW.sub(lambda m: " | ".join(c.strip() for c in m[1].split("|")), _RULE_ROW.sub("", text))
	text = _BULLET.sub(r"\1- ", text)
	text = "".join(c for c in text if c in "\n\t" or card.shows(c))
	text = re.sub(r"\n{3,}", "\n\n", text).strip()
	# Before the cut: a hidden number takes more room than the number, and WhatsApp refuses a
	# text over its limit. A cut could also leave half a number, which nothing would hide.
	text = privacy.mask(text)
	if len(text) > card.MAX_REPLY:
		text = text[: card.MAX_REPLY - len(_MORE)].rstrip() + _MORE
	return text


def _content(source: str | None) -> tuple[str, list[dict] | None]:
	"""The text, and the buttons under it when a waiting draft may be decided there."""
	if not source:
		return FAILED_TEXT, None
	if frappe.db.get_value(reply.PA, source, "status") == PENDING:
		return buttons.offer(source) or (card_line(source), None)
	return for_phone(frappe.db.get_value(chat.MSG, source, "content")) or _OPEN, None


def _assistant_on() -> bool:
	return bool(cint(frappe.db.get_single_value(SETTINGS_DT, "assistant_enabled")))
