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


def recipient(doctype: str, name: str) -> dict:
	return contact_for(frappe.get_doc(doctype, name))


def contact_for(doc) -> dict:
	"""The Contact this document is addressed to, its mobile number, and its opt-in.

	`opt_in` is True only for a Contact that opted in. No Contact means consent is
	unknown, which counts as not opted in.
	"""
	name = _contact_name(doc)
	typed = doc.get("contact_mobile") or doc.get("phone_number") or ""
	if not name:
		return {"contact": "", "number": typed, "opt_in": False}
	fields = ["mobile_no", install.FIELD] if install.has_opt_in_field() else ["mobile_no"]
	row = frappe.db.get_value("Contact", name, fields, as_dict=True) or {}
	return {
		"contact": name,
		"number": row.get("mobile_no") or typed,
		"opt_in": bool(row.get(install.FIELD)),
	}


def _contact_name(doc) -> str:
	"""Sales Invoice: its contact, else the customer's primary contact.
	Payment Request: the contact of the invoice it asks payment for, else the customer's."""
	if doc.doctype == _SALES:
		return doc.get("contact_person") or _primary_contact(doc.get("customer"))
	if doc.get("reference_doctype") == _SALES and doc.get("reference_name"):
		invoice = frappe.db.get_value(
			_SALES, doc.reference_name, ["contact_person", "customer"], as_dict=True
		)
		name = invoice and (invoice.contact_person or _primary_contact(invoice.customer))
		if name:
			return name
	if doc.get("party_type") == "Customer":
		return _primary_contact(doc.get("party"))
	return ""


def _primary_contact(customer) -> str:
	return (frappe.db.get_value("Customer", customer, "customer_primary_contact") or "") if customer else ""
