"""The person's decision on a WhatsApp card.

Approve = create the draft, then send the reply on the card once. Reject = nothing saved,
nothing sent.
"""

import frappe

from jarvis.chat.pending_actions import _seal
from jarvis.chat.pending_actions._store import (
	DISCARDED,
	EXECUTED,
	FAILED,
	WHATSAPP,
	claim_settled,
	get_row,
	reseal_card,
)
from jarvis.whatsapp.assistant import card, chat, reply
from jarvis.whatsapp.db import committed


def approve(name: str, text, refuse=None) -> dict:
	"""Run the draft with the reply the person left on the card. ``refuse(row)`` may stop it,
	under the same lock."""
	from jarvis.chat.pending_actions import ArmHook, execute

	wanted = card.checked_reply(text)
	# ``refuse`` runs under the row lock, in the transaction that claims the row: the reply
	# and the claim land together, so two approvals can never mix their texts.
	hook = ArmHook(
		refuse=lambda row: (refuse and refuse(row)) or _set_reply(row, wanted), apply=lambda row: None
	)
	result = execute(name, kind=WHATSAPP, arm=hook)
	if result.get("ok"):
		result["reply_status"] = reply.status_of(name)
	return result


def reject(name: str) -> dict:
	from jarvis.chat.pending_actions import discard

	return discard(name, kind=WHATSAPP)


def on_settled(conversation: str | None, items: list[dict]) -> None:
	"""The kind's continuation. The reply row is saved with the settle, so a second settle
	finds it done; the send itself runs after that commit."""
	for item in items:
		if not claim_settled([item["name"]]):
			continue
		with committed():  # on record before WhatsApp is called
			message, text = _queue_reply(item) if item["status"] == EXECUTED else (None, "")
		_tell_agent(conversation, item)
		if message:
			reply.deliver(message, text)
		elif item["status"] == EXECUTED:
			_tell(item, "The draft was saved, but its reply could not be read, so nothing was sent.")
		elif item["status"] == FAILED and item["reason_code"] in ("interrupted", "partial"):
			_tell(item, "The approval was interrupted. Check whether the draft exists. No reply was sent.")
		elif item["status"] == FAILED and item["late"]:
			_tell(item, "The draft was not created and no reply was sent. Open the chat to try again.")


def _set_reply(row, text: str) -> dict | None:
	try:
		call = _seal.unseal_call(row)
	except _seal.SealError:
		return None  # execute() reports it as tampered
	if card.of(row).get("reply") != text:
		reseal_card(row, args=call["args"], targets=call["targets"], card=card.with_reply(row, text))
	return None


def _queue_reply(item: dict) -> tuple[str | None, str]:
	row = get_row(item["name"])
	try:
		_seal.unseal_call(row)  # the card is what the person approved
	except _seal.SealError:
		return None, ""
	part = card.of(row)
	return reply.queue(item, part), part.get("reply") or ""


def _tell_agent(conversation: str | None, item: dict) -> None:
	"""The model's own memory still says the card waits."""
	from jarvis.chat import agent_notes

	said = {
		EXECUTED: f"the user approved the draft; {item['result_doctype']} {item['result_name']} was created",
		DISCARDED: "the user rejected the draft; nothing was created or sent",
	}.get(item["status"])
	if not (said and conversation):
		return
	try:
		agent_notes.append(conversation, said)
	except Exception:
		chat.log("whatsapp assistant: agent note failed")


def _tell(item: dict, text: str) -> None:
	reply.tell(item["owner_user"], item["conversation"], text)
