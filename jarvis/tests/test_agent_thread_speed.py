"""Speed lane (2026-11-30): what an agent thread's turn costs after the answer.

A chat bound to a user agent owes no auto-title and no reply suggestions (each was a
model run on the tenant after every answer), and the finalize usage poll reads one
session row instead of the tenant's whole session list.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis.chat import prepare, pump, session_model_memo, settlement, turn_handler, usage
from jarvis.chat import suggest_replies as sr
from jarvis.chat.agent_client import AgentSession
from jarvis.tests._gateway_fixtures import install_synthetic_runtime_profile
from jarvis.tests.test_pump_pipeline import CONV, MSG, _FakeSess, _PipelineCase

AGENT = "agent-u-speedtest"


def setUpModule():
	install_synthetic_runtime_profile()


class TestAgentThreadEffects(_PipelineCase):
	def _settle_final(self, conv: str, rid: str) -> None:
		epoch = self._acquire_fresh("speed")
		seed = self._mk_msg(conv)
		amsg = self._mk_msg(conv, role="assistant", content="partial", streaming=1)
		self._mk_turn(
			conv,
			rid,
			seed,
			"terminal_observed",
			version=6,
			pump_epoch=epoch,
			reserved=1,
			assistant_message=amsg,
			terminal_kind="relay:final",
			terminal_payload=json.dumps({"text": "OK."}),
			terminal_observed_at=frappe.utils.now(),
			dispatching_at=frappe.utils.now(),
		)
		deps = pump.PumpDeps()
		deps.enqueue_finalize = MagicMock()
		settlement.invoke_settlement(
			rid,
			relay_target_id=self._target,
			epoch=epoch,
			version=7,
			terminal_kind="relay:final",
			terminal_payload={"text": "OK."},
			assistant_message=None,
			owner=self._orig_user,
			conversation=conv,
			deps=deps,
		)
		self.assertEqual(frappe.db.get_value(MSG, amsg, "content"), "OK.")

	def test_an_agent_thread_owes_no_title_and_no_reply_suggestions(self):
		conv = self._mk_conv()
		frappe.db.set_value(CONV, conv, "user_agent", AGENT, update_modified=False)
		frappe.db.commit()
		self._settle_final(conv, "pmp_speed_agent")
		owed = set(self._effects("pmp_speed_agent"))
		self.assertEqual(owed, set(settlement.AGENT_FINAL_EFFECTS))
		self.assertNotIn("auto_title", owed)
		self.assertNotIn("suggest_replies", owed)
		# Everything else a normal reply owes is still owed (usage, cards, telemetry...).
		self.assertEqual(owed | {"auto_title", "suggest_replies"}, set(settlement.FINAL_EFFECTS))

	def test_a_normal_chat_still_owes_both(self):
		conv = self._mk_conv()
		self._settle_final(conv, "pmp_speed_root")
		owed = set(self._effects("pmp_speed_root"))
		self.assertEqual(owed, set(settlement.FINAL_EFFECTS))
		self.assertIn("auto_title", owed)
		self.assertIn("suggest_replies", owed)


class TestIsAgentThread(FrappeTestCase):
	def test_reads_the_bound_agent(self):
		with patch.object(frappe.db, "get_value", return_value=AGENT) as get_value:
			self.assertTrue(settlement.is_agent_thread("C1"))
		get_value.assert_called_once_with(CONV, "C1", "user_agent")
		for value in ("", None):
			with patch.object(frappe.db, "get_value", return_value=value):
				self.assertFalse(settlement.is_agent_thread("C1"))
		self.assertFalse(settlement.is_agent_thread(None))

	def test_the_owed_set_per_kind_of_chat(self):
		with patch.object(settlement, "is_agent_thread", return_value=True):
			self.assertEqual(settlement.final_effects_for("C1", False), settlement.AGENT_FINAL_EFFECTS)
			# A shared chat is never an agent thread; its own set wins.
			self.assertEqual(settlement.final_effects_for("C1", True), settlement.SHARED_FINAL_EFFECTS)
		with patch.object(settlement, "is_agent_thread", return_value=False):
			self.assertEqual(settlement.final_effects_for("C1", False), settlement.FINAL_EFFECTS)


class TestSuggestRepliesSkipAgentThread(FrappeTestCase):
	def test_an_agent_thread_gets_no_model_call(self):
		# A ledger written before the rule (or any other caller) still makes no model call.
		with (
			patch.object(sr, "enabled", return_value=True),
			patch.object(sr, "user_enabled", return_value=True),
			patch("jarvis.chat.collaboration.is_collaborative", return_value=False),
			patch.object(settlement, "is_agent_thread", return_value=True),
			patch.object(sr, "_visible_rows") as rows,
		):
			self.assertEqual(sr.skip_reason("C1", "R1", "u@example.com"), "agent_thread")
		rows.assert_not_called()


class _RowSess:
	def __init__(self, row=None, describe_error=None):
		self.row = row
		self.describe_error = describe_error
		self.calls = []

	def describe_session(self, key, *, timeout_s=5):
		self.calls.append("describe")
		if self.describe_error is not None:
			raise self.describe_error
		return self.row

	def list_sessions(self):
		self.calls.append("list")
		return [{"key": "agent:k", "totalTokensFresh": True, "inputTokens": 1, "contextTokens": 9}]


class TestUsagePollReadsOneRow(FrappeTestCase):
	FRESH = {
		"key": "agent:k",
		"totalTokensFresh": True,
		"inputTokens": 7,
		"outputTokens": 2,
		"contextTokens": 9,
	}

	def test_reads_the_session_with_describe_not_the_whole_list(self):
		sess = _RowSess(row=dict(self.FRESH))
		self.assertEqual(usage.fetch_fresh_session_row(sess, "agent:k"), self.FRESH)
		self.assertEqual(sess.calls, ["describe"])

	def test_falls_back_to_the_list_when_describe_fails_or_has_no_row(self):
		for sess in (_RowSess(describe_error=RuntimeError("unknown method")), _RowSess(row=None)):
			with self.subTest(sess=sess):
				row = usage.fetch_fresh_session_row(sess, "agent:k")
				self.assertEqual(row["inputTokens"], 1)
				self.assertEqual(sess.calls, ["describe", "list"])

	def test_a_write_conflict_is_not_swallowed(self):
		sess = _RowSess(describe_error=frappe.QueryDeadlockError("1020 record has changed"))
		with self.assertRaises(Exception) as caught:
			usage.fetch_fresh_session_row(sess, "agent:k")
		self.assertIs(caught.exception, sess.describe_error)


class TestModelPatchSkippedWhenAlreadySet(_PipelineCase):
	"""F4: an agent thread asks for the same model on every turn; prepare patches it once."""

	def setUp(self):
		super().setUp()
		self.conv = self._mk_conv()
		self.key = f"agent:main:dashboard:speed-{frappe.generate_hash(length=6)}"
		frappe.db.set_value(CONV, self.conv, "session_key", self.key, update_modified=False)
		frappe.db.commit()
		self.addCleanup(session_model_memo.forget, self.key)

	def _turn(self, ref="anthropic/claude-sonnet-5", describe=None):
		seed = self._mk_msg(self.conv, content="Say OK.")
		rid = "pmp_memo_" + frappe.generate_hash(length=6)
		self._mk_turn(self.conv, rid, seed, "queued", version=1, reserved=1)
		fake = _FakeSess()
		if describe is not None:
			fake.describe_result = describe
		with (
			self._gateway(fake),
			self._pump_on(),
			patch.object(turn_handler, "_session_model_patch", return_value=(True, ref)),
		):
			res = prepare.run_prepare(rid, self._target)
		self.assertTrue(res.get("ready"), res)
		# The turn is done as far as this test cares; free the conversation for the next.
		frappe.db.set_value("Jarvis Chat Turn", rid, "state", "done", update_modified=False)
		frappe.db.commit()
		return [c[0] for c in fake.calls], fake

	def test_the_same_model_is_patched_once_then_skipped(self):
		self.assertEqual(self._turn()[0], ["describe", "patch"])
		self.assertEqual(self._turn()[0], ["describe"], "same healthy session, same model: no patch")
		self.assertEqual(self._turn()[0], ["describe"])

	def test_a_changed_model_takes_effect_on_the_next_turn(self):
		self._turn("anthropic/claude-sonnet-5")
		names, fake = self._turn("anthropic/claude-haiku-4-5")
		self.assertEqual(names, ["describe", "patch"])
		self.assertEqual(fake.model_patches, [(self.key, "anthropic/claude-haiku-4-5")])
		# A reset to the agent's default (None) is its own instruction, never a skip.
		names, fake = self._turn(None)
		self.assertEqual(fake.model_patches, [(self.key, None)])
		self.assertEqual(self._turn(None)[0], ["describe"])

	def test_a_restored_session_is_patched_again(self):
		self._turn()
		row = {"sessionId": "sid-9", "archived": True, "archivedAt": 1700000000000}
		self.assertEqual(self._turn(describe=row)[0], ["describe", "restore", "patch"])

	def test_another_writer_of_the_model_drops_the_memo(self):
		self._turn()
		self.assertTrue(session_model_memo.already_applied(self.key, "anthropic/claude-sonnet-5"))
		sess = AgentSession.__new__(AgentSession)
		with patch.object(AgentSession, "_request", return_value={"payload": {"entry": {}}}):
			sess.clear_session_model(self.key)
		self.assertFalse(session_model_memo.already_applied(self.key, "anthropic/claude-sonnet-5"))
		self.assertEqual(self._turn()[0], ["describe", "patch"])

	def test_a_failed_patch_is_not_remembered(self):
		fake_calls = []

		def boom(sess, key, conv, ref):
			fake_calls.append(ref)
			raise RuntimeError("gateway said no")

		with patch.object(turn_handler, "set_session_model_refreshing", side_effect=boom):
			self._turn()
		self.assertEqual(fake_calls, ["anthropic/claude-sonnet-5"])
		self.assertFalse(session_model_memo.already_applied(self.key, "anthropic/claude-sonnet-5"))
		self.assertEqual(self._turn()[0], ["describe", "patch"])
