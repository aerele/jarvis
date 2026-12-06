"""BASE-7 / BASE-8 on the three confirm paths outside ``pending_actions._execute``: the draft card
Save (``draft_save``), the LEGACY token Confirm (``actions_api``) and Edit & create on the
Approval Board (``approvals_api``). A card of a user agent never runs while the site has paused
every agent (refused with nothing claimed or consumed, so the same card works afterwards), and
every audit row of the confirm names the agent.

These suites commit (their base classes do and clean up). So the site's pause switch is never
written here: ``_execute._agents_paused`` is patched, and the conversation's agent is a stand-in
(``_execute.conversation_agent``). ``agent_audit.agent_scope`` is a spy that records the agent
and stamps nothing, so no audit row names an agent row that does not exist."""

from __future__ import annotations

import contextlib
from unittest.mock import patch

import frappe

from jarvis import agent_audit
from jarvis.chat import actions_api, pending_confirm
from jarvis.chat.pending_actions import _execute
from jarvis.tests._pending_action_helpers import OWNER, as_user, fake_dispatch
from jarvis.tests.test_draft_card_edit import MARK, _DraftCase
from jarvis.tests.test_filebox_held import PARTY
from jarvis.tests.test_held_edit_create import _EditBase, _missing
from jarvis.tests.test_pending_confirm import _Base as _ConfirmBase

AGENT = "stand-in-agent"
PAUSED = _execute._PAUSED[1]


class _AgentCard:
	"""Mixin: ``agent_of(conv)`` makes ``conv`` a user agent's chat; ``paused()`` pauses."""

	def agent_of(self, conv):
		real = _execute.conversation_agent
		fake = lambda c: AGENT if c == conv else real(c)  # noqa: E731
		self._patch(patch.object(_execute, "conversation_agent", side_effect=fake))

	def paused(self, on: bool = True):
		return patch.object(_execute, "_agents_paused", return_value=on)

	def scopes(self) -> list:
		seen: list = []

		def spy(agent):
			seen.append(agent)
			return contextlib.nullcontext()

		self._patch(patch.object(agent_audit, "agent_scope", side_effect=spy))
		return seen

	def _patch(self, patcher):
		patcher.start()
		self.addCleanup(patcher.stop)


class TestDraftSavePaused(_AgentCard, _DraftCase):
	def test_a_user_agents_draft_waits_while_paused_and_then_saves_stamped(self):
		conv, token = self.todo_draft()
		self.agent_of(conv)
		seen = self.scopes()
		before = self.sealed(token)
		with self.paused():
			out = self.save(token, conv, {"description": f"{MARK} paused"})
		self.assertFalse(out["ok"], out)
		self.assertNotIn("closed", out, "the form stays open with the edits")
		self.assertEqual(out["error"]["message"], PAUSED)
		self.assert_untouched(token, before)
		self.assertEqual(self.todos("paused"), [])
		self.assertEqual(seen, [])
		with self.paused(False):
			done = self.save(token, conv, {"description": f"{MARK} after"})
		self.assertTrue(done["ok"], done)
		self.assertEqual(len(self.todos("after")), 1)
		self.assertEqual(seen, [AGENT])

	def test_the_main_chats_draft_is_never_paused(self):
		conv, token = self.todo_draft()
		seen = self.scopes()
		with self.paused():
			done = self.save(token, conv, {"description": f"{MARK} main"})
		self.assertTrue(done["ok"], done)
		self.assertEqual(seen, [None])


class TestLegacyConfirmPaused(_AgentCard, _ConfirmBase):
	def legacy_token(self, conv):
		self.flag(0)
		token = self.mint(conv)
		frappe.conf[pending_confirm.FLAG] = 1  # undone by the flag patch at cleanup
		self.assertFalse(frappe.db.exists("Jarvis Pending Action", token), "a legacy token")
		return token

	def test_a_user_agents_legacy_card_is_not_consumed_while_paused(self):
		conv = self.make_conv()
		token = self.legacy_token(conv)
		self.agent_of(conv)
		seen = self.scopes()
		with self.paused(), fake_dispatch() as calls, as_user(OWNER):
			refused = actions_api.confirm_tool(token, conversation=conv)
		self.assertFalse(refused["ok"], refused)
		self.assertEqual((refused["reason_code"], refused["error"]["message"]), ("busy", PAUSED))
		self.assertEqual(calls, [])
		self.assertTrue(pending_confirm.peek(token), "the token was not consumed")
		with self.paused(False), fake_dispatch() as calls, as_user(OWNER):
			done = actions_api.confirm_tool(token, conversation=conv)
		self.assertTrue(done["ok"], done)
		self.assertEqual(len(calls), 1)
		self.assertEqual(seen, [AGENT])

	def test_approve_and_run_refuses_before_its_consume_too(self):
		conv = self.make_conv()
		token = self.legacy_token(conv)
		self.agent_of(conv)
		ok_record = patch.object(actions_api, "_approve_run_refusal", return_value=None)
		with ok_record, self.paused(), fake_dispatch() as calls, as_user(OWNER):
			refused = actions_api.approve_and_run(token, conversation=conv)
		self.assertEqual((refused["reason_code"], refused["error"]["message"]), ("busy", PAUSED))
		self.assertEqual(calls, [])
		self.assertTrue(pending_confirm.peek(token))

	def test_a_main_chat_legacy_card_runs_while_paused(self):
		conv = self.make_conv()
		token = self.legacy_token(conv)
		with self.paused(), fake_dispatch() as calls, as_user(OWNER):
			done = actions_api.confirm_tool(token, conversation=conv)
		self.assertTrue(done["ok"], done)
		self.assertEqual(len(calls), 1)


class TestEditAndCreatePaused(_AgentCard, _EditBase):
	def test_a_held_card_of_a_user_agent_is_not_claimed_while_paused(self):
		name = self.park_args(_missing())
		conv = frappe.db.get_value("Jarvis Pending Action", name, "conversation")
		self.agent_of(conv)
		with self.paused():
			res = self.edit(name, {"supplier_type": "Company"})
		self.assertFalse(res["ok"], res)
		self.assertEqual(res["reason_code"], "busy")
		self.assertEqual(self.row(name).status, "Pending")
		self.assertFalse(frappe.db.exists("Supplier", {"supplier_name": PARTY}))

	def test_a_held_card_of_the_file_box_is_never_paused(self):
		name = self.park_args(_missing())
		seen = self.scopes()
		with self.paused():
			res = self.edit(name, {"supplier_type": "Company"})
		self.assertTrue(res["ok"], res)
		self.assertEqual(seen, [None])
