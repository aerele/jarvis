"""User agents v1: the DocType rules, the endpoints, the chat binding and the sync."""

from __future__ import annotations

import json
from unittest.mock import patch

import frappe

from jarvis.chat import user_agent_sync, user_agents, user_agents_api
from jarvis.exceptions import (
	AdminContractError,
	AdminRateLimitedError,
	AdminUnreachableError,
	AdminValidationError,
)
from jarvis.tests._user_agent_helpers import DOCTYPE, OTHER, OWNER, UserAgentCase, _as

CONV = "Jarvis Conversation"
SESSION = "Jarvis Chat Session"


class TestUserAgentRules(UserAgentCase):
	def test_insert_sets_a_well_formed_agent_id_and_pending_sync(self):
		row = self.make_agent(synced=False)
		self.assertRegex(row.agent_id, r"^agent-u-[0-9a-f]{10}$")
		self.assertEqual(row.sync_status, "Pending")
		self.assertEqual(row.owner, OWNER)
		self.sync.assert_called()

	def test_agent_id_cannot_be_chosen_or_changed(self):
		row = self.make_agent(agent_id="agent-u-aaaaaaaaaa")
		self.assertNotEqual(row.agent_id, "agent-u-aaaaaaaaaa")
		with _as(OWNER):
			doc = frappe.get_doc(DOCTYPE, row.name)
			doc.agent_id = "agent-u-bbbbbbbbbb"
			doc.save()
		self.assertEqual(frappe.db.get_value(DOCTYPE, row.name, "agent_id"), row.agent_id)

	def test_administrator_and_guest_cannot_own_an_agent(self):
		for user in ("Administrator", "Guest"):
			with self.subTest(user=user), _as(user), self.assertRaises(frappe.PermissionError):
				frappe.get_doc(
					{"doctype": DOCTYPE, "agent_name": "x", "instructions": "y", "tools_json": "[]"}
				).insert(ignore_permissions=True)

	def test_at_most_five_agents_per_owner(self):
		for i in range(user_agents.MAX_PER_OWNER):
			self.make_agent(agent_name=f"Agent {i}")
		with self.assertRaises(frappe.ValidationError):
			self.make_agent(agent_name="One too many")
		self.make_agent(OTHER, agent_name="Another owner still has room")

	def test_the_site_cap_refuses_the_next_agent_of_another_owner(self):
		with patch.object(user_agents, "MAX_PER_SITE", 1):
			self.make_agent(agent_name="The only seat")
			with self.assertRaises(frappe.ValidationError) as raised:
				self.make_agent(OTHER, agent_name="No seat left")
		self.assertIn("most it can run", str(raised.exception))

	def test_the_site_cap_is_counted_under_a_lock(self):
		"""TPL-2 left: two agents made at once cannot both pass the per-site cap. The DocType's
		row is locked, then the count is a locking read (``FOR UPDATE``)."""
		from jarvis.jarvis.doctype.jarvis_user_agent import jarvis_user_agent as controller

		self.make_agent(agent_name="One")
		self.make_agent(OTHER, agent_name="Two")
		with patch.object(frappe.db, "get_value", wraps=frappe.db.get_value) as get_value:
			names = controller.locked_site_agents()
		self.assertEqual(len(names), 2)
		locks = [c for c in get_value.call_args_list if c.args[:2] == ("DocType", DOCTYPE)]
		self.assertEqual(len(locks), 1)
		self.assertTrue(locks[0].kwargs.get("for_update"))
		self.assertIn("FOR UPDATE", controller.site_agents_query().get_sql())
		# an insert takes the lock once
		with patch.object(controller, "locked_site_agents", wraps=controller.locked_site_agents) as taken:
			self.make_agent(agent_name="Three")
		taken.assert_called_once_with()

	def test_unpickable_or_private_tools_are_refused(self):
		for tools in (["recall"], ["record_agent_run"], ["no_such_tool"], "not a list"):
			with self.subTest(tools=tools), self.assertRaises(frappe.ValidationError):
				self.make_agent(tools_json=tools if isinstance(tools, str) else json.dumps(tools))

	def test_tool_ids_are_stored_bare_sorted_and_unique(self):
		row = self.make_agent(tools_json='["jarvis__get_list", "get_doc", "get_list"]')
		self.assertEqual(json.loads(row.tools_json), ["get_doc", "get_list"])

	def test_instructions_are_capped(self):
		with self.assertRaises(frappe.ValidationError):
			self.make_agent(instructions="x" * 12001)

	def test_other_user_cannot_read_or_edit_an_agent(self):
		row = self.make_agent()
		with _as(OTHER):
			self.assertFalse(frappe.has_permission(DOCTYPE, "read", row.name))
			self.assertEqual(frappe.get_list(DOCTYPE, filters={"name": row.name}), [])
			for call in (
				lambda: user_agents_api.get_user_agent(row.name),
				lambda: user_agents_api.update_user_agent(row.name, agent_name="Mine now"),
				lambda: user_agents_api.start_user_agent_chat(row.name),
				lambda: user_agents_api.run_user_agent_now(row.name, prompt="go"),
				lambda: user_agents_api.delete_user_agent(row.name),
			):
				with self.assertRaises(frappe.PermissionError):
					call()

	def test_a_system_manager_cannot_edit_someone_elses_agent(self):
		row = self.make_agent()
		with self.assertRaises(frappe.PermissionError):
			doc = frappe.get_doc(DOCTYPE, row.name)
			doc.instructions = "Do something else"
			doc.save()

	def test_a_tool_call_cannot_change_an_agent(self):
		row = self.make_agent()
		frappe.local.jarvis_dispatch_depth = 1
		self.addCleanup(setattr, frappe.local, "jarvis_dispatch_depth", 0)
		with _as(OWNER), self.assertRaises(frappe.PermissionError):
			doc = frappe.get_doc(DOCTYPE, row.name)
			doc.tools_json = '["get_list", "delete_doc"]'
			doc.save()

	def test_a_workspace_reset_with_data_wipes_the_agents(self):
		from jarvis import onboarding

		wipe = list(onboarding._WIPE_DOCTYPES)
		self.assertIn(DOCTYPE, wipe)
		# Their last-run chats go too, so no link outlives the reset.
		self.assertIn("Jarvis Conversation", wipe)

	def test_schedule_needs_a_prompt_and_gets_a_next_run(self):
		row = self.make_agent()
		with _as(OWNER):
			with self.assertRaises(frappe.ValidationError):
				user_agents_api.set_user_agent_schedule(row.name, 1, schedule_frequency="daily")
			out = user_agents_api.set_user_agent_schedule(
				row.name, 1, schedule_frequency="daily", schedule_time="08:30:00", schedule_prompt="Summarise"
			)
			self.assertTrue(out["schedule"]["next_run_at"])
			off = user_agents_api.set_user_agent_schedule(row.name, 0)
		self.assertIsNone(off["schedule"]["next_run_at"])


