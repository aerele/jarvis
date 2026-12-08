"""The three newer start kinds (state reached, web call, app event) on the REAL path: the
entry point, ``triggers._start``, the real ``runner.start`` and ``runner.execute``, down to
the Run row and the RunDTO. A run is stored with its true kind, and every door the other
kinds pass holds (switched off, pause, the site's trigger switch, a draft agent, dedupe, the
owner's read access).

Patched only: the job's commit and enqueue (nothing commits; ``runner.execute`` is called
by hand), the entitlement lookup, and the connected app (a fake source: no app is connected
on a test site). ``UserAgentCase`` also holds the site run cap off (the shared test site
keeps other tests' queued runs) and runs a document event's deferred starts inline."""

from __future__ import annotations

import hashlib
import json
from datetime import timedelta
from unittest.mock import patch

import frappe
from frappe.utils import now_datetime
from werkzeug.test import EnvironBuilder
from werkzeug.wrappers import Request

from jarvis.agents import (
	api_routines,
	door,
	routine_store,
	runner,
	self_routines,
	trigger_apps,
	trigger_state,
	trigger_webhook,
	triggers,
)
from jarvis.agents import steps as S
from jarvis.chat import user_agents
from jarvis.tests._user_agent_helpers import DOCTYPE, OTHER, OWNER, UserAgentCase, _as

ROUTINE = "Jarvis Routine"
RUN = "Jarvis Routine Run"
PENDING = "Jarvis Routine Pending"
NOTIFY = {"step_no": 1, "step": "notify.owner", "params_json": '{"template": "Hi {title}"}'}
PEER = "127.0.0.1"


class FakeSource(trigger_apps.EventSource):
	"""Stands in for a connected app: each poll returns the next batch of events."""

	def __init__(self, *batches):
		self.batches = list(batches)

	def poll(self, cursor):
		events = self.batches.pop(0) if self.batches else []
		return events, (events[-1]["time"] if events else cursor)


class KindsCase(UserAgentCase):
	def setUp(self):
		super().setUp()
		frappe.db.delete(ROUTINE)
		frappe.db.delete(PENDING)
		triggers.clear_cache()
		self.addCleanup(triggers.clear_cache)
		self._start(patch("jarvis.chat.user_agent_scheduler.entitlement_code", return_value=None))
		self._start(patch("jarvis.agents.runner._commit"))
		self._start(patch("jarvis.agents.runner._enqueue"))
		self.agent = self.make_agent()
		key = door.budget_key(self.agent.name, OWNER)
		frappe.cache.delete(key)
		self.addCleanup(lambda: frappe.cache.delete(key))
		self.marker = f"afk-{frappe.generate_hash(length=8)}"

	def routine(self, *, enabled=True, **values) -> str:
		fields = {"agent": self.agent.name, "title": "Kinds", "steps": [dict(NOTIFY)], **values}
		name = routine_store.save_routine(fields, owner=OWNER)
		if enabled:
			routine_store.set_enabled(name, True, owner=OWNER)
		self.addCleanup(self._forget_counters, name)
		return name

	def _forget_counters(self, name):
		hour = now_datetime().strftime("%Y%m%d%H")
		frappe.cache.delete(frappe.cache.make_key(trigger_webhook.CALLS_KEY.format(routine=name, hour=hour)))
		frappe.cache.delete(frappe.cache.make_key(runner.STARTS_KEY.format(routine=name, hour=hour)))
		for address in ("unknown", PEER):
			digest = hashlib.sha256(address.encode()).hexdigest()[:32]
			frappe.cache.delete(frappe.cache.make_key(trigger_webhook.IP_KEY.format(digest=digest)))

	def runs(self, name) -> list:
		return frappe.get_all(
			RUN, filters={"routine": name}, fields=["name", "trigger", "run_user", "status", "state_json"]
		)

	def finish(self, run: str) -> str:
		runner.execute(run)
		return frappe.db.get_value(RUN, run, "status")

	# a web call

	def webhook_routine(self, **values) -> tuple[str, str]:
		name = self.routine(
			enabled=False, trigger_type="webhook", trigger_config=json.dumps({"fields": ["email"]}), **values
		)
		with _as(OWNER):
			secret = trigger_webhook.make_webhook_secret(name)["data"]["secret"]
		routine_store.set_enabled(name, True, owner=OWNER)
		return name, secret

	def call(self, name, secret, body=None):
		hook = frappe.db.get_value(ROUTINE, name, "webhook_id")
		env = EnvironBuilder(
			path="/api/method/jarvis.agents.trigger_webhook.receive",
			query_string={"hook": hook},
			method="POST",
			data=json.dumps(body if body is not None else {"email": "a@b.c"}).encode(),
			headers={trigger_webhook.HEADER: secret},
			content_type="application/json",
			environ_base={"REMOTE_ADDR": PEER},
		)
		frappe.local.request = Request(env.get_environ())
		frappe.local.response = frappe._dict()
		try:
			out = trigger_webhook.receive()
		finally:
			del frappe.local.request
		return out, frappe.local.response.get("http_status_code")

	# a record that reaches a state

	def state_routine(self) -> str:
		return self.routine(
			trigger_type="state_reached",
			event_doctype="ToDo",
			event_condition=json.dumps({"status": "Open", "description": {"in": [self.marker]}}),
		)

	def todo(self, allocated_to=OWNER):
		doc = frappe.get_doc(
			{"doctype": "ToDo", "description": self.marker, "allocated_to": allocated_to, "status": "Open"}
		)
		doc.insert(ignore_permissions=True)
		return doc

	def sweep(self, name) -> int:
		row = frappe.db.get_value(
			ROUTINE,
			name,
			["name", "agent", "routine_owner", "event_doctype", "event_condition", "trigger_state"],
			as_dict=True,
		)
		return trigger_state.sweep(row)

	# an app event

	def app_routine(self) -> str:
		config = {"app": "gmail", "action": "search_threads", "items": "threads", "id": "id", "time": "date"}
		config["fields"] = ["subject"]
		watch = {"ok": True, "code": "empty", "count": 0, "text": "", "state": None}
		with (
			patch("jarvis.agents.trigger_apps._check_app"),
			patch("jarvis.agents.trigger_apps.check_watch", return_value=watch),
		):
			return self.routine(trigger_type="app_event", trigger_config=json.dumps(config))

	def poll(self, name, source) -> int:
		row = frappe.db.get_value(
			ROUTINE, name, ["name", "agent", "routine_owner", "trigger_config", "trigger_state"], as_dict=True
		)
		return trigger_apps.poll(row, source)


