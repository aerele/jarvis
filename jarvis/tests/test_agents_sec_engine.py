"""Security review 2026-12-07, routine engine and writes: the fixes SE1 to SE9.

SE1 the trial is capped (20 creates or updates) and the run commits right after it;
SE2 a start from outside never replaces a waiting card (kept, one notice per card);
SE3 never twice per item of an app read; SE4 C4 is linear; SE5 one trial Error Log row per run;
SE6 the money cap prices inside the preview sandbox; SE7 the never-twice key folds white space;
SE8 ``outside_fed`` fails closed on a producer it does not know;
SE9 the approval says how many changes landed.

Same set-up as ``test_agents_precheck``: the job's commit, the enqueue and the sleep are patched.
Pure checks (SE3 helpers, SE4, SE7, SE8) need no routine."""

from __future__ import annotations

import json
import time
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis.agents import outside_text, routine_ask, run_checks, runner, step_registry, triggers
from jarvis.agents import steps as S
from jarvis.agents.steps import plan, trial
from jarvis.tests._user_agent_helpers import OWNER, _as
from jarvis.tests.test_agents_runner import APPROVAL
from jarvis.tests.test_agents_runner import TestRoutineRunner as _Base


def _row(no, step, out="", **params) -> dict:
	return {"step_no": no, "step": step, "out": out, "params_json": json.dumps(params)}


class TestTrialCapAndCommit(_Base):
	"""SE1 and SE5."""

	real_trial_check = True

	def ctx_for(self, run: str, state: dict) -> S.StepContext:
		return S.StepContext(
			run=run,
			routine=self.run_row(run).routine,
			title="AF routine",
			agent=self.agent.name,
			run_user=OWNER,
			step_no=1,
			label="Check",
			state=state,
			max_items=50,
			max_model_calls=60,
			model_calls=0,
		)

	def planned(self, count: int):
		run = runner.start(self.routine(self.list_step()), trigger="manual", run_user=OWNER)
		steps = [
			_row(
				1,
				"erp.create_draft",
				doctype="ToDo",
				values_from="drafts",
				fields=["description", "priority"],
			)
		]
		rows = [{"description": f"{self.marker} draft {i}", "priority": "Low"} for i in range(count)]
		ctx = self.ctx_for(run, {S.STEPS_KEY: steps, "drafts": rows, S.COMMITTED_KEY: []})
		with _as(OWNER):
			entries = plan.build(ctx)
		self.assertEqual(len(entries), count)
		return ctx, entries

	def test_the_trial_tries_at_most_20_changes_and_the_rest_pass_untried(self):
		ctx, entries = self.planned(25)
		ok = {"ok": True, "data": {"name": "T-1"}}
		with patch("jarvis.agents.runner._trial_write", return_value=ok) as tried:
			kept = trial.check(ctx, entries)
		self.assertEqual(trial.TRIAL_MAX, 20)
		self.assertEqual(tried.call_count, 20)
		self.assertEqual(kept, entries)

	def test_a_failed_change_counts_as_one_of_the_20(self):
		ctx, entries = self.planned(25)
		bad = {"ok": False, "error": {"code": "InvalidArgumentError", "message": "Please enter Date"}}
		with patch("jarvis.agents.runner._trial_write", return_value=bad) as tried:
			kept = trial.check(ctx, entries)
		self.assertEqual(tried.call_count, 20)
		self.assertEqual(len(kept), 5)  # the five past the cap pass untried, the 20 tried are set aside

	def test_one_error_log_row_per_run(self):
		ctx, entries = self.planned(5)
		with (
			patch("jarvis.agents.runner._trial_write", side_effect=RuntimeError("hook crashed")),
			patch("frappe.log_error") as logged,
		):
			kept = trial.check(ctx, entries)
		self.assertEqual(kept, [])
		self.assertEqual(logged.call_count, 1)
		self.assertIn("4 more", logged.call_args.kwargs["message"])

	def test_the_run_commits_right_after_the_trial_and_before_the_card(self):
		order: list[str] = []
		real = trial.check

		def checking(ctx, entries):
			order.append("check")
			return real(ctx, entries)

		self.commit.side_effect = lambda: order.append("commit")
		with patch("jarvis.agents.steps.trial.check", side_effect=checking):
			run = self.run_now(
				self.routine(
					self.list_step(),
					(
						"erp.create_draft",
						{"doctype": "ToDo", "values_from": "todos", "fields": ["description"]},
					),
					ask_first=1,
				)
			)
		self.assertEqual(self.run_row(run).status, "waiting_approval")
		self.assertEqual(order[order.index("check") + 1], "commit")


