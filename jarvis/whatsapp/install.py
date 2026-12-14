"""The Contact opt-in field. Meta requires a customer's consent before a business messages them first.

Added the first time a site connects a number, not at every migrate, so sites that never
use WhatsApp keep their Contact form unchanged.
"""

import frappe

FIELD = "whatsapp_opt_in"
_DEFINITION = {
	"fieldname": FIELD,
	"label": "WhatsApp Opt-in",
	"fieldtype": "Check",
	"insert_after": "mobile_no",
	"description": "The contact agreed to receive WhatsApp messages from you.",
}


def ensure_opt_in_field() -> None:
	"""Add the field without checking the user's permission on Custom Field.

	The first status read after a number connects runs this, and that user may be a
	Jarvis Admin who is not a System Manager. The API has already checked their role,
	and the field is setup that WhatsApp needs, not an edit the user makes.
	"""
	if frappe.db.exists("Custom Field", {"dt": "Contact", "fieldname": FIELD}):
		return
	field = frappe.get_doc(
		{"doctype": "Custom Field", "dt": "Contact", "is_system_generated": 1, **_DEFINITION}
	)
	field.flags.ignore_validate = True
	field.insert(ignore_permissions=True)


def has_opt_in_field() -> bool:
	return frappe.db.has_column("Contact", FIELD)
