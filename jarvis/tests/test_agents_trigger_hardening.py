"""SLC-T1 / RLY-R14 leftovers (branch w63/trigger-hardening).

* R14: a think step's model call holds a model slot (``chat.admission``), waits a bounded time
  for one and ends the run as "stopped" (never "failed") when none comes free.
* The owner's Telegram gets the result line of a run a trigger started, through the same path
  a scheduled run uses (``runner._notify`` -> ``channels.send``).

Same set-up as ``test_agents_routine_engine``: the job's commit, the enqueue and the sleep are
patched, so nothing here commits or waits."""

from __future__ import annotations

import time
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis.agents import routine_store, runner
from jarvis.agents.steps import ModelBusy, StepError, think
from jarvis.chat import admission, plugin_routes
from jarvis.tests._user_agent_helpers import OWNER
from jarvis.tests.test_agents_routine_engine import EngineCase, _failing_step
from jarvis.tests.test_agents_runner import MAIL, OPPS, _mail, model_route

ROUTINE = "Jarvis Routine"
TAKE = "jarvis.chat.admission.take_routine_model_slot"
KINDS = ("schedule", "document_event", "state_reached", "webhook", "app_event")


def _clear_slots() -> None:
	frappe.cache.delete(frappe.cache.make_key(admission.ROUTINE_SLOTS_KEY))


class TestRoutineModelSlots(FrappeTestCase):
	"""The slot API in ``chat/admission.py``."""

	def setUp(self):
		super().setUp()
		_clear_slots()
		self.addCleanup(_clear_slots)
		# cap 4: two routine slots; no chat turn in flight
		for target, value in (
			("jarvis.chat.admission._max_inflight", 4),
			("jarvis.chat.admission._shard_inflight", 0),
		):
			p = patch(target, return_value=value)
			p.start()
			self.addCleanup(p.stop)

	def test_the_limit_is_half_the_cap_and_at_least_one(self):
		for cap, limit in ((1, 1), (2, 1), (4, 2), (5, 2), (8, 4)):
			with patch("jarvis.chat.admission._max_inflight", return_value=cap):
				self.assertEqual(admission.routine_slot_limit(), limit)

	def test_slots_are_given_out_up_to_the_limit(self):
		first = admission.take_routine_model_slot(0)
		second = admission.take_routine_model_slot(0)
		self.assertTrue(first and second and first != second)
		self.assertEqual(admission.routine_slots_held(), 2)
		with self.assertRaises(admission.RoutineSlotBusy):
			admission.take_routine_model_slot(0)
		# the refused try left nothing behind
		self.assertEqual(admission.routine_slots_held(), 2)

	def test_release_frees_a_slot(self):
		first = admission.take_routine_model_slot(0)
		admission.take_routine_model_slot(0)
		admission.release_routine_model_slot(first)
		self.assertEqual(admission.routine_slots_held(), 1)
		self.assertTrue(admission.take_routine_model_slot(0))

	def test_release_of_nothing_or_an_unknown_token_is_quiet(self):
		admission.release_routine_model_slot(None)
		admission.release_routine_model_slot("not-a-token")
		self.assertEqual(admission.routine_slots_held(), 0)

	def test_chat_turns_in_flight_leave_fewer_slots(self):
		# cap 4 with 3 chat turns running: one routine call fits, a second does not
		with patch("jarvis.chat.admission._shard_inflight", return_value=3):
			self.assertTrue(admission.take_routine_model_slot(0))
			with self.assertRaises(admission.RoutineSlotBusy):
				admission.take_routine_model_slot(0)

	def test_a_full_chat_cap_leaves_no_slot(self):
		with patch("jarvis.chat.admission._shard_inflight", return_value=4):
			with self.assertRaises(admission.RoutineSlotBusy):
				admission.take_routine_model_slot(0)

	def test_a_lease_that_ran_out_frees_its_slot(self):
		key = frappe.cache.make_key(admission.ROUTINE_SLOTS_KEY)
		past = time.time() - 5
		frappe.cache.zadd(key, {"dead-worker-1": past, "dead-worker-2": past})
		self.assertEqual(admission.routine_slots_held(), 0)
		self.assertTrue(admission.take_routine_model_slot(0))
		self.assertTrue(admission.take_routine_model_slot(0))

	def test_the_lease_is_longer_than_a_model_call(self):
		self.assertGreaterEqual(admission.ROUTINE_SLOT_LEASE_S, think.TIMEOUT_S + think._TIMEOUT_BUFFER_S)
		# 60 calls, each with the longest wait, stay far under the job timeout
		per_call = think.TIMEOUT_S + think._TIMEOUT_BUFFER_S + admission.ROUTINE_SLOT_WAIT_S
		self.assertLess(60 * per_call, runner.JOB_TIMEOUT_S)

	def test_it_waits_and_takes_a_slot_that_comes_free(self):
		held = [admission.take_routine_model_slot(0), admission.take_routine_model_slot(0)]
		calls = []

		def sleep(seconds):
			calls.append(("sleep", seconds))
			admission.release_routine_model_slot(held.pop())

		token = admission.take_routine_model_slot(
			30, between=lambda: calls.append(("between", None)), sleep=sleep
		)
		self.assertTrue(token)
		# the caller commits before each sleep, then waits the poll time
		self.assertEqual(calls, [("between", None), ("sleep", admission.ROUTINE_SLOT_POLL_S)])

	def test_the_wait_is_bounded(self):
		admission.take_routine_model_slot(0)
		admission.take_routine_model_slot(0)
		slept = []

		def sleep(seconds):
			slept.append(seconds)
			time.sleep(0.06)  # a real moment, so the short deadline passes

		with self.assertRaises(admission.RoutineSlotBusy):
			admission.take_routine_model_slot(0.05, sleep=sleep)
		self.assertEqual(slept, [admission.ROUTINE_SLOT_POLL_S])

	def test_a_count_that_cannot_be_read_never_fails_the_call(self):
		with (
			patch("jarvis.chat.admission._try_routine_slot", side_effect=RuntimeError("redis down")),
			patch("jarvis.chat.admission.frappe.log_error") as log,
		):
			self.assertIsNone(admission.take_routine_model_slot(0))
		log.assert_called_once()
		admission.release_routine_model_slot(None)


