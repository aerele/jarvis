"""Steer: a text message added while a reply is running (jarvis.chat.api.steer_message)."""

from contextlib import contextmanager
from datetime import timedelta
from unittest.mock import MagicMock, patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import now_datetime

from jarvis.chat import api, stale_scan
from jarvis.chat.api import create_conversation
from jarvis.tests.test_chat_api import (
	TEST_USER,
	_cleanup_user_conversations,
	_ensure_test_user,
)

MSG = "Jarvis Chat Message"
CONV = "Jarvis Conversation"
TURN = "Jarvis Chat Turn"
SESSION_KEY = "agent:main:steer-test"


def _msg(conversation: str, seq: int, role: str, **fields):
	doc = frappe.get_doc(
		{"doctype": MSG, "conversation": conversation, "seq": seq, "role": role, "content": "x", **fields}
	)
	doc.flags.jarvis_server_write = True
	doc.insert(ignore_permissions=True)
	return doc


class _SteerCase(FrappeTestCase):
	def setUp(self):
		# Steer is off on live turns (api.STEER_ENABLED); these tests pin the code path it
		# switches on.
		on = patch.object(api, "STEER_ENABLED", True)
		on.start()
		self.addCleanup(on.stop)
		_ensure_test_user()
		self._orig_user = frappe.session.user
		frappe.set_user(TEST_USER)
		_cleanup_user_conversations()
		self.conv = create_conversation()
		frappe.db.set_value(CONV, self.conv, "session_key", SESSION_KEY)
		self.user_row = _msg(self.conv, 1, "user", content="count to 40")
		self.reply = _msg(self.conv, 2, "assistant", content="", streaming=1)
		self.sess = MagicMock()
		self.sess.chat_send.return_value = {"runId": "ghost", "status": "started"}

	def tearDown(self):
		frappe.db.rollback()
		_cleanup_user_conversations()
		frappe.set_user(self._orig_user)

	@contextmanager
	def gateway(self):
		@contextmanager
		def checkout(url, **kw):
			yield self.sess

		with (
			patch("jarvis.chat.agent_session_pool.checkout", checkout),
			patch.object(api, "_conversation_busy", return_value=True),
		):
			yield

	def count(self, **filters):
		return frappe.db.count(MSG, {"conversation": self.conv, **filters})


