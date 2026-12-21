"""Each agent has its own app list, one tick per app (M-098, Amendments 34).

A new agent has no app and no app tools; a newly connected app goes to no agent by itself.
An agent may use a connector only when its key is on the list (call, precheck and confirm),
and refuses any other app in one plain sentence. A shared person needs the app on the list
AND their own (or the company's) connection. A legacy Custom agent keeps its own picks. The
listing and the per-turn line name only the agent's apps. The owner adds an app on a card from
the chat and takes one off at once. Fakes only: no app is ever called.
"""

from __future__ import annotations

from unittest.mock import patch

import frappe

from jarvis.agents import agent_apps, api_agents, self_settings
from jarvis.chat import connected_apps, turn_handler, user_agents
from jarvis.connectors import broker
from jarvis.patches import v2_36_agents_app_list
from jarvis.tests._user_agent_helpers import DOCTYPE, OTHER, OWNER, _as
from jarvis.tests.test_agents_abilities import CHANGE, READ, AbilityCase
from jarvis.tests.test_agents_card import WEB_KEY
from jarvis.tests.test_agents_self_settings import SettingsCase
from jarvis.tools import _agent_run_ctx
from jarvis.tools.list_connector_actions import list_connector_actions

APP_TOOLS = set(user_agents._CONNECTOR_TOOLS)
SHARED = {"visibility": "Shared", "access": [{"principal_type": "User", "principal": OTHER}]}


def refusal(label: str) -> str:
	return f"{label} is not set up for this agent. Its owner can add it, from this chat or in its settings."


def tools_of(name: str) -> set:
	return set(user_agents.effective_tools(frappe.db.get_value(DOCTYPE, name, "*", as_dict=True)))


class AppListCase(AbilityCase):
	def setUp(self):
		super().setUp()
		frappe.db.delete(agent_apps.CHILD)
		self.addCleanup(lambda: frappe.db.delete(agent_apps.CHILD))
		self.conn = self.connector_with_flags("afapps")
		self.other_conn = self.connector_with_flags("afother")
		self.execute = self._start(patch.object(broker, "_execute", return_value={"content": []}))

	def with_apps(self, *keys, level=CHANGE, **values):
		return self.level_agent(level, apps=[{"app_key": k} for k in keys], **values)

	def call_as(self, user, agent, key, action):
		_agent_run_ctx.set_session_key(WEB_KEY.format(agent.agent_id))
		with _as(user):
			return broker.call(key, action, {})

	def precheck_as(self, user, agent, key, action):
		_agent_run_ctx.set_session_key(WEB_KEY.format(agent.agent_id))
		with _as(user):
			return broker.precheck(key, action, {})


class TestANewAgentHasNoApp(AppListCase):
	def test_create_agent_gives_no_app_and_no_app_tools(self):
		dto = self.api(api_agents.create_agent, OWNER, "Fresh")
		self.assertEqual(dto["apps"], [])
		self.assertFalse(dto["apps_enabled"])
		self.assertFalse(APP_TOOLS & set(dto["tools"]))
		self.assertFalse(APP_TOOLS & tools_of(dto["name"]))
		self.assertNotIn("Use your connected apps", dto["abilities"])

	def test_a_new_agent_refuses_every_app_with_the_plain_sentence(self):
		agent = self.level_agent(CHANGE)
		out = self.call_as(OWNER, agent, "afapps", "list_repos")
		self.assertEqual(out["error"], {"code": "app_not_on_agent", "message": refusal("AF afapps")})
		self.execute.assert_not_called()

	def test_a_newly_connected_app_is_on_no_agent(self):
		agent = self.with_apps("afapps")
		self.connector_with_flags("afnew")
		self.assertEqual(agent_apps.keys(agent.name), ["afapps"])
		out = self.call_as(OWNER, agent, "afnew", "list_repos")
		self.assertEqual(out["error"]["message"], refusal("AF afnew"))
		self.execute.assert_not_called()


