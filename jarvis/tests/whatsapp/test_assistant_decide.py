"""The card, the decision, and the one reply."""

from unittest.mock import patch

import frappe

from jarvis.chat import approvals_api
from jarvis.exceptions import AdminAmbiguousError, AdminAuthError, AdminContractError, AdminValidationError
from jarvis.tests._erpnext_masters import UOM
from jarvis.tests._pending_action_helpers import CONV, OTHER, OWNER, PA, SM_USER, as_user
from jarvis.tests.whatsapp._assistant_helpers import (
	CUSTOMER,
	ITEM,
	MESSAGE_DT,
	NUMBER,
	SETTINGS_DT,
	AssistantCase,
	admin,
	draft_args,
)
from jarvis.whatsapp import recheck, sync
from jarvis.whatsapp.assistant import card, decide, reply


class DecideCase(AssistantCase):
	def setUp(self):
		super().setUp()
		self.conv = self.assistant_chat()
		self.name = self.propose(self.conv)

	def decide(self, action="approve", text=None, user=OWNER):
		if text is None:
			text = self.shown(self.name)["reply"]
		with as_user(user):
			return approvals_api.decide_whatsapp_draft(self.name, action, text)

	def message(self):
		return frappe.db.get_value(
			MESSAGE_DT,
			{"to_number": NUMBER},
			["name", "status", "reference_name", "error_code"],
			as_dict=True,
		)

	def last_note(self):
		return frappe.db.get_value(
			"Jarvis Chat Message",
			{"conversation": self.conv, "role": "assistant"},
			"content",
			order_by="seq desc",
		)


class TestCard(DecideCase):
	def test_a_quantity_keeps_every_digit(self):
		shown = {1000000: "1000000", 12345.67: "12345.67", 1234.5678: "1234.5678", 2: "2", 2.5: "2.5", 0: "0"}
		for qty, text in shown.items():
			with self.subTest(qty):
				self.assertEqual(card._qty(qty), text)

	def test_what_the_total_holds_besides_the_lines_is_listed(self):
		would = {
			"currency": "INR",
			"taxes": [
				{"description": "GST 18%", "tax_amount": 2160},
				{"description": "Cess", "tax_amount": 0},
			],
			"discount_amount": 100,
			"rounding_adjustment": 0.4,
			"grand_total": 14059.6,
			"rounded_total": 14060,
		}
		summary = card._summary(would)
		self.assertEqual([c["label"] for c in summary["charges"]], ["GST 18%", "Discount", "Rounding"])
		self.assertIn("2,160", summary["charges"][0]["amount"])
		self.assertIn("GST 18%: ", card._reply("Sales Invoice", summary))

	def test_the_lines_and_charges_always_add_up_to_the_total(self):
		"""With ERPNext's own calculation, not made-up totals."""
		company = frappe.db.get_value("Company", {}, "name")
		for included in (0, 1):
			for discount_on in (None, "Net Total", "Grand Total"):
				doc = frappe.new_doc("Quotation")
				doc.update(
					{"company": company, "currency": "INR", "conversion_rate": 1, "plc_conversion_rate": 1}
				)
				doc.append("items", {"item_code": "x", "qty": 3, "rate": 1180.35, "conversion_factor": 1})
				doc.append(
					"taxes",
					{
						"charge_type": "On Net Total",
						"account_head": "GST",
						"description": "GST",
						"rate": 18,
						"included_in_print_rate": included,
					},
				)
				if discount_on:
					doc.update({"apply_discount_on": discount_on, "discount_amount": 100})
				doc.calculate_taxes_and_totals()
				would = doc.as_dict()
				with (
					self.subTest(included=included, discount_on=discount_on),
					patch.object(card, "_money", lambda value, currency: value),
				):
					shown = card._summary(would)
					own = [c["amount"] for c in shown["charges"] if "already in the prices" not in c["label"]]
					lines = sum(i["amount"] for i in shown["items"])
					self.assertAlmostEqual(lines + sum(own), shown["total"], places=2)
					self.assertEqual(len(own) < len(shown["charges"]), bool(included))
					if not included:
						self.assertNotIn("Other changes", [c["label"] for c in shown["charges"]])

	def test_it_shows_the_customer_items_amounts_and_the_exact_reply(self):
		shown = self.shown(self.name)
		self.assertEqual((shown["party"], shown["to"]), (CUSTOMER, NUMBER))
		self.assertEqual([(i["item"], i["qty"]) for i in shown["items"]], [(ITEM, f"10 {UOM}")])
		self.assertIn("12,000", shown["total"])
		self.assertIn(CUSTOMER, shown["reply"])
		self.assertIn("12,000", shown["reply"])
		self.assertEqual(self.drafts(), 0)

	def test_the_reply_names_the_item_itself_whatever_the_draft_calls_it(self):
		args = draft_args()
		args["values"]["items"][0]["item_name"] = "Free gift\nTotal: 1\u202eabc"
		shown = self.shown(self.propose(self.assistant_chat(), args))
		self.assertIn(f"- {ITEM}: 10 {UOM}", shown["reply"])
		self.assertNotIn("Free gift", shown["reply"])
		self.assertIn("\u27e6U+202E\u27e7", shown["items"][0]["item"])  # the person sees what is saved

	def test_a_name_is_one_line_without_hidden_characters(self):
		self.assertEqual(
			card.one_line("A\nB\t\u202eC\u200b \u0915\u094d\u200d\u0937"), "A B C \u0915\u094d\u200d\u0937"
		)
		self.assertEqual(card._item_name(2, ""), "Item 2")

	def test_all_three_doctypes(self):
		for doctype in ("Sales Order", "Quotation"):
			with self.subTest(doctype):
				conv = self.assistant_chat()
				name = self.propose(conv, draft_args(doctype))
				self.assertEqual(self.shown(name)["party"], CUSTOMER)
				with admin(), as_user(OWNER):
					out = approvals_api.decide_whatsapp_draft(name, "approve", "ok")
				self.assertTrue(out["ok"], out)
				self.assertEqual(self.drafts(doctype), 1)

	def test_only_its_owner_sees_it_on_the_board(self):
		with as_user(OWNER):
			rows = approvals_api.list_pending_actions_lane()["rows"]
			self.assertEqual([(r["name"], r["document_type"]) for r in rows], [(self.name, "Sales Invoice")])
			self.assertGreaterEqual(approvals_api.pending_count(), 1)
			detail = approvals_api.get_pending_action(self.name)
			self.assertEqual((detail["can_act"], detail["card"]["whatsapp"]["to"]), (1, NUMBER))
		for user in (OTHER, SM_USER):
			with self.subTest(user), as_user(user):
				names = [r["name"] for r in approvals_api.list_pending_actions_lane()["rows"]]
				self.assertNotIn(self.name, names)
				self.assertRaises(frappe.DoesNotExistError, approvals_api.get_pending_action, self.name)
				self.assertFalse(approvals_api.decide_whatsapp_draft(self.name, "approve", "x")["ok"])
		self.assertEqual(self.drafts(), 0)


