"""Deleting a user agent takes its chat sessions with it, cancels the cards still
open in its threads, and the old delete endpoint takes the same path as the panel's."""

from __future__ import annotations

from unittest.mock import patch

import frappe

from jarvis.agents import api_agents
from jarvis.chat import pending_actions as pa
from jarvis.chat import user_agents, user_agents_api
from jarvis.tests._pending_action_helpers import CARD, DEFAULT_ARGS, DEFAULT_TOOL, PREVIEW
from jarvis.tests._user_agent_helpers import DOCTYPE, OWNER, UserAgentCase, _as

CONV = "Jarvis Conversation"
SESSION = "Jarvis Chat Session"
PA = "Jarvis Pending Action"
ROUTINE = "Jarvis Routine"
DEVICE = "dev-test"


class CleanupCase(UserAgentCase):
	def setUp(self):
		super().setUp()
		# archive_thread commits; the test transaction must survive it.
		self._start(patch.object(frappe.db, "commit"))
		self._start(patch.object(frappe.db, "rollback"))
		self.keys: list[str] = []
		# A run that was cut short may have left fixed-key rows behind.
		frappe.db.delete(SESSION, {"session_key": ["like", "agent:%jarvis-chat-%-1"]})
		self.addCleanup(self._wipe)

	def tearDown(self):
		frappe.set_user("Administrator")
		super().tearDown()

	def _wipe(self):
		frappe.db.delete(PA, {"owner_user": OWNER})
		frappe.db.delete(SESSION, {"session_key": ["in", self.keys or [""]]})
		frappe.db.delete(SESSION, {"user": OWNER, "session_key": ["like", "agent:agent-u-%"]})

	def session_row(self, key: str):
		self.keys.append(key)
		frappe.get_doc(
			{"doctype": SESSION, "session_key": key, "user": OWNER, "chat_device_id": DEVICE}
		).insert(ignore_permissions=True)

	def sessions_of(self, agent_id: str) -> list[str]:
		return frappe.get_all(
			SESSION, filters={"session_key": ["like", f"agent:{agent_id}:%"]}, pluck="session_key"
		)

	def telegram_key(self, agent_id: str) -> str:
		return f"agent:{agent_id}:telegram:direct:12345"

	def card(self, conv: str) -> str:
		return pa.park(
			kind="chat",
			owner_user=OWNER,
			exec_user=OWNER,
			tool=DEFAULT_TOOL,
			args=dict(DEFAULT_ARGS),
			conversation=conv,
			card=CARD,
			preview=PREVIEW,
			summary="Add a comment",
		)

	def thread_of(self, row) -> str:
		with _as(OWNER):
			return user_agents.open_conversation(row)