class TestThinkStepSlots(EngineCase):
	"""A think step takes a slot around each model call and ends the run when none is free."""

	def setUp(self):
		super().setUp()
		_clear_slots()
		self.addCleanup(_clear_slots)

	def think_routine(self, **values):
		params = {
			"prompt": "Write one short follow-up email per opportunity.",
			"input_from": "context.opps",
			"output_schema": MAIL,
			"validators": ["names_and_numbers_from_input"],
			"for_each": True,
		}
		return self.routine(("think.json", params, "mails"), **values)

	def test_the_call_holds_a_slot_and_gives_it_back(self):
		fake, _calls = model_route(_mail(OPPS[0]), _mail(OPPS[1]))
		seen = []

		def watching(path, body, timeout):
			if path != plugin_routes.LLM_TASK_MODELS_PATH:
				seen.append(admission.routine_slots_held())
			return fake(path, body, timeout)

		with patch("jarvis.triggers.llm_task_client._call_route", side_effect=watching):
			run = self.run_now(self.think_routine(), context={"opps": OPPS})
		self.assertEqual(self.run_row(run).status, "completed")
		self.assertTrue(seen)
		self.assertTrue(all(count == 1 for count in seen), seen)
		self.assertEqual(admission.routine_slots_held(), 0)

	def test_the_slot_is_given_back_when_the_model_call_fails(self):
		fake, _calls = model_route((500, b'{"ok": false, "error": {"message": "down"}}'))
		with patch("jarvis.triggers.llm_task_client._call_route", side_effect=fake):
			run = self.run_now(self.think_routine(), context={"opps": OPPS[:1]})
		self.assertEqual(self.run_row(run).status, "failed")
		self.assertEqual(admission.routine_slots_held(), 0)

	def test_no_free_slot_stops_the_run_with_a_plain_note(self):
		calls = []
		with (
			patch(TAKE, side_effect=admission.RoutineSlotBusy()),
			patch("jarvis.triggers.llm_task_client._call_route", side_effect=lambda *a: calls.append(a)),
		):
			run = self.run_now(self.think_routine(), context={"opps": OPPS})
		row = self.run_row(run)
		# one stop for the whole step, not one exception per item, and no model call was made
		self.assertEqual(row.status, "stopped")
		self.assertEqual(row.error, runner.MODEL_BUSY)
		self.assertEqual(row.model_calls, 0)
		self.assertEqual(calls, [])
		step = frappe.get_all(
			"Jarvis Routine Run Step", filters={"run": run}, fields=["error_code", "status"]
		)[-1]
		self.assertEqual((step.status, step.error_code), ("error", "model_busy"))

	def test_a_busy_stop_does_not_count_toward_switching_the_routine_off(self):
		name = self.think_routine()
		routine_store.set_enabled(name, True, owner=OWNER)
		with patch(TAKE, side_effect=admission.RoutineSlotBusy()):
			for _ in range(runner.MAX_FAILED_RUNS + 1):
				run = self.run_now(name, context={"opps": OPPS[:1]})
				self.assertEqual(self.run_row(run).status, "stopped")
		self.assertEqual(frappe.db.get_value(ROUTINE, name, "enabled"), 1)
		self.assertEqual(frappe.db.get_value(ROUTINE, name, "failed_runs"), 0)

	def test_the_owner_is_told_and_can_run_it_again(self):
		with patch(TAKE, side_effect=admission.RoutineSlotBusy()):
			run = self.run_now(self.think_routine(), context={"opps": OPPS[:1]})
		self.assertTrue(self.notes("%stopped%"))
		again = runner.retry(run, OWNER)
		self.assertNotEqual(again, run)

	def test_model_busy_is_not_a_step_error(self):
		# a for_each step swallows a StepError item by item; this must reach the runner
		self.assertFalse(issubclass(ModelBusy, StepError))


