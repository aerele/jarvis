"""One chat thread per agent per person (agents framework, amendments 12)."""

from __future__ import annotations

from unittest.mock import patch

import frappe

from jarvis.agents import api_agents, card
from jarvis.chat import api as chat_api
from jarvis.chat import sharing, user_agents, user_agents_api
from jarvis.tests._user_agent_helpers import DOCTYPE, OTHER, OWNER, UserAgentCase, _as

CONV = "Jarvis Conversation"
SESSION = "Jarvis Chat Session"
STAYS = "This is your chat with {0}. It stays with the agent. Delete the agent to remove it."


class ThreadCase(UserAgentCase):
	def setUp(self):
		super().setUp()
		# archive and rename commit; the test transaction must survive them.
		self._start(patch.object(frappe.db, "commit"))
		self.row = self.make_agent(agent_name="Overdue invoices")

	def tearDown(self):
		frappe.set_user("Administrator")
		super().tearDown()

	def share_with_other(self):
		with _as(OWNER):
			doc = frappe.get_doc(DOCTYPE, self.row.name)
			doc.visibility = "Shared"
			doc.set("access", [{"principal_type": "User", "principal": OTHER}])
			doc.save()

	def start(self, user=OWNER):
		with _as(user):
			return user_agents_api.start_user_agent_chat(self.row.name)

	def say(self, conversation):
		"""list_conversations hides a chat with no message yet."""
		frappe.get_doc(
			{
				"doctype": "Jarvis Chat Message",
				"conversation": conversation,
				"seq": 1,
				"role": "user",
				"content": "hi",
			}
		).insert(ignore_permissions=True)

	def listed(self, user=OWNER, **kwargs):
		with _as(user):
			return {r["name"] for r in chat_api.list_conversations(**kwargs)}

	def initiated(self, user=OWNER):
		"""A conversation made by a run, which is never the thread."""
		with _as(user):
			name = user_agents.open_conversation(self.row, agent_initiated=True)
		self.say(name)
		return name


class TestGetOrCreate(ThreadCase):
	def test_second_start_returns_the_same_thread(self):
		first = self.start()
		second = self.start()
		self.assertTrue(first["created"])
		self.assertFalse(second["created"])
		self.assertEqual(first["conversation"], second["conversation"])
		self.assertEqual(
			set(first),
			{"conversation", "agent_id", "agent_name", "agent", "created"},
		)
		self.assertEqual(first["agent"], self.row.name)
		self.assertEqual(first["agent_name"], "Overdue invoices")

	def test_a_shared_user_gets_their_own_thread(self):
		self.share_with_other()
		mine = self.start()
		theirs = self.start(OTHER)
		self.assertNotEqual(mine["conversation"], theirs["conversation"])
		conv = frappe.db.get_value(
			CONV, theirs["conversation"], ["owner", "session_key", "user_agent"], as_dict=True
		)
		self.assertEqual(conv.owner, OTHER)
		self.assertEqual(conv.user_agent, self.row.agent_id)
		self.assertEqual(frappe.db.get_value(SESSION, {"session_key": conv.session_key}, "user"), OTHER)
		self.assertEqual(self.start(OTHER)["conversation"], theirs["conversation"])

	def test_two_calls_around_the_lock_make_one_thread(self):
		with _as(OWNER):
			a = user_agents.get_or_open_thread(self.row)
			b = user_agents.get_or_open_thread(self.row)
		self.assertEqual(a, (a[0], True))
		self.assertEqual(b, (a[0], False))
		count = frappe.db.count(CONV, {"user_agent": self.row.agent_id, "owner": OWNER})
		self.assertEqual(count, 1)

	def test_the_thread_is_the_most_recent_of_older_extra_chats(self):
		with _as(OWNER):
			old = user_agents.open_conversation(self.row)
			new = user_agents.open_conversation(self.row)
		frappe.db.set_value(CONV, old, "last_active_at", "2026-01-01 00:00:00")
		frappe.db.set_value(CONV, new, "last_active_at", "2026-02-01 00:00:00")
		self.assertEqual(self.start()["conversation"], new)
		self.assertTrue(frappe.db.exists(CONV, old))

	def test_an_agent_initiated_chat_is_not_the_thread(self):
		run = self.initiated()
		out = self.start()
		self.assertNotEqual(out["conversation"], run)
		self.assertTrue(out["created"])

	def test_an_archived_thread_is_not_reused(self):
		first = self.start()
		frappe.db.set_value(CONV, first["conversation"], "status", "Archived")
		second = self.start()
		self.assertTrue(second["created"])
		self.assertNotEqual(first["conversation"], second["conversation"])


