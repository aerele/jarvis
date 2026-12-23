"""Schedule and document triggers for routines (agents framework F3)."""

from __future__ import annotations

from datetime import datetime, timedelta
from unittest.mock import patch

import frappe
from frappe.utils import add_days, get_system_timezone, getdate, now_datetime

from jarvis.agents import routine_store, triggers
from jarvis.tests._user_agent_helpers import ONE_STEP, OTHER, OWNER, UserAgentCase

ROUTINE = "Jarvis Routine"
START = "jarvis.agents.runner.start"


class TestRoutineTriggers(UserAgentCase):
	def setUp(self):
		super().setUp()
		frappe.db.delete(ROUTINE)
		triggers.clear_cache()
		self.addCleanup(triggers.clear_cache)
		self.agent = self.make_agent()
		self.start = self._start(patch(START, return_value="RUN-1"))
		# SLC-T1: other tests' active runs must not make this site "busy" (R14 hold).
		self._start(patch("jarvis.agents.trigger_pending.site_busy", return_value=False))

	# helpers

	def agent_with_room(self, owner) -> str:
		"""The test agent, or a fresh one once ``owner`` keeps the per-agent routine cap on it:
		these tests need more routines than one agent may hold."""
		held = frappe.db.count(ROUTINE, {"agent": self.agent.name, "routine_owner": owner})
		if held < routine_store.MAX_PER_AGENT:
			return self.agent.name
		self.agent = self.make_agent()
		return self.agent.name

	def routine(self, *, enabled=True, owner=OWNER, **values) -> str:
		fields = {
			"agent": self.agent_with_room(owner),
			"title": "r",
			"trigger_type": "manual",
			"steps": [dict(ONE_STEP)],
			**values,
		}
		name = routine_store.save_routine(fields, owner=owner)
		if enabled:
			routine_store.set_enabled(name, True, owner=owner)
		return name

	def doc_routine(self, condition=None, **values) -> str:
		return self.routine(
			trigger_type="document_event",
			event_doctype="ToDo",
			event="on_update",
			event_condition=condition,
			**values,
		)

	def todo(self, allocated_to=OWNER, **values):
		doc = frappe.get_doc(
			{"doctype": "ToDo", "description": "first", "allocated_to": allocated_to, **values}
		)
		doc.insert(ignore_permissions=True)
		return doc

	def make_due(self, name, minutes=1):
		frappe.db.set_value(ROUTINE, name, "next_run_at", now_datetime() - timedelta(minutes=minutes))

	def schedule_routine(self, **values) -> str:
		return self.routine(trigger_type="schedule", cron="*/10 * * * *", **values)

	# schedule

	def test_next_run_skips_holiday(self):
		tz = get_system_timezone()
		after = datetime(2031, 3, 10, 8, 0, 0)
		if frappe.db.exists("Holiday List", "AF Triggers Holidays"):
			frappe.delete_doc("Holiday List", "AF Triggers Holidays", force=True)
		holiday = frappe.get_doc(
			{
				"doctype": "Holiday List",
				"holiday_list_name": "AF Triggers Holidays",
				"from_date": "2031-01-01",
				"to_date": "2031-12-31",
				"holidays": [{"holiday_date": "2031-03-10", "description": "Closed"}],
			}
		).insert(ignore_permissions=True)
		self.assertEqual(triggers.next_run("0 9 * * *", tz, after), datetime(2031, 3, 10, 9, 0, 0))
		got = triggers.next_run("0 9 * * *", tz, after, holiday.name, skip_holidays=True)
		self.assertEqual(got, datetime(2031, 3, 11, 9, 0, 0))

	def test_next_run_uses_the_routine_timezone(self):
		# 09:00 in Asia/Kolkata is 03:30 UTC.
		with patch("jarvis.agents.triggers.get_system_timezone", return_value="UTC"):
			got = triggers.next_run("0 9 * * *", "Asia/Kolkata", datetime(2031, 3, 10, 0, 0, 0))
		self.assertEqual(got, datetime(2031, 3, 10, 3, 30, 0))

	def test_enabling_sets_next_run_at_and_disabling_clears_it(self):
		name = self.schedule_routine()
		self.assertTrue(frappe.db.get_value(ROUTINE, name, "next_run_at"))
		routine_store.set_enabled(name, False, owner=OWNER)
		self.assertIsNone(frappe.db.get_value(ROUTINE, name, "next_run_at"))

	def test_due_routine_started_once_per_slot(self):
		name = self.schedule_routine()
		self.make_due(name)
		slot = frappe.db.get_value(ROUTINE, name, "next_run_at")
		triggers.run_due_routines()
		triggers.run_due_routines()
		self.assertEqual(self.start.call_count, 1)
		args, kwargs = self.start.call_args
		self.assertEqual(args[0], name)
		self.assertEqual(kwargs["trigger"], "schedule")
		self.assertEqual(kwargs["run_user"], OWNER)
		self.assertEqual(kwargs["context"]["dedupe_key"], f"{name}:{slot.strftime('%Y%m%d%H%M')}")
		self.assertGreater(frappe.db.get_value(ROUTINE, name, "next_run_at"), now_datetime())

	def test_disabled_routine_not_started(self):
		name = self.schedule_routine(enabled=False)
		frappe.db.set_value(ROUTINE, name, "next_run_at", now_datetime() - timedelta(minutes=1))
		triggers.run_due_routines()
		self.start.assert_not_called()

	def test_not_yet_due_routine_not_started(self):
		self.schedule_routine()
		triggers.run_due_routines()
		self.start.assert_not_called()

	def test_one_refused_start_does_not_stop_the_sweep(self):
		first, second = self.schedule_routine(), self.schedule_routine()
		for name in (first, second):
			self.make_due(name)
		self.start.side_effect = [frappe.ValidationError("refused"), "RUN-2"]
		triggers.run_due_routines()
		self.assertEqual(self.start.call_count, 2)
		for name in (first, second):
			self.assertGreater(frappe.db.get_value(ROUTINE, name, "next_run_at"), now_datetime())

	def test_sweep_is_bounded(self):
		for _ in range(triggers.MAX_PER_TICK + 3):
			self.make_due(self.schedule_routine())
		triggers.run_due_routines()
		self.assertEqual(self.start.call_count, triggers.MAX_PER_TICK)

	# document events

	def test_doc_event_matches_filter(self):
		name = self.doc_routine('{"status": "Open"}')
		doc = self.todo()
		self.start.assert_called_once()
		args, kwargs = self.start.call_args
		self.assertEqual(args[0], name)
		self.assertEqual(kwargs["trigger"], "document_event")
		self.assertEqual(kwargs["run_user"], OWNER)
		self.assertEqual(kwargs["context"]["doctype"], "ToDo")
		self.assertEqual(kwargs["context"]["docname"], doc.name)
		self.assertEqual(
			kwargs["context"]["dedupe_key"],
			triggers.event_key(
				name, "ToDo", doc.name, "on_update", frappe.db.get_value("ToDo", doc.name, "modified")
			),
		)

	def test_doc_event_filter_miss_no_run(self):
		self.doc_routine('{"status": "Closed"}')
		self.todo()
		self.start.assert_not_called()

	def test_disabled_doc_routine_never_fires(self):
		self.doc_routine(enabled=False)
		self.todo()
		self.start.assert_not_called()

	def test_doc_event_inside_routine_does_not_recurse(self):
		self.doc_routine()
		frappe.flags.in_agent_routine = True
		self.addCleanup(lambda: setattr(frappe.flags, "in_agent_routine", False))
		self.todo()
		self.start.assert_not_called()

	def test_doc_event_second_change_fires_again(self):
		self.doc_routine()
		doc = self.todo()
		self.start.reset_mock()
		doc.description = "second"
		doc.save(ignore_permissions=True)
		self.start.assert_called_once()

	def test_doc_event_error_never_breaks_save(self):
		self.doc_routine()
		self.start.side_effect = RuntimeError("runner down")
		doc = self.todo()
		self.assertTrue(frappe.db.exists("ToDo", doc.name))

	def test_unparsable_condition_does_not_fire(self):
		name = self.doc_routine()
		# validate refuses a bad object, so write the stored value the way a bad import would.
		for bad in ('{"status": {"like": "O%"}}', "not json", '{"status": {"in": "Open"}}', '["a"]'):
			frappe.db.set_value(ROUTINE, name, "event_condition", bad)
			triggers.clear_cache()
			self.todo()
		self.start.assert_not_called()

	def test_owner_who_cannot_read_the_doc_does_not_fire(self):
		self.doc_routine()
		self.todo(allocated_to=OTHER)
		self.start.assert_not_called()

	def test_an_unreadable_record_gives_no_notice_and_never_tests_the_condition(self):
		"""Security review finding 3: matched or not, a record the owner cannot read gives the
		same answer (nothing), so the daily notice cannot tell them such a record was saved."""
		self.doc_routine('{"description": "first"}')
		with (
			patch("jarvis.agents.triggers.note_skipped") as note,
			patch("jarvis.agents.triggers.condition_matches") as matches,
		):
			self.todo(allocated_to=OTHER)
			self.todo(allocated_to=OTHER, description="no match")
		note.assert_not_called()
		matches.assert_not_called()
		self.start.assert_not_called()

	def test_losing_the_document_type_still_tells_the_owner(self):
		name = self.doc_routine()
		real = frappe.has_permission

		def no_doctype(doctype, ptype="read", doc=None, user=None, **kw):
			if doctype == "ToDo" and user == OWNER and doc is None:
				return False
			return real(doctype, ptype, doc=doc, user=user, **kw)

		with (
			patch("jarvis.agents.triggers.note_skipped") as note,
			patch("frappe.has_permission", side_effect=no_doctype),
		):
			self.todo()
		note.assert_called_once()
		self.assertEqual(note.call_args.args[0], name)
		self.start.assert_not_called()

	def test_changed_operator(self):
		self.doc_routine('{"description": {"changed": true}}')
		doc = self.todo()
		self.start.reset_mock()
		doc.priority = "High"
		doc.save(ignore_permissions=True)
		self.start.assert_not_called()
		doc.description = "edited"
		doc.save(ignore_permissions=True)
		self.start.assert_called_once()

	def test_operators(self):
		doc = frappe._dict(status="Open", idx=5, due=getdate("2031-03-10"))
		doc.has_value_changed = lambda field: field == "status"
		cases = [
			({"status": "Open"}, True),
			({"status": {"=": "Closed"}}, False),
			({"status": {"!=": "Closed"}}, True),
			({"status": {"in": ["Open", "Closed"]}}, True),
			({"status": {"not in": ["Open"]}}, False),
			({"idx": {">": 4, "<=": 5}}, True),
			({"idx": {">=": 6}}, False),
			({"idx": {"<": "9"}}, True),
			({"due": {">=": "2031-03-10"}}, True),
			({"status": {"changed": True}}, True),
			({"idx": {"changed": True}}, False),
			({"idx": {"changed": False}}, True),
			({"status": "Open", "idx": {">": 9}}, False),
		]
		for condition, want in cases:
			self.assertEqual(triggers.condition_matches(condition, doc), want, condition)
		for bad in ({"status": {"like": "O"}}, {"status": {"in": "Open"}}, {"a.b": 1}, {"status": {}}):
			with self.assertRaises(triggers.ConditionError):
				triggers.condition_matches(bad, doc)

	def test_unrelated_doctype_save_reads_no_routines(self):
		self.doc_routine()
		with patch("jarvis.agents.triggers._build_map") as build:
			triggers.on_doc_event(frappe._dict(doctype="Note", name="x", modified="m"), "on_update")
			triggers.on_doc_event(frappe._dict(doctype="Note", name="x", modified="m"), "on_update")
		self.assertLessEqual(build.call_count, 1)
		self.start.assert_not_called()

	def test_cache_follows_routine_changes(self):
		name = self.doc_routine()
		self.assertIn("ToDo", triggers._routine_map())
		routine_store.set_enabled(name, False, owner=OWNER)
		self.assertNotIn("ToDo", triggers._routine_map())
		routine_store.set_enabled(name, True, owner=OWNER)
		self.assertIn("ToDo", triggers._routine_map())
		routine_store.delete_routine(name, owner=OWNER)
		self.assertNotIn("ToDo", triggers._routine_map())

	# fields the owner may not read

	def test_condition_on_unreadable_permlevel_field_is_refused_and_does_not_fire(self):
		name = self.doc_routine('{"description": "first"}')
		with self._field_level(1):
			with self.assertRaises(frappe.ValidationError):
				triggers.validate_condition("ToDo", '{"description": "first"}', OWNER)
			self.todo()
		self.start.assert_not_called()
		self.assertTrue(name)

	def _field_level(self, level):
		df = frappe._dict(fieldtype="Data", hidden=0, permlevel=level)
		return patch("frappe.model.meta.Meta.get_field", return_value=df)

	def test_password_hidden_and_unknown_fields_are_refused(self):
		df = frappe._dict(fieldtype="Password", hidden=0, permlevel=0)
		with patch("frappe.model.meta.Meta.get_field", return_value=df):
			with self.assertRaises(frappe.ValidationError):
				triggers.validate_condition("ToDo", '{"description": "x"}', OWNER)
		df = frappe._dict(fieldtype="Data", hidden=1, permlevel=0)
		with patch("frappe.model.meta.Meta.get_field", return_value=df):
			with self.assertRaises(frappe.ValidationError):
				triggers.validate_condition("ToDo", '{"description": "x"}', OWNER)
		for bad in ('{"no_such_field": 1}', '{"_assign": "x"}', '{"idx": 1}'):
			with self.assertRaises(frappe.ValidationError):
				triggers.validate_condition("ToDo", bad, OWNER)
		triggers.validate_condition("ToDo", '{"status": "Open", "owner": "a", "docstatus": 0}', OWNER)

	def test_unknown_field_at_fire_time_does_not_fire(self):
		name = self.doc_routine()
		frappe.db.set_value(ROUTINE, name, "event_condition", '{"no_such_field": 1}')
		triggers.clear_cache()
		self.todo()
		self.start.assert_not_called()

	def test_owner_without_read_on_the_doctype_is_refused_at_save(self):
		with self.assertRaises(frappe.ValidationError):
			self.routine(trigger_type="document_event", event_doctype="Error Log", event="on_update")
		# saved off is fine; only switching on is refused
		name = self.routine(
			enabled=False, trigger_type="document_event", event_doctype="Error Log", event="on_update"
		)
		with self.assertRaises(frappe.ValidationError):
			routine_store.set_enabled(name, True, owner=OWNER)
