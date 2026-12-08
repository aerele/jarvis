"""The routine's start screen API (U11): ``get_routine_start``, ``set_routine_start`` and
``make_routine_secret`` in ``jarvis.agents.api_routines``.

Owner only, the same words for a missing routine and anyone else's; a start change saves the
routine switched off; never while a run is in progress; the web call's secret is returned once,
kept as a hash, and a new one ends the old one; refused inside a tool call. The fixtures and the
real web call come from ``test_agents_trigger_kinds`` (nothing but the job's commit and enqueue
and the entitlement lookup is patched there)."""

from __future__ import annotations

import hashlib
import json
from unittest.mock import patch

import frappe

from jarvis.agents import api_routines, routine_store, runner
from jarvis.tests._user_agent_helpers import DOCTYPE, OTHER, OWNER, _as
from jarvis.tests.test_agents_trigger_kinds import KindsCase

ROUTINE = "Jarvis Routine"
SCHEDULE = {"cron": "0 9 * * 1-5", "timezone": "Asia/Kolkata"}
APP = {"app": "gmail", "action": "search_threads", "items": "threads", "id": "id", "fields": ["subject"]}
COLUMNS = ("cron", "timezone", "holiday_list", "event_doctype", "event", "event_condition", "trigger_config")


class TestRoutineStartApi(KindsCase):
	def get(self, name, user=OWNER) -> dict:
		with _as(user):
			return api_routines.get_routine_start(name)["data"]

	def set(self, name, kind, settings=None, user=OWNER) -> dict:
		with _as(user):
			return api_routines.set_routine_start(name, kind, settings)["data"]

	def secret(self, name, user=OWNER) -> dict:
		with _as(user):
			return api_routines.make_routine_secret(name)["data"]

	def stored(self, name) -> frappe._dict:
		return frappe.db.get_value(ROUTINE, name, ["enabled", "trigger_type", *COLUMNS], as_dict=True)

	def share(self, *users):
		with _as(OWNER):
			doc = frappe.get_doc(DOCTYPE, self.agent.name)  # to save the agent's sharing
			doc.visibility = "Shared" if users else "Private"
			doc.set("access", [{"principal_type": "User", "principal": u} for u in users])
			doc.save()

	# who may

	def test_the_owner_reads_how_the_routine_starts(self):
		name = self.routine(enabled=False)
		data = self.get(name)
		self.assertEqual((data["name"], data["kind"], data["enabled"], data["busy"]), (name, "manual", 0, 0))
		self.assertEqual(data["when"], "Only when run by hand")
		self.assertEqual(
			data["webhook"], {"url": None, "header": "X-Jarvis-Secret", "has_secret": 0, "fields": []}
		)
		self.assertEqual(data["app_event"], {})

	def test_anyone_else_gets_the_same_not_found_words(self):
		name = self.routine(enabled=False, trigger_type="webhook")
		self.share(OTHER)  # a shared person sees the routine as a template, not its start
		calls = (
			lambda user, routine: self.get(routine, user),
			lambda user, routine: self.set(routine, "manual", user=user),
			lambda user, routine: self.secret(routine, user),
		)
		for call in calls:
			for routine in (name, "no-such-routine"):
				with self.subTest(routine=routine), self.assertRaises(frappe.PermissionError) as raised:
					call(OTHER if routine == name else OWNER, routine)
				self.assertEqual(str(raised.exception), runner.NOT_FOUND)
		self.assertEqual(self.stored(name).trigger_type, "webhook")
		self.assertIsNone(frappe.db.get_value(ROUTINE, name, "webhook_secret_hash"))

	def test_refused_inside_a_tool_call(self):
		name = self.routine(enabled=False, trigger_type="webhook")
		frappe.local.jarvis_dispatch_depth = 1
		try:
			with self.assertRaises(frappe.PermissionError):
				self.set(name, "manual")
			with self.assertRaises(frappe.PermissionError):
				self.secret(name)
		finally:
			frappe.local.jarvis_dispatch_depth = 0
		self.assertIsNone(frappe.db.get_value(ROUTINE, name, "webhook_secret_hash"))

	# set_routine_start

	def test_each_kind_saves_its_own_settings_and_clears_the_rest(self):
		name = self.routine(enabled=False)
		data = self.set(
			name, "document_event", {"doctype": "ToDo", "event": "on_update", "condition": {"status": "Open"}}
		)
		raw = ("doctype", "event", "condition")
		self.assertEqual(
			{k: data["record_event"][k] for k in raw},
			{"doctype": "ToDo", "event": "on_update", "condition": {"status": "Open"}},
		)
		data = self.set(name, "state_reached", {"doctype": "ToDo", "condition": '{"status": "Open"}'})
		self.assertEqual(
			{k: data["state"][k] for k in ("doctype", "condition")},
			{"doctype": "ToDo", "condition": {"status": "Open"}},
		)
		self.assertEqual(
			data["record_event"], {"doctype": None, "event": None, "condition": None, "filter": None}
		)
		self.assertFalse(self.stored(name).event)
		data = self.set(name, "schedule", SCHEDULE)
		self.assertEqual(
			(data["schedule"]["cron"], data["schedule"]["timezone"]), (SCHEDULE["cron"], "Asia/Kolkata")
		)
		self.assertTrue(data["schedule"]["text"])
		stored = self.stored(name)
		self.assertFalse(stored.event_doctype or stored.event_condition)
		data = self.set(name, "webhook", {"fields": ["email"]})
		self.assertEqual(data["webhook"]["fields"], ["email"])
		self.assertEqual((data["webhook"]["url"], data["webhook"]["has_secret"]), (None, 0))
		self.assertFalse(self.stored(name).cron)
		with (
			patch("jarvis.agents.trigger_apps._check_app") as check,
			patch("jarvis.agents.start_controls.check_app_args") as args,
			patch("jarvis.agents.trigger_apps.check_watch", return_value={"ok": True, "code": "empty"}),
		):
			data = self.set(name, "app_event", APP)
		check.assert_called_once()
		args.assert_called_once()
		self.assertEqual(data["app_event"]["app"], "gmail")
		self.assertEqual(data["app_event"]["fields"], ["subject"])
		data = self.set(name, "manual")
		self.assertEqual(data["kind"], "manual")
		stored = self.stored(name)
		self.assertFalse([c for c in COLUMNS if stored.get(c)])

	def test_a_start_change_saves_the_routine_off_and_the_same_settings_change_nothing(self):
		name = self.routine()  # on, by hand
		self.assertEqual(self.set(name, "schedule", SCHEDULE)["enabled"], 0)
		routine_store.set_enabled(name, True, owner=OWNER)
		self.assertEqual(self.set(name, "schedule", SCHEDULE)["enabled"], 1)
		self.assertEqual(self.set(name, "schedule", {**SCHEDULE, "cron": "0 10 * * *"})["enabled"], 0)

	def test_refused_while_a_run_is_in_progress(self):
		name = self.routine()
		runner.start(name, trigger="manual", run_user=OWNER)  # queued: the job is not run here
		with self.assertRaises(frappe.ValidationError) as raised:
			self.set(name, "schedule", SCHEDULE)
		self.assertEqual(str(raised.exception), routine_store.IN_PROGRESS)
		self.assertEqual(self.stored(name).trigger_type, "manual")

	def test_bad_starts_are_refused(self):
		name = self.routine(enabled=False)
		cases = (
			("sometimes", {}),
			("schedule", {"event": "on_update"}),  # a setting of another kind
			("schedule", {"cron": 9}),
			("schedule", {"cron": "not a cron"}),
			("state_reached", {"doctype": "ToDo", "condition": {"status": {"changed": True}}}),
			("webhook", {"fields": "email"}),
			("document_event", {"doctype": "ToDo", "event": "on_update", "condition": {"no_such_field": 1}}),
		)
		for kind, settings in cases:
			with self.subTest(kind=kind, settings=settings), self.assertRaises(frappe.ValidationError):
				self.set(name, kind, settings)
		self.assertEqual(self.stored(name).trigger_type, "manual")

	# make_routine_secret

	def test_the_secret_is_returned_once_and_only_its_hash_is_kept(self):
		name = self.routine(enabled=False)
		self.set(name, "webhook", {"fields": ["email"]})
		made = self.secret(name)
		hook = frappe.db.get_value(ROUTINE, name, "webhook_id")
		self.assertTrue(
			made["url"].endswith(f"/api/method/jarvis.agents.trigger_webhook.receive?hook={hook}")
		)
		self.assertEqual(made["header"], "X-Jarvis-Secret")
		stored = frappe.db.get_value(ROUTINE, name, "webhook_secret_hash")
		self.assertEqual(stored, hashlib.sha256(made["secret"].encode()).hexdigest())
		data = self.get(name)
		self.assertEqual((data["webhook"]["url"], data["webhook"]["has_secret"]), (made["url"], 1))
		with _as(OWNER):
			reads = [data, api_routines.get_routine(name), api_routines.list_routines(self.agent.name)]
		for read in reads:
			self.assertNotIn(made["secret"], json.dumps(read, default=str))
			self.assertNotIn(stored, json.dumps(read, default=str))

	def test_a_new_secret_ends_the_old_one_and_keeps_the_address(self):
		name, old = self.webhook_routine()
		url = self.get(name)["webhook"]["url"]
		new = self.secret(name)
		self.assertNotEqual(new["secret"], old)
		self.assertEqual(new["url"], url)
		self.assertEqual(self.call(name, old), ({"ok": False}, 403))
		self.assertEqual(self.runs(name), [])
		self.assertEqual(self.call(name, new["secret"])[1], 202)
		self.assertEqual([r.trigger for r in self.runs(name)], ["webhook"])

	def test_only_a_web_call_routine_has_a_secret(self):
		name = self.routine(enabled=False)
		with self.assertRaises(frappe.ValidationError):
			self.secret(name)
		self.assertIsNone(frappe.db.get_value(ROUTINE, name, "webhook_secret_hash"))

	def test_leaving_the_web_call_drops_the_secret(self):
		name, secret = self.webhook_routine()
		self.set(name, "manual")
		self.assertIsNone(frappe.db.get_value(ROUTINE, name, "webhook_secret_hash"))
		self.assertEqual(self.set(name, "webhook", {"fields": ["email"]})["webhook"]["has_secret"], 0)
		self.assertEqual(self.call(name, secret)[0], {"ok": False})

	# copy

	def test_a_shared_persons_copy_starts_by_hand_with_no_start_settings(self):
		"""Security review finding 6: the owner's app settings never reach another person."""
		name = self.routine(enabled=False, trigger_type="app_event", trigger_config=json.dumps(APP))
		self.share(OTHER)
		with _as(OTHER):
			copy = api_routines.copy_routine(name)["data"]["name"]
		row = self.stored(copy)
		self.assertEqual(frappe.db.get_value(ROUTINE, copy, ["routine_owner", "webhook_id"]), (OTHER, None))
		self.assertEqual((row.trigger_type, row.enabled), ("manual", 0))
		self.assertFalse([c for c in COLUMNS if row.get(c)])
		schedule = self.routine(enabled=False, trigger_type="schedule", **SCHEDULE)
		with _as(OTHER):
			copy = api_routines.copy_routine(schedule)["data"]["name"]
		self.assertEqual(self.stored(copy).trigger_type, "manual")
		self.assertFalse(self.stored(copy).cron)

	def test_the_owners_own_copy_keeps_its_start_settings_but_no_address(self):
		name = self.routine(enabled=False, trigger_type="app_event", trigger_config=json.dumps(APP))
		with _as(OWNER):
			copy = api_routines.copy_routine(name)["data"]["name"]
		row = frappe.db.get_value(
			ROUTINE, copy, ["routine_owner", "trigger_type", "trigger_config", "webhook_id"], as_dict=True
		)
		self.assertEqual((row.routine_owner, row.trigger_type), (OWNER, "app_event"))
		self.assertEqual(json.loads(row.trigger_config), APP)
		self.assertIsNone(row.webhook_id)
