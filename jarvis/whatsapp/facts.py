"""The values an invoice or payment request offers a template: one per fact in mapping.FACTS."""

import frappe
from frappe import _
from frappe.utils import fmt_money, formatdate, today

from jarvis.whatsapp import install, numbers

DOCTYPES = ("Sales Invoice", "Payment Request")
_SALES = "Sales Invoice"
# The columns facts() and contact_for() read, so a send never loads the whole document.
_FIELDS = {
	"Sales Invoice": (
		"customer",
		"customer_name",
		"outstanding_amount",
		"grand_total",
		"currency",
		"due_date",
		"posting_date",
		"company",
		"contact_person",
		"contact_mobile",
	),
	"Payment Request": (
		"party_type",
		"party",
		"party_name",
		"reference_doctype",
		"reference_name",
		"grand_total",
		"currency",
		"transaction_date",
		"company",
		"phone_number",
	),
}


def load(doctype: str, name: str) -> frappe._dict:
	"""The document's fields that a send needs, with `doctype` set, as facts() expects."""
	meta = frappe.get_meta(doctype)
	fields = [f for f in _FIELDS[doctype] if meta.has_field(f)]
	row = frappe.db.get_value(doctype, name, ["name", *fields], as_dict=True)
	if not row:
		frappe.throw(_("{0} {1} not found").format(doctype, name), frappe.DoesNotExistError)
	return frappe._dict({f: None for f in _FIELDS[doctype]}, **row, doctype=doctype)


_SETTINGS = "Jarvis WhatsApp Settings"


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


def contact_for(doc, to: str = "") -> dict:
	"""The Contact this document is addressed to, its mobile number, and its opt-in.

	With `to`, the Contact is the one that owns that number: the document's own
	Contact, else one linked to the customer. Opt-in always follows the number, so
	a number no Contact owns counts as not opted in.

	Without `to`: the document's own Contact (its contact, else the customer's primary
	contact), else the customer's linked Contacts that have a mobile number. Contacts
	that share one number are one recipient. When they hold several numbers,
	`choices` lists one entry per number and `number` is empty.

	`opt_in` is True only when a Contact that holds the number opted in. No Contact
	means consent is unknown, which counts as not opted in. Without `to`, `mobile` is the
	number that opt-in covers ("" when none), for the Desk dialog to compare against.
	"""
	own = _contact_name(doc)
	customer = _customer(doc)
	typed = doc.get("contact_mobile") or doc.get("phone_number") or ""
	if to:
		return _owner_of(to, own, customer)
	if own:
		row = _contact_row(own)
		if row["mobile_no"]:
			return {
				"contact": own,
				"number": row["mobile_no"],
				"mobile": row["mobile_no"],
				"opt_in": row["opt_in"],
			}
	else:
		groups = _by_number([row for row in _linked_contacts(customer) if row["mobile_no"]])
		if len(groups) == 1:
			return {**groups[0], "mobile": groups[0]["number"]}
		if len(groups) > 1 and not typed:
			return {"contact": "", "number": "", "mobile": "", "opt_in": False, "choices": groups}
	if not typed:
		return {"contact": "", "number": "", "mobile": "", "opt_in": False}
	# The number typed on the document: judged as Confirm will judge it, by who holds it.
	owner = _owner_of(typed, own, customer)
	return {**owner, "mobile": typed if owner["opt_in"] else ""}


def _owner_of(to: str, own: str, customer: str) -> dict:
	"""The Contacts whose numbers include `to`: the document's own Contact first, then the
	customer's. A number nobody holds has no Contact and no opt-in."""
	target = _normalised(to)
	candidates = ([own] if own else []) + [r["name"] for r in _linked_contacts(customer) if r["name"] != own]
	owners = [
		_contact_row(name)
		for name in candidates
		if target and target in {_normalised(n) for n in _numbers_of(name)}
	]
	if not owners:
		return {"contact": "", "number": to, "opt_in": False}
	return {**_one_recipient(owners), "number": to}


def _by_number(rows: list[dict]) -> list[dict]:
	"""One recipient per distinct number, in the order the numbers first appear."""
	groups: dict[str, list[dict]] = {}
	for row in rows:
		groups.setdefault(_normalised(row["mobile_no"]) or row["mobile_no"], []).append(row)
	return [{**_one_recipient(same), "number": same[0]["mobile_no"]} for same in groups.values()]


def _one_recipient(rows: list[dict]) -> dict:
	"""Several Contacts holding one number are one person: opted in if any of them opted in,
	named by the first that did (else the first)."""
	opted = [row for row in rows if row["opt_in"]]
	return {"contact": (opted or rows)[0]["name"], "opt_in": bool(opted)}


def _contact_row(name: str) -> dict:
	fields = ["name", "mobile_no", install.FIELD] if install.has_opt_in_field() else ["name", "mobile_no"]
	row = frappe.db.get_value("Contact", name, fields, as_dict=True) or {}
	return {**row, "mobile_no": (row.get("mobile_no") or "").strip(), "opt_in": bool(row.get(install.FIELD))}


def _linked_contacts(customer: str) -> list[dict]:
	"""Contacts linked to the customer, oldest first so the order is stable."""
	if not customer:
		return []
	names = frappe.get_all(
		"Dynamic Link",
		filters={"parenttype": "Contact", "link_doctype": "Customer", "link_name": customer},
		pluck="parent",
		order_by="creation asc",
	)
	return [_contact_row(name) for name in dict.fromkeys(names)]


def _numbers_of(contact: str) -> list[str]:
	row = frappe.db.get_value("Contact", contact, ["mobile_no", "phone"], as_dict=True) or {}
	listed = frappe.get_all(
		"Contact Phone", filters={"parent": contact, "parenttype": "Contact"}, pluck="phone"
	)
	return [n for n in (row.get("mobile_no"), row.get("phone"), *listed) if n]


def _normalised(raw: str) -> str:
	"""Digits with the country code, or "" for something that is not a number."""
	default = frappe.db.get_single_value(_SETTINGS, "default_country_code") or ""
	try:
		return numbers.to_whatsapp_number(raw, default)
	except numbers.BadNumber:
		return ""


def _customer(doc) -> str:
	if doc.doctype == _SALES:
		return doc.get("customer") or ""
	if doc.get("reference_doctype") == _SALES and doc.get("reference_name"):
		customer = frappe.db.get_value(_SALES, doc.reference_name, "customer")
		if customer:
			return customer
	return doc.get("party") if doc.get("party_type") == "Customer" else ""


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