def _event(ident, day="01", **data):
	return {"id": ident, "data": data, "time": f"2031-01-{day}T10:00:00Z"}


class TestTrueKinds(KindsCase):
	def test_a_web_call_with_the_right_secret_queues_a_webhook_run_that_completes(self):
		name, secret = self.webhook_routine()
		self.assertEqual(self.call(name, secret), ({"ok": True}, 202))
		runs = self.runs(name)
		self.assertEqual(len(runs), 1)
		run = runs[0]
		self.assertEqual((run.trigger, run.run_user, run.status), ("webhook", OWNER, "queued"))
		state = json.loads(run.state_json)
		self.assertEqual(state[S.CONTEXT]["data"], {"email": "a@b.c"})
		self.assertEqual(state[S.START_KEY], "webhook")
		self.assertNotIn(secret, run.state_json)  # the secret never reaches the run
		self.assertEqual(self.finish(run.name), "completed")
		with _as(OWNER):
			dto = api_routines.get_run(run.name)["data"]
			listed = api_routines.list_agent_runs(self.agent.name)["data"]
		self.assertEqual(dto["trigger"], "webhook")
		self.assertEqual([r["trigger"] for r in listed if r["name"] == run.name], ["webhook"])

	def test_the_same_web_call_twice_starts_one_run(self):
		name, secret = self.webhook_routine()
		self.call(name, secret)
		self.assertEqual(self.call(name, secret), ({"ok": True, "duplicate": True}, None))
		self.assertEqual(len(self.runs(name)), 1)

	def test_a_wrong_secret_starts_no_run(self):
		name, _secret = self.webhook_routine()
		self.assertEqual(self.call(name, "wrong"), ({"ok": False}, 403))
		self.assertEqual(self.runs(name), [])

	def test_a_record_that_reaches_the_state_starts_one_run_not_two(self):
		name = self.state_routine()
		self.assertEqual(self.sweep(name), 0)  # the first sweep only records
		doc = self.todo()
		self.assertEqual(self.sweep(name), 1)
		runs = self.runs(name)
		self.assertEqual([(r.trigger, r.run_user) for r in runs], [("state_reached", OWNER)])
		self.assertEqual(json.loads(runs[0].state_json)[S.CONTEXT]["docname"], doc.name)
		self.assertEqual(self.finish(runs[0].name), "completed")
		doc.reload()
		doc.priority = "High"  # saved again, still in the state
		doc.save(ignore_permissions=True)
		self.assertEqual(self.sweep(name), 0)
		self.assertEqual(len(self.runs(name)), 1)

	def test_a_record_the_owner_cannot_read_starts_nothing(self):
		name = self.state_routine()
		self.sweep(name)
		self.todo(allocated_to=OTHER)  # made by Administrator for someone else
		self.assertEqual(self.sweep(name), 0)
		self.assertEqual(self.runs(name), [])

	def test_an_app_event_starts_one_run(self):
		name = self.app_routine()
		source = FakeSource([_event("t1")], [_event("t1"), _event("t2", "02", subject="Order 7")])
		self.assertEqual(self.poll(name, source), 0)
		self.assertEqual(self.poll(name, source), 1)
		runs = self.runs(name)
		self.assertEqual([(r.trigger, r.run_user) for r in runs], [("app_event", OWNER)])
		self.assertEqual(json.loads(runs[0].state_json)[S.CONTEXT]["data"], {"subject": "Order 7"})
		self.assertEqual(self.finish(runs[0].name), "completed")
		self.assertEqual(self.poll(name, FakeSource([_event("t2", "02", subject="Order 7")])), 0)
		self.assertEqual(len(self.runs(name)), 1)


