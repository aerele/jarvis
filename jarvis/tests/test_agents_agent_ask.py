"""The routine step ``agent.ask``: a saved routine asks ONE of the owner's agents a QUESTION (a teamwork
ask, read only) and the run waits (``waiting_agent``), then goes on with the answer as data.

Only the seams are patched: the chat turn start (``chat.api._enqueue_turn``) and the runtime session
delete. The runner, ``agent_wait``, ``teamwork`` and the rows are real. A turn "ends" the way
``chat.finalize`` ends it: ``_ask_settled`` (the answer is recorded), THEN ``_agent_task_ended``."""

from __future__ import annotations

import json
from unittest.mock import patch

import frappe
from frappe.utils import add_to_date, now_datetime

from jarvis.agents import agent_wait, door, runner, step_registry, teamwork
from jarvis.agents import steps as S
from jarvis.chat import finalize
from jarvis.tests import test_agents_agent_task as base
from jarvis.tests._user_agent_helpers import OTHER, OWNER, _as

ASK = "Jarvis Agent Ask"
CONV = "Jarvis Conversation"
MSG = "Jarvis Chat Message"
TASK = base.TASK
QUESTION = "How much finished stock and planned output is there for these items?"


class AskCase(base.AgentTaskCase):
	def setUp(self):
		frappe.db.rollback()  # the opener commits: start from a fresh snapshot, as the teamwork tests do
		super().setUp()
		self.deleted = []
		self._start(
			patch.object(
				teamwork, "_delete_runtime_session", side_effect=lambda k: self.deleted.append(k) or True
			)
		)
		self.addCleanup(self._wipe_asks)
		# the routine's own agent may ask any agent of its owner, unless a test narrows it
		frappe.db.set_value(
			"Jarvis User Agent", self.agent.name, "teammates_mode", teamwork.user_agents.TEAMMATES_ANY
		)

	def _wipe_asks(self):
		frappe.db.delete(ASK, {"asked_agent": self.worker.name})

	def step(self, **extra):
		return ("agent.ask", {"agent": self.worker.name, "question": QUESTION, **extra}, "found")

	def ask_row(self, run=None):
		return frappe.db.get_value(ASK, {"asked_agent": self.worker.name}, "*", as_dict=True)

	def session_row(self, conv):
		key = frappe.db.get_value(CONV, conv, "session_key")
		if not frappe.db.exists("Jarvis Chat Session", {"session_key": key}):
			frappe.get_doc({"doctype": "Jarvis Chat Session", "session_key": key, "user": OWNER}).insert(
				ignore_permissions=True
			)
		return key

	def answer(self, run, text="320 in stock, 250 planned.", *, errored=False):
		"""The answering turn ends as finalize ends it: the ask records the answer, then the task hook."""
		conv = self.task_row(run).conversation
		if not errored:
			frappe.get_doc(
				{"doctype": MSG, "conversation": conv, "seq": 1, "role": "assistant", "content": text}
			).insert(ignore_permissions=True)
		finalize._ask_settled(conv, errored, None)
		finalize._agent_task_ended(conv, "turn", errored)

	def end_turn(self, run, errored=False):
		self.answer(run, errored=errored)


