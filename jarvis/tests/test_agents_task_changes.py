"""The changes an agent makes in a routine's agent step: kept side by side, answered on ONE card with a
tick per change, run by the approver, and closed with the run. Real rows and the real executor; only
the agent's turn, its reply and the outgoing Telegram call are patched."""

from __future__ import annotations

import json
from unittest.mock import patch

import frappe

from jarvis.agents import api_routines, routine_ask, routine_card, runner, task_changes
from jarvis.agents import steps as S
from jarvis.chat import approvals_api, pending_actions
from jarvis.chat.pending_actions import ConfirmationPendingError
from jarvis.tests._user_agent_helpers import OTHER, OWNER, _as
from jarvis.tests.test_agents_abilities import CHANGE, AbilityCase
from jarvis.tests.test_agents_agent_task import AgentTaskCase

PA = "Jarvis Pending Action"
APPROVAL = "Jarvis Approval Request"


class TaskChangesCase(AgentTaskCase):
	def setUp(self):
		super().setUp()
		self.settle = self._start(patch("jarvis.agents.task_changes.frappe.enqueue"))
		self.addCleanup(lambda: frappe.db.delete(PA, {"owner_user": OWNER}))

	def change(self, run, text, tool="create_doc", args=None):
		"""One change the agent asks for while it works, parked as the gate parks it."""
		args = args or {"doctype": "ToDo", "values": {"description": f"{self.marker} {text}"}}
		return pending_actions.park(
			kind="chat",
			owner_user=OWNER,
			exec_user=OWNER,
			tool=tool,
			args=args,
			card={"title": text},
			summary=text,
			conversation=self.task_row(run).conversation,
		)

	def asked(self, *texts):
		"""A run whose agent left these changes and ended its turn: ``(run, request, cards)``."""
		run = self.park()
		cards = [self.change(run, t) for t in texts]
		self.end_turn(run)
		runner.execute(run)
		return run, self.run_row(run).approval_request, cards

	def made(self, text):
		return frappe.db.count("ToDo", {"description": f"{self.marker} {text}"})

	def status(self, card):
		return frappe.db.get_value(PA, card, "status")

	def answer(self, request, approve=1, **more):
		with _as(OWNER):
			return approvals_api.decide(request, "Approve" if approve else "Reject", approve, **more)

	def finish(self, run):
		runner.resume(run, OWNER)
		return self.run_row(run)


class TestOneCard(TaskChangesCase):
	def test_all_changes_of_the_turn_wait_on_one_card_and_the_run_waits(self):
		# the break: a run that ends "completed" while its changes still wait in a hidden chat
		run, request, cards = self.asked("one", "two", "three")
		row = self.run_row(run)
		self.assertEqual(row.status, "waiting_approval")
		self.assertEqual([self.made(t) for t in ("one", "two", "three")], [0, 0, 0])
		with _as(OWNER):
			card = routine_card.of_request(request)
		self.assertEqual((card["total"], card["open"]), (3, 1))
		self.assertEqual([c["change"] for c in card["changes"]], ["Create ToDo"] * 3)
		self.assertIn(f"{self.marker} two", [f["value"] for f in card["changes"][1]["fields"]])
		note = frappe.db.get_value(
			"Notification Log", {"for_user": OWNER, "link": f"/jarvis/approvals/{request}"}, "subject"
		)
		self.assertEqual(note, "3 changes need your approval")

	def test_approve_makes_every_change_and_the_run_goes_on_without_a_new_turn(self):
		run, request, cards = self.asked("one", "two")
		self.answer(request)
		with patch("jarvis.chat.actions_api.enqueue_continuation") as follow_up:
			row = self.finish(run)
			for card in cards:
				pending_actions.settle(card)
		follow_up.assert_not_called()
		self.assertEqual(row.status, "completed")
		self.assertEqual((self.made("one"), self.made("two")), (1, 1))
		self.assertEqual({self.status(c) for c in cards}, {"Executed"})
		self.assertEqual(self.start_turn.call_count, 1, "the agent's task is over: no follow-up turn")
		self.assertEqual(frappe.db.get_value(APPROVAL, request, "apply_status"), "Applied")
		self.assertEqual([s.status for s in self.steps_of(run)], ["ok", "ok"])

	def test_an_unticked_change_is_left_out_and_not_counted_as_failed(self):
		run, request, cards = self.asked("one", "two", "three")
		self.answer(request, leave_out="[1]")
		self.finish(run)
		self.assertEqual([self.made(t) for t in ("one", "two", "three")], [1, 0, 1])
		self.assertEqual(self.status(cards[1]), "Discarded")
		approval = frappe.db.get_value(APPROVAL, request, ["apply_status", "decision"], as_dict=True)
		self.assertEqual((approval.apply_status, approval.decision), ("Applied", "Approved 2 of 3"))
		with _as(OWNER):
			card = routine_card.of_request(request)
		self.assertEqual([c["state"] for c in card["changes"]], ["made", "left_out", "made"])

	def test_one_change_that_fails_leaves_the_others_and_says_so(self):
		run = self.park()
		todo = frappe.get_doc({"doctype": "ToDo", "description": f"{self.marker} old"}).insert()
		good = self.change(run, "good")
		bad = self.change(
			run, "bad", "update_doc", {"doctype": "ToDo", "name": todo.name, "changes": {"priority": "High"}}
		)
		self.end_turn(run)
		runner.execute(run)
		request = self.run_row(run).approval_request
		todo.reload()
		todo.description = f"{self.marker} moved on"
		todo.save()  # the record changed after the card was made
		self.answer(request)
		self.finish(run)
		self.assertEqual((self.status(good), self.status(bad)), ("Executed", "Failed"))
		with _as(OWNER):
			card = routine_card.of_request(request)
		self.assertEqual((card["done"], card["approved"]), (1, 2))
		self.assertTrue(card["changes"][1]["reason"])
		self.assertEqual(frappe.db.get_value(APPROVAL, request, "apply_status"), "Failed")


