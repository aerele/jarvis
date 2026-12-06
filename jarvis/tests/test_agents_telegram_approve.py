"""Approve a change from Telegram (Amendments 26 of docs/agents-framework-contract.md).

A change in a user agent's Telegram session parks a ``telegram`` pending action and the
site sends the card with Approve / Reject; a press reaches ``channel_decide`` through the
plugin. Every refusal case of the security model has a test here. The code under test
commits, so the rows it writes are wiped with raw deletes at the end."""

from __future__ import annotations

import hashlib
from unittest.mock import MagicMock, patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_to_date, now_datetime

from jarvis import api
from jarvis.agents import channels, telegram_cards, telegram_decide
from jarvis.chat import pending_actions, pending_confirm, user_agents
from jarvis.tests._user_agent_helpers import DOCTYPE, OTHER, OWNER, _as
from jarvis.tests.test_agents_abilities import AbilityCase
from jarvis.tools import _agent_run_ctx

PA = "Jarvis Pending Action"
CARD = telegram_cards.CARD
LINK = channels.LINK
TOKEN = "123456789:AAH" + "x" * 32
OTHER_TOKEN = "987654321:BBH" + "y" * 32
SENDER = "5550101"
OTHER_SENDER = "5550102"
MESSAGE_ID = 77
DESCRIPTION = "tg-approve <b>bold</b> & co"
CHANGE = user_agents.LEVEL_CHANGE


def _resp(result):
	resp = MagicMock(status_code=200)
	resp.json.return_value = {"ok": True, "result": result}
	return resp


class TelegramApproveCase(AbilityCase):
	def setUp(self):
		# Registered first, so it runs last: after the settings snapshot is restored.
		self.addCleanup(self._wipe)
		super().setUp()
		self._start(patch.dict(frappe.conf, {telegram_cards.SITE_FLAG: 1}))
		self._start(patch("jarvis.chat.user_agent_scheduler.entitlement_code", return_value=None))
		self._start(patch("jarvis.agents.channels.requests.get", side_effect=OSError("offline")))
		self.bot = self._start(patch("jarvis.agents.telegram_cards.requests.post", side_effect=self._bot_api))
		self.bot_calls: list[tuple[str, dict]] = []
		self.publish = self._start(patch("jarvis.chat.events.publish_to_user"))
		frappe.db.delete(LINK)
		self.agent = self.level_agent(
			CHANGE, telegram_enabled=1, telegram_bot_token=TOKEN, telegram_changes=1
		)
		self.account = self.agent.agent_id
		self.key = channels.session_key_for(self.account, SENDER)
		self.link(OWNER, SENDER)
		self._clear_cache()

	def _wipe(self):
		frappe.db.rollback()
		frappe.set_user("Administrator")
		_agent_run_ctx.clear_session_key()
		frappe.db.delete(CARD)
		frappe.db.delete(PA, {"kind": "telegram"})
		frappe.db.delete("ToDo", {"description": ["like", "tg-approve%"]})
		frappe.db.delete("Jarvis Agent Write", {"actor": ["in", (OWNER, OTHER)]})
		frappe.db.delete(LINK)
		frappe.db.delete(DOCTYPE)
		frappe.db.commit()

	# helpers

	def _bot_api(self, url, json=None, timeout=None):
		method = url.rsplit("/", 1)[-1]
		self.bot_calls.append((method, json))
		return _resp({"message_id": MESSAGE_ID} if method == "sendMessage" else True)

	def _clear_cache(self):
		for sender in (SENDER, OTHER_SENDER):
			channels.forget(channels.CHANNEL, self.account, sender)

	def link(self, user, sender, account=None, status="active"):
		doc = frappe.new_doc(LINK)
		doc.update(
			{
				"channel": "telegram",
				"account": account or self.account,
				"sender_id": sender,
				"user": user,
				"status": status,
				"linked_at": now_datetime(),
			}
		)
		doc.insert(ignore_permissions=True)
		return doc.name

	def park(self, tool="create_doc", args=None, user=OWNER, key=None):
		args = args or {"doctype": "ToDo", "values": {"description": DESCRIPTION}}
		_agent_run_ctx.set_session_key(key or self.key)
		try:
			with _as(user):
				return api._run_tool(tool, dict(args))
		finally:
			_agent_run_ctx.clear_session_key()

	def sent(self):
		calls = [body for method, body in self.bot_calls if method == "sendMessage"]
		self.assertEqual(len(calls), 1, self.bot_calls)
		return calls[0]

	def token(self):
		rows = self.sent()["reply_markup"]["inline_keyboard"]
		data = next(b["callback_data"] for row in rows for b in row if "callback_data" in b)
		return data.split(":", 2)[2]

	def card(self):
		return frappe.get_all(CARD, fields=["*"])[0]

	def press(self, decision="a", sender=SENDER, account=None, signed=None, **over):
		account = account or self.account
		press = {
			"channel": "telegram",
			"account": account,
			"sender_id": sender,
			"chat_id": sender,
			"message_id": MESSAGE_ID,
			"decision": decision,
			"token": self.token(),
			"is_group": False,
			**over,
		}
		key = signed or channels.session_key_for(account, sender)
		frappe.set_user("Guest")
		try:
			return telegram_decide.decide(key, press)
		finally:
			frappe.set_user("Administrator")

	def todos(self):
		return frappe.get_all("ToDo", filters={"description": ["like", "tg-approve%"]}, pluck="name")

	def pa_status(self):
		return frappe.db.get_value(PA, self.card().pending_action, ["status", "reason_code"])


