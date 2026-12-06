"""Routine engine, wave 3 (track B2): the pause inside a running routine, the start order
(door first, then the hourly count), a draft agent's "Try it", the dry run, the read-back
after each write and the money cap (BASE-6).

Reuses the runner fixtures (an agent, a routine helper; the job's commit, the enqueue and the
backoff sleep patched). A bare ``frappe.db.rollback`` (a best-effort notice path that failed)
is swallowed so it never drops the test's transaction; savepoint rollbacks still run."""

from __future__ import annotations

import json
from unittest.mock import patch

import frappe

from jarvis.agents import door, runner
from jarvis.agents import steps as S
from jarvis.chat import user_agents
from jarvis.tests._user_agent_helpers import OWNER
from jarvis.tests.test_agents_runner import ROUTINE, RUN, RUN_STEP
from jarvis.tests.test_agents_runner import TestRoutineRunner as _Runner

SETTINGS = "Jarvis Settings"


class EngineCase(_Runner):
	def setUp(self):
		super().setUp()
		real = frappe.db.rollback

		def rollback(*args, **kwargs):
			if args or kwargs.get("save_point"):
				return real(*args, **kwargs)
			return None  # a bare rollback would end the test's own transaction

		self._start(patch.object(frappe.db, "rollback", side_effect=rollback))

	def pause(self, on: bool = True):
		frappe.db.set_single_value(SETTINGS, user_agents.PAUSE_FLAG, 1 if on else 0)

	def write_step(self):
		return (
			"erp.create_draft",
			{"doctype": "ToDo", "values_from": "todos", "fields": ["description"]},
			"made",
		)

	def failed_runs(self, routine) -> int:
		return frappe.db.get_value(ROUTINE, routine, "failed_runs") or 0


# Item 1: the pause inside a running routine


class TestPauseInsideARun(EngineCase):
	def test_a_run_admitted_before_the_pause_runs_nothing(self):
		routine = self.routine(self.list_step(), self.write_step())
		run = runner.start(routine, trigger="manual", run_user=OWNER)
		self.pause()  # set behind the sweep's back: the job itself must notice
		runner.execute(run)
		row = self.run_row(run)
		self.assertEqual(row.status, "stopped")
		self.assertEqual(row.error, user_agents.PAUSED_SENTENCE)
		self.assertEqual(self.steps_of(run), [])
		self.assertEqual(self.todos(), 2)
		self.assertEqual(self.failed_runs(routine), 0, "a pause never counts to the switch-off")

	def test_a_pause_between_steps_stops_before_the_write(self):
		routine = self.routine(self.list_step(), self.write_step())
		run = runner.start(routine, trigger="manual", run_user=OWNER)
		# Paused once the first step is on record (any other caller sees the same switch).
		paused = lambda: bool(frappe.db.exists(RUN_STEP, {"run": run}))  # noqa: E731
		with patch.object(user_agents, "is_paused", side_effect=paused):
			runner.execute(run)
		row = self.run_row(run)
		self.assertEqual(row.status, "stopped")
		self.assertEqual(row.error, user_agents.PAUSED_SENTENCE)
		self.assertEqual([s.status for s in self.steps_of(run)], ["ok"])
		self.assertEqual(self.todos(), 2, "nothing written")

	def test_an_approved_run_resumed_while_paused_writes_nothing(self):
		run, request = self.park()
		self.approve(request)
		self.assertEqual(self.run_row(run).status, "queued")
		self.pause()
		runner.resume(run, OWNER)
		row = self.run_row(run)
		self.assertEqual(row.status, "stopped")
		self.assertEqual(row.error, user_agents.PAUSED_SENTENCE)
		self.assertEqual(self.todos(), 2)

	def test_an_unreadable_switch_stops_the_run_too(self):
		routine = self.routine(self.list_step())
		run = runner.start(routine, trigger="manual", run_user=OWNER)
		real = frappe.db.get_single_value

		def broken(doctype, fieldname, *args, **kwargs):
			if fieldname == user_agents.PAUSE_FLAG:
				raise RuntimeError("database gone")
			return real(doctype, fieldname, *args, **kwargs)

		with patch.object(frappe.db, "get_single_value", side_effect=broken):
			runner.execute(run)
		self.assertEqual(self.run_row(run).status, "stopped")

	def test_without_a_pause_the_run_completes(self):
		run = self.run_now(self.routine(self.list_step(), self.write_step()))
		self.assertEqual(self.run_row(run).status, "completed")
		self.assertEqual(self.todos(), 4)