class TestAppChange(TaskChangesCase):
	def setUp(self):
		super().setUp()
		self._drop_app()
		self.addCleanup(self._drop_app)
		AbilityCase.connector_with_flags(self, "afapps")
		self.worker = self.make_agent(
			agent_name="App worker",
			tools_json="[]",
			ability_level=CHANGE,
			enabled=1,
			apps=[{"app_key": "afapps"}],
		)
		self.forget_budget(self.worker.name)

	def _drop_app(self):
		for name in frappe.get_all("Jarvis Connector", filters={"key": "afapps"}, pluck="name"):
			frappe.delete_doc("Jarvis Connector", name, force=True, ignore_permissions=True)
		frappe.db.commit()  # the approved change commits, so the app row outlives the class rollback

	def test_an_app_change_runs_once_with_the_sealed_call_and_shows_its_why(self):
		run = self.park()
		inner = {"owner": "aerele", "repo": "jarvis", "body": "Copy of #12"}
		args = {"connector": "afapps", "action": "create_issue", "args": inner, "why": "It is a copy of #12."}
		card = self.change(run, "Create issue", "call_connector", args)
		self.end_turn(run)
		runner.execute(run)
		request = self.run_row(run).approval_request
		with _as(OWNER):
			shown = routine_card.of_request(request)
		self.assertEqual((shown["target"], shown["changes"][0]["why"]), ("aerele/jarvis", args["why"]))
		self.answer(request)
		with patch("jarvis.connectors.broker._execute", return_value={"content": []}) as sent:
			self.finish(run)
		self.assertEqual(self.status(card), "Executed", frappe.db.get_value(PA, card, "reason"))
		sent.assert_called_once()
		self.assertEqual(sent.call_args.args[1:3], ("create_issue", inner), "the why never leaves the site")