class TestWaitingCardIsKept(_Base):
	"""SE2."""

	def waiting(self):
		run, request = self.park()
		routine = self.run_row(run).routine
		frappe.db.set_value("Jarvis Routine", routine, "enabled", 1)
		self.addCleanup(
			lambda: frappe.cache.delete(frappe.cache.make_key(routine_ask.HELD_KEY.format(run=run)))
		)
		return run, request, routine

	def test_a_web_call_start_raises_waiting_card_and_the_card_stays(self):
		run, request, routine = self.waiting()
		for kind in ("webhook", "app_event", "document_event", "state_reached"):
			with self.assertRaises(runner.WaitingCard) as raised:
				runner.start(routine, trigger=kind, run_user=OWNER, context={"dedupe_key": f"k-{kind}"})
			self.assertEqual(raised.exception.run, run)
		self.assertEqual(self.run_row(run).status, "waiting_approval")
		self.assertEqual(frappe.db.get_value(APPROVAL, request, "status"), "Pending")

	def test_a_manual_start_still_replaces_the_waiting_run(self):
		run, _request, routine = self.waiting()
		new = runner.start(routine, trigger="manual", run_user=OWNER)
		self.assertNotEqual(new, run)
		self.assertEqual(self.run_row(run).status, "stopped")

	def test_the_trigger_keeps_the_start_and_tells_the_owner_once_per_card(self):
		run, _request, routine = self.waiting()
		with patch("jarvis.agents.runner._notify") as notified:
			first = triggers._start(routine, "webhook", OWNER, {"dedupe_key": "a"}, pending_id="a")
			second = triggers._start(routine, "webhook", OWNER, {"dedupe_key": "b"}, pending_id="b")
		self.assertEqual((first, second), (triggers.HELD, triggers.HELD))
		self.assertEqual(frappe.db.count("Jarvis Routine Pending", {"routine": routine}), 2)
		self.assertEqual(notified.call_count, 1)
		self.assertIn("waiting", notified.call_args.args[3])
		self.assertEqual(self.run_row(run).status, "waiting_approval")

	def test_a_drain_with_the_card_still_open_starts_nothing(self):
		run, _request, routine = self.waiting()
		with patch("jarvis.agents.runner._notify"):
			triggers._start(routine, "webhook", OWNER, {"dedupe_key": "a"}, pending_id="a")
		outcome = triggers._start(routine, "webhook", OWNER, {"dedupe_key": "a"}, hold=False)
		self.assertEqual(outcome, triggers.BUSY)
		self.assertEqual(self.run_row(run).status, "waiting_approval")


class TestNeverTwicePerItem(FrappeTestCase):
	"""SE3 and SE7."""

	MAILS = [{"id": "m1", "body": "one"}, {"id": "m2", "body": "two"}, {"id": "m3", "body": "three"}]

	def state(self) -> dict:
		return {
			S.STEPS_KEY: [
				_row(1, "app.read", "mails", app="gmail"),
				_row(2, "erp.create_draft", "", doctype="ToDo", values_from="mails"),
			],
			"mails": self.MAILS,
		}

	def test_an_app_read_item_is_traced_like_a_fetched_record(self):
		state = self.state()
		ctx = SimpleNamespace(state=state, max_items=50, view=None, items=lambda ref: state.get(ref) or [])
		self.assertEqual(plan.sources(ctx, "mails"), [[["mails", 0]], [["mails", 1]], [["mails", 2]]])

	def test_an_item_is_held_back_only_when_all_its_app_items_were_handled(self):
		state = self.state()
		handled = {outside_text.item_key(self.MAILS[0]), outside_text.item_key(self.MAILS[1])}
		self.assertTrue(plan._handled_before(state, [["mails", 0]], handled))
		self.assertTrue(plan._handled_before(state, [["mails", 1]], handled))
		self.assertFalse(plan._handled_before(state, [["mails", 2]], handled))
		self.assertFalse(plan._handled_before(state, [["mails", 0], ["mails", 2]], handled))
		self.assertFalse(plan._handled_before(state, [], handled), "no lineage: never held back")
		self.assertFalse(plan._handled_before(state, [["mails", 9]], handled), "a bad index: not held back")

	def test_handled_items_are_the_keys_another_lineage_first_saw(self):
		state = {**self.state(), S.START_KEY: "schedule"}
		first, mine = outside_text.item_key(self.MAILS[0]), outside_text.item_key(self.MAILS[1])
		seen = {first: "RUN-OLD", mine: "RUN-NOW"}
		with patch.object(outside_text, "_seen", return_value=seen):
			self.assertEqual(outside_text.handled_items(state, "R", "RUN-NOW"), {first})

	def test_a_web_call_with_data_keeps_its_one_body_key(self):
		state = {**self.state(), S.START_KEY: "webhook", S.CONTEXT: {"data": {"a": 1}}}
		with patch.object(outside_text, "_seen", return_value={"x": "RUN-OLD"}):
			self.assertEqual(outside_text.handled_items(state, "R", "RUN-NOW"), set())
		self.assertEqual(len(outside_text.content_keys(state)), 1)

	def test_the_key_folds_white_space_and_trims(self):
		same = ["Please send 5 caps.", "  Please send  5 caps.\n", "Please\tsend 5 caps. "]
		keys = {outside_text._hash({"body": text}, 16) for text in same}
		self.assertEqual(len(keys), 1)
		self.assertNotEqual(keys.pop(), outside_text._hash({"body": "Please send 6 caps."}, 16))


