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


# The inherited runner tests run in their own module, not again here.
for _name in [n for n in dir(_Runner) if n.startswith("test_")]:
	setattr(EngineCase, _name, None)
