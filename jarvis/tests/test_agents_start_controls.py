"""The routine's start screen, wave 18: the simple controls for every start kind
(``jarvis.agents.start_controls`` through ``api_routines.get_start_fields``,
``get_start_apps``, ``get_routine_start`` and ``set_routine_start``).

Owner only, with the same words for anyone else; a condition only on fields the caller can
read, from a closed list of tests; a simple schedule in and out; app events only from the
agent's connected apps and their safe reads. A stored cron or condition the simple shapes
cannot say is shown read-only and kept when other settings are saved. Engine changes: the
workflow state field may be tested, and an app event finds its list and ids by itself.

Nothing is committed; no app is connected on a test site, so the app's row is a fake."""

from __future__ import annotations

import json
from unittest.mock import patch

import frappe

from jarvis.agents import api_routines, routine_store, runner, start_controls, trigger_apps, triggers
from jarvis.tests._user_agent_helpers import DOCTYPE, OTHER, OWNER, _as
from jarvis.tests.test_agents_trigger_kinds import KindsCase

ROUTINE = "Jarvis Routine"
STATUS_OPEN = [{"field": "status", "op": "is", "value": "Open"}]
# A connected app as the broker would resolve it: two safe reads (one with an argument the
# screen cannot fill), one write.
APP_ROW = {
	"key": "gmail",
	"label": "Gmail",
	"allowed_actions": [
		{
			"action": "search_threads",
			"allowed": 1,
			"read_only": 1,
			"destructive": 0,
			"description": "Find mail",
		},
		{"action": "list_labels", "allowed": 1, "read_only": 1, "destructive": 0, "description": ""},
		{"action": "send_message", "allowed": 1, "read_only": 0, "destructive": 0, "description": ""},
	],
	"tools_cache": json.dumps(
		{
			"tools": [
				{
					"name": "search_threads",
					"inputSchema": {
						"type": "object",
						"properties": {
							"query": {"type": "string", "title": "Search for"},
							"max_results": {"type": "integer"},
							"order": {"type": "string", "enum": ["newest", "oldest"]},
							"filters": {"type": "object"},
						},
						"required": ["query"],
					},
				},
				{
					"name": "list_labels",
					"inputSchema": {
						"type": "object",
						"properties": {"scope": {"type": "object"}},
						"required": ["scope"],
					},
				},
				{"name": "send_message", "inputSchema": {"type": "object", "properties": {}}},
			]
		}
	),
}


