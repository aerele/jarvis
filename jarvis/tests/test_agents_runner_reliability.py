"""Routine runner reliability fixes (contract Amendments 19): one run at a time, an
approval has an age, and access is checked before every step."""

from __future__ import annotations

from unittest.mock import patch

import frappe

from jarvis.agents import door, routine_store, runner, triggers
from jarvis.tests._user_agent_helpers import OWNER
from jarvis.tests.test_agents_runner import RUN
from jarvis.tests.test_agents_runner import TestRoutineRunner as _Base

BUSY_MANUAL = "This routine is already running. Wait for it to finish, or stop it first."


class TestRunnerReliability(_Base):
	"""Reuses the runner fixtures; the inherited tests are switched off below."""

	def enabled_routine(self, *steps):
		routine = self.routine(*(steps or (self.list_step(),)))
		routine_store.set_enabled(routine, True, owner=OWNER)
		return routine

	# R6: one run of a routine at a time

	def test_manual_start_refused_while_a_run_is_queued(self):
		routine = self.routine(self.list_step())
		first = runner.start(routine, trigger="manual", run_user=OWNER)
		with self.assertRaises(frappe.ValidationError) as ctx:
			runner.start(routine, trigger="manual", run_user=OWNER)
		self.assertEqual(str(ctx.exception), BUSY_MANUAL)
		self.assertEqual(frappe.db.count(RUN, {"routine": routine}), 1)
		self.assertEqual(
			door.runs_today(self.agent.name, OWNER), 1
		)  # the refused start used no run of the budget
		runner.execute(first)

	def test_manual_start_refused_while_a_run_is_running(self):
		routine = self.routine(self.list_step())
		first = runner.start(routine, trigger="manual", run_user=OWNER)
		frappe.db.set_value(RUN, first, "status", "running")
		with self.assertRaises(frappe.ValidationError):
			runner.start(routine, trigger="manual", run_user=OWNER)

	def test_start_refused_while_a_run_waits_for_approval(self):
		routine = self.gated()
		run = self.run_now(routine)
		self.assertEqual(self.run_row(run).status, "waiting_approval")
		for trigger in ("manual", "schedule", "document_event"):
			with self.subTest(trigger=trigger):
				if trigger != "manual":
					routine_store.set_enabled(routine, True, owner=OWNER)
				with self.assertRaises(frappe.ValidationError):
					runner.start(
						routine,
						trigger=trigger,
						run_user=OWNER,
						context={"dedupe_key": f"{self.marker}-{trigger}"},
					)
		self.assertEqual(frappe.db.count(RUN, {"routine": routine}), 1)

	def test_schedule_and_document_event_starts_skip_every_active_status(self):
		routine = self.enabled_routine()
		first = runner.start(routine, trigger="manual", run_user=OWNER)
		for status in ("queued", "running", "waiting_approval"):
			frappe.db.set_value(RUN, first, "status", status)
			for trigger in ("schedule", "document_event"):
				with self.subTest(status=status, trigger=trigger), self.assertRaises(frappe.ValidationError):
					runner.start(
						routine,
						trigger=trigger,
						run_user=OWNER,
						context={"dedupe_key": f"{self.marker}-{status}-{trigger}"},
					)
		self.assertEqual(frappe.db.count(RUN, {"routine": routine}), 1)

	def test_a_busy_trigger_start_is_skipped_quietly(self):
		routine = self.enabled_routine()
		runner.start(routine, trigger="manual", run_user=OWNER)
		with patch.object(triggers, "note_skipped") as note, patch.object(frappe, "log_error") as log:
			started = triggers._start(routine, "schedule", OWNER, {"dedupe_key": f"{self.marker}-slot-1"})
		self.assertFalse(started)
		note.assert_not_called()  # no notice to the person
		log.assert_not_called()  # and no error log: a line in the site log only
		self.assertEqual(frappe.db.count(RUN, {"routine": routine}), 1)

	def test_a_finished_run_lets_the_next_start_through(self):
		routine = self.enabled_routine()
		first = self.run_now(routine)
		self.assertEqual(self.run_row(first).status, "completed")
		self.assertTrue(runner.start(routine, trigger="manual", run_user=OWNER))

	def test_another_routine_is_not_blocked(self):
		a, b = self.routine(self.list_step()), self.routine(self.list_step())
		runner.start(a, trigger="manual", run_user=OWNER)
		self.assertTrue(runner.start(b, trigger="manual", run_user=OWNER))

	def test_the_busy_check_runs_under_a_row_lock_on_the_routine(self):
		"""Two starts in parallel: the second waits on the lock and then sees the first run."""
		routine = self.routine(self.list_step())
		seen = []
		real = frappe.db.get_value

		def spy(doctype, filters=None, fieldname="name", *args, **kw):
			if doctype == runner.ROUTINE and kw.get("for_update"):
				seen.append(frappe.db.count(RUN, {"routine": routine}))
			return real(doctype, filters, fieldname, *args, **kw)

		with patch.object(frappe.db, "get_value", side_effect=spy):
			runner.start(routine, trigger="manual", run_user=OWNER)
			with self.assertRaises(frappe.ValidationError):
				runner.start(routine, trigger="manual", run_user=OWNER)
		self.assertEqual(len(seen), 2)  # both starts took the lock before looking for a run
		self.assertEqual(seen, [0, 1])  # the second one locked after the first run existed

	def test_retry_refused_while_a_newer_run_is_active(self):
		routine = self.routine(self.list_step())
		old = runner.start(routine, trigger="manual", run_user=OWNER)
		frappe.db.set_value(RUN, old, {"status": "failed", "current_step": 1})
		runner.start(routine, trigger="manual", run_user=OWNER)
		with self.assertRaises(frappe.ValidationError):
			runner.retry(old, OWNER)


for _name in [n for n in dir(_Base) if n.startswith("test_")]:
	setattr(TestRunnerReliability, _name, None)  # the unittest loader skips a non-callable
