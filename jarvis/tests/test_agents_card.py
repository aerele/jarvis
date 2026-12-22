"""The agent card: create, update, share, tools, connector actions, skills and model (F2)."""

from __future__ import annotations

import json
from unittest.mock import patch

import frappe

from jarvis.agents import api_agents, card
from jarvis.chat import agent_persona, turn_handler, user_agent_sync, user_agents, user_agents_api
from jarvis.connectors import broker
from jarvis.tests._user_agent_helpers import DOCTYPE, OTHER, OWNER, UserAgentCase, _as
from jarvis.tools import _agent_run_ctx

POOL = "jarvis.chat.api.chat_picker_models"
CONNECTOR = "Jarvis Connector"
SKILL = "Jarvis Custom Skill"
THIRD = "ua-third@example.com"
TELEGRAM_KEY = "agent:{}:telegram:direct:42"
WEB_KEY = "agent:{}:dashboard:jarvis-chat-x-1"
TOKEN = "123456789:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"


def data(result):
	return result["data"]


class TestModelsLikeChat(UserAgentCase):
	"""Agent settings offer the chat picker's list: pool rows, then the catalog extras."""

	def settings(self, rows, llm_provider=""):
		return frappe._dict(models=rows, llm_provider=llm_provider)

	def row(self, provider, model, order):
		return frappe._dict(
			enabled=1, model=model, provider=provider, credential_type="api_key", tier="", order=order
		)

	def test_agent_models_are_the_chat_picker_list_with_catalog_extras(self):
		from jarvis.chat import api as chat_api

		settings = self.settings([self.row("anthropic", "claude-opus-5", 0)])
		extras = {"anthropic": [{"model": "claude-sonnet-5", "label": "Claude Sonnet 5"}]}
		with (
			patch.object(frappe, "get_single", return_value=settings),
			patch.object(chat_api, "_catalog_models_for_pool", return_value=extras),
		):
			picker = chat_api.chat_picker_models()
			offered = card.models_offered()
			problem = card.model_problem("anthropic/claude-sonnet-5")
		self.assertEqual(
			[f"{p['provider']}/{p['model']}" for p in picker],
			["anthropic/claude-opus-5", "anthropic/claude-sonnet-5"],
		)
		self.assertEqual([m["ref"] for m in offered], [f"{p['provider']}/{p['model']}" for p in picker])
		self.assertEqual([m["label"] for m in offered], ["claude-opus-5", "Claude Sonnet 5"])
		self.assertEqual([m["is_default"] for m in offered], [True, False])
		self.assertIsNone(problem)

	def test_no_pool_falls_back_to_the_subscription_allowlist_like_chat(self):
		from jarvis.chat import api as chat_api

		with (
			patch.object(frappe, "get_single", return_value=self.settings([], "anthropic")),
			patch.object(chat_api, "_SUBSCRIPTION_MODELS", {"anthropic": ["m-a", "m-b"]}),
		):
			self.assertEqual([m["ref"] for m in card.models_offered()], ["anthropic/m-a", "anthropic/m-b"])

	def test_unreadable_list_offers_nothing_and_refuses_a_pick(self):
		from jarvis.chat import api as chat_api

		with patch.object(chat_api, "chat_picker_models", side_effect=RuntimeError("down")):
			self.assertEqual(card.models_offered(), [])
			self.assertIsNotNone(card.model_problem("anthropic/claude-sonnet-5"))