class TestAsksAndResumes(AskCase):
	def test_run_waits_then_resumes_with_the_answer_once(self):
		# the break: a run that holds its worker, loses the answer, asks twice or never marks the asker
		run = self.park()
		row = self.task_row(run)
		self.assertEqual((row.status, row.kind, row.agent), ("started", "ask", self.worker.name))
		ask = self.ask_row()
		self.assertEqual(
			(ask.person, ask.asker_routine, ask.asker_agent, ask.status), (OWNER, run, None, "Asking")
		)
		self.assertEqual(ask.question, QUESTION)
		self.assertEqual(frappe.db.get_value(CONV, row.conversation, "answering_ask"), ask.name)
		kw = self.start_turn.call_args.kwargs
		self.assertEqual(
			(kw["answering"], kw["run_id"]), (True, row.turn_id), "the gate of an answering chat"
		)
		self.assertEqual([s.status for s in self.steps_of(run)], ["waiting"])
		self.answer(run)
		self.answer(run)  # a repeated finalize records nothing more
		self.assertEqual(self.run_row(run).status, "queued")
		runner.execute(run)
		row = self.run_row(run)
		self.assertEqual(row.status, "completed")
		self.assertEqual(json.loads(row.state_json)["found"], {"text": "320 in stock, 250 planned."})
		self.assertEqual(self.start_turn.call_count, 1)
		self.assertEqual(frappe.db.count(ASK, {"asked_agent": self.worker.name}), 1)

	def test_the_answer_is_read_from_the_ask_after_it_is_recorded(self):
		# the break: reading the turn's reply (or acting) before teamwork recorded the answer
		run = self.park()
		conv = self.task_row(run).conversation
		agent_wait.turn_ended(conv, "turn", False)  # the wrong order: nothing recorded yet
		self.assertEqual(self.run_row(run).status, "waiting_agent")
		self.answer(run)
		self.assertEqual(self.run_row(run).status, "queued")

	def test_an_answer_in_the_shape_asked_is_the_output_and_a_wrong_one_fails_plainly(self):
		schema = {"type": "object", "required": ["stock"], "properties": {"stock": {"type": "number"}}}
		run = self.park(self.step(output_schema=schema), ("notify.owner", {"body_from": "found.stock"}))
		self.answer(run, '{"stock": 320}')
		runner.execute(run)
		self.assertEqual(json.loads(self.run_row(run).state_json)["found"], {"stock": 320})
		bad = self.park(self.step(output_schema=schema), ("notify.owner", {"body_from": "found.stock"}))
		self.answer(bad, "About 320.")
		row = self.run_row(bad)
		self.assertEqual(row.status, "failed")
		self.assertIn("Buyer helper did not answer in the shape", row.error)

	def test_an_ask_that_fails_fails_the_step(self):
		# the break: a failed answering turn leaving the run waiting until the deadline
		run = self.park()
		self.answer(run, errored=True)
		row = self.run_row(run)
		self.assertEqual(row.status, "failed")
		self.assertIn("could not answer", row.error)

	def test_the_run_view_says_who_it_waits_for_and_links_no_chat(self):
		# the break: a link to a chat nobody should open
		run = self.park()
		words = agent_wait.wait_words(run)
		self.assertEqual((words["note"], words["chat"]), ("Waiting for Buyer helper to answer", ""))