class TestFlagOff(UserAgentCase):
	def test_every_endpoint_refuses_and_the_list_says_off(self):
		row = self.make_agent()
		self.flag(False)
		with _as(OWNER):
			self.assertEqual(user_agents_api.list_user_agents()["enabled"], False)
			self.assertEqual(user_agents_api.list_user_agents()["agents"], [])
			for call in (
				lambda: user_agents_api.get_user_agent(row.name),
				lambda: user_agents_api.create_user_agent("New", "Do it"),
				lambda: user_agents_api.update_user_agent(row.name, agent_name="x"),
				lambda: user_agents_api.delete_user_agent(row.name),
				lambda: user_agents_api.set_user_agent_enabled(row.name, 0),
				lambda: user_agents_api.set_user_agent_schedule(row.name, 0),
				lambda: user_agents_api.list_pickable_tools(),
				lambda: user_agents_api.start_user_agent_chat(row.name),
				lambda: user_agents_api.run_user_agent_now(row.name, prompt="go"),
				lambda: user_agents_api.retry_user_agent_sync(row.name),
			):
				with self.assertRaises(frappe.PermissionError):
					call()

	def test_a_bound_chat_cannot_send_with_the_flag_off(self):
		row = self.make_agent()
		with _as(OWNER):
			conversation = user_agents_api.start_user_agent_chat(row.name)["conversation"]
		self.flag(False)
		with self.assertRaises(frappe.PermissionError):
			user_agents.refuse_send(frappe.get_doc(CONV, conversation))


class TestEndpoints(UserAgentCase):
	def test_create_list_update_delete_round_trip(self):
		with _as(OWNER):
			made = user_agents_api.create_user_agent(
				"Stock watcher", "Tell me which items are below reorder level.", tools=["get_list"]
			)
			self.assertEqual(made["tools"], ["get_list", "propose_routine", "save_routine"])
			self.assertEqual(made["sync"]["status"], "Pending")
			self.assertFalse(made["ready"])
			listed = user_agents_api.list_user_agents()
			self.assertEqual([a["name"] for a in listed["agents"]], [made["name"]])
			self.assertEqual(listed["max_agents"], 5)
			changed = user_agents_api.update_user_agent(made["name"], tools='["get_list", "get_doc"]')
			self.assertEqual(changed["tools"], ["get_doc", "get_list", "propose_routine", "save_routine"])
			self.assertEqual(
				user_agents_api.delete_user_agent(made["name"]), {"ok": True, "name": made["name"]}
			)
		self.assertFalse(frappe.db.exists(DOCTYPE, made["name"]))

	def test_list_shows_only_the_callers_agents(self):
		self.make_agent()
		self.make_agent(OTHER)
		with _as(OTHER):
			agents = user_agents_api.list_user_agents()["agents"]
		self.assertEqual({a["agent_name"] for a in agents}, {"Overdue invoices"})
		self.assertEqual(len(agents), 1)

	def test_pickable_tools_are_grouped_and_exclude_private_tools(self):
		with _as(OWNER):
			out = user_agents_api.list_pickable_tools()
		ids = {t["id"] for g in out["groups"] for t in g["tools"]}
		self.assertIn("get_list", ids)
		self.assertIn("call_connector", ids)
		for private in ("recall", "remember", "record_agent_run", "get_engagement_config", "schedule_run"):
			self.assertNotIn(private, ids)
		self.assertEqual(out["groups"][0]["app"], "frappe")
		self.assertEqual(out["max_tools"], 64)


