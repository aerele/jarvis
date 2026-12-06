"""SLC-T3 webhook starts: the owner's address and secret, the guest receiver (same
refusal for every stranger, named fields only, replay guard, hourly cap, runs as the
owner) and the find-only rule (SQ14).

``runner.start`` is mocked; the web request is a werkzeug test request."""

from __future__ import annotations

import hashlib
import json
from unittest.mock import patch

import frappe
from werkzeug.test import EnvironBuilder
from werkzeug.wrappers import Request

from jarvis.agents import routine_store, trigger_webhook, triggers
from jarvis.tests._user_agent_helpers import OTHER, OWNER, _as
from jarvis.tests.test_agents_triggers_hardening import TriggerCase, busy

ROUTINE = "Jarvis Routine"
CONFIG = json.dumps({"fields": ["email", "amount", "note"]})


class TestWebhook(TriggerCase):
	def setUp(self):
		super().setUp()
		self.name = self.routine(enabled=False, trigger_type="webhook", trigger_config=CONFIG)
		with _as(OWNER):
			self.made = trigger_webhook.make_webhook_secret(self.name)["data"]
		routine_store.set_enabled(self.name, True, owner=OWNER)
		self.hook = frappe.db.get_value(ROUTINE, self.name, "webhook_id")
		self.addCleanup(self._forget_counters)

	def _forget_counters(self):
		hour = frappe.utils.now_datetime().strftime("%Y%m%d%H")
		frappe.cache.delete(
			frappe.cache.make_key(trigger_webhook.CALLS_KEY.format(routine=self.name, hour=hour))
		)
		digest = hashlib.sha256(b"unknown").hexdigest()[:32]
		frappe.cache.delete(frappe.cache.make_key(trigger_webhook.IP_KEY.format(digest=digest)))

	def call(self, body=None, *, hook=None, secret=None, headers=None, raw=None):
		data = raw if raw is not None else json.dumps(body if body is not None else {}).encode()
		sent = {trigger_webhook.HEADER: self.made["secret"] if secret is None else secret, **(headers or {})}
		env = EnvironBuilder(
			path="/api/method/jarvis.agents.trigger_webhook.receive",
			query_string={"hook": self.hook if hook is None else hook},
			method="POST",
			data=data,
			headers=sent,
			content_type="application/json",
		)
		frappe.local.request = Request(env.get_environ())
		frappe.local.response = frappe._dict()
		try:
			# Frappe passes the JSON body as the arguments: a body "hook" must not count.
			out = trigger_webhook.receive(hook="0" * 32)
		finally:
			del frappe.local.request
		return out, frappe.local.response.get("http_status_code")

	# the owner's address and secret

	def test_owner_gets_the_address_and_a_secret_shown_once(self):
		self.assertIn(f"trigger_webhook.receive?hook={self.hook}", self.made["url"])
		self.assertEqual(self.made["header"], "X-Jarvis-Secret")
		stored = frappe.db.get_value(ROUTINE, self.name, "webhook_secret_hash")
		self.assertNotEqual(stored, self.made["secret"])
		self.assertEqual(stored, hashlib.sha256(self.made["secret"].encode()).hexdigest())

	def test_a_new_secret_ends_the_old_one_and_keeps_the_address(self):
		old = self.made["secret"]
		with _as(OWNER):
			self.made = trigger_webhook.make_webhook_secret(self.name)["data"]
		self.assertEqual(frappe.db.get_value(ROUTINE, self.name, "webhook_id"), self.hook)
		self.assertEqual(self.call({"email": "a@b.c"}, secret=old), ({"ok": False}, 403))
		self.assertEqual(self.call({"email": "a@b.c"})[1], 202)

	def test_another_person_cannot_make_or_see_the_secret(self):
		with _as(OTHER), self.assertRaises(frappe.PermissionError):
			trigger_webhook.make_webhook_secret(self.name)

	def test_switch_on_needs_a_secret(self):
		name = self.routine(enabled=False, trigger_type="webhook", trigger_config=CONFIG)
		with self.assertRaises(frappe.ValidationError):
			routine_store.set_enabled(name, True, owner=OWNER)

	def test_a_person_cannot_set_the_secret_or_address(self):
		routine_store.save_routine(
			{"webhook_id": "a" * 20, "webhook_secret_hash": "b" * 64, "title": "t"},
			owner=OWNER,
			name=self.name,
		)
		self.assertEqual(frappe.db.get_value(ROUTINE, self.name, "webhook_id"), self.hook)

	def test_bad_settings_are_refused(self):
		for bad in ('{"fields": ["a b"]}', '{"other": 1}', '{"fields": "email"}', "[1]"):
			with self.assertRaises(frappe.ValidationError, msg=bad):
				self.routine(enabled=False, trigger_type="webhook", trigger_config=bad)

	# the receiver

	def test_good_call_starts_one_run_as_the_owner_with_named_fields_only(self):
		body = {"email": "a@b.c", "amount": 12.5, "note": "x" * 5000, "nested": {"a": 1}, "evil": "drop"}
		out, status = self.call(body)
		self.assertEqual((out, status), ({"ok": True}, 202))
		self.start.assert_called_once()
		args, kwargs = self.start.call_args
		self.assertEqual(args[0], self.name)
		self.assertEqual(kwargs["run_user"], OWNER)
		self.assertEqual(kwargs["trigger"], "document_event")
		context = kwargs["context"]
		self.assertEqual(context["start"], "webhook")
		self.assertEqual(set(context["data"]), {"email", "amount", "note"})
		self.assertEqual(len(context["data"]["note"]), trigger_webhook.MAX_VALUE_CHARS)
		self.assertNotIn(self.name, json.dumps(out))

	def test_every_stranger_gets_the_same_refusal(self):
		answers = [
			self.call({"email": "a"}, secret="wrong"),
			self.call({"email": "a"}, secret=""),
			self.call({"email": "a"}, hook="0" * 32),
			self.call({"email": "a"}, hook="../x"),
		]
		routine_store.set_enabled(self.name, False, owner=OWNER)
		answers.append(self.call({"email": "a"}))
		self.assertEqual(set(map(json.dumps, answers)), {json.dumps([{"ok": False}, 403])})
		self.start.assert_not_called()

	def test_a_replay_starts_nothing(self):
		self.start.side_effect = busy
		first = self.call({"email": "a@b.c"})
		second = self.call({"email": "a@b.c"})
		self.assertEqual(first, ({"ok": True}, 202))  # kept: the routine was busy
		self.assertEqual(second[0], {"ok": True, "duplicate": True})
		self.assertEqual(self.start.call_count, 1)

	def test_a_request_id_is_the_replay_key(self):
		self.start.side_effect = busy
		self.call({"email": "a"}, headers={"X-Request-Id": "evt-1"})
		out, _status = self.call({"email": "b"}, headers={"X-Request-Id": "evt-1"})
		self.assertTrue(out.get("duplicate"))

	def test_hourly_cap(self):
		with patch.object(trigger_webhook, "MAX_CALLS_PER_HOUR", 1):
			self.assertEqual(self.call({"email": "1"})[1], 202)
			self.assertEqual(self.call({"email": "2"}), ({"ok": False}, 429))
		self.assertEqual(self.start.call_count, 1)
		self.note.assert_called_once()  # once, never per call (daily throttle inside)

	def test_too_large_or_not_an_object(self):
		self.assertEqual(self.call(raw=b"{" + b" " * trigger_webhook.MAX_BODY_BYTES + b"}")[1], 413)
		self.assertEqual(self.call(raw=b"[1, 2]")[1], 400)
		self.assertEqual(self.call(raw=b"not json")[1], 400)
		self.start.assert_not_called()

	def test_off_switch(self):
		with patch.dict(frappe.conf, {triggers.OFF_SWITCH: 1}):
			self.assertEqual(self.call({"email": "a"}), ({"ok": False}, 403))
		self.start.assert_not_called()

	def test_a_refused_start_says_nothing_about_why(self):
		self.start.side_effect = frappe.PermissionError("Agents are paused.")
		out, status = self.call({"email": "a"})
		self.assertEqual((out, status), ({"ok": False}, 503))

	# SQ14: find only

	def test_change_and_email_steps_are_refused_for_a_webhook_routine(self):
		def steps(step, **params):
			return [
				{"step_no": 2, "step": step, "params_json": json.dumps({"doctype": "Customer", **params})}
			]

		refusal = trigger_webhook.steps_refusal
		self.assertIsNone(refusal(steps("erp.create_draft")))
		self.assertIsNone(refusal(steps("erp.upsert", when_found="use")))
		self.assertIsNone(refusal(steps("erp.upsert")))
		self.assertIsNone(refusal(steps("erp.list")))
		self.assertIsNone(refusal(steps("notify.owner")))
		for bad in (steps("erp.update"), steps("erp.send_email"), steps("erp.upsert", when_found="update")):
			self.assertIn("Step 2", refusal(bad))

	def test_find_only_is_checked_at_save_and_at_every_call(self):
		with patch("jarvis.agents.trigger_webhook.steps_refusal", return_value="Step 1 changes a record."):
			with self.assertRaises(frappe.ValidationError):
				routine_store.save_routine({"title": "again"}, owner=OWNER, name=self.name)
			self.assertEqual(self.call({"email": "a"}), ({"ok": False}, 409))
		self.start.assert_not_called()

	def test_a_draft_step_can_take_the_web_calls_fields(self):
		"""The payload is usable: ``erp.create_draft`` with ``values_from: context.data`` passes
		the real step checks (``step_registry.check_steps``) on a webhook routine."""
		agent = self.make_agent(tools_json='["get_list", "get_doc", "create_doc"]')
		step = {
			"step_no": 1,
			"step": "erp.create_draft",
			"params_json": json.dumps(
				{"doctype": "ToDo", "values_from": "context.data", "fields": ["description"]}
			),
		}
		name = routine_store.save_routine(
			{
				"agent": agent.name,
				"title": "w",
				"trigger_type": "webhook",
				"trigger_config": CONFIG,
				"steps": [step],
			},
			owner=OWNER,
		)
		self.assertTrue(name)