class TestOnlyListedApps(AppListCase):
	def test_a_listed_app_works_and_gives_the_two_tools(self):
		agent = self.with_apps("afapps")
		self.assertTrue(APP_TOOLS <= tools_of(agent.name))
		self.assertTrue(self.call_as(OWNER, agent, "afapps", "list_repos")["ok"])
		self.assertIsNone(self.precheck_as(OWNER, agent, "afapps", "create_issue"))
		with _as(OWNER):
			self.assertIsNone(broker.confirm_denial(agent.name, OWNER, "afapps", "create_issue"))

	def test_an_unlisted_app_is_refused_on_call_precheck_and_confirm(self):
		agent = self.with_apps("afapps")
		want = {"ok": False, "error": {"code": "app_not_on_agent", "message": refusal("AF afother")}}
		self.assertEqual(self.call_as(OWNER, agent, "afother", "list_repos"), want)
		self.assertEqual(self.precheck_as(OWNER, agent, "afother", "create_issue"), want)
		_agent_run_ctx.clear_session_key()
		with _as(OWNER):
			self.assertEqual(broker.confirm_denial(agent.name, OWNER, "afother", "create_issue"), want)
		self.execute.assert_not_called()

	def test_a_stored_read_only_agent_follows_its_list_too(self):
		agent = self.with_apps("afapps", level=READ)
		self.assertTrue(self.call_as(OWNER, agent, "afapps", "list_repos")["ok"])
		self.assertEqual(
			self.call_as(OWNER, agent, "afother", "list_repos")["error"]["code"], "app_not_on_agent"
		)

	def test_a_routine_run_follows_the_list(self):
		agent = self.with_apps("afapps")
		_agent_run_ctx.clear_session_key()
		frappe.flags.in_agent_routine = True
		frappe.flags.agent_routine_agent = agent.name
		with _as(OWNER):
			self.assertTrue(broker.call("afapps", "list_repos", {})["ok"])
			self.assertEqual(broker.call("afother", "list_repos", {})["error"]["code"], "app_not_on_agent")

	def test_an_ordinary_chat_is_not_limited(self):
		_agent_run_ctx.clear_session_key()
		with _as(OWNER):
			self.assertTrue(broker.call("afother", "list_repos", {})["ok"])


class TestSharedPerson(AppListCase):
	def test_the_app_must_be_listed_and_the_person_must_have_their_own_connection(self):
		self.connector_with_flags("afmine", scope="Personal", owner=OWNER)
		agent = self.with_apps("afmine", "afapps", **SHARED)
		# no own row of afmine and no company one: never the owner's
		self.assertEqual(
			self.call_as(OTHER, agent, "afmine", "list_repos")["error"]["code"], "connector_not_found"
		)
		theirs = self.connector_with_flags("afmine", scope="Personal", owner=OTHER)
		self.assertTrue(self.call_as(OTHER, agent, "afmine", "list_repos")["ok"])
		self.assertEqual(self.execute.call_args.args[0].name, theirs)
		# the company's app on the list works for them too; one not on it does not
		self.assertTrue(self.call_as(OTHER, agent, "afapps", "list_repos")["ok"])
		self.assertEqual(
			self.call_as(OTHER, agent, "afother", "list_repos")["error"]["code"], "app_not_on_agent"
		)


class TestLegacyCustom(AppListCase):
	def test_a_custom_agent_keeps_its_picks_and_has_no_list(self):
		picked = self.make_agent(
			agent_name="Picked",
			enabled=1,
			connector_actions=[{"connector": self.conn, "action": "create_issue"}],
		)
		self.assertTrue(self.call_as(OWNER, picked, "afapps", "create_issue")["ok"])
		self.assertEqual(
			self.call_as(OWNER, picked, "afapps", "list_repos")["error"]["code"], "action_not_on_agent"
		)
		with self.assertRaises(frappe.ValidationError):
			self.api(api_agents.update_agent, OWNER, picked.name, apps=["afapps"])