class TestRefusals(AskCase):
	def test_only_an_askable_agent_of_the_owner_at_save_and_at_run(self):
		# the break: asking another person's agent, one that takes no questions, or one that can act
		theirs = self.make_agent(owner=OTHER, agent_name="Their agent")
		with self.assertRaises(frappe.ValidationError) as caught:
			self.routine(("agent.ask", {"agent": theirs.name, "question": QUESTION}, "found"), self.notify())
		self.assertIn("you have no agent with that name", str(caught.exception))
		with self.assertRaises(frappe.ValidationError) as missing:
			self.routine(("agent.ask", {"agent": "nope", "question": QUESTION}, "found"), self.notify())
		self.assertEqual(str(caught.exception).split(": ", 1)[1], str(missing.exception).split(": ", 1)[1])
		for values, words in (
			({"can_be_asked": 0}, "does not take questions"),
			({"allow_browser": 1}, "can do more than read"),
			({"allow_shell": 1}, "can do more than read"),
			({"is_draft": 1}, "still a draft"),
			({"enabled": 0}, "switched off"),
		):
			frappe.db.set_value(
				"Jarvis User Agent",
				self.worker.name,
				{"can_be_asked": 1, "allow_browser": 0, "allow_shell": 0, "is_draft": 0, "enabled": 1},
			)
			frappe.db.set_value("Jarvis User Agent", self.worker.name, values)
			with self.assertRaises(frappe.ValidationError, msg=str(values)) as refused:
				self.routine(self.step(), self.notify())
			self.assertIn(words, str(refused.exception))
		# saved while askable, then switched: the run refuses and asks nobody
		frappe.db.set_value(
			"Jarvis User Agent",
			self.worker.name,
			{"allow_browser": 0, "allow_shell": 0, "is_draft": 0, "enabled": 1},
		)
		routine = self.routine(self.step(), self.notify())
		frappe.db.set_value("Jarvis User Agent", self.worker.name, "can_be_asked", 0)
		run = self.run_now(routine)
		row = self.run_row(run)
		self.assertEqual(row.status, "failed")
		self.assertIn("does not take questions", row.error)
		self.assertFalse(self.start_turn.called)
		self.assertIsNone(self.ask_row())
		frappe.db.set_value("Jarvis User Agent", self.worker.name, {"can_be_asked": 1, "owner": OTHER})
		run = self.run_now(routine)
		self.assertIn("you have no agent with that name", self.run_row(run).error)
		self.assertIsNone(self.ask_row())

	def test_the_door_can_refuse_the_ask_and_nothing_is_made(self):
		# the break: a question that runs although the plan gate or the day's budget refuses the agent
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
		self.assertIn("used your runs of this agent for today", self.run_row(run).error)
		self.assertFalse(self.start_turn.called)
		self.assertIsNone(self.ask_row())
		self.assertIsNone(self.task_row(run))

	def test_a_vague_ask_asks_a_question(self):
		with self.assertRaises(step_registry.VagueSteps) as caught:
			self.routine(("agent.ask", {"agent": "", "question": "Hm"}, "found"), self.notify())
		self.assertEqual({a["missing"] for a in caught.exception.asks}, {"agent", "question"})

	def test_a_start_that_never_happened_leaves_no_mark_no_ask_no_chat(self):
		# the break: a full site leaving a started Ask row and a chat that a retry cannot use
		self.start_turn.return_value = {"ok": False, "overloaded": True}
		run = self.run_now(self.routine(self.step(), self.notify()))
		self.assertEqual(self.run_row(run).status, "failed")
		self.assertIsNone(self.task_row(run))
		self.assertIsNone(self.ask_row())


class TestTimeAndNeverTwice(AskCase):
	def test_the_time_is_the_teamwork_time_and_a_timeout_fails_plainly_and_closes_the_ask(self):
		# the break: waiting longer than teamwork's sweep allows, or a late answer reviving a failed step
		run = self.park()
		row = self.task_row(run)
		gap = (row.deadline - now_datetime()).total_seconds()
		self.assertTrue(teamwork.EXPIRE_MINUTES * 60 - 60 < gap <= teamwork.EXPIRE_MINUTES * 60)
		conv = row.conversation
		self.session_row(conv)
		frappe.db.set_value(TASK, row.name, "deadline", add_to_date(now_datetime(), minutes=-1))
		with patch("jarvis.chat.pending_actions.cancel_for_conversation"):
			self.check(run)
		done = self.run_row(run)
		self.assertEqual(done.status, "failed")
		self.assertEqual(
			done.error,
			f"Buyer helper did not answer in {teamwork.EXPIRE_MINUTES} minutes, so this step stopped.",
		)
		self.assertEqual(self.ask_row().status, "Failed")
		self.assertEqual(frappe.db.get_value(CONV, conv, "status"), "Archived")
		self.answer(run)  # a late answer is recorded nowhere
		self.assertEqual(self.ask_row().status, "Failed")
		self.assertEqual(self.run_row(run).status, "failed")

	def test_try_it_asks_nobody(self):
		# the break: a test run that really asks (and counts a run of the day, opens a chat)
		routine = self.routine(self.step(), self.notify())
		with patch.object(door, "admit", wraps=door.admit) as admitted:
			run = self.run_now(routine, trigger="dry_run")
		row = self.run_row(run)
		self.assertEqual(row.status, "completed")
		self.assertFalse(self.start_turn.called)
		self.assertEqual([c.args[0] for c in admitted.call_args_list], [self.agent.name])
		self.assertIsNone(self.task_row(run))
		self.assertIsNone(self.ask_row())
		self.assertFalse(frappe.db.exists(CONV, {"user_agent": self.worker.agent_id}))
		self.assertEqual([s.step for s in self.steps_of(run)], ["agent.ask"])
		self.assertIn(QUESTION, runner.test_line(json.loads(row.state_json)))

	def test_a_retry_never_asks_again(self):
		# the break: Retry after a timeout puts the same question to the agent a second time
		run = self.park()
		frappe.db.set_value(
			TASK, self.task_row(run).name, "deadline", add_to_date(now_datetime(), minutes=-1)
		)
		with patch("jarvis.chat.pending_actions.cancel_for_conversation"):
			self.check(run)
		with _as(OWNER):
			again = runner.retry(run, OWNER)
		runner.execute(again)
		row = self.run_row(again)
		self.assertEqual(row.status, "failed")
		self.assertIn("did not answer", row.error)
		self.assertEqual(self.start_turn.call_count, 1)
		self.assertEqual(frappe.db.count(ASK, {"asked_agent": self.worker.name}), 1)

	def test_a_second_pass_over_a_waiting_ask_asks_nobody_and_keeps_the_ask_time(self):
		# the break: a double job starting a second turn, or a retry stretching the time past the sweep
		run = self.park()
		name = self.ask_row().name
		frappe.db.set_value(ASK, name, "creation", add_to_date(now_datetime(), minutes=-10))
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
				kind="ask",
				agent=frappe.db.get_value("Jarvis User Agent", self.worker.name, "*", as_dict=True),
				prompt="x",
				allow_computer=False,
				question="q",
			)
		self.assertEqual(self.start_turn.call_count, 1)
		left = (self.task_row(run).deadline - now_datetime()).total_seconds()
		self.assertLess(left, (teamwork.EXPIRE_MINUTES - 9) * 60, "no more than the ask's own time is left")


