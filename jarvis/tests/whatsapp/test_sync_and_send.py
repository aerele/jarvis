"""Tenant side of WhatsApp: pulling events safely, and sending at most once."""

import json
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import fmt_money

from jarvis.exceptions import (
	AdminAuthError,
	AdminContractError,
	AdminRateLimitedError,
	AdminUnreachableError,
)
from jarvis.tests._role_guard import enforced_role_guards
from jarvis.whatsapp import numbers, send, sync

SETTINGS_DT = "Jarvis WhatsApp Settings"
MESSAGE_DT = "Jarvis WhatsApp Message"
TEMPLATE_DT = "Jarvis WhatsApp Template"
INVOICE = "ACC-SINV-TEST-WA"
FILLS = ["customer", "invoice", "amount", "due"]


def _template(status="APPROVED", components=None, name="invoice_pdf_utility", fills=FILLS):
	components = components or [
		{"type": "HEADER", "format": "DOCUMENT"},
		{"type": "BODY", "text": "Hi {{1}}, invoice {{2}} for {{3}} due {{4}}."},
	]
	key = f"{name}:en"
	frappe.db.delete(TEMPLATE_DT, {"name": key})
	frappe.get_doc(
		{
			"doctype": TEMPLATE_DT,
			"template_key": key,
			"template_name": name,
			"language": "en",
			"status": status,
			"components": json.dumps(components),
			"fills": None if fills is None else json.dumps(fills),
		}
	).insert(ignore_permissions=True)


def _message(wamid="wamid.1", status="Sent") -> str:
	return (
		frappe.get_doc(
			{
				"doctype": MESSAGE_DT,
				"idempotency_key": frappe.generate_hash(length=24),
				"to_number": "919999900001",
				"status": status,
				"wamid": wamid,
			}
		)
		.insert(ignore_permissions=True)
		.name
	)


_UNKNOWN_TEMPLATE = {
	"seq": 2,
	"kind": "template_status",
	"name": "made_in_meta",
	"language": "en",
	"value": "APPROVED",
}


def _status(wamid, status, seq=1, **extra):
	return {"seq": seq, "kind": "status", "wamid": wamid, "status": status, "timestamp": 1700000000, **extra}


