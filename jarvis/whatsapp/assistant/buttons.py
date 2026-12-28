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
		args = _seal.unseal_call(row)["args"]
	except _seal.SealError:
		return None
	return _full_card(args) if _is_one_draft(args) else None


def _has_a_finding(row) -> bool:
	"""The trial found something the person must read in Jarvis first."""
	try:
		stored, preview = json.loads(row.card or "{}"), json.loads(row.preview or "{}")
	except ValueError:
		return True
	return bool(stored.get("warning") or preview.get("risk") == "sensitive")


def _is_one_draft(args: dict) -> bool:
	if {key for key, value in args.items() if value is not None} - _ARGS or not (
		args.get("doctype") and isinstance(args.get("values"), dict)
	):
		return False
	meta = frappe.get_meta(args["doctype"])
	# Without a submit step a new record counts at once: that is not a draft.
	return bool(meta.is_submittable) and meta.module != privacy.PAY_MODULE


def _full_card(args: dict) -> dict | None:
	from jarvis.chat import confirm_card

	# "sensitive" only asks for the full view: every value whole, hidden characters shown.
	shown = confirm_card.build_card("create_doc", args, {"risk": "sensitive"})
	if not isinstance(shown, dict) or set(shown) - _CARD:
		return None
	if any(set(row) - _ROW for row in shown["rows"]) or not all(_whole(t) for t in shown["tables"]):
		return None
	source = args.get("mapped_from")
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
	return "\n".join(parts) + _FOOT


def _cells(table: dict, row: dict) -> str:
	pairs = zip(table["columns"], row["cells"], strict=True)
	return ", ".join(f"{label}: {_one_line(cell)}" for label, cell in pairs if cell not in (None, ""))


def _one_line(value) -> str:
	"""Whole, but on its own line: a value must not look like another field."""
	return " ".join("".join(c for c in str(value) if c.isspace() or card.shows(c)).split())