class AgentCardCase(UserAgentCase):
	def setUp(self):
		super().setUp()
		self._start(patch("jarvis.chat.user_agent_scheduler.entitlement_code", return_value=None))
		self.pool = self._start(
			patch(
				POOL,
				return_value=[
					{"provider": "openai-codex", "model": "gpt-5.1"},
					{"provider": "anthropic", "model": "claude-sonnet-5"},
				],
			)
		)
		self._start(patch("jarvis.chat.user_agents.browser_switch_on", return_value=True))
		self.wipe_fixtures()

	def tearDown(self):
		frappe.set_user("Administrator")
		_agent_run_ctx.clear_session_key()
		self.wipe_fixtures()
		super().tearDown()

	def wipe_fixtures(self):
		"""Rows these tests make; the test class does not roll back between tests."""
		frappe.set_user("Administrator")
		frappe.db.delete(DOCTYPE)
		frappe.db.delete("Jarvis User Agent App")
		frappe.db.delete("Jarvis User Agent Skill")
		for name in frappe.get_all(CONNECTOR, filters={"key": ["like", "af%"]}, pluck="name"):
			frappe.delete_doc(CONNECTOR, name, force=True, ignore_permissions=True)
		for name in frappe.get_all(SKILL, filters={"skill_name": "gst-check"}, pluck="name"):
			frappe.delete_doc(SKILL, name, force=True, ignore_permissions=True)

	def connector(self, key="afgithub", actions=("list_repos", "create_issue"), scope="Shared", owner=None):
		with _as("Administrator"):
			doc = frappe.get_doc(
				{
					"doctype": CONNECTOR,
					"key": key,
					"label": f"AF {key}",
					"scope": scope,
					"enabled": 1,
					"base_url": "https://example.invalid/mcp",
					"allowed_actions": [{"action": a, "allowed": 1} for a in actions],
				}
			).insert()
			if owner:
				frappe.db.set_value(CONNECTOR, doc.name, "owner", owner, update_modified=False)
		return doc.name

	def skill(self, slug="gst-check", owner=OWNER):
		with _as(owner):
			doc = frappe.get_doc(
				{
					"doctype": SKILL,
					"skill_name": slug,
					"description": "Checks a GST return.",
					"instructions": "Check it.",
					"scope": "User",
					"enabled": 1,
				}
			)
			doc.insert()
		return doc.name

	def api(self, fn, user=OWNER, *args, **kwargs):
		with _as(user):
			return data(fn(*args, **kwargs))

	def agent_doc(self, name):
		return frappe.get_doc(DOCTYPE, name)


