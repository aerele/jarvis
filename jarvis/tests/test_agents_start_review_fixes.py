"""Security review of the routine start code (w12): the fixes, on the real start path.

Built on ``KindsCase``: the real receiver, ``triggers._start``, ``runner.start`` and the Run
rows; only the job's commit and enqueue and the entitlement lookup are patched, and the site
run cap is held off (``UserAgentCase``)."""

from __future__ import annotations

import json
from datetime import timedelta
from unittest.mock import patch

import frappe
from frappe.utils import now_datetime
from werkzeug.test import EnvironBuilder
from werkzeug.wrappers import Request

from jarvis.agents import (
	api_routines,
	routine_store,
	trigger_apps,
	trigger_pending,
	trigger_state,
	trigger_webhook,
	triggers,
)
from jarvis.tests._user_agent_helpers import OTHER, OWNER, _as
from jarvis.tests.test_agents_trigger_kinds import PEER, KindsCase

ROUTINE = "Jarvis Routine"
RUN = "Jarvis Routine Run"
PENDING = "Jarvis Routine Pending"
# Deep enough that ``json.loads`` and ``json.dumps`` raise RecursionError on Python 3.12 and 3.14.
DEEP = 100_000


def deep_dict() -> dict:
	value: dict = {}
	for _ in range(DEEP):
		value = {"a": value}
	return value


def deep_text() -> str:
	return '{"a":' * DEEP + "1" + "}" * DEEP


class TestNewSecretDropsWaitingCalls(KindsCase):
	"""Finding 1: a call the old secret let in never starts after the owner made a new one."""

	def busy_with_a_kept_call(self) -> tuple[str, str, str]:
		"""A web call routine with one queued run (its job not begun) and one kept call."""
		name, secret = self.webhook_routine()
		self.assertEqual(self.call(name, secret, {"email": "first@x.y"})[1], 202)
		self.assertEqual(self.call(name, secret, {"email": "second@x.y"})[1], 202)  # kept: busy
		runs = self.runs(name)
		self.assertEqual([r.status for r in runs], ["queued"])
		self.assertEqual(trigger_pending.count(name), 1)
		return name, secret, runs[0].name

	def test_a_new_secret_drops_the_kept_call_and_stops_the_queued_run(self):
		name, _old, queued = self.busy_with_a_kept_call()
		with _as(OWNER):
			api_routines.make_routine_secret(name)
		self.assertEqual(trigger_pending.count(name), 0)
		self.assertEqual(frappe.db.get_value(RUN, queued, "status"), "stopped")
		# The job of the stopped run starts nothing, and the drain has nothing to start.
		self.finish(queued)
		trigger_pending.drain()
		self.assertEqual([r.status for r in self.runs(name)], ["stopped"])

	def test_another_routines_kept_call_is_untouched(self):
		name, _old, _queued = self.busy_with_a_kept_call()
		other, _other_old, other_queued = self.busy_with_a_kept_call()
		with _as(OWNER):
			trigger_webhook.make_webhook_secret(name)
		self.assertEqual(trigger_pending.count(name), 0)
		self.assertEqual(trigger_pending.count(other), 1)
		self.assertEqual(frappe.db.get_value(RUN, other_queued, "status"), "queued")


