"""Send on WhatsApp fills itself: a template's mapping is guessed once, kept by every sync,
and used to pick the template for an invoice and fill its values."""

import json
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, fmt_money, today

from jarvis.tests._share_helpers import as_user, make_user
from jarvis.whatsapp import api, facts, install, mapping, sync

TEMPLATE_DT = "Jarvis WhatsApp Template"
DUNNING = "Dear {{1}}, invoice {{2}} for {{3}} was due on {{4}}. Regards, {{5}}"


def _components(body: str, examples: list[str] | None = None) -> list[dict]:
	component = {"type": "BODY", "text": body}
	if examples:
		component["example"] = {"body_text": [examples]}
	return [component]


def _invoice(**over):
	base = {
		"doctype": "Sales Invoice",
		"name": "INV-0042",
		"customer": "CUST-1",
		"customer_name": "Acme Traders",
		"currency": "INR",
		"grand_total": 1500,
		"outstanding_amount": 500,
		"posting_date": "2026-12-01",
		"due_date": add_days(today(), 10),
		"company": "Jarvis Demo Co",
	}
	return frappe._dict({**base, **over})


class TestGuess(IntegrationTestCase):
	def test_a_preset_is_mapped_exactly(self):
		guess = mapping.guess("payment_receipt_utility", _components("Hello {{1}}, payment of {{2}}"))
		self.assertEqual(guess, {"use_for": "Receipt", "fills": ["customer", "paid", "invoice", "today"]})

	def test_the_words_before_a_variable_name_it(self):
		guess = mapping.guess("dunning_template", _components(DUNNING))
		self.assertEqual(guess["fills"], ["customer", "invoice", "amount", "due", "company"])
		self.assertEqual(guess["use_for"], "Reminder")

	def test_example_values_name_a_variable_the_words_do_not(self):
		body = "Ref {{1}}, value {{2}}, on {{3}} ok"
		guess = mapping.guess("custom", _components(body, ["INV-0042", "₹1,200.00", "15 Jan 2027"]))
		self.assertEqual(guess["fills"], ["invoice", "amount", "due"])

	def test_a_template_without_variables_still_gets_a_purpose(self):
		guess = mapping.guess("invoice_ready", _components("Your invoice is ready. Thank you."))
		self.assertEqual(guess, {"use_for": "Invoice", "fills": []})


class TestPickAndFill(IntegrationTestCase):
	def test_the_purpose_follows_the_invoice_state(self):
		self.assertEqual(mapping.purpose_for(_invoice(outstanding_amount=0)), "Receipt")
		self.assertEqual(mapping.purpose_for(_invoice(due_date=add_days(today(), -1))), "Reminder")
		self.assertEqual(mapping.purpose_for(_invoice()), "Invoice")
		self.assertEqual(mapping.purpose_for(frappe._dict(doctype="Payment Request")), "Invoice")

	def test_a_ready_template_for_the_state_is_suggested_first(self):
		templates = [
			{"key": "a:en", "use_for": "Invoice", "ready": True},
			{"key": "b:en", "use_for": "Reminder", "ready": True},
			{"key": "c:en", "use_for": "Reminder", "ready": False},
		]
		self.assertEqual(mapping.suggest(_invoice(due_date=add_days(today(), -1)), templates), "b:en")
		# No receipt template: the first one that can be filled completely.
		self.assertEqual(mapping.suggest(_invoice(outstanding_amount=0), templates), "a:en")
		self.assertEqual(mapping.suggest(_invoice(), []), "")

	def test_without_a_template_for_the_state_an_invoice_template_with_values_wins(self):
		templates = [
			{
				"key": "dunning_static:en",
				"use_for": "Reminder",
				"ready": True,
				"components": _components("Please pay."),
			},
			{"key": "hello_world:en", "use_for": "", "ready": True, "components": _components("Hi {{1}}")},
			{
				"key": "reminder:en",
				"use_for": "Reminder",
				"ready": True,
				"components": _components("Dear {{1}}"),
			},
		]
		self.assertEqual(mapping.suggest(_invoice(), templates), "reminder:en")

	def test_a_due_date_label_is_the_due_date_not_the_invoice_date(self):
		body = "Invoice Date:{{1}}\nDue Date:{{2}}\nOutstanding Amount:{{3}}"
		self.assertEqual(
			mapping.guess("custom", _components(body))["fills"], ["invoice_date", "due", "amount"]
		)

	def test_values_come_from_the_invoice_in_mapping_order(self):
		values = facts.values(_invoice(), ["invoice", "customer", "total", "company", "invoice_date"])
		self.assertEqual(
			values,
			["INV-0042", "Acme Traders", fmt_money(1500, currency="INR"), "Jarvis Demo Co", "01 Dec 2026"],
		)


