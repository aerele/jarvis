"""The routine step ``agent.task``: a saved routine hands ONE task to one of the owner's agents, the run
waits (``waiting_agent``) and goes on with the agent's answer as data.

Reuses the engine fixtures. Only the seams are patched: the chat turn start (``chat.api._enqueue_turn``)
and the read of the turn's reply (``agent_wait._reply_of``); the runner, ``agent_wait`` and the
doctype rows are real. A turn "ends" by calling ``agent_wait.turn_ended`` as ``chat.finalize`` does."""

from __future__ import annotations

import json
from datetime import timedelta
from unittest.mock import patch

import frappe
from frappe.utils import add_to_date, now_datetime

from jarvis.agents import (
	agent_wait,
	api_routines,
	computer,
	computer_routine,
	door,
	routine_store,
	runner,
	step_registry,
)
from jarvis.agents import steps as S
from jarvis.agents.steps import agent_task
from jarvis.exceptions import PermissionDeniedError
from jarvis.tests import test_agents_engine_b2 as b2
from jarvis.tests._user_agent_helpers import OTHER, OWNER, _as
from jarvis.tests.test_agents_runner import RUN, RUN_STEP

TASK = "Jarvis Routine Agent Task"
REAL_REPLY = agent_wait._reply_of
WORDS = "Find the three cheapest quotes for the items and say which supplier is cheapest."


class AgentTaskCase(b2.EngineCase):
	def setUp(self):
		super().setUp()
		self.worker = self.make_agent(agent_name="Buyer helper")
		self.forget_budget(self.worker.name)
		self.start_turn = self._start(patch("jarvis.chat.api._enqueue_turn", return_value={"run_id": "x"}))
		self.reply = self._start(
			patch("jarvis.agents.agent_wait._reply_of", return_value="Supplier A is cheapest.")
		)
		self.addCleanup(self._wipe_tasks)

	def _wipe_tasks(self):
		runs = frappe.get_all(RUN, filters={"run_user": OWNER}, pluck="name")
		if runs:
			frappe.db.delete(TASK, {"run": ["in", runs]})
		frappe.db.delete("Jarvis Conversation", {"user_agent": self.worker.agent_id})

	def step(self, **extra):
		params = {"agent": self.worker.name, "task": WORDS, **extra}
		return ("agent.task", params, "found")

	def notify(self):
		return ("notify.owner", {"body_from": "found.text"})

	def task_row(self, run):
		return frappe.db.get_value(TASK, {"run": run}, "*", as_dict=True)

	def park(self, *steps, **values) -> str:
		run = self.run_now(self.routine(*(steps or (self.step(), self.notify())), **values))
		self.assertEqual(self.run_row(run).status, "waiting_agent")
		return run

	def check(self, run):
		"""One minute of the cron: the check job of the run's task."""
		agent_wait.check_job(self.task_row(run).name)

	def end_turn(self, run, errored=False):
		agent_wait.turn_ended(self.task_row(run).conversation, "turn", errored)