class TestValuesOnlyAndOutside(AskCase):
	def rows(self, *steps):
		return [
			{
				"step_no": i + 1,
				"step": s[0],
				"params_json": json.dumps(s[1]),
				"out": s[2] if len(s) > 2 else "",
			}
			for i, s in enumerate(steps)
		]

	def test_no_change_step_may_read_an_answer_even_through_a_think_step(self):
		# the break: an agent's free text becoming the record, address or fields of a change
		fields = {"doctype": "ToDo", "fields": ["description"]}
		with self.assertRaises(frappe.ValidationError) as caught:
			step_registry.check_steps(
				self.rows(self.step(), ("erp.create_draft", {**fields, "values_from": "found"})),
				agent=self.agent.name,
			)
		self.assertIn("what an agent answered", str(caught.exception))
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
				self.rows(self.step(), think, ("erp.create_draft", {**fields, "values_from": "picked"})),
				agent=self.agent.name,
			)
		self.assertIn("what an agent answered", str(via.exception))
		# notify.owner and think.json may read it
		step_registry.check_steps(
			self.rows(self.step(), ("notify.owner", {"body_from": "found.text"})), agent=self.agent.name
		)

	def test_an_answer_is_not_data_for_the_numbers_check(self):
		from jarvis.agents import run_checks

		state = {
			"__steps__": [{"step": "agent.ask", "out": "found", "step_no": 1, "params_json": "{}"}],
			"found": {"text": "We sold 4,567 units"},
		}
		self.assertEqual(run_checks._data_numbers(state, "other"), set())

	def test_an_ask_never_gets_text_from_outside_at_save_or_start(self):
		# the break: a web call or app message steering an agent through the question's data
		steps = [
			{
				"step_no": 1,
				"step": "agent.ask",
				"params_json": json.dumps(
					{"agent": self.worker.name, "question": QUESTION, "input_from": "context.data"}
				),
				"out": "found",
			}
		]
		for start in ("webhook", "app_event"):
			self.assertIn("came from outside", step_registry.agent_outside_refusal(steps, start))
		with self.assertRaises(frappe.PermissionError):
			runner._check_agent_outside("webhook", steps)
		with self.assertRaises(frappe.ValidationError):
			self.routine(
				(
					"agent.ask",
					{"agent": self.worker.name, "question": QUESTION, "input_from": "context.data"},
					"found",
				),
				self.notify(),
				trigger_type="app_event",
			)

	def test_the_step_reads_in_plain_words(self):
		from jarvis.agents import step_words

		text = step_words.plain_steps(
			[
				{
					"step_no": 1,
					"step": "agent.ask",
					"params_json": json.dumps({"agent": self.worker.name, "question": QUESTION}),
					"out": "found",
				}
			]
		)[0]
		self.assertIn("Ask Buyer helper a question", text)
		self.assertIn("only reads", text)


