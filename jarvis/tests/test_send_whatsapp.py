"""Tests for jarvis.tools.send_whatsapp, pre-park validation, confirm card, and delivery."""

import json
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from jarvis import api
from jarvis.chat import confirm_card, pending_confirm
from jarvis.exceptions import AdminUnreachableError, InvalidArgumentError
from jarvis.tests._conv_helpers import CONV, _make_conv
from jarvis.tests.test_chat_api import TEST_USER, _ensure_test_user
from jarvis.whatsapp import facts, send

SETTINGS_DT = "Jarvis WhatsApp Settings"
TEMPLATE_DT = "Jarvis WhatsApp Template"
MESSAGE_DT = "Jarvis WhatsApp Message"
MSG_CHAT = "Jarvis Chat Message"


def _make_template(
	*,
	name="invoice_pdf_utility",
	language="en",
	status="APPROVED",
	components=None,
	use_for="Invoice",
	fills=None,
):
	key = f"{name}:{language}"
	frappe.db.delete(TEMPLATE_DT, {"name": key})
	components = (
		[
			{"type": "HEADER", "format": "DOCUMENT"},
			{"type": "BODY", "text": "Hi {{1}}, invoice {{2}} for {{3}} due {{4}}."},
		]
		if components is None
		else components
	)
	frappe.get_doc(
		{
			"doctype": TEMPLATE_DT,
			"template_key": key,
			"template_name": name,
			"language": language,
			"status": status,
			"use_for": use_for,
			"components": json.dumps(components),
			"fills": json.dumps(["customer", "invoice", "amount", "due"] if fills is None else fills),
		}
	).insert(ignore_permissions=True)
	return key


