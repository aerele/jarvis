"""Security review finding 1: a document event never locks a routine row, or does the door,
budget and hourly-cap work, inside the transaction of the person who saved the record. The
save only does plain reads and hands its starts to a job that runs after the commit.

``runner.start`` is mocked except where a test says so; nothing here commits."""

from __future__ import annotations

import json
from unittest.mock import patch

import frappe

from jarvis.agents import runner, trigger_pending, triggers
from jarvis.tests._user_agent_helpers import OWNER
from jarvis.tests.test_agents_review_fixes import TriggerCase

PENDING = "Jarvis Routine Pending"
REAL_DEFER = triggers._defer_starts  # before any test patches it
REAL_START = runner.start


def busy(*_args, **_kwargs):
	raise runner.RoutineBusy("busy")


class TestDeferredStarts(TriggerCase):
	def setUp(self):
		super().setUp()
		frappe.db.delete(PENDING)
		self._start(patch("jarvis.agents.trigger_pending.site_busy", return_value=False))
		self._start(patch("jarvis.agents.triggers.note_skipped"))
		# The real hand-off: the inline step of the base class is replaced by a recorder.
		self.handoff = self._start(patch("jarvis.agents.triggers._defer_starts"))

	def handed_off(self) -> list[dict]:
		return [start for call in self.handoff.call_args_list for start in call.args[0]]

	def test_a_save_with_twenty_listening_routines_takes_no_row_lock(self):
		names = {self.doc_routine() for _ in range(triggers.MAX_ENABLED_EVENT_ROUTINES)}
		# The real runner, so a start made inside the save (the old code) would show its locks.
		self._start(patch("jarvis.agents.runner.start", wraps=REAL_START))
		lock = self._start(patch("jarvis.agents.runner._lock_routine", wraps=runner._lock_routine))
		with patch.object(frappe.db, "sql", wraps=frappe.db.sql) as sql:
			self.todo()
		locking = [str(c.args[0]) for c in sql.call_args_list if "for update" in str(c.args[0]).lower()]
		self.assertEqual(locking, [])
		lock.assert_not_called()
		self.assertEqual(self.handoff.call_count, 1)  # one hand-off for the event, however many routines
		self.assertEqual({s["routine"] for s in self.handed_off()}, names)
		self.assertTrue(all(s["owner"] == OWNER for s in self.handed_off()))

	def test_the_hand_off_runs_only_after_the_commit(self):
		with patch("frappe.enqueue") as enqueue:
			REAL_DEFER([{"routine": "R"}])
		enqueue.assert_called_once()
		self.assertEqual(enqueue.call_args.args[0], triggers.DEFERRED_JOB)
		# Frappe runs after_commit work on commit and drops it on a rollback (Database.rollback),
		# so a save that rolls back never enqueues the job.
		self.assertTrue(enqueue.call_args.kwargs["enqueue_after_commit"])
		self.assertEqual(enqueue.call_args.kwargs["starts"], [{"routine": "R"}])

	def test_the_deferred_step_starts_each_routine_as_its_owner(self):
		name = self.doc_routine()
		doc = self.todo()
		triggers.run_deferred_starts(self.handed_off())
		self.start.assert_called_once()
		args, kwargs = self.start.call_args
		self.assertEqual(args[0], name)
		self.assertEqual(kwargs["run_user"], OWNER)
		self.assertEqual(kwargs["trigger"], "document_event")
		self.assertEqual(kwargs["context"]["docname"], doc.name)
		self.assertTrue(kwargs["context"]["dedupe_key"].startswith(f"{name}:"))

	def test_a_rolled_back_save_starts_nothing(self):
		self.doc_routine()
		frappe.db.savepoint("deferred_test_save")
		self.todo()
		frappe.db.rollback(save_point="deferred_test_save")
		starts = self.handed_off()
		self.assertTrue(starts)  # a savepoint rollback keeps after_commit work: the job still runs
		triggers.run_deferred_starts(starts)
		self.start.assert_not_called()  # the record is not there, so nothing starts

	def test_a_rolled_back_later_save_of_a_kept_record_starts_nothing(self):
		self.doc_routine()
		doc = self.todo()
		self.handoff.reset_mock()
		frappe.db.savepoint("deferred_test_update")
		doc.description = "second"
		doc.save(ignore_permissions=True)
		frappe.db.rollback(save_point="deferred_test_update")
		triggers.run_deferred_starts(self.handed_off())
		self.start.assert_not_called()  # the record is back at its older version

	def test_a_busy_routine_keeps_the_deferred_start(self):
		name = self.doc_routine()
		doc = self.todo()
		self.start.side_effect = busy
		triggers.run_deferred_starts(self.handed_off())
		rows = frappe.get_all(PENDING, filters={"routine": name}, fields=["kind", "context_json"])
		self.assertEqual(len(rows), 1)
		self.assertEqual(rows[0].kind, "document_event")
		self.assertEqual(json.loads(rows[0].context_json)["docname"], doc.name)
		self.start.side_effect = None
		self.start.reset_mock()
		trigger_pending.drain()
		self.start.assert_called_once()

	def test_a_paused_site_hands_off_nothing(self):
		self.doc_routine()
		with patch("jarvis.chat.user_agents.is_paused", return_value=True):
			self.todo()
		self.handoff.assert_not_called()

	def test_a_failing_deferred_start_is_logged_and_the_next_still_starts(self):
		first, second = self.doc_routine(), self.doc_routine()
		self.todo()
		starts = self.handed_off()
		self.assertEqual({s["routine"] for s in starts}, {first, second})
		broken = next(s for s in starts if s["routine"] == first)
		broken.pop("pending_id")  # a malformed hand-off
		with patch("jarvis.agents.triggers._log_quietly") as log:
			triggers.run_deferred_starts(starts)
		log.assert_called_once()
		self.assertIn(first, log.call_args.args[0])
		self.assertEqual([c.args[0] for c in self.start.call_args_list], [second])

	def test_the_deferred_step_honours_the_off_switch(self):
		self.doc_routine()
		self.todo()
		with patch.dict(frappe.conf, {triggers.OFF_SWITCH: 1}):
			triggers.run_deferred_starts(self.handed_off())
		self.start.assert_not_called()
