"""A routine title that sounds like an ERP report (owner's live test, 2026-12-01).

"run the Daily Item Stock Balance Report now": the agent looked for an ERP report of that name
and never looked at its own routines. Now the report tools say it is a routine. No model is called.
"""

from __future__ import annotations

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis.agents import routine_names, self_routines
from jarvis.chat import agent_persona
from jarvis.exceptions import InvalidArgumentError, RoutineNotReportError
from jarvis.tests._user_agent_helpers import OTHER, OWNER, _as
from jarvis.tests.test_agents_self_knowledge import SiteOffers, framework_of, stand_in
from jarvis.tests.test_agents_self_routines import CHANGE, SelfRoutineCase
from jarvis.tools import _agent_run_ctx
from jarvis.tools._export import reports as export_reports

TITLE = "Daily Item Stock Balance Report"
REPORT_TOOLS = (
	("get_report_filters", {"report_name": TITLE}),
	("run_report", {"report_name": TITLE}),
	("report_pdf", {"report_name": TITLE}),
)


class TestMatcher(FrappeTestCase):
	def test_the_matcher_rules(self):
		score = routine_names.score
		self.assertEqual(score("daily item stock balance report", TITLE), 1)
		self.assertEqual(score("Daily  Item Stock Balance, Report!", TITLE), 1)
		self.assertEqual(score("Daily Item Stock Balance", TITLE), 2)
		self.assertEqual(score(TITLE, "Daily Item Stock Balance"), 2)
		self.assertEqual(score("Daily Item Stock Balance routine", "Daily Item Stock Balance Report"), 2)
		self.assertEqual(score("Item Stock Balance", TITLE), 3)
		self.assertEqual(score("Daily Item Stock Balance Report for all warehouses", TITLE), 3)
		self.assertEqual(score("Stock Ledger", TITLE), 0)
		self.assertEqual(score("Item Stock Bal", TITLE), 0, "word boundaries")
		self.assertEqual(score("Daily", TITLE), 0, "too short to contain")
		self.assertEqual(score("", TITLE), 0)
		self.assertEqual(score("Report", "Report"), 1)


