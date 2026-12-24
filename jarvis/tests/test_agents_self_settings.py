"""An agent reads and changes its own settings from its chat (Amendments 24).

The owner, 2026-12-01: "make sure agents has its own tools, like running routine, creating routine,
configuring, connecting apps: anything can be done via chat also." Every call goes through the
real gate in a real thread of the agent. No model is called.
"""

from __future__ import annotations

import json
from unittest.mock import patch

import frappe

from jarvis import api
from jarvis.agents import api_agents, builder, parity, self_routines, self_settings
from jarvis.chat import agent_persona, user_agents
from jarvis.exceptions import PermissionDeniedError
from jarvis.tests._user_agent_helpers import DOCTYPE, OTHER, OWNER, _as
from jarvis.tests.test_agents_card import TELEGRAM_KEY
from jarvis.tests.test_agents_self_knowledge import SiteOffers, framework_of, stand_in
from jarvis.tests.test_agents_self_routines import SelfRoutineCase
from jarvis.tools import _agent_run_ctx


class SettingsCase(SelfRoutineCase):
	def value(self, field):
		return frappe.db.get_value(DOCTYPE, self.agent.name, field)

	def settings(self, args, user=OWNER, conv=None):
		return self.call("my_settings", args, user=user, conv=conv)


class TestReadsAndLinks(SettingsCase):
	def test_show_apps_and_connect_need_no_card(self):
		conv = self.thread()
		r, token, _c = self.settings({"action": "show"}, conv=conv)
		self.assertTrue(r["ok"], r)
		self.assertIsNone(token)
		self.assertEqual(r["data"]["you_are"], "the owner")
		self.assertIn("instructions", r["data"])
		self.assertTrue(r["data"]["switches"]["routines"])
		r, token, _c = self.settings({"action": "apps"}, conv=conv)
		self.assertTrue(r["ok"], r)
		self.assertNotIn("/?settings", json.dumps(r["data"]))
		self.assertIn("jarvis-connect", r["data"]["note"])
		r, token, _c = self.settings({"action": "connect"}, conv=conv)
		self.assertNotIn("/?settings", json.dumps(r["data"]))
		self.assertIn("jarvis-connect", r["data"]["note"])
		self.assertIn("own sign-in", r["data"]["note"])

	def test_a_shared_person_sees_less(self):
		conv = self.thread(OTHER)
		r, _t, _c = self.settings({"action": "show"}, user=OTHER, conv=conv)
		self.assertTrue(r["ok"], r)
		self.assertNotIn("instructions", r["data"])
		self.assertIn("only the owner", r["data"]["you_are"])

	def test_disconnect_ends_only_the_persons_own_sign_in(self):
		conv = self.thread(OTHER)
		rows = {"gh": {"name": "CONN-1", "key": "gh", "label": "GitHub"}}
		with (
			patch("jarvis.tools.list_connector_actions._resolve_connectors", return_value=rows),
			patch("jarvis.connectors.mcp_oauth_store.delete_token") as drop,
		):
			r, token, _c = self.settings({"action": "disconnect", "app": "GitHub"}, user=OTHER, conv=conv)
			self.assertTrue(r["ok"], r)
			self.assertIsNone(token)
			drop.assert_called_once_with("CONN-1", OTHER)
			r, _t, _c = self.settings({"action": "disconnect", "app": "Slack"}, user=OTHER, conv=conv)
			self.assertFalse(r["ok"])


