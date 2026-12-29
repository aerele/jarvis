"""The documents that can go to a customer or supplier on WhatsApp, and where each keeps what
a message needs. One entry per doctype: a Purchase Order has a customer field too, so the
party is never found by looking which field exists."""

from typing import NamedTuple

import frappe
from frappe import _

SALES_INVOICE = "Sales Invoice"
PAYMENT_REQUEST = "Payment Request"
CREDIT_NOTE = "Credit Note"


class Spec(NamedTuple):
	party: str  # the field that holds the party
	party_name: str
	date: str
	party_type: str = "Customer"
	party_type_field: str = ""  # when the document says itself what its party is
	valid_until: str = ""
	delivery_date: str = ""
	phone: str = "contact_mobile"
	more: tuple = ()

	def fields(self) -> list[str]:
		"""The columns a send reads, so it never loads the whole document."""
		named = (self.party, self.party_name, self.date, self.party_type_field)
		dates = (self.valid_until, self.delivery_date, self.phone)
		return [f for f in (*named, *dates, *_COMMON, *self.more) if f]


_COMMON = ("grand_total", "currency", "company", "contact_person")
SPECS = {
	SALES_INVOICE: Spec(
		"customer",
		"customer_name",
		"posting_date",
		more=("outstanding_amount", "due_date", "is_return", "return_against"),
	),
	PAYMENT_REQUEST: Spec(
		"party",
		"party_name",
		"transaction_date",
		party_type="",
		party_type_field="party_type",
		phone="phone_number",
		more=("reference_doctype", "reference_name"),
	),
	"Quotation": Spec(
		"party_name",
		"customer_name",
		"transaction_date",
		party_type="",
		party_type_field="quotation_to",
		valid_until="valid_till",
	),
	"Sales Order": Spec("customer", "customer_name", "transaction_date", delivery_date="delivery_date"),
	"Delivery Note": Spec("customer", "customer_name", "posting_date"),
	"Purchase Order": Spec(
		"supplier",
		"supplier_name",
		"transaction_date",
		party_type="Supplier",
		delivery_date="schedule_date",
	),
}
DOCTYPES = tuple(SPECS)


def load(doctype: str, name: str) -> frappe._dict:
	"""The document's fields that a send needs, with `doctype` set, as facts() expects."""
	wanted = SPECS[doctype].fields()
	meta = frappe.get_meta(doctype)
	row = frappe.db.get_value(
		doctype, name, ["name", *(f for f in wanted if meta.has_field(f))], as_dict=True
	)
	if not row:
		frappe.throw(_("{0} {1} not found").format(doctype, name), frappe.DoesNotExistError)
	return frappe._dict({f: None for f in wanted}, **row, doctype=doctype)


def kind(doc) -> str:
	"""Its doctype, except that a returned invoice is a Credit Note."""
	return CREDIT_NOTE if doc.doctype == SALES_INVOICE and doc.get("is_return") else doc.doctype


def party(doc) -> tuple[str, str]:
	"""The doctype and name of who the document is for: ("Customer", "Acme"), or ("", "")."""
	spec = SPECS[doc.doctype]
	name = doc.get(spec.party) or ""
	if doc.get("reference_doctype") == SALES_INVOICE and doc.get("reference_name"):
		customer = frappe.db.get_value(SALES_INVOICE, doc.reference_name, "customer")
		if customer:
			return "Customer", customer
	party_type = doc.get(spec.party_type_field) if spec.party_type_field else spec.party_type
	return (party_type, name) if party_type and name else ("", "")
