"""SLC-RC2 / BLD-5 (wave 4, track T): the builder's ``try_routine`` tool. It starts only a test
run, only for a routine the session user owns on an agent they own, reads the result back, and is
refused outside the main chat exactly like ``propose_agent`` / ``save_agent``.

Fixtures: ``TryCase`` (``test_agents_try_it``)."""

from __future__ import annotations

import frappe

from jarvis.agents import builder, runner
from jarvis.chat import collaboration_tools, role_profiles, user_agents
from jarvis.exceptions import PermissionDeniedError
from jarvis.tests import test_agents_try_it as t
from jarvis.tests._user_agent_helpers import OTHER, OWNER
from jarvis.tests.test_agents_runner import RUN
from jarvis.tools import _agent_run_ctx


class TestBuilderTry(t.TryCase):
	def test_the_builder_starts_a_test_run_and_reads_what_it_would_do(self):
		routine = self.writer()
		out = self.tool(routine=routine)
		self.assertTrue(out["started"], out)
		run = out["run"]
		self.assertEqual(self.run_row(run).trigger, runner.DRY_RUN)
		self.assertIn(f"run={run}", out["note"])
		waiting = self.tool(run=run)
		self.assertEqual((waiting["finished"], waiting["note"]), (False, builder.TRY_RUNNING))
		runner.execute(run)
		done = self.tool(run=run)
		self.assertTrue(done["finished"])
		self.assertEqual(done["result"], runner.TEST_DONE)
		self.assertIn("Will create 2 ToDo drafts.", done["will"])
		self.assertEqual(done["changes_total"], 2)
		self.assertEqual(done["summary"], "", "a finished test stores no error text")
		self.assertEqual(self.todos(), 2, "the builder's try writes nothing")

	def test_a_routine_is_found_by_its_exact_title(self):
		routine = self.writer()
		out = self.tool(routine=self.title)
		self.assertEqual((out["started"], out["routine"]), (True, routine))

	def test_a_failed_test_says_why(self):
		routine = self.routine(("erp.list", {"doctype": "Item Price", "fields": ["name"]}, "prices"))
		run = self.tool(routine=routine)["run"]
		runner.execute(run)
		out = self.tool(run=run)
		self.assertEqual((out["status"], out["note"]), ("failed", builder.TRY_FAILED.format(routine)))
		self.assertTrue(out["error"])
		self.assertEqual(out["reasons"], [])  # the step itself failed: no per-item errors
		# The run's own per-item errors ride along, error text only.
		item = {"step_no": 1, "item": 0, "input": {"name": "IP-1"}, "errors": ["no price for IP-1"]}
		frappe.db.set_value(RUN, run, "exceptions_json", frappe.as_json([item]))
		self.assertEqual(self.tool(run=run)["reasons"], ["Step 1: no price for IP-1"])
		self.assertIn(f"routine={routine}", out["note"], "save again with this routine to change it")

	def test_only_ever_a_dry_run(self):
		routine = self.writer()
		self.tool(routine=routine)
		triggers = frappe.get_all(RUN, filters={"routine": routine}, pluck="trigger")
		self.assertEqual(triggers, [runner.DRY_RUN])

	def test_a_routine_not_on_an_agent_the_user_owns_is_refused(self):
		copy = self.other_copy(self.writer())
		with self.assertRaises(frappe.PermissionError) as raised:
			self.tool(user=OTHER, routine=copy)
		self.assertEqual(str(raised.exception), builder.TRY_NOT_YOURS)
		with self.assertRaises(frappe.PermissionError):
			self.tool(user=OTHER, routine=self.writer())  # the owner's own routine
		self.assertFalse(frappe.db.exists(RUN, {"run_user": OTHER}))

	def test_a_missing_routine_gets_the_same_words(self):
		with self.assertRaises(frappe.PermissionError) as raised:
			self.tool(routine="no-such-routine")
		self.assertEqual(str(raised.exception), builder.TRY_NOT_YOURS)

	def test_only_the_users_own_test_runs_can_be_read(self):
		routine = self.writer()
		real = self.run_now(routine)
		with self.assertRaises(frappe.PermissionError):
			self.tool(run=real)  # a real run is not a test
		tried = self.tool(routine=routine)["run"]
		self.share(OTHER)
		with self.assertRaises(frappe.PermissionError):
			self.tool(user=OTHER, run=tried)
		with self.assertRaises(frappe.PermissionError):
			self.tool(run="no-such-run")

	def test_a_start_the_runner_refuses_comes_back_in_plain_words(self):
		run, _request = self.park()
		out = self.tool(routine=self.run_row(run).routine)
		self.assertFalse(out["started"])
		self.assertEqual(out["problems"], [runner.WAITS_FOR_ANSWER])
		self.assertEqual(out["note"], builder.TRY_NOT_STARTED)
		self.assertEqual(self.run_row(run).status, "waiting_approval")


class TestBuilderTryIsMainChatOnly(t.TryCase):
	def test_refused_in_an_agents_own_web_chat(self):
		routine = self.writer()
		_agent_run_ctx.set_session_key(f"agent:{self.agent.agent_id}:dashboard:jarvis-chat-x-1")
		with self.assertRaisesRegex(PermissionDeniedError, "cannot build or change agents"):
			self.tool(routine=routine)
		self.assertFalse(frappe.db.exists(RUN, {"routine": routine}))

	def test_refused_in_a_telegram_session(self):
		routine = self.writer()
		_agent_run_ctx.set_session_key(f"agent:{self.agent.agent_id}:telegram:direct:42")
		with self.assertRaises(PermissionDeniedError):
			self.tool(routine=routine)
		self.assertFalse(frappe.db.exists(RUN, {"routine": routine}))

	def test_refused_in_a_routine_run(self):
		routine = self.writer()
		frappe.flags.in_agent_routine = True
		frappe.flags.agent_routine_agent = self.agent.name
		with self.assertRaises(PermissionDeniedError):
			self.tool(routine=routine)
		self.assertFalse(frappe.db.exists(RUN, {"routine": routine}))

	def test_the_call_limiter_never_lets_an_agent_call_it(self):
		key = f"agent:{self.agent.agent_id}:dashboard:jarvis-chat-x-1"
		self.assertIsNotNone(user_agents.tool_refusal(key, OWNER, "try_routine"))
		self.assertIsNotNone(user_agents.tool_refusal(key, OWNER, "jarvis__try_routine"))

	def test_it_is_a_builder_tool_never_picked_nor_shared(self):
		self.assertIn("try_routine", user_agents.AGENT_BUILDER_TOOLS)
		self.assertNotIn("try_routine", user_agents.pickable_tools())
		self.assertEqual(collaboration_tools.tool_kind("try_routine"), "refused")
		self.assertIn("jarvis__try_routine", role_profiles.standard_tools_allow())

	def test_the_guide_names_it_and_stays_under_its_cap(self):
		guide = builder.guide_text()
		self.assertIn("jarvis__try_routine(routine=", guide)
		self.assertIn("jarvis__try_routine(run=", guide)
		self.assertLess(len(guide), 8000)
