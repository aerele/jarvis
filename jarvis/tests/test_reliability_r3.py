"""R3: sessions.create and sessions.patch got the 10 s connect time-out. Each now has its own
budget (agent_client.SESSION_CREATE_TIMEOUT_SECONDS 45, SESSION_PATCH_TIMEOUT_SECONDS 60)."""

from __future__ import annotations

from unittest.mock import MagicMock

from frappe.tests.utils import FrappeTestCase

from jarvis.chat.agent_client import (
	CONNECT_TIMEOUT_SECONDS,
	SESSION_CREATE_TIMEOUT_SECONDS,
	SESSION_PATCH_TIMEOUT_SECONDS,
)
from jarvis.exceptions import AgentUnreachableError
from jarvis.tests.test_chat_agent_client import _build_session


class TestSessionRpcTimeouts(FrappeTestCase):
	"""R3: sessions.create and sessions.patch get their own longer budget, not the 10 s connect time-out."""

	def _timeouts(self, sess) -> dict:
		return {c.args[0]: c.kwargs["timeout_s"] for c in sess._request.call_args_list}

	def test_create_session_gets_its_own_budget(self):
		sess, _ws = _build_session()
		sess._request = MagicMock(return_value={"payload": {"key": "k1"}})
		self.assertEqual(sess.create_session(), "k1")
		self.assertEqual(self._timeouts(sess)["sessions.create"], SESSION_CREATE_TIMEOUT_SECONDS)
		self.assertGreater(SESSION_CREATE_TIMEOUT_SECONDS, CONNECT_TIMEOUT_SECONDS)

	def test_set_session_model_gets_the_patch_budget(self):
		sess, _ws = _build_session()
		sess._request = MagicMock(return_value={"payload": {}})
		sess.set_session_model("agent:main:x", "provider/model")
		self.assertEqual(self._timeouts(sess)["sessions.patch"], SESSION_PATCH_TIMEOUT_SECONDS)
		self.assertGreater(SESSION_PATCH_TIMEOUT_SECONDS, CONNECT_TIMEOUT_SECONDS)

	def test_clear_session_model_gets_the_patch_budget(self):
		sess, _ws = _build_session()
		sess._request = MagicMock(return_value={"payload": {}})
		sess.clear_session_model("agent:main:x")
		self.assertEqual(self._timeouts(sess)["sessions.patch"], SESSION_PATCH_TIMEOUT_SECONDS)
		self.assertGreater(SESSION_PATCH_TIMEOUT_SECONDS, CONNECT_TIMEOUT_SECONDS)

	def test_a_create_that_timed_out_but_finished_is_reused(self):
		sess, _ws = _build_session()
		label = "jarvis-chat-a@example.com-1700000000000"

		def request(method, params, *, timeout_s, **kw):
			if method == "sessions.create":
				raise AgentUnreachableError("sessions.create timed out", code="ack-timeout")
			self.assertEqual(method, "sessions.list")
			return {
				"payload": {
					"sessions": [
						{"key": "agent:main:other", "label": "someone-else"},
						{"key": "agent:main:dashboard:made", "label": label},
					]
				}
			}

		sess._request = MagicMock(side_effect=request)
		self.assertEqual(sess.create_session(label=label), "agent:main:dashboard:made")
		methods = [c.args[0] for c in sess._request.call_args_list]
		self.assertEqual(methods.count("sessions.create"), 1, "no second create: that would duplicate")

	def test_a_create_that_timed_out_and_is_not_found_raises(self):
		sess, _ws = _build_session()

		def request(method, params, *, timeout_s, **kw):
			if method == "sessions.create":
				raise AgentUnreachableError("sessions.create timed out", code="ack-timeout")
			return {"payload": {"sessions": []}}

		sess._request = MagicMock(side_effect=request)
		with self.assertRaises(AgentUnreachableError):
			sess.create_session(label="jarvis-chat-a@example.com-1")

	def test_the_shared_default_label_is_never_matched(self):
		sess, _ws = _build_session()

		def request(method, params, *, timeout_s, **kw):
			if method == "sessions.create":
				raise AgentUnreachableError("sessions.create timed out", code="ack-timeout")
			return {"payload": {"sessions": [{"key": "agent:main:old", "label": "jarvis-chat"}]}}

		sess._request = MagicMock(side_effect=request)
		with self.assertRaises(AgentUnreachableError):
			sess.create_session()

	def test_two_sessions_with_the_label_are_not_guessed(self):
		sess, _ws = _build_session()
		label = "jarvis-chat-a@example.com-2"

		def request(method, params, *, timeout_s, **kw):
			if method == "sessions.create":
				raise AgentUnreachableError("sessions.create timed out", code="ack-timeout")
			return {"payload": {"sessions": [{"key": "k1", "label": label}, {"key": "k2", "label": label}]}}

		sess._request = MagicMock(side_effect=request)
		with self.assertRaises(AgentUnreachableError):
			sess.create_session(label=label)