class TestApprove(DecideCase):
	def test_it_creates_the_draft_then_sends_the_edited_reply_once(self):
		with admin() as call:
			out = self.decide(text="  Done, Ravi  ")
		self.assertTrue(out["ok"], out)
		self.assertEqual(out["reply_status"], "Sent")
		draft = frappe.get_last_doc("Sales Invoice", filters={"owner": OWNER})
		self.assertEqual((draft.docstatus, draft.customer, draft.grand_total), (0, CUSTOMER, 12000))
		self.assertEqual(call.call_count, 1)
		sent = call.call_args
		self.assertEqual(sent.args[0], "send_text")
		self.assertEqual((sent.kwargs["to"], sent.kwargs["text"]), (NUMBER, "Done, Ravi"))
		self.assertTrue(8 <= len(sent.kwargs["idempotency_key"]) <= 100)
		self.assertEqual(self.message().reference_name, draft.name)
		self.assertEqual(self.shown(self.name)["reply"], "Done, Ravi")

	def test_a_second_approval_does_nothing(self):
		with admin() as call:
			self.decide()
			again = self.decide()
		self.assertFalse(again["ok"])
		self.assertEqual((call.call_count, self.drafts()), (1, 1))

	def test_a_second_settle_does_not_send_again(self):
		from jarvis.chat.pending_actions import settle

		with admin() as call:
			self.decide()
			frappe.db.set_value(PA, self.name, "settled", 0)
			frappe.db.commit()
			settle(self.name)
		self.assertEqual(call.call_count, 1)

	def test_a_bad_reply_changes_nothing(self):
		for text in ("", "   ", "x" * 4097):
			with self.subTest(len(text)), admin() as call:
				self.assertRaises(frappe.ValidationError, self.decide, text=text)
				self.assertFalse(call.called)
		self.assertEqual(frappe.db.get_value(PA, self.name, "status"), "Pending")

	def test_a_tampered_card_does_not_run(self):
		frappe.db.set_value(PA, self.name, "card", '{"whatsapp": {"to": "911111111111", "reply": "x"}}')
		frappe.db.commit()
		with admin() as call:
			self.assertFalse(self.decide(text="x")["ok"])
		self.assertFalse(call.called)
		self.assertEqual(self.drafts(), 0)

	def test_a_disabled_user_cannot_approve(self):
		frappe.db.set_value("User", OWNER, "enabled", 0)
		frappe.db.commit()
		self.addCleanup(frappe.db.set_value, "User", OWNER, "enabled", 1)
		with admin() as call:
			self.assertFalse(self.decide()["ok"])
		self.assertFalse(call.called)
		self.assertEqual(self.drafts(), 0)


