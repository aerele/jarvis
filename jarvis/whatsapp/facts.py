"""What a starter template needs from an invoice or payment request, in template order."""

import frappe
from frappe.utils import fmt_money, formatdate, today

from jarvis.whatsapp import install, presets

DOCTYPES = ("Sales Invoice", "Payment Request")
_SALES = "Sales Invoice"


def prefill(doctype: str, name: str, template: str) -> list[str]:
	"""Suggested values for the {{1}}..{{n}} of a preset template; empty for any other template."""
	order = presets.fills(template)
	if not order:
		return []
	f = facts(frappe.get_doc(doctype, name))
	return [f[key] for key in order]


def facts(doc) -> dict:
	sales = doc.doctype == _SALES
	amount = doc.outstanding_amount if sales else doc.grand_total
	paid = (doc.grand_total or 0) - (doc.outstanding_amount or 0) if sales else doc.grand_total
	return {
		"customer": (doc.customer_name or doc.customer) if sales else (doc.party_name or doc.party or ""),
		"invoice": doc.name if sales else (doc.reference_name or doc.name),
		"amount": fmt_money(amount, currency=doc.currency),
		"paid": fmt_money(paid, currency=doc.currency),
		"due": formatdate(doc.due_date if sales else doc.transaction_date, "dd MMM yyyy"),
		"today": formatdate(today(), "dd MMM yyyy"),
	}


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