class TestStartsAndResumes(AgentTaskCase):
	def test_run_waits_then_resumes_with_the_answer_once(self):
		# the break: a run that holds its worker, loses the answer, or runs the step after it twice
		run = self.park()
		row = self.task_row(run)
		self.assertEqual((row.status, row.agent, row.kind), ("started", self.worker.name, "task"))
		self.assertEqual(self.start_turn.call_count, 1)
		self.assertEqual(self.start_turn.call_args.kwargs["run_id"], row.turn_id)
		self.assertEqual([s.status for s in self.steps_of(run)], ["waiting"])
		self.end_turn(run)
		self.end_turn(run)  # a repeated finalize records nothing more
		self.assertEqual(self.run_row(run).status, "queued")
		self.assertEqual(self.enqueue.call_args.kwargs, {"run": run})
		runner.execute(run)
		row = self.run_row(run)
		self.assertEqual(row.status, "completed")
		self.assertEqual(json.loads(row.state_json)["found"], {"text": "Supplier A is cheapest."})
		self.assertEqual([s.status for s in self.steps_of(run)], ["ok", "ok"], "the waiting row is replaced")
		self.assertEqual(self.start_turn.call_count, 1, "the second pass did not start another turn")

	def test_the_task_chat_is_a_hidden_run_chat_of_the_owner(self):
		# the break: a task chat that opens as a normal chat in the owner's sidebar
		run = self.park()
		conv = frappe.db.get_value("Jarvis Conversation", self.task_row(run).conversation, "*", as_dict=True)
		self.assertEqual(
			(conv.owner, conv.agent_initiated, conv.user_agent), (OWNER, 1, self.worker.agent_id)
		)
		self.assertEqual(self.start_turn.call_args.kwargs["origin"], "macro")
		self.assertFalse(self.start_turn.call_args.kwargs["interactive"])
		frappe.get_doc(
			{
				"doctype": "Jarvis Chat Message",
				"conversation": conv.name,
				"seq": 1,
				"role": "user",
				"content": "task",
			}
		).insert(ignore_permissions=True)
		from jarvis.chat import api as chat_api

		with _as(OWNER):
			names = [r["name"] for r in chat_api.list_conversations(include_agent_threads=1)]
		self.assertNotIn(conv.name, names)

	def test_a_turn_that_errors_fails_the_step(self):
		run = self.park()
		self.end_turn(run, errored=True)
		row = self.run_row(run)
		self.assertEqual(row.status, "failed")
		self.assertIn("could not finish the task", row.error)

	def test_an_answer_that_arrives_while_parking_still_wakes_the_run(self):
		# the break: a turn that ends before the run's park is committed leaves the run waiting forever
		real = agent_wait.parked

		def early(ctx):
			agent_wait.turn_ended(self.task_row(ctx.run).conversation, "turn", False)
			real(ctx)

		with patch.object(agent_wait, "parked", side_effect=early):
			run = self.run_now(self.routine(self.step(), self.notify()))
		self.assertEqual(self.run_row(run).status, "queued")

	def test_an_answer_in_the_shape_asked_is_the_output(self):
		schema = {"type": "object", "required": ["cheapest"], "properties": {"cheapest": {"type": "string"}}}
		run = self.park(self.step(output_schema=schema), ("notify.owner", {"body_from": "found.cheapest"}))
		self.reply.return_value = '```json\n{"cheapest": "Supplier A"}\n```'
		self.end_turn(run)
		runner.execute(run)
		self.assertEqual(json.loads(self.run_row(run).state_json)["found"], {"cheapest": "Supplier A"})

	def test_an_answer_out_of_shape_fails_in_plain_words(self):
		schema = {"type": "object", "required": ["cheapest"], "properties": {"cheapest": {"type": "string"}}}
		run = self.park(self.step(output_schema=schema), ("notify.owner", {"body_from": "found.cheapest"}))
		self.end_turn(run)  # "Supplier A is cheapest." is no JSON object
		row = self.run_row(run)
		self.assertEqual(row.status, "failed")
		self.assertIn("Buyer helper did not answer in the shape", row.error)