# Item 2: the door first, then the hourly count


class TestStartOrder(EngineCase):
	def setUp(self):
		super().setUp()
		self.routine_name = self.routine(self.list_step())
		key = runner._starts_key(self.routine_name)
		self.addCleanup(lambda: frappe.cache.delete(key))
		frappe.cache.delete(key)

	def starts_this_hour(self) -> int:
		raw = frappe.cache.get(runner._starts_key(self.routine_name))
		return int(raw.decode() if isinstance(raw, bytes) else raw or 0)

	def test_a_start_the_door_refuses_uses_no_hourly_start(self):
		self.pause()
		for _i in range(3):
			with self.assertRaises(user_agents.AgentsPausedError):
				runner.start(self.routine_name, trigger="manual", run_user=OWNER)
		self.assertEqual(self.starts_this_hour(), 0)
		self.assertFalse(frappe.db.exists(RUN, {"routine": self.routine_name}))

	def test_a_used_up_budget_uses_no_hourly_start(self):
		with patch.object(door, "DEFAULT_MAX_RUNS", 0), self.assertRaises(door.RunBudgetUsedError):
			runner.start(self.routine_name, trigger="manual", run_user=OWNER)
		self.assertEqual(self.starts_this_hour(), 0)

	def test_a_start_the_hourly_count_refuses_gives_its_run_back(self):
		with patch.object(runner, "MAX_STARTS_PER_HOUR", 1):
			first = runner.start(self.routine_name, trigger="manual", run_user=OWNER)
			frappe.db.set_value(RUN, first, "status", "completed")  # one run at a time
			with self.assertRaises(frappe.ValidationError) as raised:
				runner.start(self.routine_name, trigger="manual", run_user=OWNER)
		self.assertEqual(str(raised.exception), runner.TOO_OFTEN)
		self.assertEqual(door.runs_today(self.agent.name, OWNER), 1)
		self.assertEqual(self.starts_this_hour(), 2)

	def test_a_retry_counts_in_the_same_order(self):
		run = runner.start(self.routine_name, trigger="manual", run_user=OWNER)
		frappe.db.set_value(RUN, run, "status", "failed")
		before = self.starts_this_hour()
		self.pause()
		with self.assertRaises(user_agents.AgentsPausedError):
			runner.retry(run, OWNER)
		self.assertEqual(self.starts_this_hour(), before)


# Item 3 and SLC-RC2: "Try it" (a dry run) and the draft agent