class TestTheListOnTheCard(AppListCase):
	def test_the_owner_sets_the_list_and_the_dto_shows_it(self):
		agent = self.level_agent(CHANGE)
		self.sync.reset_mock()
		dto = self.api(api_agents.update_agent, OWNER, agent.name, apps=["afapps", {"key": "afother"}])
		self.assertEqual(
			dto["apps"], [{"key": "afapps", "label": "AF afapps"}, {"key": "afother", "label": "AF afother"}]
		)
		self.assertTrue(dto["apps_enabled"])
		self.assertTrue(APP_TOOLS <= set(dto["tools"]))
		self.assertTrue(self.sync.called, "the tool list changed: the runtime is pushed")
		self.assertEqual(
			frappe.db.get_value(agent_apps.CHILD, {"parent": agent.name, "app_key": "afapps"}, "added_by"),
			OWNER,
		)
		dto = self.api(api_agents.update_agent, OWNER, agent.name, apps=[])
		self.assertEqual((dto["apps"], dto["apps_enabled"]), ([], False))
		self.assertFalse(APP_TOOLS & set(dto["tools"]))

	def test_the_old_switch_is_accepted_and_ignored(self):
		agent = self.level_agent(CHANGE)
		dto = self.api(api_agents.update_agent, OWNER, agent.name, apps_enabled=1)
		self.assertFalse(dto["apps_enabled"])
		self.assertFalse(APP_TOOLS & tools_of(agent.name))

	def test_only_the_owner_changes_the_list(self):
		agent = self.with_apps("afapps", **SHARED)
		with self.assertRaises(frappe.PermissionError):
			self.api(api_agents.update_agent, OTHER, agent.name, apps=[])
		self.assertEqual(agent_apps.keys(agent.name), ["afapps"])
		# the person it is shared with still reads the list
		self.assertEqual(
			[a["key"] for a in self.api(api_agents.get_agent, OTHER, agent.name)["apps"]], ["afapps"]
		)

	def test_an_unknown_or_twice_listed_app_is_refused(self):
		agent = self.level_agent(CHANGE)
		self.connector_with_flags("afhidden", scope="Personal", owner=OTHER)
		for apps in (["afnope"], ["afhidden"], ["afapps", "afapps"]):
			with self.subTest(apps=apps), self.assertRaises(frappe.ValidationError):
				self.api(api_agents.update_agent, OWNER, agent.name, apps=apps)
		self.assertEqual(agent_apps.keys(agent.name), [])

	def test_list_my_apps_carries_the_key(self):
		out = self.api(api_agents.list_my_apps, OWNER)
		mine = [a for a in out["apps"] if a["key"] in ("afapps", "afother")]
		self.assertEqual(
			mine,
			[
				{"connector": self.conn, "key": "afapps", "label": "AF afapps", "connected": True},
				{"connector": self.other_conn, "key": "afother", "label": "AF afother", "connected": True},
			],
		)


class TestConnectCardGrant(AppListCase):
	"""Connecting from one agent's chat turns the app on for that agent only."""

	def grant(self, user, agent, key="afapps"):
		return self.api(api_agents.add_agent_app, user, agent.name, key)

	def test_the_owner_turns_the_app_on_for_this_agent_only(self):
		mine = self.level_agent(CHANGE)
		other = self.level_agent(CHANGE, agent_name="Other")
		out = self.grant(OWNER, mine)
		self.assertTrue(out["granted"])
		self.assertEqual([a["key"] for a in out["agent"]["apps"]], ["afapps"])
		self.assertEqual(agent_apps.keys(mine.name), ["afapps"])
		self.assertEqual(agent_apps.keys(other.name), [])
		self.grant(OWNER, mine)  # twice: still one tick
		self.assertEqual(agent_apps.keys(mine.name), ["afapps"])

	def test_a_shared_person_or_a_not_connected_app_changes_nothing(self):
		agent = self.level_agent(CHANGE, **SHARED)
		self.assertFalse(self.grant(OTHER, agent)["granted"])
		self.assertFalse(self.grant(OWNER, agent, "afnope")["granted"])
		self.assertEqual(agent_apps.keys(agent.name), [])