class TestRefusals(AgentTaskCase):
	def test_another_persons_agent_is_refused_at_save_and_at_run(self):
		# the break: handing a task to an agent the routine owner does not own (door.admit alone lets
		# a person it is shared with through)
		theirs = self.make_agent(owner=OTHER, agent_name="Their agent")
		with self.assertRaises(frappe.ValidationError) as caught:
			self.routine(("agent.task", {"agent": theirs.name, "task": WORDS}, "found"), self.notify())
		self.assertIn("you have no agent with that name", str(caught.exception))
		# the same words for an agent that does not exist
		with self.assertRaises(frappe.ValidationError) as missing:
			self.routine(("agent.task", {"agent": "nope", "task": WORDS}, "found"), self.notify())
		self.assertEqual(str(caught.exception).split(": ", 1)[1], str(missing.exception).split(": ", 1)[1])
		# saved while it was the owner's, then handed over: the run refuses
		run = self.park()
		runner.stop(run, OWNER)
		routine = self.routine(self.step(), self.notify())
		frappe.db.set_value("Jarvis User Agent", self.worker.name, "owner", OTHER)
		run = self.run_now(routine)
		row = self.run_row(run)
		self.assertEqual(row.status, "failed")
		self.assertIn("you have no agent with that name", row.error)
		self.assertEqual(self.start_turn.call_count, 1, "only the first run's turn")

	def test_the_door_can_refuse_the_task_and_starts_no_turn(self):
		# the break: a task that runs although the plan gate or the day's budget refuses the agent
		routine = self.routine(self.step(), self.notify())
		real = door.admit

		def admit(agent, user, **kw):
			if agent == self.worker.name:
				frappe.throw(
					"You have used your runs of this agent for today. Try again tomorrow.",
					door.RunBudgetUsedError,
				)
			return real(agent, user, **kw)

		with patch.object(door, "admit", side_effect=admit):
			run = self.run_now(routine)
		row = self.run_row(run)
		self.assertEqual(row.status, "failed")
		self.assertIn("used your runs of this agent for today", row.error)
		self.assertFalse(self.start_turn.called)
		self.assertIsNone(self.task_row(run), "nothing was marked: a retry may try again")

	def test_a_draft_or_switched_off_agent_is_refused_at_save(self):
		for field, words in (("is_draft", "still a draft"), ("enabled", "switched off")):
			frappe.db.set_value("Jarvis User Agent", self.worker.name, {"is_draft": 0, "enabled": 1})
			frappe.db.set_value("Jarvis User Agent", self.worker.name, field, 1 if field == "is_draft" else 0)
			with self.assertRaises(frappe.ValidationError) as caught:
				self.routine(self.step(), self.notify())
			self.assertIn(words, str(caught.exception))

	def test_vague_agent_or_task_asks_a_question(self):
		with self.assertRaises(step_registry.VagueSteps) as caught:
			self.routine(("agent.task", {"agent": "", "task": "Do it"}, "found"), self.notify())
		self.assertEqual({a["missing"] for a in caught.exception.asks}, {"agent", "task"})


class TestTime(AgentTaskCase):
	def test_no_answer_in_time_fails_the_step_plainly_and_cancels_what_waits(self):
		# the break: a run that waits forever for an agent that never answers, or leaves a card live
		run = self.park()
		frappe.db.set_value(
			TASK, self.task_row(run).name, "deadline", add_to_date(now_datetime(), minutes=-1)
		)
		with patch("jarvis.chat.pending_actions.cancel_for_conversation") as cancelled:
			self.check(run)
		row = self.run_row(run)
		self.assertEqual(row.status, "failed")
		self.assertEqual(row.error, "Buyer helper did not answer in 10 minutes, so this step stopped.")
		self.assertEqual(self.task_row(run).status, "failed")
		self.assertEqual(cancelled.call_args.args[0], self.task_row(run).conversation)
		(waiting,) = [s for s in self.steps_of(run) if s.step_no == 1]
		self.assertEqual((waiting.status, waiting.error_code), ("error", "agent_failed"))

	def test_the_time_is_30_minutes_when_the_computer_is_allowed(self):
		frappe.db.set_value("Jarvis User Agent", self.worker.name, {"computer": 1, "computer_in_routines": 1})
		run = self.park(self.step(allow_computer=True), self.notify())
		gap = (self.task_row(run).deadline - now_datetime()).total_seconds()
		self.assertGreater(gap, 29 * 60)

	def test_a_late_answer_is_kept_and_wakes_nobody(self):
		run = self.park()
		runner.stop(run, OWNER)
		self.assertEqual(self.task_row(run).status, "cancelled")
		self.end_turn(run)
		self.assertEqual(self.run_row(run).status, "stopped")