class TestTryIt(EngineCase):
	def notices(self) -> int:
		return frappe.db.count("Notification Log", {"for_user": OWNER})

	def writes_of(self, run) -> int:
		return frappe.db.count("Jarvis Agent Write", {"provenance_name": run})

	def test_a_dry_run_prepares_the_plan_and_writes_nothing(self):
		routine = self.routine(self.list_step(), self.write_step(), ask_first=1)
		before = self.notices()
		run = self.run_now(routine, trigger=runner.DRY_RUN)
		row = self.run_row(run)
		self.assertEqual(row.status, "completed")
		self.assertTrue(row.error.startswith(runner.TEST_DONE), row.error)
		self.assertIn("Will create 2 ToDo drafts.", row.error)
		self.assertFalse(row.approval_request, "a test never asks, even with Ask me first")
		self.assertEqual(self.todos(), 2)
		self.assertEqual(self.writes_of(run), 0)
		self.assertEqual([s.step for s in self.steps_of(run)], ["erp.list", runner.PREPARE])
		state = json.loads(row.state_json)
		self.assertEqual(len(state[S.GATE_KEY]["2"]["items"]), 2)
		self.assertEqual(state.get(S.COMMITTED_KEY), [])
		self.assertEqual(self.notices(), before, "a test sends no notice")

	def test_a_dry_run_never_sends_the_owner_notice(self):
		routine = self.routine(
			self.list_step(), ("notify.owner", {"template": "Found {count}.", "input_from": "todos"})
		)
		before = self.notices()
		run = self.run_now(routine, trigger=runner.DRY_RUN)
		row = self.run_row(run)
		self.assertEqual(row.status, "completed")
		self.assertEqual(self.notices(), before)
		notice = self.steps_of(run)[-1]
		out = json.loads(notice.output_json)
		self.assertEqual((out["sent_to"], out["test"], out["text"]), (None, True, "Found 2."))

	def test_a_failed_dry_run_does_not_count_to_the_switch_off(self):
		routine = self.routine(("erp.list", {"doctype": "Item Price", "fields": ["name"]}, "prices"))
		before = self.notices()
		run = self.run_now(routine, trigger=runner.DRY_RUN)
		self.assertEqual(self.run_row(run).status, "failed")
		self.assertEqual(self.failed_runs(routine), 0)
		self.assertEqual(self.notices(), before)
		# A real failure still counts.
		self.run_now(routine)
		self.assertEqual(self.failed_runs(routine), 1)

	def test_a_dry_run_leaves_a_waiting_real_run_alone(self):
		run, request = self.park()
		routine = self.run_row(run).routine
		with self.assertRaises(runner.RoutineBusy) as raised:
			runner.start(routine, trigger=runner.DRY_RUN, run_user=OWNER)
		self.assertEqual(str(raised.exception), runner.WAITS_FOR_ANSWER)
		self.assertEqual(self.run_row(run).status, "waiting_approval")
		self.assertEqual(frappe.db.get_value("Jarvis Approval Request", request, "status"), "Pending")

	def test_a_write_in_a_test_run_is_refused_if_it_is_ever_reached(self):
		ctx = S.StepContext(
			run="x",
			routine="x",
			title="",
			agent=self.agent.name,
			run_user=OWNER,
			step_no=2,
			label="",
			state={},
			max_items=50,
			max_model_calls=60,
			model_calls=0,
			test=True,
		)
		with self.assertRaises(S.StepError) as raised:
			runner._check_writer(ctx)
		self.assertEqual(raised.exception.code, "test_run")

	def test_the_door_kind_of_each_trigger(self):
		self.assertEqual(runner.door_kind(runner.DRY_RUN), "try")
		for trigger in ("manual", "schedule", "document_event"):
			self.assertEqual(runner.door_kind(trigger), "routine")


class TestDraftAgentTry(EngineCase):
	def setUp(self):
		super().setUp()
		self.draft = self.make_agent(agent_name="Draft bot", tools_json=self.agent.tools_json, is_draft=1)
		self.forget_budget(self.draft.name)
		self.draft_routine = self.routine(self.list_step(), self.write_step(), agent=self.draft.name)

	def test_the_owner_may_try_a_routine_of_a_draft(self):
		run = self.run_now(self.draft_routine, trigger=runner.DRY_RUN)
		row = self.run_row(run)
		self.assertEqual(row.status, "completed", row.error)
		self.assertTrue(row.error.startswith(runner.TEST_DONE))
		self.assertEqual(self.todos(), 2)
		self.assertEqual(door.runs_today(self.draft.name, OWNER), 1, "a try counts as a run")

	def test_a_real_run_of_a_draft_is_refused_and_counts_nothing(self):
		for trigger in ("manual", "schedule", "document_event"):
			with self.subTest(trigger=trigger), self.assertRaisesRegex(frappe.PermissionError, "draft"):
				if trigger != "manual":
					frappe.db.set_value(ROUTINE, self.draft_routine, "enabled", 1)
				runner.start(self.draft_routine, trigger=trigger, run_user=OWNER)
		self.assertFalse(frappe.db.exists(RUN, {"routine": self.draft_routine}))
		self.assertEqual(door.runs_today(self.draft.name, OWNER), 0)

	def test_a_retry_of_a_try_stays_a_try(self):
		run = runner.start(self.draft_routine, trigger=runner.DRY_RUN, run_user=OWNER)
		frappe.db.set_value(RUN, run, "status", "failed")
		again = runner.retry(run, OWNER)
		self.assertEqual(self.run_row(again).trigger, runner.DRY_RUN)
		runner.execute(again)
		self.assertEqual(self.todos(), 2)


# The inherited runner tests run in their own module, not again here.
for _name in [n for n in dir(_Runner) if n.startswith("test_")]:
	setattr(EngineCase, _name, None)
