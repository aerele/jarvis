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


# The inherited runner tests run in their own module, not again here.
for _name in [n for n in dir(_Runner) if n.startswith("test_")]:
	setattr(EngineCase, _name, None)