class TestMappingIsKept(IntegrationTestCase):
	def setUp(self):
		self.addCleanup(self._cleanup)
		self._cleanup()

	def _cleanup(self):
		frappe.db.delete(TEMPLATE_DT)
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- sync and save commit, so cleanup must too

	def _sync(self, body=DUNNING):
		row = {
			"name": "dunning_template",
			"language": "en",
			"status": "APPROVED",
			"components": _components(body),
		}
		with patch("jarvis.whatsapp.sync.client.list_templates", return_value={"templates": [row]}):
			sync.refresh_templates()

	def _stored(self):
		row = frappe.db.get_value(TEMPLATE_DT, "dunning_template:en", ["use_for", "fills"], as_dict=True)
		return row.use_for, json.loads(row.fills)

	def test_sync_guesses_once_and_then_keeps_what_the_user_saved(self):
		self._sync()
		self.assertEqual(self._stored(), ("Reminder", ["customer", "invoice", "amount", "due", "company"]))
		saved = ["company", "invoice", "total", "due", "customer"]
		api.set_template_mapping("dunning_template:en", "Invoice", json.dumps(saved))
		self._sync()
		self.assertEqual(self._stored(), ("Invoice", saved))

	def test_a_template_whose_text_changed_is_guessed_again(self):
		self._sync()
		api.set_template_mapping("dunning_template:en", "Invoice", json.dumps(["company"] * 5))
		self._sync("Dear {{1}}, invoice {{2}} is ready.")
		self.assertEqual(self._stored(), ("Invoice", ["customer", "invoice"]))

	def test_a_mapping_must_fill_every_variable_with_a_known_fact(self):
		self._sync()
		for use_for, fills in (
			("", ["customer"]),
			("", ["customer", "invoice", "amount", "due", "shoe_size"]),
			("Spam", []),
		):
			with self.assertRaises(frappe.ValidationError):
				api.set_template_mapping("dunning_template:en", use_for, json.dumps(fills))


class TestRecipient(IntegrationTestCase):
	"""Who a document is for decides the opt-in check, so it is read from the document itself."""

	def setUp(self):
		customer = frappe.get_doc({"doctype": "Customer", "customer_name": "WA Recipient Test"}).insert(
			ignore_permissions=True
		)
		contact = frappe.get_doc(
			{
				"doctype": "Contact",
				"first_name": "WA Recipient",
				# Contact copies its primary mobile from this table into mobile_no on save.
				"phone_nos": [{"phone": "+91 99999 00007", "is_primary_mobile_no": 1}],
			}
		).insert(ignore_permissions=True)
		frappe.db.set_value("Customer", customer.name, "customer_primary_contact", contact.name)
		self.customer, self.contact = customer.name, contact.name

	def test_a_payment_request_finds_its_customers_contact(self):
		request = frappe._dict(
			doctype="Payment Request", party_type="Customer", party=self.customer, phone_number=""
		)
		self.assertEqual(
			facts.contact_for(request),
			{
				"contact": self.contact,
				"number": "+91 99999 00007",
				"mobile": "+91 99999 00007",
				"opt_in": False,
			},
		)

	def test_no_contact_means_consent_is_unknown_and_the_typed_number_is_offered(self):
		request = frappe._dict(
			doctype="Payment Request", party_type="Supplier", party="X", phone_number="+91 99999 00008"
		)
		self.assertEqual(
			facts.contact_for(request),
			{"contact": "", "number": "+91 99999 00008", "mobile": "", "opt_in": False},
		)


