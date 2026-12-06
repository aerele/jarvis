"""Memory per agent and per person (F4)."""

from __future__ import annotations

from unittest.mock import patch

import frappe

from jarvis.agents import api_memory, memory
from jarvis.chat import user_agent_sync, user_agents
from jarvis.exceptions import InvalidArgumentError, PermissionDeniedError
from jarvis.tests._user_agent_helpers import DOCTYPE, OTHER, OWNER, UserAgentCase, _as
from jarvis.tools import _agent_run_ctx, _user_memory
from jarvis.tools.recall import recall
from jarvis.tools.remember import remember

MEMORY = "Jarvis Agent Memory"
USER_MEMORY = "Jarvis User Memory"
WEB_KEY = "agent:{}:dashboard:jarvis-chat-x-1"
TELEGRAM_KEY = "agent:{}:telegram:direct:42"


class TestAgentMemory(UserAgentCase):
	def setUp(self):
		super().setUp()
		self._start(patch("jarvis.chat.user_agent_scheduler.entitlement_code", return_value=None))
		self.wipe()
		self.agent = self.make_agent(tools_json='["get_list"]')
		self.share(self.agent, OTHER)

	def tearDown(self):
		frappe.set_user("Administrator")
		_agent_run_ctx.clear_session_key()
		frappe.flags.in_agent_routine = None
		frappe.flags.agent_routine_agent = None
		self.wipe()
		super().tearDown()

	def wipe(self):
		frappe.set_user("Administrator")
		frappe.db.delete(MEMORY)
		frappe.db.delete(USER_MEMORY, {"user": ["in", [OWNER, OTHER]]})

	def share(self, agent, *users):
		with _as(OWNER):
			doc = frappe.get_doc(DOCTYPE, agent.name)
			doc.visibility = "Shared"
			doc.set("access", [{"principal_type": "User", "principal": u} for u in users])
			doc.save()

	def session(self, user, key=None):
		frappe.set_user(user)
		_agent_run_ctx.set_session_key(key or WEB_KEY.format(self.agent.agent_id))

	def stored(self, user, agent=None):
		return frappe.db.get_value(
			MEMORY, {"agent": (agent or self.agent).name, "user": user}, ["content", "version"], as_dict=True
		)

	def save(self, user, text, **kwargs):
		self.session(user, kwargs.pop("key", None))
		return remember(text, **kwargs)

	# tools in an agent session

	def test_remember_in_agent_session_writes_agent_memory(self):
		out = self.save(OWNER, "- prefers short answers")
		self.assertTrue(out["saved"])
		row = self.stored(OWNER)
		self.assertEqual(row.content, "- prefers short answers")
		self.assertEqual(row.version, out["version"])
		self.assertFalse(frappe.db.exists(USER_MEMORY, {"user": OWNER}))
		self.session(OWNER)
		got = recall()
		self.assertEqual(got, {"content": "- prefers short answers", "version": out["version"]})

	def test_a_busy_row_lock_is_retry_later_not_a_receipt(self):
		from jarvis.exceptions import RetryLaterError

		self.session(OWNER)
		with (
			patch.object(memory, "write", side_effect=frappe.QueryTimeoutError),
			self.assertRaises(RetryLaterError),
		):
			remember("- busy")

	def test_telegram_session_uses_the_same_agent_memory(self):
		self.save(OWNER, "- from the web", key=WEB_KEY.format(self.agent.agent_id))
		self.session(OWNER, TELEGRAM_KEY.format(self.agent.agent_id))
		self.assertEqual(recall()["content"], "- from the web")

	def test_two_users_same_agent_memories_apart(self):
		self.save(OWNER, "- owner fact")
		self.save(OTHER, "- other fact")
		self.assertEqual(self.stored(OWNER).content, "- owner fact")
		self.assertEqual(self.stored(OTHER).content, "- other fact")
		self.session(OTHER)
		self.assertEqual(recall()["content"], "- other fact")
		self.session(OWNER)
		self.assertEqual(recall()["content"], "- owner fact")
		# A plain Jarvis user cannot list the table at all, whoever the rows belong to.
		with _as(OWNER), self.assertRaises(frappe.PermissionError):
			frappe.get_list(MEMORY, fields=["user", "content"])

	def test_one_person_has_a_memory_per_agent(self):
		second = self.make_agent(agent_name="Second", tools_json='["get_list"]')
		self.save(OWNER, "- first agent")
		self.session(OWNER, WEB_KEY.format(second.agent_id))
		self.assertEqual(recall()["content"], "")
		remember("- second agent")
		self.assertEqual(self.stored(OWNER, second).content, "- second agent")
		self.assertEqual(self.stored(OWNER).content, "- first agent")

	def test_memory_disabled_agent_refuses_remember(self):
		frappe.db.set_value(DOCTYPE, self.agent.name, "memory_enabled", 0)
		self.session(OWNER)
		with self.assertRaises(PermissionDeniedError):
			remember("- nope")
		# recall answers an empty memory, so the session-start warm-up stays quiet.
		self.assertEqual(recall(), {"content": "", "version": memory.EMPTY_VERSION})
		self.assertIsNone(self.stored(OWNER))
		# Nothing fell through to the person's own memory either.
		self.assertFalse(frappe.db.exists(USER_MEMORY, {"user": OWNER}))

	def test_plain_chat_still_uses_user_memory(self):
		for key in (None, "agent:main:dashboard:jarvis-chat-x-1", "agent:agent-ap-bot:dashboard:x"):
			with self.subTest(key=key):
				self.wipe()
				frappe.set_user(OWNER)
				_agent_run_ctx.set_session_key(key)
				self.assertTrue(remember("- plain fact")["saved"])
				self.assertEqual(recall()["content"], "- plain fact")
				self.assertEqual(frappe.db.get_value(USER_MEMORY, {"user": OWNER}, "content"), "- plain fact")
				self.assertEqual(frappe.db.count(MEMORY), 0)

	def test_routine_run_cannot_remember(self):
		frappe.set_user(OWNER)
		frappe.flags.in_agent_routine = True
		frappe.flags.agent_routine_agent = self.agent.name
		with self.assertRaises(PermissionDeniedError):
			remember("- from a routine")
		with self.assertRaises(PermissionDeniedError):
			recall()
		self.assertEqual(frappe.db.count(MEMORY), 0)

	def test_scheduled_agent_run_cannot_remember(self):
		self.session(OWNER)
		conv = frappe.get_doc(
			{"doctype": "Jarvis Conversation", "title": "Scheduled", "status": "Active", "agent_initiated": 1}
		)
		with _as(OWNER):
			conv.insert()
		frappe.db.set_value(
			"Jarvis Conversation",
			conv.name,
			{"session_key": WEB_KEY.format(self.agent.agent_id), "user_agent": self.agent.agent_id},
		)
		with self.assertRaises(PermissionDeniedError):
			remember("- from a scheduled run")

	def test_stale_base_version_is_a_conflict_and_changes_nothing(self):
		first = self.save(OWNER, "- one")
		out = remember("- two", base_version="not-the-version")
		self.assertFalse(out["saved"])
		self.assertTrue(out["conflict"])
		self.assertEqual(out["content"], "- one")
		self.assertEqual(out["version"], first["version"])
		self.assertEqual(self.stored(OWNER).content, "- one")
		self.assertTrue(remember("- two", base_version=first["version"])["saved"])
		# A save with no base is checked against what this session last saw.
		_agent_run_ctx.set_session_key(WEB_KEY.format(self.agent.agent_id) + "2")
		self.assertTrue(remember("- three")["conflict"])

	def test_memory_over_the_cap_is_refused(self):
		self.session(OWNER)
		with self.assertRaises(InvalidArgumentError):
			remember("x" * (memory.MAX_BYTES + 1))
		self.assertTrue(remember("x" * memory.MAX_BYTES)["saved"])

	def test_a_person_who_lost_access_cannot_read_or_write(self):
		self.save(OTHER, "- other fact")
		with _as(OWNER):
			doc = frappe.get_doc(DOCTYPE, self.agent.name)
			doc.visibility = "Private"
			doc.save()
		self.session(OTHER)
		with self.assertRaises(PermissionDeniedError):
			recall()
		with self.assertRaises(PermissionDeniedError):
			remember("- more")
		self.assertEqual(self.stored(OTHER).content, "- other fact")

	# the allowlist

	def test_memory_enabled_adds_recall_remember_to_allowlist(self):
		def tools():
			agent_id = frappe.db.get_value(DOCTYPE, self.agent.name, "agent_id")
			return next(e for e in user_agent_sync.build_payload() if e["id"] == agent_id)["tools_allow"]

		# the owner's pick, the two routine tools (the routines switch is on by default,
		# Amendments 21), then the memory pair
		routines = ["jarvis__propose_routine", "jarvis__save_routine"]
		# my_settings is on every agent (Amendments 24), before the memory pair
		settings = "jarvis__my_settings"
		self.assertEqual(
			tools(), ["jarvis__get_list", *routines, settings, "jarvis__recall", "jarvis__remember"]
		)
		frappe.db.set_value(DOCTYPE, self.agent.name, "memory_enabled", 0)
		self.assertEqual(tools(), ["jarvis__get_list", *routines, settings])
		# Never stored in the owner's picks.
		self.assertEqual(frappe.db.get_value(DOCTYPE, self.agent.name, "tools_json"), '["get_list"]')

	def test_tool_refusal_follows_memory_enabled(self):
		key = WEB_KEY.format(self.agent.agent_id)
		for tool in ("recall", "remember", "jarvis__remember"):
			self.assertIsNone(user_agents.tool_refusal(key, OWNER, tool), tool)
			self.assertIsNone(user_agents.tool_refusal(key, OTHER, tool), tool)
		self.assertIsNotNone(user_agents.tool_refusal(key, OWNER, "get_doc"))
		frappe.db.set_value(DOCTYPE, self.agent.name, "memory_enabled", 0)
		self.assertEqual(user_agents.tool_refusal(key, OWNER, "remember"), user_agents.CUSTOM_NOT_SET_UP)
		# recall is read only and answers empty, so it is never what refuses a warm-up.
		self.assertIsNone(user_agents.tool_refusal(key, OWNER, "recall"))
		# ... but only for a person who may use the agent.
		third = THIRD_USER()
		self.assertIn("belongs to someone else", user_agents.tool_refusal(key, third, "recall"))

	def test_memory_tools_never_push_the_tool_count_over_the_cap(self):
		row = frappe._dict(
			tools_json=str([f"t{i}" for i in range(user_agents.MAX_TOOLS)]).replace("'", '"'),
			memory_enabled=1,
		)
		tools = user_agents.effective_tools(row)
		self.assertEqual(len(tools), user_agents.MAX_TOOLS)
		self.assertEqual(tools[-2:], ["recall", "remember"])

	def test_enabling_is_refused_without_any_tool_and_memory(self):
		bare = self.make_agent(agent_name="Bare", tools_json="[]", enabled=0, memory_enabled=0)
		with _as(OWNER), self.assertRaises(frappe.ValidationError):
			doc = frappe.get_doc(DOCTYPE, bare.name)
			doc.enabled = 1
			doc.save()
		with _as(OWNER):
			doc = frappe.get_doc(DOCTYPE, bare.name)
			doc.enabled = 1
			doc.memory_enabled = 1
			doc.save()

	# the API

	def test_api_reads_and_writes_the_callers_own_row_only(self):
		with _as(OTHER):
			out = api_memory.set_my_memory(self.agent.name, "- other private fact", memory.EMPTY_VERSION)[
				"data"
			]
		self.assertEqual(out["content"], "- other private fact")
		self.assertEqual(out["bytes"], len("- other private fact"))
		self.assertEqual(out["max_bytes"], memory.MAX_BYTES)
		with _as(OWNER):
			mine = api_memory.get_my_memory(self.agent.name)["data"]
		self.assertEqual((mine["content"], mine["bytes"]), ("", 0))
		self.assertEqual(self.stored(OTHER).content, "- other private fact")

	def test_owner_cannot_read_shared_users_memory_via_api(self):
		self.save(OTHER, "- other private fact")
		with _as(OWNER):
			self.assertEqual(api_memory.get_my_memory(self.agent.name)["data"]["content"], "")
			# The agent argument is the only thing the caller names: there is no user argument.
			with self.assertRaises(TypeError):
				api_memory.get_my_memory(self.agent.name, user=OTHER)
		with _as(OWNER), self.assertRaises(frappe.PermissionError):
			frappe.get_list(MEMORY, filters={"user": OTHER})
		with _as(OWNER):
			self.assertFalse(
				frappe.has_permission(MEMORY, "read", frappe.db.get_value(MEMORY, {"user": OTHER}))
			)

	def test_api_compare_and_set(self):
		with _as(OWNER):
			first = api_memory.set_my_memory(self.agent.name, "- a", memory.EMPTY_VERSION)["data"]
			with self.assertRaises(frappe.ValidationError) as raised:
				api_memory.set_my_memory(self.agent.name, "- b", memory.EMPTY_VERSION)
			self.assertIn("changed", str(raised.exception))
			second = api_memory.set_my_memory(self.agent.name, "- b", first["version"])["data"]
			self.assertEqual(second["content"], "- b")
			# No base at all is refused while something is stored.
			with self.assertRaises(frappe.ValidationError):
				api_memory.set_my_memory(self.agent.name, "- c")
			with self.assertRaises(frappe.ValidationError):
				api_memory.set_my_memory(self.agent.name, "x" * (memory.MAX_BYTES + 1), second["version"])
			cleared = api_memory.clear_my_memory(self.agent.name)["data"]
		self.assertEqual((cleared["content"], cleared["bytes"]), ("", 0))
		self.assertEqual(self.stored(OWNER).content, "")

	def test_api_refuses_a_person_who_may_not_use_the_agent(self):
		third = "ua-third@example.com"
		from jarvis.tests.test_part3_security import _ensure_user

		_ensure_user(third, ["Jarvis User"])
		for fn, args in (
			(api_memory.get_my_memory, ()),
			(api_memory.set_my_memory, ("x", None)),
			(api_memory.clear_my_memory, ()),
		):
			with self.subTest(fn=fn.__name__), _as(third), self.assertRaises(frappe.PermissionError):
				fn(self.agent.name, *args)

	def test_api_refuses_writes_when_the_agent_keeps_no_memory(self):
		frappe.db.set_value(DOCTYPE, self.agent.name, "memory_enabled", 0)
		with _as(OWNER), self.assertRaises(frappe.ValidationError):
			api_memory.set_my_memory(self.agent.name, "- x", memory.EMPTY_VERSION)
		with _as(OWNER):
			api_memory.clear_my_memory(self.agent.name)
			api_memory.get_my_memory(self.agent.name)

	def test_api_refuses_inside_a_tool_call(self):
		from jarvis.tools import registry

		with patch.object(registry, "in_tool_dispatch", return_value=True), _as(OWNER):
			with self.assertRaises(frappe.PermissionError):
				api_memory.set_my_memory(self.agent.name, "- x", memory.EMPTY_VERSION)

	def test_deleting_the_agent_removes_its_memory(self):
		self.save(OWNER, "- a")
		self.save(OTHER, "- b")
		with _as(OWNER):
			frappe.get_doc(DOCTYPE, self.agent.name).delete()
		self.assertEqual(frappe.db.count(MEMORY, {"agent": self.agent.name}), 0)