class TestSteerMessage(_SteerCase):
	def test_steer_stores_row_and_sends_on_running_session_without_a_turn(self):
		# Break caught: a steer that starts a second turn, relays the ghost run, or sends on the wrong key.
		with self.gateway():
			out = api.steer_message(self.conv, "  also say DONE  ")
		self.assertTrue(out["ok"])
		self.sess.chat_send.assert_called_once()
		args = self.sess.chat_send.call_args.args
		self.assertEqual(args[:2], (SESSION_KEY, "also say DONE"))
		self.assertTrue(args[2].startswith("steer-"))
		self.sess.relay_turn_events.assert_not_called()
		self.assertEqual(frappe.db.count(TURN, {"conversation": self.conv}), 0)
		row = frappe.db.get_value(
			MSG, out["message"]["name"], ["role", "content", "steered", "seq"], as_dict=1
		)
		self.assertEqual((row.role, row.content, row.steered), ("user", "also say DONE", 1))
		self.assertEqual(self.count(role="assistant"), 1, "no second placeholder")

	def test_reply_stays_after_the_steered_row(self):
		# Break caught: the final reply landing above the message that steered it (list sorts by seq).
		with self.gateway():
			out = api.steer_message(self.conv, "more")
		steered_seq = frappe.db.get_value(MSG, out["message"]["name"], "seq")
		reply_seq = frappe.db.get_value(MSG, self.reply.name, "seq")
		self.assertGreater(reply_seq, steered_seq)
		self.assertEqual(out["reply_seq"], reply_seq)

	def test_not_running_returns_not_running_and_stores_nothing(self):
		# Break caught: a steer into an idle chat that sends to the gateway or leaves a stray user row.
		frappe.db.set_value(MSG, self.reply.name, "streaming", 0)
		with self.gateway(), patch.object(api, "_conversation_busy", return_value=False):
			out = api.steer_message(self.conv, "hello")
		self.assertEqual(out, {"ok": False, "reason": "not_running"})
		self.sess.chat_send.assert_not_called()
		self.assertEqual(self.count(role="user"), 1)

	def test_attachments_are_refused(self):
		# Break caught: an attachment steer, which the gateway would fall back to a followup run.
		with self.gateway():
			out = api.steer_message(self.conv, "see file", attachments='[{"file_url": "/files/a.png"}]')
		self.assertEqual(out["reason"], "attachments_not_supported")
		self.sess.chat_send.assert_not_called()
		self.assertEqual(self.count(role="user"), 1)

	def test_empty_text_is_refused(self):
		# Break caught: a blank steer stored and sent.
		with self.gateway():
			out = api.steer_message(self.conv, "   ")
		self.assertEqual(out["reason"], "empty")
		self.sess.chat_send.assert_not_called()

	def test_gateway_failure_stores_nothing(self):
		# Break caught: a steer the agent never received that still shows in the chat.
		self.sess.chat_send.side_effect = RuntimeError("gateway down")
		with self.gateway(), patch("frappe.log_error"):
			out = api.steer_message(self.conv, "more")
		self.assertEqual(out["reason"], "steer_failed")
		self.assertEqual(self.count(role="user"), 1)
		self.assertEqual(frappe.db.get_value(MSG, self.reply.name, "seq"), 2)

	def test_another_users_conversation_is_refused(self):
		# Break caught: steering into a chat someone else owns.
		other = "jarvis-steer-other@example.com"
		_ensure_test_user(other)
		frappe.set_user(other)
		try:
			with self.gateway(), self.assertRaises(frappe.PermissionError):
				api.steer_message(self.conv, "hi")
		finally:
			frappe.set_user(TEST_USER)
		self.sess.chat_send.assert_not_called()
		self.assertEqual(self.count(role="user"), 1)

	def test_armed_macro_conversation_is_refused(self):
		# Break caught: a steer injecting a message into an armed (skip_confirmation) macro run log.
		frappe.db.set_value(CONV, self.conv, "skip_confirmation", 1)
		with self.gateway(), self.assertRaises(frappe.ValidationError):
			api.steer_message(self.conv, "run the covered set")
		self.sess.chat_send.assert_not_called()
		self.assertEqual(self.count(role="user"), 1)

	def test_quota_refusal_stores_nothing_and_calls_no_gateway(self):
		# Break caught: steering past a usage limit or suspended plan that a normal send would hit.
		with (
			self.gateway(),
			patch.object(api, "validate_can_send", return_value=(False, "usage_limit")),
		):
			out = api.steer_message(self.conv, "more")
		self.assertEqual(out["reason"], "usage_limit")
		self.sess.chat_send.assert_not_called()
		self.assertEqual(self.count(role="user"), 1)
		self.assertEqual(frappe.db.get_value(MSG, self.reply.name, "seq"), 2)


class TestSteerIsOff(FrappeTestCase):
	def test_steer_answers_not_running_while_off(self):
		# Break caught: switching steer back on while the gateway still runs it as an unrelayed
		# follow-up, which loses the answer.
		self.assertFalse(api.STEER_ENABLED)
		with patch.object(api, "_steer_message") as real:
			self.assertEqual(api.steer_message("x", "hi"), {"ok": False, "reason": "not_running"})
		real.assert_not_called()


class TestSteeredRowIsNotAPendingTurn(_SteerCase):
	def test_orphan_sweep_does_not_start_a_turn_for_a_steered_row(self):
		# Break caught: the orphan sweep (user row, no Turn, no later assistant row) re-dispatching
		# or erroring the steered message after the reply ends, since the reply sits past it.
		with self.gateway():
			out = api.steer_message(self.conv, "more")
		name = out["message"]["name"]
		frappe.db.set_value(MSG, self.reply.name, {"streaming": 0, "content": "done"})
		old = now_datetime() - timedelta(seconds=600)
		frappe.db.set_value(MSG, name, "creation", old, update_modified=False)
		with (
			patch("frappe.utils.background_jobs.get_job_status", return_value=None) as status,
			patch("frappe.utils.background_jobs.get_workers", return_value=[]),
			patch.object(api, "_dispatch_turn") as dispatch,
		):
			errored = stale_scan._sweep_orphan_turns(now_datetime())
		status.assert_not_called()
		dispatch.assert_not_called()
		self.assertEqual(errored, 0)
		self.assertEqual(frappe.db.count(TURN, {"conversation": self.conv}), 0)
		self.assertEqual(self.count(role="assistant"), 1)