class TestSync(FrappeTestCase):
	def setUp(self):
		self.addCleanup(self._cleanup)
		frappe.db.set_single_value(SETTINGS_DT, {"connected": 1, "cursor": 0})

	def _cleanup(self):
		frappe.db.delete(MESSAGE_DT)
		frappe.db.delete(TEMPLATE_DT)
		frappe.db.set_single_value(SETTINGS_DT, {"connected": 0, "cursor": 0, "last_error": ""})
		frappe.db.commit()

	def _pull(self, *pages):
		acked = []
		with (
			patch("jarvis.whatsapp.sync.client.pull_events", side_effect=list(pages)),
			patch("jarvis.whatsapp.sync.client.ack_events", side_effect=lambda seq: acked.append(seq)),
		):
			sync.pull()
		return acked

	def test_status_moves_forward_only_and_failed_always_lands(self):
		name = _message()
		self._pull(
			{"items": [_status("wamid.1", "read", 1), _status("wamid.1", "delivered", 2)], "next_seq": 2}
		)
		self.assertEqual(frappe.db.get_value(MESSAGE_DT, name, "status"), "Read")
		self._pull(
			{
				"items": [_status("wamid.1", "failed", 3, error_code="131026", error_message="x")],
				"next_seq": 3,
			}
		)
		self.assertEqual(frappe.db.get_value(MESSAGE_DT, name, "status"), "Failed")

	def test_cursor_is_saved_and_the_ack_follows_the_apply(self):
		_message()
		acked = self._pull({"items": [_status("wamid.1", "delivered", 5)], "next_seq": 5})
		self.assertEqual(acked, [5])
		self.assertEqual(frappe.db.get_single_value(SETTINGS_DT, "cursor"), 5)

	def test_a_failing_ack_does_not_lose_applied_events_or_the_cursor(self):
		name = _message()
		with (
			patch(
				"jarvis.whatsapp.sync.client.pull_events",
				return_value={"items": [_status("wamid.1", "read", 7)], "next_seq": 7},
			),
			patch("jarvis.whatsapp.sync.client.ack_events", side_effect=AdminUnreachableError("down")),
		):
			sync.pull()
		self.assertEqual(frappe.db.get_value(MESSAGE_DT, name, "status"), "Read")
		self.assertEqual(frappe.db.get_single_value(SETTINGS_DT, "cursor"), 7)
		self.assertIn("down", frappe.db.get_single_value(SETTINGS_DT, "last_error"))

	def test_a_status_that_beats_the_send_reply_is_applied_once_the_wamid_is_known(self):
		self._pull({"items": [_status("wamid.EARLY", "delivered", 1)], "next_seq": 1})
		name = _message("wamid.EARLY", status="Sent")
		sync.apply_orphan("wamid.EARLY")
		self.assertEqual(frappe.db.get_value(MESSAGE_DT, name, "status"), "Delivered")

	def test_an_empty_page_writes_nothing_and_acks_nothing(self):
		frappe.db.set_single_value(SETTINGS_DT, "cursor", 9)
		acked = self._pull({"items": [], "next_seq": 9})
		self.assertEqual(acked, [])
		self.assertEqual(frappe.db.get_single_value(SETTINGS_DT, "cursor"), 9)

	def test_a_page_that_fails_half_way_is_not_kept_without_its_cursor(self):
		name = _message()
		frappe.db.commit()  # the pull rolls back what it could not finish
		page = {"items": [_status("wamid.1", "read", 1), _UNKNOWN_TEMPLATE], "next_seq": 2}
		with patch("jarvis.whatsapp.sync.client.list_templates", side_effect=RuntimeError("bug")):
			acked = self._pull(page)
		self.assertEqual(acked, [])
		self.assertEqual(frappe.db.get_value(MESSAGE_DT, name, "status"), "Sent")
		self.assertEqual(frappe.db.get_single_value(SETTINGS_DT, "cursor"), 0)
		self.assertIn("bug", frappe.db.get_single_value(SETTINGS_DT, "last_error"))

	def test_the_template_list_is_fetched_before_a_row_is_written(self):
		name = _message()
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- the pull commits its page
		seen = []

		def listed(method, **kwargs):
			seen.append((method, kwargs["timeout_s"], frappe.db.get_value(MESSAGE_DT, name, "status")))
			row = {"name": "made_in_meta", "language": "en", "status": "APPROVED", "components": []}
			return {"templates": [row]}

		page = {"items": [_status("wamid.1", "read", 1), _UNKNOWN_TEMPLATE], "next_seq": 2}
		with patch("jarvis.whatsapp.client._call", side_effect=listed):
			self.assertEqual(self._pull(page), [2])
		self.assertEqual(seen, [("list_templates", 45, "Sent")])
		self.assertEqual(frappe.db.get_value(MESSAGE_DT, name, "status"), "Read")
		self.assertTrue(frappe.db.exists(TEMPLATE_DT, "made_in_meta:en"))

	def test_a_malformed_event_is_skipped_and_the_page_still_moves_on(self):
		name = _message()
		broken = [{"seq": 1, "kind": "status"}, {"seq": 2, "kind": "template_status"}, None]
		page = {"items": [*broken, _status("wamid.1", "read", 3)], "next_seq": 3}
		self.assertEqual(self._pull(page), [3])
		self.assertEqual(frappe.db.get_value(MESSAGE_DT, name, "status"), "Read")
		self.assertEqual(frappe.db.get_single_value(SETTINGS_DT, "cursor"), 3)
		self.assertTrue(frappe.db.exists("Error Log", {"method": "whatsapp sync: malformed event skipped"}))

	def test_a_refused_template_refresh_skips_those_events_and_statuses_still_land(self):
		name = _message()
		page = {"items": [_status("wamid.1", "read", 1), _UNKNOWN_TEMPLATE], "next_seq": 2}
		for refusal in (AdminUnreachableError("down"), AdminContractError("no number", code="NoAccount")):
			frappe.db.set_single_value(SETTINGS_DT, "cursor", 0)
			with patch("jarvis.whatsapp.sync.client.list_templates", side_effect=refusal):
				acked = self._pull(page)
			self.assertEqual(acked, [2])
			self.assertEqual(frappe.db.get_value(MESSAGE_DT, name, "status"), "Read")
			self.assertEqual(frappe.db.get_single_value(SETTINGS_DT, "cursor"), 2)
			self.assertFalse(frappe.db.exists(TEMPLATE_DT, "made_in_meta:en"))

	def test_template_approval_updates_the_cache(self):
		_template(status="PENDING")
		item = {
			"seq": 1,
			"kind": "template_status",
			"name": "invoice_pdf_utility",
			"language": "en",
			"value": "APPROVED",
			"reason": "NONE",
		}
		self._pull({"items": [item], "next_seq": 1})
		self.assertEqual(frappe.db.get_value(TEMPLATE_DT, "invoice_pdf_utility:en", "status"), "APPROVED")

	def test_numbers_need_a_country_code_unless_the_site_has_a_default(self):
		self.assertEqual(numbers.to_whatsapp_number("+91 99999-00000"), "919999900000")
		self.assertEqual(numbers.to_whatsapp_number("0091 99999 00000"), "919999900000")
		self.assertEqual(numbers.to_whatsapp_number("099999 00000", "91"), "919999900000")
		for bad in ("99999 00000", "+12", "abc", "+٩١ ٩٩٩٩٩ ٠٠٠٠٠"):
			with self.assertRaises(numbers.BadNumber):
				numbers.to_whatsapp_number(bad)