class TestApprovalCards(AgentTaskCase):
	def setUp(self):
		super().setUp()
		frappe.db.set_value("Jarvis User Agent", self.worker.name, {"computer": 1, "computer_in_routines": 1})

	def card(self, run):
		return {
			"kind": computer.KIND_PAY,
			"agent": self.worker.name,
			"host": "shop.example",
			"conversation": self.task_row(run).conversation,
		}

	def test_a_pay_card_shows_waiting_for_your_approval_and_the_answer_resumes_the_run(self):
		# the break: a pay card parked in the task chat that the run does not show, or whose answer
		# never starts the clock of the rest of the turn
		run = self.park(self.step(allow_computer=True), self.notify())
		conv = self.task_row(run).conversation
		before = frappe.db.get_value(
			"Jarvis User Agent", self.worker.name, ["last_run_status", "last_run_conversation"]
		)
		with patch("jarvis.agents.computer_routine.frappe.enqueue"):
			computer_routine.card_parked("computer_act", self.card(run), conv)
		words = agent_wait.wait_words(run)
		self.assertEqual(words["note"], "Waiting for your approval: shop.example")
		row = self.task_row(run)
		self.assertEqual(row.wait_note, "pay")
		gap = (row.deadline - now_datetime()).total_seconds()
		self.assertTrue(29 * 60 < gap <= 30 * 60, "the card's own 30 minutes, not more")
		self.assertEqual(
			frappe.db.get_value(
				"Jarvis User Agent", self.worker.name, ["last_run_status", "last_run_conversation"]
			),
			before,
			"the agent's own scheduled-run status is never touched by a task",
		)
		# the turn that parked the card ends: no answer yet
		with patch.object(
			computer_routine, "waiting_card", return_value=frappe._dict(kind="pay", host="shop.example")
		):
			self.end_turn(run)
		self.assertEqual(self.task_row(run).status, "started")
		self.assertEqual(self.run_row(run).status, "waiting_agent")
		# the owner presses Pay: the card clears, the agent gets the rest of its time
		computer_routine.resumed(self.worker.name, conv)
		row = self.task_row(run)
		self.assertEqual(row.wait_note, "")
		self.assertLess((row.deadline - now_datetime()).total_seconds(), 31 * 60)
		self.assertEqual(agent_wait.wait_words(run)["note"], "Waiting for Buyer helper")
		self.end_turn(run)
		runner.execute(run)
		self.assertEqual(self.run_row(run).status, "completed")

	def test_a_pay_card_nobody_answers_stops_at_checkout(self):
		run = self.park(self.step(allow_computer=True), self.notify())
		agent_wait.note(self.task_row(run).conversation, "pay", "shop.example")
		frappe.db.set_value(
			TASK, self.task_row(run).name, "deadline", add_to_date(now_datetime(), minutes=-1)
		)
		with (
			patch("jarvis.chat.pending_actions.cancel_for_conversation"),
			patch.object(computer, "close_for_person_agent") as closed,
		):
			self.check(run)
		self.assertEqual(self.run_row(run).error, "Stopped at checkout, nothing was paid.")
		self.assertTrue(closed.called)

	def test_the_computer_is_refused_when_the_agent_switch_is_off(self):
		# the break: allow_computer saved on an agent that may not use the computer in routines
		frappe.db.set_value("Jarvis User Agent", self.worker.name, "computer_in_routines", 0)
		with self.assertRaises(frappe.ValidationError) as caught:
			self.routine(self.step(allow_computer=True), self.notify())
		self.assertIn("may not use the computer in routines", str(caught.exception))

	def test_a_task_without_allow_computer_gets_no_computer_in_its_chat(self):
		# the break: computer_in_routines on makes EVERY agent-initiated chat a computer chat, a task
		# that was not given the computer included
		run = self.park()
		conv = frappe.db.get_value(
			"Jarvis Conversation", self.task_row(run).conversation, computer.CONV_FIELDS, as_dict=True
		)
		row = frappe.db.get_value("Jarvis User Agent", self.worker.name, "*", as_dict=True)
		with self.assertRaises(computer.PermissionDeniedError) as caught:
			computer._check_conversation(conv, OWNER, row)
		self.assertIn("not given the computer", str(caught.exception))
		frappe.db.set_value(TASK, self.task_row(run).name, "allow_computer", 1)
		self.assertTrue(computer._check_conversation(conv, OWNER, row))


