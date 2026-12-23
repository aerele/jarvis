"""The admission door and shared use of a user agent (agents framework F1)."""

from __future__ import annotations

from unittest.mock import patch

import frappe
from redis.exceptions import ConnectionError as RedisConnectionError

from jarvis.agents import access, door, routine_store
from jarvis.chat import user_agents, user_agents_api
from jarvis.tests._user_agent_helpers import DOCTYPE, ONE_STEP, OTHER, OWNER, UserAgentCase, _as

CONV = "Jarvis Conversation"
SESSION = "Jarvis Chat Session"
ROLE = "AF Door Sharing Role"
TELEGRAM_KEY = "agent:agent-u-0123456789:telegram:direct:42"


class TestAgentDoor(UserAgentCase):
	def setUp(self):
		super().setUp()
		self._start(patch("jarvis.chat.user_agent_scheduler.entitlement_code", return_value=None))
		self.agent = self.make_agent(tools_json='["get_list"]', schedule_prompt="")
		self.forget_budget(self.agent.name)

	def tearDown(self):
		frappe.set_user("Administrator")
		super().tearDown()

	# helpers

	def share(self, *principals, name=None):
		"""Share the agent through the normal save path, as its owner."""
		with _as(OWNER):
			doc = frappe.get_doc(DOCTYPE, name or self.agent.name)
			doc.visibility = "Shared" if principals else "Private"
			doc.set("access", [{"principal_type": t, "principal": p} for t, p in principals])
			doc.save()

	def forget_budget(self, agent_name):
		"""Redis does not roll back with the test: start and end from zero."""
		keys = [door.budget_key(agent_name, user) for user in (OWNER, OTHER)]
		self.addCleanup(lambda: frappe.cache.delete(*keys))
		frappe.cache.delete(*keys)

	def link_sender(self, sender, user, name=None):
		"""An active Telegram link from ``sender`` to ``user`` on this agent's bot."""
		from jarvis.agents import channels

		channels.forget("telegram", self.agent.agent_id, str(sender))
		self.addCleanup(channels.forget, "telegram", self.agent.agent_id, str(sender))
		if name:
			frappe.db.set_value("Jarvis Channel Link", name, "user", user)
			return name
		doc = frappe.new_doc("Jarvis Channel Link")
		doc.update(
			{
				"channel": "telegram",
				"account": self.agent.agent_id,
				"sender_id": str(sender),
				"user": user,
				"status": "active",
			}
		)
		doc.insert(ignore_permissions=True)
		return doc.name

	def disable_user(self, user):
		frappe.db.set_value("User", user, "enabled", 0)
		self.addCleanup(lambda: frappe.db.set_value("User", user, "enabled", 1))

	# access

	def test_owner_may_use(self):
		self.assertTrue(access.may_use(self.agent.name, OWNER))
		self.assertTrue(access.may_edit(self.agent.name, OWNER))
		self.assertFalse(access.may_edit(self.agent.name, OTHER))
		self.forget_budget(self.agent.name)
		receipt = door.admit(self.agent.name, OWNER, kind="chat")
		self.assertEqual(
			(receipt.agent, receipt.agent_id, receipt.user, receipt.kind),
			(self.agent.name, self.agent.agent_id, OWNER, "chat"),
		)
		self.assertTrue(receipt.run_slot_token)

	def test_unshared_other_user_refused(self):
		self.assertFalse(access.may_use(self.agent.name, OTHER))
		self.forget_budget(self.agent.name)
		with self.assertRaises(frappe.PermissionError) as raised:
			door.admit(self.agent.name, OTHER, kind="routine")
		self.assertIn("Ask its owner to share it with you", str(raised.exception))
		# A refused caller does not use any budget.
		self.assertEqual(door.runs_today(self.agent.name, OTHER), 0)

	def test_administrator_and_guest_never_use_an_agent(self):
		self.share(("Role", "Jarvis User"))
		for user in ("Administrator", "Guest", "", None):
			with self.subTest(user=user):
				self.assertFalse(access.may_use(self.agent.name, user))
				self.assertFalse(access.may_edit(self.agent.name, user))

	def test_shared_by_user_allowed(self):
		self.share(("User", OTHER))
		self.assertTrue(access.may_use(self.agent.name, OTHER))
		self.assertFalse(access.may_edit(self.agent.name, OTHER))
		self.forget_budget(self.agent.name)
		self.assertEqual(door.admit(self.agent.name, OTHER, kind="channel").user, OTHER)
		# Revoked at once: the next check reads the unshare.
		self.share()
		self.assertFalse(access.may_use(self.agent.name, OTHER))
		with self.assertRaises(frappe.PermissionError):
			door.admit(self.agent.name, OTHER, kind="channel")

	def test_shared_by_role_allowed(self):
		if not frappe.db.exists("Role", ROLE):
			frappe.get_doc({"doctype": "Role", "role_name": ROLE, "desk_access": 1}).insert(
				ignore_permissions=True
			)
		frappe.get_doc("User", OTHER).add_roles(ROLE)
		self.addCleanup(lambda: frappe.get_doc("User", OTHER).remove_roles(ROLE))
		self.share(("Role", ROLE))
		self.assertTrue(access.may_use(self.agent.name, OTHER))
		frappe.get_doc("User", OTHER).remove_roles(ROLE)
		self.assertFalse(access.may_use(self.agent.name, OTHER))

	def test_disabled_user_refused(self):
		self.share(("User", OTHER))
		self.disable_user(OTHER)
		self.assertFalse(access.may_use(self.agent.name, OTHER))
		self.disable_user(OWNER)
		self.assertFalse(access.may_use(self.agent.name, OWNER))
		self.assertFalse(access.may_edit(self.agent.name, OWNER))

	def test_user_without_jarvis_access_refused(self):
		self.share(("User", OTHER))
		frappe.get_doc("User", OTHER).remove_roles("Jarvis User")
		self.addCleanup(lambda: frappe.get_doc("User", OTHER).add_roles("Jarvis User"))
		self.assertFalse(access.may_use(self.agent.name, OTHER))

	def test_disabled_agent_refused(self):
		self.share(("User", OTHER))
		frappe.db.set_value(DOCTYPE, self.agent.name, "enabled", 0)
		for user in (OWNER, OTHER):
			with self.subTest(user=user):
				self.assertFalse(access.may_use(self.agent.name, user))
				with self.assertRaises(frappe.PermissionError):
					door.admit(self.agent.name, user, kind="chat")
		self.assertFalse(access.may_use("no-such-agent", OWNER))

	# door

	def test_budget_exhausted_refused(self):
		self.forget_budget(self.agent.name)
		door.admit(self.agent.name, OWNER, kind="routine", budget={"max_runs": 1})
		with self.assertRaises(frappe.ValidationError) as raised:
			door.admit(self.agent.name, OWNER, kind="routine", budget={"max_runs": 1})
		self.assertNotIsInstance(raised.exception, frappe.PermissionError)
		self.assertIn("used your runs of this agent for today", str(raised.exception))

	def test_budget_is_per_person(self):
		# B uses up their runs on A's shared agent; A still runs it.
		self.share(("User", OTHER))
		self.forget_budget(self.agent.name)
		frappe.cache.set(door.budget_key(self.agent.name, OTHER), door.DEFAULT_MAX_RUNS)
		with self.assertRaises(frappe.ValidationError):
			door.admit(self.agent.name, OTHER, kind="chat")
		self.assertEqual(door.admit(self.agent.name, OWNER, kind="chat").user, OWNER)
		self.assertEqual(door.runs_today(self.agent.name, OWNER), 1)

	def test_budget_exhausted_refuses_chat_start_and_send(self):
		self.share(("User", OTHER))
		self.forget_budget(self.agent.name)
		with _as(OTHER):
			conversation = user_agents_api.start_user_agent_chat(self.agent.name)["conversation"]
		conv_doc = frappe.get_doc(CONV, conversation)
		# The guard alone does not count; the turn that is really queued does.
		user_agents.refuse_send(conv_doc)
		self.assertEqual(door.runs_today(self.agent.name, OTHER), 0)
		user_agents.refuse_send(conv_doc, count=True)
		self.assertEqual(door.runs_today(self.agent.name, OTHER), 1)
		# Opening a chat checks the budget but does not count.
		self.assertEqual(door.runs_today(self.agent.name, OWNER), 0)
		frappe.cache.set(door.budget_key(self.agent.name, OTHER), door.DEFAULT_MAX_RUNS)
		for count in (False, True):
			with self.assertRaises(frappe.ValidationError) as raised:
				user_agents.refuse_send(conv_doc, count=count)
			self.assertIn("used your runs of this agent for today", str(raised.exception))
		with _as(OTHER), self.assertRaises(frappe.ValidationError):
			user_agents_api.start_user_agent_chat(self.agent.name)
		with patch(
			"jarvis.chat.user_agent_scheduler.entitlement_code", return_value="subscription_suspended"
		):
			with _as(OWNER), self.assertRaises(frappe.ValidationError) as gated:
				user_agents_api.start_user_agent_chat(self.agent.name)
		self.assertIn("subscription does not include chat", str(gated.exception))

	def test_budget_survives_a_full_cache_clear(self):
		# The watchdog runs frappe.clear_cache() every 5 minutes; the count must stay.
		door.admit(self.agent.name, OWNER, kind="chat")
		frappe.clear_cache()
		self.assertEqual(door.runs_today(self.agent.name, OWNER), 1)

	def test_retry_on_an_agent_chat_passes_the_guard(self):
		from jarvis.chat import api as chat_api

		self.share(("User", OTHER))
		with _as(OTHER):
			conversation = user_agents_api.start_user_agent_chat(self.agent.name)["conversation"]
		message = frappe.get_doc(
			{
				"doctype": "Jarvis Chat Message",
				"conversation": conversation,
				"seq": 1,
				"role": "user",
				"content": "hi",
			}
		).insert(ignore_permissions=True)
		self.share()
		with _as(OTHER), self.assertRaises(frappe.PermissionError):
			chat_api.retry_message(message.name)

	def test_budget_is_a_shared_counter_with_a_ttl(self):
		self.forget_budget(self.agent.name)
		key = door.budget_key(self.agent.name, OWNER)
		stamp = frappe.utils.nowdate().replace("-", "")
		self.assertIn(f"jarvis:agent_runs:{self.agent.name}:{OWNER}:{stamp}", frappe.safe_decode(key))
		door.admit(self.agent.name, OWNER, kind="chat")
		self.assertEqual(door.runs_today(self.agent.name, OWNER), 1)
		ttl = frappe.cache.ttl(key)
		self.assertTrue(0 < ttl <= door.BUDGET_TTL_SEC, ttl)
		# Another worker that already counted to the limit: the next admit is refused.
		frappe.cache.set(key, door.DEFAULT_MAX_RUNS)
		with self.assertRaises(frappe.ValidationError):
			door.admit(self.agent.name, OWNER, kind="chat")

	def test_send_rejected_as_busy_does_not_use_a_run(self):
		from jarvis.chat import api as chat_api

		with _as(OWNER):
			conversation = user_agents_api.start_user_agent_chat(self.agent.name)["conversation"]
		self.forget_budget(self.agent.name)
		with (
			_as(OWNER),
			patch("jarvis.chat.api.validate_can_send", return_value=(True, "")),
			patch("jarvis.chat.api.admission.turn_machine_enabled", return_value=False),
			patch("jarvis.chat.api._compacting_reject", return_value=None),
			patch("jarvis.chat.api._conversation_busy", return_value=True),
		):
			out = chat_api.send_message(conversation, "hello")
		self.assertFalse(out["ok"])
		self.assertEqual(door.runs_today(self.agent.name, OWNER), 0)

	def test_send_after_unshare_is_a_plain_refusal(self):
		# Not an exception: the delivery receipt would call that an interrupted send.
		from jarvis.chat import api as chat_api

		self.share(("User", OTHER))
		with _as(OTHER):
			conversation = user_agents_api.start_user_agent_chat(self.agent.name)["conversation"]
		self.share()
		frappe.local.message_log = []
		with _as(OTHER), patch("jarvis.chat.api.validate_can_send", return_value=(True, "")):
			out = chat_api.send_message(conversation, "hello")
		self.assertFalse(out["ok"])
		self.assertEqual(out["reason"], "agent_unshared")
		self.assertEqual(out["message"], "This agent was not found, or it is not shared with you.")
		self.assertEqual(frappe.local.message_log, [])
		self.assertEqual(door.runs_today(self.agent.name, OTHER), 0)

	def test_refused_admit_does_not_raise_the_counter(self):
		budget = {"max_runs": 1}
		door.admit(self.agent.name, OWNER, kind="chat", budget=budget)
		for _attempt in range(3):
			with self.assertRaises(frappe.ValidationError):
				door.admit(self.agent.name, OWNER, kind="chat", budget=budget)
		self.assertEqual(door.runs_today(self.agent.name, OWNER), 1)

	def test_refund_gives_back_one_run(self):
		receipt = door.admit(self.agent.name, OWNER, kind="chat")
		door.refund(receipt)
		self.assertEqual(door.runs_today(self.agent.name, OWNER), 0)

	def test_first_admit_sets_the_ttl(self):
		key = door.budget_key(self.agent.name, OWNER)
		door.admit(self.agent.name, OWNER, kind="chat")
		self.assertTrue(0 < frappe.cache.ttl(key) <= door.BUDGET_TTL_SEC)

	def test_budget_fails_closed_when_redis_is_down(self):
		down = RedisConnectionError("down")
		for call in (door.admit, door.check):
			with (
				patch.object(frappe.cache, "pipeline", side_effect=down),
				patch.object(frappe.cache, "get", side_effect=down),
				self.assertRaises(frappe.ValidationError) as raised,
			):
				call(self.agent.name, OWNER, kind="chat")
			self.assertEqual(
				str(raised.exception), "Jarvis cannot check your runs right now. Try again in a minute."
			)

	def test_admit_runs_the_plan_gate_first(self):
		self.forget_budget(self.agent.name)
		with patch("jarvis.chat.user_agent_scheduler.entitlement_code", return_value="usage_limit"):
			with self.assertRaises(frappe.ValidationError) as raised:
				door.admit(self.agent.name, OWNER, kind="chat")
		self.assertIn("monthly usage limit", str(raised.exception))
		self.assertEqual(door.runs_today(self.agent.name, OWNER), 0)

	def test_admit_refuses_an_unknown_kind_and_the_flag_off(self):
		with self.assertRaises(frappe.ValidationError):
			door.admit(self.agent.name, OWNER, kind="desktop")
		self.flag(False)
		with self.assertRaises(frappe.PermissionError):
			door.admit(self.agent.name, OWNER, kind="chat")

	# tool limiter and session keys

	def test_tool_refusal_allows_shared_user(self):
		self.share(("User", OTHER))
		key = user_agents.mint_session(self.agent.agent_id, OTHER)
		self.assertIsNone(user_agents.tool_refusal(key, OTHER, "get_list"))
		self.assertEqual(user_agents.tool_refusal(key, OTHER, "get_doc"), user_agents.CUSTOM_NOT_SET_UP)
		# Unshared mid-chat: the very next call is refused.
		self.share()
		self.assertIn("belongs to someone else", user_agents.tool_refusal(key, OTHER, "get_list"))

	def test_session_re_matches_channel_key(self):
		match = user_agents.SESSION_RE.match(TELEGRAM_KEY)
		self.assertEqual(match.group(1), "agent-u-0123456789")
		self.assertTrue(user_agents.SESSION_RE.match("agent:agent-u-0123456789:dashboard:jarvis-chat-a-1"))
		for key in (
			"agent:main:dashboard:jarvis-chat-a-1",
			"agent:main:telegram:direct:42",
			"agent:role-sales:dashboard:jarvis-chat-a-1",
			"agent:agent-ap-review:run-1",
			"agent:agent-reorder-replenishment-operator:run-1",
			"agent:agent-u-XYZ:telegram:direct:42",
			"agent:agent-u-0123456789",
		):
			with self.subTest(key=key):
				self.assertIsNone(user_agents.SESSION_RE.match(key))
		# Normal chats and marketplace delegates stay outside the limiter, with no query.
		with patch.object(frappe.db, "get_value", side_effect=AssertionError("queried")):
			for key in (
				"agent:main:dashboard:jarvis-chat-a-1",
				"agent:main:telegram:direct:42",
				"agent:agent-ap-review:run-1",
				"agent:role-sales:dashboard:jarvis-chat-a-1",
			):
				with self.subTest(untouched=key):
					self.assertIsNone(user_agents.tool_refusal(key, OWNER, "delete_doc"))

	def test_tool_refusal_applies_to_telegram_key(self):
		# The literal key names no agent on this site: refused, never let through.
		self.assertIn("was deleted", user_agents.tool_refusal(TELEGRAM_KEY, OWNER, "get_list"))
		key = f"agent:{self.agent.agent_id}:telegram:direct:42"
		# A Telegram key also needs Telegram on and an active link from its sender to the user.
		with _as(OWNER):
			card = frappe.get_doc(DOCTYPE, self.agent.name)
			card.telegram_enabled = 1
			card.telegram_bot_token = "123456789:AAH" + "x" * 32
			card.save()
		link = self.link_sender(42, OWNER)
		self.assertIsNone(user_agents.tool_refusal(key, OWNER, "get_list"))
		self.assertEqual(user_agents.tool_refusal(key, OWNER, "get_doc"), user_agents.CUSTOM_NOT_SET_UP)
		self.assertIn("belongs to someone else", user_agents.tool_refusal(key, OTHER, "get_list"))
		self.share(("User", OTHER))
		self.assertIn("not linked", user_agents.tool_refusal(key, OTHER, "get_list"))
		self.link_sender(42, OTHER, name=link)
		self.assertIsNone(user_agents.tool_refusal(key, OTHER, "get_list"))
		frappe.db.set_value(DOCTYPE, self.agent.name, "enabled", 0)
		self.assertIn("switched off", user_agents.tool_refusal(key, OTHER, "get_list"))

	# web chat as the shared user

	def test_shared_user_chat_runs_as_that_user(self):
		self.share(("User", OTHER))
		with _as(OTHER):
			out = user_agents_api.start_user_agent_chat(self.agent.name)
		conv = frappe.db.get_value(CONV, out["conversation"], ["owner", "session_key"], as_dict=True)
		self.assertEqual(conv.owner, OTHER)
		self.assertEqual(frappe.db.get_value(SESSION, {"session_key": conv.session_key}, "user"), OTHER)
		conv_doc = frappe.get_doc(CONV, out["conversation"])
		user_agents.refuse_send(conv_doc)
		with patch.object(frappe.db, "commit"):
			self.assertTrue(user_agents.mint_for_conversation(self.agent.agent_id, OTHER))
		self.share()
		with self.assertRaises(frappe.PermissionError):
			user_agents.refuse_send(conv_doc)
		with self.assertRaises(frappe.PermissionError):
			user_agents.mint_for_conversation(self.agent.agent_id, OTHER)
		with _as(OTHER), self.assertRaises(frappe.PermissionError):
			user_agents_api.start_user_agent_chat(self.agent.name)

	def test_unshared_user_cannot_start_or_edit(self):
		with _as(OTHER):
			for call in (
				lambda: user_agents_api.start_user_agent_chat(self.agent.name),
				lambda: user_agents_api.run_user_agent_now(self.agent.name, prompt="go"),
				lambda: user_agents_api.get_user_agent(self.agent.name),
			):
				with self.assertRaises(frappe.PermissionError):
					call()
		self.share(("User", OTHER))
		with _as(OTHER):
			for call in (
				lambda: user_agents_api.get_user_agent(self.agent.name),
				lambda: user_agents_api.update_user_agent(self.agent.name, instructions="x"),
				lambda: user_agents_api.set_user_agent_enabled(self.agent.name, 0),
				lambda: user_agents_api.delete_user_agent(self.agent.name),
			):
				with self.assertRaises(frappe.PermissionError):
					call()

	def test_shared_user_run_now_needs_own_prompt_and_is_not_stamped(self):
		frappe.db.set_value(DOCTYPE, self.agent.name, "schedule_prompt", "Owner's prompt")
		self.share(("User", OTHER))
		self.forget_budget(self.agent.name)
		started = self._start(
			patch(
				"jarvis.chat.user_agent_scheduler.start_run",
				return_value={"ok": True, "conversation": "conv-x", "run_id": None},
			)
		)
		with _as(OTHER):
			with self.assertRaises(frappe.ValidationError):
				user_agents_api.run_user_agent_now(self.agent.name)
			started.assert_not_called()
			user_agents_api.run_user_agent_now(self.agent.name, prompt="Chase my invoices")
		self.assertEqual(started.call_args.args[1], "Chase my invoices")
		self.assertFalse(frappe.db.get_value(DOCTYPE, self.agent.name, "last_run_conversation"))
		self.assertEqual(door.runs_today(self.agent.name, OTHER), 1)

	# routines

	def test_shared_user_may_own_a_routine_on_the_agent(self):
		self.share(("User", OTHER))
		with _as(OTHER):
			values = {"agent": self.agent.name, "title": "My copy", "steps": [dict(ONE_STEP)]}
			name = routine_store.save_routine(values, owner=OTHER)
		self.assertEqual(frappe.db.get_value("Jarvis Routine", name, "routine_owner"), OTHER)
		self.share()
		with _as(OTHER):
			# Lost access: cannot switch it on or add another, but can still switch it off.
			with self.assertRaises(frappe.PermissionError):
				routine_store.set_enabled(name, True, owner=OTHER)
			with self.assertRaises(frappe.PermissionError):
				routine_store.save_routine({"agent": self.agent.name, "title": "Another"}, owner=OTHER)
			routine_store.set_enabled(name, False, owner=OTHER)
			routine_store.delete_routine(name, owner=OTHER)
		self.assertFalse(frappe.db.exists("Jarvis Routine", name))
