"""Quotations, orders, delivery notes and credit notes: whose they are, what they say, and that
no document ever goes out with another one's template."""

import json
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from jarvis.exceptions import InvalidArgumentError
from jarvis.tools import send_whatsapp as tool
from jarvis.whatsapp import api, documents, facts, install, mapping, presets, send, sync

TEMPLATE_DT = "Jarvis WhatsApp Template"
MESSAGE_DT = "Jarvis WhatsApp Message"
SETTINGS_DT = "Jarvis WhatsApp Settings"
_DATES = {"posting_date": "2026-12-01", "transaction_date": "2026-12-01"}


def _row(doctype: str, name: str, **values) -> str:
	"""A bare submitted row: a send reads only these columns."""
	frappe.db.delete(doctype, {"name": name})
	doc = {"doctype": doctype, "name": name, "docstatus": 1, "currency": "INR", "grand_total": 500}
	frappe.get_doc({**doc, **_DATES, **values}).db_insert()
	return name


def _preset(use_for: str) -> dict:
	return next(p for p in presets.PRESETS if p["use_for"] == use_for)


def _template(preset: dict, **over) -> str:
	key = f"{preset['name']}:en"
	frappe.db.delete(TEMPLATE_DT, {"name": key})
	components = [{"type": "HEADER", "format": "DOCUMENT"}, {"type": "BODY", "text": preset["body"]}]
	values = {
		"template_key": key,
		"template_name": preset["name"],
		"language": "en",
		"status": "APPROVED",
		"use_for": preset["use_for"],
		"components": json.dumps(components),
		"fills": json.dumps(list(preset["fills"])),
	}
	frappe.get_doc({"doctype": TEMPLATE_DT, **values, **over}).insert(ignore_permissions=True)
	return key


class _Documents(IntegrationTestCase):
	def setUp(self):
		self.addCleanup(self._cleanup)
		install.ensure_opt_in_field()
		frappe.db.set_single_value(SETTINGS_DT, {"connected": 1, "default_country_code": "91"})
		frappe.db.delete(TEMPLATE_DT)

	def _cleanup(self):
		for doctype in documents.DOCTYPES:
			frappe.db.delete(doctype, {"name": ("like", "WA-DOC-%")})
		for name in frappe.get_all("Contact", {"first_name": ("like", "WA Doc%")}, pluck="name"):
			frappe.delete_doc("Contact", name, force=True, ignore_permissions=True)
		frappe.db.delete(TEMPLATE_DT)
		frappe.db.delete(MESSAGE_DT)
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- a send commits its message row

	def _party(self, doctype: str, **values) -> str:
		name = frappe.get_doc({"doctype": doctype, **values}).insert(ignore_permissions=True).name
		self.addCleanup(frappe.delete_doc, doctype, name, force=True, ignore_permissions=True)
		return name

	def _contact(self, link_doctype: str, link_name: str, mobile: str) -> str:
		return (
			frappe.get_doc(
				{
					"doctype": "Contact",
					"first_name": f"WA Doc {link_doctype}",
					"phone_nos": [{"phone": mobile, "is_primary_mobile_no": 1}],
					"links": [{"link_doctype": link_doctype, "link_name": link_name}],
					install.FIELD: 1,
				}
			)
			.insert(ignore_permissions=True)
			.name
		)


class TestFacts(_Documents):
	def test_every_preset_is_filled_from_a_document_with_its_optional_fields_blank(self):
		rows = {
			"Quotation": {"quotation_to": "Customer", "party_name": "Acme", "customer_name": "Acme Ltd"},
			"Sales Order": {"customer": "Acme"},
			"Delivery Note": {"customer": "Acme"},
			"Purchase Order": {"supplier": "Bolts"},
			"Credit Note": {
				"customer": "Acme",
				"is_return": 1,
				"grand_total": -500,
				"outstanding_amount": -500,
			},
		}
		for use_for, values in rows.items():
			with self.subTest(use_for):
				doctype = "Sales Invoice" if use_for == "Credit Note" else use_for
				doc = documents.load(doctype, _row(doctype, "WA-DOC-1", **values))
				self.assertEqual(mapping.purpose_for(doc), use_for)
				filled = facts.values(doc, _preset(use_for)["fills"])
				self.assertTrue(all(filled), filled)
				self.assertNotIn("-", filled[-1])

	def test_a_purchase_order_is_the_suppliers_even_with_a_customer_on_it(self):
		doc = documents.load(
			"Purchase Order", _row("Purchase Order", "WA-DOC-1", supplier="Bolts", customer="Acme")
		)
		self.assertEqual(documents.party(doc), ("Supplier", "Bolts"))
		self.assertEqual(facts.facts(doc)["supplier"], "Bolts")

	def test_the_contact_is_the_suppliers_or_the_leads(self):
		supplier = self._party("Supplier", supplier_name="WA Doc Bolts")
		lead = self._party("Lead", first_name="WA Doc Lead")
		self._contact("Supplier", supplier, "+91 99999 00041")
		self._contact("Lead", lead, "+91 99999 00042")
		_row("Purchase Order", "WA-DOC-1", supplier=supplier)
		_row("Quotation", "WA-DOC-1", quotation_to="Lead", party_name=lead)
		for doctype, end in (("Purchase Order", "41"), ("Quotation", "42")):
			with self.subTest(doctype):
				found = facts.contact_for(documents.load(doctype, "WA-DOC-1"))
				self.assertEqual((found["number"][-2:], found["opt_in"]), (end, True))


