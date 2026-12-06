"""SLC-T1 trigger hardening: kept starts instead of drops, on_cancel, the site off switch,
the R14 site run cap and the own-write loop check at switch-on.

``runner.start`` is mocked (its own tests cover the door); nothing here commits."""

from __future__ import annotations

import json
from unittest.mock import patch

import frappe

from jarvis.agents import routine_store, runner, trigger_pending, triggers
from jarvis.tests._user_agent_helpers import OTHER, OWNER, UserAgentCase

ROUTINE = "Jarvis Routine"
PENDING = "Jarvis Routine Pending"
START = "jarvis.agents.runner.start"


def busy(*_args, **_kwargs):
	raise runner.RoutineBusy("busy")


class TriggerCase(UserAgentCase):
	def setUp(self):
		super().setUp()
		frappe.db.delete(ROUTINE)
		frappe.db.delete(PENDING)
		triggers.clear_cache()
		self.addCleanup(triggers.clear_cache)
		self.agent = self.make_agent()
		self.start = self._start(patch(START, return_value="RUN-1"))
		self.site_busy = self._start(patch("jarvis.agents.trigger_pending.site_busy", return_value=False))
		self.note = self._start(patch("jarvis.agents.triggers.note_skipped"))

	def routine(self, *, enabled=True, owner=OWNER, **values) -> str:
		fields = {"agent": self.agent.name, "title": "r", "trigger_type": "manual", **values}
		name = routine_store.save_routine(fields, owner=owner)
		if enabled:
			routine_store.set_enabled(name, True, owner=owner)
		return name

	def doc_routine(self, event="on_update", condition=None, **values) -> str:
		return self.routine(
			trigger_type="document_event",
			event_doctype="ToDo",
			event=event,
			event_condition=condition,
			**values,
		)

	def todo(self, allocated_to=OWNER, **values):
		doc = frappe.get_doc(
			{"doctype": "ToDo", "description": "first", "allocated_to": allocated_to, **values}
		)
		doc.insert(ignore_permissions=True)
		return doc

	def kept(self, routine=None) -> list:
		filters = {"routine": routine} if routine else {}
		return frappe.get_all(PENDING, filters=filters, fields=["kind", "context_json", "pending_key"])