class TestTheModelSeesOnlyTheList(AppListCase):
	def keys_listed(self, agent=None):
		if agent:
			_agent_run_ctx.set_session_key(WEB_KEY.format(agent.agent_id))
		else:
			_agent_run_ctx.clear_session_key()
		with _as(OWNER):
			return {c["connector"] for c in list_connector_actions()["connectors"]}

	def test_the_listing_names_only_the_agents_apps(self):
		agent = self.with_apps("afapps")
		self.assertEqual({k for k in self.keys_listed(agent) if k.startswith("af")}, {"afapps"})
		self.assertTrue({"afapps", "afother"} <= self.keys_listed())
		with _as(OWNER):
			_agent_run_ctx.set_session_key(WEB_KEY.format(agent.agent_id))
			schema = list_connector_actions("afother", "list_repos")
		self.assertEqual(schema, {"connectors": []})
		bare = self.level_agent(CHANGE, agent_name="Bare")
		self.assertEqual(self.keys_listed(bare), set())

	def test_the_per_turn_line_names_only_the_agents_apps(self):
		agent = self.with_apps("afapps")
		_agent_run_ctx.clear_session_key()
		line = connected_apps.prompt_line(OWNER, agent.agent_id)
		self.assertIn("AF afapps", line)
		self.assertNotIn("AF afother", line)
		self.assertIn("AF afother", connected_apps.prompt_line(OWNER))
		bare = self.level_agent(CHANGE, agent_name="Bare")
		self.assertEqual(connected_apps.prompt_line(OWNER, bare.agent_id), "")
		conv = frappe._dict(user_agent=agent.agent_id)
		with _as(OWNER):
			text = turn_handler._prepend_connected_apps("hi", {}, OWNER, conv)
		self.assertIn("AF afapps", text)
		self.assertNotIn("AF afother", text)

	def test_a_shared_person_sees_only_listed_apps_they_have(self):
		self.connector_with_flags("afmine", scope="Personal", owner=OWNER)
		agent = self.with_apps("afmine", "afapps", **SHARED)
		line = connected_apps.prompt_line(OTHER, agent.agent_id)
		self.assertIn("AF afapps", line)
		self.assertNotIn("AF afmine", line)


class TestMigration(AppListCase):
	def legacy(self, level=CHANGE, owner=OWNER, apps_enabled=1, **values):
		"""An agent as it was before the list: no rows, the old switch stored."""
		agent = self.make_agent(owner, tools_json="[]", ability_level=level, enabled=1, **values)
		frappe.db.set_value(DOCTYPE, agent.name, "apps_enabled", apps_enabled)
		return agent

	def test_agents_with_the_switch_on_get_their_owners_ready_apps_once(self):
		on = self.legacy(agent_name="On")
		off = self.legacy(agent_name="Off", apps_enabled=0)
		custom = self.make_agent(OWNER, agent_name="Custom", enabled=1)  # picks: a legacy Custom agent
		frappe.db.set_value(DOCTYPE, custom.name, "apps_enabled", 1)
		with _as(OWNER):
			want = [a["key"] for a in agent_apps.connected_apps()][: agent_apps.MAX_APPS]
		self.assertIn("afapps", want)
		v2_36_agents_app_list.execute()
		self.assertEqual(agent_apps.keys(on.name), want)
		self.assertEqual(frappe.db.get_value(agent_apps.CHILD, {"parent": on.name}, "added_by"), OWNER)
		self.assertEqual(agent_apps.keys(off.name), [])
		self.assertEqual(agent_apps.keys(custom.name), [])
		self.assertEqual(
			[frappe.db.get_value(DOCTYPE, a.name, "apps_enabled") for a in (on, off, custom)], [1, 0, 0]
		)
		self.assertTrue(APP_TOOLS <= tools_of(on.name))
		v2_36_agents_app_list.execute()  # again: nothing changes
		self.assertEqual(agent_apps.keys(on.name), want)
		self.assertEqual(frappe.db.count(agent_apps.CHILD, {"parent": on.name}), len(want))

	def test_an_owner_with_no_app_leaves_the_agent_without_tools_and_pushes(self):
		agent = self.legacy(agent_name="Lonely")
		self.sync.reset_mock()
		with patch.object(v2_36_agents_app_list, "_owner_app_keys", return_value=[]):
			v2_36_agents_app_list.execute()
		self.assertEqual(agent_apps.keys(agent.name), [])
		row = frappe.db.get_value(DOCTYPE, agent.name, ["apps_enabled", "sync_status"], as_dict=True)
		self.assertEqual((row.apps_enabled, row.sync_status), (0, "Pending"))
		self.assertFalse(APP_TOOLS & tools_of(agent.name))
		self.sync.assert_called_once()