class TestTemplateFits(_Documents):
	def setUp(self):
		super().setUp()
		_row("Quotation", "WA-DOC-1", quotation_to="Customer", party_name="Acme", customer_name="Acme")
		_template(_preset("Invoice"))

	def test_a_quotation_is_never_offered_or_sent_with_an_invoice_template(self):
		self.assertEqual(api.prepare_send("Quotation", "WA-DOC-1")["templates"], [])
		with patch.object(send.client, "send_template") as admin:
			for template in (None, "invoice_pdf_utility"):
				with self.assertRaisesRegex(InvalidArgumentError, "Quotation"):
					tool.resolve_send("Quotation", "WA-DOC-1", template=template, to="+91 99999 00001")
			with self.assertRaisesRegex(frappe.ValidationError, "not for a Quotation"):
				send.send_document(
					"Quotation",
					"WA-DOC-1",
					template="invoice_pdf_utility",
					language="en",
					to="+91 99999 00001",
					opt_in_confirmed=True,
				)
		admin.assert_not_called()

	def test_its_own_template_is_picked_and_sent_with_the_pdf(self):
		_template(_preset("Quotation"))
		sent = {"wamid": "wamid.DOC", "status": "accepted"}
		with (
			patch.object(send, "make_pdf", return_value=b"%PDF"),
			patch.object(send.client, "send_template", return_value=sent) as admin,
		):
			tool.send_whatsapp("Quotation", "WA-DOC-1", to="+91 99999 00001", opt_in_confirmed=True)
		admin.assert_called_once()
		row = frappe.get_last_doc(MESSAGE_DT)
		self.assertEqual((row.reference_doctype, row.template), ("Quotation", "quotation_pdf_utility"))

	def test_a_template_for_any_invoice_is_not_for_any_document(self):
		invoice = frappe._dict(doctype="Sales Invoice")
		credit = frappe._dict(doctype="Sales Invoice", is_return=1)
		quotation = frappe._dict(doctype="Quotation")
		self.assertTrue(mapping.fits(invoice, None))
		self.assertTrue(mapping.fits(invoice, "Receipt"))
		for doc, use_for in ((credit, ""), (credit, "Receipt"), (quotation, ""), (invoice, "Quotation")):
			self.assertFalse(mapping.fits(doc, use_for))

	def test_a_blank_value_is_named(self):
		_template(_preset("Quotation"), fills=json.dumps(["customer", "number", "valid_until", "total"]))
		with self.assertRaisesRegex(InvalidArgumentError, "Valid until"):
			tool.resolve_send("Quotation", "WA-DOC-1", to="+91 99999 00001")

	def test_a_mapping_takes_only_what_the_document_has(self):
		key = _template(_preset("Quotation"))
		with self.assertRaises(frappe.ValidationError):
			api.set_template_mapping(key, "Quotation", json.dumps(["customer", "number", "date", "due"]))


class TestGuess(IntegrationTestCase):
	def _guess(self, body: str, name: str = "custom") -> dict:
		return mapping.guess(name, [{"type": "BODY", "text": body}])

	def test_the_words_say_which_document_it_is(self):
		for body, use_for in (
			("Your credit note {{1}} against invoice {{2}} is ready.", "Credit Note"),
			("Your quotation {{1}} for {{2}} is valid until {{3}}.", "Quotation"),
			("Hello {{1}}, please find purchase order {{2}} attached.", "Purchase Order"),
			("Invoice {{1}} for your order {{2}} is attached.", "Invoice"),
		):
			with self.subTest(use_for):
				self.assertEqual(self._guess(body)["use_for"], use_for)

	def test_the_values_are_ones_the_document_has(self):
		credit = self._guess("Your credit note {{1}} against invoice {{2}} is ready.")
		self.assertEqual(credit["fills"], ["number", "against"])
		quotation = self._guess("Your quotation {{1}} for {{2}} is valid until {{3}}.")
		self.assertEqual(quotation["fills"], ["number", "total", "valid_until"])
		order = self._guess("Hello {{1}}, please find purchase order {{2}} attached.")
		self.assertEqual(order["fills"], ["supplier", "number"])

	def test_a_renamed_copy_of_a_preset_is_still_for_its_document(self):
		for preset in presets.PRESETS:
			with self.subTest(preset["name"]):
				guess = self._guess(preset["body"], "my_copy")
				self.assertEqual(guess["use_for"], preset["use_for"])
				self.assertLessEqual(set(guess["fills"]), set(mapping.FACTS_FOR[preset["use_for"]]))
		paid = self._guess("We have received your payment of {{1}} for your order {{2}}.")
		self.assertEqual(paid["use_for"], "Receipt")

	def test_a_changed_text_gets_values_of_the_purpose_the_user_chose(self):
		key = _template(_preset("Quotation"), fills=json.dumps(["customer"]))
		self.addCleanup(frappe.db.delete, TEMPLATE_DT, {"name": key})
		body = [{"type": "BODY", "text": "Hello {{1}}, invoice {{2}} for {{3}} is due on {{4}} by {{5}}."}]
		fills = json.loads(sync._mapping_update(key, {"name": "changed", "components": body})["fills"])
		self.assertEqual(len(fills), 5)
		self.assertLessEqual(set(fills), set(mapping.FACTS_FOR["Quotation"]))

	def test_every_preset_and_replacement_uses_known_facts(self):
		for preset in presets.PRESETS:
			self.assertLessEqual(set(preset["fills"]), set(mapping.FACTS_FOR[preset["use_for"]]))
		for use_for, instead in mapping._INSTEAD_FOR.items():
			known = mapping.FACTS_FOR[use_for]
			replaced = mapping._INSTEAD | instead
			self.assertTrue(all(replaced.get(f, f) in known for f in mapping._INVOICE_FACTS), use_for)