class TestEveryDoorHolds(KindsCase):
	def test_paused_agents_start_nothing(self):
		name, secret = self.webhook_routine()
		state = self.state_routine()
		self.sweep(state)
		frappe.db.set_single_value("Jarvis Settings", user_agents.PAUSE_FLAG, 1)
		self.assertEqual(self.call(name, secret)[0], {"ok": False})
		self.todo()
		self.sweep(state)
		self.assertEqual(self.runs(name) + self.runs(state), [])

	def test_the_site_trigger_switch_stops_every_kind(self):
		name, secret = self.webhook_routine()
		state = self.state_routine()
		frappe.db.set_value(ROUTINE, state, "next_run_at", now_datetime() - timedelta(minutes=1))
		with patch.dict(frappe.conf, {triggers.OFF_SWITCH: 1}):
			self.assertEqual(self.call(name, secret), ({"ok": False}, 403))
			trigger_state.run_state_sweeps()
			trigger_apps.poll_app_events()
			self.assertEqual(triggers._start(name, "webhook", OWNER, {"data": {}}), triggers.REFUSED)
		self.assertEqual(self.runs(name) + self.runs(state), [])

	def test_a_switched_off_routine_never_starts_by_itself(self):
		for kind in ("webhook", "state_reached", "app_event"):
			with self.subTest(kind=kind):
				name = self.routine(enabled=False)
				frappe.db.set_value(ROUTINE, name, "trigger_type", kind)
				with self.assertRaises(frappe.PermissionError):
					runner.start(name, trigger=kind, run_user=OWNER, context={"dedupe_key": f"{name}:x"})
				# A kept start of a routine switched off since is refused, not run.
				self.assertEqual(triggers._start(name, kind, OWNER, {}, hold=False), triggers.REFUSED)
				self.assertEqual(self.runs(name), [])

	def test_a_draft_agent_runs_nothing_from_a_web_call(self):
		name, secret = self.webhook_routine()
		frappe.db.set_value(DOCTYPE, self.agent.name, "is_draft", 1)
		self.assertEqual(self.call(name, secret)[0], {"ok": False})
		self.assertEqual(self.runs(name), [])

	def test_only_the_owner_starts_a_run(self):
		name, _secret = self.webhook_routine()
		with self.assertRaises(frappe.PermissionError):
			runner.start(name, trigger="webhook", run_user=OTHER, context={"dedupe_key": f"{name}:o"})

	def test_a_web_call_run_never_changes_a_record(self):
		update = {"step_no": 1, "step": "erp.update", "params_json": "{}"}
		with self.assertRaises(frappe.PermissionError):
			runner._check_web_call_steps("webhook", [update])
		runner._check_web_call_steps("state_reached", [update])  # the rule is for web calls only


class TestTryEachKind(KindsCase):
	def settings(self) -> dict:
		condition = json.dumps({"status": "Open"})
		return {
			"manual": {},
			"schedule": {"cron": "0 9 * * 1-5", "timezone": "Asia/Kolkata"},
			"document_event": {"event_doctype": "ToDo", "event": "on_update"},
			"state_reached": {"event_doctype": "ToDo", "event_condition": condition},
			"webhook": {"trigger_config": json.dumps({"fields": ["email"]})},
			"app_event": {
				"trigger_config": json.dumps(
					{"app": "gmail", "action": "search_threads", "items": "threads", "id": "id"}
				)
			},
		}

	def test_a_test_run_of_each_kind_completes_and_says_what_starts_it(self):
		for kind, values in self.settings().items():
			with self.subTest(kind=kind):
				name = self.routine(enabled=False, trigger_type=kind, **values)
				run = runner.start(name, trigger=runner.DRY_RUN, run_user=OWNER)
				self.assertEqual(self.finish(run), "completed")
				with _as(OWNER):
					dto = api_routines.get_run(run)["data"]
				self.assertEqual(dto["trigger"], runner.DRY_RUN)
				self.assertEqual(dto["test"]["start"], kind)
				self.assertEqual(dto["test"]["start_words"], api_routines.TRY_STARTS[kind])


