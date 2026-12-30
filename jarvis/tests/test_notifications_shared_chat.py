"""Approval Board notices in a shared chat (#3226): only the person whose turn asked
or parked, and only while their access is live."""

from __future__ import annotations

import uuid
from unittest.mock import patch

import frappe

from jarvis.chat import collaboration as c
from jarvis.chat.collaboration_bindings import insert_message
from jarvis.notifications import channels, sweep, sync, trigger
from jarvis.tests._collaboration_committed import CommittedCollaborationCase
from jarvis.tests._share_helpers import OWNER, RECIPIENT, as_user

AR = "Jarvis Approval Request"
PA = "Jarvis Pending Action"
ASK = 'Choose one.\n```jarvis-ask\n{"questions":[{"q":"Which warehouse?","options":["A","B"]}]}\n```'


class TestSharedChatNotices(CommittedCollaborationCase):
	def setUp(self):
		super().setUp()
		for item in (
			patch("frappe.publish_realtime"),
			patch("jarvis.chat.events.publish_to_user"),
			patch("jarvis.chat.pump.ensure_pump"),
			patch("jarvis.chat.pump.lpush_wake"),
			patch.dict(frappe.conf, {"jarvis_approval_notices_enabled": 1}),
		):
			item.start()
			self.addCleanup(item.stop)
		self.addCleanup(self._wipe_notices)
		self.bound, self.turn = self.running_turn(self.binding(uuid.uuid4().hex))
		frappe.db.commit()

	def _wipe_notices(self):
		frappe.db.rollback()
		frappe.db.delete("Notification Log", {"name": ["like", channels.PREFIX + "%"]})
		frappe.db.commit()

	def sync(self, doctype, name):
		sync.sync(doctype, name)
		return channels.notified_users(doctype, name)

	def link(self, doctype, name):
		return frappe.db.get_value("Notification Log", channels.notice_name(doctype, name, RECIPIENT), "link")

	def revoke(self):
		frappe.db.set_value(c.SHARE, self.share, {"access_mode": "View", "access_revision": 3})
		frappe.db.commit()

	def test_shared_question_reaches_only_its_actor_and_closes_on_revoke(self):
		from jarvis.chat.collaboration_asks import materialize

		reply = insert_message(self.bound, {"role": "assistant", "content": ASK, "streaming": 0})
		frappe.db.set_value(
			"Jarvis Chat Turn", self.turn.name, {"state": "finalizing", "assistant_message": reply.name}
		)
		frappe.db.commit()
		name = materialize(self.turn.name)
		self.assertEqual(self.sync(AR, name), {RECIPIENT})
		self.assertNotIn(OWNER, channels.notified_users(AR, name))
		self.assertEqual(self.link(AR, name), f"/jarvis/shared/{self.conversation}")
		self.revoke()
		self.assertEqual(self.sync(AR, name), set())

	def test_shared_confirm_card_reaches_only_its_actor_at_once(self):
		from jarvis.chat.collaboration_callbacks import callback_scope, record_gateway_tool
		from jarvis.chat.pending_actions import park

		frappe.db.set_value(
			c.BINDING, self.bound.name, {"runtime_session_id": "physical", "runtime_policy_hash": "verified"}
		)
		frappe.db.commit()
		record_gateway_tool(self.turn.name, "qa-create", "jarvis__create_doc")
		with callback_scope(self.bound.session_key, "create_doc", "qa-create", wait_s=0):
			name = park(
				kind="chat",
				owner_user=RECIPIENT,
				exec_user=RECIPIENT,
				tool="create_doc",
				args={"doctype": "Note", "values": {"title": uuid.uuid4().hex, "content": "x"}},
				conversation=self.conversation,
				run_id=self.turn.name,
				summary="Create a Note",
			)
		self.assertEqual(self.sync(PA, name), {RECIPIENT})
		self.assertEqual(self.link(PA, name), f"/jarvis/shared/{self.conversation}")
		self.revoke()
		self.assertEqual(self.sync(PA, name), set())

	def test_losing_chat_access_takes_the_notice_without_waiting_for_the_sweep(self):
		from jarvis.chat import collaboration_access, sharing
		from jarvis.chat.collaboration_asks import materialize

		def to_view_only():
			with as_user(OWNER):
				collaboration_access.set_access(self.conversation, RECIPIENT, "View")

		def removed():
			with as_user(OWNER):
				sharing._revoke_share(self.share)

		reply = insert_message(self.bound, {"role": "assistant", "content": ASK, "streaming": 0})
		frappe.db.set_value(
			"Jarvis Chat Turn", self.turn.name, {"state": "finalizing", "assistant_message": reply.name}
		)
		frappe.db.commit()
		name = materialize(self.turn.name)
		before = frappe.db.get_value(c.SHARE, self.share, ["access_mode", "access_revision"], as_dict=True)
		for lose_access in (to_view_only, removed):
			with self.subTest(lose_access.__name__):
				frappe.db.set_value(c.SHARE, self.share, dict(before))
				frappe.db.commit()
				self.assertEqual(self.sync(AR, name), {RECIPIENT})
				with patch.object(frappe, "enqueue") as enqueue:
					lose_access()
					frappe.db.commit()
				jobs = [call for call in enqueue.call_args_list if call.args[0] == trigger._RESYNC_USER]
				self.assertEqual([call.kwargs["user"] for call in jobs], [RECIPIENT])
				sweep.resync_user(RECIPIENT)
				self.assertEqual(channels.notified_users(AR, name), set())

	def test_the_board_actions_keep_a_shared_notice_current(self):
		from jarvis.chat.collaboration_api import answer_question
		from jarvis.chat.collaboration_asks import materialize

		jobs = []

		def enqueue(method, **kwargs):
			if str(method).startswith("jarvis.notifications."):
				jobs.append(kwargs)

		reply = insert_message(self.bound, {"role": "assistant", "content": ASK, "streaming": 0})
		frappe.db.set_value(
			"Jarvis Chat Turn", self.turn.name, {"state": "finalizing", "assistant_message": reply.name}
		)
		frappe.db.commit()

		def drain():
			frappe.db.commit()
			while jobs:
				kwargs = jobs.pop()
				sync.sync(kwargs["item_doctype"], kwargs["item_name"])

		with patch.object(frappe, "enqueue", side_effect=enqueue):
			name = materialize(self.turn.name)
			drain()
			self.assertEqual(channels.notified_users(AR, name), {RECIPIENT})
			with as_user(RECIPIENT):
				self.assertTrue(answer_question(self.conversation, name, "A")["ok"])
			drain()
			self.assertEqual(channels.notified_users(AR, name), set())
