"""Ready-made templates the user can submit as they are or edit first.

Wording is transactional on purpose. A promotional phrase makes Meta reclassify a Utility
template as Marketing, which costs the customer several times more. `fills` names the
invoice fact that goes into each {{n}}, so the Desk send dialog can prefill the values.
"""

PRESETS = (
	{
		"name": "invoice_pdf_utility",
		"label": "Invoice with PDF",
		"category": "UTILITY",
		"header_type": "DOCUMENT",
		"body": "Hello {{1}}, your invoice {{2}} for {{3}} is attached. Payment is due on {{4}}. Thank you.",
		"body_examples": ["Acme Traders", "INV-0001", "INR 1,000.00", "15 Jan 2027"],
		"fills": ("customer", "invoice", "amount", "due"),
	},
	{
		"name": "payment_reminder_utility",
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
		"label": "Payment receipt",
		"category": "UTILITY",
		"header_type": "NONE",
		"body": "Hello {{1}}, we have received your payment of {{2}} against invoice {{3}} on {{4}}. Thank you.",
		"body_examples": ["Acme Traders", "INR 1,000.00", "INV-0001", "15 Jan 2027"],
		"fills": ("customer", "paid", "invoice", "today"),
	},
)


def for_form() -> list[dict]:
	"""The presets without the server-only `fills`."""
	return [{k: v for k, v in p.items() if k != "fills"} for p in PRESETS]


def fills(template: str) -> tuple[str, ...]:
	return next((p["fills"] for p in PRESETS if p["name"] == template), ())