def _invoice(**over):
	"""What documents.load returns for a Sales Invoice: only the fields a send reads."""
	return frappe._dict(
		{
			"doctype": "Sales Invoice",
			"name": INVOICE,
			"customer": "CUST-WA",
			"customer_name": "Acme",
			"currency": "INR",
			"grand_total": 10,
			"outstanding_amount": 10,
			"due_date": "2027-01-01",
			"posting_date": "2026-12-01",
			"company": "Jarvis Demo Co",
			**over,
		}
	)


class TestSend(FrappeTestCase):
	# What the mapping gives _invoice(): the dialog shows these, and the server makes them again.
	PARAMS = ["Acme", INVOICE, fmt_money(10, currency="INR"), "01 Jan 2027"]
	# A Contact that opted in, whose own mobile is the number the dialog sends to.
	OPTED_IN = {"contact": "", "number": "", "mobile": "+91 99999 00000", "opt_in": True}

	def setUp(self):
		self.addCleanup(self._cleanup)
		_template()
		frappe.db.set_single_value(SETTINGS_DT, "default_country_code", "91")

	def _cleanup(self):
		frappe.db.delete(MESSAGE_DT)
		frappe.db.delete(TEMPLATE_DT)
		frappe.db.set_single_value(SETTINGS_DT, "default_country_code", "")
		frappe.db.commit()

	def _send(self, reply=None, error=None, reraise=False, recipient=None, doc=None, **over):
		"""`recipient` is what the document says about who it is for (facts.contact_for).
		check_access has its own tests in test_send_access.py."""
		args = {
			"template": "invoice_pdf_utility",
			"language": "en",
			"params": self.PARAMS,
			"to": "99999 00000",
		}
		with (
			patch.object(send, "check_access"),
			patch.object(send.documents, "load", return_value=doc or _invoice()),
			patch.object(
				send.facts, "contact_for", return_value=recipient or self.OPTED_IN
			) as self.contact_for,
			patch.object(send.frappe, "get_print", return_value=b"%PDF-1.4"),
			patch(
				"jarvis.whatsapp.send.client.send_template",
				side_effect=error,
				return_value=reply or {"wamid": "wamid.OK"},
			) as call,
		):
			try:
				result = send.send_document("Sales Invoice", INVOICE, **{**args, **over})
			except frappe.ValidationError:
				if reraise:
					raise
				result = None
		return result, call

	def _row(self):
		return frappe.get_all(MESSAGE_DT, fields=["status", "wamid", "to_number", "error_code"])[0]

	def test_a_send_is_recorded_before_it_is_confirmed_and_carries_the_pdf(self):
		result, call = self._send()
		self.assertEqual(result["wamid"], "wamid.OK")
		self.assertEqual(
			self._row(),
			{"status": "Sent", "wamid": "wamid.OK", "to_number": "919999900000", "error_code": None},
		)
		body = call.call_args.kwargs
		self.assertTrue(body["document_b64"] and body["document_filename"] == f"{INVOICE}.pdf")
		self.assertEqual(json.loads(body["components"])[0]["parameters"][0]["text"], "Acme")

	def test_the_values_come_from_the_mapping_and_the_document_not_the_browser(self):
		# No values sent at all: the server makes them.
		_, call = self._send(params=None)
		texts = [p["text"] for p in json.loads(call.call_args.kwargs["components"])[0]["parameters"]]
		self.assertEqual(texts, self.PARAMS)
		# Values the server would not make (free text) are refused before anything is queued.
		frappe.db.delete(MESSAGE_DT)
		_, call = self._send(params=["Click this link", INVOICE, "INR 1", "now"])
		call.assert_not_called()
		self.assertEqual(frappe.db.count(MESSAGE_DT), 0)

	def test_a_template_nobody_mapped_cannot_be_sent_to_a_customer(self):
		_template(fills=None)
		_, call = self._send()
		call.assert_not_called()
		self.assertEqual(frappe.db.count(MESSAGE_DT), 0)

	def test_a_refusal_from_whatsapp_marks_the_message_failed(self):
		error = AdminContractError("Add a payment method.", code="PaymentMethodMissing")
		self.assertIsNone(self._send(error=error)[0])
		self.assertEqual(
			(self._row()["status"], self._row()["error_code"]), ("Failed", "PaymentMethodMissing")
		)

	def test_a_rate_limit_or_an_auth_refusal_from_admin_marks_the_message_failed(self):
		for error in (AdminRateLimitedError("slow down"), AdminAuthError("unpaid", status_code=403)):
			frappe.db.delete(MESSAGE_DT)
			self.assertIsNone(self._send(error=error)[0])
			self.assertEqual(self._row()["status"], "Failed")

	def test_no_answer_leaves_the_message_queued_never_failed(self):
		self.assertIsNone(self._send(error=AdminUnreachableError("timeout"))[0])
		self.assertEqual(self._row()["status"], "Queued")

	def _refusal(self, error) -> Exception:
		"""The exception the Desk dialog would get when admin answers with `error`."""
		with self.assertRaises(frappe.ValidationError) as ctx:
			self._send(error=error, reraise=True)
		return ctx.exception

	def test_an_unknown_outcome_stays_queued_and_the_dialog_will_not_offer_send_again(self):
		for error in (
			AdminUnreachableError("timeout"),
			AdminContractError("still sending", code="SendInFlight"),
		):
			self.assertIsInstance(self._refusal(error), send.WhatsAppOutcomeUnknown)
		self.assertEqual(set(frappe.get_all(MESSAGE_DT, pluck="status")), {"Queued"})
		refused = self._refusal(AdminContractError("Add a payment method.", code="PaymentMethodMissing"))
		self.assertNotIsInstance(refused, send.WhatsAppOutcomeUnknown)

	def test_an_unapproved_template_or_a_blank_value_is_refused_before_queueing(self):
		_template(status="PENDING")
		self._send()
		_template()
		self._send(doc=_invoice(due_date=None), params=None)  # the due date fills {{4}}
		self.assertEqual(frappe.db.count(MESSAGE_DT), 0)

	def test_without_an_opted_in_contact_the_user_must_confirm_and_it_is_recorded(self):
		contact = frappe.get_doc({"doctype": "Contact", "first_name": "WA Test"}).insert(
			ignore_permissions=True
		)
		self.addCleanup(
			lambda: frappe.delete_doc("Contact", contact.name, force=True, ignore_permissions=True)
		)
		# A contact that did not opt in, and a document with no contact at all (consent unknown).
		for recipient in (
			{"contact": contact.name, "number": "", "mobile": "", "opt_in": False},
			{"contact": "", "number": "", "mobile": "", "opt_in": False},
		):
			self.assertIsNone(self._send(recipient=recipient)[0])
			self.assertEqual(frappe.db.count(MESSAGE_DT), 0)
		result, _ = self._send(
			recipient={"contact": contact.name, "number": "", "mobile": "", "opt_in": False},
			opt_in_confirmed=True,
		)
		self.assertTrue(result)
		row = frappe.db.get_value(MESSAGE_DT, {"wamid": "wamid.OK"}, ["opt_in_override", "contact"])
		self.assertEqual(row, (1, contact.name))

	def test_opt_in_is_asked_of_the_number_messaged(self):
		# The document's contact opted in, but the user typed a number another Contact holds.
		# facts.contact_for matches the number (test_mapping); send must ask about this one.
		other = {"contact": "", "number": "+91 88888 00000", "opt_in": False}
		_, call = self._send(recipient=other, to="+91 88888 00000")
		self.assertEqual(self.contact_for.call_args.args[1], "+91 88888 00000")
		call.assert_not_called()
		self.assertEqual(frappe.db.count(MESSAGE_DT), 0)
		# Confirmed by the user: it goes, and the row says consent was overridden.
		self._send(recipient=other, to="+91 88888 00000", opt_in_confirmed=True)
		self.assertEqual(
			frappe.db.get_value(MESSAGE_DT, {"wamid": "wamid.OK"}, ["to_number", "opt_in_override"]),
			("918888800000", 1),
		)

	def test_an_opted_in_contact_sends_without_an_override(self):
		self._send()
		self.assertEqual(frappe.db.get_value(MESSAGE_DT, {"wamid": "wamid.OK"}, "opt_in_override"), 0)

	def test_a_template_without_variables_sends_no_body_component(self):
		_template(
			components=[{"type": "BODY", "text": "Your statement is ready."}],
			name="statement_ready",
			fills=[],
		)
		_, call = self._send(template="statement_ready", params=[])
		self.assertEqual(json.loads(call.call_args.kwargs["components"]), [])

	def test_a_reply_without_a_wamid_is_an_unknown_outcome_and_stays_queued(self):
		with self.assertRaises(send.WhatsAppOutcomeUnknown):
			self._send(reply={"duplicate": False}, reraise=True)
		self.assertEqual(self._row()["status"], "Queued")

	def test_a_send_that_went_out_but_could_not_be_recorded_is_an_unknown_outcome(self):
		# Desk offers Send again only after a refusal; this must not read as one.
		with (
			patch.object(send, "mark_sent", side_effect=frappe.QueryDeadlockError("deadlock")),
			self.assertRaises(send.WhatsAppOutcomeUnknown),
		):
			self._send(reraise=True)
		self.assertEqual(self._row()["status"], "Queued")

	def test_line_breaks_in_values_are_flattened_for_whatsapp(self):
		_, call = self._send(doc=_invoice(customer_name="Acme\nLtd"), params=None)
		texts = [p["text"] for p in json.loads(call.call_args.kwargs["components"])[0]["parameters"]]
		self.assertEqual(texts[0], "Acme Ltd")

	def test_a_pdf_that_fails_to_render_leaves_no_queued_message(self):
		with (
			patch.object(send, "check_access"),
			patch.object(send.documents, "load", return_value=_invoice()),
			patch.object(send.facts, "contact_for", return_value=self.OPTED_IN),
			patch.object(send.frappe, "get_print", side_effect=frappe.ValidationError("no print format")),
		):
			with self.assertRaises(frappe.ValidationError):
				send.send_document(
					"Sales Invoice",
					INVOICE,
					template="invoice_pdf_utility",
					language="en",
					params=self.PARAMS,
					to="99999 00000",
				)
		self.assertEqual(frappe.db.count(MESSAGE_DT), 0)

	def test_a_test_send_uses_a_sample_pdf_and_belongs_to_no_document(self):
		with patch("jarvis.whatsapp.send.client.send_template", return_value={"wamid": "wamid.T"}) as call:
			send.send_test(
				template="invoice_pdf_utility", language="en", params=self.PARAMS, to="+91 99999 00002"
			)
		self.assertEqual(call.call_args.kwargs["document_filename"], "sample.pdf")
		row = frappe.get_all(
			MESSAGE_DT, fields=["reference_doctype", "reference_name", "status", "to_number"]
		)[0]
		self.assertEqual(
			row,
			{
				"reference_doctype": None,
				"reference_name": None,
				"status": "Sent",
				"to_number": "919999900002",
			},
		)

	def test_a_test_send_also_needs_an_approved_template(self):
		_template(status="PENDING")
		with (
			patch("jarvis.whatsapp.send.client.send_template") as call,
			self.assertRaises(frappe.ValidationError),
		):
			send.send_test(
				template="invoice_pdf_utility", language="en", params=self.PARAMS, to="+91 99999 00002"
			)
		call.assert_not_called()