class TestDeleteCleanup(CleanupCase):
	def test_delete_removes_sessions_archives_threads_and_cancels_cards(self):
		row = self.make_agent()
		conv = self.thread_of(row)
		web_key = frappe.db.get_value(CONV, conv, "session_key")
		self.session_row(self.telegram_key(row.agent_id))
		card = self.card(conv)
		other = self.make_agent(agent_name="Other")
		other_conv = self.thread_of(other)
		self.session_row(self.telegram_key(other.agent_id))
		other_card = self.card(other_conv)

		with _as(OWNER):
			api_agents.delete_agent(row.name)

		self.assertEqual(self.sessions_of(row.agent_id), [], "sessions of the deleted agent remain")
		self.assertNotIn(web_key, frappe.get_all(SESSION, pluck="session_key"))
		self.assertEqual(frappe.db.get_value(CONV, conv, "status"), "Archived")
		self.assertEqual(frappe.db.get_value(PA, card, "status"), "Cancelled")
		# Another agent is untouched.
		self.assertEqual(len(self.sessions_of(other.agent_id)), 2)
		self.assertEqual(frappe.db.get_value(CONV, other_conv, "status"), "Active")
		self.assertEqual(frappe.db.get_value(PA, other_card, "status"), "Pending")

	def test_an_id_that_is_a_prefix_of_another_does_not_match_it(self):
		row = self.make_agent()
		sibling = row.agent_id + "ab"  # longer id that starts with this one
		self.session_row(f"agent:{sibling}:dashboard:jarvis-chat-x-1")
		self.session_row(f"agent:{row.agent_id}:dashboard:jarvis-chat-x-1")
		with _as(OWNER):
			api_agents.delete_agent(row.name)
		self.assertEqual(self.sessions_of(row.agent_id), [])
		self.assertEqual(len(self.sessions_of(sibling)), 1)

	def test_root_and_role_sessions_are_not_touched(self):
		row = self.make_agent()
		self.session_row("agent:main:dashboard:jarvis-chat-root-1")
		self.session_row("agent:agent-sales:dashboard:jarvis-chat-role-1")
		with _as(OWNER):
			api_agents.delete_agent(row.name)
		left = frappe.get_all(SESSION, filters={"session_key": ["like", "agent:%"]}, pluck="session_key")
		self.assertIn("agent:main:dashboard:jarvis-chat-root-1", left)
		self.assertIn("agent:agent-sales:dashboard:jarvis-chat-role-1", left)

	def test_a_clean_up_failure_does_not_block_the_delete_and_is_logged(self):
		row = self.make_agent()
		self.thread_of(row)
		with (
			patch("jarvis.chat.user_agents.archive_thread", side_effect=RuntimeError("boom")),
			patch("frappe.log_error") as log,
			_as(OWNER),
		):
			api_agents.delete_agent(row.name)
		self.assertFalse(frappe.db.exists(DOCTYPE, row.name))
		self.assertTrue(log.called)


class TestOldEndpoint(CleanupCase):
	def test_delete_user_agent_clears_routines_like_the_panel(self):
		row = self.make_agent()
		frappe.get_doc(
			{
				"doctype": ROUTINE,
				"agent": row.name,
				"routine_owner": OWNER,
				"title": "Mine",
			}
		).insert(ignore_permissions=True)
		with _as(OWNER):
			self.assertEqual(user_agents_api.delete_user_agent(row.name), {"ok": True, "name": row.name})
		self.assertFalse(frappe.db.exists(DOCTYPE, row.name))
		self.assertFalse(frappe.db.exists(ROUTINE, {"agent": row.name}))


class TestOrphanPatch(CleanupCase):
	def run_patch(self):
		from jarvis.patches import v2_34_delete_orphan_agent_sessions

		v2_34_delete_orphan_agent_sessions.execute()

	def test_it_removes_orphans_and_nothing_else(self):
		live = self.make_agent()
		live_conv = self.thread_of(live)
		gone = "agent-u-0123456789"  # no agent row has this id
		self.session_row(f"agent:{gone}:dashboard:jarvis-chat-x-1")
		self.session_row(self.telegram_key(gone))
		self.session_row("agent:main:dashboard:jarvis-chat-root-1")
		self.session_row("agent:agent-sales:dashboard:jarvis-chat-role-1")
		conv = frappe.get_doc({"doctype": CONV, "title": "old", "status": "Active"}).insert(
			ignore_permissions=True
		)
		frappe.db.set_value(CONV, conv.name, "user_agent", gone, update_modified=False)
		card = self.card(conv.name)

		self.run_patch()

		self.assertEqual(self.sessions_of(gone), [])
		self.assertEqual(frappe.db.get_value(CONV, conv.name, "status"), "Archived")
		self.assertEqual(frappe.db.get_value(PA, card, "status"), "Cancelled")
		keys = frappe.get_all(SESSION, pluck="session_key")
		self.assertIn("agent:main:dashboard:jarvis-chat-root-1", keys)
		self.assertIn("agent:agent-sales:dashboard:jarvis-chat-role-1", keys)
		self.assertEqual(len(self.sessions_of(live.agent_id)), 1)
		self.assertEqual(frappe.db.get_value(CONV, live_conv, "status"), "Active")

	def test_it_is_safe_to_run_twice_and_on_a_clean_site(self):
		self.run_patch()
		self.run_patch()
