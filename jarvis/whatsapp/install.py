"""The Contact opt-in field. Meta requires a customer's consent before a business messages them first.

Added the first time a site connects a number, not at every migrate, so sites that never
use WhatsApp keep their Contact form unchanged.
"""

import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_field

FIELD = "whatsapp_opt_in"
_DEFINITION = {
	"fieldname": FIELD,
	"label": "WhatsApp Opt-in",
	"fieldtype": "Check",
	"insert_after": "mobile_no",
	"description": "The contact agreed to receive WhatsApp messages from you.",
}


def ensure_opt_in_field() -> None:
	if not frappe.db.exists("Custom Field", {"dt": "Contact", "fieldname": FIELD}):
		create_custom_field("Contact", _DEFINITION, ignore_validate=True)


def has_opt_in_field() -> bool:
	return frappe.db.has_column("Contact", FIELD)