class TestFootprint(FrappeTestCase):
	"""A site that never connects WhatsApp must not pay for it on invoice forms or the Contact form."""

	def tearDown(self):
		frappe.db.set_single_value(SETTINGS_DT, "connected", 0)
		frappe.db.delete(TEMPLATE_DT)
		frappe.db.commit()

	def test_the_desk_flag_follows_the_connection(self):
		from jarvis.whatsapp import boot

		for connected in (0, 1):
			frappe.db.set_single_value(SETTINGS_DT, "connected", connected)
			bootinfo = frappe._dict()
			boot.extend_bootinfo(bootinfo)
			self.assertIs(bootinfo[boot.KEY], bool(connected))

	def test_the_opt_in_field_is_only_added_once_a_number_is_active(self):
		for status, expected in (("Pending", False), ("Active", True)):
			with (
				patch(
					"jarvis.whatsapp.sync.client.get_status", return_value={"accounts": [{"status": status}]}
				),
				patch("jarvis.whatsapp.sync.install.ensure_opt_in_field") as ensure,
			):
				sync.refresh_status()
			self.assertEqual(ensure.called, expected, status)

	def test_an_event_for_an_unknown_template_fetches_the_list(self):
		row = {
			"name": "made_in_meta",
			"language": "en",
			"status": "REJECTED",
			"category": "UTILITY",
			"components": [],
			"rejected_reason": "INVALID_FORMAT",
		}
		item = {
			"seq": 1,
			"kind": "template_status",
			"name": "made_in_meta",
			"language": "en",
			"value": "REJECTED",
			"reason": "INVALID_FORMAT",
		}
		with (
			patch("jarvis.whatsapp.sync.client.pull_events", return_value={"items": [item], "next_seq": 1}),
			patch("jarvis.whatsapp.sync.client.ack_events"),
			patch("jarvis.whatsapp.sync.client.list_templates", return_value={"templates": [row]}),
		):
			sync.pull()
		self.assertEqual(
			frappe.db.get_value(TEMPLATE_DT, "made_in_meta:en", ["status", "reason"]),
			("REJECTED", "INVALID_FORMAT"),
		)
		frappe.db.set_single_value(SETTINGS_DT, "cursor", 0)


