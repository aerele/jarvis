"""What a chat started from WhatsApp may do: read what the user may read, and propose changes.

It is Jarvis on another channel, with one rule on top: nothing is written or sent before the
user approves its card, whatever else would skip one (auto mode, "confirm all", an armed macro).
Called at the top of ``api._run_tool``. A sales draft gets its own card, with the WhatsApp reply
on it. Every other change takes the ordinary card of a chat. READS is a list, so a tool added
later is refused until someone adds it here. ``query_report`` is not on it: it reads a stored
report with SQL, where ``privacy`` cannot tell which column a value came from.
"""

import frappe
from frappe.query_builder import Order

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
		"compute",
		"describe_customizations",
		"find_skills",
		"get_balance_on",
		"get_comments",
		"get_conversation_history",
		"get_creation_context",
		"get_customer_outstanding",
		"get_doc",
		"get_employee_shift",
		"get_exchange_rate",
		"get_file_pages",
		"get_fiscal_year",
		"get_gstr1_summary",
		"get_holidays_for_employee",
		"get_itemised_tax_breakup",
		"get_leave_balance_on",
		"get_leave_details",
		"get_leaves_for_period",
		"get_linked_docs",
		"get_list",
		"get_my_access",
		"get_naming_series_preview",
		"get_party_dashboard_info",
		"get_report_filters",
		"get_schema",
		"get_skill",
		"get_stock_balance",
		"get_submitted_linked_docs",
		"get_valuation_rate",
		"get_workflow_transitions",
		"list_app_modules",
		"list_connector_actions",
		"preview_landed_cost_voucher",
		"query",
		"query_file",
		"read_app_source",
		"read_file",
		"read_wiki",
		"recall",
		"resolve_links",
		"run_report",
		"scan_barcode",
		"summarize_dataset",
		"validate_script",
	}
)
_NOT_YOURS = "This chat belongs to someone else. Nothing was done."
_LIMIT = "Propose one Sales Invoice, Sales Order or Quotation, with values. Nothing was done."
# The model previews before it creates. Told only "not allowed", it gives up on the whole request.
_NO_PREVIEW = (
	"No preview is needed in this chat. Call create_doc now with the same doctype and values: it runs "
	"the same check, saves nothing, and puts the draft on the Approval Board."
)
_OFF = (
	"{0} is off in a chat from WhatsApp and did nothing, but the request can go on. Look records up with "
	"the read tools, and propose a change with its own tool, such as create_doc or update_doc: the user "
	"approves it before it runs. If only {0} can do it, tell the user to ask in another Jarvis chat."
)
_WAITS = (
	"This request already has a draft on the Approval Board. Nothing more was added. "
	"End your turn; the user decides there, or writes here to change it."
)
_HELD = (
	"The draft waits on the Approval Board with a WhatsApp reply that Jarvis wrote. Nothing is "
	"saved or sent until the user approves it there. Say so in one line and end your turn."
)
_HUMAN = ("human", "board_answer", chat.ORIGIN)  # a WhatsApp request always holds the user's own words
INBOUND_DT = "Jarvis WhatsApp Inbound"


def refusal(tool: str) -> dict | None:
	"""The refusal for a tool this chat may not use. A write that never asks for approval
	(an export, a saved memory) is one: here nothing may be written without it."""
	from jarvis.api import _GATED_WRITES

	if tool in READS or tool in _GATED_WRITES:
		return None
	return _error("PermissionDeniedError", _NO_PREVIEW if tool == "preview_doc" else _OFF.format(tool))


def write(tool: str, args, conversation: str) -> dict | None:
	"""The answer to a write, or None to let the ordinary card take it."""
	if frappe.session.user != frappe.db.get_value(chat.CONV, conversation, "owner"):
		return _error("PermissionDeniedError", _NOT_YOURS)
	return propose(args, conversation) if tool == PROPOSE and _is_sales_draft(args) else None


def propose(args, conversation: str) -> dict:
	"""Check the draft in a trial run and put it on the board. Saves nothing in ERP."""
	from jarvis import api

	owner = frappe.session.user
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


def _is_sales_draft(proposal) -> bool:
	return isinstance(proposal, dict) and proposal.get("doctype") in DRAFTS and proposal.get("docs") is None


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
	# A request can wait while the turn before it puts up a card. That card is not its own, so
	# the turn's start counts when there is one, not when the person wrote.
	began, by_person = _running_turn(conversation)
	if not (began and by_person):
		began = _last_human_message(conversation)
	waiting = []
	for row in _cards(conversation):
		if row.status in (FAILED, CANCELLED, SUPERSEDED):
			continue
		if row.status == "Executing" or not began or row.creation >= began:
			return None
		if row.status == PENDING:
			if not by_person:
				return None  # Jarvis went on by itself: nobody asked to replace this card
			waiting.append(row.name)
	return waiting


def _cards(conversation: str) -> list:
	action = frappe.qb.DocType("Jarvis Pending Action")
	query = frappe.qb.from_(action).select(action.name, action.status, action.creation)
	return query.where((action.conversation == conversation) & (action.kind == WHATSAPP)).run(as_dict=True)


def _running_turn(conversation: str) -> tuple:
	"""``(began, by_person)`` of the turn that is calling tools. It began when it made its reply
	row, which is before its first call. With no such turn, the messages alone decide."""
	turn = frappe.qb.DocType("Jarvis Chat Turn")
	answer, asked = frappe.qb.DocType(chat.MSG).as_("answer"), frappe.qb.DocType(chat.MSG).as_("asked")
	found = (
		frappe.qb.from_(turn)
		.join(answer)
		.on(answer.name == turn.assistant_message)
		.left_join(asked)
		.on(asked.name == turn.seed_message)
		.select(answer.creation, asked.origin)
		.where((turn.conversation == conversation) & turn.state.isin(["dispatching", "streaming"]))
		.orderby(answer.creation, order=Order.desc)
		.limit(1)
	).run()
	return (found[0][0], found[0][1] in _HUMAN) if found else (None, True)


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