class TestLinearNumberCheck(FrappeTestCase):
	"""SE4."""

	def test_found_matches_the_old_scan_at_the_half_paisa_edge(self):
		from decimal import Decimal as D

		found = {D("10.00"), D("20.5"), D("-3")}
		ordered = run_checks._ordered(found)
		for text, want in (
			("10.004", True),
			("10.005", False),
			("9.995", False),
			("9.996", True),
			("20.5", True),
			("-3.004", True),
			("7", False),
		):
			old = D(text) in found or any(
				abs(D(text) - n) < D("0.005") for n in found if abs(n - D(text)) < 1
			)
			self.assertEqual(run_checks._found(found, D(text), ordered), want, text)
			self.assertEqual(want, old, text)

	def test_many_numbers_on_both_sides_stay_fast(self):
		state = {
			S.STEPS_KEY: [_row(1, "think.json", "t", prompt="Summarise")],
			"data": list(range(20000)),
		}
		text = " ".join(str(100000 + i) for i in range(2000))
		started = time.monotonic()
		missing = run_checks.unfound_numbers(state, text, out="t")
		self.assertLess(time.monotonic() - started, 5)  # the scan took about 19 s
		self.assertEqual(len(missing), 2000)


class TestOutsideFedFailsClosed(FrappeTestCase):
	"""SE8."""

	def test_a_producer_the_walk_does_not_know_counts_as_outside_text(self):
		made = _row(1, "erp.create_draft", "made", doctype="ToDo", values_from="context.rows")
		think = _row(2, "think.json", "t", input_from="made")
		self.assertTrue(step_registry.outside_fed([made, think], "t"))
		self.assertTrue(
			step_registry.outside_fed(
				[made, _row(2, "erp.get", "rec", doctype="ToDo", name_from="made.name")], "rec"
			)
		)

	def test_the_known_producers_are_unchanged(self):
		fetch = _row(1, "erp.list", "todos", doctype="ToDo", fields=["name"])
		think = _row(2, "think.json", "t", input_from="todos")
		self.assertFalse(step_registry.outside_fed([fetch, think], "t"))
		from_mail = _row(2, "think.json", "t", input_from="mail")
		self.assertTrue(step_registry.outside_fed([_row(1, "app.read", "mail", app="gmail"), from_mail], "t"))


class TestMoneyCapPricesInTheSandbox(FrappeTestCase):
	"""SE6."""

	def test_the_amount_is_worked_out_inside_the_preview_sandbox(self):
		order: list[str] = []

		@contextmanager
		def sandbox():
			order.append("enter")
			yield
			order.append("exit")

		def priced(*_a):
			order.append("priced")

		with (
			patch.object(plan, "preview_sandbox", sandbox),
			patch.object(plan, "_priced_doc", side_effect=priced),
		):
			amount = plan.amount_of({"tool": "create_doc", "args": {"doctype": "Sales Order"}})
		self.assertEqual(amount, (None, None))
		self.assertEqual(order, ["enter", "priced", "exit"])


class TestApplyCountsTheLandedChanges(_Base):
	"""SE9."""

	def approved(self):
		run, request = self.park()
		self.approve(request)
		return run, request

	def state_of(self, planned: int, done: int) -> dict:
		items = [{"step": 2, "i": i} for i in range(planned)]
		return {
			S.GATE_KEY: {"1": {"items": items}},
			S.COMMITTED_KEY: [f"2:{i}" for i in range(done)],
		}

	def result(self, request):
		return frappe.db.get_value(APPROVAL, request, ["apply_status", "apply_reason"], as_dict=True)

	def test_applied_only_when_every_planned_change_landed(self):
		run, request = self.approved()
		routine_ask.record_apply(run, "completed", None, self.state_of(2, 2))
		self.assertEqual(self.result(request).apply_status, "Applied")
		self.assertFalse(self.result(request).apply_reason)

	def test_some_landed_reads_partly_applied_with_the_counts(self):
		run, request = self.approved()
		routine_ask.record_apply(run, "completed", None, self.state_of(5, 2))
		got = self.result(request)
		self.assertEqual((got.apply_status, got.apply_reason), ("Failed", "Partly applied (2 of 5)."))

	def test_none_landed_on_a_completed_run_is_not_applied(self):
		run, request = self.approved()
		routine_ask.record_apply(run, "completed", None, self.state_of(5, 0))
		got = self.result(request)
		self.assertEqual((got.apply_status, got.apply_reason), ("Failed", "Nothing was written (0 of 5)."))

	def test_a_failed_run_keeps_the_count_of_what_landed(self):
		run, request = self.approved()
		routine_ask.record_apply(run, "failed", "Please enter Delivery Date", self.state_of(5, 3))
		got = self.result(request)
		self.assertEqual(got.apply_status, "Failed")
		self.assertEqual(got.apply_reason, "3 of 5 changes were written. Please enter Delivery Date")

	def test_stopping_an_approved_run_records_the_apply(self):
		run, request = self.approved()
		runner.stop(run, OWNER, commit=False)
		got = self.result(request)
		self.assertEqual(got.apply_status, "Failed")
		self.assertRegex(got.apply_reason, r"^0 of \d+ changes were written\.")


del _Base