class TestNarrowingNeedsNoCard(SettingsCase):
	def test_the_owner_switches_an_extra_off_at_once(self):
		frappe.db.set_value(DOCTYPE, self.agent.name, "memory_enabled", 1)
		conv = self.thread()
		r, token, _c = self.settings({"action": "off", "what": "memory"}, conv=conv)
		self.assertTrue(r["ok"], r)
		self.assertIsNone(token)
		self.assertEqual(self.value("memory_enabled"), 0)

	def test_a_shared_person_cannot_change_a_setting(self):
		frappe.db.set_value(DOCTYPE, self.agent.name, "memory_enabled", 1)
		conv = self.thread(OTHER)
		for args in (
			{"action": "off", "what": "memory"},
			{"action": "on", "what": "files"},
			{"action": "change", "agent_name": "Mine"},
		):
			r, token, _c = self.settings(args, user=OTHER, conv=conv)
			with self.subTest(args=args):
				self.assertFalse(r["ok"], r)
				self.assertIsNone(token)
				self.assertIn(self_settings.OWNER_ONLY, r["error"]["message"])
		self.assertEqual(self.value("memory_enabled"), 1)

	def test_a_blank_sites_mode_is_the_list_so_adding_still_asks(self):
		frappe.db.set_value(
			DOCTYPE, self.agent.name, {"computer_sites_mode": None, "computer_sites": "a.example.com"}
		)
		args = {"mode": "list", "sites": ["a.example.com", "b.example.com"]}
		self.assertTrue(self_settings.sites_need_card(self.agent.name, args))

	def test_a_custom_agent_cannot_switch_the_extras_it_does_not_have(self):
		custom = self.make_agent(agent_name="Picked", tools_json='["get_list"]', enabled=1)
		conv = self.thread(agent=custom)
		r, token, _c = self.settings({"action": "on", "what": "apps"}, conv=conv)
		self.assertFalse(r["ok"], r)
		self.assertIsNone(token)
		self.assertIn("picked my abilities", r["error"]["message"])

	def test_removing_a_site_needs_no_card_and_adding_one_asks(self):
		frappe.db.set_value(
			DOCTYPE,
			self.agent.name,
			{"computer_sites_mode": "list", "computer_sites": "a.example.com\nb.example.com"},
		)
		conv = self.thread()
		self.assertFalse(
			self_settings.sites_need_card(self.agent.name, {"mode": "list", "sites": ["a.example.com"]})
		)
		self.assertTrue(
			self_settings.sites_need_card(self.agent.name, {"mode": "list", "sites": ["c.example.com"]})
		)
		self.assertTrue(self_settings.sites_need_card(self.agent.name, {"mode": "any"}))
		r, token, _c = self.settings(
			{"action": "sites", "mode": "list", "sites": ["a.example.com"]}, conv=conv
		)
		self.assertTrue(r["ok"], r)
		self.assertIsNone(token)
		self.assertEqual(self.value("computer_sites"), "a.example.com")
		r, token, card = self.settings(
			{"action": "sites", "mode": "list", "sites": ["a.example.com", "c.example.com"]}, conv=conv
		)
		self.assertEqual(r["data"]["status"], "pending_confirmation", r)
		self.assertEqual(self.value("computer_sites"), "a.example.com")
		labels = {row["label"]: row["value"] for row in card["rows"]}
		self.assertEqual(labels["New"], "a.example.com\nc.example.com")
		self.assertTrue(self.confirm(token)["ok"])
		self.assertEqual(self.value("computer_sites"), "a.example.com\nc.example.com")


class TestWideningAsksTheOwner(SettingsCase):
	def test_switch_on_parks_a_card_and_confirm_switches_it_on(self):
		conv = self.thread()
		frappe.db.set_value(DOCTYPE, self.agent.name, "memory_enabled", 0)
		r, token, card = self.settings({"action": "on", "what": "memory"}, conv=conv)
		self.assertEqual(r["data"]["status"], "pending_confirmation", r)
		self.assertFalse(self.value("memory_enabled"))
		self.assertEqual(card["kind"], "change")
		self.assertIn("Switch on memory", card["headline"])
		self.assertTrue(self.confirm(token)["ok"])
		self.assertEqual(self.value("memory_enabled"), 1)

	def test_files_are_not_a_switch(self):
		conv = self.thread()
		r, _t, _c = self.settings({"action": "show"}, conv=conv)
		self.assertNotIn("files", r["data"]["switches"])
		for action in ("on", "off"):
			r, token, _c = self.settings({"action": action, "what": "files"}, conv=conv)
			self.assertFalse(r["ok"], r)
			self.assertIsNone(token)
			self.assertIn("always on", json.dumps(r))
		self.assertNotIn("files", self_settings.SWITCHES)

	def test_a_new_name_parks_a_card_and_confirm_renames(self):
		conv = self.thread()
		r, token, card = self.settings({"action": "change", "agent_name": "Sales helper"}, conv=conv)
		self.assertEqual(r["data"]["status"], "pending_confirmation", r)
		self.assertEqual(card["rows"], [{"label": "Name", "value": "Sales helper"}])
		self.assertTrue(self.confirm(token)["ok"])
		self.assertEqual(self.value("agent_name"), "Sales helper")

	def test_a_card_made_before_another_change_does_nothing(self):
		conv = self.thread()
		_r, token, _c = self.settings({"action": "change", "agent_name": "Sales helper"}, conv=conv)
		frappe.db.set_value(DOCTYPE, self.agent.name, "instructions", "Changed on the page.")
		done = self.confirm(token)
		self.assertIn("changed after the card", json.dumps(done))
		self.assertNotEqual(self.value("agent_name"), "Sales helper")

	def test_every_widening_parks_in_every_mode(self):
		self.assertIn("my_settings", api._BRAKE)
		conv = self.thread()
		frappe.db.set_value("Jarvis Conversation", conv, "auto_mode", 1)
		frappe.db.set_value(DOCTYPE, self.agent.name, "memory_enabled", 0)
		r, _t, _c = self.settings({"action": "on", "what": "memory"}, conv=conv)
		self.assertEqual(r["data"]["status"], "pending_confirmation", r)
		self.assertFalse(self.value("memory_enabled"))

	def test_the_confirm_body_refuses_an_agent_session(self):
		self.thread()
		with _as(OWNER), self.assertRaises(PermissionDeniedError):
			self_settings.apply({"action": "on", "what": "memory", "agent": self.agent.name, "seen": "x"})

	def test_a_change_that_can_only_fail_parks_no_card(self):
		conv = self.thread()
		r, token, _c = self.settings({"action": "change", "agent_name": ""}, conv=conv)
		self.assertFalse(r["ok"], r)
		self.assertIsNone(token)