class TestTemplatesFollowTheNumber(FrappeTestCase):
	"""The list on the site is the list of the account that is connected now."""

	NEW = {"name": "new_one", "language": "en", "status": "APPROVED", "category": "UTILITY", "components": []}

	def setUp(self):
		self.addCleanup(self._reset)
		self._reset()
		_template(name="old_one")

	def _reset(self):
		frappe.db.delete(TEMPLATE_DT)
		fields = dict.fromkeys(("templates_number_id", "status_checked_at", "connect_pending_since"))
		frappe.db.set_single_value(SETTINGS_DT, {**fields, "connected": 0})
		frappe.db.commit()

	def _connected(self, number, error=None, templates=None):
		account = {"status": "Active", "phone_number_id": number}
		listed = {"templates": [self.NEW] if templates is None else templates}
		with (
			patch("jarvis.whatsapp.sync.client.get_status", return_value={"accounts": [account]}),
			patch(
				"jarvis.whatsapp.sync.client.list_templates", side_effect=error, return_value=listed
			) as call,
			patch("jarvis.whatsapp.sync.install.ensure_opt_in_field"),
		):
			sync.refresh_status()
		return call.call_count

	def _statuses(self):
		return dict(frappe.get_all(TEMPLATE_DT, fields=["template_name", "status"], as_list=True))

	def test_another_number_brings_its_own_list_and_the_same_one_asks_nothing(self):
		self.assertEqual(self._connected("111"), 1)
		self.assertEqual(self._statuses(), {"new_one": "APPROVED"})
		self.assertEqual(self._connected("111"), 0)
		self.assertEqual(self._connected("222", templates=[]), 1)
		self.assertEqual(self._statuses(), {})

	def test_a_list_that_cannot_be_read_offers_no_template_of_the_old_account(self):
		frappe.db.set_single_value(SETTINGS_DT, "templates_number_id", "111")
		self.assertEqual(self._connected("222", error=AdminUnreachableError("down")), 1)
		self.assertEqual(self._statuses(), {"old_one": sync.NOT_CHECKED})
		with self.assertRaisesRegex(frappe.ValidationError, "not approved"):
			send._approved_template("old_one", "en")
		# The cron tries again on its next run, and the mapping the user saved is still there.
		account = {"status": "Active", "phone_number_id": "222"}
		again = {**self.NEW, "name": "old_one", "components": json.loads(self._components("old_one"))}
		with (
			patch("jarvis.whatsapp.sync.client.get_status", return_value={"accounts": [account]}),
			patch("jarvis.whatsapp.sync.client.list_templates", return_value={"templates": [again]}),
			patch("jarvis.whatsapp.sync.install.ensure_opt_in_field"),
		):
			sync.refresh_status_if_due()
		self.assertEqual(self._statuses(), {"old_one": "APPROVED"})
		self.assertEqual(json.loads(frappe.db.get_value(TEMPLATE_DT, "old_one:en", "fills")), FILLS)

	def _components(self, name):
		return frappe.db.get_value(TEMPLATE_DT, f"{name}:en", "components")

	def test_a_site_from_before_this_keeps_sending_when_the_first_fetch_fails(self):
		self.assertEqual(self._connected("111", error=AdminUnreachableError("down")), 1)
		self.assertEqual(self._statuses(), {"old_one": "APPROVED"})


