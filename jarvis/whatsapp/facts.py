"""The values an invoice or payment request offers a template: one per fact in mapping.FACTS."""

import frappe
from frappe.utils import fmt_money, formatdate, today

from jarvis.whatsapp import install

DOCTYPES = ("Sales Invoice", "Payment Request")
_SALES = "Sales Invoice"


def values(doc, fills: list[str]) -> list[str]:
	"""The value for each {{n}} of a template, in order, from its stored mapping."""
	known = facts(doc)
	return [known.get(fact, "") for fact in fills]


def facts(doc) -> dict:
	sales = doc.doctype == _SALES
	amount = doc.outstanding_amount if sales else doc.grand_total
	paid = (doc.grand_total or 0) - (doc.outstanding_amount or 0) if sales else doc.grand_total
	return {
		"customer": (doc.customer_name or doc.customer) if sales else (doc.party_name or doc.party or ""),
		"invoice": doc.name if sales else (doc.reference_name or doc.name),
		"amount": fmt_money(amount, currency=doc.currency),
		"total": fmt_money(doc.grand_total, currency=doc.currency),
		"paid": fmt_money(paid, currency=doc.currency),
		"due": _date(doc.due_date if sales else doc.transaction_date),
		"invoice_date": _date(doc.posting_date if sales else doc.transaction_date),
		"today": _date(today()),
		"company": doc.get("company") or "",
	}


def _date(value) -> str:
	return formatdate(value, "dd MMM yyyy") if value else ""


def contact_for(doc) -> dict:
	"""The mobile number and opt-in of the person this document is addressed to."""
	name = doc.get("contact_person") if doc.doctype == _SALES else None
	if not name and doc.doctype == _SALES and doc.customer:
		name = frappe.db.get_value("Customer", doc.customer, "customer_primary_contact")
	if not name:
		return {"contact": "", "number": doc.get("contact_mobile") or "", "opt_in": None}
	fields = ["mobile_no", install.FIELD] if install.has_opt_in_field() else ["mobile_no"]
	row = frappe.db.get_value("Contact", name, fields, as_dict=True) or {}
	return {
		"contact": name,
		"number": row.get("mobile_no") or doc.get("contact_mobile") or "",
		"opt_in": bool(row.get(install.FIELD)),
	}