class TestAppsFromTheChat(SettingsCase):
	def setUp(self):
		super().setUp()
		frappe.db.delete(agent_apps.CHILD)
		self.addCleanup(lambda: frappe.db.delete(agent_apps.CHILD))
		self.connector_with_flags("afapps")
		self.connector_with_flags("afother")
		with _as(OWNER):
			api_agents.update_card(self.agent.name, {"apps": ["afapps"]})

	def test_apps_shows_the_list_and_what_is_not_on_it(self):
		conv = self.thread()
		r, token, _c = self.settings({"action": "apps"}, conv=conv)
		self.assertTrue(r["ok"], r)
		self.assertIsNone(token)
		self.assertEqual(r["data"]["my_apps"], [{"app": "AF afapps", "connected_for_you": True}])
		self.assertIn("AF afother", r["data"]["your_apps_not_on_my_list"])
		self.assertNotIn("AF afapps", r["data"]["your_apps_not_on_my_list"])
		r, _t, _c = self.settings({"action": "show"}, conv=conv)
		self.assertEqual(r["data"]["apps"], ["AF afapps"])
		self.assertNotIn("apps", r["data"]["switches"])

	def test_adding_an_app_asks_the_owner_on_a_card(self):
		conv = self.thread()
		r, token, card = self.settings({"action": "on", "what": "apps", "app": "AF afother"}, conv=conv)
		self.assertEqual(r["data"]["status"], "pending_confirmation", r)
		self.assertEqual(card["headline"], f"Let {self.agent.agent_name} use AF afother?")
		self.assertEqual(agent_apps.keys(self.agent.name), ["afapps"])
		self.assertTrue(self.confirm(token)["ok"])
		self.assertEqual(agent_apps.keys(self.agent.name), ["afapps", "afother"])

	def test_a_bare_or_unknown_add_says_which_apps_and_parks_nothing(self):
		conv = self.thread()
		for args, words in (
			({"action": "on", "what": "apps"}, "Say which app to add: "),
			({"action": "on", "what": "apps", "app": "Nope"}, "is not one of your connected apps"),
			({"action": "on", "what": "apps", "app": "afapps"}, "already on my list"),
		):
			r, token, _c = self.settings(args, conv=conv)
			with self.subTest(args=args):
				self.assertFalse(r["ok"], r)
				self.assertIsNone(token)
				self.assertIn(words, r["error"]["message"])

	def test_removing_an_app_is_at_once(self):
		conv = self.thread()
		r, token, _c = self.settings({"action": "off", "what": "apps", "app": "AF afapps"}, conv=conv)
		self.assertTrue(r["ok"], r)
		self.assertIsNone(token)
		self.assertEqual(agent_apps.keys(self.agent.name), [])
		self.assertFalse(APP_TOOLS & tools_of(self.agent.name))

	def test_a_shared_person_cannot_add_or_remove(self):
		conv = self.thread(OTHER)
		for args in (
			{"action": "on", "what": "apps", "app": "afother"},
			{"action": "off", "what": "apps", "app": "afapps"},
		):
			r, token, _c = self.settings(args, user=OTHER, conv=conv)
			with self.subTest(args=args):
				self.assertFalse(r["ok"], r)
				self.assertIsNone(token)
				self.assertIn(self_settings.OWNER_ONLY, r["error"]["message"])
		self.assertEqual(agent_apps.keys(self.agent.name), ["afapps"])

	def test_the_summaries_are_plain(self):
		self.assertEqual(
			self_settings.describe({"action": "on", "what": "apps", "label": "Gmail"}),
			"Let the agent use Gmail",
		)
		self.assertEqual(
			self_settings.describe({"action": "off", "what": "apps", "app": "gmail"}),
			"Take gmail off the agent's apps",
		)
