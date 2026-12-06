"""BASE-11 (M-120): the runtime's own goal tools in every agent's self group, beside its Jarvis tools.

No database rows: the agent is a stand-in dict and the site switch is patched.
"""

from __future__ import annotations

import re
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis.chat import agent_persona, user_agents


def row(**over) -> frappe._dict:
	base = {
		"name": "UA-goal",
		"agent_name": "Helper",
		"enabled": 1,
		"ability_level": user_agents.LEVEL_CHANGE,
		"memory_enabled": 1,
		"computer": 0,
		"routines_enabled": 1,
		"apps_enabled": 0,
		"files_enabled": 1,
		"tools_json": "[]",
	}
	return frappe._dict({**base, **over})


class TestGoalTools(FrappeTestCase):
	def setUp(self):
		self.conf = patch.dict(frappe.conf, {}, clear=False)
		self.conf.start()
		frappe.conf.pop(user_agents.GOALS_CONF, None)

	def tearDown(self):
		self.conf.stop()

	def test_every_agent_gets_the_three_goal_tools_unprefixed(self):
		tools = user_agents.goal_tools(row(), ["jarvis__get_list"])
		self.assertEqual(tools, ["get_goal", "create_goal", "update_goal"])
		for name in tools:
			# The runtime's own names: never a Jarvis tool id, and a plain id fleet accepts.
			self.assertFalse(name.startswith(user_agents.TOOL_PREFIX))
			self.assertRegex(name, r"^[A-Za-z0-9_]+$")
			self.assertNotIn(name, ("exec", "process", "read", "write", "edit", "apply_patch", "ls"))

	def test_goal_tools_are_never_jarvis_tools(self):
		# A Jarvis tool name would be prefixed on the wire and checked by ``tool_refusal``.
		for over in ({}, {"ability_level": user_agents.LEVEL_CUSTOM, "tools_json": '["get_list"]'}):
			with self.subTest(**over):
				self.assertFalse(set(user_agents.GOAL_TOOLS) & set(user_agents.effective_tools(row(**over))))

	def test_the_site_switch_turns_them_off(self):
		for value in ("0", "false", "No", " off ", 0):
			with self.subTest(value=value):
				frappe.conf[user_agents.GOALS_CONF] = value
				self.assertFalse(user_agents.goals_on())
				self.assertEqual(user_agents.goal_tools(row(), []), [])
		for value in ("1", "yes", 1):
			frappe.conf[user_agents.GOALS_CONF] = value
			self.assertTrue(user_agents.goals_on())

	def test_a_switched_off_agent_gets_none(self):
		self.assertEqual(user_agents.goal_tools(row(enabled=0), []), [])
		self.assertEqual(user_agents.goal_tools(None, []), [])

	def test_they_never_push_the_list_past_the_cap(self):
		full = [f"jarvis__t{i}" for i in range(user_agents.MAX_TOOLS - len(user_agents.GOAL_TOOLS) + 1)]
		self.assertEqual(user_agents.goal_tools(row(), full), [])
		fits = full[:-1]
		self.assertEqual(len(fits + user_agents.goal_tools(row(), fits)), user_agents.MAX_TOOLS)

	def test_house_rule_13_says_how_to_use_a_goal(self):
		self.assertIn(agent_persona.GOALS, agent_persona.HOUSE_RULES)
		self.assertTrue(
			re.search(r"^13\. Goals: start a goal only when the person asks", agent_persona.HOUSE_RULES, re.M)
		)