class TestTriggerRunsTellTelegram(EngineCase):
	"""A run a trigger started tells the owner's Telegram as a scheduled run does: one notice
	through ``runner._notify`` -> ``channels.send``, for every start kind."""

	def routine_for(self, *steps) -> str:
		name = self.routine(*steps)
		routine_store.set_enabled(name, True, owner=OWNER)
		return name

	def sent_by(self, kind: str, *steps) -> list:
		name = self.routine_for(*steps)
		with patch("jarvis.agents.channels.send", return_value=True) as send:
			run = self.run_now(name, trigger=kind)
		self.assertEqual(self.run_row(run).trigger, kind)
		return [send.call_args_list, self.run_row(run).status]

	def test_every_start_kind_sends_the_same_result_line_as_a_schedule(self):
		step = ("notify.owner", {"template": "Finished"})
		baseline, status = self.sent_by("schedule", step)
		self.assertEqual(status, "completed")
		self.assertEqual(len(baseline), 1)
		user, agent, text = baseline[0].args
		self.assertEqual((user, agent), (OWNER, self.agent.name))
		for kind in KINDS[1:]:
			# a fresh routine each time: one run at a time per routine
			self.marker = f"{self.marker}x"
			calls, status = self.sent_by(kind, step)
			self.assertEqual(status, "completed", kind)
			self.assertEqual(len(calls), 1, kind)
			self.assertEqual(calls[0].args[:2], (OWNER, self.agent.name), kind)
			self.assertEqual(calls[0].args[2], text, kind)

	def test_a_failed_trigger_run_tells_the_owner_too(self):
		for kind in ("document_event", "webhook", "app_event"):
			self.marker = f"{self.marker}y"
			calls, status = self.sent_by(kind, _failing_step())
			self.assertEqual(status, "failed", kind)
			subjects = [c.kwargs.get("subject") or "" for c in calls]
			self.assertTrue(any("failed" in s for s in subjects), (kind, subjects))

	def test_a_run_a_telegram_button_started_gets_one_message_not_two(self):
		# unchanged: the result goes to the button's chat (run_reply), so the notices skip Telegram
		name = self.routine_for(("notify.owner", {"template": "Done for {title}"}))
		telegram = {"account": "acc", "sender": "123"}
		with (
			patch("jarvis.agents.channels.send", return_value=True) as send,
			patch("jarvis.agents.run_reply._tell_telegram"),
		):
			run = runner.start(name, trigger="manual", run_user=OWNER, telegram=telegram)
			runner.execute(run)
		send.assert_not_called()
