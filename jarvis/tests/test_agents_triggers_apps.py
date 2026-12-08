"""SLC-T4 app event starts by polling: new activity only, once per event, as the owner
through the broker's agent gate, bounded per site, quiet failures.

``runner.start`` and the broker are mocked; a fake source stands in for an app."""

from __future__ import annotations

import json
from datetime import timedelta
from unittest.mock import patch

import frappe
from frappe.utils import now_datetime

from jarvis.agents import routine_store, trigger_apps, triggers
from jarvis.tests._user_agent_helpers import OWNER
from jarvis.tests.test_agents_triggers_hardening import TriggerCase

ROUTINE = "Jarvis Routine"
CONFIG = {
	"app": "gmail",
	"action": "search_threads",
	"args": {"query": "from:orders@shop.example"},
	"since_arg": "after",
	"items": "threads",
	"id": "id",
	"time": "date",
	"fields": ["subject", "from"],
}


WATCH_OK = {"ok": True, "code": "empty", "count": 0, "text": "", "state": None}


class FakeSource(trigger_apps.EventSource):
	def __init__(self, *batches, error=None):
		self.batches, self.error, self.cursors = list(batches), error, []

	def poll(self, cursor):
		self.cursors.append(cursor)
		if self.error:
			raise trigger_apps.SourceError(self.error)
		events = self.batches.pop(0) if self.batches else []
		return events, (events[-1]["time"] if events else cursor)


def event(ident, time="2031-01-01T10:00:00Z", **data):
	return {"id": ident, "data": data, "time": time}


class TestAppEvents(TriggerCase):
	def setUp(self):
		super().setUp()
		self.check_app = self._start(patch("jarvis.agents.trigger_apps._check_app"))
		# The switch-on read of the app (``check_watch``) has its own tests below.
		self.check_watch = self._start(
			patch("jarvis.agents.trigger_apps.check_watch", return_value=dict(WATCH_OK))
		)
		self.door = self._start(patch("jarvis.agents.door.check"))
		self.name = self.routine(trigger_type="app_event", trigger_config=json.dumps(CONFIG))

	def row(self):
		return frappe.db.get_value(
			ROUTINE,
			self.name,
			["name", "agent", "routine_owner", "trigger_config", "trigger_state"],
			as_dict=True,
		)

	def poll(self, source):
		return trigger_apps.poll(self.row(), source)

	def test_switch_on_checks_the_app_and_schedules_a_poll(self):
		self.check_app.assert_called()
		self.assertTrue(frappe.db.get_value(ROUTINE, self.name, "next_run_at"))
		self.assertIsNone(frappe.db.get_value(ROUTINE, self.name, "trigger_state"))

	def test_first_poll_records_what_is_there_and_starts_nothing(self):
		self.assertEqual(self.poll(FakeSource([event("t1"), event("t2")])), 0)
		self.start.assert_not_called()
		state = json.loads(frappe.db.get_value(ROUTINE, self.name, "trigger_state"))
		self.assertEqual(state["seen"], ["t1", "t2"])

	def test_a_new_event_starts_one_run_as_the_owner_with_its_fields(self):
		source = FakeSource([event("t1")], [event("t1"), event("t2", time="2031-01-02", subject="Order 7")])
		self.poll(source)
		self.assertEqual(self.poll(source), 1)
		self.start.assert_called_once()
		kwargs = self.start.call_args.kwargs
		self.assertEqual(kwargs["run_user"], OWNER)
		self.assertEqual(kwargs["trigger"], "app_event")  # its true kind, no stand-in
		self.assertNotIn("start", kwargs["context"])
		self.assertEqual(kwargs["context"]["app"], "gmail")
		self.assertEqual(kwargs["context"]["data"], {"subject": "Order 7"})
		self.assertEqual(source.cursors, [None, "2031-01-01T10:00:00Z"])  # the cursor moves on

	def test_the_same_event_never_starts_twice(self):
		source = FakeSource([], [event("t1")], [event("t1")])
		self.poll(source)
		self.poll(source)
		self.poll(source)
		self.assertEqual(self.start.call_count, 1)

	def test_a_failed_poll_tells_the_owner_the_code_only(self):
		self.poll(FakeSource([]))
		self.assertEqual(self.poll(FakeSource(error="reauth_required")), 0)
		reason = self.note.call_args[0][2]
		self.assertIn("reauth_required", reason)
		self.start.assert_not_called()

	def test_a_refused_door_polls_nothing(self):
		self.door.side_effect = frappe.PermissionError("Agents are paused.")
		source = FakeSource([event("t1")])
		self.assertEqual(self.poll(source), 0)
		self.assertEqual(source.cursors, [])  # the app was not called

	def test_a_refused_event_is_not_seen_and_the_cursor_waits(self):
		self.poll(FakeSource([event("t0", time="2031-01-01")]))
		self.start.side_effect = [frappe.PermissionError("paused")]
		source = FakeSource([event("t1", time="2031-01-02"), event("t2", time="2031-01-03")])
		self.assertEqual(self.poll(source), 0)
		state = json.loads(frappe.db.get_value(ROUTINE, self.name, "trigger_state"))
		self.assertEqual(state["seen"], ["t0"])
		self.assertEqual(state["cursor"], "2031-01-01")  # not past t1, which still waits
		self.start.side_effect = None
		self.assertEqual(self.poll(FakeSource([event("t1", time="2031-01-02")])), 1)

	def test_events_per_poll_are_capped(self):
		self.poll(FakeSource([]))
		many = [event(f"e{i}") for i in range(trigger_apps.MAX_EVENTS_PER_POLL + 5)]
		self.assertEqual(self.poll(FakeSource(many)), trigger_apps.MAX_EVENTS_PER_POLL)

	def test_site_cap(self):
		with patch.object(trigger_apps, "MAX_ENABLED_PER_SITE", 1):
			with self.assertRaises(frappe.ValidationError):
				self.routine(trigger_type="app_event", trigger_config=json.dumps(CONFIG))

	def test_bad_settings_are_refused(self):
		for bad in (
			{**CONFIG, "other": 1},
			{**CONFIG, "app": ""},
			{**CONFIG, "args": "x"},
			{**CONFIG, "fields": "a"},
		):
			with self.assertRaises(frappe.ValidationError, msg=str(bad)):
				self.routine(enabled=False, trigger_type="app_event", trigger_config=json.dumps(bad))

	def test_scheduler_polls_due_routines_and_off_switch_stops_it(self):
		frappe.db.set_value(ROUTINE, self.name, "next_run_at", now_datetime() - timedelta(minutes=1))
		with patch("jarvis.agents.trigger_apps.source_for", return_value=FakeSource([])) as made:
			with patch.dict(frappe.conf, {triggers.OFF_SWITCH: 1}):
				trigger_apps.poll_app_events()
			made.assert_not_called()
			trigger_apps.poll_app_events()
			made.assert_called_once()
		self.assertGreater(frappe.db.get_value(ROUTINE, self.name, "next_run_at"), now_datetime())

	def test_switching_off_takes_it_off_the_poll(self):
		routine_store.set_enabled(self.name, False, owner=OWNER)
		self.assertIsNone(frappe.db.get_value(ROUTINE, self.name, "next_run_at"))