class TestStartChat(UserAgentCase):
	def test_start_chat_binds_a_new_conversation_to_the_agent(self):
		row = self.make_agent()
		with _as(OWNER):
			out = user_agents_api.start_user_agent_chat(row.name)
		self.assertEqual(out["agent_id"], row.agent_id)
		conv = frappe.db.get_value(
			CONV, out["conversation"], ["owner", "session_key", "user_agent"], as_dict=True
		)
		self.assertEqual(conv.owner, OWNER)
		self.assertEqual(conv.user_agent, row.agent_id)
		self.assertRegex(
			conv.session_key, rf"^agent:{row.agent_id}:dashboard:jarvis-chat-ua-owner-example-com-\d+$"
		)
		self.assertEqual(frappe.db.get_value(SESSION, {"session_key": conv.session_key}, "user"), OWNER)

	def test_start_chat_twice_gives_the_same_conversation(self):
		row = self.make_agent()
		with _as(OWNER):
			first = user_agents_api.start_user_agent_chat(row.name)
			second = user_agents_api.start_user_agent_chat(row.name)
		self.assertEqual(first["conversation"], second["conversation"])
		self.assertEqual((first["created"], second["created"]), (True, False))

	def test_an_unsynced_or_disabled_agent_cannot_chat(self):
		pending = self.make_agent(synced=False)
		# Catching up after an edit (it reached the runtime once); a NEW agent's owner may chat.
		frappe.db.set_value(DOCTYPE, pending.name, "synced_at", frappe.utils.now())
		off = self.make_agent(agent_name="Off", enabled=0)
		with _as(OWNER):
			for name in (pending.name, off.name):
				with self.assertRaises(user_agents.UserAgentUnavailableError):
					user_agents_api.start_user_agent_chat(name)

	def test_an_edited_agent_is_not_ready_until_its_new_content_is_synced(self):
		row = self.make_agent()
		with _as(OWNER):
			self.assertTrue(user_agents_api.get_user_agent(row.name)["ready"])
			edited = user_agents_api.update_user_agent(row.name, instructions="Also chase quotations.")
		self.assertEqual(edited["sync"]["status"], "Pending")
		self.assertTrue(edited["sync"]["synced_at"])
		self.assertFalse(edited["ready"])
		with _as(OWNER):
			for call in (
				lambda: user_agents_api.start_user_agent_chat(row.name),
				lambda: user_agents_api.run_user_agent_now(row.name, prompt="go"),
			):
				with self.assertRaises(user_agents.UserAgentUnavailableError):
					call()
		frappe.db.set_value(DOCTYPE, row.name, "sync_status", "Failed")
		with _as(OWNER), self.assertRaises(user_agents.UserAgentUnavailableError) as failed:
			user_agents_api.start_user_agent_chat(row.name)
		# A failed sync does not mend itself: no "keep asking" code.
		self.assertNotIsInstance(failed.exception, user_agents.UserAgentNotReadyError)

	def test_a_syncing_agent_is_refused_with_the_stable_not_ready_code(self):
		pending = self.make_agent(synced=False)
		frappe.db.set_value(DOCTYPE, pending.name, "synced_at", frappe.utils.now())  # edited, not new
		off = self.make_agent(agent_name="Off2", enabled=0)
		with _as(OWNER):
			with self.assertRaises(user_agents.UserAgentNotReadyError):
				user_agents_api.start_user_agent_chat(pending.name)
			with self.assertRaises(user_agents.UserAgentUnavailableError) as raised:
				user_agents_api.start_user_agent_chat(off.name)
		self.assertNotIsInstance(raised.exception, user_agents.UserAgentNotReadyError)

	def test_a_reminted_session_still_addresses_the_agent(self):
		row = self.make_agent()
		with patch.object(frappe.db, "commit"):
			key = user_agents.mint_for_conversation(row.agent_id, OWNER)
		self.assertTrue(key.startswith(f"agent:{row.agent_id}:dashboard:"))
		with self.assertRaises(frappe.PermissionError):
			user_agents.mint_for_conversation(row.agent_id, OTHER)

	def test_new_chat_never_reuses_an_empty_agent_chat(self):
		from jarvis.chat import api as chat_api

		row = self.make_agent()
		with _as(OWNER), patch.object(frappe.db, "commit"):
			bound = user_agents_api.start_user_agent_chat(row.name)["conversation"]
			fresh = chat_api.create_or_focus_empty()
		self.assertNotEqual(fresh, bound)

	def test_new_chat_never_reuses_an_agent_chat_whose_session_was_reclaimed(self):
		from jarvis.chat import api as chat_api

		row = self.make_agent()
		with _as(OWNER), patch.object(frappe.db, "commit"):
			bound = user_agents_api.start_user_agent_chat(row.name)["conversation"]
			# The idle reclaim and the lazy remint both leave the key empty.
			frappe.db.set_value(CONV, bound, "session_key", None)
			fresh = chat_api.create_or_focus_empty()
		self.assertNotEqual(fresh, bound)

	def test_only_a_real_agent_id_binds_a_conversation(self):
		from types import SimpleNamespace
		from unittest.mock import MagicMock

		self.assertEqual(
			user_agents.bound_agent(frappe._dict(user_agent="agent-u-0123456789")), "agent-u-0123456789"
		)
		for conv in (
			frappe._dict(),
			SimpleNamespace(session_key="k"),
			MagicMock(),
			frappe._dict(user_agent=5),
		):
			with self.subTest(conv=type(conv).__name__):
				self.assertIsNone(user_agents.bound_agent(conv))

	def test_an_agent_chat_cannot_be_shared(self):
		from jarvis.chat import sharing

		row = self.make_agent()
		with _as(OWNER):
			conversation = user_agents_api.start_user_agent_chat(row.name)["conversation"]
			with self.assertRaises(frappe.PermissionError):
				sharing._set_shares(conversation, {OTHER})


