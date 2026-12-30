"""Approve and Reject under a WhatsApp message, for creating ONE DRAFT and nothing else.

Submitting, cancelling, changing, deleting and sending are approved in Jarvis. The message is
built from the sealed call, never from the model's words, and shows all of it: a draft that does
not fit, or that holds something hidden on WhatsApp, gets no buttons.
"""

import json
import re

import frappe

from jarvis.chat.pending_actions import _seal
from jarvis.chat.pending_actions._store import PENDING, WHATSAPP, get_row
from jarvis.whatsapp.assistant import card, privacy

APPROVE, REJECT = "approve", "reject"
VALID_MIN = 10
# Longer than the buttons work: Meta's time of the tap decides, and a tap can reach us late.
_CARRIER_S = 3600
MAX_TEXT = 1024  # WhatsApp's limit for a message with buttons
_KINDS = ("chat", WHATSAPP)
_ARGS = frozenset({"doctype", "values", "fields", "mapped_from"})
_CARD = frozenset({"kind", "doctype", "name", "rows", "tables"})
_ROW = frozenset({"label", "value", "multiline"})
_ID = re.compile(r"wa:(approve|reject):([A-Za-z0-9_-]{1,140}):([0-9a-f]{16})")
_HEAD = "*{0}: draft for your approval*"
_FOOT = (
	"\n\nApprove creates this draft. It does not submit or send it.\n"
	f"The buttons work for {VALID_MIN} minutes. After that, decide in Jarvis."
)


def offer(name: str) -> tuple[str, list[dict]] | None:
	"""``(text, buttons)`` for a waiting card, or None when it is decided in Jarvis only."""
	row = get_row(name)
	shown = _shown(row) if row else None
	text = shown and _text(shown)
	if not text or len(text) > MAX_TEXT or privacy.mask(text) != text:
		return None
	mark = fingerprint(row)
	return text, [
		{"id": f"wa:{APPROVE}:{row.name}:{mark}", "title": "Approve"},
		{"id": f"wa:{REJECT}:{row.name}:{mark}", "title": "Reject"},
	]


def sent_with(message: str, card_name: str) -> None:
	"""Note which of our messages carries the buttons of ``card_name``. A tap counts only on
	that message: on any later one the 10 minutes would start again."""
	frappe.cache().set_value(_carrier_key(message), card_name, expires_in_sec=_CARRIER_S)


def carried_by(message: str) -> str | None:
	return frappe.cache().get_value(_carrier_key(message), expires=True)


def _carrier_key(message: str) -> str:
	return f"jarvis:whatsapp:buttons:{message}"


def read(button_id: str) -> tuple[str, str, str] | None:
	"""``(action, card, fingerprint)`` of a tapped button."""
	found = _ID.fullmatch(button_id or "")
	return found.groups() if found else None


def fingerprint(row) -> str:
	return _seal.card_sha256(row)[:16]


def _shown(row) -> dict | None:
	"""The whole draft as a card, or None when these buttons may not decide it."""
	if row.status != PENDING or row.kind not in _KINDS or row.tool != "create_doc":
		return None
	if row.skill_docname or row.get("collaboration_binding") or _has_a_finding(row):
		return None
	try:
		call = _seal.unseal_call(row)["args"]
	except _seal.SealError:
		return None
	if not _is_one_draft(call):
		return None
	prices = _prices(row, call)
	shown = _full_card(call) if prices is not None else None
	return {**shown, "prices": prices} if shown else None


def _prices(row, call: dict) -> list[str] | None:
	"""What the trial run worked out for a sales draft. The call alone may leave a price to the
	price list: nobody may approve an amount they were not shown, so None then."""
	if row.kind == WHATSAPP:
		part = card.of(row)
		lines = [f"{i['item']}: {i['qty']} x {i['rate']} = {i['amount']}" for i in part.get("items") or []]
		lines += [f"{c['label']}: {c['amount']}" for c in part.get("charges") or []]
		return [*lines, f"Total: {part['total']}"] if lines and part.get("total") else None
	meta = frappe.get_meta(call["doctype"])
	for table in meta.get_table_fields():
		if not frappe.get_meta(table.options).has_field("rate"):
			continue
		for child in call["values"].get(table.fieldname) or []:
			if not isinstance(child, dict) or child.get("rate") in (None, ""):
				return None
	return []


def _has_a_finding(row) -> bool:
	"""The trial found something the person must read in Jarvis first."""
	try:
		stored, preview = json.loads(row.card or "{}"), json.loads(row.preview or "{}")
	except ValueError:
		return True
	return bool(stored.get("warning") or preview.get("risk") == "sensitive")


def _is_one_draft(call: dict) -> bool:
	if {key for key, value in call.items() if value is not None} - _ARGS or not (
		call.get("doctype") and isinstance(call.get("values"), dict)
	):
		return False
	meta = frappe.get_meta(call["doctype"])
	# Without a submit step a new record counts at once: that is not a draft.
	return bool(meta.is_submittable) and not privacy.is_pay(meta.name)


def _full_card(call: dict) -> dict | None:
	from jarvis.chat import confirm_card

	# "sensitive" only asks for the full view: every value whole, hidden characters shown.
	shown = confirm_card.build_card("create_doc", call, {"risk": "sensitive"})
	if not isinstance(shown, dict) or set(shown) - _CARD:
		return None
	if any(set(row) - _ROW for row in shown["rows"]) or not all(_whole(t) for t in shown["tables"]):
		return None
	source = call.get("mapped_from")
	if source:
		made_from = f"{source.get('source_doctype')} {source.get('source_name')}"
		shown["rows"].insert(0, {"label": "Made from", "value": made_from})
	return shown


def _whole(table: dict) -> bool:
	left_out = table.get("extra") or table.get("extra_columns") or table.get("unknown_columns")
	return not left_out and table["count"] == len(table["rows"])


def _text(shown: dict) -> str:
	parts = [_HEAD.format(shown["doctype"])]
	parts += [f"{r['label']}: {_one_line(r['value'])}" for r in shown["rows"]]
	for table in shown["tables"]:
		parts.append(f"\n{table['label']}")
		parts += [f"{n}. {_cells(table, row)}" for n, row in enumerate(table["rows"], 1)]
	if shown["prices"]:
		parts += ["\nPrices", *[_one_line(line) for line in shown["prices"]]]
	return "\n".join(parts) + _FOOT


def _cells(table: dict, row: dict) -> str:
	pairs = zip(table["columns"], row["cells"], strict=True)
	return ", ".join(f"{label}: {_one_line(cell)}" for label, cell in pairs if cell not in (None, ""))


def _one_line(value) -> str:
	"""Whole, but on its own line: a value must not look like another field."""
	return " ".join("".join(c for c in str(value) if c.isspace() or card.shows(c)).split())