class TestClosingTheChat(AskCase):
	def test_an_answered_ask_closes_its_chat_and_drops_the_session_but_keeps_the_marker(self):
		# the break: an answering chat left open, with its runtime session and any goal, after the answer
		run = self.park()
		conv = self.task_row(run).conversation
		key = self.session_row(conv)
		self.answer(run)
		self.assertEqual(frappe.db.get_value(CONV, conv, "status"), "Archived")
		self.assertEqual(self.deleted, [key])
		self.assertTrue(frappe.db.get_value(CONV, conv, "answering_ask"), "the read only gate stays")

	def test_a_stopped_run_closes_the_ask_and_the_chat(self):
		# the break: a stopped run whose agent goes on answering, and whose answer is recorded
		run = self.park()
		conv = self.task_row(run).conversation
		with patch.object(agent_wait, "_end_turn"), _as(OWNER):
			runner.stop(run, OWNER)
		self.assertEqual(self.ask_row().status, "Failed")
		self.assertEqual(frappe.db.get_value(CONV, conv, "status"), "Archived")
		self.answer(run)
		self.assertEqual(self.ask_row().status, "Failed")
		self.assertEqual(self.run_row(run).status, "stopped")

	def test_a_stopped_asks_leftover_session_is_dropped_by_the_minute_tick(self):
		# the break: a stopped ask whose session row waits for the 5-minute sweep because the stop
		# found the run still active and nothing in the minute tick looks at answering chats
		run = self.park()
		conv = self.task_row(run).conversation
		key = self.session_row(conv)
		with (
			patch.object(agent_wait, "_end_turn"),
			patch.object(teamwork, "_delete_runtime_session", return_value=False),
			_as(OWNER),
		):
			runner.stop(run, OWNER)
		self.assertTrue(
			frappe.db.exists("Jarvis Chat Session", {"session_key": key}), "the run was live: it stays"
		)
		agent_wait.drop_leftovers()
		self.assertEqual(self.deleted, [key])
		self.assertFalse(frappe.db.exists("Jarvis Chat Session", {"session_key": key}))

	def test_the_session_is_kept_while_the_answering_turn_finalizes_and_dropped_when_it_is_done(self):
		# the break: finalize's usage effect reads the session the answer already deleted ("session
		# row never went fresh"), loses the turn's usage and leaves the turn finalizing for retries
		run = self.park()
		conv = self.task_row(run).conversation
		key = self.session_row(conv)
		turn = frappe.generate_hash(length=12)
		seed = frappe.get_doc(
			{"doctype": MSG, "conversation": conv, "seq": 5, "role": "user", "content": "go"}
		).insert(ignore_permissions=True)
		frappe.get_doc(
			{
				"doctype": "Jarvis Chat Turn",
				"run_id": turn,
				"conversation": conv,
				"relay_target_id": turn,
				"seed_message": seed.name,
				"state": "finalizing",
			}
		).insert(ignore_permissions=True)
		self.answer(run)
		agent_wait.drop_leftovers()  # the minute tick must not beat usage to it either
		self.assertEqual(self.deleted, [])
		self.assertTrue(frappe.db.exists("Jarvis Chat Session", {"session_key": key}))
		frappe.db.set_value("Jarvis Chat Turn", turn, "state", "done")
		finalize._ask_session_drop(conv)
		self.assertEqual(self.deleted, [key])
		self.assertFalse(frappe.db.exists("Jarvis Chat Session", {"session_key": key}))


