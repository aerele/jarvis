"""The agent's own routines and settings from Telegram (owner, 2026-12-02: "anything can be done
via chat also"). Every actor (owner private, owner in a group, shared person private, guest, an
allowed request, a routine run) against reads, act-at-once changes and carded changes, through the
real gate (``api._run_tool``) with a Telegram session key. No model is called and no job runs; the
Bot API is a fake."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import frappe
from frappe.utils import now_datetime

from jarvis import api
from jarvis.agents import channels, run_reply, telegram_cards, telegram_decide
from jarvis.agents import steps as S
from jarvis.agents import telegram_groups as tg
from jarvis.chat import user_agents as ua
from jarvis.tests._user_agent_helpers import DOCTYPE, OTHER, OWNER, _as
from jarvis.tests.test_agents_self_settings import SettingsCase
from jarvis.tools import _agent_run_ctx

TOKEN = "123456789:AAH" + "x" * 32
OWNER_SENDER = "5550101"
OTHER_SENDER = "5550102"
GUEST = "5550199"
CHAT = "-1001234567890"
ROUTINE = "Jarvis Routine"
RUN = "Jarvis Routine Run"


def _resp(result):
	resp = MagicMock(status_code=200)
	resp.json.return_value = {"ok": True, "result": result}
	return resp


class TelegramSelfCase(SettingsCase):
	def setUp(self):
		super().setUp()
		self.addCleanup(self._wipe_tg)
		self._start(patch.dict(frappe.conf, {telegram_cards.SITE_FLAG: 1, tg.SITE_FLAG: 1}))
		self._start(patch("jarvis.agents.channels.requests.get", side_effect=OSError("offline")))
		self._start(patch("jarvis.agents.channels._token", return_value=TOKEN))
		self.sent: list[tuple[str, dict]] = []
		self._start(patch("jarvis.agents.telegram_cards.requests.post", side_effect=self._bot))
		self._start(patch("jarvis.agents.telegram_out.requests.post", side_effect=self._bot))
		frappe.db.set_value(
			DOCTYPE,
			self.agent.name,
			{
				"telegram_enabled": 1,
				"telegram_changes": 1,
				"telegram_groups": 1,
				"telegram_bot_username": "f0_bot",
			},
			update_modified=False,
		)
		self.account = self.agent.agent_id
		self.link(OWNER, OWNER_SENDER)
		self.link(OTHER, OTHER_SENDER)
		self.register_group()
		frappe.cache.delete_keys("jarvis:tgname:")
		frappe.cache.delete_keys("jarvis:tgmention:")

	def _wipe_tg(self):
		frappe.db.rollback()
		_agent_run_ctx.clear_session_key()
		frappe.db.delete(telegram_cards.CARD)
		frappe.db.delete("Jarvis Pending Action", {"kind": "telegram"})
		frappe.db.delete(tg.GROUP)
		frappe.db.delete(tg.ASK)
		frappe.db.delete(channels.LINK, {"account": self.account})
		frappe.db.delete("Jarvis Chat Session", {"session_key": ["like", f"agent:{self.account}:%"]})
		frappe.db.commit()

	def _bot(self, url, json=None, timeout=None):
		method = url.rsplit("/", 1)[-1]
		self.sent.append((method, json or {}))
		if method == "getChatMember":
			return _resp({"user": {"first_name": "Kavin"}})
		return _resp({"message_id": 700 + len(self.sent)} if method == "sendMessage" else True)

	def link(self, user, sender):
		doc = frappe.new_doc(channels.LINK)
		doc.update(
			{
				"channel": "telegram",
				"account": self.account,
				"sender_id": sender,
				"user": user,
				"status": "active",
				"linked_at": now_datetime(),
			}
		)
		doc.insert(ignore_permissions=True)

	def register_group(self):
		doc = frappe.new_doc(tg.GROUP)
		doc.update(
			{
				"account": self.account,
				"agent": self.agent.name,
				"chat_id": CHAT,
				"title": "Sales",
				"status": "active",
				"registered_by": OWNER,
				"registered_at": now_datetime(),
			}
		)
		doc.insert(ignore_permissions=True)

	def private_key(self, sender=OWNER_SENDER):
		return channels.session_key_for(self.account, sender)

	def group_key(self, sender=OWNER_SENDER, user=OWNER):
		key = tg.person_key(self.account, CHAT, sender)
		channels._write_row(key, user)
		return key

	def tcall(self, tool, args, key, user=OWNER):
		"""One tool call through the gate as the session's person, with its refusal first (as
		``call_tool`` does)."""
		_agent_run_ctx.set_session_key(key)
		try:
			if refusal := ua.tool_refusal(key, user, tool):
				return {"ok": False, "error": {"message": refusal}}
			with _as(user):
				return api._run_tool(tool, dict(args))
		finally:
			_agent_run_ctx.clear_session_key()

	def cards(self):
		return [b for m, b in self.sent if m == "sendMessage" and "reply_markup" in b]


class TestOwnerOnTelegram(TelegramSelfCase):
	def test_reads_work_in_his_private_chat_and_his_group_turn(self):
		for key in (self.private_key(), self.group_key()):
			with self.subTest(key=key.split(":")[2]):
				out = self.tcall("propose_routine", {"action": "list"}, key)
				self.assertTrue(out["ok"], out)
				self.assertEqual(out["data"]["routines"][0]["routine"], self.mine)
				shown = self.tcall("my_settings", {"action": "show"}, key)
				self.assertTrue(shown["ok"], shown)
				apps = self.tcall("my_settings", {"action": "apps"}, key)
				self.assertTrue(apps["ok"], apps)

	def test_run_now_acts_at_once_and_reports_to_the_chat_it_was_asked_in(self):
		out = self.tcall(
			"save_routine", {"action": "run", "routine": "Daily sales summary"}, self.private_key()
		)
		self.assertTrue(out["ok"], out)
		state = frappe.parse_json(frappe.db.get_value(RUN, out["data"]["run"], "state_json"))
		self.assertEqual(state[S.TELEGRAM_KEY], {"account": self.account, "sender": OWNER_SENDER})
		frappe.db.delete(RUN, {"routine": self.mine})
		out = self.tcall(
			"save_routine", {"action": "run", "routine": "Daily sales summary"}, self.group_key()
		)
		self.assertTrue(out["ok"], out)
		state = frappe.parse_json(frappe.db.get_value(RUN, out["data"]["run"], "state_json"))
		self.assertEqual(state[S.TELEGRAM_KEY]["chat"], CHAT)

	def test_a_carded_change_parks_a_telegram_card_and_approve_applies_it(self):
		out = self.tcall(
			"save_routine", {"action": "on", "routine": "Daily sales summary"}, self.private_key()
		)
		self.assertEqual(out["data"]["status"], "pending_confirmation", out)
		self.assertFalse(frappe.db.get_value(ROUTINE, self.mine, "enabled"))
		card = self.cards()[0]
		self.assertEqual(card["chat_id"], OWNER_SENDER)
		self.assertIn("<b>Switch on routine Daily sales summary</b>", card["text"])
		token = card["reply_markup"]["inline_keyboard"][0][0]["callback_data"].split(":", 2)[2]
		row = frappe.get_all(telegram_cards.CARD, fields=["message_id"])[0]
		press = {
			"channel": "telegram",
			"account": self.account,
			"sender_id": OWNER_SENDER,
			"chat_id": OWNER_SENDER,
			"message_id": int(row.message_id),
			"decision": "a",
			"token": token,
			"is_group": False,
		}
		frappe.set_user("Guest")
		try:
			result = telegram_decide.decide(self.private_key(), press)
		finally:
			frappe.set_user("Administrator")
		self.assertTrue(result["ok"], result)
		self.assertEqual(frappe.db.get_value(ROUTINE, self.mine, "enabled"), 1)
		# The card shows the result's own sentence, read through the real executor's result.
		self.assertTrue(result["text"].startswith("Approved. Switched on."), result["text"])

	def test_a_carded_change_in_the_group_asks_him_by_mention(self):
		# Files are always on, so the carded widening here is the memory switch.
		frappe.db.set_value(DOCTYPE, self.agent.name, "memory_enabled", 0)
		out = self.tcall("my_settings", {"action": "on", "what": "memory"}, self.group_key())
		self.assertEqual(out["data"]["status"], "pending_confirmation", out)
		card = self.cards()[0]
		self.assertEqual(card["chat_id"], CHAT)
		self.assertTrue(
			card["text"].startswith(f'<a href="tg://user?id={OWNER_SENDER}">Kavin</a>, approve this change?')
		)

	def test_connecting_an_app_stays_in_the_browser(self):
		out = self.tcall("my_settings", {"action": "connect"}, self.private_key())
		self.assertTrue(out["ok"], out)
		self.assertIn("Open Jarvis to connect it.", out["data"]["note"])

	def test_cards_need_the_switches_like_every_telegram_change(self):
		frappe.db.set_value(DOCTYPE, self.agent.name, "telegram_changes", 0)
		out = self.tcall(
			"save_routine", {"action": "on", "routine": "Daily sales summary"}, self.private_key()
		)
		self.assertFalse(out.get("ok"), out)
		self.assertFalse(self.cards())


class TestOtherActors(TelegramSelfCase):
	def test_a_shared_person_cannot_touch_the_owners_routines(self):
		out = self.tcall(
			"save_routine",
			{"action": "run", "routine": "Daily sales summary"},
			self.private_key(OTHER_SENDER),
			user=OTHER,
		)
		self.assertFalse(out.get("ok"), out)
		self.assertFalse(frappe.get_all(RUN, filters={"routine": self.mine}))

	def test_a_guest_gets_an_honest_line_and_no_card(self):
		key = tg.person_key(self.account, CHAT, GUEST)
		out = tg.ask(key, "jarvis__propose_routine")
		self.assertEqual(out["text"], "Say exactly: 'Only Kavin can ask me about my routines and settings.'")
		self.assertEqual(tg.ask(key, "my_settings")["text"], out["text"])
		self.assertFalse(self.cards())
		self.assertEqual(ua.tool_refusal(key, OWNER, "propose_routine"), channels.NOT_LINKED)

	def test_an_allowed_request_cannot_reach_them(self):
		grant = tg.grant_key(self.account, CHAT, "abcdefghij")
		for tool in ("propose_routine", "save_routine", "my_settings"):
			with self.subTest(tool=tool):
				self.assertEqual(
					tg.tool_refusal(grant, OWNER, tool),
					"Say exactly: 'Only Kavin can ask me about my routines and settings.'",
				)

	def test_a_routine_run_never_uses_them(self):
		from jarvis.agents import self_routines

		frappe.flags.in_agent_routine = True
		frappe.flags.agent_routine_agent = self.agent.name
		try:
			with _as(OWNER), self.assertRaises(Exception):
				self_routines.person_scope()
		finally:
			frappe.flags.in_agent_routine = False
			frappe.flags.agent_routine_agent = None

	def test_a_group_key_without_its_own_session_row_is_not_a_person(self):
		from jarvis.agents import self_routines

		key = tg.person_key(self.account, CHAT, GUEST)
		_agent_run_ctx.set_session_key(key)
		try:
			with _as(OWNER), self.assertRaises(Exception):
				self_routines.person_scope()
		finally:
			_agent_run_ctx.clear_session_key()

	def test_the_web_chat_is_unchanged(self):
		conv = self.thread()
		r, token, card = self.call(
			"save_routine", {"action": "on", "routine": "Daily sales summary"}, conv=conv
		)
		self.assertEqual(r["data"]["status"], "pending_confirmation", r)
		self.assertTrue(token)
		self.assertFalse(self.cards())


class TestRunResultInTheGroup(TelegramSelfCase):
	def test_the_result_of_a_run_asked_in_the_group_goes_to_the_group_without_buttons(self):
		out = self.tcall(
			"save_routine", {"action": "run", "routine": "Daily sales summary"}, self.group_key()
		)
		run = out["data"]["run"]
		frappe.db.set_value(RUN, run, {"status": "completed"})
		self.sent.clear()
		with patch.object(run_reply, "report_lines", return_value=[]):
			run_reply.tell(run, "completed")
		msgs = [b for m, b in self.sent if m == "sendMessage"]
		self.assertEqual(msgs[0]["chat_id"], CHAT)
		self.assertNotIn("callback_data", str(msgs[0].get("reply_markup")))

	def test_a_removed_group_sends_the_result_to_his_private_chat(self):
		out = self.tcall(
			"save_routine", {"action": "run", "routine": "Daily sales summary"}, self.group_key()
		)
		run = out["data"]["run"]
		frappe.db.set_value(RUN, run, {"status": "completed"})
		frappe.db.set_value(tg.GROUP, {"chat_id": CHAT}, "status", "removed")
		self.sent.clear()
		with patch.object(run_reply, "report_lines", return_value=[]):
			run_reply.tell(run, "completed")
		msgs = [b for m, b in self.sent if m == "sendMessage"]
		self.assertEqual(msgs[0]["chat_id"], OWNER_SENDER)


class TestRoutineCardTextOnTelegram(TelegramSelfCase):
	"""``self_card_text`` of a builder routine card: a new routine and an update (wave 8) read
	truthfully, an update never as a new routine."""

	ROUTINE_CARD = {
		"kind": "routine",
		"action": "create",
		"routine": "",
		"current_title": "",
		"before": "",
		"was_on": False,
		"title": "Weekly overdue invoices",
		"trigger": {"text": "Every Monday at 9:00 AM"},
		"steps": ["List overdue sales invoices"],
		"will": [],
		"enabled": False,
	}

	def test_a_new_routine_reads_as_new(self):
		text = telegram_cards.self_card_text(self.ROUTINE_CARD)
		self.assertTrue(text.startswith("<b>New routine Weekly overdue invoices</b>"), text)
		self.assertIn("Saved switched off.", text)
		self.assertNotIn("Change routine", text)

	def test_an_update_says_it_changes_the_routine_what_it_was_and_that_it_goes_off(self):
		card = {
			**self.ROUTINE_CARD,
			"action": "update",
			"routine": "r-1",
			"current_title": "Weekly overdue invoices",
			"title": "Overdue <fixed>",
			"before": "2 steps, Every Monday at 9:00 AM",
			"was_on": True,
		}
		text = telegram_cards.self_card_text(card)
		self.assertTrue(text.startswith("<b>Change routine Weekly overdue invoices</b>"), text)
		self.assertNotIn("New routine", text)
		self.assertIn("New title: Overdue &lt;fixed&gt;", text)
		self.assertIn("Now: 2 steps, Every Monday at 9:00 AM", text)
		self.assertIn("Saved switched off.", text)
		self.assertIn("It is on now. Test it again, then switch it on.", text)

	def test_an_update_keeping_its_title_shows_no_new_title(self):
		card = {**self.ROUTINE_CARD, "action": "update", "current_title": "Weekly overdue invoices"}
		text = telegram_cards.self_card_text(card)
		self.assertNotIn("New title", text)
		self.assertNotIn("It is on now", text)
