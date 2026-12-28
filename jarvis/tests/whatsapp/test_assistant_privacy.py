"""Phone, bank and identity numbers and pay never reach a WhatsApp chat or its answers."""

from unittest.mock import patch

import frappe
from frappe.tests import UnitTestCase

from jarvis.exceptions import PermissionDeniedError
from jarvis.tests.whatsapp._assistant_helpers import CUSTOMER, AssistantCase
from jarvis.tools import _secret_guard, run_report
from jarvis.whatsapp.assistant import privacy

PHONE = "9876501234"
CONTACT = "WA Private Contact"


class TestReads(AssistantCase):
	def setUp(self):
		super().setUp()
		self.conv = self.assistant_chat()
		frappe.delete_doc_if_exists("Contact", CONTACT, force=True)
		doc = frappe.get_doc(
			{
				"doctype": "Contact",
				"first_name": CONTACT,
				"phone_nos": [{"phone": PHONE, "is_primary_mobile_no": 1}],
				"links": [{"link_doctype": "Customer", "link_name": CUSTOMER}],
			}
		).insert(ignore_permissions=True)
		self.contact = doc.name
		frappe.db.commit()
		self.addCleanup(self._drop_contact)

	def _drop_contact(self):
		frappe.set_user("Administrator")
		frappe.delete_doc_if_exists("Contact", self.contact, force=True)
		frappe.db.commit()

	def _plain_chat(self) -> str:
		conversation = self.assistant_chat()
		frappe.db.set_value("Jarvis Conversation", conversation, "whatsapp_assistant", 0)
		frappe.db.commit()
		return conversation

	def test_a_record_comes_without_its_numbers_only_on_whatsapp(self):
		args = {"doctype": "Contact", "name": self.contact}
		hidden = self.tool(self.conv, "get_doc", args)
		self.assertTrue(hidden["ok"], hidden)
		self.assertNotIn(PHONE, frappe.as_json(hidden))
		self.assertIn(CONTACT, frappe.as_json(hidden))
		self.assertIn(PHONE, frappe.as_json(self.tool(self._plain_chat(), "get_doc", args)))

	def test_a_number_cannot_be_selected_or_searched_for(self):
		"""A filter would confirm it one digit at a time."""
		calls = (
			("get_list", {"doctype": "Contact", "fields": ["name", "mobile_no"]}),
			("get_list", {"doctype": "Contact", "filters": {"mobile_no": ["like", "98%"]}}),
			("get_list", {"doctype": "Bank Account", "fields": ["bank_account_no"]}),
			("get_list", {"doctype": "Contact", "fields": ["name"], "order_by": "mobile_no"}),
		)
		for tool, args in calls:
			with self.subTest(args=args):
				error = self.tool(self.conv, tool, args)["error"]
				self.assertEqual(error["code"], "PermissionDeniedError")
				self.assertIn("open Jarvis", error["message"])

	def test_a_query_cannot_read_or_test_it(self):
		phones = {"from": "Contact", "select": ["name", "mobile_no"], "limit": 5}
		search = {
			"from": "Contact",
			"select": ["name"],
			"where": [{"field": "mobile_no", "op": "like", "value": "98%"}],
			"limit": 5,
		}
		for spec in (phones, search):
			with self.subTest(spec=spec):
				hidden = self.tool(self.conv, "query", {"spec": spec})
				self.assertFalse(hidden["ok"], hidden)
				self.assertIn("open Jarvis", hidden["error"]["message"])
				self.assertTrue(self.tool(self._plain_chat(), "query", {"spec": spec})["ok"])

	def test_code_cannot_read_it_either(self):
		code = f"result = get_list('Contact', filters={{'name': {self.contact!r}}}, fields=['name', 'mobile_no'])"
		out = self.tool(self.conv, "compute", {"code": code, "description": "contacts"})
		self.assertNotIn(PHONE, frappe.as_json(out))
		self.assertFalse(out["ok"], out)

	def test_the_rule_ends_with_the_call(self):
		self.tool(self.conv, "get_doc", {"doctype": "Contact", "name": self.contact})
		self.assertFalse(privacy.is_on())
		with patch("jarvis.api.dispatch", side_effect=RuntimeError), self.assertRaises(RuntimeError):
			self.tool(self.conv, "get_doc", {"doctype": "Contact", "name": self.contact})
		self.assertFalse(privacy.is_on())

	def test_a_ledger_code_stays_and_an_email_attachment_is_not_refused(self):
		with patch.object(privacy, "is_on", return_value=True):
			self.assertNotIn("account_number", _secret_guard.secret_fields("Account"))
			self.assertIn("contact_mobile", _secret_guard.secret_fields("Sales Invoice"))
			_secret_guard.refuse_printed_secrets("Sales Invoice")


class TestPayAndReports(UnitTestCase):
	def setUp(self):
		on = patch.object(privacy, "is_on", return_value=True)
		on.start()
		self.addCleanup(on.stop)

	def test_a_pay_record_and_a_pay_report_are_refused(self):
		with patch.object(privacy, "_module", return_value="Payroll"):
			self.assertTrue(_secret_guard.is_secret_doctype("Salary Slip"))
			with self.assertRaisesRegex(PermissionDeniedError, "open Jarvis"):
				run_report._run_report("Salary Register")

	def test_a_report_loses_the_cells_of_a_private_column(self):
		columns = [
			{"fieldname": "party", "label": "Party", "fieldtype": "Link"},
			{"fieldname": "c1", "label": "Mobile No", "fieldtype": "Data"},
			"Bank Account No:Data:120",
			"Account Number:Data:120",
		]
		out = privacy._without_private_cells(
			{
				"columns": columns,
				"result": [["ABC", PHONE, "001122334455", "1100"], {"party": "X", "c1": PHONE}],
			}
		)
		self.assertEqual(out["result"], [["ABC", None, None, "1100"], {"party": "X", "c1": None}])


class TestMask(UnitTestCase):
	def test_numbers_are_hidden_however_they_are_written(self):
		for number in (
			"9876501234",
			"98765 01234",
			"+91 98765 01234",
			"+919876501234",
			"091 98765-01234",
			"919876501234",
			"+1 (415) 555-0132",
			"001122334455",
			"4111 1111 1111 1111",
			"1234 5678 9012",
			"GB82 WEST 1234 5698 7654 32",
			"DE89370400440532013000",
		):
			for text in (f"Call {number}.", f"*{number}*", f"No: {number}, thanks", number):
				with self.subTest(text):
					out = privacy.mask(text)
					self.assertIn(privacy.HIDDEN, out)
					self.assertNotRegex(out, r"\d{4}")

	def test_business_text_is_left_alone(self):
		for text in (
			"Total: ₹ 20,00,000.00 for 100 Nos at ₹20,000",
			"ACC-PINV-2026-00016 was saved on 28-12-2026 at 16:54:23",
			"GSTIN 33ABCDE1234F1Z5, HSN 85287200",
			"TV-4K-55: 6, MOUSE-WL: 20, UPS-1KVA: 26",
			"Balance ₹9876501234.50, INR 9876501234 and Rs. 9876501234",
			"9,87,65,01,234 units, 9876501234.75 in all",
			"Between 2026-01-01 and 2026-12-31",
			"SAL-ORD-2026-00001, SAL-ORD-2026-00002",
		):
			with self.subTest(text):
				self.assertEqual(privacy.mask(text), text)
