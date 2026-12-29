"""What a chat started from WhatsApp may do: read a few things, and propose ONE draft.

Called at the top of ``api._run_tool``, before every way a write can run without a card
(auto mode, "confirm all", an armed macro). The list says what is allowed, so a tool added
later is refused until someone adds it here.
"""

import frappe

from jarvis.chat.pending_actions._store import (
	CANCELLED,
	FAILED,
	PENDING,
	SUPERSEDED,
	WHATSAPP,
	_transition,
	lock_conversation,
)
from jarvis.exceptions import InvalidArgumentError, JarvisError
from jarvis.whatsapp.assistant import card, chat

DRAFTS = ("Sales Invoice", "Sales Order", "Quotation")
PROPOSE = "create_doc"
READS = frozenset(
	{
		"get_schema",
		"get_doc",
		"get_list",
		"get_my_access",
		"get_creation_context",
		"resolve_links",
		"get_stock_balance",
		"get_customer_outstanding",
		"get_party_dashboard_info",
		"get_exchange_rate",
		"get_fiscal_year",
		"get_conversation_history",
		"find_skills",
		"get_skill",
		"read_wiki",
	}
)
_LIMIT = (
	"This chat came from WhatsApp. It can only propose one draft Sales Invoice, Sales Order or "
	"Quotation with create_doc. Nothing was done. Tell the user to do anything else in another chat."
)
# The model previews before it creates. Told only "not allowed", it gives up on the whole request.
_NO_PREVIEW = (
	"No preview is needed in this chat. Call create_doc now with the same doctype and values: it runs "
	"the same check, saves nothing, and puts the draft on the Approval Board."
)
_OFF = (
	"{0} is off in a chat from WhatsApp and did nothing, but the request can go on. Look records up with get_list or "
	"get_doc, then propose the one draft Sales Invoice, Sales Order or Quotation with create_doc. Tell "
	"the user to use another chat only for work that is not such a draft."
)
_WAITS = (
	"This request already has a draft on the Approval Board. Nothing more was added. "
	"End your turn; the user decides there, or writes here to change it."
)
_HELD = (
	"The draft waits on the Approval Board with a WhatsApp reply that Jarvis wrote. Nothing is "
	"saved or sent until the user approves it there. Say so in one line and end your turn."
)
_HUMAN = ("human", "board_answer")
INBOUND_DT = "Jarvis WhatsApp Inbound"


def refusal(tool: str) -> dict | None:
	"""The refusal for a tool this chat may not use."""
	if tool == PROPOSE or tool in READS:
		return None
	return _error("PermissionDeniedError", _NO_PREVIEW if tool == "preview_doc" else _OFF.format(tool))


def propose(args, conversation: str) -> dict:
	"""Check the draft in a trial run and put it on the board. Saves nothing in ERP."""
	from jarvis import api

	owner = frappe.db.get_value(chat.CONV, conversation, "owner")
	if frappe.session.user != owner:
		return _error("PermissionDeniedError", _LIMIT)
	try:
		call = _one_draft(args)
		number = _reply_number(conversation, owner)
		preview = api._run_preview(PROPOSE, call)
		shown = card.build(call, preview, number)
	except (JarvisError, frappe.PermissionError, frappe.ValidationError, frappe.DuplicateEntryError) as e:
		frappe.clear_messages()
		return api._preview_error(e)
	name, replaced = _park(call, shown, conversation, owner)
	if not name:
		return _error("ConfirmationPendingError", _WAITS)
	_after_park(shown, conversation, owner, replaced)
	return {
		"ok": True,
		"data": {"status": "pending_confirmation", "held_for": "approval_board", "note": _HELD},
	}


def _one_draft(proposal) -> dict:
	proposal = proposal if isinstance(proposal, dict) else {}
	doctype, values = proposal.get("doctype"), proposal.get("values")
	if doctype not in DRAFTS or proposal.get("docs") is not None:
		raise InvalidArgumentError(_LIMIT)
	if not isinstance(values, dict) or not values:
		raise InvalidArgumentError("values must be a non-empty dict")
	# Only these two reach the tool: every other argument is dropped, not checked.
	return {"doctype": doctype, "values": values}


def _reply_number(conversation: str, owner: str) -> str:
	number = frappe.db.get_value(INBOUND_DT, {"conversation": conversation, "user": owner}, "whatsapp_user")
	if not number:
		raise InvalidArgumentError(
			"The WhatsApp message behind this chat is gone. Ask the user to write again."
		)
	return number


def _park(call: dict, shown: dict, conversation: str, owner: str) -> tuple[str | None, list[str]]:
	from jarvis.chat.pending_actions import park

	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- the lock must open a fresh transaction
	lock_conversation(conversation)
	stale = _replaceable(conversation)
	if stale is None:
		frappe.db.rollback()
		return None, []
	for name in stale:
		if _transition(name, [PENDING], SUPERSEDED, reason_code="superseded") != "ok":
			frappe.db.rollback()
			return None, []
	name = park(
		kind=WHATSAPP,
		owner_user=owner,
		exec_user=owner,
		tool=PROPOSE,
		args=call,
		card=shown,
		summary=card.headline(shown),
		conversation=conversation,
		locked=True,
	)
	return name, stale


def _replaceable(conversation: str) -> list[str] | None:
	"""The waiting cards a new proposal replaces, or None when it may not be added: one
	card for each thing a PERSON said. A forwarded text can never swap a card the user is
	reading, and one request cannot fill the board."""
	spoke = _last_human_message(conversation)
	waiting = []
	for row in _cards(conversation):
		if row.status in (FAILED, CANCELLED, SUPERSEDED):
			continue
		if row.status == "Executing" or not spoke or row.creation >= spoke:
			return None
		if row.status == PENDING:
			waiting.append(row.name)
	return waiting


def _cards(conversation: str) -> list:
	action = frappe.qb.DocType("Jarvis Pending Action")
	query = frappe.qb.from_(action).select(action.name, action.status, action.creation)
	return query.where((action.conversation == conversation) & (action.kind == WHATSAPP)).run(as_dict=True)


def _last_human_message(conversation: str):
	return frappe.db.get_value(
		chat.MSG,
		{"conversation": conversation, "role": "user", "origin": ("in", _HUMAN)},
		"creation",
		order_by="creation desc",
	)


def _after_park(shown: dict, conversation: str, owner: str, replaced: list[str]) -> None:
	from jarvis.chat.pending_actions import settle

	for name in replaced:
		settle(name)
	chat.notify(
		owner,
		f"Approval needed: {card.headline(shown)}",
		"A WhatsApp request is ready. Check the draft and the reply on the Approval Board.",
		conversation,
	)


def _error(code: str, message: str) -> dict:
	from jarvis import api

	return api._error(code, message)
