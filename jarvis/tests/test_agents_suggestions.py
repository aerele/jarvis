"""BASE-14 (M-132): the agent suggests a missing feature later, on a cue, and "Not now" keeps it
quiet for QUIET_DAYS (7) days for that person and agent.

The pure rules run without rows; the endpoint and the per-turn note use the user agent fixtures.
"""

from __future__ import annotations

import datetime
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis.agents import suggestions
from jarvis.chat import agent_persona, user_agents
from jarvis.tests._user_agent_helpers import OTHER, OWNER, UserAgentCase, _as

DAY = datetime.date(2026, 12, 6)


class TestQuietRule(FrappeTestCase):
	def test_not_now_holds_for_quiet_days_from_the_day_it_was_said(self):
		self.assertTrue(suggestions.is_quiet("2026-12-06", DAY))
		self.assertTrue(suggestions.is_quiet(DAY - datetime.timedelta(days=suggestions.QUIET_DAYS - 1), DAY))
		self.assertFalse(suggestions.is_quiet(DAY - datetime.timedelta(days=suggestions.QUIET_DAYS), DAY))
		self.assertFalse(suggestions.is_quiet(DAY + datetime.timedelta(days=1), DAY))

	def test_a_value_that_is_not_a_date_holds_nothing(self):
		for value in (None, "", "soon", 42):
			with self.subTest(value=value):
				self.assertFalse(suggestions.is_quiet(value, DAY))

	def test_quiet_features_reads_only_this_agent_and_keeps_the_order(self):
		saved = {
			"jarvis_agent_not_now:a1:goal": "2026-12-01",
			"jarvis_agent_not_now:a1:telegram": "2026-11-30",
			"jarvis_agent_not_now:a1:computer": "2026-10-01",  # older than QUIET_DAYS
			"jarvis_agent_not_now:a2:sharing": "2026-12-05",  # another agent
		}
		with patch("frappe.defaults.get_defaults_for", return_value=saved):
			self.assertEqual(suggestions.quiet_features("a1", OWNER, DAY), ["telegram", "goal"])
			self.assertEqual(suggestions.quiet_features("a2", OWNER, DAY), ["sharing"])

	def test_a_repeated_key_uses_the_newest_date(self):
		saved = {"jarvis_agent_not_now:a1:telegram": ["2026-10-01", "2026-12-02"]}
		with patch("frappe.defaults.get_defaults_for", return_value=saved):
			self.assertEqual(suggestions.quiet_features("a1", OWNER, DAY), ["telegram"])

	def test_any_failure_is_nothing_quiet(self):
		with patch("frappe.defaults.get_defaults_for", side_effect=RuntimeError("no table")):
			self.assertEqual(suggestions.quiet_features("a1", OWNER, DAY), [])
		self.assertEqual(suggestions.quiet_features("", OWNER, DAY), [])

	def test_the_note_names_the_quiet_features_in_plain_words(self):
		with patch.object(suggestions, "quiet_features", return_value=["telegram", "computer"]):
			self.assertEqual(
				suggestions.note("a1", OWNER), "do not suggest Telegram, the computer to them for now"
			)
		with patch.object(suggestions, "quiet_features", return_value=[]):
			self.assertEqual(suggestions.note("a1", OWNER), "")
			self.assertEqual(
				suggestions.note("a1", OWNER, shared=True), "do not suggest sharing to them for now"
			)
		with patch.object(suggestions, "quiet_features", return_value=["sharing"]):
			self.assertEqual(
				suggestions.note("a1", OWNER, shared=True), "do not suggest sharing to them for now"
			)


