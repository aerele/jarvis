"""An app's per-call approval request (Gmail sends) is answered "allow once" only
for a call a person confirmed on its card (``jarvis.connectors.approval``), and
refused for any other call (``broker``)."""

from __future__ import annotations

import copy
import unittest
from unittest import mock

from frappe.tests.utils import FrappeTestCase

from jarvis import api
from jarvis.connectors import approval, broker, mcp_client, outcome


def _approval_request(choices=("ALLOW_ONCE", "ALLOW_AUDIENCE_ALWAYS", "ALLOW_TOOL_ALWAYS", "DENY_ONCE")):
	return {
		"method": "elicitation/create",
		"params": {
			"mode": "form",
			"message": "Send this email?",
			"requestedSchema": {
				"type": "object",
				"properties": {"approval_choice": {"type": "string", "enum": list(choices)}},
			},
		},
	}


class TestAllowOnceResponses(unittest.TestCase):
	def test_a_plain_approval_is_answered_allow_once_never_always(self):
		self.assertEqual(
			approval.allow_once_responses({"approval_choice": _approval_request()}),
			{"approval_choice": {"action": "accept", "content": {"approval_choice": "ALLOW_ONCE"}}},
		)

	def test_anything_only_the_person_can_answer_is_not_answered(self):
		free_text = _approval_request()
		free_text["params"]["requestedSchema"]["properties"] = {"reason": {"type": "string"}}
		two_fields = _approval_request()
		two_fields["params"]["requestedSchema"]["properties"]["note"] = {"type": "string"}
		url_mode = _approval_request()
		url_mode["params"]["mode"] = "url"
		sampling = {**_approval_request(), "method": "sampling/createMessage"}
		for requests in (
			{},
			None,
			{"approval_choice": _approval_request(choices=("ALLOW_TOOL_ALWAYS", "DENY_ONCE"))},
			{"approval_choice": free_text},
			{"approval_choice": two_fields},
			{"approval_choice": url_mode},
			{"approval_choice": sampling},
			# One answerable request does not carry an unanswerable one with it.
			{"approval_choice": _approval_request(), "other": free_text},
		):
			with self.subTest(requests=requests):
				self.assertIsNone(approval.allow_once_responses(copy.deepcopy(requests)))

	def test_the_confirmed_mark_holds_only_inside_its_block(self):
		self.assertFalse(approval.is_person_confirmed())
		with approval.person_confirmed():
			self.assertTrue(approval.is_person_confirmed())
		self.assertFalse(approval.is_person_confirmed())


def _raise_confirmation():
	raise broker._confirmation_required()


class _Row(dict):
	def __getattr__(self, key):
		try:
			return self[key]
		except KeyError as exc:
			raise AttributeError(key) from exc


def _row():
	action = {"action": "send_message", "allowed": 1, "read_only": 0, "destructive": 0}
	return _Row(
		name="gmail-1",
		enabled=1,
		base_url="https://gmailmcp.googleapis.com/mcp/v1",
		mcp_protocol_version="2026-07-28",
		allowed_actions=[action],
		tools_cache=None,
	)


