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

	Without `to`: the mobile of the document's own Contact (its contact, else the
	customer's primary contact). If it has no mobile, the number typed on the document,
	else the customer's linked Contacts that have one. With no Contact at all, those
	linked Contacts come first and the typed number after. Contacts that share one number are one recipient. When they
	hold several numbers, `choices` lists one entry per number and `number` is empty.

	`opt_in` is True only when a Contact that holds the number opted in. No Contact
	means consent is unknown, which counts as not opted in. Without `to`, `mobile` is the
	number that opt-in covers ("" when none), for the Desk dialog to compare against.
	"""
	own = _contact_name(doc)
	book = _Recipients(own, _customer(doc))
	typed = doc.get("contact_mobile") or doc.get("phone_number") or ""
	if to:
		return book.owner_of(to)
	mobile = book.row(own)["mobile_no"] if own else ""
	if mobile:
		# Judged by who holds the number, as Confirm judges it: another Contact of the
		# customer may share it and have opted in.
		return {**book.owner_of(mobile), "mobile": mobile}
	if not (own and typed):
		groups = book.by_number()
		if len(groups) == 1:
			return {**groups[0], "mobile": groups[0]["number"]}
		if len(groups) > 1 and not typed:
			return {"contact": "", "number": "", "mobile": "", "opt_in": False, "choices": groups}
	if not typed:
		return {"contact": "", "number": "", "mobile": "", "opt_in": False}
	# The number typed on the document: judged as Confirm will judge it, by who holds it.
	owner = book.owner_of(typed)
	return {**owner, "mobile": typed if owner["opt_in"] else ""}


class _Recipients:
	"""The document's own Contact and the customer's Contacts, read once: their numbers and
	opt-in, and the site's default country code for comparing numbers."""

	def __init__(self, own: str, customer: str):
		self.code = frappe.db.get_single_value(_SETTINGS, "default_country_code") or ""
		self.linked = _linked_names(customer)
		names = list(dict.fromkeys(([own] if own else []) + self.linked))
		self.own = own
		self.rows = _contact_rows(names)
		self.numbers = _contact_numbers(self.rows)

	def row(self, name: str) -> dict:
		return self.rows.get(name) or {"name": name, "mobile_no": "", "opt_in": False}

	def owner_of(self, to: str) -> dict:
		"""The Contacts whose numbers include `to`: the document's own Contact first, then
		the customer's. A number nobody holds has no Contact and no opt-in."""
		target = self.normalised(to)
		candidates = ([self.own] if self.own else []) + [n for n in self.linked if n != self.own]
		owners = [
			self.row(name)
			for name in candidates
			if target and target in {self.normalised(n) for n in self.numbers.get(name, ())}
		]
		if not owners:
			return {"contact": "", "number": to, "opt_in": False}
		return {**_one_recipient(owners), "number": to}

	def by_number(self) -> list[dict]:
		"""One recipient per distinct mobile among the customer's Contacts, in the order the
		numbers first appear."""
		groups: dict[str, list[dict]] = {}
		for row in (self.row(name) for name in self.linked):
			if row["mobile_no"]:
				groups.setdefault(self.normalised(row["mobile_no"]) or row["mobile_no"], []).append(row)
		return [{**_one_recipient(same), "number": same[0]["mobile_no"]} for same in groups.values()]

	def normalised(self, raw: str) -> str:
		"""Digits with the country code, or "" for something that is not a number."""
		try:
			return numbers.to_whatsapp_number(raw, self.code)
		except numbers.BadNumber:
			return ""


def _one_recipient(rows: list[dict]) -> dict:
	"""Several Contacts holding one number are one person: opted in if any of them opted in,
	named by the first that did (else the first)."""
	opted = [row for row in rows if row["opt_in"]]
	return {"contact": (opted or rows)[0]["name"], "opt_in": bool(opted)}


# The Contacts below are read as the user (get_list): this runs in chat and Desk, and
# their names and numbers reach the card, the Desk dialog and the "which number" error.
# A user who may not read Contacts sees none, as for a customer that has none: no number
# is found and no opt-in is assumed.


def _can_read_contacts() -> bool:
	return bool(frappe.has_permission("Contact", "read"))


def _linked_names(customer: str) -> list[str]:
	"""Contacts linked to the customer that the user may read, oldest first so the order
	is stable."""
	if not customer or not _can_read_contacts():
		return []
	names = frappe.get_list(
		"Dynamic Link",
		parent_doctype="Contact",
		filters={"parenttype": "Contact", "link_doctype": "Customer", "link_name": customer},
		pluck="parent",
		order_by="`tabDynamic Link`.creation asc",
	)
	return list(dict.fromkeys(names))


def _contact_rows(names: list[str]) -> dict[str, dict]:
	"""The listed Contacts that the user may read."""
	if not names or not _can_read_contacts():
		return {}
	opt_in = install.has_opt_in_field()
	fields = ["name", "mobile_no", "phone", *([install.FIELD] if opt_in else [])]
	rows = frappe.get_list("Contact", filters={"name": ["in", names]}, fields=fields)
	return {
		r.name: {
			"name": r.name,
			"mobile_no": (r.mobile_no or "").strip(),
			"phone": (r.phone or "").strip(),
			"opt_in": bool(r.get(install.FIELD)) if opt_in else False,
		}
		for r in rows
	}


def _contact_numbers(rows: dict[str, dict]) -> dict[str, list[str]]:
	"""Every number a Contact in `rows` holds: its mobile, its phone, and its phone table.
	`rows` holds only Contacts the user may read (_contact_rows)."""
	found = {name: [rows[name]["mobile_no"], rows[name]["phone"]] for name in rows}
	if rows:
		for row in frappe.get_list(
			"Contact Phone",
			parent_doctype="Contact",
			filters={"parent": ["in", list(rows)], "parenttype": "Contact"},
			fields=["parent", "phone"],
		):
			found.setdefault(row.parent, []).append(row.phone)
	return {name: [n for n in listed if n] for name, listed in found.items()}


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