class TestNeverTwiceAndTrial(AgentTaskCase):
	def test_try_it_starts_no_turn_and_shows_the_task(self):
		# the break: a test run that really hands the task over (and counts a run of the day)
		routine = self.routine(self.step(), self.notify())
		with patch.object(door, "admit", wraps=door.admit) as admitted:
			run = self.run_now(routine, trigger="dry_run")
		row = self.run_row(run)
		self.assertEqual(row.status, "completed")
		self.assertFalse(self.start_turn.called)
		self.assertEqual([c.args[0] for c in admitted.call_args_list], [self.agent.name])
		self.assertIsNone(self.task_row(run))
		self.assertEqual(
			[s.step for s in self.steps_of(run)], ["agent.task"], "the test stops at the agent step"
		)
		self.assertIn(WORDS, runner.test_line(json.loads(row.state_json)))

	def test_a_retry_never_runs_the_same_task_again(self):
		# the break: Retry after a timeout hands the same task to the agent a second time
		run = self.park()
		frappe.db.set_value(
			TASK, self.task_row(run).name, "deadline", add_to_date(now_datetime(), minutes=-1)
		)
		with patch("jarvis.chat.pending_actions.cancel_for_conversation"):
			self.check(run)
		self.assertEqual(self.run_row(run).status, "failed")
		with _as(OWNER):
			again = runner.retry(run, OWNER)
		runner.execute(again)
		row = self.run_row(again)
		self.assertEqual(row.status, "failed")
		self.assertIn("did not answer", row.error)
		self.assertEqual(self.start_turn.call_count, 1)
		self.assertEqual(frappe.db.count(TASK, {"unique_key": self.task_row(run).unique_key}), 1)

	def test_a_retry_after_a_late_answer_uses_it_without_a_new_turn(self):
		run = self.park()
		name = self.task_row(run).name
		frappe.db.set_value(TASK, name, "deadline", add_to_date(now_datetime(), minutes=-1))
		with patch("jarvis.chat.pending_actions.cancel_for_conversation"):
			self.check(run)
		frappe.db.set_value(TASK, name, {"status": "answered", "result_json": S.dumps({"text": "late"})})
		with _as(OWNER):
			again = runner.retry(run, OWNER)
		runner.execute(again)
		self.assertEqual(self.run_row(again).status, "completed")
		self.assertEqual(self.start_turn.call_count, 1)

	def test_a_second_pass_over_a_started_task_starts_no_second_turn(self):
		# the break: the step running twice (a lost wake-up, a double job) starts two turns
		run = self.park()
		ctx = S.StepContext(
			run=run,
			routine="r",
			title="t",
			agent=self.agent.name,
			run_user=OWNER,
			step_no=1,
			label="l",
			state={},
			max_items=50,
			max_model_calls=5,
			model_calls=0,
		)
		key = self.task_row(run).unique_key
		with patch.object(agent_wait, "key_of", return_value=key), self.assertRaises(S.AgentParked):
			agent_wait.run_or_wait(
				ctx,
				kind="task",
				agent=agent_task.agent_row(self.worker.name),
				prompt="x",
				allow_computer=False,
			)
		self.assertEqual(self.start_turn.call_count, 1)

	def test_a_turn_that_never_started_leaves_no_mark_so_a_retry_may_try(self):
		self.start_turn.return_value = {"ok": False, "overloaded": True}
		run = self.run_now(self.routine(self.step(), self.notify()))
		self.assertEqual(self.run_row(run).status, "failed")
		self.assertIsNone(self.task_row(run))


