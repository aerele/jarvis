"""What the person approves: the draft in full, and the exact WhatsApp reply.

Jarvis writes the reply from the trial-run document, never the model: text that leaves the
site cannot carry words a forwarded message put in the model's mouth.
"""

import json

import frappe
from frappe import _
from frappe.utils import flt, fmt_money

from jarvis.exceptions import InvalidArgumentError

KEY = "whatsapp"
MAX_REPLY = 4096
_REPLY_ITEMS = 10
_MAX_NAME = 80


def build(call: dict, preview: dict, number: str) -> dict:
	"""The board card. Raises InvalidArgumentError when it cannot be shown in full."""
	from jarvis.chat import confirm_card

	# "sensitive" only asks for the full view: no value is cut and hidden characters show.
	shown = confirm_card.build_card("create_doc", call, {**preview, "risk": "sensitive"})
	if not isinstance(shown, dict) or confirm_card.too_large(shown, call):
		raise InvalidArgumentError("This draft is too large to show in full. Propose a smaller one.")
	summary = _summary(call["doctype"], preview.get("would") or {})
	shown[KEY] = {**summary, "to": number, "reply": _reply(call["doctype"], summary)}
	return shown


def headline(shown: dict) -> str:
	return f"{shown['doctype']} for {shown[KEY]['party']}"


def of(row) -> dict:
	"""The WhatsApp part of a stored card ({} when it has none)."""
	try:
		shown = json.loads(row.card or "{}")
	except ValueError:
		return {}
	part = shown.get(KEY) if isinstance(shown, dict) else None
	return part if isinstance(part, dict) else {}


def with_reply(row, text: str) -> dict:
	"""The whole stored card with another reply."""
	shown = json.loads(row.card)
	shown[KEY] = {**shown[KEY], "reply": text}
	return shown


def checked_reply(text) -> str:
	"""The reply as it will be sent. Raises ValidationError for one WhatsApp would refuse."""
	clean = str(text or "").strip()
	if not clean:
		frappe.throw(_("Write a reply, or reject the draft."))
	if len(clean) > MAX_REPLY:
		frappe.throw(_("The reply is too long. WhatsApp allows {0} characters.").format(MAX_REPLY))
	return clean


def _summary(doctype: str, would: dict) -> dict:
	currency = would.get("currency")
	# A Quotation names its party in party_name; the other two in customer.
	party = would.get("customer_name") or would.get("customer") or would.get("party_name") or ""
	return {
		"party": str(party),
		"party_id": str(would.get("customer") or would.get("party_name") or ""),
		"items": [_item(row, currency) for row in would.get("items") or [] if isinstance(row, dict)],
		"total": _money(would.get("rounded_total") or would.get("grand_total"), currency),
	}


def _item(row: dict, currency) -> dict:
	return {
		"item": str(row.get("item_name") or row.get("item_code") or ""),
		"item_code": str(row.get("item_code") or ""),
		"qty": f"{flt(row.get('qty')):g} {row.get('uom') or ''}".strip(),
		"rate": _money(row.get("rate"), currency),
		"amount": _money(row.get("amount"), currency),
	}


def _money(value, currency) -> str:
	return "" if value is None else fmt_money(value, currency=currency)


def _reply(doctype: str, summary: dict) -> str:
	lines = [_("Draft {0} prepared for {1}.").format(_(doctype), _short(summary["party"]))]
	lines += [f"- {_short(i['item'])}: {i['qty']} x {i['rate']}" for i in summary["items"][:_REPLY_ITEMS]]
	more = len(summary["items"]) - _REPLY_ITEMS
	if more > 0:
		lines.append(_("and {0} more").format(more))
	if summary["total"]:
		lines.append(_("Total: {0}").format(summary["total"]))
	lines.append(_("It is a draft and is not submitted yet."))
	return "\n".join(lines)


def _short(text: str) -> str:
	return text if len(text) <= _MAX_NAME else text[: _MAX_NAME - 1] + "…"