class TestListing(ThreadCase):
	def test_a_thread_is_left_out_of_the_root_list_unless_asked(self):
		thread = self.start()["conversation"]
		self.say(thread)
		self.assertNotIn(thread, self.listed())
		self.assertIn(thread, self.listed(include_agent_threads=1))

	def test_an_agent_initiated_chat_is_still_listed(self):
		run = self.initiated()
		self.assertIn(run, self.listed())

	def test_search_leaves_threads_out(self):
		thread = self.start()["conversation"]
		self.say(thread)
		with _as(OWNER):
			rows = chat_api.search_conversations()["rows"]
		self.assertNotIn(thread, {r["name"] for r in rows})

	def test_a_deleted_agent_takes_its_thread_out_of_the_root_list(self):
		thread = self.start()["conversation"]
		self.say(thread)
		with _as(OWNER):
			user_agents_api.delete_user_agent(self.row.name)
		self.assertEqual(frappe.db.get_value(CONV, thread, "status"), "Archived")
		self.assertNotIn(thread, self.listed())
		self.assertNotIn(thread, self.listed(include_agent_threads=1))

	def test_a_deleted_agent_leaves_a_run_chat_as_it_was(self):
		run = self.initiated()
		with _as(OWNER):
			user_agents_api.delete_user_agent(self.row.name)
		self.assertEqual(frappe.db.get_value(CONV, run, "status"), "Active")
		self.assertIn(run, self.listed())


class TestGetConversation(ThreadCase):
	def get(self, conversation, user=OWNER):
		with _as(user):
			return chat_api.get_conversation(conversation)["conversation"]

	def test_flags_for_the_owner(self):
		thread = self.start()["conversation"]
		out = self.get(thread)
		self.assertEqual(out["user_agent"], self.row.agent_id)
		self.assertEqual(out["user_agent_row"], self.row.name)
		self.assertEqual(out["user_agent_name"], "Overdue invoices")
		self.assertIs(out["agent_thread"], True)

	def test_a_run_chat_is_bound_but_not_the_thread(self):
		run = self.initiated()
		out = self.get(run)
		self.assertEqual(out["user_agent_row"], self.row.name)
		self.assertIs(out["agent_thread"], False)

	def test_a_normal_chat_has_empty_keys(self):
		with _as(OWNER):
			conversation = chat_api.create_conversation()
		out = self.get(conversation)
		self.assertEqual(out["user_agent"], "")
		self.assertEqual(out["user_agent_row"], "")
		self.assertEqual(out["user_agent_name"], "")
		self.assertIs(out["agent_thread"], False)

	def test_a_shared_user_sees_the_name_and_row(self):
		self.share_with_other()
		thread = self.start(OTHER)["conversation"]
		out = self.get(thread, OTHER)
		self.assertEqual(out["user_agent_name"], "Overdue invoices")
		self.assertEqual(out["user_agent_row"], self.row.name)
		self.assertIs(out["agent_thread"], True)

	def test_a_user_who_lost_access_gets_no_row_and_no_name(self):
		self.share_with_other()
		thread = self.start(OTHER)["conversation"]
		with _as(OWNER):
			doc = frappe.get_doc(DOCTYPE, self.row.name)
			doc.visibility = "Private"
			doc.save()
		out = self.get(thread, OTHER)
		self.assertEqual(out["user_agent_row"], "")
		self.assertEqual(out["user_agent_name"], "")
		self.assertEqual(out["user_agent"], self.row.agent_id)

	def test_a_deleted_agent_gives_an_empty_row(self):
		thread = self.start()["conversation"]
		with _as(OWNER):
			user_agents_api.delete_user_agent(self.row.name)
		out = self.get(thread)
		self.assertEqual(out["user_agent_row"], "")
		self.assertEqual(out["user_agent_name"], "")
		self.assertIs(out["agent_thread"], False)


class TestProtection(ThreadCase):
	def test_archive_rename_and_share_are_refused_for_a_thread(self):
		thread = self.start()["conversation"]
		self.say(thread)
		sentence = STAYS.format("Overdue invoices")
		with _as(OWNER):
			for call in (
				lambda: chat_api.archive_conversation(thread),
				lambda: chat_api.rename_conversation(thread, "Other"),
			):
				with self.assertRaises(frappe.ValidationError) as raised:
					call()
				self.assertEqual(str(raised.exception), sentence)
			# Sharing was already refused for every agent chat (sharing._set_shares).
			with self.assertRaises(frappe.PermissionError):
				sharing._set_shares(thread, {OTHER})
		self.assertEqual(frappe.db.get_value(CONV, thread, "status"), "Active")

	def test_star_is_allowed(self):
		thread = self.start()["conversation"]
		with _as(OWNER):
			self.assertTrue(chat_api.set_star(thread, 1)["ok"])

	def test_a_run_chat_can_still_be_archived_and_renamed(self):
		run = self.initiated()
		with _as(OWNER):
			self.assertTrue(chat_api.rename_conversation(run, "Mine")["ok"])
			self.assertTrue(chat_api.archive_conversation(run)["ok"])