class TestKeptStarts(TriggerCase):
	def test_busy_event_is_kept_once_per_record_and_event(self):
		name = self.doc_routine()
		self.start.side_effect = busy
		doc = self.todo()
		doc.description = "second"
		doc.save(ignore_permissions=True)
		rows = self.kept(name)
		self.assertEqual(len(rows), 1)
		self.assertEqual(rows[0].kind, "document_event")
		context = json.loads(rows[0].context_json)
		self.assertEqual((context["doctype"], context["docname"]), ("ToDo", doc.name))
		self.note.assert_not_called()  # kept, not refused: nobody is told

	def test_drain_starts_the_kept_event_once_the_routine_is_free(self):
		name = self.doc_routine()
		self.start.side_effect = busy
		doc = self.todo()
		self.start.reset_mock()
		self.start.side_effect = None
		trigger_pending.drain()
		self.start.assert_called_once()
		args, kwargs = self.start.call_args
		self.assertEqual(args[0], name)
		self.assertEqual(kwargs["run_user"], OWNER)  # the owner, never the person who saved
		self.assertEqual(kwargs["trigger"], "document_event")
		self.assertEqual(kwargs["context"]["docname"], doc.name)
		self.assertEqual(self.kept(name), [])

	def test_drain_keeps_the_event_while_still_busy(self):
		name = self.doc_routine()
		self.start.side_effect = busy
		self.todo()
		trigger_pending.drain()
		self.assertEqual(len(self.kept(name)), 1)

	def test_drain_drops_a_record_the_owner_can_no_longer_read(self):
		name = self.doc_routine()
		self.start.side_effect = busy
		doc = self.todo()
		frappe.db.set_value("ToDo", doc.name, "allocated_to", OTHER)
		self.start.reset_mock()
		self.start.side_effect = None
		trigger_pending.drain()
		self.start.assert_not_called()
		self.assertEqual(self.kept(name), [])
		# The note names no record and no value.
		reason = self.note.call_args[0][2]
		self.assertNotIn(doc.name, reason)

	def test_drain_drops_what_a_switched_off_routine_kept(self):
		name = self.doc_routine()
		self.start.side_effect = busy
		self.todo()
		routine_store.set_enabled(name, False, owner=OWNER)
		self.start.reset_mock()
		self.start.side_effect = None
		trigger_pending.drain()
		self.start.assert_not_called()
		self.assertEqual(self.kept(name), [])

	def test_kept_starts_are_capped_and_the_owner_told_once(self):
		name = self.doc_routine()
		self.start.side_effect = busy
		with patch.object(trigger_pending, "MAX_PENDING", 2):
			for _ in range(4):
				self.todo()
		self.assertEqual(len(self.kept(name)), 2)
		self.assertTrue(self.note.called)
		self.assertEqual(self.note.call_args[0][2], trigger_pending.FULL)

	def test_site_at_its_run_cap_keeps_the_start(self):
		name = self.doc_routine()
		self.site_busy.return_value = True
		self.todo()
		self.start.assert_not_called()
		self.assertEqual(len(self.kept(name)), 1)
		self.site_busy.return_value = False
		trigger_pending.drain()
		self.start.assert_called_once()

	def test_deleting_the_routine_drops_what_it_kept(self):
		name = self.doc_routine()
		self.start.side_effect = busy
		self.todo()
		routine_store.set_enabled(name, False, owner=OWNER)
		routine_store.delete_routine(name, owner=OWNER)
		self.assertEqual(self.kept(name), [])

	def test_busy_schedule_slot_is_skipped_not_kept(self):
		name = self.routine(trigger_type="schedule", cron="*/10 * * * *")
		self.start.side_effect = busy
		outcome = triggers._start(name, "schedule", OWNER, {"dedupe_key": "k"}, pending_id="k")
		self.assertEqual(outcome, triggers.BUSY)
		self.assertEqual(self.kept(name), [])

	def test_pending_rows_cannot_be_made_or_read_by_a_person(self):
		with self.assertRaises(frappe.PermissionError):
			frappe.get_doc({"doctype": PENDING, "routine": "x", "pending_key": "x"}).insert(
				ignore_permissions=True
			)
		from jarvis.jarvis.doctype.jarvis_routine_pending import jarvis_routine_pending as module

		self.assertFalse(module.has_permission(frappe._dict(), "read", user=OWNER))
		self.assertEqual(module.get_permission_query_conditions(OWNER), "1=0")


class TestEventsAndSwitch(TriggerCase):
	def test_on_cancel_starts_a_cancel_routine(self):
		name = self.doc_routine(event="on_cancel")
		doc = self.todo()
		self.start.assert_not_called()  # the insert and save are not a cancel
		triggers.on_doc_event(doc, "on_cancel")
		self.start.assert_called_once()
		self.assertEqual(self.start.call_args[0][0], name)
		self.assertEqual(self.start.call_args[1]["context"]["event"], "on_cancel")

	def test_off_switch_stops_every_trigger_start(self):
		self.doc_routine()
		schedule = self.routine(trigger_type="schedule", cron="*/10 * * * *")
		frappe.db.set_value(ROUTINE, schedule, "next_run_at", frappe.utils.add_to_date(None, minutes=-1))
		with patch.dict(frappe.conf, {triggers.OFF_SWITCH: 1}):
			with patch("jarvis.agents.triggers._routine_map") as mapped:
				self.todo()
				mapped.assert_not_called()  # not even the cached map is read
			triggers.run_due_routines()
			trigger_pending.drain()
			self.assertEqual(triggers._start(schedule, "schedule", OWNER, {}), triggers.REFUSED)
		self.start.assert_not_called()

	def test_new_kinds_start_as_a_record_event_and_say_their_kind(self):
		name = self.routine()
		self.assertEqual(triggers.runner_trigger("schedule"), "schedule")
		self.assertEqual(triggers.runner_trigger("webhook"), "document_event")
		triggers._start(name, "webhook", OWNER, {"dedupe_key": "w1", "event": "webhook"})
		kwargs = self.start.call_args[1]
		self.assertEqual(kwargs["trigger"], "document_event")
		self.assertEqual(kwargs["context"]["start"], "webhook")