class TestEverySettingOfThePage(SettingsCase):
	"""Kavin, 2026-12-24: "please check all agents settings can be edited by agent itself"."""

	def put(self, **values):
		frappe.db.set_value(DOCTYPE, self.agent.name, values)

	def parked(self, args, conv=None):
		r, token, card = self.settings(args, conv=conv or self.thread())
		self.assertEqual((r.get("data") or {}).get("status"), "pending_confirmation", r)
		return token, card

	def refused(self, args):
		r, token, _c = self.settings(args, conv=self.thread())
		self.assertFalse(r["ok"], r)
		self.assertIsNone(token)
		return r["error"]["message"]

	def test_no_setting_of_the_page_is_left_out_of_the_chat(self):
		"""``computer_in_routines`` was on the page and unknown to the agent, so it showed wrong cards."""
		self.assertEqual(set(parity.SETTINGS) | parity.IGNORED, set(api_agents.UPDATE_KEYS))
		how = {r["key"]: r["how"] for r in parity.rows()}
		mine = {k for k, row in parity.SETTINGS.items() if how[row] != parity.PERSON}
		switches = set(self_settings.SWITCHES.values()) - {user_agents.ADDON_APPS}
		values = {self_settings.CHANGE_KEYS.get(k, k) for k in self_settings.CHANGE_FIELDS}
		self.assertEqual(mine, switches | values | {"apps", "computer_sites", "computer_sites_mode"})

	def test_the_computer_in_routines_is_one_card_that_brings_the_computer(self):
		self.put(computer=0, computer_in_routines=0)
		with patch("jarvis.agents.computer.available", return_value=True):
			token, card = self.parked({"action": "on", "what": "computer_in_routines"})
			self.assertIn("computer in routines", card["headline"])
			self.assertIn({"label": "Also", "value": "Switches on the computer"}, card["rows"])
			self.assertTrue(self.confirm(token)["ok"])
		self.assertEqual((self.value("computer"), self.value("computer_in_routines")), (1, 1))

	def test_the_question_before_the_computer_never_goes_off_without_a_card(self):
		"""Off is the wider side of this switch: every other ``off`` runs at once."""
		self.put(computer=1, computer_ask_first=1)
		args = {"action": "off", "what": "ask_before_computer"}
		token, card = self.parked(args)
		self.assertIn("Switch off the question before the computer", card["headline"])
		self.assertIn("Switch off", self_settings.describe(args))
		self.assertEqual(self.value("computer_ask_first"), 1)
		self.assertTrue(self.confirm(token)["ok"])
		self.assertEqual(self.value("computer_ask_first"), 0)

	def test_a_switch_that_is_on_already_makes_no_card(self):
		self.put(computer=1, computer_in_routines=0, routines_enabled=1)
		self.assertIn("computer_in_routines", self.refused({"action": "on", "what": "computer"}))
		self.assertIn("already on", self.refused({"action": "on", "what": "routines"}))

	def test_the_values_change_on_one_card(self):
		mate = self.make_agent(agent_name="Stock helper", enabled=1)
		args = {
			"action": "change",
			"effort": "high",
			"company_notes": "We close at 6 pm.",
			"money_cap": 5000,
			"teammates": ["stock HELPER"],
		}
		token, card = self.parked(args)
		said = {r["label"]: r["value"] for r in card["rows"]}
		self.assertEqual((said["Effort"], said["Teammates"]), ("High", "Only these: Stock helper"))
		self.assertEqual(card["text"]["body"], "We close at 6 pm.")
		self.assertTrue(self.confirm(token)["ok"])
		self.assertEqual((self.value("thinking_level"), self.value("money_cap")), ("high", 5000))
		self.assertEqual(self.value("company_notes"), "We close at 6 pm.")
		self.assertEqual(json.loads(self.value("teammates_json")), [mate.name])
		self.assertEqual(self.value("teammates_mode"), user_agents.TEAMMATES_ONLY)

	def test_show_gives_long_notes_in_full(self):
		"""``change`` replaces the whole text: notes cut on read would be saved without their end."""
		notes = "We close at 6 pm. " * 50 + "END"
		self.put(company_notes=notes)
		r, _t, _c = self.settings({"action": "show"}, conv=self.thread())
		self.assertEqual(r["data"]["company_notes"], notes)

	def test_a_wrong_value_parks_no_card(self):
		other = self.make_agent(owner=OTHER, agent_name="Not hers", enabled=1)
		for args in (
			{"effort": "huge"},
			{"money_cap": -1},
			{"teammates_mode": "only"},
			{"teammates": [other.name]},
			{"avatar_color": "red"},
		):
			with self.subTest(args=args):
				self.assertNotIn("Not hers", self.refused({"action": "change", **args}))

	def test_a_routine_step_that_needs_the_computer_says_which_switch_to_show(self):
		self.put(computer=1, computer_in_routines=0)
		step = {"step": "agent.task", "params": {"agent": self.agent.name, "allow_computer": True}}
		step["params"]["task"] = "Open the test site and say if the login page loads."
		conv = self.thread()
		r, _t, _c = self.call("propose_routine", {"title": "Site check", "steps": [step]}, conv=conv)
		self.assertEqual(r["data"].get("next"), builder.COMPUTER_NEXT, r)
		step["params"]["agent"] = "me"
		r, _t, _c = self.call("propose_routine", {"title": "Site check", "steps": [step]}, conv=conv)
		self.assertEqual(r["data"].get("next"), builder.COMPUTER_NEXT, r)

	def test_a_step_names_its_agent_by_name(self):
		"""Live 2026-12-24: the check asked for the agent's name, then refused the name it got."""
		self.put(computer=1, computer_in_routines=1)
		conv = self.thread()
		name = frappe.db.get_value(DOCTYPE, self.agent.name, "agent_name")
		for given in ("me", name.upper()):
			with self.subTest(given=given):
				params = {
					"agent": given,
					"allow_computer": True,
					"task": "Open example.com and say if it loads.",
				}
				call = {"title": "Site check", "steps": [{"step": "agent.task", "params": params}]}
				r, _t, _c = self.call("propose_routine", call, conv=conv)
				self.assertTrue(r["data"]["valid"], r)
		other = self.make_agent(owner=OTHER, agent_name="Not hers", enabled=1)
		params["agent"] = other.agent_name
		r, _t, _c = self.call("propose_routine", call, conv=conv)
		self.assertFalse(r["data"]["valid"], r)

	def test_an_unknown_step_gets_the_list_of_step_types(self):
		"""Live 2026-12-24: told only "unknown", the agent said a routine cannot use the computer."""
		call = {"title": "Site check", "steps": [{"step": "computer.open", "params": {}}]}
		r, _t, _c = self.call("propose_routine", call, conv=self.thread())
		self.assertIn("agent.task", r["data"]["step_types"])
		self.assertIn("allow_computer", r["data"]["computer_or_web"])

	def test_a_wrong_step_setting_gets_the_right_ones(self):
		"""Live 2026-12-24: nine calls in a row guessed the settings of one notify step."""
		call = {"title": "Site check", "steps": [{"step": "notify.owner", "params": {"message": "Hi"}}]}
		r, _t, _c = self.call("propose_routine", call, conv=self.thread())
		self.assertIn("body_from", r["data"]["step_settings"]["notify.owner"])