class TestChatIdentity(UserAgentCase):
	"""The conversation payloads name the agent a chat is bound to, for its owner only."""

	def _chat(self, row):
		with _as(OWNER):
			conversation = user_agents_api.start_user_agent_chat(row.name)["conversation"]
		# list_conversations hides a chat with no message yet.
		frappe.get_doc(
			{
				"doctype": "Jarvis Chat Message",
				"conversation": conversation,
				"seq": 1,
				"role": "user",
				"content": "hi",
			}
		).insert(ignore_permissions=True)
		return conversation

	def test_get_conversation_carries_the_agent_name_for_the_owner(self):
		from jarvis.chat import api as chat_api

		row = self.make_agent(agent_name="Overdue invoices")
		conversation = self._chat(row)
		with _as(OWNER):
			out = chat_api.get_conversation(conversation)
		self.assertEqual(out["conversation"]["user_agent_name"], "Overdue invoices")
		self.assertEqual(out["conversation"]["user_agent"], row.agent_id)

	def test_a_normal_chat_has_an_empty_agent_name(self):
		from jarvis.chat import api as chat_api

		with _as(OWNER), patch.object(frappe.db, "commit"):
			conversation = chat_api.create_conversation()
			out = chat_api.get_conversation(conversation)
		self.assertEqual(out["conversation"]["user_agent_name"], "")

	def test_a_deleted_agent_leaves_the_name_empty(self):
		from jarvis.chat import api as chat_api

		row = self.make_agent()
		conversation = self._chat(row)
		with _as(OWNER):
			user_agents_api.delete_user_agent(row.name)
			out = chat_api.get_conversation(conversation)
		self.assertEqual(out["conversation"]["user_agent_name"], "")

	def test_list_conversations_names_agent_chats_in_one_query(self):
		from jarvis.chat import api as chat_api

		first = self.make_agent(agent_name="Overdue invoices")
		second = self.make_agent(agent_name="Stock watcher")
		bound = [self._chat(first), self._chat(second)]
		with _as(OWNER), patch.object(frappe, "get_list", wraps=frappe.get_list) as get_list:
			rows = {r["name"]: r for r in chat_api.list_conversations(refresh=True, include_agent_threads=1)}
		self.assertEqual(rows[bound[0]]["user_agent_name"], "Overdue invoices")
		self.assertEqual(rows[bound[1]]["user_agent_name"], "Stock watcher")
		self.assertTrue(all("user_agent" not in r for r in rows.values()))
		agent_reads = [c for c in get_list.call_args_list if c.args and c.args[0] == DOCTYPE]
		self.assertEqual(len(agent_reads), 1)

	def test_agent_names_only_come_from_the_owner(self):
		row = self.make_agent(agent_name="Mine")
		self.assertEqual(user_agents.agent_names([row.agent_id], OWNER), {row.agent_id: "Mine"})
		self.assertEqual(user_agents.agent_names([row.agent_id], OTHER), {})
		self.assertEqual(user_agents.agent_names([None, ""], OWNER), {})