class TestTeammatesRule(AskCase):
	def narrow(self, mode, listed=()):
		frappe.db.set_value(
			"Jarvis User Agent",
			self.agent.name,
			{"teammates_mode": mode, "teammates_json": json.dumps(list(listed))},
		)

	def test_a_routine_of_an_agent_asks_only_that_agents_teammates_at_save_and_at_run(self):
		# the break: a routine as a way round the Teammates setting (A may ask only B, its routine asks C)
		from jarvis.chat import user_agents

		other = self.make_agent(agent_name="Other mate")
		self.forget_budget(other.name)
		self.narrow(user_agents.TEAMMATES_ONLY, [other.name])
		with self.assertRaises(frappe.ValidationError) as caught:
			self.routine(self.step(), self.notify())  # the worker is not on the list
		self.assertIn("is not one of the agents", str(caught.exception))
		ok = self.routine(("agent.ask", {"agent": other.name, "question": QUESTION}, "found"), self.notify())
		# the list changes after the save: the run refuses and asks nobody
		self.narrow(user_agents.TEAMMATES_ONLY, [])
		run = self.run_now(ok)
		self.assertEqual(self.run_row(run).status, "failed")
		self.assertIn("is not one of the agents", self.run_row(run).error)
		self.assertFalse(self.start_turn.called)
		self.assertEqual(frappe.db.count(ASK, {"asked_agent": other.name}), 0)
		frappe.db.delete(ASK, {"asked_agent": other.name})

	def test_none_refuses_and_an_agent_never_asks_itself_but_owner_level_rules_stay(self):
		from jarvis.chat import user_agents

		self.narrow(user_agents.TEAMMATES_NONE)
		with self.assertRaises(frappe.ValidationError):
			self.routine(self.step(), self.notify())
		self.narrow(user_agents.TEAMMATES_ANY)
		with self.assertRaises(frappe.ValidationError) as itself:
			self.routine(
				("agent.ask", {"agent": self.agent.name, "question": QUESTION}, "found"), self.notify()
			)
		self.assertIn("is not one of the agents", str(itself.exception))
		# with no routine agent the owner rule alone decides
		from jarvis.agents.steps import agent_ask

		self.assertIsNone(agent_ask.refusal({"agent": self.worker.name}, OWNER))
		self.assertIn("no agent with that name", agent_ask.refusal({"agent": self.worker.name}, OTHER))


