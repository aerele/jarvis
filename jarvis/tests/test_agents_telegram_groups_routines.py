"""Telegram groups, slice 2 (Amendments 29): a routine's message to a registered group, and the
group switch from the agent's own chat. Every chat call goes through the real gate in a real
thread of the agent; no model is called and no job runs. The Bot API is a fake."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import frappe
from frappe.utils import now_datetime

from jarvis.agents import channels, runner, self_settings, telegram_buttons
from jarvis.agents import telegram_groups as tg
from jarvis.tests._user_agent_helpers import DOCTYPE, OTHER, OWNER
from jarvis.tests.test_agents_self_settings import SettingsCase

CHAT = "-1001234567890"
OWNER_SENDER = "5550101"
GUEST = "5550199"
TOKEN = "123456789:AAH" + "x" * 32
ROUTINE = "Jarvis Routine"


def _resp(result):
	resp = MagicMock(status_code=200)
	resp.json.return_value = {"ok": True, "result": result}
	return resp


class GroupRoutineCase(SettingsCase):
	def setUp(self):
		super().setUp()
		self.addCleanup(self._wipe)
		self._start(patch.dict(frappe.conf, {tg.SITE_FLAG: 1}))
		self._start(patch("jarvis.agents.channels.requests.get", side_effect=OSError("offline")))
		self.sent: list[dict] = []
		self._start(patch("jarvis.agents.telegram_out.requests.post", side_effect=self._bot))
		frappe.db.set_value(
			DOCTYPE,
			self.agent.name,
			{"telegram_enabled": 1, "telegram_groups": 1, "telegram_bot_username": "f0_bot"},
			update_modified=False,
		)
		self._start(patch("jarvis.agents.channels._token", return_value=TOKEN))
		self.link(OWNER, OWNER_SENDER)
		self.group = self.register("Sales team")

	def _wipe(self):
		frappe.db.rollback()
		frappe.db.delete(tg.GROUP)
		frappe.db.delete(channels.LINK, {"account": self.agent.agent_id})
		frappe.db.commit()

	def _bot(self, url, json=None, timeout=None):
		self.sent.append(json or {})
		return _resp({"message_id": 900 + len(self.sent)})

	def link(self, user, sender):
		doc = frappe.new_doc(channels.LINK)
		doc.update(
			{
				"channel": "telegram",
				"account": self.agent.agent_id,
				"sender_id": sender,
				"user": user,
				"status": "active",
				"linked_at": now_datetime(),
			}
		)
		doc.insert(ignore_permissions=True)

	def register(self, title, chat=CHAT):
		doc = frappe.new_doc(tg.GROUP)
		doc.update(
			{
				"account": self.agent.agent_id,
				"agent": self.agent.name,
				"chat_id": chat,
				"title": title,
				"status": "active",
				"registered_by": OWNER,
				"registered_at": now_datetime(),
			}
		)
		doc.insert(ignore_permissions=True)
		return doc.name

	def send_to(self, deliver_to, user=OWNER, routine=None):
		conv = self.thread(user)
		return self.call(
			"save_routine",
			{"action": "send_to", "routine": routine or "Daily sales summary", "deliver_to": deliver_to},
			user=user,
			conv=conv,
		)


class TestRoutineToGroup(GroupRoutineCase):
	def test_the_owner_chooses_a_group_with_a_card_and_confirm_stores_it(self):
		r, token, card = self.send_to("group:sales TEAM")
		self.assertEqual(r["data"]["status"], "pending_confirmation", r)
		self.assertFalse(frappe.db.get_value(ROUTINE, self.mine, "deliver_to_group"))
		self.assertEqual(card["headline"], "Send Daily sales summary to the group Sales team too?")
		self.assertIn(
			{"label": "Who sees it", "value": "Everyone in that group will see each run's message."},
			card["rows"],
		)
		self.assertTrue(self.confirm(token)["ok"])
		self.assertEqual(frappe.db.get_value(ROUTINE, self.mine, "deliver_to_group"), self.group)
		# Back to the owner only: also a card.
		r, token, card = self.send_to("me")
		self.assertEqual(card["headline"], "Send Daily sales summary only to you?")
		self.assertTrue(self.confirm(token)["ok"])
		self.assertFalse(frappe.db.get_value(ROUTINE, self.mine, "deliver_to_group"))

	def test_a_non_owner_cannot_send_a_routine_to_a_group(self):
		theirs = self.routine(OTHER, "Other's summary")
		r, token, _card = self.send_to("group:Sales team", user=OTHER, routine=theirs)
		self.assertFalse(r["ok"], r)
		self.assertIsNone(token)
		self.assertIn("Only this agent's owner", r["error"]["message"])
		# Nor by a direct save of the stored field.
		with self.assertRaises(frappe.PermissionError):
			from jarvis.agents import routine_store

			routine_store.save_routine({"deliver_to_group": self.group}, owner=OTHER, name=theirs)

	def test_an_unregistered_group_cannot_be_chosen(self):
		r, token, _card = self.send_to("group:Nobody's group")
		self.assertFalse(r["ok"], r)
		self.assertIsNone(token)
		other_agent_group = self.register("Elsewhere", chat="-1009999999999")
		frappe.db.set_value(tg.GROUP, other_agent_group, "agent", "some-other-agent")
		r, token, _card = self.send_to("group:Elsewhere")
		self.assertFalse(r["ok"], r)

	def test_the_message_goes_to_the_owner_and_the_group_and_the_bell(self):
		frappe.db.set_value(ROUTINE, self.mine, "deliver_to_group", self.group)
		out = runner._notify(
			OWNER, self.agent.name, "Routine Daily sales summary", "12 orders\nTop: ACME", routine=self.mine
		)
		self.assertEqual(out, "sent")
		chats = [m.get("chat_id") for m in self.sent]
		self.assertIn(CHAT, chats)
		self.assertIn(OWNER_SENDER, chats)
		group_msg = next(m for m in self.sent if m.get("chat_id") == CHAT)
		self.assertIn("<b>Routine Daily sales summary</b>", group_msg["text"])
		self.assertNotIn("reply_markup", group_msg)
		self.assertTrue(
			frappe.db.exists("Notification Log", {"for_user": OWNER, "subject": ["like", "%Daily sales%"]})
		)

	def test_a_removed_group_or_a_switch_off_falls_back_to_the_owner(self):
		frappe.db.set_value(ROUTINE, self.mine, "deliver_to_group", self.group)
		frappe.db.set_value(tg.GROUP, self.group, "status", "removed")
		out = runner._notify(OWNER, self.agent.name, "Routine X", "text", routine=self.mine)
		self.assertEqual(out, tg.GROUP_FELL_BACK)
		self.assertNotIn(CHAT, [m.get("chat_id") for m in self.sent])
		self.assertIn(OWNER_SENDER, [m.get("chat_id") for m in self.sent])
		frappe.db.set_value(tg.GROUP, self.group, "status", "active")
		with patch.dict(frappe.conf, {tg.SITE_FLAG: 0}):
			self.assertEqual(tg.send_routine_message(self.mine, "S", "t"), tg.GROUP_FELL_BACK)
		frappe.db.set_value(DOCTYPE, self.agent.name, "telegram_groups", 0)
		self.assertEqual(tg.send_routine_message(self.mine, "S", "t"), tg.GROUP_FELL_BACK)

	def test_the_notify_step_says_where_the_message_went(self):
		from jarvis.agents.steps import flow

		frappe.db.set_value(ROUTINE, self.mine, "deliver_to_group", self.group)
		frappe.db.set_value(tg.GROUP, self.group, "status", "removed")
		# A real run, not "Try it" (a MagicMock's ``test`` would be truthy and take the dry-run path).
		ctx = MagicMock(
			run_user=OWNER, agent=self.agent.name, title="Daily", routine=self.mine, run="R-1", test=False
		)
		with patch("jarvis.agents.runner.from_telegram", return_value=False):
			out = flow.notify_owner(ctx, {"template": "Done {count}"})
		self.assertEqual(out["group"], tg.GROUP_FELL_BACK)

	def test_a_guest_pressing_run_again_in_the_group_is_refused(self):
		req = {
			"channel": "telegram",
			"account": self.agent.agent_id,
			"sender_id": GUEST,
			"chat_id": CHAT,
			"message_id": 901,
			"verb": "g",
			"token": "A" * 22,
			"is_group": True,
		}
		frappe.set_user("Guest")
		try:
			out = telegram_buttons.press(channels.session_key_for(self.agent.agent_id, GUEST), req)
		finally:
			frappe.set_user("Administrator")
		self.assertFalse(out["ok"])
		self.assertFalse(telegram_buttons._shape_ok(req))


class TestGroupSwitchFromChat(GroupRoutineCase):
	def test_on_is_a_card_off_is_at_once_and_hidden_while_the_site_offers_no_groups(self):
		frappe.db.set_value(DOCTYPE, self.agent.name, "telegram_groups", 0)
		conv = self.thread()
		r, token, card = self.settings({"action": "on", "what": "groups"}, conv=conv)
		self.assertEqual(r["data"]["status"], "pending_confirmation", r)
		self.assertFalse(self.value("telegram_groups"))
		self.assertTrue(self.confirm(token)["ok"])
		self.assertEqual(self.value("telegram_groups"), 1)
		conv = self.thread()
		r, token, _card = self.settings({"action": "off", "what": "groups"}, conv=conv)
		self.assertTrue(r["ok"], r)
		self.assertIsNone(token)
		self.assertEqual(self.value("telegram_groups"), 0)
		with patch.dict(frappe.conf, {tg.SITE_FLAG: 0}):
			self.assertNotIn("groups", self_settings._switches())

	def test_a_shared_person_cannot_switch_groups(self):
		conv = self.thread(OTHER)
		self.settings({"action": "off", "what": "groups"}, user=OTHER, conv=conv)
		# Refused or parked for the owner: nothing changes.
		self.assertEqual(self.value("telegram_groups"), 1)


class TestGroupsInTheDialog(GroupRoutineCase):
	def test_the_owner_sees_the_groups_and_removes_one_a_shared_person_cannot(self):
		from jarvis.agents import api_channels, card

		row = frappe.db.get_value(DOCTYPE, self.agent.name, "*", as_dict=True)
		mine = card.agent_dto(row, OWNER)["telegram"]
		self.assertTrue(mine["groups_enabled"] and mine["groups_offered"])
		self.assertEqual(mine["groups"], [{"name": self.group, "title": "Sales team"}])
		self.assertNotIn(CHAT, str(mine))
		self.assertEqual(card.agent_dto(row, OTHER)["telegram"]["groups"], [])
		frappe.set_user(OTHER)
		try:
			with self.assertRaises(frappe.PermissionError):
				api_channels.remove_channel_group(self.agent.name, self.group)
		finally:
			frappe.set_user("Administrator")
		frappe.set_user(OWNER)
		try:
			out = api_channels.remove_channel_group(self.agent.name, self.group)
		finally:
			frappe.set_user("Administrator")
		self.assertTrue(out["data"]["removed"])
		self.assertEqual(frappe.db.get_value(tg.GROUP, self.group, "status"), "removed")
