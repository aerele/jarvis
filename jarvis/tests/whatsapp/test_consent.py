"""Only a manager messages a number that has not opted in, or records an opt-in."""

from unittest.mock import patch

import frappe

from jarvis.chat.pending_actions import _execute
from jarvis.exceptions import InvalidArgumentError
from jarvis.tests import test_send_whatsapp as sending
from jarvis.tools import send_whatsapp as tool
from jarvis.whatsapp import api, consent, install, send

SALES = "wa-consent-sales@example.com"
MANAGER = "wa-consent-manager@example.com"
_SENT = {"wamid": "wamid.OK", "status": "accepted"}


class TestConsent(sending._Fixture):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		sending._ensure_user(SALES, ("Accounts User", "Sales User"))
		sending._ensure_user(MANAGER, ("Accounts Manager",))

	def setUp(self):
		super().setUp()
		self._roles_table([])
		self.addCleanup(self._roles_table, [])

	def _roles_table(self, roles: list[str]) -> None:
		user = frappe.session.user
		frappe.set_user("Administrator")
		settings = frappe.get_doc(consent.SETTINGS_DT)
		settings.set("opt_in_override_roles", [{"role": role} for role in roles])
		settings.save()
		frappe.set_user(user)

	def _opt_in(self, value: int) -> None:
		frappe.db.set_value("Contact", self.contact, install.FIELD, value)

	def _desk_send(self):
		with (
			patch.object(send, "make_pdf", return_value=b"%PDF"),
			patch.object(send.client, "send_template", return_value=_SENT) as admin,
		):
			try:
				api.send_document(
					"Sales Invoice", sending.INVOICE, "invoice_pdf_utility", "en", "+91 99999 00001", None, 1
				)
			finally:
				self.calls = admin.call_count

	def _park(self):
		return tool.prepare_park_args({"doctype": "Sales Invoice", "name": sending.INVOICE})[0]

	def test_a_user_without_the_role_cannot_override_in_desk_or_chat(self):
		self._opt_in(0)
		frappe.set_user(SALES)
		self.assertFalse(api.prepare_send("Sales Invoice", sending.INVOICE)["can_override"])
		with self.assertRaisesRegex(frappe.ValidationError, "Ask a manager"):
			self._desk_send()
		self.assertEqual(self.calls, 0)
		with self.assertRaisesRegex(InvalidArgumentError, "Ask a manager"):
			self._park()

	def test_the_same_user_sends_to_a_contact_who_opted_in(self):
		self._opt_in(1)
		frappe.set_user(SALES)
		self.assertTrue(api.prepare_send("Sales Invoice", sending.INVOICE)["opt_in"])
		self.assertFalse(self._park()["opt_in_confirmed"])
		self._desk_send()
		self.assertEqual(self.calls, 1)

	def test_a_manager_overrides_in_desk_and_chat(self):
		self._opt_in(0)
		frappe.set_user(MANAGER)
		self.assertTrue(self._park()["opt_in_confirmed"])
		self._desk_send()
		self.assertEqual(self.calls, 1)

	def test_nobody_else_confirms_a_managers_card(self):
		row = frappe._dict(kind="chat", owner_user=MANAGER, exec_user=MANAGER, conversation=None)
		self.assertTrue(_execute.authorize(row, MANAGER, "chat")[0])
		for other in (SALES, sending.TEST_USER):  # a System Manager too
			self.assertFalse(_execute.authorize(row, other, "chat")[0])

	def test_the_settings_choose_the_roles(self):
		self._roles_table(["Sales User"])
		frappe.set_user(SALES)
		self.assertTrue(consent.can_override())
		frappe.set_user(MANAGER)
		self.assertFalse(consent.can_override())

	def test_only_a_manager_records_an_opt_in_and_anyone_takes_it_back(self):
		self._opt_in(0)
		self._save_as(MANAGER, 1)
		self._save_as(SALES, 1)  # already on: other edits still save
		self._save_as(SALES, 0)
		with self.assertRaises(frappe.PermissionError):
			self._save_as(SALES, 1)
		frappe.set_user(SALES)
		with self.assertRaises(frappe.PermissionError):
			frappe.get_doc({"doctype": "Contact", "first_name": "WA New", install.FIELD: 1}).insert()

	def _save_as(self, user: str, value: int) -> None:
		frappe.set_user(user)
		contact = frappe.get_doc("Contact", self.contact)
		contact.set(install.FIELD, value)
		contact.save()