class TestStartControls(KindsCase):
	def api(self, fn, *args, user=OWNER, **kwargs):
		with _as(user):
			return fn(*args, **kwargs)["data"]

	def set(self, name, kind, settings=None, user=OWNER) -> dict:
		return self.api(api_routines.set_routine_start, name, kind, settings, user=user)

	def get(self, name, user=OWNER) -> dict:
		return self.api(api_routines.get_routine_start, name, user=user)

	def stored(self, name) -> frappe._dict:
		return frappe.db.get_value(
			ROUTINE,
			name,
			["enabled", "version", "trigger_type", "cron", "timezone", "event_doctype", "event_condition"]
			+ ["trigger_config"],
			as_dict=True,
		)

	def share(self, *users):
		with _as(OWNER):
			doc = frappe.get_doc(DOCTYPE, self.agent.name)  # to save the agent's sharing
			doc.visibility = "Shared"
			doc.set("access", [{"principal_type": "User", "principal": u} for u in users])
			doc.save()

	def refused(self, call, exc=frappe.ValidationError) -> str:
		with self.assertRaises(exc) as raised:
			call()
		return str(raised.exception)

	# who may

	def test_anyone_else_gets_the_same_not_found_words(self):
		name = self.routine(enabled=False)
		self.share(OTHER)  # a person the agent is shared with sees a template, not its start
		calls = (
			lambda user, routine: self.api(api_routines.get_start_fields, routine, "ToDo", user=user),
			lambda user, routine: self.api(api_routines.get_start_apps, routine, user=user),
		)
		for call in calls:
			for user, routine in ((OTHER, name), (OWNER, "no-such-routine")):
				with self.subTest(user=user, routine=routine):
					said = self.refused(lambda: call(user, routine), frappe.PermissionError)
					self.assertEqual(said, runner.NOT_FOUND)

	# fields

	def test_the_fields_of_a_record_type_are_its_shape_only(self):
		name = self.routine(enabled=False)
		data = self.api(api_routines.get_start_fields, name, "ToDo")
		fields = {f["fieldname"]: f for f in data["fields"]}
		self.assertEqual((data["doctype"], data["submittable"]), ("ToDo", 0))
		self.assertEqual(data["fields"][0]["fieldname"], "status")  # status style first
		self.assertEqual(fields["status"]["kind"], "choice")
		self.assertEqual([o["value"] for o in fields["status"]["options"]], ["Open", "Closed", "Cancelled"])
		self.assertEqual((fields["date"]["kind"], fields["allocated_to"]["kind"]), ("date", "link"))
		self.assertEqual(fields["allocated_to"]["link_doctype"], "User")
		# long text, a Dynamic Link, a colour, a hidden field and docstatus (not submittable)
		for left_out in ("description", "reference_name", "color", "sender", "docstatus"):
			self.assertNotIn(left_out, fields)
		self.assertLessEqual(len(data["fields"]), start_controls.MAX_FIELDS)
		self.assertEqual({o["op"] for o in data["operators"]}, set(start_controls.OPS))  # one closed list
		changed = next(o for o in data["operators"] if o["op"] == "changed")
		self.assertEqual(changed["starts"], ["document_event"])

	def test_a_type_the_caller_cannot_read_gets_the_same_words_as_a_missing_one(self):
		name = self.routine(enabled=False)
		for doctype in ("Role Profile", "No Such Type", "Error Log", "Has Role", "", "x" * 200):
			with self.subTest(doctype=doctype):
				said = self.refused(
					lambda: self.api(api_routines.get_start_fields, name, doctype), frappe.PermissionError
				)
				self.assertEqual(said, start_controls.NO_TYPE)

	def test_a_field_above_the_callers_permlevel_is_left_out(self):
		meta = frappe.get_meta("ToDo")
		with patch.object(meta.get_field("priority"), "permlevel", 1):
			with _as(OWNER):
				fields = start_controls.fields_of(meta, OWNER)
		self.assertNotIn("priority", fields)
		self.assertIn("status", fields)

	def test_a_submittable_type_offers_its_document_status(self):
		meta = frappe.get_meta("ToDo")
		with patch.object(meta, "is_submittable", 1), _as(OWNER):
			fields = start_controls.fields_of(meta, OWNER)
		self.assertEqual(
			[o["label"] for o in fields["docstatus"]["options"]], ["Draft", "Submitted", "Cancelled"]
		)
		self.assertEqual(list(fields)[0], "docstatus")

	def test_the_workflow_state_is_a_choice_even_though_its_field_is_hidden(self):
		meta = frappe.get_meta("ToDo")
		with self.assertRaises(triggers.ConditionError):
			triggers._check_field(meta, "sender", OWNER)  # hidden, no workflow
		states = [{"value": "Pending", "label": "Pending"}, {"value": "Approved", "label": "Approved"}]
		with (
			patch.object(triggers, "workflow_state_field", return_value="sender"),
			patch.object(start_controls, "_workflow_options", return_value=states),
			_as(OWNER),
		):
			triggers._check_field(meta, "sender", OWNER)  # the engine now takes it
			fields = start_controls.fields_of(meta, OWNER)
		self.assertEqual((fields["sender"]["kind"], fields["sender"]["options"]), ("choice", states))
		self.assertIn(list(fields)[0], ("sender", "status"))

	# condition rows

	def test_rows_are_stored_in_the_engines_grammar_and_come_back_as_rows(self):
		name = self.routine(enabled=False)
		rows = [
			{"field": "status", "op": "is_one_of", "value": ["Open", "Closed"]},
			{"field": "date", "op": "at_least", "value": "2031-01-01"},
			{"field": "priority", "op": "changed"},
			{"field": "allocated_to", "op": "is_set"},
		]
		data = self.set(name, "document_event", {"doctype": "ToDo", "event": "on_update", "rows": rows})
		self.assertEqual(
			json.loads(self.stored(name).event_condition),
			{
				"status": {"in": ["Open", "Closed"]},
				"date": {">=": "2031-01-01"},
				"priority": {"changed": True},
				"allocated_to": {"!=": None},
			},
		)
		self.assertEqual(data["record_event"]["filter"]["custom"], False)
		self.assertEqual(
			data["record_event"]["filter"]["rows"],
			[
				{"field": "status", "op": "is_one_of", "value": ["Open", "Closed"]},
				{"field": "date", "op": "at_least", "value": "2031-01-01"},
				{"field": "priority", "op": "changed"},
				{"field": "allocated_to", "op": "is_set"},
			],
		)
		self.assertEqual(
			data["record_event"]["filter"]["text"],
			"Status is one of Open or Closed and Due Date is on or after 2031-01-01 and Priority changed"
			" and Allocated To is set",
		)
		data = self.set(name, "state_reached", {"doctype": "ToDo", "rows": STATUS_OPEN})
		self.assertEqual(json.loads(self.stored(name).event_condition), {"status": "Open"})
		self.assertEqual(
			data["state"]["filter"], {"custom": False, "rows": STATUS_OPEN, "text": "Status is Open"}
		)
		self.assertIsNone(data["record_event"]["filter"])

	def test_bad_rows_are_refused(self):
		name = self.routine(enabled=False)
		row = STATUS_OPEN[0]
		cases = (
			("a field not on the list", [{"field": "description", "op": "is", "value": "x"}]),
			("a hidden field", [{"field": "sender", "op": "is", "value": "x"}]),
			("an unknown test", [{**row, "op": "contains"}]),
			("a test the field kind does not take", [{**row, "op": "greater_than"}]),
			("changed on a state", [{"field": "status", "op": "changed"}]),
			("a value not in the list", [{**row, "value": "Nope"}]),
			("a bad date", [{"field": "date", "op": "is", "value": "soon"}]),
			("too long", [{"field": "allocated_to", "op": "is", "value": "x" * 141}]),
			("an empty list", [{**row, "op": "is_one_of", "value": []}]),
			("a list too long", [{**row, "op": "is_one_of", "value": ["Open"] * 21}]),
			("an extra key", [{**row, "note": 1}]),
			("the same test twice", [row, {**row, "value": "Closed"}]),
			("too many rows", [{"field": "allocated_to", "op": "is_set"}] * 6),
			("not a list", {"status": "Open"}),
		)
		for why, rows in cases:
			with self.subTest(why=why):
				self.refused(
					lambda rows=rows: self.set(name, "state_reached", {"doctype": "ToDo", "rows": rows})
				)
		self.refused(
			lambda: self.set(name, "state_reached", {"doctype": "ToDo", "rows": STATUS_OPEN, "condition": {}})
		)
		said = self.refused(
			lambda: self.set(name, "state_reached", {"doctype": "Role Profile", "rows": STATUS_OPEN}),
			frappe.PermissionError,
		)
		self.assertEqual(said, start_controls.NO_TYPE)
		self.assertEqual(self.stored(name).trigger_type, "manual")

	def test_row_values_are_typed_by_the_field_kind(self):
		number = {"kind": "number", "label": "Total"}
		check = {"kind": "check", "label": "Paid"}
		self.assertEqual(start_controls._typed(number, "10"), 10)
		self.assertEqual(start_controls._typed(number, 2.5), 2.5)
		self.assertEqual(start_controls._typed(check, True), 1)
		for item, value in ((number, "ten"), (number, "nan"), (number, True), (check, "yes"), (check, None)):
			with self.subTest(value=value), self.assertRaises(frappe.ValidationError):
				start_controls._typed(item, value)

	def test_the_same_rows_again_change_nothing(self):
		name = self.routine(
			trigger_type="state_reached", event_doctype="ToDo", event_condition='{"status": "Open"}'
		)
		before = self.stored(name)
		self.assertEqual(before.enabled, 1)
		self.set(name, "state_reached", {"doctype": "ToDo", "rows": STATUS_OPEN})
		after = self.stored(name)
		self.assertEqual((after.enabled, after.version), (1, before.version))
		self.assertEqual(after.event_condition, '{"status": "Open"}')

	def test_empty_rows_clear_the_condition(self):
		name = self.routine(enabled=False)
		self.set(name, "document_event", {"doctype": "ToDo", "event": "on_update", "rows": STATUS_OPEN})
		data = self.set(name, "document_event", {"doctype": "ToDo", "event": "on_update", "rows": []})
		self.assertIsNone(self.stored(name).event_condition)
		self.assertIsNone(data["record_event"]["filter"])

	def test_a_custom_condition_is_shown_read_only_and_kept_on_save(self):
		custom = '{"name": {"!=": "x"}, "status": "Open"}'  # name: the engine takes it, the list does not
		name = self.routine(
			enabled=False, trigger_type="state_reached", event_doctype="ToDo", event_condition=custom
		)
		filt = self.get(name)["state"]["filter"]
		self.assertEqual(filt["custom"], True)
		self.assertNotIn("rows", filt)
		self.assertIn("is not x", filt["text"])
		self.set(name, "state_reached", {"doctype": "ToDo"})  # no rows, no condition: keep it
		self.assertEqual(self.stored(name).event_condition, custom)
		self.set(name, "document_event", {"doctype": "ToDo", "event": "on_update"})  # another kind: none
		self.assertIsNone(self.stored(name).event_condition)
		self.set(name, "document_event", {"doctype": "ToDo", "event": "on_update", "condition": custom})
		self.set(name, "document_event", {"doctype": "ToDo", "event": "after_insert"})  # only the event
		self.assertEqual(self.stored(name).event_condition, custom)

	# schedule

	def test_a_simple_schedule_makes_its_cron_and_comes_back(self):
		name = self.routine(enabled=False)
		simple = {"repeat": "weekly", "time": "07:00", "days": ["Friday", "Monday", "Wednesday"]}
		data = self.set(name, "schedule", simple)
		self.assertEqual(self.stored(name).cron, "0 7 * * 1,3,5")
		self.assertIsNone(self.stored(name).timezone)  # the site's
		shown = data["schedule"]["simple"]
		self.assertEqual(
			{k: shown[k] for k in ("custom", "repeat", "time", "days", "day_of_month")},
			{
				"custom": False,
				"repeat": "weekly",
				"time": "07:00",
				"days": ["Monday", "Wednesday", "Friday"],
				"day_of_month": None,
			},
		)
		self.assertIn("Monday, Wednesday and Friday", shown["text"])
		self.assertTrue(data["schedule"]["site_timezone"])
		data = self.set(name, "schedule", {"repeat": "monthly", "time": "18:30", "day_of_month": 15})
		self.assertEqual(self.stored(name).cron, "30 18 15 * *")
		self.assertEqual(data["schedule"]["simple"]["repeat"], "monthly")

	def test_a_submit_or_cancel_event_needs_a_submittable_type(self):
		name = self.routine(enabled=False)
		for event in ("on_submit", "on_cancel"):
			said = self.refused(lambda: self.set(name, "document_event", {"doctype": "ToDo", "event": event}))
			self.assertIn("cannot be submitted", said)
		# A type that can be submitted never gets that sentence (the owner here has no read
		# access to it, so another, earlier rule may still refuse).
		try:
			self.set(name, "document_event", {"doctype": "Sales Invoice", "event": "on_submit"})
		except frappe.ValidationError as exc:
			self.assertNotIn("cannot be submitted", str(exc))

	def test_a_list_of_week_days_reads_in_words_on_the_list_too(self):
		name = self.routine(enabled=False)
		data = self.set(
			name, "schedule", {"repeat": "weekly", "time": "18:00", "days": ["Thursday", "Monday"]}
		)
		self.assertTrue(data["when"].startswith("Every Monday and Thursday at "))

	def test_bad_schedules_are_refused(self):
		name = self.routine(enabled=False)
		cases = (
			{"repeat": "hourly", "time": "09:00"},
			{"repeat": "daily", "time": "9am"},
			{"repeat": "daily", "time": "24:00"},
			{"repeat": "weekly", "time": "09:00", "days": []},
			{"repeat": "weekly", "time": "09:00", "days": ["Funday"]},
			{"repeat": "monthly", "time": "09:00", "day_of_month": 32},
			{"repeat": "daily", "time": "09:00", "day_of_month": 3},
			{"repeat": "daily", "time": "09:00", "cron": "0 9 * * *"},  # both shapes
			{"repeat": "daily", "time": "09:00", "skip_holidays": 1, "holiday_list": "No Such List"},
			{"timezone": "Asia/Kolkata"},  # nothing to keep: the routine has no schedule yet
		)
		for settings in cases:
			with self.subTest(settings=settings):
				self.refused(lambda settings=settings: self.set(name, "schedule", settings))
		self.assertEqual(self.stored(name).trigger_type, "manual")

	def test_a_custom_cron_is_shown_read_only_and_kept_on_save(self):
		name = self.routine(enabled=False, trigger_type="schedule", cron="*/30 * * * *")
		shown = self.get(name)["schedule"]["simple"]
		self.assertEqual(shown, {"custom": True, "text": "Every 30 minutes"})
		self.set(name, "schedule", {"timezone": "Asia/Kolkata"})
		self.assertEqual(
			(self.stored(name).cron, self.stored(name).timezone), ("*/30 * * * *", "Asia/Kolkata")
		)

	def test_the_same_simple_schedule_again_changes_nothing(self):
		name = self.routine(trigger_type="schedule", cron="0 9 * * 1-5", timezone="Asia/Kolkata")
		before = self.stored(name)
		self.set(name, "schedule", {"repeat": "weekdays", "time": "09:00"})  # zone kept
		after = self.stored(name)
		self.assertEqual((after.enabled, after.version, after.timezone), (1, before.version, "Asia/Kolkata"))
		self.set(name, "schedule", {"repeat": "weekdays", "time": "10:00"})
		self.assertEqual(self.stored(name).enabled, 0)  # a change switches it off, as before

	# apps

	def fake_app(self, keys=("gmail",)):
		self._start(patch("jarvis.agents.agent_apps.keys", return_value=list(keys)))
		ready = [{"connector": "c-gmail", "key": "gmail", "label": "Gmail"}]
		self._start(patch("jarvis.agents.agent_apps.connected_apps", return_value=ready))
		rows = {"c-gmail": {k: APP_ROW[k] for k in ("allowed_actions", "tools_cache")}}
		self.connector_rows = self._start(patch.object(start_controls, "_connector_rows", return_value=rows))
		self._start(patch("jarvis.connectors.broker._resolve_row", return_value=frappe._dict(APP_ROW)))
		# The watch check reads the app (test_agents_app_watch): one item with an id.
		found = {"ok": True, "result": {"structuredContent": {"threads": [{"id": "t1"}]}}}
		self._start(patch("jarvis.connectors.broker.call", return_value=found))
		# Not this module's budget: the per-person hourly count lives in redis across runs.
		self._start(patch("jarvis.agents.trigger_apps._take_check", return_value=True))

	def test_the_apps_list_holds_only_safe_reads_the_screen_can_fill(self):
		name = self.routine(enabled=False)
		self.fake_app(keys=("gmail", "slack"))  # slack is on the agent's list but not connected
		data = self.api(api_routines.get_start_apps, name)
		self.assertEqual([a["key"] for a in data["apps"]], ["gmail"])
		actions = data["apps"][0]["actions"]
		self.assertEqual([a["id"] for a in actions], ["search_threads"])  # no write, no object arg
		self.assertEqual(
			actions[0]["args"],
			[
				{"name": "query", "label": "Search for", "kind": "text", "required": True, "help": ""},
				{
					"name": "max_results",
					"label": "Max results",
					"kind": "number",
					"required": False,
					"help": "",
				},
				{
					"name": "order",
					"label": "Order",
					"kind": "choice",
					"required": False,
					"help": "",
					"options": [
						{"value": "newest", "label": "newest"},
						{"value": "oldest", "label": "oldest"},
					],
				},
			],
		)
		self.assertEqual(data["max_on_per_person"], trigger_apps.MAX_ENABLED_PER_OWNER)
		self.assertNotIn("tools_cache", json.dumps(data))

	def test_an_app_event_is_stored_as_the_engine_reads_it(self):
		name = self.routine(enabled=False)
		self.fake_app()
		settings = {
			"app": "gmail",
			"action": "search_threads",
			"args": {"query": "from:shop", "order": "newest"},
		}
		data = self.set(name, "app_event", settings)
		self.assertEqual(json.loads(self.stored(name).trigger_config), settings)
		self.assertEqual((data["app_event"]["app"], data["app_event"]["items"]), ("gmail", None))

	def test_an_app_the_person_has_not_connected_is_refused(self):
		name = self.routine(enabled=False)
		settings = {"app": "gmail", "action": "search_threads", "args": {"query": "x"}}
		said = self.refused(lambda: self.set(name, "app_event", settings))
		self.assertIn("Add gmail to this agent's apps first", said)  # the agent has no apps
		self._start(patch("jarvis.agents.agent_apps.keys", return_value=["gmail"]))
		with patch("jarvis.connectors.broker._resolve_row", side_effect=Exception("connector_not_found")):
			said = self.refused(lambda: self.set(name, "app_event", settings))
		self.assertEqual(said, "You have not connected gmail yet.")
		# resolves, but not ready now (not tested, or no sign-in): not on the list, so refused
		self._start(patch("jarvis.connectors.broker._resolve_row", return_value=frappe._dict(APP_ROW)))
		self._start(patch("jarvis.agents.agent_apps.connected_apps", return_value=[]))
		said = self.refused(lambda: self.set(name, "app_event", settings))
		self.assertEqual(said, "You have not connected gmail yet.")
		self.assertEqual(self.api(api_routines.get_start_apps, name)["apps"], [])
		self.assertEqual(self.stored(name).trigger_type, "manual")

	def test_bad_app_events_are_refused(self):
		name = self.routine(enabled=False)
		self.fake_app()
		cases = (
			{"action": "send_message"},  # a write: not pollable
			{"action": "list_labels", "args": {"scope": {}}},  # needs what the screen cannot fill
			{"args": {}},  # the required query is missing
			{"args": {"query": "x", "folder": "inbox"}},  # not an argument of the action
			{"args": {"query": "x", "order": "random"}},  # not in its list
			{"args": {"query": "x", "max_results": "ten"}},
			{"action": "send_message", "args": {"x": 1}},  # a write with settings, refused either way
		)
		for change in cases:
			settings = {"app": "gmail", "action": "search_threads", **change}
			with self.subTest(settings=settings):
				self.refused(lambda settings=settings: self.set(name, "app_event", settings))
		self.assertEqual(self.stored(name).trigger_type, "manual")

	def test_an_action_with_no_known_schema_takes_no_settings(self):
		name = self.routine(enabled=False)
		self.fake_app()
		rows = {"c-gmail": {"allowed_actions": APP_ROW["allowed_actions"], "tools_cache": None}}
		self.connector_rows.return_value = rows
		settings = {"app": "gmail", "action": "search_threads", "args": {"query": "x"}}
		self.assertIn("takes no settings", self.refused(lambda: self.set(name, "app_event", settings)))
		self.set(name, "app_event", {**settings, "args": {}})
		self.assertEqual(json.loads(self.stored(name).trigger_config)["action"], "search_threads")

	# engine: an app event without a path to its list

	def test_an_app_event_finds_its_list_ids_and_fields_by_itself(self):
		self.assertEqual(trigger_apps._auto_items([{"id": 1}]), [{"id": 1}])
		self.assertEqual(trigger_apps._auto_items({"threads": [{"id": 1}], "next": "x"}), [{"id": 1}])
		self.assertEqual(trigger_apps._auto_items({"threads": []}), [])
		self.assertIsNone(trigger_apps._auto_items({"a": [{"id": 1}], "b": [{"id": 2}]}))  # which one?
		self.assertIsNone(trigger_apps._auto_items("text"))
		config = {"app": "gmail", "action": "search_threads"}
		item = {"id": "t1", "subject": "Hi", "nested": {"x": 1}, "size": 3}
		self.assertEqual(
			trigger_apps.events_of([item], config),
			[{"id": "t1", "data": {"id": "t1", "subject": "Hi", "size": 3}, "time": None}],
		)
		self.assertEqual(trigger_apps.events_of([item], {**config, "fields": []})[0]["data"], {})
		trigger_apps.validate(frappe._dict(trigger_config=json.dumps(config), enabled=0))  # no error

	def test_an_app_event_polls_through_the_found_list(self):
		row = frappe._dict(routine_owner=OWNER, agent=self.agent.name)
		config = {"app": "gmail", "action": "search_threads", "args": {"query": "x"}}
		answer = {"ok": True, "result": {"structuredContent": {"threads": [{"id": "t1", "subject": "Hi"}]}}}
		source = trigger_apps.ConnectorSource(row.routine_owner, row.agent, config)
		with (
			patch("jarvis.connectors.broker._resolve_row", return_value=frappe._dict(APP_ROW)),
			patch("jarvis.connectors.broker.call", return_value=answer) as call,
		):
			events, cursor = source.poll(None)
		call.assert_called_once_with("gmail", "search_threads", {"query": "x"})
		self.assertEqual(events, [{"id": "t1", "data": {"id": "t1", "subject": "Hi"}, "time": None}])
		self.assertIsNone(cursor)

	def test_switch_on_still_checks_the_app_and_the_cap(self):
		name = self.routine(enabled=False)
		self.fake_app()
		self.set(name, "app_event", {"app": "gmail", "action": "search_threads", "args": {"query": "x"}})
		with (
			patch.object(trigger_apps, "MAX_ENABLED_PER_OWNER", 0),
			self.assertRaises(frappe.ValidationError),
		):
			routine_store.set_enabled(name, True, owner=OWNER)
		routine_store.set_enabled(name, True, owner=OWNER)
		self.assertEqual(self.stored(name).enabled, 1)

	# review fixes F-B3 to F-B5

	def masked(self, meta, *, right: bool):
		"""``priority`` of ToDo masked (Frappe v16 ``mask``); ``right``: the owner holds the mask
		right at its permlevel. Answers by permission type, read as Frappe answers it."""
		real = meta.get_permlevel_access

		def access(permission_type="read", parenttype=None, *, user=None):
			if permission_type == "mask":
				return [0] if right else []
			return real(permission_type, parenttype, user=user)

		real_meta = frappe.get_meta
		return (
			patch.object(meta.get_field("priority"), "mask", 1, create=True),
			patch.object(meta, "get_permlevel_access", side_effect=access),
			patch(
				"frappe.get_meta",
				side_effect=lambda dt, *a, **k: meta if dt == "ToDo" else real_meta(dt, *a, **k),
			),
		)

	def test_a_masked_field_is_left_out_and_refused_without_the_mask_right(self):
		meta = frappe.get_meta("ToDo")
		condition = {"priority": "High"}
		record = frappe._dict(doctype="ToDo", priority="High", status="Open")
		one, two, three = self.masked(meta, right=False)
		with one, two, three:
			with _as(OWNER):
				fields = start_controls.fields_of(meta, OWNER)
			self.assertNotIn("priority", fields)  # not offered on the screen
			self.assertIn("status", fields)
			with self.assertRaises(frappe.ValidationError) as raised:  # at save and at switch on
				triggers.validate_condition("ToDo", json.dumps(condition), OWNER)
			self.assertIn("Field not readable by the routine owner: priority", str(raised.exception))
			with self.assertRaises(triggers.ConditionError):  # on each event
				triggers.condition_matches(condition, record, OWNER)
			name = self.routine(enabled=False)
			rows = [{"field": "priority", "op": "is", "value": "High"}]
			self.refused(lambda: self.set(name, "state_reached", {"doctype": "ToDo", "rows": rows}))
		one, two, three = self.masked(meta, right=True)
		with one, two, three:
			with _as(OWNER):
				self.assertIn("priority", start_controls.fields_of(meta, OWNER))
			triggers.validate_condition("ToDo", json.dumps(condition), OWNER)
			self.assertTrue(triggers.condition_matches(condition, record, OWNER))

	def test_an_app_event_keeps_short_text_keys_a_short_time_and_a_bounded_size(self):
		config = {"app": "gmail", "action": "search_threads", "time": "at"}
		item = {"id": "t1", 7: "number key", "k" * 141: "long key", "k" * 140: "ok", "at": "x" * 500}
		event = trigger_apps.events_of([item], config)[0]
		self.assertNotIn(7, event["data"])
		self.assertNotIn("k" * 141, event["data"])
		self.assertEqual(event["data"]["k" * 140], "ok")
		self.assertEqual(len(event["time"]), trigger_apps.MAX_TIME_CHARS)
		self.assertEqual(trigger_apps.MAX_EVENT_BYTES, 64 * 1024)  # the web call's body cap
		# 20 fields of 1000 wide characters: more than the cap as JSON. Fields past it are left
		# out; the event and its id stay.
		big = {"id": "t2", **{f"f{i:02d}": "\U0001f600" * 1000 for i in range(20)}}
		event = trigger_apps.events_of([big], {"app": "gmail", "action": "search_threads"})[0]
		self.assertEqual(event["id"], "t2")
		self.assertLessEqual(len(json.dumps(event["data"]).encode()), trigger_apps.MAX_EVENT_BYTES)
		self.assertLess(len(event["data"]), 21)
		self.assertIn("id", event["data"])
		with patch.object(trigger_apps, "MAX_EVENT_BYTES", 60):
			small = trigger_apps.events_of(
				[{"id": "t3", "a": "x" * 30, "b": "y" * 30}], {"app": "gmail", "action": "search_threads"}
			)[0]
		self.assertEqual(small["data"], {"id": "t3", "a": "x" * 30})

	def test_wrong_typed_schedule_and_row_values_get_a_sentence_never_a_type_error(self):
		name = self.routine(enabled=False)
		schedules = (
			{"repeat": "weekly", "time": "09:00", "days": [[]]},
			{"repeat": "weekly", "time": "09:00", "days": [{}]},
			{"repeat": "weekly", "time": "09:00", "days": [1]},
			{"repeat": "weekly", "time": "09:00", "days": "Monday"},
			{"repeat": ["daily"], "time": "09:00"},
			{"repeat": {"a": 1}, "time": "09:00"},
			{"repeat": "daily", "time": ["09:00"]},
			{"repeat": "daily", "time": "0٩:00"},  # an Arabic-Indic digit
			{"repeat": "monthly", "time": "09:00", "day_of_month": "²"},
			{"repeat": "monthly", "time": "09:00", "day_of_month": "9" * 5000},
			{"repeat": "monthly", "time": "09:00", "day_of_month": []},
			{"repeat": "monthly", "time": "09:00", "day_of_month": True},
			{"repeat": "monthly", "time": "09:00", "day_of_month": 1.5},
		)
		for settings in schedules:
			with self.subTest(settings=str(settings)[:80]):
				self.refused(lambda settings=settings: self.set(name, "schedule", settings))
		self.assertEqual(
			start_controls.cron_from_simple({"repeat": "monthly", "time": "09:00", "day_of_month": "07"}),
			"0 9 7 * *",
		)
		rows = (
			[{"field": "status", "op": []}],
			[{"field": "status", "op": {"a": 1}}],
			[{"field": ["status"], "op": "is", "value": "Open"}],
			[{"field": "status", "op": "is", "value": {"a": 1}}],
		)
		for bad in rows:
			with self.subTest(rows=bad):
				self.refused(
					lambda bad=bad: self.set(name, "state_reached", {"doctype": "ToDo", "rows": bad})
				)
		number = {"kind": "number", "label": "Total"}
		with self.assertRaises(frappe.ValidationError):
			start_controls._typed(number, 10**400)  # too big for a float
		with self.assertRaises(frappe.ValidationError):
			start_controls._check_arg_value({"kind": "number", "label": "Max"}, 10**400)
		self.assertEqual(self.stored(name).trigger_type, "manual")

	def test_an_app_event_with_a_wrong_typed_since_arg_gets_a_sentence(self):
		name = self.routine(enabled=False)
		self.fake_app()
		for since in (["after"], {"a": 1}):
			settings = {
				"app": "gmail",
				"action": "search_threads",
				"args": {"query": "x"},
				"since_arg": since,
			}
			with self.subTest(since=since):
				self.refused(lambda settings=settings: self.set(name, "app_event", settings))

	def holiday_list(self) -> str:
		name = "AF Start Holidays"
		if not frappe.db.exists("DocType", "Holiday List"):
			self.skipTest("no Holiday List on this site")
		if not frappe.db.exists("Holiday List", name):
			frappe.get_doc(
				{
					"doctype": "Holiday List",
					"holiday_list_name": name,
					"from_date": "2031-01-01",
					"to_date": "2031-12-31",
					"holidays": [{"holiday_date": "2031-03-10", "description": "Closed"}],
				}
			).insert(ignore_permissions=True)
		return name

	def test_a_holiday_list_the_person_cannot_read_reads_as_missing_and_a_name_is_cut(self):
		name = self.routine(enabled=False)
		holidays = self.holiday_list()
		real = frappe.has_permission

		def may(readable):
			def check(doctype=None, *args, **kwargs):
				if doctype == "Holiday List":
					return readable
				return real(doctype, *args, **kwargs)

			return patch("frappe.has_permission", side_effect=check)

		settings = {"repeat": "daily", "time": "09:00", "skip_holidays": 1}
		with may(False):
			hidden = self.refused(lambda: self.set(name, "schedule", {**settings, "holiday_list": holidays}))
		missing = self.refused(
			lambda: self.set(name, "schedule", {**settings, "holiday_list": "No Such List"})
		)
		self.assertEqual(hidden, api_routines.NO_HOLIDAY_LIST.format(holidays))
		self.assertEqual(missing, api_routines.NO_HOLIDAY_LIST.format("No Such List"))
		long_name = self.refused(lambda: self.set(name, "schedule", {**settings, "holiday_list": "x" * 5000}))
		self.assertLessEqual(len(long_name), len(api_routines.NO_HOLIDAY_LIST) + api_routines.MAX_ECHO)
		with may(True):
			self.set(name, "schedule", {**settings, "holiday_list": holidays})
		self.assertEqual(frappe.db.get_value(ROUTINE, name, "holiday_list"), holidays)

	def test_the_apps_list_reads_the_tools_cache_once_per_app(self):
		name = self.routine(enabled=False)
		self.fake_app()
		real = json.loads
		with (
			patch("jarvis.connectors.policy.input_schema") as per_action,
			patch("json.loads", side_effect=real) as loads,
		):
			data = self.api(api_routines.get_start_apps, name)
		per_action.assert_not_called()
		parsed = [c for c in loads.call_args_list if c.args and c.args[0] == APP_ROW["tools_cache"]]
		self.assertEqual(len(parsed), 1)
		self.assertEqual([a["id"] for a in data["apps"][0]["actions"]], ["search_threads"])