class TestSync(UserAgentCase):
	def test_payload_shape_matches_the_fleet_contract(self):
		on = self.make_agent(tools_json='["get_list"]', allow_shell=1)
		self.make_agent(agent_name="Off", enabled=0)
		payload = user_agent_sync.build_payload()
		self.assertEqual(len(payload), 1)
		entry = payload[0]
		self.assertEqual(set(entry), {"id", "body", "tools_allow", "sandbox", "timeout_s"})
		self.assertEqual(entry["id"], on.agent_id)
		# The picks, then the routine tools (the routines switch is on by default, Amendments 21),
		# its own settings (every agent, Amendments 24) and the memory pair (on by default).
		self.assertEqual(
			entry["tools_allow"],
			[
				"jarvis__get_list",
				"jarvis__propose_routine",
				"jarvis__save_routine",
				"jarvis__my_settings",
				"jarvis__recall",
				"jarvis__remember",
			],
		)
		self.assertIs(entry["sandbox"], True)
		self.assertTrue(60 <= entry["timeout_s"] <= 5400)
		self.assertIn("List overdue Sales Invoices", entry["body"])
		self.assertNotIn("Ask before", entry["body"])
		self.assertIn("You can: read records and run reports", entry["body"])
		self.assertLessEqual(len(entry["body"]), 20000)

	def test_success_marks_rows_synced(self):
		row = self.make_agent(synced=False)
		with (
			patch(
				"jarvis.admin_client.post_push_user_agents", return_value={"user_agents": [row.agent_id]}
			) as push,
			patch.object(frappe.db, "commit"),
		):
			user_agent_sync.run_sync()
		push.assert_called_once()
		self.assertEqual(push.call_args.kwargs["user_agents"][0]["id"], row.agent_id)
		state = frappe.db.get_value(
			DOCTYPE, row.name, ["sync_status", "sync_error", "synced_at"], as_dict=True
		)
		self.assertEqual((state.sync_status, state.sync_error), ("Synced", ""))
		self.assertTrue(state.synced_at)

	def test_typed_refusals_are_stored_with_a_sentence(self):
		cases = (
			(AdminContractError("off", code="user_agents_disabled"), "Failed", "user_agents_disabled"),
			(AdminContractError("busy", code="apply_in_progress"), "Pending", "apply_in_progress"),
			(AdminRateLimitedError("slow down", 60), "Pending", "RateLimitExceeded"),
			(AdminUnreachableError("502"), "Pending", "admin_unreachable"),
		)
		for exc, status, code in cases:
			with self.subTest(code=code):
				row = self.make_agent(synced=False, agent_name=code)
				with (
					patch("jarvis.admin_client.post_push_user_agents", side_effect=exc),
					patch.object(frappe.db, "commit"),
					patch.object(frappe.db, "rollback"),
				):
					user_agent_sync.run_sync()
				state = frappe.db.get_value(
					DOCTYPE, row.name, ["sync_status", "sync_error", "sync_error_message"], as_dict=True
				)
				self.assertEqual((state.sync_status, state.sync_error), (status, code))
				self.assertTrue(state.sync_error_message.endswith("."))
				frappe.db.delete(DOCTYPE, row.name)

	def test_a_row_changed_during_the_last_send_stays_pending(self):
		row = self.make_agent(synced=False)
		sends = []

		def push(user_agents):
			sends.append(user_agents)
			# Every send sees a newer save, so the job runs out of sends.
			frappe.db.set_value(DOCTYPE, row.name, "instructions", f"Version {len(sends)}")
			return {"user_agents": [row.agent_id]}

		with (
			patch("jarvis.admin_client.post_push_user_agents", side_effect=push),
			patch.object(frappe.db, "commit"),
		):
			user_agent_sync.run_sync()
		# The job's three sends, then the ONE follow-up job's three (inline in tests). It
		# never chains further: the row stays Pending for the sweep.
		self.assertEqual(len(sends), 6)
		state = frappe.db.get_value(DOCTYPE, row.name, ["sync_status", "sync_error"], as_dict=True)
		self.assertEqual((state.sync_status, state.sync_error), ("Pending", "changed_during_sync"))

	def test_an_admin_without_the_endpoint_reads_as_outdated(self):
		exc = AdminValidationError(
			"Failed to get method for command jarvis_admin_v2.api.tenant.push_user_agents",
			exc_type="ValidationError",
		)
		self.assertEqual(user_agent_sync.classify(exc), "admin_outdated")
		self.assertEqual(user_agent_sync.classify(AdminValidationError("bad")), "InvalidUserAgents")

	def test_a_failure_touches_only_the_rows_the_push_carried(self):
		carried = self.make_agent(synced=False, agent_name="Carried")
		failed = self.make_agent(agent_name="Failed before")
		frappe.db.set_value(
			DOCTYPE,
			failed.name,
			{"sync_status": "Failed", "sync_error": "runtime_missing", "sync_error_message": "Own reason."},
		)
		off = self.make_agent(agent_name="Off and synced", enabled=0)
		never = self.make_agent(synced=False, agent_name="Off, never synced", enabled=0)
		other = self.make_agent(OTHER, agent_name="Someone else's")
		with (
			patch(
				"jarvis.admin_client.post_push_user_agents",
				side_effect=AdminContractError("off", code="user_agents_disabled"),
			),
			patch.object(frappe.db, "commit"),
			patch.object(frappe.db, "rollback"),
		):
			user_agent_sync.run_sync()
		state = lambda r: frappe.db.get_value(  # noqa: E731
			DOCTYPE, r.name, ["sync_status", "sync_error", "sync_error_message"], as_dict=True
		)
		self.assertEqual(state(carried).sync_error, "user_agents_disabled")
		self.assertEqual(state(carried).sync_status, "Failed")
		self.assertEqual(
			(state(failed).sync_status, state(failed).sync_error, state(failed).sync_error_message),
			("Failed", "runtime_missing", "Own reason."),
		)
		for row in (off, other):
			self.assertEqual((state(row).sync_status, state(row).sync_error or ""), ("Synced", ""))
		self.assertEqual((state(never).sync_status, state(never).sync_error or ""), ("Pending", ""))

	def test_the_outcome_is_written_in_grouped_updates_from_the_sent_payload(self):
		rows = [self.make_agent(synced=False, agent_name=f"Agent {i}") for i in range(3)]
		with (
			patch(
				"jarvis.admin_client.post_push_user_agents",
				return_value={"user_agents": [r.agent_id for r in rows]},
			),
			patch.object(frappe.db, "commit"),
			patch.object(user_agent_sync, "build_payload", wraps=user_agent_sync.build_payload) as build,
			patch.object(frappe.db, "set_value", side_effect=AssertionError("one write per row")),
		):
			user_agent_sync.run_sync()
		# One build before the send and one after it, none in the bookkeeping.
		self.assertEqual(build.call_count, 2)
		for row in rows:
			self.assertEqual(frappe.db.get_value(DOCTYPE, row.name, "sync_status"), "Synced")

	def test_a_failure_leaves_synced_rows_synced(self):
		synced = self.make_agent()
		with (
			patch("jarvis.admin_client.post_push_user_agents", side_effect=AdminUnreachableError("down")),
			patch.object(frappe.db, "commit"),
			patch.object(frappe.db, "rollback"),
		):
			user_agent_sync.run_sync()
		self.assertEqual(frappe.db.get_value(DOCTYPE, synced.name, "sync_status"), "Synced")

	def test_the_build_reads_the_pool_fresh(self):
		# M1: never the settings copy the job cached at its start.
		self.make_agent()
		with patch.object(user_agents, "goals_runtime_ok", return_value=False) as gate:
			user_agent_sync.build_payload()
		gate.assert_called_once_with(fresh=True)

	def test_a_fresh_read_drops_the_cached_settings(self):
		cached = frappe.get_cached_doc("Jarvis Settings")
		self.addCleanup(frappe.clear_document_cache, "Jarvis Settings", "Jarvis Settings")
		# What a job would still hold after another process saved the pool.
		cached.models = [
			frappe._dict(enabled=1, credential_type="subscription", accounts=[{"upstream": "anthropic"}])
		]
		self.assertTrue(user_agents.goals_runtime_ok())
		fresh = user_agents.goals_runtime_ok(fresh=True)
		self.assertIsNot(frappe.get_cached_doc("Jarvis Settings"), cached)
		self.assertEqual(fresh, user_agents.goals_runtime_ok(frappe.get_doc("Jarvis Settings")))

	def test_only_definition_changes_request_a_sync(self):
		row = self.make_agent()
		self.sync.reset_mock()
		with _as(OWNER):
			user_agents_api.set_user_agent_schedule(row.name, 1, schedule_prompt="Daily digest")
		self.sync.assert_not_called()
		with _as(OWNER):
			user_agents_api.set_user_agent_enabled(row.name, 0)
		self.sync.assert_called_once()