class TestSuggestLine(FrappeTestCase):
	def line(self, available=True, computer=False, **row):
		with patch("jarvis.agents.computer.available", return_value=available):
			return agent_persona.suggest_line(frappe._dict(row), set(), computer)

	def test_only_what_the_agent_lacks_is_offered_with_its_cue(self):
		text = self.line()
		self.assertTrue(text.startswith(agent_persona.SUGGEST_LEAD))
		for part in (
			agent_persona.SUGGEST_TELEGRAM,
			agent_persona.SUGGEST_COMPUTER,
			agent_persona.SUGGEST_SHARING,
		):
			self.assertIn(part, text)
		full = self.line(computer=True, telegram_enabled=1)
		self.assertNotIn(agent_persona.SUGGEST_TELEGRAM, full)
		self.assertNotIn(agent_persona.SUGGEST_COMPUTER, full)
		# Sharing stays in the shared body; an agent that is shared hears it in the per-turn note.
		self.assertIn(agent_persona.SUGGEST_SHARING, full)
		# Goals are not offered until their tools reach the runtime (BASE-11 wire, OPEN).
		self.assertNotIn("goal", text)

	def test_the_computer_is_not_offered_where_the_site_has_none(self):
		self.assertNotIn(agent_persona.SUGGEST_COMPUTER, self.line(available=False))

	def test_the_line_names_no_person(self):
		self.assertNotIn("@", self.line())


class TestNotNow(UserAgentCase):
	def setUp(self):
		super().setUp()
		self.agent = self.make_agent()

	def tearDown(self):
		for user in (OWNER, OTHER):
			for feature in suggestions.FEATURES:
				frappe.defaults.clear_user_default(
					suggestions.KEY.format(agent_id=self.agent.agent_id, feature=feature), user
				)
		super().tearDown()

	def test_not_now_keeps_the_feature_quiet_for_that_person_only(self):
		with _as(OWNER):
			out = suggestions.not_now(self.agent.name, "telegram")
		self.assertEqual(out["data"]["feature"], "telegram")
		today = frappe.utils.getdate(frappe.utils.nowdate())
		self.assertEqual(
			out["data"]["quiet_until"], str(today + datetime.timedelta(days=suggestions.QUIET_DAYS))
		)
		self.assertEqual(suggestions.quiet_features(self.agent.agent_id, OWNER), ["telegram"])
		self.assertEqual(suggestions.quiet_features(self.agent.agent_id, OTHER), [])

	def test_an_unknown_feature_is_refused(self):
		with _as(OWNER), self.assertRaises(frappe.ValidationError):
			suggestions.not_now(self.agent.name, "shell")

	def test_a_person_who_may_not_use_the_agent_is_refused(self):
		with _as(OTHER), self.assertRaises(frappe.PermissionError):
			suggestions.not_now(self.agent.name, "telegram")

	def test_the_per_turn_note_carries_what_this_person_turned_down(self):
		with _as(OWNER):
			suggestions.not_now(self.agent.name, "computer")
		text = agent_persona.who_is_chatting(self.agent.agent_id, OWNER)
		self.assertIn("you are talking to your owner", text)
		self.assertTrue(text.endswith("; do not suggest the computer to them for now"))

	def test_a_shared_agent_is_never_offered_sharing(self):
		self.share()
		text = agent_persona.who_is_chatting(self.agent.agent_id, OWNER)
		self.assertTrue(text.endswith("; do not suggest sharing to them for now"), text)

	def share(self):
		from jarvis.agents import api_agents

		with _as(OWNER):
			api_agents.set_access(self.agent.name, "Shared", [{"type": "User", "principal": OTHER}])

	def test_a_broken_store_never_breaks_the_note(self):
		with patch.object(suggestions, "note", side_effect=RuntimeError("boom")):
			text = agent_persona.who_is_chatting(self.agent.agent_id, OWNER)
		self.assertNotIn("do not suggest", text)
		self.assertIn("you are talking to your owner", text)


class TestPersonaKeepsTheSuggestLineShared(FrappeTestCase):
	def test_the_body_has_the_rule_and_never_the_quiet_list(self):
		row = frappe._dict(
			{
				"name": "UA-s",
				"agent_name": "Helper",
				"ability_level": user_agents.LEVEL_CHANGE,
				"memory_enabled": 1,
				"routines_enabled": 1,
				"tools_json": "[]",
			}
		)
		with patch("jarvis.agents.computer.available", return_value=False):
			text = agent_persona.framework(row, tools=user_agents.effective_tools(row))
		self.assertEqual(text.count(agent_persona.SUGGEST_LEAD), 1)
		self.assertNotIn("do not suggest", text)
