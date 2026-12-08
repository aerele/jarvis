"""W14: a routine's ``version`` goes up by 1 when its steps, its start, ``ask_first``, its agent, its
limits or the group it reports to change
(``JarvisRoutine._bump_version``), and by nothing else: not on/off, a title, a save with the
same content in another key order, a web call secret, or a run. A run records the version it
started under. The fixtures come from ``test_agents_trigger_kinds``."""

from __future__ import annotations

import frappe

from jarvis.agents import api_routines, routine_store, runner
from jarvis.jarvis.doctype.jarvis_routine.jarvis_routine import MAX_ITEMS, _behaviour_of
from jarvis.tests._user_agent_helpers import OWNER, _as
from jarvis.tests.test_agents_trigger_kinds import NOTIFY, KindsCase

ROUTINE = "Jarvis Routine"
RUN = "Jarvis Routine Run"
TWO_KEYS = {"step_no": 1, "step": "notify.owner", "params_json": '{"template": "Hi", "review_drafts": false}'}
TWO_KEYS_SWAPPED = {
	"step_no": 1,
	"step": "notify.owner",
	"params_json": '{ "review_drafts": false,   "template": "Hi" }',
}
OTHER_TEXT = {"step_no": 1, "step": "notify.owner", "params_json": '{"template": "Bye"}'}
SCHEDULE = {"cron": "0 9 * * 1-5", "timezone": "Asia/Kolkata"}


class TestRoutineVersion(KindsCase):
	def version(self, name) -> int:
		return frappe.db.get_value(ROUTINE, name, "version")

	def save(self, name, **values) -> int:
		routine_store.save_routine(values, owner=OWNER, name=name)
		return self.version(name)

	def test_a_new_routine_is_version_1(self):
		self.assertEqual(self.version(self.routine(enabled=False)), 1)

	def test_changed_steps_bump_by_one(self):
		name = self.routine(enabled=False)
		self.assertEqual(self.save(name, steps=[dict(OTHER_TEXT)]), 2)
		self.assertEqual(self.save(name, steps=[dict(OTHER_TEXT), {**NOTIFY, "step_no": 2}]), 3)

	def test_a_new_step_type_or_output_name_counts(self):
		name = self.routine(enabled=False, steps=[dict(NOTIFY)])
		self.assertEqual(self.save(name, steps=[{**NOTIFY, "out": "x"}]), 2)

	def test_same_steps_in_another_key_order_stay(self):
		name = self.routine(enabled=False, steps=[dict(TWO_KEYS)])
		self.assertEqual(self.save(name, steps=[dict(TWO_KEYS_SWAPPED)]), 1)
		self.assertEqual(self.save(name, steps=[dict(TWO_KEYS)]), 1)

	def test_a_save_with_the_same_content_stays(self):
		name = self.routine(enabled=False)
		self.assertEqual(self.save(name, steps=[dict(NOTIFY)], title="Kinds"), 1)

	def test_a_schedule_change_bumps(self):
		name = self.routine(enabled=False)
		self.assertEqual(self.save(name, trigger_type="schedule", **SCHEDULE), 2)
		self.assertEqual(self.save(name, cron="0 10 * * 1-5"), 3)
		self.assertEqual(self.save(name, cron="0 10 * * 1-5"), 3)

	def test_a_record_condition_in_another_key_order_stays_but_a_new_value_bumps(self):
		name = self.routine(
			enabled=False,
			trigger_type="document_event",
			event_doctype="ToDo",
			event="after_insert",
			event_condition='{"status": "Open", "priority": "High"}',
		)
		self.assertEqual(self.save(name, event_condition='{"priority":"High","status":"Open"}'), 1)
		self.assertEqual(self.save(name, event_condition='{"priority": "Low", "status": "Open"}'), 2)

	def test_set_routine_start_bumps_only_on_a_real_change(self):
		name = self.routine(enabled=False)
		with _as(OWNER):
			api_routines.set_routine_start(name, "schedule", SCHEDULE)
			self.assertEqual(self.version(name), 2)
			api_routines.set_routine_start(name, "schedule", SCHEDULE)  # same again: no save
			self.assertEqual(self.version(name), 2)
			api_routines.set_routine_start(name, "manual")
		self.assertEqual(self.version(name), 3)

	def test_ask_first_bumps(self):
		name = self.routine(enabled=False, ask_first=0)
		self.assertEqual(self.save(name, ask_first=1), 2)
		self.assertEqual(self.save(name, ask_first=1), 2)

	def test_the_limits_and_the_agent_bump(self):
		# L5: they change what a run does.
		name = self.routine(enabled=False)
		self.assertEqual(self.save(name, max_items=10), 2)
		self.assertEqual(self.save(name, max_items=10), 2)
		self.assertEqual(self.save(name, max_model_calls=5), 3)
		other = self.make_agent(agent_name="Second agent")
		self.assertEqual(self.save(name, agent=other.name), 4)

	def test_an_empty_limit_is_its_default(self):
		name = self.routine(enabled=False)
		self.assertEqual(self.save(name, max_items=0), 1)
		self.assertEqual(self.save(name, max_items=MAX_ITEMS), 1)

	def test_the_group_it_reports_to_counts(self):
		base = frappe._dict(steps=[], max_items=0, max_model_calls=0, agent="A")
		same = _behaviour_of(frappe._dict(base, deliver_to_group=""))
		self.assertEqual(same, _behaviour_of(frappe._dict(base, deliver_to_group=None)))
		self.assertNotEqual(same, _behaviour_of(frappe._dict(base, deliver_to_group="G-1")))

	def test_on_off_and_title_stay(self):
		name = self.routine(enabled=False)
		routine_store.set_enabled(name, True, owner=OWNER)
		self.assertEqual(self.version(name), 1)
		routine_store.set_enabled(name, False, owner=OWNER)
		self.assertEqual(self.save(name, title="A new title"), 1)

	def test_switch_off_with_new_steps_bumps_once(self):
		name = self.routine(enabled=True)
		routine_store.save_routine(
			{"steps": [dict(OTHER_TEXT)]},
			owner=OWNER,
			name=name,
			seen=str(frappe.db.get_value(ROUTINE, name, "modified")),
			switch_off=True,
		)
		self.assertEqual(self.version(name), 2)

	def test_a_web_call_secret_does_not_bump(self):
		name, _secret = self.webhook_routine()
		before = self.version(name)
		with _as(OWNER):
			api_routines.make_routine_secret(name)
			api_routines.make_routine_secret(name)
		self.assertEqual(self.version(name), before)

	def test_a_run_does_not_bump_and_records_the_version_it_started_under(self):
		name = self.routine(enabled=False)
		first = runner.start(name, trigger="manual", run_user=OWNER)
		self.assertEqual(frappe.db.get_value(RUN, first, "routine_version"), 1)
		# The first run is over: one routine runs one run at a time.
		frappe.db.set_value(RUN, first, "status", "completed")
		self.save(name, steps=[dict(OTHER_TEXT)])
		self.assertEqual(self.version(name), 2)
		second = runner.start(name, trigger="manual", run_user=OWNER)
		self.assertEqual(frappe.db.get_value(RUN, second, "routine_version"), 2)
		self.assertEqual(frappe.db.get_value(RUN, first, "routine_version"), 1)
		self.assertEqual(self.version(name), 2)

	def test_a_copy_starts_at_version_1(self):
		name = self.routine(enabled=False)
		self.save(name, steps=[dict(OTHER_TEXT)])
		with _as(OWNER):
			copy = api_routines.copy_routine(name)["data"]["name"]
		self.assertEqual((self.version(name), self.version(copy)), (2, 1))
