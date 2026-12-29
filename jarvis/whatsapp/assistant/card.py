"""What the person approves: the draft in full, and the exact WhatsApp reply.

Jarvis writes the reply from the trial-run document, never the model: text that leaves the
site cannot carry words a forwarded message put in the model's mouth.
"""

import json
import unicodedata

import frappe
from frappe import _
from frappe.utils import cint, flt, fmt_money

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
	summary = _summary(preview.get("would") or {})
	reply = _reply(call["doctype"], summary)
	shown[KEY] = {**confirm_card._visible_all(summary), "to": number, "reply": reply}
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
	if text is not None and not isinstance(text, str):
		frappe.throw(_("The reply must be text."))
	clean = (text or "").strip()
	if not clean:
		frappe.throw(_("Write a reply, or reject the draft."))
	if len(clean) > MAX_REPLY:
		frappe.throw(_("The reply is too long. WhatsApp allows {0} characters.").format(MAX_REPLY))
	return clean


def _summary(would: dict) -> dict:
	currency = would.get("currency")
	# A Quotation names its party in party_name; the other two in customer.
	party = would.get("customer_name") or would.get("customer") or would.get("party_name") or ""
	return {
		"party": str(party),
		"party_id": str(would.get("customer") or would.get("party_name") or ""),
		"items": [_item(row, currency) for row in would.get("items") or [] if isinstance(row, dict)],
		"charges": _charges(would, currency),
		"total": _money(would.get("rounded_total") or would.get("grand_total"), currency),
	}


def _charges(would: dict, currency) -> list[dict]:
	"""What the total holds besides the lines: ERPNext can add tax from a template that the
	request never named. Nobody may approve a total they cannot add up."""
	# A discount on the net total lowers the tax too. One on the grand total comes off after it.
	on_net = flt(would.get("discount_amount")) and would.get("apply_discount_on") == "Net Total"
	field = "tax_amount_after_discount_amount" if on_net else "tax_amount"
	charges, inside = [], 0.0
	for row in would.get("taxes") or []:
		if not isinstance(row, dict) or not flt(row.get(field)):
			continue
		label = one_line(row.get("description") or row.get("account_head"))
		if cint(row.get("included_in_print_rate")):
			label = _("{0} (already in the prices)").format(label)
			inside += flt(row[field])
		charges.append({"label": label, "amount": row[field]})
	if flt(would.get("discount_amount")):
		charges.append({"label": _("Discount"), "amount": -flt(would["discount_amount"])})
	if flt(would.get("rounding_adjustment")) and would.get("rounded_total"):
		charges.append({"label": _("Rounding"), "amount": would["rounding_adjustment"]})
	items = [flt(row.get("amount")) for row in would.get("items") or [] if isinstance(row, dict)]
	total = flt(would.get("rounded_total") or would.get("grand_total"))
	rest = flt(total - sum(items) - sum(flt(c["amount"]) for c in charges) + inside, 2)
	if items and rest:
		charges.append({"label": _("Other changes"), "amount": rest})
	return [{"label": c["label"], "amount": _money(c["amount"], currency)} for c in charges]


def _item(row: dict, currency) -> dict:
	return {
		"item": str(row.get("item_name") or row.get("item_code") or ""),
		"item_code": str(row.get("item_code") or ""),
		"qty": f"{_qty(row.get('qty'))} {row.get('uom') or ''}".strip(),
		"rate": _money(row.get("rate"), currency),
		"amount": _money(row.get("amount"), currency),
	}


def _qty(value) -> str:
	"""Every digit, with no exponent: the person approves this number."""
	return f"{flt(value):.9f}".rstrip("0").rstrip(".") or "0"


def _money(value, currency) -> str:
	return "" if value is None else fmt_money(value, currency=currency)


def _reply(doctype: str, summary: dict) -> str:
	lines = [_("Draft {0} prepared for {1}.").format(_(doctype), one_line(summary["party"]))]
	lines += [
		f"- {_item_name(n, i['item_code'])}: {one_line(i['qty'])} x {i['rate']}"
		for n, i in enumerate(summary["items"][:_REPLY_ITEMS], 1)
	]
	more = len(summary["items"]) - _REPLY_ITEMS
	if more > 0:
		lines.append(_("and {0} more").format(more))
	lines += [f"{c['label']}: {c['amount']}" for c in summary.get("charges") or []]
	if summary["total"]:
		lines.append(_("Total: {0}").format(summary["total"]))
	lines.append(_("It is a draft and is not submitted yet."))
	return "\n".join(lines)


def _item_name(n: int, code: str) -> str:
	"""From the Item, not from the draft: there the model can write any name it likes."""
	name = frappe.db.get_value("Item", code, "item_name") if code else ""
	return one_line(name or code) or _("Item {0}").format(n)


def waiting_line(name: str) -> str:
	"""What waits, for its owner. The stored summary of a send is the raw call, with a number."""
	row = frappe.db.get_value("Jarvis Pending Action", name, ["tool", "card", "summary"], as_dict=True)
	shown = frappe.parse_json(row.card) if row and row.tool == "send_whatsapp" and row.card else None
	if not isinstance(shown, dict):
		return one_line(row.summary if row else "")
	document = one_line(f"{shown.get('doctype')} {shown.get('name')}")
	if shown.get("own"):
		return f"send you the PDF of {document}"
	return f"send {document} to the customer on WhatsApp"


def one_line(text) -> str:
	"""One line without hidden characters. The joiners stay: Indian scripts need them."""
	kept = (c if unicodedata.category(c) != "Cc" else " " for c in str(text or "") if shows(c))
	line = " ".join("".join(kept).split())
	return line if len(line) <= _MAX_NAME else line[: _MAX_NAME - 1] + "\u2026"


def shows(char: str) -> bool:
	"""False for a character a reader cannot see."""
	return char in "\u200c\u200d" or unicodedata.category(char) != "Cf"
