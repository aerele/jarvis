"""A PDF to the person who asked: after an approval, to their own number, and once."""

from unittest.mock import patch

import frappe
from frappe.utils import add_to_date, now_datetime

from jarvis.exceptions import AdminUnreachableError, AdminValidationError, InvalidArgumentError
from jarvis.tests._pending_action_helpers import CONV, OTHER, OWNER, PA, as_user
from jarvis.tests.test_send_whatsapp import TEMPLATE_DT, _make_template
from jarvis.tests.whatsapp._assistant_helpers import (
	CUSTOMER,
	INBOUND_DT,
	MESSAGE_DT,
	NUMBER,
	SETTINGS_DT,
	AssistantCase,
	admin,
	draft_args,
)
from jarvis.whatsapp import api, install, own_pdf
from jarvis.whatsapp.assistant import buttons, turn_end

STRANGER = "919812345678"
PDF = b"%PDF-1.4 test"
CONTACT_NUMBER = "919999900077"


def _commit() -> None:
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- parking and sending commit and roll back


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
		_commit()

	def _set_connected(self, value) -> None:
		frappe.db.set_single_value(SETTINGS_DT, "connected", value or 0)
		_commit()

	def ask(self, user=OWNER, **over) -> dict:
		args = {"doctype": "Sales Invoice", "name": self.invoice, "to": "me", **over}
		return self.tool(self.conv, "send_whatsapp", args, user)

	def card(self):
		fields = ["name", "status", "card", "summary", "kind"]
		return frappe.get_all(PA, filters={"conversation": self.conv}, fields=fields)

	def heard(self) -> str:
		"""What the person reads on WhatsApp when the turn ends."""
		turn_end.on_turn_end(self.conv)
		return "\n".join(self.sent_texts())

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
		heard = self.heard()
		self.assertIn(f"send you the PDF of Sales Invoice {self.invoice}", heard)
		for raw in ("send_whatsapp", "me:", NUMBER):
			self.assertNotIn(raw, heard)

	def test_the_model_cannot_choose_another_number(self):
		frappe.db.set_value("Sales Invoice", self.invoice, "docstatus", 1)
		_commit()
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
				_commit()
				self.assertFalse(self.ask().get("ok"))
		frappe.db.set_value("Sales Invoice", self.invoice, "docstatus", 0)
		self.assertEqual(self.card(), [])

	def test_never_pay_a_record_that_is_no_document_or_one_they_may_not_print(self):
		for doctype in (
			"Leave Encashment",
			"Job Offer",
			"Employee Promotion",
			"Full and Final Statement",
		):  # known without HRMS
			with self.subTest(doctype), self.assertRaises(InvalidArgumentError):
				own_pdf._check_document(doctype, "X")
		meta = frappe._dict(fields=[frappe._dict(fieldname="revised_ctc")], is_submittable=1)
		with patch.object(own_pdf.privacy.frappe, "get_meta", return_value=meta):
			self.assertTrue(own_pdf.privacy.shows_pay("Sales Invoice"))  # a site's own salary field
		self.assertFalse(own_pdf.privacy.shows_pay("Sales Invoice"))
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
		self.assertEqual(api._history("Sales Invoice", self.invoice), [])  # the customer got nothing
		body = call.call_args.kwargs
		self.assertEqual((body["to"], body["document_filename"]), (NUMBER, f"{self.invoice}.pdf"))
		row = frappe.get_all(
			MESSAGE_DT, filters={"to_number": NUMBER}, fields=["status", "reference_name", "sent_by"]
		)
		self.assertEqual(
			[(r.status, r.reference_name, r.sent_by) for r in row], [("Sent", self.invoice, OWNER)]
		)

	def test_a_pdf_that_fails_sent_nothing_and_says_so(self):
		name = self.parked()
		self.printed.side_effect = OSError("wkhtmltopdf died")
		with admin() as call:
			self.confirm(name)
		call.assert_not_called()
		self.assertEqual(frappe.db.count(MESSAGE_DT, {"to_number": NUMBER}), 0)
		self.assertEqual(frappe.db.get_value(PA, name, ["status", "reason_code"]), ("Failed", "not_sent"))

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
				_commit()
				name = self.parked()
				with admin(error=error):
					self.confirm(name)
				rows = frappe.get_all(MESSAGE_DT, filters={"to_number": NUMBER}, pluck="status")
				self.assertEqual(rows, [status])


class TestToTheCustomer(OwnPdfCase):
	"""The ordinary send, asked for from WhatsApp."""

	def setUp(self):
		super().setUp()
		self.addCleanup(self._drop_customer_rows)
		install.ensure_opt_in_field()
		frappe.db.set_value("Sales Invoice", self.invoice, "docstatus", 1)
		_make_template()
		self.contact("Accounts", CONTACT_NUMBER)

	def contact(self, first_name: str, number: str) -> None:
		contact = frappe.get_doc(
			{
				"doctype": "Contact",
				"first_name": first_name,
				"phone_nos": [{"phone": f"+{number}", "is_primary_mobile_no": 1}],
				"links": [{"link_doctype": "Customer", "link_name": CUSTOMER}],
			}
		).insert(ignore_permissions=True)
		frappe.db.set_value("Contact", contact.name, install.FIELD, 1)
		_commit()

	def _drop_customer_rows(self) -> None:
		self._drop_contacts()
		frappe.db.delete(TEMPLATE_DT)
		frappe.db.delete(MESSAGE_DT, {"to_number": CONTACT_NUMBER})
		_commit()

	def _drop_contacts(self) -> None:
		filters = {"link_name": CUSTOMER, "parenttype": "Contact"}
		for name in frappe.get_all("Dynamic Link", filters=filters, pluck="parent"):
			frappe.delete_doc("Contact", name, force=True, ignore_permissions=True)
		_commit()

	def test_it_waits_in_jarvis_then_goes_out_once(self):
		out = self.ask(to=None)
		self.assertTrue(out.get("ok"), out)
		(row,) = self.card()
		self.assertIsNone(buttons.offer(row.name))
		heard = self.heard()
		self.assertIn(f"send Sales Invoice {self.invoice} on WhatsApp", heard)
		self.assertIn("approval in Jarvis", heard)
		self.assertNotIn("send_whatsapp", heard)
		self.assertNotIn(CONTACT_NUMBER[2:], heard)
		with admin() as call:
			self.confirm(row.name)
			self.confirm(row.name)
		self.assertEqual([c.args[0] for c in call.call_args_list], ["send_template"])
		self.assertEqual(call.call_args.kwargs["to"], CONTACT_NUMBER)

	def test_what_is_missing_is_said_without_a_number(self):
		self.contact("Stores", "919999900078")
		several = str(self.ask(to=None))
		self.assertIn("several Contacts", several)
		self.assertNotIn("99999000", several)
		self._drop_contacts()
		self.assertIn("no WhatsApp number is known", str(self.ask(to=None)))
		frappe.db.delete(TEMPLATE_DT)
		_commit()
		self.assertIn("No approved WhatsApp templates", str(self.ask(to=None)))
		self.assertEqual(self.card(), [])

	def test_a_draft_never_goes_to_a_customer(self):
		frappe.db.set_value("Sales Invoice", self.invoice, "docstatus", 0)
		_commit()
		self.assertIn("Submit the Sales Invoice", str(self.ask(to=None)))