class TestOutputIsValuesOnly(AgentTaskCase):
	def test_no_change_step_may_read_an_agents_answer(self):
		# the break: an agent's free text becoming the record, address or fields of a change
		rows = lambda *steps: [  # noqa: E731
			{
				"step_no": i + 1,
				"step": s[0],
				"params_json": json.dumps(s[1]),
				"out": s[2] if len(s) > 2 else "",
			}
			for i, s in enumerate(steps)
		]
		fields = {"doctype": "ToDo", "fields": ["description"]}
		with self.assertRaises(frappe.ValidationError) as caught:
			step_registry.check_steps(
				rows(self.step(), ("erp.create_draft", {**fields, "values_from": "found"})),
				agent=self.agent.name,
			)
		self.assertIn("what an agent answered", str(caught.exception))
		# through a think step with the names check: still the agent's text
		think = (
			"think.json",
			{
				"prompt": "Pull out the names.",
				"input_from": "found",
				"output_schema": {"type": "object", "properties": {"description": {"type": "string"}}},
				"validators": ["required_fields"],
			},
			"picked",
		)
		with self.assertRaises(frappe.ValidationError) as via:
			step_registry.check_steps(
				rows(self.step(), think, ("erp.create_draft", {**fields, "values_from": "picked"})),
				agent=self.agent.name,
			)
		self.assertIn("what an agent answered", str(via.exception))
		# a record name from it is never a target
		with self.assertRaises(step_registry.VagueSteps):
			step_registry.check_steps(
				rows(
					self.step(),
					(
						"erp.update",
						{
							"doctype": "ToDo",
							"name_from": "found.text",
							"values_from": "found",
							"fields": ["description"],
						},
					),
				),
				agent=self.agent.name,
			)

	def test_the_agent_step_comes_before_every_change(self):
		rows = [
			{
				"step_no": 1,
				"step": "erp.list",
				"params_json": json.dumps({"doctype": "ToDo", "fields": ["name", "description"]}),
				"out": "todos",
			},
			{
				"step_no": 2,
				"step": "erp.create_draft",
				"params_json": json.dumps(
					{"doctype": "ToDo", "values_from": "todos", "fields": ["description"]}
				),
			},
			{
				"step_no": 3,
				"step": "agent.task",
				"params_json": json.dumps({"agent": self.worker.name, "task": WORDS}),
				"out": "found",
			},
		]
		with self.assertRaises(frappe.ValidationError) as caught:
			step_registry.check_steps(rows, agent=self.agent.name)
		self.assertIn("Put every change at the end", str(caught.exception))

	def test_an_agents_answer_is_not_data_for_the_numbers_check(self):
		from jarvis.agents import run_checks

		state = {
			"__steps__": [{"step": "agent.task", "out": "found", "step_no": 1, "params_json": "{}"}],
			"found": {"text": "We sold 4,567 units"},
		}
		self.assertEqual(run_checks._data_numbers(state, "other"), set())


class TestWords(AgentTaskCase):
	def test_the_step_reads_in_plain_words(self):
		from jarvis.agents import step_words

		text = step_words.plain_steps(
			[
				{
					"step_no": 1,
					"step": "agent.task",
					"params_json": json.dumps(
						{"agent": self.worker.name, "task": WORDS, "allow_computer": True}
					),
					"out": "found",
				}
			]
		)[0]
		self.assertIn("Ask Buyer helper to do one task", text)
		self.assertIn("It may use its computer.", text)
		self.assertIn("values only", text)

	def test_a_routine_that_waits_is_in_progress_and_shows_its_wait(self):
		run = self.park()
		with self.assertRaises(frappe.ValidationError):
			runner.start(self.run_row(run).routine, trigger="manual", run_user=OWNER)
		dto = api_routines._run_dtos([frappe._dict(self.run_row(run), routine_title="t")])[0]
		self.assertEqual(dto["agent_wait"]["note"], "Waiting for Buyer helper")
		self.assertEqual(routine_store.run_in_progress([self.run_row(run).routine]), True)
		_ = timedelta