class TestAgentCard(AgentCardCase):
	def test_create_agent_minimal(self):
		dto = self.api(api_agents.create_agent, OWNER, "Helper", "star", "#112233")
		# A new agent is on at once and has the one level (Amendments 21: the core 12 tools).
		self.assertTrue(dto["enabled"])
		self.assertEqual(dto["visibility"], "Private")
		self.assertEqual(dto["ability"], "change")
		self.assertEqual(dto["tools"], user_agents.ability_tools({"ability_level": user_agents.LEVEL_CHANGE}))
		self.assertEqual(dto["avatar"], {"shape": "star", "color": "#112233"})
		self.assertEqual(
			dto["instructions"],
			"You are Helper. Help the person who uses you with their work in Jarvis.",
		)
		self.assertTrue(dto["is_owner"] and dto["can_edit"])

	def test_create_agent_defaults_and_limit(self):
		dto = self.api(api_agents.create_agent, OWNER, "Plain")
		self.assertEqual(dto["avatar"]["shape"], "circle")
		for i in range(user_agents.MAX_PER_OWNER - 1):
			self.api(api_agents.create_agent, OWNER, f"More {i}")
		with _as(OWNER), self.assertRaises(frappe.ValidationError):
			api_agents.create_agent("One too many")

	def test_enable_with_brief_syncs(self):
		dto = self.api(api_agents.create_agent, OWNER, "Helper")
		self.sync.reset_mock()
		out = self.api(
			api_agents.update_agent,
			OWNER,
			dto["name"],
			instructions="Answer from the stock report.",
			enabled=1,
		)
		self.assertTrue(out["enabled"])
		self.assertEqual(out["sync"]["status"], "Pending")
		self.sync.assert_called()

	def test_update_agent_accepts_only_the_listed_keys(self):
		agent = self.make_agent()
		for key in ("allow_shell", "owner", "visibility", "agent_id", "sync_status", "telegram_bot_username"):
			with self.subTest(key=key), _as(OWNER), self.assertRaises(frappe.ValidationError):
				api_agents.update_agent(agent.name, **{key: 1})
		# The transport key frappe adds to a real request is not a field.
		out = self.api(
			api_agents.update_agent, OWNER, agent.name, cmd="jarvis.agents.api_agents.update_agent"
		)
		self.assertEqual(out["name"], agent.name)

	def test_company_notes_are_saved_by_the_owner_and_read_back_by_the_owner_only(self):
		# TPL-1 notes, editable from the settings (DTO key ``company_notes``).
		agent = self.make_agent()
		out = self.api(api_agents.update_agent, OWNER, agent.name, company_notes="  We sell in INR only. ")
		self.assertEqual(out["company_notes"], "We sell in INR only.")
		self.assertEqual(frappe.db.get_value(DOCTYPE, agent.name, "company_notes"), "We sell in INR only.")
		self.assertEqual(
			self.api(api_agents.get_agent, OWNER, agent.name)["company_notes"], "We sell in INR only."
		)
		self.share(agent, ("User", OTHER))
		self.assertEqual(self.api(api_agents.get_agent, OTHER, agent.name)["company_notes"], "")
		cleared = self.api(api_agents.update_agent, OWNER, agent.name, company_notes=None)
		self.assertEqual(cleared["company_notes"], "")

	def test_company_notes_keep_their_cap_and_must_be_text(self):
		from jarvis.chat import agent_persona

		agent = self.make_agent()
		fits = "n" * agent_persona.COMPANY_NOTES_CAP
		self.assertEqual(
			len(self.api(api_agents.update_agent, OWNER, agent.name, company_notes=fits)["company_notes"]),
			agent_persona.COMPANY_NOTES_CAP,
		)
		for bad in (fits + "n", ["a list"], 12):
			with self.subTest(bad=type(bad).__name__), _as(OWNER), self.assertRaises(frappe.ValidationError):
				api_agents.update_agent(agent.name, company_notes=bad)
		self.assertEqual(frappe.db.get_value(DOCTYPE, agent.name, "company_notes"), fits)

	def test_non_owner_cannot_update(self):
		agent = self.make_agent()
		self.share(agent, ("User", OTHER))
		with _as(OTHER), self.assertRaises(frappe.PermissionError):
			api_agents.update_agent(agent.name, instructions="Mine now.")
		with _as(OTHER), self.assertRaises(frappe.PermissionError):
			api_agents.delete_agent(agent.name)
		with _as(OTHER), self.assertRaises(frappe.PermissionError):
			api_agents.set_access(agent.name, "Private", [])

	def test_delete_agent_deletes_the_owners_own_routines(self):
		agent = self.make_agent()
		routine = frappe.get_doc(
			{"doctype": "Jarvis Routine", "agent": agent.name, "routine_owner": OWNER, "title": "Mine"}
		).insert(ignore_permissions=True)
		with _as(OWNER):
			api_agents.delete_agent(agent.name)
		self.assertFalse(frappe.db.exists(DOCTYPE, agent.name))
		self.assertFalse(frappe.db.exists("Jarvis Routine", routine.name))

	def test_delete_agent_by_owner(self):
		agent = self.make_agent()
		self.assertEqual(self.api(api_agents.delete_agent, OWNER, agent.name), {"name": agent.name})
		self.assertFalse(frappe.db.exists(DOCTYPE, agent.name))

	def share(self, agent, *principals):
		with _as(OWNER):
			out = api_agents.set_access(
				agent.name,
				"Shared",
				[{"type": t, "principal": p} for t, p in principals],
			)
		return data(out)

	def test_set_access_shares_and_unshares(self):
		agent = self.make_agent()
		dto = self.share(agent, ("User", OTHER))
		self.assertEqual(dto["visibility"], "Shared")
		self.assertEqual(dto["access"], [{"type": "User", "principal": OTHER}])
		dto = self.api(api_agents.set_access, OWNER, agent.name, "Private", [])
		self.assertEqual((dto["visibility"], dto["access"]), ("Private", []))

	def test_set_access_refuses_guest_all_and_administrator(self):
		agent = self.make_agent()
		for who in ("Guest", "All", "Administrator"):
			with self.subTest(who=who), _as(OWNER), self.assertRaises(frappe.PermissionError):
				api_agents.set_access(agent.name, "Shared", [{"type": "Role", "principal": who}])

	def test_share_refused_while_shell_or_browser_on(self):
		for field, extra in (("allow_shell", {}), ("allow_browser", {"browser_sites": "example.com"})):
			with self.subTest(field=field):
				agent = self.make_agent(**{field: 1}, **extra)
				with _as(OWNER), self.assertRaises(frappe.PermissionError) as raised:
					api_agents.set_access(agent.name, "Shared", [{"type": "User", "principal": OTHER}])
				self.assertIn("cannot be shared", str(raised.exception))
				frappe.db.delete(DOCTYPE, {"name": agent.name})

	def test_shell_or_browser_refused_while_shared(self):
		agent = self.make_agent()
		self.share(agent, ("User", OTHER))
		with _as(OWNER), self.assertRaises(frappe.PermissionError) as raised:
			user_agents_api.update_user_agent(agent.name, allow_shell=1)
		self.assertIn("cannot be shared", str(raised.exception))
		with _as(OWNER), self.assertRaises(frappe.PermissionError) as raised:
			user_agents_api.update_user_agent(agent.name, allow_browser=1, browser_sites="example.com")
		self.assertIn("cannot be shared", str(raised.exception))

	def test_shared_user_sees_agent_in_list_with_can_edit_false(self):
		agent = self.make_agent(schedule_prompt="Owner's private prompt")
		self.share(agent, ("User", OTHER))
		rows = self.api(api_agents.list_agents, OTHER)
		self.assertEqual([r["name"] for r in rows], [agent.name])
		row = rows[0]
		self.assertFalse(row["can_edit"])
		self.assertFalse(row["is_owner"])
		# Owner-only data keeps its keys and loses its values.
		self.assertEqual(row["access"], [])
		self.assertEqual(row["schedule"]["prompt"], "")
		self.assertIsNone(row["schedule"]["next_run_at"])
		self.assertEqual(row["browser"]["sites"], [])
		self.assertIsNone(row["last_run"]["conversation"])
		owner_rows = self.api(api_agents.list_agents, OWNER)
		self.assertTrue(owner_rows[0]["can_edit"])
		self.assertEqual(owner_rows[0]["schedule"]["prompt"], "Owner's private prompt")
		self.assertEqual(self.api(api_agents.list_agents, THIRD_USER()), [])

	def test_list_agents_never_shows_a_disabled_shared_agent_or_an_unshare(self):
		agent = self.make_agent()
		self.share(agent, ("User", OTHER))
		self.api(api_agents.set_access, OWNER, agent.name, "Private", [])
		self.assertEqual(self.api(api_agents.list_agents, OTHER), [])

	def test_get_agent_gives_a_shared_user_the_brief_and_tools_read_only(self):
		agent = self.make_agent(instructions="Be brief about invoices.", tools_json='["get_list"]')
		self.share(agent, ("User", OTHER))
		dto = self.api(api_agents.get_agent, OTHER, agent.name)
		self.assertEqual(dto["instructions"], "Be brief about invoices.")
		self.assertEqual(dto["tools"], ["get_list", "propose_routine", "save_routine"])
		self.assertFalse(dto["can_edit"])
		with _as(THIRD_USER()), self.assertRaises(frappe.PermissionError):
			api_agents.get_agent(agent.name)

	def test_no_dto_carries_the_telegram_token(self):
		agent = self.make_agent()
		out = self.api(
			api_agents.update_agent, OWNER, agent.name, telegram_enabled=1, telegram_bot_token=TOKEN
		)
		# A new token clears the stored bot name; the first start_channel_link fills it again.
		frappe.db.set_value(DOCTYPE, agent.name, "telegram_bot_username", "af_bot")
		self.assertNotIn(TOKEN, json.dumps(out, default=str))
		dto = self.api(api_agents.get_agent, OWNER, agent.name)
		self.assertNotIn(TOKEN, json.dumps(dto, default=str))
		self.assertEqual(dto["telegram"]["bot_username"], "af_bot")
		self.assertTrue(dto["telegram"]["enabled"])
		self.assertFalse(dto["telegram"]["linked"])
		listed = json.dumps(self.api(api_agents.list_agents, OWNER), default=str)
		self.assertNotIn(TOKEN, listed)

	def test_routines_count_and_linked_are_the_callers_own(self):
		agent = self.make_agent()
		self.share(agent, ("User", OTHER))
		frappe.get_doc(
			{"doctype": "Jarvis Routine", "agent": agent.name, "routine_owner": OWNER, "title": "Mine"}
		).insert(ignore_permissions=True)
		self.assertEqual(self.api(api_agents.get_agent, OWNER, agent.name)["routines_count"], 1)
		self.assertEqual(self.api(api_agents.get_agent, OTHER, agent.name)["routines_count"], 0)

	def test_routines_right_counts_only_the_on_routines_marked_right_and_only_for_the_owner(self):
		agent = self.make_agent()
		self.share(agent, ("User", OTHER))
		practice = {
			"routines": [
				{"routine": "R1", "enabled": True, "verdict": "right"},
				{"routine": "R2", "enabled": True, "verdict": "wrong"},
				{"routine": "R3", "enabled": False, "verdict": "right"},
			]
		}
		frappe.db.set_value("Jarvis User Agent", agent.name, "practice_json", json.dumps(practice))
		mine = self.api(api_agents.get_agent, OWNER, agent.name)
		self.assertEqual((mine["routines_on"], mine["routines_right"]), (2, 1))
		theirs = self.api(api_agents.get_agent, OTHER, agent.name)
		self.assertEqual((theirs["routines_on"], theirs["routines_right"]), (0, 0))

	def test_telegram_linked_follows_the_active_link_of_the_caller(self):
		agent = self.make_agent()
		self.share(agent, ("User", OTHER))
		frappe.get_doc(
			{
				"doctype": "Jarvis Channel Link",
				"channel": "telegram",
				"account": agent.agent_id,
				"sender_id": "5550001",
				"user": OWNER,
				"status": "active",
			}
		).insert(ignore_permissions=True)
		from jarvis.agents import channels

		self.assertTrue(channels.is_linked(agent.agent_id, OWNER))
		self.assertTrue(self.api(api_agents.get_agent, OWNER, agent.name)["telegram"]["linked"])
		self.assertFalse(self.api(api_agents.get_agent, OTHER, agent.name)["telegram"]["linked"])
		listed = {a["name"]: a for a in self.api(api_agents.list_agents, OWNER)}
		self.assertTrue(listed[agent.name]["telegram"]["linked"])

	# model

	def test_list_models_comes_from_the_pool(self):
		models = self.api(api_agents.list_models, OWNER)
		self.assertEqual(
			[(m["ref"], m["is_default"]) for m in models],
			[("openai-codex/gpt-5.1", True), ("anthropic/claude-sonnet-5", False)],
		)
		self.assertTrue(all(m["label"] for m in models))

	def test_list_models_is_empty_when_the_pool_cannot_be_read(self):
		from jarvis.triggers.llm_task_client import LLMTaskError

		self.pool.side_effect = LLMTaskError("down")
		self.assertEqual(self.api(api_agents.list_models, OWNER), [])

	def test_model_ref_outside_pool_refused(self):
		agent = self.make_agent()
		with _as(OWNER), self.assertRaises(frappe.ValidationError) as raised:
			api_agents.update_agent(agent.name, model_ref="openai/gpt-9")
		self.assertIn("not available", str(raised.exception))
		out = self.api(api_agents.update_agent, OWNER, agent.name, model_ref="anthropic/claude-sonnet-5")
		self.assertEqual(out["model_ref"], "anthropic/claude-sonnet-5")
		out = self.api(api_agents.update_agent, OWNER, agent.name, model_ref="")
		self.assertEqual(out["model_ref"], "")

	def test_thinking_level_is_stored_and_never_marks_a_sync(self):
		agent = self.make_agent()
		out = self.api(api_agents.update_agent, OWNER, agent.name, thinking_level="high")
		self.assertEqual(out["thinking_level"], "high")
		self.assertEqual(frappe.db.get_value(DOCTYPE, agent.name, "thinking_level"), "high")
		self.assertEqual(frappe.db.get_value(DOCTYPE, agent.name, "sync_status"), "Synced")
		with _as(OWNER), self.assertRaises(frappe.ValidationError) as raised:
			api_agents.update_agent(agent.name, thinking_level="max")
		self.assertIn("Choose Low, Medium or High.", str(raised.exception))

	def test_turn_effort_is_the_chat_pick_then_the_agents(self):
		agent = self.make_agent(thinking_level="low")
		bound = frappe._dict(user_agent=agent.agent_id, thinking_override="")
		self.assertEqual(turn_handler._turn_thinking(bound), "low")
		bound.thinking_override = "high"
		self.assertEqual(turn_handler._turn_thinking(bound), "high")
		self.assertIsNone(turn_handler._turn_thinking(frappe._dict(thinking_override="")))

	def test_model_ref_refused_when_the_pool_cannot_be_read(self):
		from jarvis.triggers.llm_task_client import LLMTaskError

		agent = self.make_agent()
		self.pool.side_effect = LLMTaskError("down")
		with _as(OWNER), self.assertRaises(frappe.ValidationError):
			api_agents.update_agent(agent.name, model_ref="anthropic/claude-sonnet-5")

	def test_saving_without_a_model_change_does_not_ask_the_pool(self):
		agent = self.make_agent()
		self.pool.reset_mock()
		self.api(api_agents.update_agent, OWNER, agent.name, instructions="New brief.")
		self.pool.assert_not_called()

	# tools

	def test_update_agent_sets_tools(self):
		agent = self.make_agent()
		out = self.api(api_agents.update_agent, OWNER, agent.name, tools=["get_list", "jarvis__get_doc"])
		self.assertEqual(sorted(out["tools"]), ["get_doc", "get_list", "propose_routine", "save_routine"])
		with _as(OWNER), self.assertRaises(frappe.ValidationError):
			api_agents.update_agent(agent.name, tools=["delete_doc_that_does_not_exist"])

	# connector actions

	def test_list_connector_actions_for_pick(self):
		conn = self.connector()
		rows = self.api(api_agents.list_connector_actions_for_pick, OWNER)
		mine = [r for r in rows if r["connector"] == conn]
		self.assertEqual(sorted(r["action"] for r in mine), ["create_issue", "list_repos"])
		self.assertEqual(mine[0]["connector_label"], "AF afgithub")
		self.assertTrue(mine[0]["action_label"])

	def test_pick_list_hides_another_users_personal_connector(self):
		hidden = self.connector("afnotes", ("read",), scope="Personal", owner=OTHER)
		rows = self.api(api_agents.list_connector_actions_for_pick, OWNER)
		self.assertNotIn(hidden, {r["connector"] for r in rows})

	def test_update_agent_sets_connector_actions(self):
		conn = self.connector()
		agent = self.make_agent()
		out = self.api(
			api_agents.update_agent,
			OWNER,
			agent.name,
			connector_actions=[{"connector": conn, "action": "list_repos"}],
		)
		self.assertEqual(out["connector_actions"], [{"connector": conn, "action": "list_repos"}])

	def test_connector_action_not_allowed_on_connector_refused(self):
		conn = self.connector(actions=("list_repos",))
		with_off = self.connector("afgitlab", ("read",))
		frappe.db.set_value("Jarvis Connector Action", {"parent": with_off, "action": "read"}, "allowed", 0)
		agent = self.make_agent()
		for connector, action in ((conn, "nope"), (with_off, "read")):
			with self.subTest(action=action), _as(OWNER), self.assertRaises(frappe.ValidationError):
				api_agents.update_agent(
					agent.name, connector_actions=[{"connector": connector, "action": action}]
				)

	def test_owner_cannot_give_a_connector_they_cannot_see(self):
		hidden = self.connector("afnotes", ("read",), scope="Personal", owner=OTHER)
		agent = self.make_agent()
		with _as(OWNER), self.assertRaises(frappe.PermissionError):
			api_agents.update_agent(agent.name, connector_actions=[{"connector": hidden, "action": "read"}])

	def test_unchanged_action_rows_are_not_rechecked(self):
		conn = self.connector()
		agent = self.make_agent()
		self.api(
			api_agents.update_agent,
			OWNER,
			agent.name,
			connector_actions=[{"connector": conn, "action": "list_repos"}],
		)
		frappe.db.set_value("Jarvis Connector Action", {"parent": conn, "action": "list_repos"}, "allowed", 0)
		out = self.api(api_agents.update_agent, OWNER, agent.name, instructions="Edited later.")
		self.assertEqual(len(out["connector_actions"]), 1)

	# skills

	def test_list_skills_for_pick(self):
		self.skill("gst-check")
		rows = self.api(api_agents.list_skills_for_pick, OWNER)
		mine = [r for r in rows if r["name"] == "gst-check"]
		self.assertEqual(mine[0]["description"], "Checks a GST return.")
		self.assertEqual(self.api(api_agents.list_skills_for_pick, OTHER), [])

	def test_skill_not_on_site_refused(self):
		agent = self.make_agent()
		with _as(OWNER), self.assertRaises(frappe.ValidationError) as raised:
			api_agents.update_agent(agent.name, skills=["no-such-skill"])
		self.assertIn("no-such-skill", str(raised.exception))
		self.skill("gst-check")
		out = self.api(api_agents.update_agent, OWNER, agent.name, skills=["gst-check"])
		self.assertEqual(out["skills"], [{"name": "gst-check", "description": "Checks a GST return."}])

	def test_a_plain_name_copies_the_skill_text_once(self):
		docname = self.skill("gst-check")
		agent = self.make_agent()
		self.api(api_agents.update_agent, OWNER, agent.name, skills=["gst-check"])
		row = self.agent_doc(agent.name).own_skills[0]
		self.assertEqual((row.body, row.copied_from), ("Check it.", docname))
		frappe.db.set_value(SKILL, docname, "instructions", "Changed later.")
		self.api(api_agents.update_agent, OWNER, agent.name, skills=["gst-check"])
		self.assertEqual(self.agent_doc(agent.name).own_skills[0].body, "Check it.")

	def test_a_colleagues_skill_cannot_be_copied(self):
		self.skill("gst-check", owner=OWNER)
		agent = self.make_agent(owner=OTHER)
		with _as(OTHER), self.assertRaises(frappe.ValidationError):
			api_agents.update_agent(agent.name, skills=["gst-check"])

	def test_an_object_skill_is_stored_as_written(self):
		agent = self.make_agent()
		item = {
			"name": "Late Fee",
			"description": "Wording for a late fee.",
			"body": "# Late fee\nBe polite.",
		}
		out = self.api(api_agents.update_agent, OWNER, agent.name, skills=[item])
		self.assertEqual(out["skills"], [{"name": "late-fee", "description": item["description"]}])
		self.assertEqual(self.agent_doc(agent.name).own_skills[0].body, item["body"])

	# sync

	def test_sync_entry_carries_model(self):
		agent = self.make_agent(model_ref="anthropic/claude-sonnet-5")
		entry = self.entry(agent.name)
		self.assertEqual(entry["model"], "anthropic/claude-sonnet-5")

	def test_sync_entry_without_model_or_skills_has_no_such_keys(self):
		agent = self.make_agent()
		entry = self.entry(agent.name)
		self.assertNotIn("model", entry)
		self.assertNotIn("skills", entry)
		self.assertNotIn("skill_files", entry)

	def test_sync_entry_carries_skills(self):
		self.skill("gst-check")
		agent = self.make_agent(
			own_skills=[{"skill_name": "gst-check", "description": "Checks a return.", "body": "Check it."}]
		)
		entry = self.entry(agent.name)
		self.assertEqual(entry["skills"], ["own-gst-check"])
		self.assertEqual(
			entry["skill_files"],
			[{"slug": "own-gst-check", "description": "Checks a return.", "body": "Check it."}],
		)
		self.assertIn(agent_persona.SKILLS_LINE, entry["body"])

	def test_sync_entry_without_skills_has_no_skill_keys_or_line(self):
		entry = self.entry(self.make_agent().name)
		self.assertNotIn("skill_files", entry)
		self.assertNotIn("SKILL.md", entry["body"])

	def test_model_and_skills_changes_mark_the_agent_pending(self):
		self.skill("gst-check")
		agent = self.make_agent()
		for kwargs in ({"model_ref": "anthropic/claude-sonnet-5"}, {"skills": ["gst-check"]}):
			with self.subTest(kwargs=kwargs):
				frappe.db.set_value(DOCTYPE, agent.name, "sync_status", "Synced")
				out = self.api(api_agents.update_agent, OWNER, agent.name, **kwargs)
				self.assertEqual(out["sync"]["status"], "Pending")

	def entry(self, name):
		agent_id = frappe.db.get_value(DOCTYPE, name, "agent_id")
		return next(e for e in user_agent_sync.build_payload() if e["id"] == agent_id)

	# limits and share targets

	def test_get_agent_limits(self):
		limits = self.api(api_agents.get_agent_limits, OWNER)
		self.assertEqual(
			limits,
			{
				"feature_enabled": True,
				"can_create": True,
				"owned": 0,
				"max_per_owner": user_agents.MAX_PER_OWNER,
				# No computer settings in site config here: the site does not offer it.
				"computer_available": False,
				"logins_available": False,
			},
		)
		for i in range(user_agents.MAX_PER_OWNER):
			self.make_agent(agent_name=f"A{i}")
		limits = self.api(api_agents.get_agent_limits, OWNER)
		self.assertEqual((limits["owned"], limits["can_create"]), (user_agents.MAX_PER_OWNER, False))
		self.flag(False)
		limits = self.api(api_agents.get_agent_limits, OWNER)
		self.assertEqual((limits["feature_enabled"], limits["can_create"]), (False, False))

	def test_search_share_targets(self):
		self.make_agent()
		rows = self.api(api_agents.search_share_targets, OWNER, "ua-oth")
		self.assertIn({"type": "User", "principal": OTHER, "label": rows[0]["label"]}, rows)
		self.assertTrue(all(r["principal"] not in ("Guest", "All", "Administrator") for r in rows))
		roles = self.api(api_agents.search_share_targets, OWNER, "Jarvis User")
		self.assertIn("Jarvis User", {r["principal"] for r in roles if r["type"] == "Role"})
		everyone = self.api(api_agents.search_share_targets, OWNER, "")
		self.assertFalse({"Guest", "All", "Administrator"} & {r["principal"] for r in everyone})
		self.assertLessEqual(len(self.api(api_agents.search_share_targets, OWNER, "", 3)), 3)

	def test_search_share_targets_needs_an_agent_of_your_own(self):
		with _as(OTHER), self.assertRaises(frappe.PermissionError):
			api_agents.search_share_targets("ua")

	def test_endpoints_refuse_while_the_feature_is_off(self):
		agent = self.make_agent()
		self.flag(False)
		self.assertEqual(self.api(api_agents.list_agents, OWNER), [])
		with _as(OWNER), self.assertRaises(frappe.PermissionError):
			api_agents.get_agent(agent.name)
		with _as(OWNER), self.assertRaises(frappe.PermissionError):
			api_agents.create_agent("Nope")

	def test_endpoints_refuse_inside_a_tool_call(self):
		agent = self.make_agent()
		from jarvis.tools import registry

		with patch.object(registry, "in_tool_dispatch", return_value=True), _as(OWNER):
			with self.assertRaises(frappe.PermissionError):
				api_agents.update_agent(agent.name, instructions="From a chat.")