class TestRotationRace(KindsCase):
	"""Finding 1, the race: a call checked against the old secret, with the new secret written
	before it starts, starts nothing, directly or kept. The rotation is made to land between the
	secret check and the start by running it inside the check."""

	def rotate_after_the_check(self, name):
		real = trigger_webhook._secret_matches

		def check(stored_hash):
			matched = real(stored_hash)
			trigger_webhook.rotate_secret(name, OWNER)  # the owner makes a new secret right now
			return matched

		return patch.object(trigger_webhook, "_secret_matches", side_effect=check)

	def test_a_call_checked_against_the_old_secret_does_not_start(self):
		name, old = self.webhook_routine()
		with self.rotate_after_the_check(name):
			self.assertEqual(self.call(name, old, {"email": "late@x.y"}), ({"ok": False}, 403))
		self.assertEqual(self.runs(name), [])

	def test_a_call_checked_against_the_old_secret_is_not_kept(self):
		name, old = self.webhook_routine()
		self.assertEqual(self.call(name, old, {"email": "first@x.y"})[1], 202)  # queued: busy now
		with self.rotate_after_the_check(name):
			self.assertEqual(self.call(name, old, {"email": "late@x.y"}), ({"ok": False}, 403))
		self.assertEqual(trigger_pending.count(name), 0)
		trigger_pending.drain()
		self.assertEqual([r.status for r in self.runs(name)], ["stopped"])

	def test_a_call_with_the_current_secret_starts(self):
		name, _old = self.webhook_routine()
		with _as(OWNER):
			new = trigger_webhook.make_webhook_secret(name)["data"]["secret"]
		self.assertEqual(self.call(name, new, {"email": "now@x.y"}), ({"ok": True}, 202))
		self.assertEqual([r.status for r in self.runs(name)], ["queued"])

	def test_a_routine_with_no_secret_refuses_every_call(self):
		name, secret = self.webhook_routine()
		frappe.db.set_value(ROUTINE, name, "webhook_secret_hash", None, update_modified=False)
		self.assertEqual(self.call(name, secret), ({"ok": False}, 403))
		self.assertEqual(self.call(name, ""), ({"ok": False}, 403))
		self.assertEqual(self.runs(name), [])