class TestDeleteTemplate(FrappeTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		_template(name="old_reminder")

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.delete(TEMPLATE_DT, {"name": "old_reminder:en"})

	def test_the_template_leaves_whatsapp_and_then_this_site(self):
		from jarvis.whatsapp import api

		with patch.object(api.client, "delete_template", return_value={"deleted": True}) as admin:
			api.delete_template("old_reminder:en")
		admin.assert_called_once_with("old_reminder", "en")
		self.assertFalse(frappe.db.exists(TEMPLATE_DT, "old_reminder:en"))

	def test_the_row_stays_when_admin_cannot_be_reached(self):
		from jarvis.whatsapp import api

		down = AdminUnreachableError("admin is down")
		with (
			patch.object(api.client, "delete_template", side_effect=down),
			self.assertRaises(frappe.ValidationError),
		):
			api.delete_template("old_reminder:en")
		self.assertTrue(frappe.db.exists(TEMPLATE_DT, "old_reminder:en"))

	def test_only_setup_roles_can_delete(self):
		from jarvis.whatsapp import api

		frappe.set_user("Guest")
		with (
			patch.object(api.client, "delete_template") as admin,
			enforced_role_guards(),
			self.assertRaises(frappe.PermissionError),
		):
			api.delete_template("old_reminder:en")
		admin.assert_not_called()