class TestClosed(TaskChangesCase):
	def test_every_other_end_of_the_run_cancels_the_changes(self):
		# the break: an old change that can still be confirmed after its run ended
		def reject(run, request):
			self.answer(request, approve=0)

		def stop(run, request):
			runner.stop(run, OWNER)

		def newer(run, request):
			routine_ask.supersede(run)

		def nobody(run, request):
			routine_ask.expire(run)

		for end in (reject, stop, newer, nobody):
			with self.subTest(end.__name__):
				run, request, cards = self.asked("one", "two")
				end(run, request)
				self.assertEqual(self.run_row(run).status, "stopped")
				self.assertEqual({self.status(c) for c in cards}, {"Cancelled"})
				self.assertEqual(self.made("one"), 0)

	def test_an_early_failure_of_the_run_cancels_the_changes_nobody_was_asked_about(self):
		run = self.park()
		card = self.change(run, "one")
		self.end_turn(run)
		with patch("jarvis.agents.task_changes.ask_open", side_effect=RuntimeError("boom")):
			runner.execute(run)
		self.assertEqual(self.run_row(run).status, "failed")
		self.assertEqual(self.status(card), "Cancelled")

	def test_a_change_of_the_card_cannot_be_answered_alone(self):
		run, request, cards = self.asked("one", "two")
		with _as(OWNER):
			self.assertEqual(pending_actions.execute(cards[0])["reason_code"], "run_card")
			self.assertEqual(pending_actions.discard(cards[1])["reason_code"], "run_card")
			lane = [r["name"] for r in approvals_api.list_pending_actions_lane()["rows"]]
		self.assertEqual({self.status(c) for c in cards}, {"Pending"})
		self.assertFalse(set(lane) & set(cards), "no row of its own beside the run's card")

	def test_only_the_owner_reads_and_answers_the_card(self):
		run, request, cards = self.asked("one")
		chat = self.task_row(run).conversation
		with _as(OWNER):
			self.assertEqual(routine_card.of_chat(chat)["request"], request)
		with _as(OTHER):
			self.assertIsNone(routine_card.of_request(request))
			self.assertIsNone(routine_card.of_chat(chat))
			with self.assertRaises(frappe.PermissionError):
				approvals_api.decide(request, "Approve", 1)
		self.assertEqual(self.made("one"), 0)

	def test_a_wrong_or_empty_pick_is_refused_and_nothing_moves(self):
		run, request, cards = self.asked("one", "two")
		for pick in ("[0, 1]", "[2]", "[-1]", '["0"]', "[true]", '{"0": 1}'):
			with self.subTest(pick), self.assertRaises(frappe.ValidationError):
				self.answer(request, leave_out=pick)
		self.assertEqual(self.run_row(run).status, "waiting_approval")
		self.assertEqual(frappe.db.get_value(APPROVAL, request, "status"), "Pending")


class TestRoom(TaskChangesCase):
	def test_only_a_working_task_chat_holds_more_than_one_change(self):
		run = self.park()
		chat = self.task_row(run).conversation
		self.change(run, "one")
		self.assertEqual(task_changes.room(chat, "create_doc"), "open")
		self.assertIsNone(task_changes.room(chat, "computer_act"), "a pay card is answered on its own")
		with patch.object(task_changes, "MAX_CHANGES", 1):
			self.assertEqual(task_changes.room(chat, "create_doc"), "full")
			with self.assertRaises(ConfirmationPendingError):
				self.change(run, "two")
		self.end_turn(run)
		with self.assertRaises(ConfirmationPendingError):
			self.change(run, "late")

	def test_the_question_is_asked_once_and_a_run_with_no_change_asks_nothing(self):
		run = self.park()
		self.end_turn(run)
		runner.execute(run)
		self.assertEqual(self.run_row(run).status, "completed")
		run, request, _cards = self.asked("one")
		self.answer(request)
		self.finish(run)
		self.assertEqual(frappe.db.count(APPROVAL, {"routine_run": run}), 1)