def THIRD_USER():
	from jarvis.tests.test_part3_security import _ensure_user

	_ensure_user("ua-third@example.com", ["Jarvis User"])
	return "ua-third@example.com"


class TestAgentMemoryThroughCallTool(UserAgentCase):
	"""The path the plugin's session-start injection and the model's tools really take:
	``jarvis.api.call_tool`` with a Chat Session row that maps the key to a person."""

	def setUp(self):
		super().setUp()
		self._start(patch("jarvis.chat.user_agent_scheduler.entitlement_code", return_value=None))
		frappe.set_user("Administrator")
		frappe.db.delete(MEMORY)
		self.agent = self.make_agent(tools_json='["get_list"]')
		with _as(OWNER):
			doc = frappe.get_doc(DOCTYPE, self.agent.name)
			doc.visibility = "Shared"
			doc.set("access", [{"principal_type": "User", "principal": OTHER}])
			doc.save()
		with _as(OWNER):
			self.owner_key = user_agents.mint_session(self.agent.agent_id, OWNER)
		with _as(OTHER):
			self.other_key = user_agents.mint_session(self.agent.agent_id, OTHER)
		self.addCleanup(frappe.set_user, "Administrator")

	def call(self, key, tool, args=None):
		from jarvis import api
		from jarvis.tests.test_api import _FakeRequest

		headers = {"X-Jarvis-Token": "t", "X-Jarvis-Session": key}
		with (
			patch.object(frappe, "request", _FakeRequest(headers), create=True),
			patch("jarvis.api.validate_plugin_request", return_value=key),
			patch("jarvis.chat.device.session_device_is_stale", return_value=False),
			patch("jarvis.api._persist_and_publish_tool_call"),
			patch("frappe.enqueue"),
		):
			frappe.local.response.http_status_code = 200
			return api.call_tool(tool=tool, args=args or {})

	def test_each_person_reads_and_writes_their_own_row(self):
		self.assertTrue(self.call(self.other_key, "remember", {"content": "- other fact"})["ok"])
		self.assertTrue(self.call(self.owner_key, "remember", {"content": "- owner fact"})["ok"])
		self.assertEqual(
			frappe.db.get_value(MEMORY, {"agent": self.agent.name, "user": OTHER}, "content"), "- other fact"
		)
		out = self.call(self.other_key, "recall")
		self.assertEqual(out["data"]["content"], "- other fact")
		self.assertEqual(self.call(self.owner_key, "recall")["data"]["content"], "- owner fact")
		# Nothing went to the people's own memory.
		self.assertFalse(frappe.db.exists(USER_MEMORY, {"user": ["in", [OWNER, OTHER]]}))

	def test_memory_off_answers_recall_empty_and_refuses_remember(self):
		frappe.db.set_value(DOCTYPE, self.agent.name, "memory_enabled", 0)
		out = self.call(self.other_key, "recall")
		self.assertTrue(out["ok"], out)
		self.assertEqual(out["data"]["content"], "")
		out = self.call(self.other_key, "remember", {"content": "- x"})
		self.assertFalse(out["ok"])
		self.assertEqual(frappe.local.response.http_status_code, 403)
		self.assertEqual(frappe.db.count(MEMORY), 0)

	def test_an_unshared_person_is_refused_at_the_door(self):
		with _as(OWNER):
			doc = frappe.get_doc(DOCTYPE, self.agent.name)
			doc.visibility = "Private"
			doc.save()
		out = self.call(self.other_key, "recall")
		self.assertFalse(out["ok"])
		self.assertEqual(frappe.local.response.http_status_code, 403)