class TestOnlyInItsOwnChat(SettingsCase):
	def test_telegram_a_routine_run_a_scheduled_turn_and_the_main_chat_change_nothing(self):
		frappe.db.set_value(DOCTYPE, self.agent.name, "memory_enabled", 1)
		# A linked person's own Telegram chat now has the web chat's rules (owner, 2026-12-02;
		# test_agents_telegram_self): narrowing acts at once there too.
		with patch("jarvis.agents.channels.link_refusal", return_value=None):
			key = TELEGRAM_KEY.format(self.agent.agent_id)
			self.assertIsNone(user_agents.tool_refusal(key, OWNER, "my_settings"))
			_agent_run_ctx.set_session_key(key)
			with _as(OWNER):
				self.assertTrue(self_settings.no_card({"action": "off", "what": "memory"}))
		_agent_run_ctx.clear_session_key()
		frappe.flags.in_agent_routine = True
		frappe.flags.agent_routine_agent = self.agent.name
		with _as(OWNER), self.assertRaises(PermissionDeniedError):
			self_settings.run({"action": "off", "what": "memory"})
		frappe.flags.in_agent_routine = None
		frappe.flags.agent_routine_agent = None
		conv = self.thread(agent_initiated=True)
		r, token, _c = self.settings({"action": "off", "what": "memory"}, conv=conv)
		self.assertFalse(r["ok"], r)
		_agent_run_ctx.clear_session_key()
		r, token, _c = self.settings({"action": "on", "what": "web"})
		self.assertFalse(r["ok"], r)
		self.assertIsNone(token)
		self.assertEqual(self.value("memory_enabled"), 1)

	def test_every_agent_has_the_settings_tool_and_it_is_never_picked(self):
		row = frappe.db.get_value(DOCTYPE, self.agent.name, "*", as_dict=True)
		self.assertIn("my_settings", user_agents.effective_tools(row))
		self.assertNotIn("my_settings", user_agents.pickable_tools())
		self.assertNotIn("my_settings", user_agents.ability_tools(row))