class TestSendWhatsAppTool(IntegrationTestCase):
	DOC = frappe._dict(
		{
			"doctype": "Sales Invoice",
			"name": "SINV-WA-001",
			"docstatus": 1,
			"customer_name": "Acme Ltd",
		}
	)
	REC = {"contact": "CONT-WA-1", "number": "99999 00001", "opt_in": True}

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		_ensure_test_user()

	def setUp(self):
		self._orig = frappe.session.user
		frappe.set_user(TEST_USER)
		self.addCleanup(frappe.set_user, self._orig)
		self.addCleanup(self._cleanup)
		frappe.db.set_single_value(SETTINGS_DT, {"connected": 1, "default_country_code": "91"})
		_make_template()
		frappe.db.commit()
		pub = patch("jarvis.chat.events.publish_to_user")
		pub.start()
		self.addCleanup(pub.stop)

	def _cleanup(self):
		for conv in frappe.get_all(CONV, filters={"owner": TEST_USER}, pluck="name"):
			pending_confirm.clear_for_conversation(TEST_USER, conv)
			frappe.db.delete(MSG_CHAT, {"conversation": conv})
			frappe.delete_doc(CONV, conv, force=True, ignore_permissions=True)
		frappe.db.delete(MESSAGE_DT)
		frappe.db.delete(TEMPLATE_DT)
		frappe.db.set_single_value(SETTINGS_DT, {"connected": 0, "default_country_code": ""})
		frappe.db.commit()

	def _patch_doc(self, recipient=None, fact_values=None):
		rec = recipient or self.REC
		vals = (
			fact_values
			if fact_values is not None
			else ["Acme Ltd", "SINV-WA-001", "INR 1,200.00", "2026-12-31"]
		)
		orig_exists = frappe.db.exists
		orig_get_doc = frappe.get_doc

		def fake_exists(*a, **kw):
			if len(a) >= 2 and a[0] == "Sales Invoice" and a[1] == self.DOC.name:
				return a[1]
			return orig_exists(*a, **kw)

		def fake_get_doc(*a, **kw):
			if len(a) >= 2 and a[0] == "Sales Invoice" and a[1] == self.DOC.name:
				return self.DOC
			return orig_get_doc(*a, **kw)

		return (
			patch.object(frappe.db, "exists", side_effect=fake_exists),
			patch.object(frappe, "get_doc", side_effect=fake_get_doc),
			patch.object(send, "check_access"),
			patch.object(facts, "contact_for", return_value=rec),
			patch.object(facts, "recipient", return_value=rec),
			patch.object(facts, "values", return_value=vals),
		)

	def test_classification_and_gating_badge(self):
		self.assertIn("send_whatsapp", api._WRITE_TOOLS)
		self.assertIn("send_whatsapp", api._GATED_WRITES)
		self.assertIn("send_whatsapp", api._DESTRUCTIVE)
		self.assertIn("send_whatsapp", api._CARDED_IN_AUTO)
		self.assertNotIn("send_whatsapp", api._AUTO_COVERED)
		self.assertEqual(api._gating_badge("send_whatsapp"), "always_asks")

	def test_parks_card_with_resolved_args_and_preview_without_sending(self):
		conv = _make_conv(TEST_USER)
		captured = {}
		orig_mint = pending_confirm.mint

		def spy_mint(*a, **kw):
			tok = orig_mint(*a, **kw)
			captured["token"] = tok
			captured["args"] = a[2] if len(a) > 2 else kw.get("args")
			captured["preview"] = a[3] if len(a) > 3 else kw.get("preview")
			return tok

		p1, p2, p3, p4, p5, p6 = self._patch_doc()
		with (
			p1,
			p2,
			p3,
			p4,
			p5,
			p6,
			patch.object(pending_confirm, "mint", side_effect=spy_mint),
			patch("jarvis.whatsapp.send.client.send_template") as send_call,
		):
			res = api._run_tool(
				"send_whatsapp",
				{"doctype": "sales invoice", "name": self.DOC.name},
				conversation=conv,
			)
		self.assertFalse(send_call.called)
		self.assertTrue(res["ok"], res)
		self.assertEqual(res["data"]["status"], "pending_confirmation")
		card = captured["preview"]["card"]
		self.assertEqual(card["kind"], "whatsapp")
		self.assertEqual(card["doctype"], "Sales Invoice")
		self.assertEqual(card["to"], "919999900001")
		self.assertEqual(card["template"], "invoice_pdf_utility")
		self.assertEqual(card["attachment"], "SINV-WA-001.pdf")
		self.assertEqual(card["body"], "Hi Acme Ltd, invoice SINV-WA-001 for INR 1,200.00 due 2026-12-31.")
		self.assertTrue(card["opt_in"])
		# Parked call froze the exact resolved args so Confirm cannot drift.
		self.assertEqual(captured["args"]["template"], "invoice_pdf_utility")
		self.assertEqual(captured["args"]["to"], "+919999900001")
		self.assertEqual(
			captured["args"]["params"], ["Acme Ltd", "SINV-WA-001", "INR 1,200.00", "2026-12-31"]
		)

	def _park(self, conv, args, recipient=None):
		"""Park a call; return (result, args the card froze, preview)."""
		captured = {}
		orig_mint = pending_confirm.mint

		def spy_mint(*a, **kw):
			tok = orig_mint(*a, **kw)
			captured["args"] = a[2] if len(a) > 2 else kw.get("args")
			captured["preview"] = a[3] if len(a) > 3 else kw.get("preview")
			return tok

		p1, p2, p3, p4, p5, p6 = self._patch_doc(recipient=recipient)
		with p1, p2, p3, p4, p5, p6, patch.object(pending_confirm, "mint", side_effect=spy_mint):
			res = api._run_tool("send_whatsapp", args, conversation=conv)
		return res, captured.get("args"), captured.get("preview")

	def test_not_opted_in_parks_a_warning_card_and_confirm_is_the_override(self):
		conv = _make_conv(TEST_USER)
		no_opt = {"contact": "CONT-WA-1", "number": "99999 00001", "opt_in": False}
		res, args, preview = self._park(conv, {"doctype": "Sales Invoice", "name": self.DOC.name}, no_opt)
		self.assertTrue(res["ok"], res)
		self.assertFalse(preview["card"]["opt_in"])
		self.assertTrue(preview["card"]["opt_in_confirmed"])
		self.assertTrue(args["opt_in_confirmed"])

	def test_the_model_cannot_set_opt_in_confirmed(self):
		conv = _make_conv(TEST_USER)
		res, args, _preview = self._park(
			conv, {"doctype": "Sales Invoice", "name": self.DOC.name, "opt_in_confirmed": True}
		)
		self.assertTrue(res["ok"], res)
		self.assertFalse(args["opt_in_confirmed"])  # opted in: no override is recorded

	def test_a_send_without_a_card_refuses_without_opt_in(self):
		from jarvis.tools.send_whatsapp import send_whatsapp

		no_opt = {"contact": "CONT-WA-1", "number": "99999 00001", "opt_in": False}
		p1, p2, p3, p4, p5, p6 = self._patch_doc(recipient=no_opt)
		with p1, p2, p3, p4, p5, p6, patch("jarvis.whatsapp.send.client.send_template") as send_call:
			with self.assertRaises(InvalidArgumentError) as ctx:
				send_whatsapp("Sales Invoice", self.DOC.name)
		self.assertIn("not opted in", str(ctx.exception))
		self.assertFalse(send_call.called)

	def test_a_missing_number_is_fixable_and_names_the_choices(self):
		conv = _make_conv(TEST_USER)
		nobody = {"contact": "", "number": "", "opt_in": False}
		res, _args, _preview = self._park(conv, {"doctype": "Sales Invoice", "name": self.DOC.name}, nobody)
		self.assertFalse(res["ok"])
		self.assertEqual(res["error"]["kind"], "fixable")
		self.assertIn("pass it as `to`", res["error"]["message"])

		several = {
			**nobody,
			"choices": [
				{"contact": "CONT-A", "number": "+91 99999 00002", "opt_in": True},
				{"contact": "CONT-B", "number": "+91 99999 00003", "opt_in": False},
			],
		}
		res, _args, _preview = self._park(conv, {"doctype": "Sales Invoice", "name": self.DOC.name}, several)
		self.assertEqual(res["error"]["kind"], "fixable")
		self.assertIn("CONT-A: +91 99999 00002 (opted in); CONT-B: +91 99999 00003", res["error"]["message"])

	def test_refuses_before_park_when_disconnected_unsupported_or_unapproved(self):
		conv = _make_conv(TEST_USER)
		with patch("jarvis.chat.pending_confirm.mint") as mint:
			res_dt = api._run_tool("send_whatsapp", {"doctype": "ToDo", "name": "TODO-1"}, conversation=conv)
			self.assertFalse(res_dt["ok"])
			self.assertEqual(res_dt["error"]["code"], "InvalidArgumentError")

			frappe.db.set_single_value(SETTINGS_DT, "connected", 0)
			p1, p2, p3, p4, p5, p6 = self._patch_doc()
			with p1, p2, p3, p4, p5, p6:
				res_conn = api._run_tool(
					"send_whatsapp",
					{"doctype": "Sales Invoice", "name": self.DOC.name},
					conversation=conv,
				)
			self.assertFalse(res_conn["ok"])
			self.assertIn("not connected", res_conn["error"]["message"])

			frappe.db.set_single_value(SETTINGS_DT, "connected", 1)
			_make_template(name="pending_tpl", status="PENDING")
			p1, p2, p3, p4, p5, p6 = self._patch_doc()
			with p1, p2, p3, p4, p5, p6:
				res_tpl = api._run_tool(
					"send_whatsapp",
					{"doctype": "Sales Invoice", "name": self.DOC.name, "template": "pending_tpl"},
					conversation=conv,
				)
			self.assertFalse(res_tpl["ok"])
			self.assertIn("not approved", res_tpl["error"]["message"])
			self.assertFalse(mint.called)

	def test_zero_variable_template_without_pdf(self):
		_make_template(
			name="statement_ready",
			components=[{"type": "BODY", "text": "Your invoice is ready."}],
			use_for="",
			fills=[],
		)
		p1, p2, p3, p4, p5, p6 = self._patch_doc(fact_values=[])
		with p1, p2, p3, p4, p5, p6:
			card = confirm_card.build_card(
				"send_whatsapp",
				{"doctype": "Sales Invoice", "name": self.DOC.name, "template": "statement_ready"},
				{},
			)
		self.assertEqual(card["kind"], "whatsapp")
		self.assertEqual(card["template"], "statement_ready")
		self.assertEqual(card["attachment"], "")
		self.assertEqual(card["body"], "Your invoice is ready.")

	def test_ambiguous_template_language_requires_explicit_language(self):
		_make_template(name="multi_lang", language="en")
		_make_template(name="multi_lang", language="de")
		conv = _make_conv(TEST_USER)
		p1, p2, p3, p4, p5, p6 = self._patch_doc()
		with p1, p2, p3, p4, p5, p6:
			res = api._run_tool(
				"send_whatsapp",
				{"doctype": "Sales Invoice", "name": self.DOC.name, "template": "multi_lang"},
				conversation=conv,
			)
		self.assertFalse(res["ok"])
		self.assertIn("multiple languages", res["error"]["message"])

	def test_dispatch_confirmed_delivers_and_records_opt_in_override(self):
		conv = _make_conv(TEST_USER)
		no_opt = {"contact": "CONT-WA-1", "number": "99999 00001", "opt_in": False}
		captured = {}
		orig_mint = pending_confirm.mint

		def spy_mint(*a, **kw):
			tok = orig_mint(*a, **kw)
			captured["token"] = tok
			captured["args"] = a[2] if len(a) > 2 else kw.get("args")
			return tok

		p1, p2, p3, p4, p5, p6 = self._patch_doc(recipient=no_opt)
		with p1, p2, p3, p4, p5, p6, patch.object(pending_confirm, "mint", side_effect=spy_mint):
			parked = api._run_tool(
				"send_whatsapp",
				{"doctype": "Sales Invoice", "name": self.DOC.name},
				conversation=conv,
			)
		self.assertTrue(parked["ok"], parked)

		p1, p2, p3, p4, p5, p6 = self._patch_doc(recipient=no_opt)
		with (
			p1,
			p2,
			p3,
			p4,
			p5,
			p6,
			patch.object(send.frappe, "get_print", return_value=b"%PDF-1.4"),
			patch("jarvis.whatsapp.send.client.send_template", return_value={"wamid": "wamid.TOOL1"}),
		):
			res = api.dispatch_confirmed("send_whatsapp", captured["args"])

		self.assertTrue(res["ok"], res)
		self.assertEqual(res["data"]["wamid"], "wamid.TOOL1")
		self.assertEqual(res["data"]["doctype"], "Sales Invoice")
		self.assertEqual(res["data"]["name"], self.DOC.name)
		row = frappe.db.get_value(
			MESSAGE_DT, res["data"]["message"], ["status", "opt_in_override", "wamid", "to_number"]
		)
		# The country code is added once, though the number is normalised at park and at send.
		self.assertEqual(row, ("Sent", 1, "wamid.TOOL1", "919999900001"))

	def test_outcome_unknown_is_translated_cleanly_at_confirm(self):
		conv = _make_conv(TEST_USER)
		captured = {}
		orig_mint = pending_confirm.mint

		def spy_mint(*a, **kw):
			tok = orig_mint(*a, **kw)
			captured["token"] = tok
			captured["args"] = a[2] if len(a) > 2 else kw.get("args")
			return tok

		p1, p2, p3, p4, p5, p6 = self._patch_doc()
		with p1, p2, p3, p4, p5, p6, patch.object(pending_confirm, "mint", side_effect=spy_mint):
			api._run_tool(
				"send_whatsapp", {"doctype": "Sales Invoice", "name": self.DOC.name}, conversation=conv
			)

		p1, p2, p3, p4, p5, p6 = self._patch_doc()
		with (
			p1,
			p2,
			p3,
			p4,
			p5,
			p6,
			patch.object(send.frappe, "get_print", return_value=b"%PDF-1.4"),
			patch("jarvis.whatsapp.send.client.send_template", side_effect=AdminUnreachableError("timeout")),
		):
			res = api.dispatch_confirmed("send_whatsapp", captured["args"])

		self.assertFalse(res["ok"])
		self.assertEqual(res["error"]["code"], "InvalidArgumentError")
		self.assertIn("Check its status before sending it again", res["error"]["message"])