class TestTelegramParking(TelegramApproveCase):
	def test_switches_off_keep_telegram_read_only(self):
		with patch.dict(frappe.conf, {telegram_cards.SITE_FLAG: 0}):
			self.assertEqual(
				user_agents.tool_refusal(self.key, OWNER, "create_doc"), user_agents.TELEGRAM_READ_ONLY
			)
		frappe.db.set_value(DOCTYPE, self.agent.name, "telegram_changes", 0)
		self.assertEqual(
			user_agents.tool_refusal(self.key, OWNER, "create_doc"), user_agents.TELEGRAM_READ_ONLY
		)
		self.assertEqual(self.park()["error"]["message"], user_agents.TELEGRAM_READ_ONLY)
		self.assertFalse(self.bot_calls)

	def test_the_persona_says_changes_wait_on_telegram_only_while_on(self):
		from jarvis.chat import agent_persona

		row = frappe.db.get_value(DOCTYPE, self.agent.name, "*", as_dict=True)
		self.assertEqual(agent_persona._where(row), agent_persona.WHERE_TELEGRAM_CARDS)
		with patch.dict(frappe.conf, {telegram_cards.SITE_FLAG: 0}):
			self.assertEqual(agent_persona._where(row), agent_persona.WHERE_TELEGRAM)
		row.telegram_changes = 0
		self.assertEqual(agent_persona._where(row), agent_persona.WHERE_TELEGRAM)

	def test_a_secret_field_is_never_shown_and_the_call_is_not_full(self):
		from jarvis.agents import telegram_card_text as t

		pwd = frappe._dict(fieldname="api_secret", fieldtype="Password", label="API Secret")
		meta = frappe._dict(fields=[pwd], get_field=lambda f: pwd if f == "api_secret" else None)
		with self.assertRaises(t.NotFull):
			t._field_lines(meta, "api_secret", "s3cret")
		self.assertFalse(
			telegram_cards.is_full(
				"create_doc", {"doctype": "ToDo", "values": {"description": "x", "password": "y"}}
			)
		)

	def test_only_the_card_tools_may_park(self):
		self.assertIsNone(user_agents.tool_refusal(self.key, OWNER, "create_doc"))
		self.assertIsNone(user_agents.tool_refusal(self.key, OWNER, "update_doc"))
		for tool in ("delete_doc", "submit_doc", "cancel_doc", "run_method"):
			with self.subTest(tool=tool):
				self.assertEqual(
					user_agents.tool_refusal(self.key, OWNER, tool), user_agents.TELEGRAM_READ_ONLY
				)
		# The web chat of the same agent is unchanged.
		web = f"agent:{self.account}:dashboard:jarvis-chat-x-1"
		self.assertIsNone(user_agents.tool_refusal(web, OWNER, "delete_doc"))

	def test_park_sends_the_card_and_the_model_waits(self):
		out = self.park()
		self.assertTrue(out["ok"], out)
		self.assertEqual(out["data"]["status"], "pending_confirmation")
		self.assertIn("A card is waiting on Telegram.", out["data"]["note"])
		self.assertNotIn("preview", out["data"])
		body = self.sent()
		self.assertEqual((body["chat_id"], body["parse_mode"]), (SENDER, "HTML"))
		self.assertIn("<b>New ToDo</b>", body["text"])
		self.assertIn("tg-approve &lt;b&gt;bold&lt;/b&gt; &amp; co", body["text"])
		self.assertNotIn("create_doc", body["text"])
		buttons = body["reply_markup"]["inline_keyboard"][0]
		for button, letter in zip(buttons, "ar", strict=True):
			self.assertRegex(button["callback_data"], rf"^jv:{letter}:[A-Za-z0-9_-]{{22}}$")
			self.assertLessEqual(len(button["callback_data"].encode()), 64)
		card = self.card()
		self.assertEqual((card.status, card.message_id, card.user), ("Pending", str(MESSAGE_ID), OWNER))
		self.assertEqual(card.token_hash, hashlib.sha256(self.token().encode()).hexdigest())
		self.assertFalse(frappe.db.exists(CARD, {"token_hash": self.token()}))
		row = frappe.db.get_value(
			PA, card.pending_action, ["kind", "status", "owner_user", "conversation"], as_dict=True
		)
		self.assertEqual(
			(row.kind, row.status, row.owner_user, row.conversation), ("telegram", "Pending", OWNER, None)
		)
		self.assertFalse(self.todos())

	def test_the_browser_can_neither_list_nor_confirm_it(self):
		self.park()
		name = self.card().pending_action
		self.assertFalse([i for i in pending_confirm.list_for_owner(OWNER) if i.get("token") == name])
		pushed = [c.args[1].get("kind") for c in self.publish.call_args_list]
		self.assertNotIn("action:pending", pushed)
		with _as(OWNER):
			out = pending_actions.execute(name, kind="chat")
		self.assertEqual(out["reason_code"], "not_found")
		self.assertFalse(self.todos())

	def test_one_live_card_per_person_and_bot(self):
		self.park()
		out = self.park(args={"doctype": "ToDo", "values": {"description": "tg-approve second"}})
		self.assertEqual(out["error"]["message"], telegram_cards.ONE_AT_A_TIME)
		self.assertEqual(frappe.db.count(PA, {"kind": "telegram"}), 1)

	def test_a_failed_send_cancels_the_action(self):
		self.bot.side_effect = OSError("no network")
		out = self.park()
		self.assertEqual(out["error"]["message"], telegram_cards.NOT_SENT)
		card = frappe.get_all(CARD, fields=["status", "pending_action"])[0]
		self.assertEqual(card.status, "Not sent")
		self.assertEqual(
			frappe.db.get_value(PA, card.pending_action, ["status", "reason_code"]), ("Cancelled", "not_sent")
		)

	def test_bulk_and_unlinked_are_refused(self):
		out = self.park(args={"doctype": "ToDo", "docs": [{"values": {"description": "tg-approve a"}}]})
		self.assertFalse(out["ok"])
		frappe.db.set_value(LINK, {"sender_id": SENDER}, "status", "revoked")
		self.assertEqual(user_agents.tool_refusal(self.key, OWNER, "create_doc"), channels.NOT_LINKED)
		self.assertFalse(self.bot_calls)

	def test_the_cron_expires_a_card_and_edits_its_message(self):
		self.park()
		frappe.db.set_value(CARD, self.card().name, "expires_at", add_to_date(now_datetime(), minutes=-1))
		frappe.db.commit()
		self.assertEqual(telegram_cards.expire_cards(), 1)
		self.assertEqual(self.card().status, "Expired")
		self.assertEqual(self.pa_status(), ("Cancelled", "expired"))
		edits = [b for m, b in self.bot_calls if m == "editMessageText"]
		self.assertEqual(edits[0]["text"], "This card expired.")
		self.assertEqual(edits[0]["reply_markup"], {"inline_keyboard": []})


