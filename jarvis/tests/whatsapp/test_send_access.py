"""Who may send which document on WhatsApp. Nothing here patches the access check."""

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from jarvis.whatsapp import api, send

MESSAGE_DT = "Jarvis WhatsApp Message"
_USER = "wa-no-access@example.com"


def _invoice_row(name: str, docstatus: int, is_return: int = 0) -> str:
	"""A bare Sales Invoice row. check_access reads only permissions, docstatus and
	is_return, so the ledger an ERPNext submit would need is not made."""
	frappe.db.delete("Sales Invoice", {"name": name})
	frappe.get_doc(
		{"doctype": "Sales Invoice", "name": name, "docstatus": docstatus, "is_return": is_return}
	).db_insert()
	return name


class TestSendAccess(IntegrationTestCase):
	def setUp(self):
		self.addCleanup(self._cleanup)
		self.draft = _invoice_row("ACC-SINV-WA-DRAFT", 0)
		self.submitted = _invoice_row("ACC-SINV-WA-SUBMITTED", 1)
		self.cancelled = _invoice_row("ACC-SINV-WA-CANCELLED", 2)

	def _cleanup(self):
		frappe.set_user("Administrator")
		frappe.db.delete("Sales Invoice", {"name": ("like", "ACC-SINV-WA-%")})
		frappe.db.delete(MESSAGE_DT)

	def test_a_submitted_invoice_may_be_sent(self):
		send.check_access("Sales Invoice", self.submitted)

	def test_a_draft_or_a_cancelled_invoice_is_refused(self):
		for name in (self.draft, self.cancelled):
			with self.assertRaises(frappe.ValidationError):
				send.check_access("Sales Invoice", name)

	def test_a_submitted_payment_request_may_be_sent_unless_it_asks_us_to_pay(self):
		# Payment Request has no is_return column; the check must not read one.
		frappe.db.delete("Payment Request", {"name": "ACC-PRQ-WA-1"})
		frappe.get_doc({"doctype": "Payment Request", "name": "ACC-PRQ-WA-1", "docstatus": 1}).db_insert()
		self.addCleanup(frappe.db.delete, "Payment Request", {"name": "ACC-PRQ-WA-1"})
		send.check_access("Payment Request", "ACC-PRQ-WA-1")
		frappe.db.set_value("Payment Request", "ACC-PRQ-WA-1", "payment_request_type", "Outward")
		with self.assertRaisesRegex(frappe.ValidationError, "request to pay"):
			send.check_access("Payment Request", "ACC-PRQ-WA-1")

	def test_a_credit_note_may_be_sent_and_a_returned_delivery_may_not(self):
		send.check_access("Sales Invoice", _invoice_row("ACC-SINV-WA-RETURN", 1, is_return=1))
		frappe.get_doc(
			{"doctype": "Delivery Note", "name": "MAT-DN-WA-RETURN", "docstatus": 1, "is_return": 1}
		).db_insert()
		self.addCleanup(frappe.db.delete, "Delivery Note", {"name": "MAT-DN-WA-RETURN"})
		with self.assertRaisesRegex(frappe.ValidationError, "returned delivery"):
			send.check_access("Delivery Note", "MAT-DN-WA-RETURN")

	def test_a_doctype_that_is_not_listed_is_refused(self):
		with self.assertRaises(frappe.ValidationError):
			send.check_access("ToDo", self.submitted)

	def test_a_user_without_email_permission_on_the_invoice_is_refused(self):
		if not frappe.db.exists("User", _USER):
			frappe.get_doc(
				{"doctype": "User", "email": _USER, "first_name": "WA", "send_welcome_email": 0}
			).insert(ignore_permissions=True)
		frappe.set_user(_USER)
		with self.assertRaises(frappe.PermissionError):
			send.check_access("Sales Invoice", self.submitted)

	def test_the_endpoints_check_access_before_anything_else(self):
		with patch.object(send.client, "send_template") as admin:
			for call in (
				lambda: api.prepare_send("Sales Invoice", self.draft),
				lambda: api.send_document(
					"Sales Invoice", self.draft, "invoice_pdf_utility", "en", "+91 99999 00000"
				),
			):
				with self.assertRaises(frappe.ValidationError):
					call()
		admin.assert_not_called()
		self.assertEqual(frappe.db.count(MESSAGE_DT), 0)
