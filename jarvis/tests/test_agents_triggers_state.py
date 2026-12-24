"""SLC-T2 "state reached" starts: a sweep, new activity only, once per record per state,
as the owner, bounded.

``runner.start`` is mocked except in the one test that proves the real runner takes the
start (its job and commit are patched)."""

from __future__ import annotations

import json
from datetime import timedelta
from unittest.mock import patch

import frappe
from frappe.utils import now_datetime

from jarvis.agents import door, routine_store, runner, trigger_state, triggers
from jarvis.tests._user_agent_helpers import OTHER, OWNER
from jarvis.tests.test_agents_triggers_hardening import TriggerCase

ROUTINE = "Jarvis Routine"
RUN = "Jarvis Routine Run"


class TestStateReached(TriggerCase):
	def setUp(self):
		super().setUp()
		self.marker = f"afst-{frappe.generate_hash(length=8)}"

	def open_routine(self, **values) -> str:
		# Only this test's ToDos: description holds the marker.
		return self.routine(
			trigger_type="state_reached",
			event_doctype="ToDo",
			event_condition=json.dumps({"status": "Open", "description": {"in": [self.marker]}}),
			**values,
		)

	def mine(self, allocated_to=OWNER, **values):
		return self.todo(allocated_to=allocated_to, description=self.marker, **values)

	def sweep(self, name):
		row = frappe.db.get_value(
			ROUTINE,
			name,
			["name", "agent", "routine_owner", "event_doctype", "event_condition", "trigger_state"],
			as_dict=True,
		)
		return trigger_state.sweep(row)

	def started(self) -> list:
		return [c.kwargs["context"]["docname"] for c in self.start.call_args_list]

	# save rules

	def test_switch_on_sets_a_sweep_time_and_off_forgets_what_it_saw(self):
		name = self.open_routine()
		self.assertTrue(frappe.db.get_value(ROUTINE, name, "next_run_at"))
		routine_store.set_enabled(name, False, owner=OWNER)
		self.assertIsNone(frappe.db.get_value(ROUTINE, name, "next_run_at"))
		self.assertIsNone(frappe.db.get_value(ROUTINE, name, "trigger_state"))

	def test_changed_and_empty_states_are_refused(self):
		for bad in ('{"status": {"changed": true}}', "", '{"no_such_field": 1}'):
			with self.assertRaises(frappe.ValidationError, msg=bad):
				self.routine(trigger_type="state_reached", event_doctype="ToDo", event_condition=bad)

	def test_a_person_cannot_set_what_it_saw(self):
		name = self.open_routine()
		routine_store.save_routine({"trigger_state": '{"seen": ["x"]}', "title": "t"}, owner=OWNER, name=name)
		self.assertNotIn('"x"', frappe.db.get_value(ROUTINE, name, "trigger_state"))

	# the sweep

	def test_switch_on_records_what_matches_and_the_next_record_starts_a_run(self):
		"""A record that reached the state before the first sweep was taken for old news and missed."""
		self.mine()
		name = self.open_routine()
		self.start.reset_mock()
		after = self.mine()
		self.start.reset_mock()
		self.assertEqual(self.sweep(name), 1)
		self.assertEqual(self.started(), [after.name])

	def test_too_many_at_switch_on_wait_for_the_sweep_and_start_nothing(self):
		"""Else every old record would start a run once the list gets shorter."""
		self.mine()
		self.mine()
		with patch.object(trigger_state, "MAX_MATCHES", 1):
			name = self.open_routine()
		self.start.reset_mock()
		self.assertEqual(self.sweep(name), 0)
		self.start.assert_not_called()

	def test_a_record_that_newly_matches_starts_one_run_as_the_owner(self):
		name = self.open_routine()
		self.sweep(name)
		self.start.reset_mock()
		doc = self.mine()
		self.start.reset_mock()
		self.assertEqual(self.sweep(name), 1)
		self.assertEqual(self.started(), [doc.name])
		kwargs = self.start.call_args.kwargs
		self.assertEqual(kwargs["run_user"], OWNER)
		self.assertEqual(kwargs["trigger"], "state_reached")  # its true kind, no stand-in
		self.assertNotIn("start", kwargs["context"])
		self.assertEqual(kwargs["context"]["event"], "state_reached")
		self.start.reset_mock()
		self.sweep(name)
		self.start.assert_not_called()  # once per record per state

	def test_leaving_and_reentering_the_state_starts_again(self):
		name = self.open_routine()
		doc = self.mine()
		self.sweep(name)
		frappe.db.set_value("ToDo", doc.name, "status", "Closed")
		self.sweep(name)
		frappe.db.set_value("ToDo", doc.name, "status", "Open")
		self.start.reset_mock()
		self.sweep(name)
		self.assertEqual(self.started(), [doc.name])

	def test_a_record_the_owner_cannot_read_never_starts_or_is_kept(self):
		name = self.open_routine()
		self.sweep(name)
		hidden = self.mine(allocated_to=OTHER)
		self.start.reset_mock()
		self.sweep(name)
		self.start.assert_not_called()
		self.assertNotIn(hidden.name, frappe.db.get_value(ROUTINE, name, "trigger_state"))

	def test_too_many_matches_start_nothing_and_tell_the_owner(self):
		name = self.open_routine()
		self.sweep(name)
		self.mine()
		self.mine()
		self.start.reset_mock()
		with patch.object(trigger_state, "MAX_MATCHES", 1):
			self.assertEqual(self.sweep(name), 0)
		self.start.assert_not_called()
		self.assertEqual(self.note.call_args[0][2], trigger_state.TOO_MANY)

	def test_busy_routine_keeps_the_record(self):
		name = self.open_routine()
		self.sweep(name)
		self.mine()
		self.start.reset_mock()

		def busy(*_a, **_k):
			raise runner.RoutineBusy("busy")

		self.start.side_effect = busy
		self.sweep(name)
		self.assertEqual(len(self.kept(name)), 1)

	def test_a_refused_start_is_not_seen_and_tried_again(self):
		name = self.open_routine()
		self.sweep(name)
		doc = self.mine()
		self.start.reset_mock()
		self.start.side_effect = frappe.PermissionError("Agents are paused.")
		self.assertEqual(self.sweep(name), 0)
		self.assertNotIn(doc.name, frappe.db.get_value(ROUTINE, name, "trigger_state"))
		self.start.side_effect = None
		self.start.reset_mock()
		self.sweep(name)
		self.assertEqual(self.started(), [doc.name])

	def test_scheduler_sweeps_due_routines_and_moves_their_time_first(self):
		name = self.open_routine()
		frappe.db.set_value(ROUTINE, name, "next_run_at", now_datetime() - timedelta(minutes=1))
		trigger_state.run_state_sweeps()
		self.assertGreater(frappe.db.get_value(ROUTINE, name, "next_run_at"), now_datetime())
		self.assertIsNotNone(frappe.db.get_value(ROUTINE, name, "trigger_state"))

	def test_off_switch_stops_the_sweep(self):
		name = self.open_routine()
		frappe.db.set_value(ROUTINE, name, "next_run_at", now_datetime() - timedelta(minutes=1))
		self.mine()
		self.start.reset_mock()
		with patch.dict(frappe.conf, {triggers.OFF_SWITCH: 1}):
			trigger_state.run_state_sweeps()
		self.start.assert_not_called()