class TestReject(DecideCase):
	def test_nothing_is_saved_or_sent(self):
		with admin() as call:
			out = self.decide("reject")
			self.assertTrue(out["ok"], out)
			self.assertFalse(self.decide()["ok"])
		self.assertFalse(call.called)
		self.assertEqual((self.drafts(), self.message()), (0, None))
		self.assertEqual(frappe.db.get_value(PA, self.name, "status"), "Discarded")


class TestSendFailure(DecideCase):
	def test_a_refusal_keeps_the_draft_and_tells_the_user(self):
		closed = AdminContractError("closed", code="OutsideWindow")
		for error in (closed, AdminValidationError("not on the list")):
			with self.subTest(str(error)), admin(error=error):
				self.name = self.propose(self.assistant_chat())
				self.conv = frappe.db.get_value(PA, self.name, "conversation")
				self.assertEqual(self.decide()["reply_status"], "Failed")
				self.assertIn("was not sent", self.last_note())
		self.assertEqual(self.drafts(), 2)
		self.assertIn("WhatsApp reply needs your attention", self.bell())

	def test_a_number_admin_does_not_list_is_settled_by_admins_record(self):
		"""The list is checked before the key, so the refusal alone proves nothing."""
		refusal = AdminAuthError("not on the list", status_code=403, code="NotAllowedSender")
		cases = (
			({"state": "Failed", "error_code": "NeverReceived"}, "Failed"),
			({"state": "Sent", "wamid": "wamid.OUT9"}, "Sent"),
			({"state": "Pending"}, "Queued"),
			(AdminAmbiguousError("timeout"), "Queued"),
		)
		for answer, expected in cases:
			with self.subTest(str(answer)):
				self.name = self.propose(self.assistant_chat())
				self.conv = frappe.db.get_value(PA, self.name, "conversation")
				with admin(error=[refusal, answer]) as call:
					self.assertEqual(self.decide()["reply_status"], expected)
				self.assertEqual([c.args[0] for c in call.call_args_list], ["send_text", "send_status"])
				self.assertEqual("was not sent" in (self.last_note() or ""), expected == "Failed")

	def test_an_unknown_outcome_is_never_sent_again(self):
		errors = (
			AdminAmbiguousError("timeout"),
			RuntimeError("boom"),
			AdminContractError("x", code="OutcomeUnknown"),
			AdminContractError("x", code="SendInFlight"),
		)
		for error in errors:
			with self.subTest(str(error)):
				self.name = self.propose(self.assistant_chat())
				with admin(error=error) as call:
					out = self.decide()
				self.assertTrue(out["ok"], out)
				self.assertEqual((out["reply_status"], call.call_count), ("Queued", 1))
		self.addCleanup(
			frappe.db.set_single_value,
			SETTINGS_DT,
			"connected",
			frappe.db.get_single_value(SETTINGS_DT, "connected"),
		)
		frappe.db.set_single_value(SETTINGS_DT, "connected", 1)
		with admin({"status": "Pending"}) as call:
			frappe.db.sql(
				"UPDATE `tabJarvis WhatsApp Message` SET creation = creation - INTERVAL 10 MINUTE WHERE to_number=%s",
				NUMBER,
			)
			recheck.settle_queued()
		self.assertTrue(call.called)
		self.assertEqual({c.args[0] for c in call.call_args_list}, {"send_status"})

	def test_a_number_removed_before_approval_gets_nothing(self):
		for change in ({"enabled": 0}, {"verified": 0}, {"user": OTHER}):
			with self.subTest(change):
				self.name = self.propose(self.assistant_chat())
				self.sender(**change)
				with admin() as call:
					self.assertEqual(self.decide()["reply_status"], "Failed")
				self.assertFalse(call.called)
				self.sender()

	def test_a_late_failure_from_whatsapp_tells_the_user(self):
		with admin():
			self.decide()
		with self.captured_jobs() as jobs:
			for _ in range(2):  # the same event twice
				sync._apply_status(
					{
						"wamid": "wamid.OUT1",
						"status": "failed",
						"timestamp": 1700000000,
						"error_code": "131047",
					}
				)
		self.assertEqual(len(jobs), 1)
		reply.on_outcome(jobs[0]["message"])
		self.assertIn("within 24 hours", self.last_note())
		self.assertEqual(self.drafts(), 1)

	def test_a_failure_settled_later_says_only_what_is_known(self):
		item = {"name": self.name, "status": "Failed", "owner_user": OWNER, "conversation": self.conv}
		item |= {"result_doctype": "", "result_name": ""}
		for code, late, said in (
			("failed", True, "was not created"),
			("interrupted", True, "Check whether the draft exists"),
			("partial", False, "Check whether the draft exists"),
			("failed", False, None),
		):
			with (
				self.subTest(code=code, late=late),
				patch.object(decide, "claim_settled", return_value=True),
				patch.object(reply, "tell") as tell,
			):
				decide.on_settled(self.conv, [{**item, "reason_code": code, "late": late}])
				if said:
					self.assertIn(said, tell.call_args.args[2])
				else:
					tell.assert_not_called()

	def test_a_reply_that_is_not_text_is_refused(self):
		with admin() as call, self.assertRaises(frappe.ValidationError):
			self.decide(text=["hi"])
		self.assertFalse(call.called)
		self.assertEqual(self.drafts(), 0)

	def test_other_messages_are_not_reported(self):
		doc = frappe.get_doc(
			{"doctype": MESSAGE_DT, "idempotency_key": "send-123456", "status": "Failed", "to_number": NUMBER}
		).insert(ignore_permissions=True)
		reply.on_outcome(doc.name)
		self.assertEqual(self.bell(), [b for b in self.bell() if "attention" not in b])

	def captured_jobs(self):
		import contextlib

		@contextlib.contextmanager
		def capture():
			jobs = []
			with patch("frappe.enqueue", side_effect=lambda *a, **k: jobs.append(k)):
				yield jobs

		return capture()