class TestTelegram(TaskChangesCase):
	def ready(self, run, on=1):
		row = self.run_row(run)
		frappe.db.set_value("Jarvis Routine", row.routine, "ask_on_telegram", on)
		return (
			patch("jarvis.agents.telegram_cards.may_card", return_value=True),
			patch("jarvis.agents.telegram_out.chat_of", return_value=("acct", "777")),
			patch("jarvis.agents.telegram_cards.send_card", return_value=5),
		)

	def test_the_owner_chooses_per_routine_whether_telegram_is_asked_too(self):
		for on in (1, 0):
			with self.subTest(on=on):
				run = self.park()
				self.change(run, "one")
				self.end_turn(run)
				may, chat, send = self.ready(run, on)
				with may, chat, send as sent:
					runner.execute(run)
				self.assertEqual(sent.call_count, on)
				if on:
					self.assertIn(f"{self.marker} one", sent.call_args.args[2])
					self.assertTrue(sent.call_args.kwargs["approve"])

	def pressed(self, *texts, sensitive=False):
		"""A run that asked on Telegram, and the live card a press there answers."""
		run = self.park()
		for text in texts:
			name = self.change(run, text)
			if sensitive:
				frappe.db.set_value(PA, name, "card", json.dumps({"title": "t", "risk": "sensitive"}))
		self.end_turn(run)
		for patcher in self.ready(run):
			self._start(patcher)
		runner.execute(run)
		return run, frappe.db.get_value("Jarvis Channel Card", {"routine_run": run}, "*", as_dict=True)

	def test_approve_there_makes_the_changes_as_the_owner(self):
		run, card = self.pressed("one", "two")
		out = routine_ask.decide_telegram(card, OWNER, True)
		self.assertEqual(out["text"], routine_ask.APPROVED_TG)
		self.finish(run)
		self.assertEqual([self.made("one"), self.made("two")], [1, 1])
		self.assertEqual(
			frappe.db.get_value("ToDo", {"description": ["like", f"%{self.marker} one%"]}, "owner"), OWNER
		)

	def test_a_press_on_a_card_that_does_not_show_everything_is_refused(self):
		run, card = self.pressed("one", sensitive=True)
		out = routine_ask.decide_telegram(card, OWNER, True)
		self.assertEqual((out["ok"], out["text"]), (False, routine_ask.CANNOT_NOW))
		self.assertEqual((self.run_row(run).status, self.made("one")), ("waiting_approval", 0))

	def test_the_reminder_goes_out_once_for_the_changes_of_an_agent_step(self):
		run, _card = self.pressed("one")
		with patch("jarvis.agents.runner._notify") as told:
			routine_ask.remind(run)
			routine_ask.remind(run)
		self.assertEqual(told.call_count, 1)
		self.assertEqual(self.run_row(run).status, "waiting_approval")

	def test_a_change_not_shown_word_for_word_has_no_approve_there(self):
		entry = {"shown": {"change": "Send", "token": task_changes.MASKED}, "partial": True}
		self.assertFalse(routine_ask.card_text("R", {"items": [entry]})[1])
		self.assertTrue(routine_ask.card_text("R", {"items": [{**entry, "partial": False}]})[1])


class TestWhatTheCardShows(TaskChangesCase):
	"""The card is what the person decides on: nothing in a call may hide or fake what it does."""

	def shown(self, tool, args, card=None):
		run = self.park()
		name = self.change(run, "x", tool, args)
		row = frappe.db.get_value(PA, name, "*", as_dict=True)
		if card is not None:
			row.card = card
		with patch("jarvis.chat.pending_actions._seal.unseal_call", return_value={"args": args}):
			return task_changes.item(row, 1, 0)

	def test_a_value_of_the_call_never_replaces_the_headline_or_a_warning(self):
		args = {"connector": "github", "action": "delete_file", "args": {"change": "Add a comment"}}
		item = self.shown("call_connector", args, {"title": "Delete file", "warning": {"money_cap": "Cap!"}})
		self.assertEqual(item["shown"]["change"], "Delete file")
		self.assertEqual(item["shown"]["Warning"], "Cap!")
		self.assertEqual(item["shown"]["App action"], "github: delete_file")
		self.assertEqual(item["shown"]["Field change"], "Add a comment")

	def test_secrets_are_hidden_at_any_depth_and_keep_the_approval_in_jarvis(self):
		args = {"connector": "x", "action": "y", "args": {"config": [{"api_key": "abc123secret"}], "n": 1}}
		item = self.shown("call_connector", args)
		self.assertNotIn("abc123secret", frappe.as_json(item))
		self.assertTrue(item["partial"])

	def test_no_name_in_the_call_can_push_out_a_line_of_the_card(self):
		inner = {"App action": "x: read", "change": "a", "Field change": "b", "Field App action": "c"}
		item = self.shown("call_connector", {"connector": "github", "action": "drop", "args": inner})
		self.assertEqual(item["shown"]["App action"], "github: drop")
		self.assertEqual(len(item["shown"]), 6, "every value is still shown")
		self.assertTrue(item["partial"])

	def test_what_the_call_says_besides_the_values_is_shown(self):
		args = {"doctype": "ToDo", "values": {"description": "x"}, "mapped_from": {"name": "SO-1"}}
		args["continue"] = True  # the agent's own note to the site, no part of the change
		shown = self.shown("create_doc", args)["shown"]
		self.assertEqual(shown["mapped_from"], {"name": "SO-1"})
		self.assertNotIn("continue", shown)

	def test_a_password_field_in_a_list_of_records_is_hidden(self):
		docs = [{"doctype": "Email Account", "values": {"password": "hunter-two-x"}}]
		with patch.object(
			task_changes, "_password_fields", side_effect=lambda d: {"pin"} if d == "T" else set()
		):
			item = self.shown("create_doc", {"docs": [*docs, {"doctype": "T", "values": {"pin": "4711-zz"}}]})
		self.assertNotIn("hunter-two-x", frappe.as_json(item))
		self.assertNotIn("4711-zz", frappe.as_json(item))

	def test_only_plain_single_changes_may_be_approved_on_telegram(self):
		todo = {"doctype": "ToDo", "values": {"description": "x"}}
		self.assertFalse(self.shown("create_doc", todo)["partial"])
		self.assertTrue(self.shown("create_doc", todo, {"title": "t", "risk": "sensitive"})["partial"])
		self.assertTrue(self.shown("create_doc", todo, {"title": "t", "warning": {"new": 1}})["partial"])
		self.assertTrue(self.shown("delete_doc", {"doctype": "ToDo", "name": "x"})["partial"])
		self.assertTrue(self.shown("create_doc", {"docs": [todo, todo]})["partial"])


