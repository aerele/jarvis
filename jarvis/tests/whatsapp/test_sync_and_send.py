"""Tenant side of WhatsApp: pulling events safely, and sending at most once."""

import json
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from jarvis.exceptions import AdminContractError, AdminUnreachableError
from jarvis.whatsapp import numbers, send, sync

SETTINGS_DT = "Jarvis WhatsApp Settings"
MESSAGE_DT = "Jarvis WhatsApp Message"
TEMPLATE_DT = "Jarvis WhatsApp Template"
INVOICE = "ACC-SINV-TEST-WA"


def _template(status="APPROVED", components=None, name="invoice_pdf_utility"):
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


def _status(wamid, status, seq=1, **extra):
	return {"seq": seq, "kind": "status", "wamid": wamid, "status": status, "timestamp": 1700000000, **extra}


class TestSync(IntegrationTestCase):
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
		unknown = {
			"seq": 2,
			"kind": "template_status",
			"name": "made_in_meta",
			"language": "en",
			"value": "APPROVED",
		}
		page = {"items": [_status("wamid.1", "read", 1), unknown], "next_seq": 2}
		with patch("jarvis.whatsapp.sync.client.list_templates", side_effect=AdminUnreachableError("down")):
			acked = self._pull(page)
		self.assertEqual(acked, [])
		self.assertEqual(frappe.db.get_value(MESSAGE_DT, name, "status"), "Sent")
		self.assertEqual(frappe.db.get_single_value(SETTINGS_DT, "cursor"), 0)
		self.assertIn("down", frappe.db.get_single_value(SETTINGS_DT, "last_error"))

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


class TestSend(IntegrationTestCase):
	PARAMS = ["Acme", "INV-1", "INR 10.00", "01 Jan 2027"]
	OPTED_IN = {"contact": "", "number": "", "opt_in": True}

	def setUp(self):
		self.addCleanup(self._cleanup)
		_template()
		frappe.db.set_single_value(SETTINGS_DT, "default_country_code", "91")

	def _cleanup(self):
		frappe.db.delete(MESSAGE_DT)
		frappe.db.delete(TEMPLATE_DT)
		frappe.db.set_single_value(SETTINGS_DT, "default_country_code", "")
		frappe.db.commit()

	def _send(self, reply=None, error=None, reraise=False, recipient=None, **over):
		"""`recipient` is what the document says about who it is for (facts.contact_for)."""
		args = {
			"template": "invoice_pdf_utility",
			"language": "en",
			"params": self.PARAMS,
			"to": "99999 00000",
		}
		with (
			patch.object(send, "check_access"),
			patch.object(send.facts, "recipient", return_value=recipient or self.OPTED_IN),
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

	def test_a_refusal_from_whatsapp_marks_the_message_failed(self):
		error = AdminContractError("Add a payment method.", code="PaymentMethodMissing")
		self.assertIsNone(self._send(error=error)[0])
		self.assertEqual(
			(self._row()["status"], self._row()["error_code"]), ("Failed", "PaymentMethodMissing")
		)

	def test_no_answer_leaves_the_message_queued_never_failed(self):
		self.assertIsNone(self._send(error=AdminUnreachableError("timeout"))[0])
		self.assertEqual(self._row()["status"], "Queued")

	def test_an_unconfirmed_earlier_attempt_is_not_marked_failed_either(self):
		error = AdminContractError("still sending", code="SendInFlight")
		self._send(error=error)
		self.assertEqual(self._row()["status"], "Queued")

	def _refusal(self, error) -> Exception:
		"""The exception the Desk dialog would get when admin answers with `error`."""
		with self.assertRaises(frappe.ValidationError) as ctx:
			self._send(error=error, reraise=True)
		return ctx.exception

	def test_an_unknown_outcome_is_its_own_error_so_the_dialog_will_not_offer_send_again(self):
		for error in (
			AdminUnreachableError("timeout"),
			AdminContractError("still sending", code="SendInFlight"),
		):
			self.assertIsInstance(self._refusal(error), send.WhatsAppOutcomeUnknown)
		refused = self._refusal(AdminContractError("Add a payment method.", code="PaymentMethodMissing"))
		self.assertNotIsInstance(refused, send.WhatsAppOutcomeUnknown)

	def test_unapproved_template_wrong_value_count_and_blank_values_are_refused_before_queueing(self):
		_template(status="PENDING")
		self._send()
		_template()
		self._send(params=["only one"])
		self._send(params=["Acme", "INV-1", " ", "x"])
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
			{"contact": contact.name, "number": "", "opt_in": False},
			{"contact": "", "number": "", "opt_in": False},
		):
			self.assertIsNone(self._send(recipient=recipient)[0])
			self.assertEqual(frappe.db.count(MESSAGE_DT), 0)
		result, _ = self._send(
			recipient={"contact": contact.name, "number": "", "opt_in": False}, opt_in_confirmed=True
		)
		self.assertTrue(result)
		row = frappe.db.get_value(MESSAGE_DT, {"wamid": "wamid.OK"}, ["opt_in_override", "contact"])
		self.assertEqual(row, (1, contact.name))

	def test_an_opted_in_contact_sends_without_an_override(self):
		self._send()
		self.assertEqual(frappe.db.get_value(MESSAGE_DT, {"wamid": "wamid.OK"}, "opt_in_override"), 0)

	def test_a_template_without_variables_sends_no_body_component(self):
		_template(components=[{"type": "BODY", "text": "Your statement is ready."}], name="statement_ready")
		_, call = self._send(template="statement_ready", params=[])
		self.assertEqual(json.loads(call.call_args.kwargs["components"]), [])

	def test_a_reply_without_a_wamid_is_an_unknown_outcome_and_stays_queued(self):
		with self.assertRaises(send.WhatsAppOutcomeUnknown):
			self._send(reply={"duplicate": False}, reraise=True)
		self.assertEqual(self._row()["status"], "Queued")

	def test_line_breaks_in_values_are_flattened_for_whatsapp(self):
		_, call = self._send(params=["Acme\nLtd", "INV-1", "INR\t10", "01 Jan"])
		texts = [p["text"] for p in json.loads(call.call_args.kwargs["components"])[0]["parameters"]]
		self.assertEqual(texts, ["Acme Ltd", "INV-1", "INR 10", "01 Jan"])

	def test_a_pdf_that_fails_to_render_leaves_no_queued_message(self):
		with (
			patch.object(send, "check_access"),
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


class TestFootprint(IntegrationTestCase):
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


class TestDeleteTemplate(IntegrationTestCase):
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
		with patch.object(api.client, "delete_template") as admin, self.assertRaises(frappe.PermissionError):
			api.delete_template("old_reminder:en")
		admin.assert_not_called()
