"""A PDF to the person who asked: after an approval, to their own number, and once."""

from unittest.mock import patch

import frappe
from frappe.utils import add_to_date, now_datetime

from jarvis.exceptions import AdminUnreachableError, AdminValidationError
from jarvis.tests._pending_action_helpers import CONV, OTHER, OWNER, PA, as_user
from jarvis.tests.whatsapp._assistant_helpers import (
	INBOUND_DT,
	MESSAGE_DT,
	NUMBER,
	SETTINGS_DT,
	AssistantCase,
	admin,
	draft_args,
)
from jarvis.tools import send_whatsapp as tool
from jarvis.whatsapp.assistant import buttons

STRANGER = "919812345678"
PDF = b"%PDF-1.4 test"


class OwnPdfCase(AssistantCase):
	def setUp(self):
		super().setUp()
		before = frappe.db.get_single_value(SETTINGS_DT, "connected")
		self.addCleanup(self._set_connected, before)
		self._set_connected(1)
		drafts = frappe.db.get_single_value("Print Settings", "allow_print_for_draft")
		self.addCleanup(frappe.db.set_single_value, "Print Settings", "allow_print_for_draft", drafts)
		frappe.db.set_single_value("Print Settings", "allow_print_for_draft", 1)
		printed = patch("frappe.get_print", return_value=PDF)
		self.printed = printed.start()
		self.addCleanup(printed.stop)
		self.conv = self.assistant_chat()
		with as_user(OWNER):
			self.invoice = (
				frappe.get_doc({"doctype": "Sales Invoice", **draft_args()["values"]}).insert().name
			)
		frappe.db.commit()

	def _set_connected(self, value) -> None:
		frappe.db.set_single_value(SETTINGS_DT, "connected", value or 0)
		frappe.db.commit()

	def ask(self, user=OWNER, **over) -> dict:
		args = {"doctype": "Sales Invoice", "name": self.invoice, "to": "me", **over}
		return self.tool(self.conv, "send_whatsapp", args, user)

	def card(self):
		fields = ["name", "status", "card", "summary", "kind"]
		return frappe.get_all(PA, filters={"conversation": self.conv}, fields=fields)

	def confirm(self, name: str) -> dict:
		from jarvis.chat import actions_api

		with (
			as_user(OWNER),
			patch("jarvis.chat.actions_api.enqueue_continuation"),
		):
			return actions_api.confirm_tool(name, conversation=self.conv)


class TestAsk(OwnPdfCase):
	def test_it_waits_for_an_approval_in_jarvis_and_sends_nothing(self):
		with admin() as call:
			out = self.ask()
		self.assertEqual((out.get("data") or {}).get("status"), "pending_confirmation", out)
		call.assert_not_called()
		(row,) = self.card()
		shown = frappe.parse_json(row.card)
		self.assertEqual((row.status, shown["to"], shown["name"]), ("Pending", f"+{NUMBER}", self.invoice))
		self.assertEqual(shown["attachment"], f"{self.invoice}.pdf")
		self.assertIn("business phone", shown["contact"])
		self.assertIsNone(buttons.offer(row.name))  # no Approve button on the phone

	def test_the_model_cannot_choose_another_number(self):
		for to in (f"me:+{STRANGER}", f"ME:+{STRANGER}"):
			with self.subTest(to), admin() as call:
				self.assertFalse(self.ask(to=to).get("ok"))
				call.assert_not_called()
		self.assertEqual(self.card(), [])

	def test_refused_before_a_card(self):
		def old():
			frappe.db.set_value(
				INBOUND_DT, {"user": OWNER}, "received_at", add_to_date(now_datetime(), hours=-25)
			)

		cases = {
			"window closed": old,
			"number off": lambda: self.sender(enabled=0),
			"number of someone else": lambda: self.sender(OTHER),
			"not connected": lambda: self._set_connected(0),
			"drafts not printable": lambda: frappe.db.set_single_value(
				"Print Settings", "allow_print_for_draft", 0
			),
			"cancelled": lambda: frappe.db.set_value("Sales Invoice", self.invoice, "docstatus", 2),
		}
		for case, change in cases.items():
			with self.subTest(case):
				self.sender()
				self._set_connected(1)
				frappe.db.set_single_value("Print Settings", "allow_print_for_draft", 1)
				frappe.db.set_value("Sales Invoice", self.invoice, "docstatus", 0)
				frappe.db.set_value(INBOUND_DT, {"user": OWNER}, "received_at", now_datetime())
				change()
				frappe.db.commit()
				self.assertFalse(self.ask().get("ok"))
		frappe.db.set_value("Sales Invoice", self.invoice, "docstatus", 0)
		self.assertEqual(self.card(), [])

	def test_never_pay_a_record_that_is_no_document_or_one_they_may_not_print(self):
		with patch("jarvis.whatsapp.own_pdf.privacy.is_pay", return_value=True):
			self.assertFalse(self.ask().get("ok"))
		customer = frappe.db.get_value("Sales Invoice", self.invoice, "customer")
		self.assertFalse(self.ask(doctype="Customer", name=customer).get("ok"))
		with patch("jarvis.whatsapp.own_pdf.frappe.has_permission", side_effect=frappe.PermissionError):
			self.assertFalse(self.ask().get("ok"))
		self.assertEqual(self.card(), [])


class TestSend(OwnPdfCase):
	def parked(self) -> str:
		self.ask()
		return self.card()[0].name

	def test_approved_it_goes_to_their_own_number_once(self):
		name = self.parked()
		with admin() as call:
			self.confirm(name)
			self.confirm(name)
		self.assertEqual(call.call_count, 1)
		self.assertEqual(call.call_args.args[0], "send_document")
		body = call.call_args.kwargs
		self.assertEqual((body["to"], body["document_filename"]), (NUMBER, f"{self.invoice}.pdf"))
		row = frappe.get_all(
			MESSAGE_DT, filters={"to_number": NUMBER}, fields=["status", "reference_name", "sent_by"]
		)
		self.assertEqual(
			[(r.status, r.reference_name, r.sent_by) for r in row], [("Sent", self.invoice, OWNER)]
		)

	def test_a_number_turned_off_after_the_card_gets_nothing(self):
		name = self.parked()
		self.sender(enabled=0)
		with admin() as call:
			self.confirm(name)
		call.assert_not_called()

	def test_a_refusal_is_failed_and_no_answer_stays_queued(self):
		for error, status in (
			(AdminValidationError("closed"), "Failed"),
			(AdminUnreachableError("down"), "Queued"),
		):
			with self.subTest(status):
				frappe.db.delete(MESSAGE_DT, {"to_number": NUMBER})
				frappe.db.delete(PA, {"conversation": self.conv})
				frappe.db.commit()
				name = self.parked()
				with admin(error=error):
					self.confirm(name)
				rows = frappe.get_all(MESSAGE_DT, filters={"to_number": NUMBER}, pluck="status")
				self.assertEqual(rows, [status])

	def test_the_customer_path_is_unchanged(self):
		self.assertFalse(tool.may_have_sent({"error": {"code": "InvalidArgumentError"}}))
		out = self.ask(to=None)  # a draft never goes to a customer
		self.assertIn("Submit the Sales Invoice", str(out))