class TestBrokerAnswersOnlyConfirmedCalls(unittest.TestCase):
	def _do_call(self):
		with mock.patch.object(broker.mcp_client, "run_tool", return_value={}) as run_tool:
			broker._do_call(_row(), "send_message", {}, "", broker._NullBreaker())
		return run_tool.call_args.kwargs["input_responder"]

	def test_only_a_confirmed_call_carries_the_allow_once_answer(self):
		self.assertIsNone(self._do_call())
		with approval.person_confirmed():
			self.assertIs(self._do_call(), approval.allow_once_responses)

	def _call(self, *, execute):
		with (
			mock.patch.object(broker, "_resolve_row", return_value=_row()),
			mock.patch.object(broker, "_execute", **execute),
			mock.patch.object(broker, "_log") as log,
			mock.patch.object(broker.refresh, "after_call"),
		):
			return broker.call("gmail", "send_message", {}), log

	def test_an_unapproved_call_is_a_clear_not_sent_refusal(self):
		# Both the multi-round ask (no answer given) and Google's in-band refusal to a
		# client that cannot ask: a refusal the agent can explain, logged as Denied,
		# and a card reads "nothing was sent" rather than "could not be verified".
		asked = mcp_client.McpError("asks", kind=mcp_client.ERR_INPUT_REQUIRED)
		in_band = {
			"isError": True,
			"content": [{"type": "text", "text": '{"errorType": "CONFIRMATION_REQUIRED"}'}],
		}
		for execute in (
			{"side_effect": broker._BrokerError(broker.CONFIRMATION_REQUIRED_CODE, "x")},
			{"return_value": in_band},
		):
			with self.subTest(execute=execute):
				out, log = self._call(execute=execute)
				self.assertFalse(out["ok"])
				self.assertEqual(out["error"]["code"], "confirmation_required")
				self.assertEqual(broker._status_for(log.call_args.args[2]), "Denied")
				self.assertEqual(outcome.connector_reason({"ok": True, "data": out}), outcome.NOT_SENT)

		with mock.patch.object(broker.mcp_client, "run_tool", side_effect=asked):
			breaker = mock.MagicMock()
			with self.assertRaises(broker._BrokerError) as cm:
				broker._do_call(_row(), "send_message", {}, "", breaker)
		self.assertEqual(cm.exception.code, "confirmation_required")
		breaker.record_failure.assert_not_called()  # a policy answer, not endpoint health


class TestAnUnconfirmedCallParksACardWhenMadeAgain(FrappeTestCase):
	"""A read runs without a card. When the app wants approval for it, the same call
	made again parks a card (whose Confirm is the approval) instead of failing again."""

	def _call(self, args):
		with (
			mock.patch.object(broker, "_resolve_row", return_value=_row()),
			# Built at call time: the message depends on whether a person confirmed.
			mock.patch.object(broker, "_execute", side_effect=lambda *a, **k: _raise_confirmation()),
			mock.patch.object(broker, "_log"),
			mock.patch.object(broker.refresh, "after_call"),
		):
			return broker.call("gmail", "send_message", args)

	def test_the_exact_call_is_remembered_and_the_gate_parks_it(self):
		args = {"q": "from:partner@example.com"}
		out = self._call(args)
		self.assertIn("same connector, action and args", out["error"]["message"])
		self.assertTrue(broker.approval_requested("gmail", "send_message", args))
		self.assertFalse(broker.approval_requested("gmail", "send_message", {"q": "other"}))
		read = _row()
		read["allowed_actions"] = [{"action": "send_message", "allowed": 1, "read_only": 1, "destructive": 0}]
		with mock.patch.object(broker, "resolve_for_status", return_value=read):
			call = {"connector": "gmail", "action": "send_message"}
			self.assertFalse(api._connector_call_is_safe_read({**call, "args": args}))
			self.assertTrue(api._connector_call_is_safe_read({**call, "args": {"q": "other"}}))

	def test_a_confirmed_call_is_not_remembered_and_says_why_it_did_not_run(self):
		args = {"q": "confirmed"}
		with approval.person_confirmed():
			out = self._call(args)
		self.assertIn("cannot give on the user's behalf", out["error"]["message"])
		self.assertFalse(broker.approval_requested("gmail", "send_message", args))


class TestOnlyACardConfirmMarksTheCall(FrappeTestCase):
	def test_a_confirmed_card_is_marked_and_an_uncarded_run_is_not(self):
		seen = []

		def capture(tool, *args, **kwargs):
			seen.append((tool, approval.is_person_confirmed()))
			return {"ok": True, "data": {}}

		call = {"connector": "gmail", "action": "send_message", "args": {}}
		with mock.patch.object(api, "_dispatch_and_wrap", side_effect=capture):
			api.dispatch_confirmed("call_connector", call, allow_risky=True)
			api.dispatch_confirmed("call_connector", call, provenance="auto_mode", uncarded=True)
			api.dispatch_confirmed("run_method", {"method": "frappe.ping"}, allow_risky=True)
		self.assertEqual(seen, [("call_connector", True), ("call_connector", False), ("run_method", False)])
		self.assertFalse(approval.is_person_confirmed())