class TestTelegramDecide(TelegramApproveCase):
	def setUp(self):
		super().setUp()
		self.assertTrue(self.park()["ok"])

	def assert_unchanged(self, out, text=telegram_decide.NEUTRAL):
		self.assertEqual((out["action"], out["text"]), ("reply", text))
		self.assertEqual(self.card().status, "Pending")
		self.assertEqual(self.pa_status()[0], "Pending")
		self.assertFalse(self.todos())

	def test_approve_runs_the_sealed_call_once(self):
		out = self.press("a")
		self.assertEqual(out["action"], "done")
		todo = self.todos()[0] if self.todos() else ""
		# An http test site: no URL button (Telegram refuses it); the Desk path is in the text.
		from urllib.parse import urlparse

		path = urlparse(frappe.utils.get_url_to_form("ToDo", todo)).path
		self.assertEqual(out["text"], f"Approved. Done: Created ToDo {todo}.\nOpen it in the ERP: {path}")
		edit = [b for m, b in self.bot_calls if m == "editMessageText"][-1]
		self.assertEqual((edit["text"], edit["reply_markup"]), (out["text"], {"inline_keyboard": []}))
		self.assertEqual(len(self.todos()), 1)
		# The sealed text ran (the ToDo field cleans its own HTML on save).
		self.assertIn("tg-approve <b>bold</b>", frappe.db.get_value("ToDo", self.todos()[0], "description"))
		self.assertEqual(self.pa_status()[0], "Executed")
		self.assertEqual(self.card().status, "Approved")
		self.assertTrue(frappe.db.exists("Jarvis Agent Write", {"actor": OWNER, "tool": "create_doc"}))

	def test_an_https_site_gets_the_open_record_button(self):
		with patch("frappe.utils.get_url_to_form", return_value="https://erp.example.com/app/todo/X1"):
			out = self.press("a")
		self.assertEqual(out["text"], f"Approved. Done: Created ToDo {self.todos()[0]}.")
		edit = [b for m, b in self.bot_calls if m == "editMessageText"][-1]
		self.assertEqual(
			edit["reply_markup"],
			{"inline_keyboard": [[{"text": "Open record", "url": "https://erp.example.com/app/todo/X1"}]]},
		)

	def test_when_the_site_edit_fails_the_plugin_edits(self):
		def no_edit(url, json=None, timeout=None):
			if url.endswith("editMessageText"):
				raise OSError("down")
			return self._bot_api(url, json, timeout)

		self.bot.side_effect = no_edit
		out = self.press("a")
		self.assertEqual(out["action"], "edit")
		self.assertTrue(out["text"].startswith("Approved. Done: Created ToDo"))

	def test_reject_discards(self):
		out = self.press("r")
		self.assertEqual((out["action"], out["text"]), ("edit", "Rejected."))
		self.assertEqual(self.pa_status(), ("Discarded", "discarded"))
		self.assertEqual(self.card().status, "Rejected")
		self.assertFalse(self.todos())

	def test_double_press_runs_once(self):
		self.press("a")
		out = self.press("a")
		self.assertEqual(out["text"], telegram_decide.HANDLED)
		self.assertEqual(len(self.todos()), 1)
		out = self.press("r")
		self.assertEqual(out["text"], telegram_decide.HANDLED)

	def test_a_press_while_another_decides_is_refused(self):
		frappe.db.set_value(CARD, self.card().name, "status", "Deciding")
		frappe.db.commit()
		out = self.press("a")
		self.assertEqual(out["text"], telegram_decide.TRY_AGAIN)
		self.assertFalse(self.todos())

	def test_the_action_claim_backs_the_card_lock(self):
		# Another press won the pending action between the card check and the claim.
		frappe.db.set_value(PA, self.card().pending_action, "status", "Executed")
		frappe.db.commit()
		out = self.press("a")
		self.assertEqual(out["text"], telegram_decide.HANDLED)
		self.assertFalse(self.todos())

	def test_another_presser_is_refused(self):
		self.link(OTHER, OTHER_SENDER)
		out = self.press("a", sender=OTHER_SENDER, chat_id=OTHER_SENDER)
		self.assert_unchanged(out)
		self.assertEqual(self.card().refused_presses, 1)

	def test_a_key_for_another_sender_is_refused(self):
		out = self.press("a", signed=channels.session_key_for(self.account, OTHER_SENDER))
		self.assert_unchanged(out)

	def test_group_chat_and_forwarded_copy_are_refused(self):
		self.assert_unchanged(self.press("a", is_group=True))
		self.assert_unchanged(self.press("a", chat_id="-100123"))
		self.assert_unchanged(self.press("a", message_id=MESSAGE_ID + 1))

	def test_a_revoked_link_is_refused(self):
		frappe.db.set_value(LINK, {"sender_id": SENDER}, "status", "revoked")
		frappe.db.commit()
		self.assert_unchanged(self.press("a"))

	def test_another_bot_is_refused(self):
		other = self.level_agent(
			CHANGE, telegram_enabled=1, telegram_bot_token=OTHER_TOKEN, telegram_changes=1, agent_name="B"
		)
		self.link(OWNER, SENDER, account=other.agent_id)
		self.assert_unchanged(self.press("a", account=other.agent_id))

	def test_expired_card_closes(self):
		frappe.db.set_value(CARD, self.card().name, "expires_at", add_to_date(now_datetime(), minutes=-1))
		frappe.db.commit()
		out = self.press("a")
		self.assertEqual((out["action"], out["text"]), ("edit", "This card expired."))
		self.assertEqual(self.pa_status(), ("Cancelled", "expired"))
		self.assertFalse(self.todos())

	def test_the_agent_is_checked_again_at_the_press(self):
		frappe.db.set_value(DOCTYPE, self.agent.name, "telegram_changes", 0)
		frappe.db.commit()
		self.assert_unchanged(self.press("a"), telegram_decide.CANNOT_NOW)
		frappe.db.set_value(DOCTYPE, self.agent.name, {"telegram_changes": 1, "enabled": 0})
		frappe.db.commit()
		self.assert_unchanged(self.press("a"), telegram_decide.CANNOT_NOW)

	def test_a_deleted_agent_is_refused(self):
		with _as(OWNER):
			frappe.delete_doc(DOCTYPE, self.agent.name)
		frappe.db.commit()
		self.assert_unchanged(self.press("a"))

	def test_the_site_switch_off_refuses_every_press(self):
		with patch.dict(frappe.conf, {telegram_cards.SITE_FLAG: 0}):
			self.assert_unchanged(self.press("a"))

	def test_a_changed_sealed_call_never_runs(self):
		frappe.db.set_value(
			PA, self.card().pending_action, "summary", "something else", update_modified=False
		)
		frappe.db.commit()
		out = self.press("a")
		self.assertEqual((out["action"], out["text"]), ("edit", telegram_decide.STALE))
		self.assertEqual(self.pa_status(), ("Failed", "tampered"))
		self.assertFalse(self.todos())

	def test_malformed_presses_are_refused(self):
		for over in ({"token": "short"}, {"decision": "x"}, {"channel": "slack"}, {"message_id": 0}):
			with self.subTest(over=over):
				self.assert_unchanged(self.press(**over))

	def test_the_endpoint_needs_the_signature_and_works_as_guest(self):
		body = {
			"channel": "telegram",
			"account": self.account,
			"sender_id": SENDER,
			"chat_id": SENDER,
			"message_id": MESSAGE_ID,
			"decision": "r",
			"token": self.token(),
			"is_group": False,
		}
		from jarvis.tests.test_api import _FakeRequest

		with patch.object(frappe, "request", _FakeRequest({}), create=True):
			frappe.local.response.http_status_code = None
			out = api.channel_decide(**body)
		self.assertEqual(frappe.local.response.http_status_code, 401)
		self.assertNotIn("action", out)
		frappe.set_user("Guest")
		try:
			with patch("jarvis.api.validate_plugin_request", return_value=self.key):
				out = api.channel_decide(**body)
		finally:
			frappe.set_user("Administrator")
		self.assertEqual(out["text"], "Rejected.")