class TestOwnWriteLoop(TriggerCase):
	def steps(self, step, **params):
		return [{"step_no": 1, "step": step, "params_json": json.dumps({"doctype": "ToDo", **params})}]

	def test_update_of_its_own_doctype_needs_a_changed_guard(self):
		loop = triggers.own_write_loop
		update = self.steps("erp.update", fields=["status"], name_from="name", values_from="todos")
		self.assertTrue(loop("ToDo", "on_update", None, update))
		self.assertTrue(loop("ToDo", "on_update", '{"status": {"changed": true}}', update))
		self.assertTrue(loop("ToDo", "on_update", '{"description": "x"}', update))
		self.assertIsNone(loop("ToDo", "on_update", '{"description": {"changed": true}}', update))
		self.assertIsNone(loop("ToDo", "after_insert", None, update))
		self.assertIsNone(loop("Note", "on_update", None, update))

	def test_defaults_count_as_written(self):
		update = self.steps("erp.update", fields=["status"], defaults={"priority": "High"})
		self.assertTrue(
			triggers.own_write_loop("ToDo", "on_update", '{"priority": {"changed": true}}', update)
		)

	def test_creating_its_own_doctype_is_refused(self):
		for step in ("erp.create_draft", "erp.upsert"):
			for event in ("after_insert", "on_update"):
				self.assertTrue(triggers.own_write_loop("ToDo", event, None, self.steps(step)), (step, event))

	def test_submit_and_cancel_never_loop(self):
		create = self.steps("erp.create_draft")
		for event in ("on_submit", "on_cancel"):
			self.assertIsNone(triggers.own_write_loop("ToDo", event, None, create))

	def test_switch_on_is_refused_with_the_sentence(self):
		name = self.doc_routine(enabled=False)
		with patch("jarvis.agents.triggers.own_write_loop", return_value="It would start itself."):
			with self.assertRaises(frappe.ValidationError) as caught:
				routine_store.set_enabled(name, True, owner=OWNER)
		self.assertIn("start itself", str(caught.exception))
		self.assertFalse(frappe.db.get_value(ROUTINE, name, "enabled"))


class TestRateCapAndKinds(TriggerCase):
	def test_the_hourly_cap_keeps_the_event_instead_of_losing_it(self):
		name = self.doc_routine()
		self.start.side_effect = frappe.ValidationError(frappe._(runner.TOO_OFTEN))
		self.todo()
		self.assertEqual(len(self.kept(name)), 1)
		self.note.assert_not_called()
		trigger_pending.drain()  # still over the cap: kept, not dropped
		self.assertEqual(len(self.kept(name)), 1)
		self.start.side_effect = None
		trigger_pending.drain()
		self.assertEqual(self.kept(name), [])

	def test_other_refusals_are_dropped_with_the_daily_note(self):
		name = self.doc_routine()
		self.start.side_effect = frappe.PermissionError("Agents are paused.")
		self.todo()
		self.assertEqual(self.kept(name), [])
		self.note.assert_called_once()

	def test_a_kept_start_of_another_kind_is_never_replayed(self):
		name = self.doc_routine()
		trigger_pending.hold(name, "webhook", OWNER, {"event": "webhook", "data": {"a": 1}}, "id:1")
		trigger_pending.drain()
		self.start.assert_not_called()
		self.assertEqual(self.kept(name), [])