class TestReplayWindows(KindsCase):
	"""Finding 2: a replay is a replay only within its window: a day for the caller's own id,
	a few minutes for a call keyed on its body. Real Run rows, backdated by ``creation``."""

	def setUp(self):
		super().setUp()
		self.name, self.secret = self.webhook_routine()

	def send(self, body, headers=None, raw=None):
		hook = frappe.db.get_value(ROUTINE, self.name, "webhook_id")
		env = EnvironBuilder(
			path="/api/method/jarvis.agents.trigger_webhook.receive",
			query_string={"hook": hook},
			method="POST",
			data=raw if raw is not None else json.dumps(body).encode(),
			headers={trigger_webhook.HEADER: self.secret, **(headers or {})},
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

	def only_run(self) -> str:
		"""The one run so far, finished, so the routine is free for the next call."""
		runs = self.runs(self.name)
		self.assertEqual(len(runs), 1)
		self.assertEqual(self.finish(runs[0].name), "completed")
		return runs[0].name

	def age(self, run: str, **delta):
		frappe.db.set_value(RUN, run, "creation", now_datetime() - timedelta(**delta), update_modified=False)

	def test_the_same_id_inside_the_window_is_a_duplicate(self):
		self.assertEqual(self.send({"email": "a"}, {"X-Request-Id": "evt-1"})[1], 202)
		first = self.only_run()
		self.age(first, hours=trigger_webhook.ID_WINDOW_HOURS - 1)
		out, _status = self.send({"email": "b"}, {"X-Request-Id": "evt-1"})
		self.assertEqual(out, {"ok": True, "duplicate": True})
		self.assertEqual(len(self.runs(self.name)), 1)

	def test_the_same_id_after_the_window_starts_again(self):
		self.send({"email": "a"}, {"X-Request-Id": "evt-1"})
		first = self.only_run()
		key = frappe.db.get_value(RUN, first, "dedupe_key")
		self.age(first, hours=trigger_webhook.ID_WINDOW_HOURS + 1)
		self.assertEqual(self.send({"email": "a"}, {"X-Request-Id": "evt-1"}), ({"ok": True}, 202))
		runs = {r.name for r in self.runs(self.name)}
		self.assertEqual(len(runs), 2)
		(second,) = runs - {first}
		# The new run holds the call's key; the old run keeps it with its own name added.
		self.assertEqual(frappe.db.get_value(RUN, second, "dedupe_key"), key)
		self.assertEqual(frappe.db.get_value(RUN, first, "dedupe_key"), f"{key}:{first}")

	def test_an_identical_body_twice_within_minutes_starts_one_run(self):
		self.send({})
		first = self.only_run()
		self.age(first, minutes=trigger_webhook.BODY_WINDOW_MINUTES - 2)
		self.assertEqual(self.send({})[0], {"ok": True, "duplicate": True})
		self.assertEqual(len(self.runs(self.name)), 1)

	def test_an_identical_body_a_day_apart_starts_two_runs(self):
		self.send({})
		first = self.only_run()
		self.age(first, days=1)
		self.assertEqual(self.send({}), ({"ok": True}, 202))
		self.assertEqual(len(self.runs(self.name)), 2)

	def test_a_body_key_is_not_held_for_a_day(self):
		self.send({"email": "a"})
		first = self.only_run()
		self.age(first, minutes=trigger_webhook.BODY_WINDOW_MINUTES + 1)
		self.assertEqual(self.send({"email": "a"})[1], 202)
		self.assertEqual(len(self.runs(self.name)), 2)


class TestTooDeep(KindsCase):
	"""Finding 3: a value nested too deep gets the plain refusal, never an error page."""

	def setUp(self):
		super().setUp()
		self.name = self.routine(enabled=False)

	def refused(self, kind, settings) -> str:
		with _as(OWNER), self.assertRaises(frappe.ValidationError) as raised:
			api_routines.set_routine_start(self.name, kind, settings)
		return str(raised.exception)

	def test_start_settings_text_nested_too_deep(self):
		self.assertEqual(self.refused("webhook", deep_text()), "The start settings must be JSON.")

	def test_a_condition_nested_too_deep(self):
		said = self.refused("state_reached", {"doctype": "ToDo", "condition": deep_dict()})
		self.assertEqual(said, "The condition must be a JSON object of field filters.")

	def test_web_call_fields_nested_too_deep(self):
		self.assertEqual(
			self.refused("webhook", {"fields": [deep_dict()]}), "The start settings must be JSON."
		)

	def test_app_event_args_nested_too_deep(self):
		config = {"app": "gmail", "action": "search_threads", "items": "t", "id": "id", "args": deep_dict()}
		doc = frappe._dict(trigger_config=config, enabled=0)
		with self.assertRaises(frappe.ValidationError) as raised:
			trigger_apps.validate(doc)
		self.assertEqual(
			str(raised.exception), "The app event's arguments must be a JSON object of at most 2 KB."
		)

	def test_the_receiver_answers_400(self):
		"""After the secret check, a body the parser cannot take (Python 3.14 parses the 30,000
		levels a 64 KB body holds; a smaller stack does not) is a plain 400."""
		name, secret = self.webhook_routine()
		raw = b"[" * 30_000 + b"]" * 30_000
		real = json.loads

		def loads(value, *args, **kwargs):
			if value == raw:
				raise RecursionError("maximum recursion depth exceeded")
			return real(value, *args, **kwargs)

		hook = frappe.db.get_value(ROUTINE, name, "webhook_id")
		env = EnvironBuilder(
			path="/api/method/jarvis.agents.trigger_webhook.receive",
			query_string={"hook": hook},
			method="POST",
			data=raw,
			headers={trigger_webhook.HEADER: secret},
			content_type="text/plain",
			environ_base={"REMOTE_ADDR": PEER},
		)
		frappe.local.request = Request(env.get_environ())
		frappe.local.response = frappe._dict()
		try:
			with patch.object(trigger_webhook.json, "loads", side_effect=loads):
				out = trigger_webhook.receive()
		finally:
			del frappe.local.request
		self.assertEqual((out, frappe.local.response.get("http_status_code")), ({"ok": False}, 400))
		self.assertEqual(self.runs(name), [])


def _create_step(doctype: str) -> dict:
	params = {"doctype": doctype, "values_from": "context.data", "fields": ["description"]}
	return {"step_no": 1, "step": "erp.create_draft", "params_json": json.dumps(params)}


class TestStateOwnWriteLoop(KindsCase):
	"""Finding 4: a state routine that makes new records of the type it watches is refused when
	it is switched on, as a record event routine is (``triggers.own_write_loop``)."""

	def test_a_step_that_makes_its_own_record_type_is_found(self):
		self.assertEqual(triggers.own_create_step("ToDo", [_create_step("ToDo")]), 1)
		upsert = {"step_no": 2, "step": "erp.upsert", "params_json": json.dumps({"doctype": "ToDo"})}
		self.assertEqual(triggers.own_create_step("ToDo", [upsert]), 2)
		self.assertIsNone(triggers.own_create_step("Note", [_create_step("ToDo")]))
		update = {"step_no": 1, "step": "erp.update", "params_json": json.dumps({"doctype": "ToDo"})}
		self.assertIsNone(triggers.own_create_step("ToDo", [update]))

	def test_switch_on_is_refused_with_the_sentence(self):
		agent = self.make_agent(tools_json='["get_list", "get_doc", "create_doc"]')
		name = self.routine(
			enabled=False,
			agent=agent.name,
			trigger_type="state_reached",
			event_doctype="ToDo",
			event_condition=json.dumps({"status": "Open"}),
			steps=[_create_step("ToDo")],
		)
		with self.assertRaises(frappe.ValidationError) as raised:
			routine_store.set_enabled(name, True, owner=OWNER)
		self.assertEqual(str(raised.exception), trigger_state.SELF_STATE.format(1, "ToDo"))
		self.assertFalse(frappe.db.get_value(ROUTINE, name, "enabled"))


class TestAppEventOwnerCap(KindsCase):
	"""Finding 5: one person may keep at most ``MAX_ENABLED_PER_OWNER`` app event routines on,
	beside the site's ``MAX_ENABLED_PER_SITE``."""

	def test_a_fourth_of_one_person_is_refused_and_others_do_not_count(self):
		mine = [self.app_routine() for _ in range(trigger_apps.MAX_ENABLED_PER_OWNER)]
		with self.assertRaises(frappe.ValidationError) as raised:
			self.app_routine()
		self.assertEqual(
			str(raised.exception),
			"You can have 3 routines on that check apps for new events. Switch one off first.",
		)
		for name in mine:  # now another person's: they no longer count for OWNER
			frappe.db.set_value(ROUTINE, name, "routine_owner", OTHER, update_modified=False)
		self.assertTrue(frappe.db.get_value(ROUTINE, self.app_routine(), "enabled"))


class TestAppSettingLengths(KindsCase):
	"""Finding 8: every text setting of an app event, and each field name, is 140 characters at most."""

	BASE = {"app": "gmail", "action": "search_threads", "items": "threads", "id": "id"}

	def said(self, config) -> str | None:
		try:
			trigger_apps.validate(frappe._dict(trigger_config=config, enabled=0))
		except frappe.ValidationError as e:
			return str(e)
		return None

	def test_each_text_setting_is_capped(self):
		long = "x" * (trigger_apps.MAX_SETTING_CHARS + 1)
		for key in ("app", "action", "items", "id", "since_arg", "time"):
			with self.subTest(key=key):
				self.assertEqual(
					self.said({**self.BASE, key: long}),
					f"The start setting {key} can be at most 140 characters.",
				)
				self.assertIsNone(self.said({**self.BASE, key: long[:-1]}))
		self.assertEqual(
			self.said({**self.BASE, "fields": ["subject", long]}),
			"Each field name can be at most 140 characters.",
		)
		self.assertIsNone(self.said({**self.BASE, "fields": ["subject", long[:-1]]}))