class TestOneTable(SettingsCase):
	def test_every_chat_row_names_a_real_action(self):
		known = {
			"propose_routine": {"check", *self_routines.READ_ACTIONS},
			"save_routine": {"save", *self_routines.CHANGE_ACTIONS},
			"my_settings": {*self_settings.ACTIONS, "connect"},
			"recall": {""},
			"remember": {""},
			# step 1 of the web: the runtime's own search and page reader (no action word)
			"web_search": {""},
			"web_fetch": {""},
		}
		for row in parity.rows():
			if row["how"] == parity.PERSON:
				self.assertEqual(row["tool"], "", row["key"])
				continue
			for part in row["tool"].split(", "):
				words = part.split(" ")
				tool = words[0] if words[0] in known else None
				with self.subTest(row=row["key"], part=part):
					if tool:
						self.assertTrue(set(words[1:]) <= known[tool], part)
					else:
						self.assertIn(part, {a for acts in known.values() for a in acts})

	def test_the_persona_says_exactly_the_person_rows_of_the_table(self):
		with SiteOffers():
			text = framework_of(stand_in(telegram_enabled=1))
		for row in parity.rows(parity.PERSON):
			if row["say"] and row["when"] in ("always", "routines", "telegram", "apps"):
				self.assertIn(row["say"], text)
		self.assertIn(agent_persona.SETTINGS_CAN, text)
		self.assertIn("You cannot create other agents.", text)

	def test_every_call_has_a_plain_summary(self):
		said = {
			("my_settings", "off"): "Switch off memory",
			("my_settings", "disconnect"): "Sign out of a connected app",
			("my_settings", "show"): "Read the agent's settings",
			("save_routine", "run"): "Run routine Daily sales summary",
			("save_routine", "off"): "Switch off routine Daily sales summary",
			("save_routine", "stop"): "Stop the run of routine Daily sales summary",
		}
		for (tool, action), words in said.items():
			with self.subTest(tool=tool, action=action):
				args = {"action": action, "what": "memory", "routine": self.mine}
				self.assertEqual(api._describe_call(tool, args), words)

	def test_the_owner_never_gets_share_or_delete_from_the_chat(self):
		self.assertNotIn("share", self_settings.ACTIONS)
		self.assertNotIn("delete", self_settings.ACTIONS)
		for key in ("share_delete", "telegram_bot", "computer_control", "site_logins", "app_connect"):
			self.assertEqual(dict((r["key"], r["how"]) for r in parity.rows())[key], parity.PERSON)