class TestReportNames(SelfRoutineCase):
	def setUp(self):
		super().setUp()
		self.title_routine = self.routine(OWNER, TITLE)

	def fail(self, tool, args, user=OWNER, conv=None):
		r, _t, _c = self.call(tool, args, user=user, conv=conv)
		self.assertFalse(r["ok"], r)
		return r["error"]

	def test_the_owners_case_every_report_tool_names_the_routine(self):
		conv = self.thread()
		for tool, args in REPORT_TOOLS:
			with self.subTest(tool=tool):
				error = self.fail(tool, args, conv=conv)
				self.assertEqual(
					error["message"],
					f'That is one of your routines, not an ERP report: "{TITLE}". '
					"Run it with your routine action.",
				)
				self.assertEqual(error["code"], "InvalidArgumentError")
				self.assertEqual(error.get("kind"), "fixable")

	def test_the_export_path_names_the_routine(self):
		self.thread()
		with _as(OWNER), self.assertRaises(RoutineNotReportError) as caught:
			export_reports.authorize(TITLE)
		self.assertIn(TITLE, str(caught.exception))

	def test_a_close_name_matches_and_several_are_named_up_to_three(self):
		for title in ("Item Stock Balance Report 2", "Daily Item Stock Balance Report East", "Zzz other"):
			self.routine(OWNER, title)
		self.thread()
		with _as(OWNER):
			titles = routine_names.matching_titles("Item Stock Balance Report")
		self.assertIn(TITLE, titles)
		self.assertLessEqual(len(titles), 3)
		self.assertNotIn("Zzz other", titles)
		with _as(OWNER):
			err = routine_names.unknown_report("Item Stock Balance Report")
		self.assertIsInstance(err, RoutineNotReportError)
		self.assertTrue(str(err).startswith("Those are your routines, not ERP reports:"), str(err))

	def test_a_real_unknown_name_keeps_the_old_error(self):
		conv = self.thread()
		for tool in ("get_report_filters", "run_report"):
			error = self.fail(tool, {"report_name": "No Such Thing At All"}, conv=conv)
			self.assertEqual(error["message"], "unknown Report: No Such Thing At All")
			self.assertNotEqual(error.get("kind"), "fixable")

	def test_another_agents_or_another_persons_routine_is_never_named(self):
		other_agent = self.level_agent(CHANGE, agent_name="Second agent")
		self.routine(OWNER, "Weekly Margin Report", agent=other_agent.name)
		self.routine(OTHER, "Weekly Margin Digest")
		conv = self.thread()
		error = self.fail("get_report_filters", {"report_name": "Weekly Margin Report"}, conv=conv)
		self.assertEqual(error["message"], "unknown Report: Weekly Margin Report")
		error = self.fail("get_report_filters", {"report_name": "Weekly Margin Digest"}, conv=conv)
		self.assertEqual(error["message"], "unknown Report: Weekly Margin Digest")
		# the shared person sees only their own routines, not the owner's
		conv = self.thread(user=OTHER)
		error = self.fail("get_report_filters", {"report_name": TITLE}, user=OTHER, conv=conv)
		self.assertEqual(error["message"], f"unknown Report: {TITLE}")

	def test_outside_an_agent_chat_the_old_error_stays(self):
		self.thread()
		_agent_run_ctx.clear_session_key()
		from jarvis.tools.get_report_filters import get_report_filters

		with _as(OWNER), self.assertRaises(InvalidArgumentError) as caught:
			get_report_filters(TITLE)
		self.assertNotIsInstance(caught.exception, RoutineNotReportError)
		self.assertEqual(str(caught.exception), f"unknown Report: {TITLE}")
		with _as(OWNER):
			self.assertEqual(routine_names.matching_titles(TITLE), [])

	def test_a_failing_lookup_keeps_the_old_error(self):
		self.thread()
		with _as(OWNER), patch.object(self_routines, "chat_scope", side_effect=RuntimeError("boom")):
			err = routine_names.unknown_report(TITLE)
		self.assertEqual(str(err), f"unknown Report: {TITLE}")

	def test_a_real_report_works_as_before(self):
		report = frappe.db.get_value("Report", {"report_type": "Script Report", "is_standard": "Yes"}, "name")
		if not report:
			self.skipTest("no standard script report on this site")
		conv = self.thread()
		r, _t, _c = self.call("get_report_filters", {"report_name": report}, user="Administrator", conv=conv)
		self.assertTrue(r["ok"] or "unknown Report" not in str(r), r)

	def test_a_report_name_given_to_the_routine_tool_says_run_the_report(self):
		conv = self.thread()
		report = "Stock Balance"
		if not frappe.db.exists("Report", report):
			self.skipTest("no Stock Balance report on this site")
		with patch.object(routine_names.frappe, "has_permission", return_value=True):
			error = self.fail("save_routine", {"action": "run", "routine": report}, conv=conv)
		self.assertEqual(error["message"], "That is an ERP report, not a routine. Run the report.")
		with patch.object(routine_names.frappe, "has_permission", return_value=False):
			error = self.fail("save_routine", {"action": "run", "routine": report}, conv=conv)
		self.assertEqual(error["message"], self_routines.NOT_FOUND)
		error = self.fail("save_routine", {"action": "run", "routine": "No such routine"}, conv=conv)
		self.assertEqual(error["message"], self_routines.NOT_FOUND)


class TestPersonaRule(FrappeTestCase):
	def test_the_rule_is_there_for_an_agent_with_routines_and_only_then(self):
		with SiteOffers():
			with_routines = framework_of(stand_in(routines_enabled=1))
			without = framework_of(stand_in(routines_enabled=0))
		self.assertEqual(with_routines.count(agent_persona.ROUTINE_FIRST), 1)
		self.assertNotIn(agent_persona.ROUTINE_FIRST, without)
		self.assertNotIn("openclaw", agent_persona.ROUTINE_FIRST.lower())

	def test_a_when_ask_is_a_routine_to_build_and_the_card_comes_in_the_same_turn(self):
		# Live demo 3 (2026-12-07): the exact words are pinned; the persona budget is held by
		# test_agents_self_knowledge.
		self.assertEqual(
			agent_persona.ROUTINE_WHEN,
			'An ask that starts with "when", "whenever", "every time" or "each time" is a routine to '
			"build now, not a task for now: never ask for a sample. After a clean check, save it in the "
			"same turn: that shows the card. Never describe a card in words.",
		)
		with SiteOffers():
			with_routines = framework_of(stand_in(routines_enabled=1))
			without = framework_of(stand_in(routines_enabled=0))
		self.assertEqual(with_routines.count(agent_persona.ROUTINE_WHEN), 1)
		self.assertNotIn(agent_persona.ROUTINE_WHEN, without)
