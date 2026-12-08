"""SLC-RC2 "Try it" starter (wave 4, track T): the ``api_routines.try_routine`` endpoint and the
``test`` key of a RunDTO (``try_result``).

Reuses the engine fixtures (an agent, a routine helper; the job's commit, the enqueue and the
backoff sleep patched; ``_wipe`` deletes what a commit could keep). Runs and routines of
``OTHER`` (a person the agent is shared with) are wiped here too. ``TryCase`` is shared with
``test_agents_try_builder`` (import this module there, not the class, so the loader does not run
its fixtures twice)."""

from __future__ import annotations

from unittest import mock

import frappe

from jarvis.agents import api_routines, door, runner, step_registry
from jarvis.agents import steps as S
from jarvis.tests import test_agents_engine_b2 as b2
from jarvis.tests._user_agent_helpers import OTHER, OWNER, _as
from jarvis.tests.test_agents_runner import ROUTINE, RUN, RUN_STEP
from jarvis.tools import _agent_run_ctx
from jarvis.tools.registry import dispatch


class TryCase(b2.EngineCase):
	"""The engine fixtures without the runner's own tests (they run in their own module). The
	base classes are reached through their module, so this module holds no other test class."""

	def setUp(self):
		super().setUp()
		self.addCleanup(self._wipe_other)
		self.addCleanup(_agent_run_ctx.clear_session_key)
		self.addCleanup(lambda: setattr(frappe.flags, "in_agent_routine", False))
		self.title = f"Try {self.marker}"

	def _wipe_other(self):
		runs = frappe.get_all(RUN, filters={"run_user": OTHER}, pluck="name")
		if runs:
			frappe.db.delete(RUN_STEP, {"run": ["in", runs]})
			frappe.db.delete(RUN, {"name": ["in", runs]})
		routines = frappe.get_all(ROUTINE, filters={"routine_owner": OTHER}, pluck="name")
		if routines:
			frappe.db.delete("Jarvis Routine Step", {"parent": ["in", routines]})
			frappe.db.delete(ROUTINE, {"name": ["in", routines]})

	def writer(self, **values) -> str:
		return self.routine(self.list_step(), self.write_step(), title=self.title, **values)

	def tool(self, user=OWNER, **args):
		with _as(user):
			return dispatch("try_routine", args)

	def dto(self, run, user=OWNER) -> dict:
		with _as(user):
			return api_routines.get_run(run)["data"]

	def other_copy(self, routine) -> str:
		self.share(OTHER)
		with _as(OTHER):
			return api_routines.copy_routine(routine)["data"]["name"]


for _name in dir(b2.EngineCase):
	if _name.startswith("test"):
		setattr(TryCase, _name, None)  # not callable: the loader leaves it out


# Item 1: the endpoint and the RunDTO


