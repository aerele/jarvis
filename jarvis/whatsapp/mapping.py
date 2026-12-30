"""Which fact fills each {{n}} of a template, and which template suits a document.

A template is mapped once: guessed when it first syncs, and corrected in the WhatsApp pane
if the guess is wrong. The Desk dialog then picks the template and fills every value.
"""

import json
import re

from frappe.utils import flt, getdate, today

from jarvis.whatsapp import documents, presets

FACTS = {
	"customer": "Customer name",
	"invoice": "Invoice number",
	"amount": "Amount due",
	"total": "Total amount",
	"paid": "Amount paid",
	"due": "Due date",
	"invoice_date": "Invoice date",
	"today": "Today's date",
	"company": "Your company name",
	"supplier": "Supplier name",
	"number": "Document number",
	"date": "Document date",
	"valid_until": "Valid until",
	"delivery_date": "Delivery date",
	"against": "Original invoice number",
}
_INVOICE_FACTS = ("customer", "invoice", "amount", "total", "paid", "due", "invoice_date", "today", "company")
_FACTS = ("customer", "number", "total", "date", "today", "company")
# What a template is for, and the facts such a document has. "" is any invoice or payment
# request, as it was before other documents could be sent: never any document.
FACTS_FOR = {
	"": _INVOICE_FACTS,
	"Invoice": _INVOICE_FACTS,
	"Reminder": _INVOICE_FACTS,
	"Receipt": _INVOICE_FACTS,
	documents.CREDIT_NOTE: (*_FACTS, "against"),
	"Quotation": (*_FACTS, "valid_until"),
	"Sales Order": (*_FACTS, "delivery_date"),
	"Delivery Note": _FACTS,
	"Purchase Order": ("supplier", *_FACTS[1:], "delivery_date"),
}
PURPOSES = tuple(p for p in FACTS_FOR if p)
_BILLING = (documents.SALES_INVOICE, documents.PAYMENT_REQUEST)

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
# In a document that is not an invoice, its own name says the number, and the invoice facts
# the patterns below find mean something else.
_OWN_NUMBER = re.compile(r"\b(credit note|quotation|quote|order|delivery note)( no\.?| number| #)?\W*$")
_INSTEAD = {"invoice": "number", "amount": "total", "paid": "total", "invoice_date": "date"}
_INSTEAD_FOR = {
	documents.CREDIT_NOTE: {"invoice": "against", "due": "date"},
	"Quotation": {"due": "valid_until"},
	"Sales Order": {"due": "delivery_date"},
	"Delivery Note": {"due": "date"},
	"Purchase Order": {"due": "delivery_date", "customer": "supplier"},
}
_DOCUMENT_WORDS = (
	("Quotation", re.compile(r"quotation|quote")),
	("Purchase Order", re.compile(r"purchase[ _]order")),
	("Delivery Note", re.compile(r"delivery[ _]note")),
	("Sales Order", re.compile(r"sales[ _]order|your order")),
)
_INVOICE_WORDS = (
	("Receipt", re.compile(r"receipt|received|thank you for (your )?payment")),
	("Reminder", re.compile(r"remind|overdue|dunning|was due|past due|outstanding")),
	("Invoice", re.compile(r"invoice|bill")),
)
_CREDIT_NOTE = re.compile(r"credit[ _]note")
# A text about money owed or paid is an invoice's, even when it names the order behind it.
_BILLING_WORDS = re.compile(r"invoice|bill|payment|paid|overdue|dunning|outstanding")


def guess(name: str, components: list, use_for: str | None = None) -> dict:
	"""The mapping a template most likely wants, or wants for the `use_for` someone chose.
	Presets are known exactly."""
	preset = presets.get(name)
	if preset and use_for in (None, preset["use_for"]):
		return {"use_for": preset["use_for"], "fills": list(preset["fills"])}
	body = body_text(components)
	examples = _examples(components)
	if use_for is None:
		use_for = _guess_purpose(f"{name} {body}")
	fills = [
		_guess_fact(_text_before(body, n), examples[n - 1] if n <= len(examples) else "", use_for)
		for n in range(1, slot_count(body) + 1)
	]
	return {"use_for": use_for, "fills": fills}


def is_ready(fills: list, components: list) -> bool:
	"""True when every {{n}} has a fact, so the dialog can fill the whole message."""
	return len(fills) == slot_count(body_text(components)) and all(f in FACTS for f in fills)


def purpose_for(doc) -> str:
	"""An invoice: paid -> Receipt, past due -> Reminder, otherwise Invoice. Any other
	document has one purpose, its own."""
	kind = documents.kind(doc)
	if kind != documents.SALES_INVOICE:
		return "Invoice" if kind in _BILLING else kind
	if flt(doc.outstanding_amount) <= 0:
		return "Receipt"
	if doc.due_date and getdate(doc.due_date) < getdate(today()):
		return "Reminder"
	return "Invoice"


def fits(doc, use_for: str) -> bool:
	"""Whether a template for `use_for` may carry this document. An invoice takes any invoice
	template; every other document only its own, so a quotation never reads as a bill."""
	kind = documents.kind(doc)
	return FACTS_FOR.get(use_for or "") is _INVOICE_FACTS if kind in _BILLING else use_for == kind


def suggest(doc, templates: list[dict]) -> str:
	"""The key of the template to offer first. `templates` carry key, use_for, ready and
	components, and fit the document. Best: it can be filled completely, it is for this invoice's state, it is for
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


def _guess_fact(before: str, example: str, use_for: str) -> str:
	if FACTS_FOR[use_for] is _INVOICE_FACTS:
		return _guess_invoice_fact(before, example)
	if _OWN_NUMBER.search(before):
		return "number"
	fact = _guess_invoice_fact(before, example)
	return (_INSTEAD | _INSTEAD_FOR[use_for]).get(fact, fact)


def _guess_invoice_fact(before: str, example: str) -> str:
	for pattern, fact in _BEFORE:
		if pattern.search(before):
			return fact
	for pattern, fact in _EXAMPLE:
		if pattern.match(example.strip()):
			return fact
	return "customer"


def _guess_purpose(text: str) -> str:
	text = text.lower()
	if _CREDIT_NOTE.search(text):
		return documents.CREDIT_NOTE
	first, second = _DOCUMENT_WORDS, _INVOICE_WORDS
	if _BILLING_WORDS.search(text):
		first, second = second, first
	return next((purpose for purpose, pattern in (*first, *second) if pattern.search(text)), "")


def _text_before(body: str, n: int) -> str:
	match = re.search(r"\{\{%d\}\}" % n, body)
	return body[: match.start()][-30:].lower() if match else ""


def _examples(components: list) -> list[str]:
	"""Meta keeps a template's example values in BODY.example.body_text[0]."""
	body = next((c for c in components or [] if c.get("type") == "BODY"), {})
	rows = (body.get("example") or {}).get("body_text") or [[]]
	return [str(v) for v in (rows[0] if rows and isinstance(rows[0], list) else [])]