def THIRD_USER():
	from jarvis.tests.test_part3_security import _ensure_user

	_ensure_user(THIRD, ["Jarvis User"])
	return THIRD


class TestAgentConnectorGate(AgentCardCase):
	def setUp(self):
		super().setUp()
		self.conn = self.connector(actions=("list_repos", "create_issue"))
		self.agent = self.make_agent(
			connector_actions=[{"connector": self.conn, "action": "list_repos"}],
		)
		self.execute = self._start(patch.object(broker, "_execute", return_value={"content": []}))
		frappe.set_user(OWNER)

	def web(self):
		return WEB_KEY.format(self.agent.agent_id)

	def test_broker_refuses_unpicked_action_in_agent_session(self):
		_agent_run_ctx.set_session_key(self.web())
		out = broker.call("afgithub", "create_issue", {})
		self.assertEqual(out["ok"], False)
		self.assertEqual(out["error"]["code"], "action_not_on_agent")
		self.assertIn("create_issue", out["error"]["message"])
		self.execute.assert_not_called()

	def test_broker_lets_a_picked_action_through(self):
		_agent_run_ctx.set_session_key(self.web())
		self.assertTrue(broker.call("afgithub", "list_repos", {})["ok"])
		self.execute.assert_called_once()

	def test_telegram_session_is_checked_too(self):
		_agent_run_ctx.set_session_key(TELEGRAM_KEY.format(self.agent.agent_id))
		self.assertEqual(broker.call("afgithub", "create_issue", {})["error"]["code"], "action_not_on_agent")
		self.assertTrue(broker.call("afgithub", "list_repos", {})["ok"])

	def test_non_agent_sessions_are_unchanged(self):
		for key in (None, "agent:main:dashboard:jarvis-chat-x-1", "agent:agent-ap-bot:dashboard:x"):
			with self.subTest(key=key):
				_agent_run_ctx.set_session_key(key)
				self.assertTrue(broker.call("afgithub", "create_issue", {})["ok"])

	def test_an_agent_with_no_connector_actions_refuses_every_call(self):
		bare = self.make_agent(agent_name="Bare")
		_agent_run_ctx.set_session_key(WEB_KEY.format(bare.agent_id))
		self.assertEqual(broker.call("afgithub", "list_repos", {})["error"]["code"], "action_not_on_agent")

	def test_malformed_or_deleted_agent_keys_fail_closed(self):
		for key in ("agent:agent-u-zzzz:dashboard:x", "agent:agent-u-0123456789:dashboard:x"):
			with self.subTest(key=key):
				_agent_run_ctx.set_session_key(key)
				self.assertFalse(broker.call("afgithub", "list_repos", {})["ok"])

	def test_precheck_refuses_before_a_card_is_parked(self):
		_agent_run_ctx.set_session_key(self.web())
		frappe.db.set_value(CONNECTOR, self.conn, {"last_test_status": "Passed", "tools_cache": "[]"})
		denied = broker.precheck("afgithub", "create_issue", {})
		self.assertEqual(denied["error"]["code"], "action_not_on_agent")
		self.assertIsNone(broker.precheck("afgithub", "list_repos", {}))

	def test_routine_run_is_checked_against_its_agent(self):
		frappe.flags.in_agent_routine = True
		frappe.flags.agent_routine_agent = self.agent.name
		self.addCleanup(
			lambda: (
				setattr(frappe.flags, "in_agent_routine", None),
				setattr(frappe.flags, "agent_routine_agent", None),
			)
		)
		self.assertEqual(broker.call("afgithub", "create_issue", {})["error"]["code"], "action_not_on_agent")
		self.assertTrue(broker.call("afgithub", "list_repos", {})["ok"])

	def test_routine_run_without_a_known_agent_fails_closed(self):
		frappe.flags.in_agent_routine = True
		frappe.flags.agent_routine_agent = None
		self.addCleanup(lambda: setattr(frappe.flags, "in_agent_routine", None))
		self.assertFalse(broker.call("afgithub", "list_repos", {})["ok"])

	def test_the_shared_users_own_personal_connector_does_not_widen_the_list(self):
		mine = self.connector("afgithub", ("create_issue",), scope="Personal", owner=OTHER)
		self.assertTrue(mine)
		frappe.set_user(OTHER)
		_agent_run_ctx.set_session_key(self.web())
		self.assertEqual(broker.call("afgithub", "create_issue", {})["error"]["code"], "action_not_on_agent")