class TestSyncMarks(UserAgentCase):
	"""M1: a site change (``push_all_again``) that lands while a push runs is never lost. The
	queued push it asks for is dropped then (the job is running), as ``self.sync`` models."""

	def push(self, side_effect=None):
		def accept(user_agents):
			return {"user_agents": [e["id"] for e in user_agents]}

		return patch("jarvis.admin_client.post_push_user_agents", side_effect=side_effect or accept)

	def flip_after_build(self, *calls):
		"""``build_payload`` as it is, then a site change right after the listed calls."""
		real = user_agent_sync.build_payload
		seen = []

		def build(*args, **kwargs):
			out = real(*args, **kwargs)
			seen.append(1)
			if len(seen) in calls:
				user_agent_sync.push_all_again()
			return out

		return patch.object(user_agent_sync, "build_payload", side_effect=build)

	def state(self, row):
		got = frappe.db.get_value(DOCTYPE, row.name, ["sync_status", "sync_error"], as_dict=True)
		return got.sync_status, got.sync_error or ""

	def test_a_mark_after_the_last_build_is_not_overwritten(self):
		row = self.make_agent(synced=False)
		with (
			self.push() as push,
			self.flip_after_build(2),
			patch.object(frappe.db, "commit"),
			patch.object(user_agent_sync, "_push_again") as again,
		):
			user_agent_sync.run_sync()
		push.assert_called_once()
		self.assertEqual(self.state(row), ("Pending", user_agent_sync.PUSH_AGAIN))
		again.assert_called_once()

	def test_a_save_after_the_last_build_stays_pending_and_is_pushed_again(self):
		# F9: the person saves between the last build and the record; their request_sync was
		# dropped (the job runs). The record must not write Synced on content it never sent.
		row = self.make_agent(synced=False)
		real = user_agent_sync._row_stamps
		calls = []

		def stamps():
			out = real()
			calls.append(1)
			if len(calls) == 2:  # the build after the accepted send: the save lands now
				frappe.db.set_value(DOCTYPE, row.name, "description", "Saved during the push")
			return out

		with (
			self.push() as push,
			patch.object(user_agent_sync, "_row_stamps", side_effect=stamps),
			patch.object(frappe.db, "commit"),
			patch.object(user_agent_sync, "_push_again") as again,
		):
			user_agent_sync.run_sync()
		push.assert_called_once()
		self.assertEqual(self.state(row), ("Pending", "changed_during_sync"))
		again.assert_called_once()

	def test_the_record_replays_once_after_a_snapshot_conflict(self):
		# A save that lands after the record's snapshot makes the guarded update fail (1020,
		# folded into QueryDeadlockError); the record runs again from a fresh snapshot.
		from jarvis.chat import txn

		row = self.make_agent(synced=False)
		real = user_agent_sync._record_success
		calls = []

		def once_lost(*args):
			calls.append(1)
			if len(calls) == 1:
				raise frappe.QueryDeadlockError("1020 Record has changed since last read")
			return real(*args)

		with (
			self.push(),
			patch.object(frappe.db, "commit"),
			patch.object(txn, "replay_is_safe", return_value=True),
			patch.object(frappe.db, "rollback"),
			patch.object(user_agent_sync, "_record_success", side_effect=once_lost),
		):
			user_agent_sync.run_sync()
		self.assertEqual(len(calls), 2)
		self.assertEqual(self.state(row), ("Synced", ""))

	def test_a_mark_during_the_send_is_taken_by_the_settle_build(self):
		# The build after the send reads the change, so the row is Synced as what it holds now.
		row = self.make_agent(synced=False)

		def push(user_agents):
			user_agent_sync.push_all_again()
			return {"user_agents": [e["id"] for e in user_agents]}

		with (
			self.push(push),
			patch.object(frappe.db, "commit"),
			patch.object(user_agent_sync, "_push_again") as again,
		):
			user_agent_sync.run_sync()
		self.assertEqual(self.state(row), ("Synced", ""))
		again.assert_not_called()

	def test_the_follow_up_job_sends_the_marked_rows(self):
		row = self.make_agent(synced=False)
		with self.push() as push, self.flip_after_build(2), patch.object(frappe.db, "commit"):
			user_agent_sync.run_sync()
		self.assertEqual(push.call_count, 2)
		self.assertEqual(self.state(row), ("Synced", ""))

	def test_the_follow_up_job_queues_no_further_job(self):
		row = self.make_agent(synced=False)
		with (
			self.push() as push,
			self.flip_after_build(2, 4),
			patch.object(frappe.db, "commit"),
			patch.object(user_agent_sync, "_push_again", wraps=user_agent_sync._push_again) as again,
		):
			user_agent_sync.run_sync()
		self.assertEqual(push.call_count, 2)
		again.assert_called_once()
		# Left Pending for the sweep (``retry_pending``).
		self.assertEqual(self.state(row), ("Pending", user_agent_sync.PUSH_AGAIN))

	def test_a_failed_push_keeps_a_mark_made_during_it(self):
		row = self.make_agent(synced=False)

		def push(user_agents):
			user_agent_sync.push_all_again()
			raise AdminUnreachableError("down")

		with (
			self.push(push),
			patch.object(frappe.db, "commit"),
			patch.object(frappe.db, "rollback"),
			patch.object(user_agent_sync, "_push_again") as again,
		):
			user_agent_sync.run_sync()
		self.assertEqual(self.state(row), ("Pending", user_agent_sync.PUSH_AGAIN))
		again.assert_called_once()

	def test_a_mark_before_the_job_is_taken_and_synced(self):
		row = self.make_agent()
		user_agent_sync.push_all_again()
		self.assertEqual(self.state(row), ("Pending", user_agent_sync.PUSH_AGAIN))
		with self.push() as push, patch.object(frappe.db, "commit"):
			user_agent_sync.run_sync()
		push.assert_called_once()
		self.assertEqual(self.state(row), ("Synced", ""))