class TestCardKindsAndTaint(AgentTaskCase):
	def test_a_sign_in_card_at_turn_end_keeps_its_kind_and_stop_sentence(self):
		# the break: a sign-in wait stored as a plain change, so no keep-open and the wrong sentence
		frappe.db.set_value("Jarvis User Agent", self.worker.name, {"computer": 1, "computer_in_routines": 1})
		run = self.park(self.step(allow_computer=True), self.notify())
		card = frappe._dict(kind=computer.KIND_CONSENT, host="bank.example", creation=now_datetime())
		with patch.object(computer_routine, "waiting_card", return_value=card):
			self.end_turn(run)
		self.assertEqual(self.task_row(run).wait_note, "login")
		frappe.db.set_value(
			TASK, self.task_row(run).name, "deadline", add_to_date(now_datetime(), minutes=-1)
		)
		with (
			patch("jarvis.chat.pending_actions.cancel_for_conversation"),
			patch.object(computer, "close_for_person_agent"),
		):
			self.check(run)
		self.assertEqual(self.run_row(run).error, "Stopped at the sign-in, nothing was typed.")

	def test_the_chat_is_marked_and_the_computer_fails_closed_without_a_row(self):
		# the break: a task chat whose row was deleted getting the computer again
		frappe.db.set_value("Jarvis User Agent", self.worker.name, {"computer": 1, "computer_in_routines": 1})
		run = self.park(self.step(allow_computer=True), self.notify())
		conv = self.task_row(run).conversation
		self.assertEqual(frappe.db.get_value("Jarvis Conversation", conv, "routine_task"), 1)
		self.assertTrue(agent_wait.computer_allowed(conv))
		with _as(OWNER):
			runner.stop(run, OWNER)
		self.assertFalse(agent_wait.computer_allowed(conv), "a task that is over has no computer")
		self.assertEqual(frappe.db.get_value("Jarvis Conversation", conv, "status"), "Archived")
		frappe.db.delete(TASK, {"run": run})
		self.assertFalse(agent_wait.computer_allowed(conv), "marked chat, no row: closed")
		self.assertTrue(agent_wait.computer_allowed("some-other-chat"))

	def test_deleting_the_runs_closes_their_task_chats(self):
		run = self.park()
		conv = self.task_row(run).conversation
		routine_store.delete_runs(self.run_row(run).routine, OWNER)
		self.assertEqual(frappe.db.get_value("Jarvis Conversation", conv, "status"), "Archived")
		self.assertIsNone(self.task_row(run))

	def test_taint_follows_every_reference_not_only_input_from(self):
		# the break: an agent's text reaching a write through erp.get name_from, to_from or from_write
		def rows(*steps):
			return [
				{
					"step_no": i + 1,
					"step": x[0],
					"params_json": json.dumps(x[1]),
					"out": x[2] if len(x) > 2 else "",
				}
				for i, x in enumerate(steps)
			]

		get = ("erp.get", {"doctype": "ToDo", "name_from": "found.text", "fields": ["description"]}, "rec")
		update = (
			"erp.update",
			{"doctype": "ToDo", "name_from": "name", "values_from": "rec", "fields": ["description"]},
		)
		with self.assertRaises(frappe.ValidationError) as caught:
			step_registry.check_steps(rows(self.step(), get, update), agent=self.agent.name)
		self.assertIn("takes records, targets or values from what an agent answered", str(caught.exception))
		mail = (
			"erp.send_email",
			{
				"input_from": "rec",
				"to_from": "found.text",
				"subject_from": "description",
				"body_from": "description",
				"doctype": "ToDo",
				"name_from": "name",
			},
		)
		with self.assertRaises(frappe.ValidationError):
			step_registry.check_steps(rows(self.step(), get, mail), agent=self.agent.name)
		chained = (
			"erp.create_draft",
			{
				"doctype": "ToDo",
				"values_from": "todos",
				"fields": ["description"],
				"from_write": {"owner": "found.text"},
			},
		)
		lst = ("erp.list", {"doctype": "ToDo", "fields": ["name", "description"]}, "todos")
		with self.assertRaises(frappe.ValidationError):
			step_registry.check_steps(rows(lst, self.step(), chained), agent=self.agent.name)

	def test_an_agent_never_gets_text_from_outside_at_save_or_start(self):
		# the break: a web call, an app message or a record's text steering an agent with the computer
		steps = [
			{
				"step_no": 1,
				"step": "agent.task",
				"params_json": json.dumps(
					{"agent": self.worker.name, "task": WORDS, "input_from": "context.data"}
				),
				"out": "found",
			},
		]
		for start in ("webhook", "app_event"):
			self.assertIn("came from outside", step_registry.agent_outside_refusal(steps, start))
		with self.assertRaises(frappe.PermissionError):
			runner._check_agent_outside("webhook", steps)
		with self.assertRaises(frappe.ValidationError) as caught:
			self.routine(
				(
					"agent.task",
					{"agent": self.worker.name, "task": WORDS, "input_from": "context.data"},
					"found",
				),
				self.notify(),
				trigger_type="app_event",
			)
		self.assertTrue(caught.exception)

	def test_the_task_is_marked_and_committed_before_the_turn_starts(self):
		# the break: a crash between the start and the mark that lets a retry start the task twice
		seen = {}

		def spy(*a, **kw):
			seen["row"] = frappe.db.get_value(
				TASK, {"agent": self.worker.name}, ["status", "conversation"], as_dict=True
			)
			seen["commits"] = self.commit.call_count
			return {"run_id": "x"}

		self.start_turn.side_effect = spy
		self.park()
		self.assertEqual(seen["row"].status, "started")
		self.assertTrue(seen["row"].conversation)
		self.assertGreaterEqual(seen["commits"], 2, "the row, then the chat, were committed first")

	def test_the_real_reply_of_the_finished_turn_is_the_answer(self):
		# the break: the hook reading the wrong message, or none, from the turn the finalize settled
		self.reply.side_effect = REAL_REPLY
		run = self.park()
		conv = self.task_row(run).conversation
		seed = frappe.get_doc(
			{
				"doctype": "Jarvis Chat Message",
				"conversation": conv,
				"seq": 1,
				"role": "user",
				"content": "go",
			}
		).insert(ignore_permissions=True)
		answer = frappe.get_doc(
			{
				"doctype": "Jarvis Chat Message",
				"conversation": conv,
				"seq": 2,
				"role": "assistant",
				"content": "Supplier B wins.",
			}
		).insert(ignore_permissions=True)
		turn = f"t-{frappe.generate_hash(length=10)}"
		frappe.get_doc(
			{
				"doctype": "Jarvis Chat Turn",
				"run_id": turn,
				"conversation": conv,
				"relay_target_id": turn,
				"seed_message": seed.name,
				"assistant_message": answer.name,
				"state": "finalizing",
			}
		).insert(ignore_permissions=True)
		from jarvis.chat import finalize

		finalize._agent_task_ended(conv, turn, False)
		runner.execute(run)
		self.assertEqual(json.loads(self.run_row(run).state_json)["found"], {"text": "Supplier B wins."})