class TestRecipientFromLinkedContacts(IntegrationTestCase):
	"""With no contact on the invoice and no primary contact, the customer's linked Contacts
	are used. Opt-in always follows the number that gets the message."""

	def setUp(self):
		self.customer = (
			frappe.get_doc({"doctype": "Customer", "customer_name": "WA Linked Test"})
			.insert(ignore_permissions=True)
			.name
		)

	def _contact(self, first_name: str, mobile: str, opt_in: bool) -> str:
		contact = frappe.get_doc(
			{
				"doctype": "Contact",
				"first_name": first_name,
				"phone_nos": [{"phone": mobile, "is_primary_mobile_no": 1}] if mobile else [],
				"links": [{"link_doctype": "Customer", "link_name": self.customer}],
			}
		).insert(ignore_permissions=True)
		if opt_in and install.has_opt_in_field():
			frappe.db.set_value("Contact", contact.name, install.FIELD, 1)
		return contact.name

	def _invoice(self):
		return frappe._dict(doctype="Sales Invoice", customer=self.customer, contact_person=None)

	def test_the_one_linked_contact_with_a_mobile_is_used(self):
		self._contact("No Phone", "", opt_in=False)
		only = self._contact("Accounts", "+91 99999 00011", opt_in=True)
		self.assertEqual(
			facts.contact_for(self._invoice()),
			{
				"contact": only,
				"number": "+91 99999 00011",
				"mobile": "+91 99999 00011",
				"opt_in": install.has_opt_in_field(),
			},
		)

	def test_several_linked_contacts_are_offered_as_choices(self):
		first = self._contact("First", "+91 99999 00012", opt_in=True)
		second = self._contact("Second", "+91 99999 00013", opt_in=False)
		found = facts.contact_for(self._invoice())
		self.assertEqual((found["contact"], found["number"], found["opt_in"]), ("", "", False))
		self.assertEqual([c["contact"] for c in found["choices"]], [first, second])

	def test_a_number_typed_on_the_invoice_is_judged_by_who_holds_it(self):
		# The invoice's contact opted in but has no mobile: the typed number is someone else's.
		own = self._contact("No Mobile", "", opt_in=True)
		other = self._contact("Warehouse", "+91 99999 00016", opt_in=False)
		invoice = frappe._dict(
			doctype="Sales Invoice",
			customer=self.customer,
			contact_person=own,
			contact_mobile="+91 99999 00016",
		)
		self.assertEqual(
			facts.contact_for(invoice),
			{"contact": other, "number": "+91 99999 00016", "mobile": "", "opt_in": False},
		)
		# What the card shows is what Confirm, passing the number as `to`, decides.
		self.assertEqual(facts.contact_for(invoice, "+91 99999 00016")["opt_in"], False)

	def test_a_typed_number_beside_several_contacts_takes_its_holders_opt_in(self):
		self._contact("First", "+91 99999 00017", opt_in=False)
		second = self._contact("Second", "+91 99999 00018", opt_in=True)
		invoice = frappe._dict(
			doctype="Sales Invoice",
			customer=self.customer,
			contact_person=None,
			contact_mobile="+91 99999 00018",
		)
		opted = install.has_opt_in_field()
		self.assertEqual(
			facts.contact_for(invoice),
			{
				"contact": second,
				"number": "+91 99999 00018",
				"mobile": "+91 99999 00018" if opted else "",
				"opt_in": opted,
			},
		)

	def test_a_number_shared_with_an_opted_in_contact_counts_as_opted_in(self):
		# The invoice's own contact did not opt in; another of the customer's contacts holds
		# the same number and did. The card and Confirm must agree on it.
		own = self._contact("Own", "+91 99999 00019", opt_in=False)
		sibling = self._contact("Sibling", "+91 99999 00019", opt_in=True)
		invoice = frappe._dict(doctype="Sales Invoice", customer=self.customer, contact_person=own)
		found = facts.contact_for(invoice)
		at_confirm = facts.contact_for(invoice, found["number"])
		self.assertEqual(found["opt_in"], at_confirm["opt_in"])
		self.assertEqual(found["opt_in"], install.has_opt_in_field())
		if install.has_opt_in_field():
			self.assertEqual(found["contact"], sibling)

	def test_a_contact_without_a_mobile_falls_back_to_the_customers_contacts(self):
		own = self._contact("No Mobile", "", opt_in=False)
		other = self._contact("Accounts", "+91 99999 00020", opt_in=True)
		invoice = frappe._dict(doctype="Sales Invoice", customer=self.customer, contact_person=own)
		found = facts.contact_for(invoice)
		self.assertEqual((found["contact"], found["number"]), (other, "+91 99999 00020"))

	def test_opt_in_follows_the_number_passed_as_to(self):
		opted = self._contact("Opted", "+91 99999 00014", opt_in=True)
		frappe.db.set_value("Customer", self.customer, "customer_primary_contact", opted)
		other = self._contact("Other", "+91 99999 00015", opt_in=False)
		invoice = self._invoice()

		self.assertEqual(facts.contact_for(invoice, "+919999900014")["contact"], opted)
		self.assertEqual(facts.contact_for(invoice, "+919999900014")["opt_in"], install.has_opt_in_field())
		# The primary contact opted in, but this number is another Contact's.
		self.assertEqual(
			facts.contact_for(invoice, "+91 99999 00015"),
			{"contact": other, "number": "+91 99999 00015", "opt_in": False},
		)
		# The same number written another way, with the site's default country code.
		frappe.db.set_single_value("Jarvis WhatsApp Settings", "default_country_code", "91")
		self.addCleanup(frappe.db.set_single_value, "Jarvis WhatsApp Settings", "default_country_code", "")
		self.assertEqual(facts.contact_for(invoice, "099999-00014")["contact"], opted)
		# A number no Contact owns: consent is unknown.
		self.assertEqual(
			facts.contact_for(invoice, "+91 99999 00099"),
			{"contact": "", "number": "+91 99999 00099", "opt_in": False},
		)

	def test_contacts_that_share_a_number_are_one_recipient(self):
		self._contact("Old", "+91 99999 00016", opt_in=False)
		opted = self._contact("New", "+91 99999 00016 ", opt_in=True)
		found = facts.contact_for(self._invoice())
		self.assertNotIn("choices", found)
		self.assertEqual(found["number"], "+91 99999 00016")
		if install.has_opt_in_field():
			self.assertEqual((found["contact"], found["opt_in"]), (opted, True))

	def test_a_user_sees_only_the_contacts_they_may_read(self):
		# The numbers and names reach the card and the "which number"
		# error, so they are read with the user's permissions.
		first = self._contact("First", "+91 99999 00031", opt_in=True)
		second = self._contact("Second", "+91 99999 00032", opt_in=False)
		reader = make_user("wa-contact-reader@example.com", role="Accounts User")
		# Only "All": reads the Contacts it owns, and the Administrator made these.
		stranger = make_user("wa-contact-stranger@example.com", role=None)
		with as_user(reader):
			found = facts.contact_for(self._invoice())
		self.assertEqual([c["contact"] for c in found["choices"]], [first, second])
		with as_user(stranger):
			self.assertEqual(
				facts.contact_for(self._invoice()),
				{"contact": "", "number": "", "mobile": "", "opt_in": False},
			)
			self.assertEqual(
				facts.contact_for(self._invoice(), "+91 99999 00031"),
				{"contact": "", "number": "+91 99999 00031", "opt_in": False},
			)