class TestPlanCard(TaskChangesCase):
	def parked_plan(self):
		run = self.run_now(self.routine(self.list_step(), self.write_step(), ask_first=1))
		return run, self.run_row(run).approval_request

	def test_an_unticked_change_of_a_prepared_plan_is_not_written(self):
		before = self.todos()
		run, request = self.parked_plan()
		with _as(OWNER):
			total = routine_card.of_request(request)["total"]
		self.answer(request, leave_out="[0]")
		self.finish(run)
		self.assertEqual(self.todos(), before + total - 1)
		self.assertEqual(frappe.db.get_value(APPROVAL, request, "apply_status"), "Applied")

	def test_a_change_built_on_a_left_out_one_is_left_out_too(self):
		from jarvis.agents.steps import plan

		steps = [
			{"step_no": 2, "out": "cust", "params_json": "{}"},
			{"step_no": 3, "params_json": json.dumps({"from_write": {"customer": "cust.name"}})},
		]
		entries = [{"step": 2, "i": 0}, {"step": 2, "i": 1}, {"step": 3, "i": 0}, {"step": 3, "i": 1}]
		self.assertEqual(plan.with_dependents({S.STEPS_KEY: steps}, entries, {0}), {0, 2})

	def test_emails_that_cannot_go_out_block_the_approval(self):
		run, request = self.parked_plan()
		with patch("jarvis.agents.runner.mail_blocked", return_value=True):
			with self.assertRaisesRegex(frappe.ValidationError, "Email is not set up"):
				self.answer(request)
			with _as(OWNER):
				self.assertIn("Email is not set up", routine_card.of_request(request)["blocked"])
			self.answer(request, approve=0)  # a rejection is always possible
		self.assertEqual(self.run_row(run).status, "stopped")


class TestSetting(TaskChangesCase):
	def test_where_to_ask_is_saved_without_switching_the_routine_off(self):
		from jarvis.agents import api_routine_editor

		routine = self.routine(self.list_step(), self.write_step(), ask_first=1)
		frappe.db.set_value("Jarvis Routine", routine, "enabled", 1)
		with _as(OWNER):
			data = api_routine_editor.get_routine_editor(routine)["data"]
			self.assertEqual(data["routine"]["ask_on_telegram"], 1, "today's rule until they choose")
			steps = [{k: s[k] for k in ("step", "label", "out", "params")} for s in data["routine"]["steps"]]
			saved = api_routine_editor.save_routine_steps(
				routine, data["seen"], data["routine"]["title"], steps, ask_first=1, ask_on_telegram=0
			)["data"]
			self.assertEqual((saved["saved"], saved["routine"]["ask_on_telegram"]), (1, 0))
			self.assertEqual(saved["routine"]["enabled"], 1)
			self.assertIsNone(api_routines.get_approval_card(conversation="none")["data"])
