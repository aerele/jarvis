"""Routine runner reliability fixes (contract Amendments 19): one run at a time, an
approval has an age, and access is checked before every step."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import patch

import frappe
from frappe.utils import now_datetime

from jarvis.agents import door, routine_store, runner, triggers
from jarvis.tests._user_agent_helpers import OTHER, OWNER, _as
from jarvis.tests.test_agents_runner import APPROVAL, RUN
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

	# R7: an approval has an age

	def failed_after_one_write(self):
		"""A gated run that wrote item 1 and failed on item 2; returns (run, request)."""
		run, request = self.park()
		self.approve(request)
		real = runner._write
		calls = []

		def second_fails(tool, args, run_name):
			calls.append(args)
			if len(calls) == 2:
				return {"ok": False, "error": {"code": "InvalidArgumentError", "message": "Bad value."}}
			return real(tool, args, run_name)

		with patch("jarvis.agents.runner._write", side_effect=second_fails):
			runner.resume(run, OWNER)
		self.assertEqual(self.run_row(run).status, "failed")
		self.assertEqual(self.todos(), 3)
		self.forget_budget(self.agent.name)
		return run, request

	def test_retry_of_a_failed_run_within_24_hours_reuses_the_approval(self):
		run, _request = self.failed_after_one_write()
		retry = runner.retry(run, OWNER)
		runner.execute(retry)
		self.assertEqual(self.run_row(retry).status, "completed")
		self.assertEqual(self.todos(), 4)  # item 1 not written again, item 2 written now
		self.assertEqual([s.step_no for s in self.steps_of(retry)], [3])  # the gate did not ask again

	def test_retry_of_a_stopped_run_asks_again_and_never_reuses_the_gate(self):
		run, _request = self.failed_after_one_write()
		frappe.db.set_value(RUN, run, "status", "stopped")  # the person pressed Stop mid-write
		retry = runner.retry(run, OWNER)
		runner.execute(retry)
		row = self.run_row(retry)
		self.assertEqual(row.status, "waiting_approval")  # parked at the gate again
		self.assertNotEqual(row.approval_request, _request)
		self.assertEqual(self.todos(), 3)  # nothing written without a new approval
		self.approve(row.approval_request)
		runner.resume(retry, OWNER)
		self.assertEqual(self.run_row(retry).status, "completed")
		self.assertEqual(self.todos(), 4)  # the committed item was still not written twice

	def test_retry_of_a_failed_run_with_an_old_approval_asks_again(self):
		run, request = self.failed_after_one_write()
		old = now_datetime() - timedelta(hours=24, minutes=1)
		frappe.db.set_value(APPROVAL, request, "decided_at", old)
		retry = runner.retry(run, OWNER)
		runner.execute(retry)
		row = self.run_row(retry)
		self.assertEqual(row.status, "waiting_approval")
		self.assertEqual(self.todos(), 3)

	def test_a_write_step_refuses_an_approval_older_than_24_hours(self):
		run, request = self.park()
		self.approve(request)
		old = now_datetime() - timedelta(hours=24, minutes=1)
		frappe.db.set_value(APPROVAL, request, "decided_at", old)
		runner.resume(run, OWNER)
		row = self.run_row(run)
		self.assertEqual(row.status, "failed")
		self.assertEqual(self.todos(), 2)
		self.assertIn("Approve again", row.error)

	# R10: access is checked before every step

	def two_read_routine(self):
		self.share(OTHER)
		return self.routine(self.list_step(), ("erp.list", self.list_step()[1], "again"), owner=OTHER)

	def run_and_cut(self, cut):
		"""Run a two step routine as OTHER; ``cut`` runs right after step 1 finishes."""
		routine = self.two_read_routine()
		run = runner.start(routine, trigger="manual", run_user=OTHER)
		real = runner.HANDLERS["erp.list"]
		calls = []

		def handler(ctx, params):
			calls.append(ctx.step_no)
			out = real(ctx, params)
			if len(calls) == 1:
				cut()
			return out

		with patch.dict(runner.HANDLERS, {"erp.list": handler}):
			runner.execute(run)
		return run, calls

	def test_unshare_between_steps_stops_before_the_next_step(self):
		run, calls = self.run_and_cut(self.share)  # unshared
		self.assertEqual(calls, [1])  # step 2 never ran
		row = self.run_row(run)
		self.assertEqual((row.status, row.error), ("failed", runner.LOST_ACCESS))

	def test_a_disabled_person_stops_before_the_next_step(self):
		self.addCleanup(lambda: frappe.db.set_value("User", OTHER, "enabled", 1))
		run, calls = self.run_and_cut(lambda: frappe.db.set_value("User", OTHER, "enabled", 0))
		self.assertEqual(calls, [1])
		self.assertEqual(self.run_row(run).status, "failed")

	def test_access_kept_runs_every_step(self):
		run, calls = self.run_and_cut(lambda: None)
		self.assertEqual(calls, [1, 2])
		self.assertEqual(self.run_row(run).status, "completed")


for _name in [n for n in dir(_Base) if n.startswith("test_")]:
	setattr(TestRunnerReliability, _name, None)  # the unittest loader skips a non-callable
