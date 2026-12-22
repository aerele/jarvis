"""Which invoice fact fills each {{n}} of a template, and which template suits an invoice.

A template is mapped once: guessed when it first syncs, and corrected in the WhatsApp pane
if the guess is wrong. The Desk dialog then picks the template and fills every value.
"""

import json
import re

from frappe.utils import flt, getdate, today

from jarvis.whatsapp import presets

FACTS = {
	"customer": "Customer name",
	"invoice": "Invoice number",
	"amount": "Amount due",
	"total": "Invoice total",
	"paid": "Amount paid",
	"due": "Due date",
	"invoice_date": "Invoice date",
	"today": "Today's date",
	"company": "Your company name",
}
PURPOSES = ("Invoice", "Reminder", "Receipt")

# Exactly {{1}}, {{2}} ...: what Meta stores, and what admin accepts when a template is made.
# Send and the Vue pane count with this same rule (slot_count), so they agree on how many values.
_VARIABLE = re.compile(r"\{\{([0-9]+)\}\}")
# The words just before a variable say most about it, so they are checked first.
_BEFORE = (
	(re.compile(r"\b(hello|hi|dear|hey)\W*$"), "customer"),
	(re.compile(r"\b(payment of|received|paid)\W*$"), "paid"),
	(re.compile(r"\b(invoice|bill)( no\.?| number| #)?\W*$"), "invoice"),
	(re.compile(r"\b(due on|due date|due|by|before|until)\W*$"), "due"),
	(re.compile(r"\b(dated|date)\W*$"), "invoice_date"),
	(re.compile(r"\b(amount|total|of|for)\W*$"), "amount"),
	(re.compile(r"\b(from|team|regards)\W*$"), "company"),
)
# Then the shape of Meta's example value for it.
_EXAMPLE = (
	(re.compile(r"^\d{1,4}[-/. ]\w{1,9}[-/. ,]+\d{2,4}$"), "due"),
	(re.compile(r"^(?:[A-Z]{3}|[₹$€£¥])\s?[\d,]+(?:\.\d+)?$|^[\d,]+\.\d{2}$"), "amount"),
	(re.compile(r"^(?=.*\d)(?=.*[A-Za-z])[\w\-/.]+$"), "invoice"),
)
_PURPOSE_WORDS = (
	("Receipt", re.compile(r"receipt|received|thank you for (your )?payment")),
	("Reminder", re.compile(r"remind|overdue|dunning|was due|past due|outstanding")),
	("Invoice", re.compile(r"invoice|bill")),
)
_SALES = "Sales Invoice"


def guess(name: str, components: list) -> dict:
	"""The mapping a template most likely wants. Presets are known exactly."""
	preset = presets.get(name)
	if preset:
		return {"use_for": preset["use_for"], "fills": list(preset["fills"])}
	body = body_text(components)
	examples = _examples(components)
	fills = [
		_guess_fact(_text_before(body, n), examples[n - 1] if n <= len(examples) else "")
		for n in range(1, slot_count(body) + 1)
	]
	return {"use_for": _guess_purpose(f"{name} {body}"), "fills": fills}


def is_ready(fills: list, components: list) -> bool:
	"""True when every {{n}} has a fact, so the dialog can fill the whole message."""
	return len(fills) == slot_count(body_text(components)) and all(f in FACTS for f in fills)


def purpose_for(doc) -> str:
	"""Paid -> Receipt, past due -> Reminder, otherwise Invoice."""
	if doc.doctype != _SALES:
		return "Invoice"
	if flt(doc.outstanding_amount) <= 0:
		return "Receipt"
	if doc.due_date and getdate(doc.due_date) < getdate(today()):
		return "Reminder"
	return "Invoice"


def suggest(doc, templates: list[dict]) -> str:
	"""The key of the template to offer first. `templates` carry key, use_for, ready and
	components. Best: it can be filled completely, it is for this invoice's state, it is for
	invoices at all, and it has values to carry the invoice's details. Ties keep list order."""
	want = purpose_for(doc)

	def rank(t: dict) -> tuple:
		has_values = slot_count(body_text(t.get("components") or [])) > 0
		return (t["ready"], t["use_for"] == want, bool(t["use_for"]), has_values)

	return max(templates, key=rank)["key"] if templates else ""


def stored_fills(raw) -> list[str]:
	try:
		value = json.loads(raw or "[]")
	except ValueError:
		return []
	return [str(v) for v in value] if isinstance(value, list) else []


def body_text(components: list) -> str:
	return next((c.get("text") or "" for c in components or [] if c.get("type") == "BODY"), "")


def slot_count(body: str) -> int:
	return len(set(_VARIABLE.findall(body or "")))


def _guess_fact(before: str, example: str) -> str:
	for pattern, fact in _BEFORE:
		if pattern.search(before):
			return fact
	for pattern, fact in _EXAMPLE:
		if pattern.match(example.strip()):
			return fact
	return "customer"


def _guess_purpose(text: str) -> str:
	text = text.lower()
	return next((purpose for purpose, pattern in _PURPOSE_WORDS if pattern.search(text)), "")


def _text_before(body: str, n: int) -> str:
	match = re.search(r"\{\{%d\}\}" % n, body)
	return body[: match.start()][-30:].lower() if match else ""


def _examples(components: list) -> list[str]:
	"""Meta keeps a template's example values in BODY.example.body_text[0]."""
	body = next((c for c in components or [] if c.get("type") == "BODY"), {})
	rows = (body.get("example") or {}).get("body_text") or [[]]
	return [str(v) for v in (rows[0] if rows and isinstance(rows[0], list) else [])]