class TestTelegramFullCard(TelegramApproveCase):
	"""The card shows the whole sealed call; only a call that does not fit one message loses
	Approve (Amendments 26)."""

	def keyboard(self):
		return [b for row in self.sent()["reply_markup"]["inline_keyboard"] for b in row]

	def big_order(self):
		values = {
			"customer": "Acme Industries <Pvt> & Co",
			"transaction_date": "2026-12-01",
			"delivery_date": "2026-12-15",
			"company": "Aerele Test",
			"currency": "INR",
			"selling_price_list": "Standard Selling",
			"po_no": "PO-77-" + "9" * 60,
			"order_type": "Sales",
			"set_warehouse": "Stores - AT",
			"tc_name": "Default Terms",
			"customer_address": "Acme-Billing",
			"contact_person": "Ravi-Acme",
			"items": [
				{"item_code": f"ITEM-{i}", "qty": i, "rate": 100.5 * i, "warehouse": "Stores - AT"}
				for i in range(1, 6)
			],
		}
		return {"doctype": "Sales Order", "values": values}

	def test_a_twelve_field_record_with_five_item_rows_fits_and_shows_everything(self):
		args = self.big_order()
		self.assertTrue(telegram_cards.is_full("create_doc", args))
		text = telegram_cards.render("create_doc", args)
		self.assertIn("Acme Industries &lt;Pvt&gt; &amp; Co", text)
		self.assertIn("PO-77-" + "9" * 60, text)
		for field in args["values"]:
			value = args["values"][field]
			if isinstance(value, str):
				self.assertIn(value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"), text)
		for i in range(1, 6):
			self.assertRegex(text, rf"\n{i}\. [^\n]*ITEM-{i} · [^\n]*: {i} · [^\n]*: {100.5 * i} · ")
		self.assertNotIn("more", text)
		self.assertNotIn("...", text)

	def test_every_other_argument_is_shown_as_json(self):
		args = {
			"doctype": "ToDo",
			"values": {"description": "x"},
			"mapped_from": {"doctype": "Lead", "name": "L-1"},
		}
		self.assertTrue(telegram_cards.is_full("create_doc", args))
		self.assertIn(
			'mapped_from: {"doctype": "Lead", "name": "L-1"}', telegram_cards.render("create_doc", args)
		)
		update = {"doctype": "ToDo", "name": "T-1", "changes": {"status": "Closed"}, "fields": ["priority"]}
		self.assertIn('fields: ["priority"]', telegram_cards.render("update_doc", update))

	def test_a_key_that_is_not_a_real_field_is_not_full(self):
		cases = (
			{"doctype": "ToDo", "values": {"descriptionx": "a"}},
			{"doctype": "No Such Form", "values": {"description": "a"}},
			{"doctype": "Sales Order", "values": {"items": [{"item_code": "A", "made_up": 1}]}},
			{
				"doctype": "Sales Order",
				"values": {"items": [{"doctype": "Sales Order Item", "item_code": "A"}]},
			},
			{"doctype": "ToDo", "values": {"description": {"nested": 1}}},
		)
		for args in cases:
			with self.subTest(args=args):
				self.assertFalse(telegram_cards.is_full("create_doc", args))

	def test_a_shared_label_shows_the_field_name(self):
		from jarvis.agents import telegram_card_text as t

		a = frappe._dict(label="Status", fieldname="status")
		b = frappe._dict(label="Status", fieldname="workflow_state")
		c = frappe._dict(label="Description", fieldname="description")
		meta = frappe._dict(fields=[a, b, c])
		self.assertEqual(t._label(meta, b), "Status (workflow_state)")
		self.assertEqual(t._label(meta, a), "Status (status)")
		self.assertEqual(t._label(meta, c), "Description")

	def test_values_read_one_way_only(self):
		from jarvis.agents import telegram_card_text as t

		data, check, num = (frappe._dict(fieldtype=x) for x in ("Data", "Check", "Int"))
		cases = [
			(data, None, "(empty)"),
			(data, "", "(empty)"),
			(data, "None", "None"),
			(data, "(empty)", '"(empty)"'),
			(data, True, "Yes"),
			(data, "True", "True"),
			(data, "Yes", '"Yes"'),
			(check, 1, "Yes"),
			(check, 0, "No"),
			(num, 0, "0"),
			(data, "0", '"0"'),
			(data, "Acme · Co", '"Acme · Co"'),
			(data, "Low -> High", '"Low -> High"'),
			(data, "Priority: High", '"Priority: High"'),
			(data, "two\nlines", '"two\\nlines"'),
			(data, '"Yes"', '"\\"Yes\\""'),
			(data, "10:30 meeting", "10:30 meeting"),
		]
		for df, value, shown in cases:
			with self.subTest(value=value):
				self.assertEqual(t._value(df, value), shown)

	def test_a_value_with_layout_marks_is_quoted_on_one_line_old_and_new(self):
		from jarvis.agents import telegram_card_text as t

		df = frappe._dict(fieldname="description", fieldtype="Data", label="Description")
		meta = frappe._dict(fields=[df], get_field=lambda f: df if f == "description" else None)
		lines = t._field_lines(meta, "description", "x -> y\nStatus: Closed", {"description": "a · b"})
		self.assertEqual(lines, ['Description: "a · b" -> "x -&gt; y\\nStatus: Closed"'])
		args = {"doctype": "ToDo", "values": {"description": "line one\nline two"}}
		self.assertTrue(telegram_cards.is_full("create_doc", args))
		self.assertEqual(telegram_cards.render("create_doc", args).count("\n"), 3)

	def test_a_string_that_could_fool_the_eye_is_not_full(self):
		for text in (
			"trailing ",
			" leading",
			"evil\u202egnp.exe",
			"zero\u200bwidth",
			"\u0301mark",
			"nul\x00here",
		):
			with self.subTest(text=repr(text)):
				self.assertFalse(
					telegram_cards.is_full("create_doc", {"doctype": "ToDo", "values": {"description": text}})
				)

	def test_a_long_value_is_shown_whole(self):
		long = "tg-approve " + "z" * 500
		args = {"doctype": "ToDo", "values": {"description": long}}
		self.assertTrue(telegram_cards.is_full("create_doc", args))
		self.park(args=args)
		self.assertIn(long, self.sent()["text"])
		self.assertEqual([b["text"] for b in self.keyboard()], ["Approve", "Reject"])

	def test_over_the_budget_falls_back_and_a_forged_approve_runs_nothing(self):
		long = "tg-approve " + "z" * 4000
		out = self.park(args={"doctype": "ToDo", "values": {"description": long}})
		self.assertTrue(out["ok"], out)
		self.assertEqual(out["data"]["note"], telegram_cards.NOT_FULL_NOTE)
		self.assertEqual(self.sent()["text"], "New ToDo: too long to show here. Open Jarvis to see it all.")
		self.assertEqual([b["text"] for b in self.keyboard()], ["Reject"])
		# A hand-made Approve press is judged from the sealed call and refused.
		out = self.press("a")
		self.assertEqual((out["action"], out["text"]), ("reply", telegram_decide.TOO_LONG))
		self.assertEqual(self.card().status, "Pending")
		self.assertFalse(self.todos())
		self.assertEqual(self.press("r")["text"], "Rejected.")

	def test_fullness_is_judged_from_the_sealed_call_at_the_press(self):
		self.park()
		with patch("jarvis.agents.telegram_card_text.MAX_TEXT", 10):
			out = self.press("a")
		self.assertEqual(out["text"], telegram_decide.TOO_LONG)
		self.assertFalse(self.todos())

	def test_a_card_parked_without_approve_never_runs_even_if_the_call_is_small(self):
		with patch("jarvis.agents.telegram_cards.is_full", return_value=False):
			self.park()
		self.assertEqual([b["text"] for b in self.keyboard()], ["Reject"])
		out = self.press("a")
		self.assertEqual(out["text"], telegram_decide.TOO_LONG)
		self.assertFalse(self.todos())

	def test_delete_submit_and_cancel_name_the_record_and_the_action(self):
		for tool, verb in (("delete_doc", "Delete"), ("submit_doc", "Submit"), ("cancel_doc", "Cancel")):
			with self.subTest(tool=tool):
				args = {"doctype": "ToDo", "name": "TD-1"}
				text = telegram_cards.render(tool, args, view={"title": "Call Ravi"})
				self.assertTrue(text.startswith(f"<b>{verb} ToDo TD-1 (Call Ravi)</b>\n"), text)
				self.assertTrue(telegram_cards.is_full(tool, args))
		# Not parkable on Telegram yet (T-3): they stay read only there.
		self.assertNotIn("delete_doc", telegram_cards.CARD_TOOLS)

	def test_the_open_button_is_only_an_https_link(self):
		with patch(
			"jarvis.agents.telegram_cards.get_url", return_value="https://erp.example.com/jarvis/agents"
		):
			self.assertEqual(
				telegram_cards._open_button(),
				{"text": "Open in Jarvis", "url": "https://erp.example.com/jarvis/agents"},
			)
		with patch(
			"jarvis.agents.telegram_cards.get_url", return_value="http://jarvis.localhost:8000/jarvis/agents"
		):
			self.assertIsNone(telegram_cards._open_button())


class TestTelegramUpdateCard(TelegramApproveCase):
	"""An update card names the record and shows each change as old -> new."""

	def setUp(self):
		super().setUp()
		with _as(OWNER):
			doc = frappe.get_doc(
				{"doctype": "ToDo", "description": "tg-approve update me", "priority": "Low"}
			).insert()
		frappe.db.commit()
		self.todo = doc.name

	def test_the_card_shows_old_and_new_and_approve_runs_the_sealed_change(self):
		out = self.park("update_doc", {"doctype": "ToDo", "name": self.todo, "changes": {"priority": "High"}})
		self.assertTrue(out["ok"], out)
		text = self.sent()["text"]
		self.assertTrue(text.startswith(f"<b>Change ToDo {self.todo}"), text)
		self.assertIn("Priority: Low -> High", text)
		self.assertEqual(self.press("a")["action"], "done")
		self.assertEqual(frappe.db.get_value("ToDo", self.todo, "priority"), "High")

	def test_a_record_changed_after_the_card_is_stale(self):
		self.park("update_doc", {"doctype": "ToDo", "name": self.todo, "changes": {"priority": "High"}})
		frappe.db.set_value("ToDo", self.todo, "description", "tg-approve changed elsewhere")
		frappe.db.commit()
		out = self.press("a")
		self.assertEqual((out["action"], out["text"]), ("edit", telegram_decide.STALE))
		self.assertEqual(self.pa_status(), ("Failed", "stale"))
		self.assertEqual(frappe.db.get_value("ToDo", self.todo, "priority"), "Low")

	def test_old_values_are_read_only_when_the_person_may_read_the_record(self):
		from jarvis.agents import telegram_card_text as t

		with _as(OTHER):
			self.assertEqual(t.record_view("ToDo", self.todo), {})
		with _as(OWNER):
			view = t.record_view("ToDo", self.todo)
		self.assertEqual(view["old"]["priority"], "Low")


class TestApprovedCardText(FrappeTestCase):
	"""The text of an approved card: a change of the agent's own shows its result's ``note``; a
	routine switch-on that ran but left the routine off never says "Done" (the routine check
	of an app event refused it, ``self_routines.apply`` action "on")."""

	def setUp(self):
		super().setUp()
		self.edited = []
		for p in (
			patch.object(telegram_cards, "_set"),
			patch.object(telegram_cards, "edit_message", side_effect=self._edit),
		):
			p.start()
			self.addCleanup(p.stop)

	def _edit(self, agent, chat_id, message_id, text, link=None):
		self.edited.append(text)
		return True

	def card(self, tool="save_routine"):
		return frappe._dict(
			name="CARD-x",
			tool=tool,
			pending_action="PA-not-there",
			agent="UA-x",
			chat_id=SENDER,
			message_id=str(MESSAGE_ID),
		)

	def approved(self, data, tool="save_routine", action="on") -> str:
		args = {"action": action, "routine": "RT-1"} if action else {}
		out = telegram_decide._approved(self.card(tool), {"ok": True, "data": data}, args)
		self.assertEqual(out["action"], "done")
		self.assertEqual(self.edited[-1], out["text"])
		return out["text"]

	def test_a_switch_on_that_left_the_routine_off_shows_why(self):
		note = "Gmail needs a new sign-in. The routine is off."
		text = self.approved({"name": "RT-1", "enabled": 0, "note": note})
		self.assertEqual(text, telegram_decide.APPROVED_STAYED_OFF.format(note))
		self.assertNotIn("Done", text)

	def test_a_switch_on_that_worked_shows_its_note(self):
		text = self.approved({"name": "RT-1", "enabled": 1, "note": "Switched on. Next run today."})
		self.assertEqual(text, "Approved. Switched on. Next run today.")

	def test_the_note_goes_as_plain_text_on_one_line_and_capped(self):
		note = "Sign in to <Gmail> & try\nagain. " + "x" * 5000
		text = self.approved({"enabled": 0, "note": note})
		self.assertIn("<Gmail> & try again.", text)
		self.assertNotIn("\n", text)
		self.assertLessEqual(len(text), len(telegram_decide.APPROVED_STAYED_OFF) + telegram_decide.MAX_NOTE)

	def test_without_a_note_or_for_an_erp_tool_the_receipt_stays(self):
		self.assertEqual(self.approved({"name": "RT-1"}), "Approved. Done: Updated.")
		self.assertEqual(
			self.approved({"note": "not ours", "enabled": 0}, tool="update_doc", action=None),
			"Approved. Done: Updated.",
		)

	def test_only_a_switch_on_can_read_as_stayed_off(self):
		# A plain save (no action) answers enabled 0 and a note written for the model: never shown.
		saved = {"name": "RT-1", "enabled": 0, "updated": True, "note": "Offer to switch it on."}
		self.assertEqual(self.approved(saved, action=None), "Approved. Done: Updated.")
		# Another carded action with enabled 0 in its result is not a failed switch-on.
		moved = {"name": "RT-1", "enabled": 0, "note": "New schedule: every day at 9 AM."}
		self.assertEqual(
			self.approved(moved, action="schedule"), "Approved. New schedule: every day at 9 AM."
		)

	def test_a_settings_change_shows_its_note(self):
		note = "Done. My settings are updated; I may take a few seconds to be ready again."
		text = self.approved({"name": "UA-x", "note": note}, tool="my_settings", action="on")
		self.assertEqual(text, f"Approved. {note}")