class TestTryEndpoint(TryCase):
	def test_try_starts_a_test_run_and_returns_its_run_view(self):
		routine = self.writer()
		with _as(OWNER):
			out = api_routines.try_routine(routine)
		self.assertTrue(out["ok"])
		data = out["data"]
		self.assertEqual(
			(data["trigger"], data["status"], data["routine"]), (runner.DRY_RUN, "queued", routine)
		)
		self.assertEqual(data["test"]["finished"], 0)
		self.assertEqual(data["test"]["sentence"], "")
		self.enqueue.assert_called_once()

	def test_the_finished_run_shows_the_plan_and_changes_nothing(self):
		routine = self.writer(ask_first=1)
		with _as(OWNER):
			run = api_routines.try_routine(routine)["data"]["name"]
		runner.execute(run)
		data = self.dto(run)
		test = data["test"]
		self.assertEqual(data["status"], "completed")
		self.assertEqual(test["finished"], 1)
		self.assertEqual(test["sentence"], runner.TEST_DONE)
		self.assertIn("Will create 2 ToDo drafts.", test["will"])
		self.assertEqual(test["changes_total"], 2)
		self.assertEqual(len(test["changes"]), 2)
		self.assertIn("description", test["changes"][0])
		self.assertIn("description", test["labels"])
		self.assertEqual((test["notes"], test["notices"]), ([], []))
		self.assertFalse(data["approval"], "a test never asks")
		self.assertEqual(self.todos(), 2, "nothing was written")
		self.assertEqual(frappe.db.count("Jarvis Agent Write", {"provenance_name": run}), 0)

	def test_the_notice_text_shows_instead_of_being_sent(self):
		routine = self.routine(
			self.list_step(), ("notify.owner", {"template": "Found {count}.", "input_from": "todos"})
		)
		before = frappe.db.count("Notification Log", {"for_user": OWNER})
		with _as(OWNER):
			run = api_routines.try_routine(routine)["data"]["name"]
		runner.execute(run)
		test = self.dto(run)["test"]
		self.assertEqual(test["notices"], ["Found 2."])
		self.assertEqual((test["will"], test["changes"], test["changes_total"]), ([], [], 0))
		self.assertEqual(frappe.db.count("Notification Log", {"for_user": OWNER}), before)

	def test_the_test_notice_step_says_who_it_would_tell_never_none(self):
		routine = self.routine(
			self.list_step(), ("notify.owner", {"template": "Found {count}.", "input_from": "todos"})
		)
		with _as(OWNER):
			run = api_routines.try_routine(routine)["data"]["name"]
		runner.execute(run)
		data = self.dto(run)
		self.assertEqual(data["steps"][-1]["output_summary"], f"Would notify: {OWNER}")
		self.assertFalse(data["error"], "a finished test is no error")
		# an older row, written before the key was renamed
		step = self.steps_of(run)[-1]
		frappe.db.set_value(
			"Jarvis Routine Run Step",
			step.name,
			"output_json",
			S.dumps({"sent_to": None, "text": "Found 2.", "test": True}),
		)
		self.assertEqual(self.dto(run)["steps"][-1]["output_summary"], f"Would notify: {OWNER}")

	def test_a_real_run_has_no_test_and_the_last_run_says_its_trigger(self):
		routine = self.writer()
		real = self.run_now(routine)
		self.assertIsNone(self.dto(real)["test"])
		with _as(OWNER):
			tried = api_routines.try_routine(routine)["data"]["name"]
			last = api_routines.get_routine(routine)["data"]["last_run"]
		self.assertEqual((last["name"], last["trigger"]), (tried, runner.DRY_RUN))
		with _as(OWNER):
			listed = api_routines.list_runs(routine)["data"]
		by_name = {r["name"]: r for r in listed}
		self.assertIsNone(by_name[real]["test"])
		self.assertEqual(by_name[tried]["test"]["finished"], 0)

	def test_only_the_routine_owner_may_try_it(self):
		routine = self.writer()
		self.share(OTHER)
		with _as(OTHER), self.assertRaises(frappe.PermissionError):
			api_routines.try_routine(routine)
		self.assertFalse(frappe.db.exists(RUN, {"routine": routine}))

	def test_a_copy_on_a_shared_agent_may_be_tried_by_its_owner(self):
		copy = self.other_copy(self.writer())
		with _as(OTHER):
			data = api_routines.try_routine(copy)["data"]
		self.assertEqual((data["run_user"], data["trigger"]), (OTHER, runner.DRY_RUN))

	def test_the_owner_may_try_a_routine_of_a_draft_agent(self):
		draft = self.make_agent(agent_name="Draft bot", tools_json=self.agent.tools_json, is_draft=1)
		self.forget_budget(draft.name)
		routine = self.routine(self.list_step(), self.write_step(), agent=draft.name)
		with _as(OWNER):
			run = api_routines.try_routine(routine)["data"]["name"]
		runner.execute(run)
		self.assertEqual(self.dto(run)["test"]["sentence"], runner.TEST_DONE)
		self.assertEqual(door.runs_today(draft.name, OWNER), 1, "a try counts as a run")
		with _as(OWNER), self.assertRaisesRegex(frappe.PermissionError, "draft"):
			api_routines.run_routine_now(routine)

	def test_a_try_never_replaces_a_run_that_waits_for_an_answer(self):
		run, _request = self.park()
		routine = self.run_row(run).routine
		with _as(OWNER), self.assertRaises(runner.RoutineBusy):
			api_routines.try_routine(routine)
		self.assertEqual(self.run_row(run).status, "waiting_approval")