class TestSweepAndReader(AskCase):
	def test_the_real_sweep_closes_a_routine_ask_and_the_run_fails_on_the_next_tick(self):
		# the break: a sweep that raises on an ask with no asker agent or chat (stopping it for everyone),
		# or a run that stays in waiting_agent after the sweep closed its ask
		run = self.park()
		task = self.task_row(run)
		conv = task.conversation
		frappe.db.set_value(
			ASK,
			self.ask_row().name,
			"creation",
			add_to_date(now_datetime(), minutes=-(teamwork.EXPIRE_MINUTES + 1)),
		)
		with patch("frappe.log_error") as logged:
			teamwork.sweep()
		self.assertFalse([c for c in logged.call_args_list if "sweep" in str(c)], "the sweep did not raise")
		self.assertEqual(self.ask_row().status, "Failed")
		self.assertEqual(frappe.db.get_value(CONV, conv, "status"), "Archived")
		self.assertEqual(self.run_row(run).status, "waiting_agent")
		self.assertGreater(self.task_row(run).deadline, now_datetime(), "our own clock is not out yet")
		with patch("jarvis.chat.pending_actions.cancel_for_conversation"):
			self.check(run)  # the minute tick
		self.assertEqual(self.run_row(run).status, "failed")
		self.assertIn("could not answer", self.run_row(run).error)

	def test_the_person_is_the_owner_for_every_start_and_only_the_owner_reads_it(self):
		# the break: an ask recorded for the wrong person, or readable by another person
		routine = self.routine(self.step(), self.notify())
		for trigger in ("manual", "schedule", "webhook", "app_event"):
			frappe.db.delete(ASK, {"asked_agent": self.worker.name})
			frappe.db.delete(TASK, {"agent": self.worker.name})
			made = self.routine(self.step(), self.notify())
			frappe.db.set_value("Jarvis Routine", made, "enabled", 1)
			run = self.run_now(made, trigger=trigger)
			self.assertEqual(self.run_row(run).status, "waiting_agent", trigger)
			self.assertEqual(self.ask_row().person, OWNER, trigger)
			runner.stop(run, OWNER)
		# a retry is the owner's only
		frappe.db.delete(ASK, {"asked_agent": self.worker.name})
		frappe.db.delete(TASK, {"agent": self.worker.name})
		run = self.park()
		runner.stop(run, OWNER)
		with _as(OTHER), self.assertRaises((frappe.PermissionError, frappe.ValidationError)):
			runner.retry(run, OTHER)
		with self.assertRaises((frappe.PermissionError, frappe.ValidationError)):
			runner.start(routine, trigger="manual", run_user=OTHER)
		ask = frappe.get_doc(ASK, self.ask_row().name)
		self.assertTrue(teamwork.has_ask_permission(ask, "read", OWNER))
		self.assertFalse(teamwork.has_ask_permission(ask, "read", OTHER))
		self.assertFalse(teamwork.has_ask_permission(ask, "write", OWNER))
		self.assertIn(f"person = {frappe.db.escape(OTHER)}", teamwork.ask_query_conditions(OTHER))
		with _as(OTHER):
			self.assertEqual(
				frappe.get_list(ASK, filters={"asked_agent": self.worker.name}, pluck="name"), []
			)


class TestStopMarksTheTurn(AskCase):
	def turn_of(self, run, state):
		"""A live Chat Turn row on the task's chat, under the task's own turn id."""
		task = self.task_row(run)
		seed = frappe.get_doc(
			{"doctype": MSG, "conversation": task.conversation, "seq": 1, "role": "user", "content": "q"}
		).insert(ignore_permissions=True)
		frappe.get_doc(
			{
				"doctype": "Jarvis Chat Turn",
				"run_id": task.turn_id,
				"conversation": task.conversation,
				"relay_target_id": task.turn_id,
				"seed_message": seed.name,
				"state": state,
			}
		).insert(ignore_permissions=True)
		return task.turn_id

	def test_a_stop_marks_the_turn_even_when_the_gateway_cannot_be_reached(self):
		# the break: a stopped run whose turn stays streaming (cancel_requested=0) because the one abort failed
		from jarvis.chat.agent_client import AgentUnreachableError

		for state in ("dispatching", "streaming"):
			run = self.park()
			turn = self.turn_of(run, state)
			session = self.session_row(self.task_row(run).conversation)
			with (
				patch(
					"jarvis.chat.agent_session_pool.checkout",
					side_effect=AgentUnreachableError("agent WS closed"),
				),
				patch("jarvis.chat.pump.pump_lifecycle_configured", return_value=True),
				_as(OWNER),
			):
				runner.stop(run, OWNER)
			self.assertTrue(session)
			self.assertEqual(frappe.db.get_value("Jarvis Chat Turn", turn, "cancel_requested"), 1, state)
			self.assertEqual(self.run_row(run).status, "stopped")
			frappe.db.delete("Jarvis Chat Turn", {"run_id": turn})
			frappe.db.delete(TASK, {"agent": self.worker.name})
			frappe.db.delete(ASK, {"asked_agent": self.worker.name})

	def test_a_stop_cancels_a_turn_that_is_still_queued(self):
		run = self.park()
		turn = self.turn_of(run, "queued")
		with patch("jarvis.chat.agent_session_pool.checkout") as pool, _as(OWNER):
			runner.stop(run, OWNER)
		self.assertEqual(frappe.db.get_value("Jarvis Chat Turn", turn, "state"), "cancelled")
		self.assertFalse(pool.called, "nothing with the agent to abort")