class TestSyncSweep(UserAgentCase):
	"""M2: the 5-minute sweep (``retry_pending``) asks for a push while an agent waits for one
	that nobody will send, never while a sync job is queued or running, and backs off."""

	def setUp(self):
		super().setUp()
		frappe.cache.delete_value(user_agent_sync.SWEEP_KEY)
		self.addCleanup(frappe.cache.delete_value, user_agent_sync.SWEEP_KEY)
		self.running = self._start(patch("frappe.utils.background_jobs.is_job_enqueued", return_value=False))
		# The goal tool record agrees with the site here; test_agents_goals covers its drift.
		self._start(patch.object(user_agent_sync, "_goals_drift", return_value=""))
		# F-A1's pool apply ask has its own tests there too.
		self._start(patch.object(user_agent_sync, "_recover_goal_gate"))

	def pending(self, code=""):
		row = self.make_agent()
		frappe.db.set_value(DOCTYPE, row.name, {"sync_status": "Pending", "sync_error": code})
		self.sync.reset_mock()
		return row

	def test_an_agent_left_pending_after_a_busy_push_gets_one_push(self):
		for code in ("apply_in_progress", "RateLimitExceeded", user_agent_sync.PUSH_AGAIN, ""):
			with self.subTest(code=code):
				frappe.db.delete(DOCTYPE)
				frappe.cache.delete_value(user_agent_sync.SWEEP_KEY)
				self.pending(code)
				user_agent_sync.retry_pending()
				self.sync.assert_called_once()

	def test_synced_failed_and_off_agents_get_none(self):
		self.make_agent()
		failed = self.make_agent(agent_name="Failed")
		frappe.db.set_value(
			DOCTYPE, failed.name, {"sync_status": "Failed", "sync_error": "InvalidUserAgents"}
		)
		never = self.make_agent(synced=False, agent_name="Off, never synced", enabled=0)
		self.assertEqual(frappe.db.get_value(DOCTYPE, never.name, "sync_status"), "Pending")
		self.sync.reset_mock()
		user_agent_sync.retry_pending()
		self.sync.assert_not_called()

	def test_nothing_while_a_sync_job_is_queued_or_running(self):
		self.pending("apply_in_progress")
		self.running.return_value = True
		user_agent_sync.retry_pending()
		self.sync.assert_not_called()

	def test_nothing_while_user_agents_are_off(self):
		self.pending("apply_in_progress")
		self.flag(False)
		user_agent_sync.retry_pending()
		self.sync.assert_not_called()

	def test_it_backs_off_and_starts_over_once_nothing_waits(self):
		row = self.pending("RateLimitExceeded")
		user_agent_sync.retry_pending()
		user_agent_sync.retry_pending()
		self.assertEqual(self.sync.call_count, 1)
		state = frappe.cache.get_value(user_agent_sync.SWEEP_KEY, expires=True)
		self.assertEqual(state["step"], 1)
		# The wait is over: one more push, and the next wait is longer.
		frappe.cache.set_value(user_agent_sync.SWEEP_KEY, {"step": 1, "at": 0}, expires_in_sec=600)
		user_agent_sync.retry_pending()
		self.assertEqual(self.sync.call_count, 2)
		state = frappe.cache.get_value(user_agent_sync.SWEEP_KEY, expires=True)
		self.assertEqual(state["step"], 2)
		self.assertGreater(state["at"], 0)
		frappe.db.set_value(DOCTYPE, row.name, {"sync_status": "Synced", "sync_error": ""})
		user_agent_sync.retry_pending()
		self.assertIsNone(frappe.cache.get_value(user_agent_sync.SWEEP_KEY, expires=True))

	def test_the_sweep_runs_every_five_minutes(self):
		from jarvis import hooks

		self.assertIn(
			"jarvis.chat.user_agent_sync.retry_pending", hooks.scheduler_events["cron"]["*/5 * * * *"]
		)
		self.assertIn("jarvis:user_agents_sweep:", hooks.persistent_cache_keys)
		self.assertTrue(user_agent_sync.SWEEP_KEY.startswith("jarvis:user_agents_sweep:"))