class TestTryResult(TryCase):
	def entry(self, n: int) -> dict:
		return {"step": 2, "args": {"doctype": "ToDo"}, "shown": {"description": f"Item {n}"}}

	def test_the_changes_are_capped_and_the_total_is_kept(self):
		entries = [self.entry(n) for n in range(api_routines.MAX_GATE_ITEMS + 5)]
		state = {
			S.GATE_KEY: {"2": {"items": entries, "will": ["Will create 55 ToDo drafts.", 7]}},
			S.NOTES_KEY: ["1 change was skipped.", None],
		}
		out = api_routines.try_result("completed", state, ["Hello."])
		self.assertEqual(len(out["changes"]), api_routines.MAX_GATE_ITEMS)
		self.assertEqual(out["changes_total"], api_routines.MAX_GATE_ITEMS + 5)
		self.assertEqual(out["will"], ["Will create 55 ToDo drafts."])
		self.assertEqual(out["notes"], ["1 change was skipped."])
		self.assertEqual(out["notices"], ["Hello."])
		self.assertEqual((out["finished"], out["sentence"]), (1, runner.TEST_DONE))

	def test_a_run_that_failed_or_still_runs_has_no_test_sentence(self):
		for status, finished in (("queued", 0), ("running", 0), ("failed", 1), ("stopped", 1)):
			with self.subTest(status=status):
				out = api_routines.try_result(status, {}, [])
				self.assertEqual((out["finished"], out["sentence"]), (finished, ""))
				self.assertEqual((out["changes"], out["will"], out["notes"]), ([], [], []))

	def test_an_unreadable_state_gives_an_empty_result(self):
		out = api_routines.try_result("completed", "not a dict", [])
		self.assertEqual((out["changes"], out["notes"]), ([], []))


# A step that fails the save checks: a person reads a plain sentence, the model keeps the detail

TECHNICAL = "Step 3 has output_schema in short form. Write it in full, for example {type: object, ...}."


class TestStepRefusalWords(TryCase):
	def _bad_steps(self):
		return mock.patch.object(step_registry, "check_shape", side_effect=frappe.ValidationError(TECHNICAL))

	def test_try_it_and_run_now_say_it_plainly_and_keep_the_detail(self):
		routine = self.writer()
		for endpoint in (api_routines.try_routine, api_routines.run_routine_now):
			with self.subTest(endpoint=endpoint.__name__):
				frappe.local.response.pop("detail", None)
				with _as(OWNER), self._bad_steps(), self.assertRaises(frappe.ValidationError) as raised:
					endpoint(routine)
				self.assertEqual(str(raised.exception), api_routines.STEP_REFUSAL)
				self.assertEqual(frappe.local.response.get("detail"), TECHNICAL)
				self.assertNotIn(TECHNICAL, frappe.as_json(frappe.local.message_log))
		self.assertFalse(frappe.db.exists(RUN, {"routine": routine}))

	def test_another_refusal_keeps_its_own_words(self):
		routine = self.writer()
		with (
			_as(OWNER),
			mock.patch.object(
				runner, "_admit_and_count", side_effect=frappe.ValidationError("Over the budget.")
			),
			self.assertRaises(frappe.ValidationError) as raised,
		):
			api_routines.try_routine(routine)
		self.assertEqual(str(raised.exception), "Over the budget.")

	def test_the_model_path_keeps_the_detailed_sentence(self):
		routine = self.writer()
		with self._bad_steps():
			out = self.tool(routine=routine)
			with self.assertRaises(frappe.ValidationError) as raised:
				runner.start(routine, trigger="manual", run_user=OWNER)
		self.assertFalse(out["started"])
		self.assertEqual(out["problems"], [TECHNICAL])
		self.assertEqual(str(raised.exception), TECHNICAL)