class TestReset(ThreadCase):
	def test_reset_archives_the_old_thread_and_starts_a_new_one(self):
		first = self.start()
		with _as(OWNER):
			out = user_agents_api.reset_user_agent_chat(self.row.name)
		self.assertTrue(out["created"])
		self.assertNotEqual(out["conversation"], first["conversation"])
		self.assertEqual(frappe.db.get_value(CONV, first["conversation"], "status"), "Archived")
		self.assertEqual(self.start()["conversation"], out["conversation"])
		self.assertEqual(set(out), {"conversation", "agent_id", "agent_name", "agent", "created"})

	def test_reset_without_a_thread_just_creates_one(self):
		with _as(OWNER):
			out = user_agents_api.reset_user_agent_chat(self.row.name)
		self.assertTrue(out["created"])

	def test_reset_keeps_the_gates(self):
		frappe.db.set_value(DOCTYPE, self.row.name, "enabled", 0)
		with _as(OWNER), self.assertRaises(user_agents.UserAgentUnavailableError):
			user_agents_api.reset_user_agent_chat(self.row.name)
		with _as(OTHER), self.assertRaises(frappe.PermissionError):
			user_agents_api.reset_user_agent_chat(self.row.name)


class TestUnreadFields(ThreadCase):
	"""AgentDTO ``thread`` and ``last_reply_at`` (Amendments 14): what the strip needs to mark
	an unread reply. The server keeps no seen marker for an own thread, so the page does."""

	def reply(self, conversation, seq, **values):
		return (
			frappe.get_doc(
				{
					"doctype": "Jarvis Chat Message",
					"conversation": conversation,
					"seq": seq,
					"role": "assistant",
					"content": "done",
					**values,
				}
			)
			.insert(ignore_permissions=True)
			.name
		)

	def dto(self, user=OWNER):
		with _as(user):
			rows = api_agents.list_agents()["data"]
		return next(r for r in rows if r["name"] == self.row.name)

	def test_an_agent_without_a_thread_has_none(self):
		out = self.dto()
		self.assertEqual(out["thread"], "")
		self.assertIsNone(out["last_reply_at"])

	def test_a_thread_with_no_reply_has_no_reply_time(self):
		thread = self.start()["conversation"]
		self.say(thread)
		out = self.dto()
		self.assertEqual(out["thread"], thread)
		self.assertIsNone(out["last_reply_at"])

	def test_the_reply_time_is_the_latest_finished_assistant_message(self):
		thread = self.start()["conversation"]
		self.say(thread)
		first = self.reply(thread, 2)
		second = self.reply(thread, 3)
		frappe.db.set_value(
			"Jarvis Chat Message", first, "modified", "2026-11-01 10:00:00", update_modified=False
		)
		frappe.db.set_value(
			"Jarvis Chat Message", second, "modified", "2026-11-02 10:00:00", update_modified=False
		)
		self.assertEqual(str(self.dto()["last_reply_at"]), "2026-11-02 10:00:00")

	def test_a_streaming_or_hidden_reply_does_not_count(self):
		thread = self.start()["conversation"]
		self.say(thread)
		self.reply(thread, 2, streaming=1)
		self.reply(thread, 3, hidden=1)
		self.assertIsNone(self.dto()["last_reply_at"])

	def test_a_run_chat_is_not_the_thread(self):
		run = self.initiated()
		self.reply(run, 2)
		out = self.dto()
		self.assertNotEqual(out["thread"], run)
		self.assertIsNone(out["last_reply_at"])

	def test_each_person_sees_only_their_own_thread(self):
		self.share_with_other()
		mine = self.start()["conversation"]
		self.say(mine)
		self.reply(mine, 2)
		self.assertIsNone(self.dto(OTHER)["last_reply_at"])
		self.assertEqual(self.dto(OTHER)["thread"], "")
		self.assertIsNotNone(self.dto(OWNER)["last_reply_at"])

	def test_many_agents_cost_one_query(self):
		self.make_agent(agent_name="Second")
		self.make_agent(agent_name="Third")
		rows = frappe.get_all(DOCTYPE, filters={"owner": OWNER}, pluck="agent_id")
		with patch.object(frappe.db, "sql", wraps=frappe.db.sql) as sql:
			card._threads(rows, OWNER)
		self.assertEqual(sql.call_count, 1)