class TestClosingTheChat(AgentTaskCase):
	def test_a_stopped_run_ends_the_live_turn_and_drops_the_runtime_session(self):
		# the break: a row-only delete leaving the runtime session, its goal and its live turn alive
		run = self.park()
		row = self.task_row(run)
		with (
			patch("jarvis.agents.teamwork.drop_session", return_value=True) as drop,
			patch.object(agent_wait, "_end_turn") as end,
			_as(OWNER),
		):
			runner.stop(run, OWNER)
		drop.assert_called_once_with(row.conversation)
		self.assertEqual(end.call_args.args[0], row.conversation)
		self.assertEqual(end.call_args.args[2], row.turn_id, "the abort names the task's own turn")

	def test_a_session_that_could_not_be_dropped_is_retried_by_the_minute_check(self):
		# the break: a leftover runtime session of an ended task chat nothing ever retries
		run = self.park()
		conv = self.task_row(run).conversation
		key = frappe.db.get_value("Jarvis Conversation", conv, "session_key")
		if not frappe.db.exists("Jarvis Chat Session", {"session_key": key}):
			frappe.get_doc({"doctype": "Jarvis Chat Session", "session_key": key, "user": OWNER}).insert(
				ignore_permissions=True
			)
		with (
			patch("jarvis.agents.teamwork._delete_runtime_session", return_value=False),
			patch.object(agent_wait, "_end_turn"),
			_as(OWNER),
		):
			runner.stop(run, OWNER)
		self.assertTrue(
			frappe.db.exists("Jarvis Chat Session", {"session_key": key}), "the run was live: it stays"
		)
		with patch("jarvis.agents.teamwork._delete_runtime_session", return_value=True) as gone:
			agent_wait.drop_leftovers()
		gone.assert_called_once_with(key)
		self.assertFalse(frappe.db.exists("Jarvis Chat Session", {"session_key": key}))

	def test_an_agent_in_a_task_chat_cannot_ask_another_agent(self):
		# the break: a task agent fanning out through ask_agent past the one-task limit
		from jarvis.agents import teamwork
		from jarvis.tools import _agent_run_ctx

		run = self.park()
		key = frappe.db.get_value("Jarvis Conversation", self.task_row(run).conversation, "session_key")
		frappe.set_user(OWNER)
		_agent_run_ctx.set_session_key(key)
		self.addCleanup(_agent_run_ctx.clear_session_key)
		with patch(
			"jarvis.chat.user_agents.agent_context",
			return_value=frappe._dict(agent=self.worker.name, routine=None),
		):
			with self.assertRaises(PermissionDeniedError):
				teamwork.ask_agent(self.worker.name, "Hello?")
		frappe.set_user("Administrator")