class TestStoredRoutineWords(KindsCase):
	"""ITEM 3: lists and cards describe a stored routine of the three kinds truthfully: its own
	words, no "next run" for a check time, and no schedule from chat over a screen-set start."""

	def test_the_routine_view_says_how_each_kind_starts_and_shows_no_check_time_as_a_run(self):
		state = self.state_routine()
		self.assertTrue(frappe.db.get_value(ROUTINE, state, "next_run_at"))  # its next check
		with _as(OWNER):
			dto = api_routines.get_routine(state)["data"]
		self.assertEqual(dto["trigger"]["when"], "When a ToDo reaches the state you set")
		self.assertIsNone(dto["next_run_at"])
		scheduled = self.routine(trigger_type="schedule", cron="0 9 * * *", timezone="Asia/Kolkata")
		with _as(OWNER):
			dto = api_routines.get_routine(scheduled)["data"]
		self.assertTrue(dto["next_run_at"])
		self.assertEqual(dto["trigger"]["when"], dto["trigger"]["schedule_text"])

	def test_the_chat_list_has_no_next_run_for_a_state_routine(self):
		state = self.state_routine()
		with _as(OWNER):
			items = self_routines.list_routines(self.agent.name, OWNER)
		item = next(i for i in items if i["routine"] == state)
		self.assertEqual((item["when"], item["next_run"]), ("When a ToDo reaches the state you set", ""))

	def test_switching_on_a_state_routine_from_chat_names_no_next_run(self):
		name = self.state_routine()
		routine_store.set_enabled(name, False, owner=OWNER)
		seen = str(frappe.db.get_value(ROUTINE, name, "modified"))
		with _as(OWNER):
			out = self_routines.apply(
				{"action": "on", "routine": name, "agent": self.agent.name, "seen": seen}
			)
		self.assertEqual(out["note"], "Switched on.")

	def test_a_schedule_from_chat_is_refused_for_a_screen_set_start(self):
		name, _secret = self.webhook_routine()
		with (
			patch("jarvis.agents.self_routines.chat_scope", return_value=(self.agent.name, OWNER)),
			patch("jarvis.agents.self_routines.refuse_main_chat"),
			_as(OWNER),
			self.assertRaises(frappe.ValidationError) as raised,
		):
			self_routines.precheck("schedule", {"routine": name, "trigger": {"type": "manual"}})
		self.assertIn("on its screen in Jarvis", str(raised.exception))
		self.assertEqual(frappe.db.get_value(ROUTINE, name, "trigger_type"), "webhook")


def _drop_request():
	if getattr(frappe.local, "request", None) is not None:
		del frappe.local.request


class TestWebCallSecurity(KindsCase):
	"""ITEM 4: what a web call can and cannot reach."""

	def arm(self, body: dict) -> None:
		"""The web call as a request on ``frappe.local``, built here so the test's own frame
		never holds the secret (its variables are part of the traceback checked below)."""
		hook = frappe.db.get_value(ROUTINE, self.hooked, "webhook_id")
		env = EnvironBuilder(
			path="/api/method/jarvis.agents.trigger_webhook.receive",
			query_string={"hook": hook},
			method="POST",
			data=json.dumps(body).encode(),
			headers={trigger_webhook.HEADER: self.kept_secret},
			content_type="application/json",
			environ_base={"REMOTE_ADDR": PEER},
		)
		frappe.local.request = Request(env.get_environ())
		frappe.local.response = frappe._dict()
		self.addCleanup(_drop_request)

	def test_an_error_log_with_variables_never_holds_the_secret(self):
		self.hooked, self.kept_secret = self.webhook_routine()
		self.arm({"email": "a@b.c"})
		with (
			patch.dict(frappe.conf, {"developer_mode": 1}),  # Frappe's log then keeps every frame's variables
			patch("jarvis.agents.trigger_webhook.pick", side_effect=RuntimeError("boom")),
		):
			try:
				trigger_webhook.receive()
			except RuntimeError:
				logged = frappe.get_traceback(with_context=True)
		self.assertIn("boom", logged)
		self.assertNotIn(self.kept_secret, logged)

	def test_the_call_reaches_the_steps_only_as_outside_data(self):
		self.hooked, self.kept_secret = self.webhook_routine()
		self.arm({"email": "a@b.c", "doctype": "User", "docname": "Administrator"})
		trigger_webhook.receive()
		run = self.runs(self.hooked)[0]
		context = json.loads(run.state_json)[S.CONTEXT]
		# A body's doctype and docname stay inside data: never the trusted record of the start.
		self.assertNotIn("doctype", context)
		self.assertNotIn("docname", context)
		self.assertEqual(run.run_user, OWNER)  # runs as the routine owner, never as Guest