class TestConnectorSource(TriggerCase):
	def readable(self):
		row = {
			"allowed_actions": [{"action": CONFIG["action"], "allowed": 1, "read_only": 1, "destructive": 0}]
		}
		return patch("jarvis.connectors.broker._resolve_row", return_value=row)

	def test_polls_through_the_broker_as_the_owner_and_as_a_routine_of_the_agent(self):
		seen = {}

		def call(app, action, args):
			from jarvis.chat import user_agents

			seen.update(user=frappe.session.user, ctx=user_agents.agent_context(), args=args)
			threads = [{"id": "t9", "date": "2031-02-01", "subject": "Hi", "body": "dropped"}]
			return {"ok": True, "result": {"structuredContent": {"threads": threads}}}

		source = trigger_apps.ConnectorSource(OWNER, self.agent.name, CONFIG)
		with self.readable(), patch("jarvis.connectors.broker.call", side_effect=call):
			events, cursor = source.poll("2031-01-31")
		self.assertEqual(seen["user"], OWNER)
		self.assertTrue(seen["ctx"].routine)
		self.assertEqual(seen["ctx"].agent, self.agent.name)
		self.assertEqual(seen["args"]["after"], "2031-01-31")
		self.assertEqual(events, [{"id": "t9", "data": {"subject": "Hi"}, "time": "2031-02-01"}])
		self.assertEqual(cursor, "2031-02-01")
		self.assertFalse(frappe.flags.get("in_agent_routine"))  # flags restored
		self.assertEqual(frappe.session.user, "Administrator")

	def test_every_poll_checks_the_action_is_a_read(self):
		source = trigger_apps.ConnectorSource(OWNER, self.agent.name, CONFIG)
		with (
			patch("jarvis.connectors.broker._resolve_row", return_value={"allowed_actions": []}),
			patch("jarvis.connectors.broker.call") as call,
			self.assertRaises(trigger_apps.SourceError) as caught,
		):
			source.poll(None)
		call.assert_not_called()
		self.assertEqual(caught.exception.code, "not_a_read_action")

	def test_a_broker_refusal_is_a_source_error(self):
		source = trigger_apps.ConnectorSource(OWNER, self.agent.name, CONFIG)
		refusal = {"ok": False, "error": {"code": "action_not_in_routine", "message": "x"}}
		with self.readable(), patch("jarvis.connectors.broker.call", return_value=refusal):
			with self.assertRaises(trigger_apps.SourceError) as caught:
				source.poll(None)
		self.assertEqual(caught.exception.code, "action_not_in_routine")

	def test_text_results_and_paths(self):
		text = {"content": [{"type": "text", "text": json.dumps({"data": {"items": [{"id": 1}]}})}]}
		self.assertEqual(trigger_apps._at(trigger_apps._payload(text), "data.items"), [{"id": 1}])
		self.assertIsNone(trigger_apps._payload({"content": [{"type": "text", "text": "not json"}]}))
		self.assertEqual(trigger_apps.events_of([{"x": 1}, "s", {"id": {"a": 1}}], CONFIG), [])

	def test_switch_on_needs_the_app_on_the_agent_and_a_read_action(self):
		with patch("jarvis.agents.agent_apps.keys", return_value=[]):
			with self.assertRaises(frappe.ValidationError):
				self.routine(trigger_type="app_event", trigger_config=json.dumps(CONFIG))
		with (
			patch("jarvis.agents.agent_apps.keys", return_value=["gmail"]),
			patch("jarvis.connectors.broker._resolve_row", return_value={"allowed_actions": []}),
			self.assertRaises(frappe.ValidationError),
		):
			self.routine(trigger_type="app_event", trigger_config=json.dumps(CONFIG))