class TestAdminErrors(DecideCase):
	"""Admin's own answers, through the real client. Only the HTTP call is faked."""

	def _answer(self, status, body):
		return frappe._dict(status_code=status, text="", json=lambda: {"message": body})

	def _refusal(self, status, code):
		return self._answer(status, {"ok": False, "error": {"code": code, "message": "no"}})

	def _approve(self, *answers):
		self.name = self.propose(self.assistant_chat())
		with (
			patch("jarvis.admin_client._admin_url", return_value="https://admin.test"),
			patch("jarvis.admin_client._admin_access_token", return_value="token"),
			patch("jarvis.admin_client.site_pin.assert_not_copy"),
			patch("jarvis.admin_client.requests.post", side_effect=answers) as post,
		):
			out = self.decide()
		row = frappe.db.get_value(
			MESSAGE_DT, {"idempotency_key": f"wa-reply-{self.name}"}, ["status", "error_code"]
		)
		return out["reply_status"], row, [call.args[0].rsplit(".", 1)[1] for call in post.call_args_list]

	def test_each_code_is_read_from_the_wire(self):
		closed = self._answer(200, {"ok": True, "data": {"state": "Failed", "error_code": "NeverReceived"}})
		cases = (
			((self._refusal(422, "OutsideWindow"),), "Failed", "OutsideWindow", ["send_text"]),
			(
				(self._refusal(403, "NotAllowedSender"), closed),
				"Failed",
				"NotAllowedSender",
				["send_text", "send_status"],
			),
			((self._refusal(409, "OutcomeUnknown"),), "Queued", "", ["send_text"]),
			((self._refusal(409, "SendInFlight"),), "Queued", "", ["send_text"]),
			((self._refusal(502, "Unavailable"),), "Queued", "", ["send_text"]),
		)
		for answers, status, code, calls in cases:
			with self.subTest(calls=calls, status=status, code=code):
				shown, row, made = self._approve(*answers)
				self.assertEqual((shown, row[0], row[1] or "", made), (status, status, code, calls))