# The real runner.start, taken before any test patches it.
REAL_START = runner.start


class TestStateReachedRealRunner(TriggerCase):
	"""The real ``runner.start`` takes a state start (no "Unknown trigger"): the run is stored
	as a ``state_reached`` run. The job and the commit are patched, so nothing runs or commits."""

	def setUp(self):
		super().setUp()
		self._start(patch("jarvis.chat.user_agent_scheduler.entitlement_code", return_value=None))
		self._start(patch("jarvis.agents.runner._commit"))
		self._start(patch("jarvis.agents.runner._enqueue"))
		key = door.budget_key(self.agent.name, OWNER)
		frappe.cache.delete(key)
		self.addCleanup(lambda: frappe.cache.delete(key))

	def test_runner_queues_a_run_of_its_true_kind(self):
		step = {"step_no": 1, "step": "notify.owner", "params_json": '{"template": "Hi {title}"}'}
		name = self.routine(steps=[step])
		key = f"{name}:st1"
		context = {"dedupe_key": key, "doctype": "ToDo", "docname": "x", "event": "state_reached"}
		with patch.object(runner, "start", REAL_START):
			outcome = triggers._start(name, "state_reached", OWNER, context)
		self.assertEqual(outcome, triggers.STARTED)
		run = frappe.db.get_value(
			RUN, {"dedupe_key": key}, ["trigger", "run_user", "state_json"], as_dict=True
		)
		self.assertEqual(run.trigger, "state_reached")
		self.assertEqual(run.run_user, OWNER)
		self.assertEqual(json.loads(run.state_json)["__start__"], "state_reached")
