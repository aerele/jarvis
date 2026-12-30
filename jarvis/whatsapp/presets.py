"""Ready-made templates the user can submit as they are or edit first.

Wording is transactional on purpose. A promotional phrase makes Meta reclassify a Utility
template as Marketing, which costs the customer several times more. `fills` names the
fact that goes into each {{n}} and `use_for` what it is for, so a preset is mapped exactly
when it syncs (see mapping.py). Only facts that every document has: a blank one refuses the send.
"""

PRESETS = (
	{
		"name": "invoice_pdf_utility",
		"use_for": "Invoice",
		"label": "Invoice with PDF",
		"category": "UTILITY",
		"header_type": "DOCUMENT",
		"body": "Hello {{1}}, your invoice {{2}} for {{3}} is attached. Payment is due on {{4}}. Thank you.",
		"body_examples": ["Acme Traders", "INV-0001", "INR 1,000.00", "15 Jan 2027"],
		"fills": ("customer", "invoice", "amount", "due"),
	},
	{
		"name": "payment_reminder_utility",
		"use_for": "Reminder",
		"label": "Payment reminder",
		"category": "UTILITY",
		"header_type": "NONE",
		"body": "Hello {{1}}, this is a reminder that invoice {{2}} for {{3}} was due on {{4}}. "
		"Please ignore this message if you have already paid.",
		"body_examples": ["Acme Traders", "INV-0001", "INR 1,000.00", "15 Jan 2027"],
		"fills": ("customer", "invoice", "amount", "due"),
	},
	{
		"name": "payment_receipt_utility",
		"use_for": "Receipt",
		"label": "Payment receipt",
		"category": "UTILITY",
		"header_type": "NONE",
		"body": "Hello {{1}}, we have received your payment of {{2}} against invoice {{3}} on {{4}}. Thank you.",
		"body_examples": ["Acme Traders", "INR 1,000.00", "INV-0001", "15 Jan 2027"],
		"fills": ("customer", "paid", "invoice", "today"),
	},
	{
		"name": "quotation_pdf_utility",
		"use_for": "Quotation",
		"label": "Quotation with PDF",
		"category": "UTILITY",
		"header_type": "DOCUMENT",
		"body": "Hello {{1}}, the quotation {{2}} that you asked for, dated {{3}}, is attached. The total is {{4}}. Thank you.",
		"body_examples": ["Acme Traders", "SAL-QTN-0001", "15 Jan 2027", "INR 1,000.00"],
		"fills": ("customer", "number", "date", "total"),
	},
	{
		"name": "sales_order_pdf_utility",
		"use_for": "Sales Order",
		"label": "Order confirmation with PDF",
		"category": "UTILITY",
		"header_type": "DOCUMENT",
		"body": "Hello {{1}}, we have your order {{2}}, dated {{3}}. The total is {{4}}. The details are attached. Thank you.",
		"body_examples": ["Acme Traders", "SAL-ORD-0001", "15 Jan 2027", "INR 1,000.00"],
		"fills": ("customer", "number", "date", "total"),
	},
	{
		"name": "delivery_note_pdf_utility",
		"use_for": "Delivery Note",
		"label": "Delivery note with PDF",
		"category": "UTILITY",
		"header_type": "DOCUMENT",
		"body": "Hello {{1}}, the delivery note {{2}}, dated {{3}}, for your order is attached. Thank you.",
		"body_examples": ["Acme Traders", "MAT-DN-0001", "15 Jan 2027"],
		"fills": ("customer", "number", "date"),
	},
	{
		"name": "credit_note_pdf_utility",
		"use_for": "Credit Note",
		"label": "Credit note with PDF",
		"category": "UTILITY",
		"header_type": "DOCUMENT",
		"body": "Hello {{1}}, your credit note {{2}}, dated {{3}}, is attached. The credited amount is {{4}}. Thank you.",
		"body_examples": ["Acme Traders", "CN-0001", "15 Jan 2027", "INR 1,000.00"],
		"fills": ("customer", "number", "date", "total"),
	},
	{
		"name": "purchase_order_pdf_utility",
		"use_for": "Purchase Order",
		"label": "Purchase order with PDF",
		"category": "UTILITY",
		"header_type": "DOCUMENT",
		"body": "Hello {{1}}, our purchase order {{2}}, dated {{3}}, is attached. The total is {{4}}. Please confirm that you received it.",
		"body_examples": ["Acme Traders", "PUR-ORD-0001", "15 Jan 2027", "INR 1,000.00"],
		"fills": ("supplier", "number", "date", "total"),
	},
)


_SERVER_ONLY = ("fills", "use_for")


def for_form() -> list[dict]:
	"""The presets as the New template form needs them, without the server-only keys."""
	return [{k: v for k, v in p.items() if k not in _SERVER_ONLY} for p in PRESETS]


def get(template: str) -> dict | None:
	return next((p for p in PRESETS if p["name"] == template), None)
