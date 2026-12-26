"""Routines are deterministic and "Ask me first" is a per-routine setting (M-102, M-104,
contract Amendments 35).

Fakes only: the model route, the job's commit and enqueue, the backoff sleep, and every
Telegram call are patched. Writes are real ERP writes (ToDo) through the confirmed-write path,
as the routine owner."""

from __future__ import annotations

import json
import unittest
from datetime import timedelta
from unittest.mock import patch

import frappe
from frappe.utils import now_datetime

from jarvis.agents import routine_ask, routine_store, runner, self_routines, step_registry, step_words
from jarvis.agents.steps import a_type, plan
from jarvis.chat import approvals_api
from jarvis.patches import v2_36_routines_deterministic as patch_v2_36
from jarvis.tests._user_agent_helpers import OTHER, OWNER, _as
from jarvis.tests.test_agents_runner import APPROVAL, ROUTINE, RUN, SM_USER, model_route
from jarvis.tests.test_agents_runner import TestRoutineRunner as _Base
from jarvis.tests.test_agents_self_routines import SelfRoutineCase

ROUTE = "jarvis.triggers.llm_task_client._call_route"
CARD = "Jarvis Channel Card"
NOTE = "Notification Log"


def _row(n, step, params, out=""):
	return {"step_no": n, "step": step, "params_json": json.dumps(params), "out": out, "label": ""}


class TestDeterministicRoutines(_Base):
	"""Reuses the runner fixtures; the inherited tests are switched off below."""

	# helpers

	def create_step(self, **over):
		params = {"doctype": "ToDo", "values_from": "todos", "fields": ["description"], **over}
		return ("erp.create_draft", params, "made")

	def update_step(self, **over):
		params = {
			"doctype": "ToDo",
			"values_from": "todos",
			"name_from": "name",
			"defaults": {"priority": "High"},
		}
		return ("erp.update", {**params, **over}, "changed")

	def asks(self, *steps):
		rows = [_row(i + 1, s[0], s[1], s[2] if len(s) > 2 else "") for i, s in enumerate(steps)]
		with self.assertRaises(step_registry.VagueSteps) as caught:
			step_registry.check_steps(rows, agent=self.agent.name)
		return caught.exception.asks

	def made(self):
		return frappe.get_all(
			"ToDo", filters={"description": ["like", f"{self.marker} source%"]}, fields=["name", "owner"]
		)

	def bell(self, like: str) -> int:
		return frappe.db.count(NOTE, {"for_user": OWNER, "subject": ["like", f"%{like}%"]})

	def telegram(self, message_id=77):
		"""Telegram changes on, the owner linked, the Bot API faked."""
		self._start(patch("jarvis.agents.telegram_cards.may_card", return_value=True))
		self._start(patch("jarvis.agents.telegram_out.chat_of", return_value=("1234567890", "555")))
		send = self._start(patch("jarvis.agents.telegram_cards.send_card", return_value=message_id))
		edit = self._start(patch("jarvis.agents.telegram_cards.edit_message", return_value=True))
		return send, edit

	# 1. save: a vague step is refused with the question to ask

	def test_save_refuses_each_kind_of_vague_step_and_names_what_to_ask(self):
		cases = {
			"items": (self.list_step(), ("erp.create_draft", {"doctype": "ToDo", "fields": ["description"]})),
			"doctype": (self.list_step(), ("erp.create_draft", {"values_from": "todos", "fields": ["x"]})),
			"fields": (self.list_step(), ("erp.create_draft", {"doctype": "ToDo", "values_from": "todos"})),
			"target": (
				self.list_step(),
				("erp.update", {"doctype": "ToDo", "values_from": "todos", "fields": ["description"]}),
			),
			"to": (
				self.list_step(),
				(
					"erp.send_email",
					{
						"doctype": "ToDo",
						"input_from": "todos",
						"name_from": "name",
						"subject_from": "description",
						"body_from": "description",
					},
				),
			),
			"text": (
				self.list_step(),
				(
					"erp.send_email",
					{"doctype": "ToDo", "input_from": "todos", "name_from": "name", "to": "a@example.com"},
				),
			),
			"about": (
				self.list_step(),
				(
					"erp.send_email",
					{
						"doctype": "ToDo",
						"input_from": "todos",
						"to": "a@example.com",
						"subject_from": "description",
						"body_from": "description",
					},
				),
			),
		}
		for missing, steps in cases.items():
			with self.subTest(missing=missing):
				asks = self.asks(*steps)
				self.assertEqual(asks[0]["missing"], missing, asks)
				self.assertEqual(asks[0]["step"], 2)
				self.assertIn("?", asks[0]["ask"])
				self.assertNotIn("erp.", asks[0]["ask"], "the question never names a step type")
				self.assertNotIn("\u2014", asks[0]["ask"])

	def test_a_target_or_address_from_the_model_is_vague(self):
		think = (
			"think.json",
			{
				"prompt": "p",
				"input_from": "todos",
				"output_schema": {
					"type": "object",
					"properties": {"name": {"type": "string"}, "email": {"type": "string"}},
				},
				"validators": ["names_and_numbers_from_input"],
				"for_each": False,
			},
			"ideas",
		)
		asks = self.asks(self.list_step(), think, self.update_step(values_from="ideas"))
		self.assertEqual(asks[0]["missing"], "target")
		self.assertIn("what the model writes", asks[0]["ask"])
		asks = self.asks(
			self.list_step(),
			(
				"erp.send_email",
				{
					"doctype": "ToDo",
					"input_from": "todos",
					"name_from": "name",
					"to_from": "email",
					"subject_from": "description",
					"body_from": "description",
				},
			),
		)
		self.assertEqual(asks[0]["missing"], "to")
		# a field the step sets that its source does not give, and one the record type lacks
		asks = self.asks(self.list_step(), self.create_step(fields=["priority"]))
		self.assertIn("does not give priority", asks[0]["ask"])
		asks = self.asks(self.list_step(), self.create_step(fields=["description"], defaults={"no_such": 1}))
		self.assertIn("ToDo has no field no_such", asks[0]["ask"])

	def test_the_old_approval_step_and_a_read_after_a_change_are_refused(self):
		gate = _row(2, "gate.approval", {"show": ["description"], "input_from": "todos"})
		list_row = _row(1, "erp.list", self.list_step()[1], "todos")
		with self.assertRaises(frappe.ValidationError) as caught:
			step_registry.check_steps([list_row, gate], agent=self.agent.name)
		self.assertIn("Ask me first", str(caught.exception))
		with self.assertRaises(frappe.ValidationError) as caught:
			self.routine(
				self.list_step(),
				self.create_step(),
				("erp.list", {"doctype": "ToDo", "fields": ["name"]}, "later"),
			)
		self.assertIn("Put every change at the end", str(caught.exception))

	def test_a_clear_routine_saves_and_shows_each_step_in_plain_words(self):
		routine = self.routine(self.list_step(), self.create_step(defaults={"priority": "High"}))
		self.assertEqual(frappe.db.get_value(ROUTINE, routine, "ask_first"), 0)
		rows = runner._routine_steps(routine)
		words = step_words.plain_steps(rows)
		self.assertIn("Find ToDo records: name, description", words[0])
		self.assertIn("Create a draft ToDo for each item of step 1", words[1])
		self.assertIn('priority = "High"', words[1])
		self.assertEqual(step_words.changes_words(0), "Changes: runs by itself")
		self.assertEqual(step_words.changes_words(1), "Changes: asks you first")

	# 2. "Run by itself"

	def test_runs_by_itself_writes_with_no_card_as_the_owner(self):
		run = self.run_now(self.routine(self.list_step(), self.create_step()))
		row = self.run_row(run)
		self.assertEqual(row.status, "completed", row.error)
		self.assertIsNone(row.approval_request)
		self.assertFalse(frappe.db.exists(APPROVAL, {"routine_run": run}))
		self.assertEqual(self.todos(), 4)
		self.assertEqual({t.owner for t in self.made()}, {OWNER})
		steps = self.steps_of(run)
		self.assertEqual(
			[(s.step, s.status) for s in steps],
			[("erp.list", "ok"), ("prepare", "ok"), ("erp.create_draft", "ok")],
		)
		self.assertEqual(steps[2].run_as, OWNER)
		self.assertTrue(
			frappe.db.exists("Jarvis Agent Write", {"provenance": "auto_apply", "provenance_name": run})
		)

	def test_one_fixed_record_per_run_from_the_run_start(self):
		routine = self.routine(
			(
				"erp.create_draft",
				{
					"doctype": "ToDo",
					"values_from": "context",
					"defaults": {"description": f"{self.marker} call Acme"},
				},
			)
		)
		run = self.run_now(routine)
		self.assertEqual(self.run_row(run).status, "completed", self.run_row(run).error)
		self.assertEqual(
			frappe.db.count("ToDo", {"description": f"{self.marker} call Acme", "owner": OWNER}), 1
		)

	def test_a_record_the_owner_may_not_change_is_refused_plainly(self):
		with _as(OTHER):
			theirs = frappe.get_doc({"doctype": "ToDo", "description": f"{self.marker} theirs"}).insert().name
		routine = self.routine(
			("erp.list", {**json.loads(json.dumps(self.list_step()[1])), "limit": 1}, "todos"),
			(
				"erp.update",
				{"doctype": "ToDo", "values_from": "todos", "name": theirs, "defaults": {"priority": "High"}},
			),
		)
		run = self.run_now(routine)
		row = self.run_row(run)
		self.assertEqual(row.status, "completed", row.error)
		self.assertIn(f"You may not change ToDo {theirs}", row.error)
		self.assertNotEqual(frappe.db.get_value("ToDo", theirs, "priority"), "High")
		self.assertIn("permission_denied", row.exceptions_json)

	def test_a_think_answer_naming_another_target_is_refused_and_reported(self):
		with _as(OWNER):
			elsewhere = (
				frappe.get_doc({"doctype": "ToDo", "description": f"{self.marker} elsewhere"}).insert().name
			)
		think = (
			"think.json",
			{
				"prompt": "Pick a priority.",
				"input_from": "todos",
				"output_schema": {
					"type": "object",
					"properties": {"name": {"type": "string"}, "description": {"type": "string"}},
				},
				"validators": ["names_and_numbers_from_input"],
				"for_each": True,
			},
			"picks",
		)
		routine = self.routine(
			self.list_step(),
			think,
			self.update_step(values_from="picks", fields=["description"], defaults={}),
		)
		# The names check would catch it first; with it missed, the plan still refuses.
		fake, _calls = model_route(
			{"name": elsewhere, "description": "moved"}, {"name": elsewhere, "description": "moved"}
		)
		with patch(ROUTE, side_effect=fake), patch("jarvis.agents.checks.validate", return_value=[]):
			run = self.run_now(routine)
		row = self.run_row(run)
		self.assertEqual(row.status, "completed", row.error)
		self.assertIn("instead of", row.error)
		self.assertIn('"code":"differs"', row.exceptions_json.replace(" ", ""))
		mine = frappe.get_all("ToDo", filters={"description": ["like", f"{self.marker}%"]}, pluck="name")
		self.assertEqual(frappe.db.count("ToDo", {"description": "moved", "name": ["in", mine]}), 0)
		self.assertEqual(self.todos(), 3, "the two sources and the other record, all unchanged")
		self.assertTrue(
			frappe.db.exists("Jarvis Agent Write", {"outcome": "refused", "provenance_name": run})
		)

	def test_a_call_that_differs_from_its_saved_step_is_refused_at_the_write(self):
		real = plan.build

		def tampered(ctx):
			entries = real(ctx)
			entries[0]["args"]["values"]["priority"] = "High"  # a field the step does not list
			entries[1]["args"]["doctype"] = "Note"  # another record type
			return entries

		with patch("jarvis.agents.steps.plan.build", side_effect=tampered):
			run = self.run_now(self.routine(self.list_step(), self.create_step()))
		row = self.run_row(run)
		self.assertEqual(row.status, "completed", row.error)
		self.assertEqual(self.todos(), 2, "nothing was written")
		self.assertIn("sets priority, which the saved step does not", row.error)
		self.assertIn("another kind of record", row.error)
		reasons = plan.match_saved(
			_row(2, *self.update_step()[:2]),
			{
				"tool": "update_doc",
				"args": {"doctype": "ToDo", "name": "X", "changes": {"priority": "High"}},
				"target": "Y",
			},
		)
		self.assertIn("another record", reasons)

	def test_caps_set_an_item_aside(self):
		with _as(OWNER):
			frappe.get_doc(
				{"doctype": "ToDo", "description": f"{self.marker} source long " + "x" * 6000}
			).insert()
		run = self.run_now(self.routine(self.list_step(), self.create_step()))
		row = self.run_row(run)
		self.assertEqual(row.status, "completed", row.error)
		self.assertIn("too long", row.exceptions_json)
		self.assertEqual(self.todos(), 5, "the two short ones were written, the long one was not")

	# 3. "Ask me first"

	def ask_routine(self, *extra):
		return self.routine(self.list_step(), self.create_step(), *extra, ask_first=1)

	def test_ask_first_prepares_and_sends_one_card_for_the_whole_run(self):
		send, _edit = self.telegram()
		run = self.run_now(self.ask_routine())
		row = self.run_row(run)
		self.assertEqual(row.status, "waiting_approval")
		self.assertEqual(frappe.db.count(APPROVAL, {"routine_run": run}), 1)
		self.assertEqual(self.todos(), 2, "nothing written before the answer")
		card = frappe.db.get_value(APPROVAL, row.approval_request, "context_md")
		self.assertIn(f"{self.marker} source 1", card)
		self.assertIn(f"{self.marker} source 2", card)
		self.assertEqual(
			[(s.step, s.status) for s in self.steps_of(run)], [("erp.list", "ok"), ("prepare", "waiting")]
		)
		# the bell links to the card, and ONE Telegram card with Approve went to the owner
		self.assertEqual(
			frappe.db.get_value(
				NOTE, {"for_user": OWNER, "subject": ["like", "%need% your approval%"]}, "link"
			),
			f"/jarvis/approvals/{row.approval_request}",
		)
		send.assert_called_once()
		text, approve = send.call_args.args[2], send.call_args.kwargs["approve"]
		self.assertTrue(approve)
		self.assertIn("source 1", text)
		self.assertIn("source 2", text)
		self.assertEqual(frappe.db.get_value(CARD, {"routine_run": run}, "status"), "Pending")

	def test_a_run_with_no_chat_posts_its_card_in_the_owners_thread(self):
		from jarvis.chat import user_agents

		row = frappe.db.get_value("Jarvis User Agent", self.agent.name, "*", as_dict=True)
		with _as(OWNER):
			thread = user_agents.open_conversation(row)
		# ``_post`` commits (it runs after the run's own commit): faked here, its words checked.
		with patch("jarvis.agents.run_reply._post") as post:
			run = self.run_now(self.ask_routine(), trigger="manual")
		self.assertEqual(self.run_row(run).status, "waiting_approval")
		post.assert_called_once()
		conversation, owner, content = post.call_args.args[:3]
		self.assertEqual((conversation, owner), (thread, OWNER))
		self.assertIn("waiting for your approval: 2 changes.", content)
		self.assertIn(f"/jarvis/approvals/{self.run_row(run).approval_request}", content)

	def test_a_card_too_long_for_telegram_has_no_approve(self):
		snap = {"items": [{"shown": {"change": "Create a ToDo", "description": "y" * 500}}] * 20, "will": []}
		text, full = routine_ask.card_text("Big", snap)
		self.assertFalse(full)
		self.assertIn("Open Jarvis", text)

	def test_approve_writes_exactly_the_listed_items_and_closes_the_telegram_card(self):
		_send, edit = self.telegram()
		run = self.run_now(self.ask_routine())
		with _as(OWNER):
			frappe.get_doc(
				{"doctype": "ToDo", "description": f"{self.marker} source 3 (after the card)"}
			).insert()
		self.approve(self.run_row(run).approval_request)
		self.assertEqual(frappe.db.get_value(CARD, {"routine_run": run}, "status"), "Approved")
		runner.resume(run, OWNER)
		row = self.run_row(run)
		self.assertEqual(row.status, "completed", row.error)
		self.assertEqual(self.todos(), 5, "the two on the card, not the third made later")
		self.assertTrue(
			frappe.db.exists("Jarvis Agent Write", {"provenance": "approval", "provenance_name": run})
		)

	def test_a_record_changed_after_the_card_is_skipped_and_reported(self):
		run = self.run_now(self.routine(self.list_step(), self.update_step(), ask_first=1))
		first = frappe.get_all(
			"ToDo", filters={"description": ["like", f"{self.marker} source 1%"]}, pluck="name"
		)[0]
		with _as(OWNER):
			doc = frappe.get_doc("ToDo", first)
			doc.description = f"{self.marker} source 1 edited"
			doc.save()
		self.approve(self.run_row(run).approval_request)
		runner.resume(run, OWNER)
		row = self.run_row(run)
		self.assertEqual(row.status, "completed", row.error)
		self.assertIn(f"ToDo {first} changed after the card was sent", row.error)
		self.assertNotEqual(frappe.db.get_value("ToDo", first, "priority"), "High")
		self.assertEqual(
			frappe.db.count("ToDo", {"description": ["like", f"{self.marker}%"], "priority": "High"}), 1
		)

	def test_reject_writes_nothing_and_ends_rejected(self):
		_send, edit = self.telegram()
		run = self.run_now(self.ask_routine())
		before = frappe.db.count(NOTE, {"for_user": OWNER})
		self.approve(self.run_row(run).approval_request, approve=0)
		row = self.run_row(run)
		self.assertEqual((row.status, row.error), ("stopped", "Rejected. Nothing was written."))
		self.assertEqual(self.todos(), 2)
		self.assertEqual(
			frappe.db.count(NOTE, {"for_user": OWNER}), before, "the person just answered: no notice"
		)
		self.assertEqual(frappe.db.get_value(CARD, {"routine_run": run}, "status"), "Rejected")

	def age(self, run, hours):
		request = self.run_row(run).approval_request
		frappe.db.set_value(
			APPROVAL, request, "creation", now_datetime() - timedelta(hours=hours), update_modified=False
		)

	def test_no_answer_reminds_once_then_expires_with_one_line(self):
		# Counted from here: the shared test site keeps notices that other suites committed.
		reminders, stopped = self.bell("Reminder"), self.bell("AF routine stopped")
		run = self.run_now(self.ask_routine())
		self.age(run, 5)
		runner.reap_stuck_runs()
		runner.reap_stuck_runs()
		self.assertEqual(self.bell("Reminder") - reminders, 1, "one reminder, no more")
		self.assertEqual(self.run_row(run).status, "waiting_approval")
		self.age(run, 25)
		runner.reap_stuck_runs()
		row = self.run_row(run)
		self.assertEqual(row.status, "stopped")
		self.assertIn("Expired. Nobody answered within 24 hours", row.error)
		self.assertEqual(frappe.db.get_value(APPROVAL, row.approval_request, "status"), "Dismissed")
		self.assertEqual(self.bell("AF routine stopped") - stopped, 1)
		self.assertEqual(self.todos(), 2)

	def test_the_hours_follow_the_site_config(self):
		with patch.dict(frappe.conf, {routine_ask.EXPIRE_CONF: 2, routine_ask.REMIND_CONF: 1}):
			run = self.run_now(self.ask_routine())
			self.age(run, 3)
			runner.reap_stuck_runs()
			self.assertIn("within 2 hours", self.run_row(run).error)

	def test_a_new_run_closes_the_waiting_card_first(self):
		_send, _edit = self.telegram()
		routine = self.ask_routine()
		first = self.run_now(routine)
		second = self.run_now(routine)
		self.assertNotEqual(first, second)
		old = self.run_row(first)
		self.assertEqual(old.status, "stopped")
		self.assertIn("newer run", old.error)
		self.assertEqual(frappe.db.get_value(APPROVAL, old.approval_request, "status"), "Dismissed")
		self.assertEqual(frappe.db.get_value(CARD, {"routine_run": first}, "status"), "Expired")
		self.assertEqual(self.run_row(second).status, "waiting_approval")
		self.assertEqual(frappe.db.count(CARD, {"routine_run": second, "status": "Pending"}), 1)

	def test_a_refused_new_start_leaves_the_waiting_run_waiting(self):
		routine = self.ask_routine()
		waiting = self.run_now(routine)
		with patch("jarvis.agents.door.admit", side_effect=frappe.ValidationError("budget used")):
			with self.assertRaises(frappe.ValidationError):
				runner.start(routine, trigger="manual", run_user=OWNER)
		self.assertEqual(self.run_row(waiting).status, "waiting_approval")
		self.assertEqual(frappe.db.count(RUN, {"routine": routine}), 1)

	def test_changes_over_the_cap_wait_for_the_next_run_and_are_reported(self):
		with patch("jarvis.agents.steps.plan.MAX_CHANGES", 1):
			run = self.run_now(self.routine(self.list_step(), self.create_step()))
		row = self.run_row(run)
		self.assertEqual(row.status, "completed", row.error)
		self.assertEqual(self.todos(), 3)
		self.assertIn("over the limit of 1 per run", row.error)
		self.assertIn("too_many", row.exceptions_json)

	def test_only_the_person_who_saved_it_can_answer(self):
		run = self.run_now(self.ask_routine())
		request = self.run_row(run).approval_request
		for user in (OTHER, SM_USER, "Guest"):
			with self.subTest(user=user):
				with self.assertRaises(frappe.PermissionError):
					routine_ask.decide(run, user, True)
		with _as(OTHER), self.assertRaises(frappe.PermissionError):
			approvals_api.decide(request, "Approve", 1)
		self.assertEqual(self.run_row(run).status, "waiting_approval")

	def test_a_telegram_press_settles_the_web_card_too(self):
		self.telegram()
		run = self.run_now(self.ask_routine())
		card = frappe.db.get_value(CARD, {"routine_run": run}, "*", as_dict=True)
		out = routine_ask.decide_telegram(card, OWNER, True)
		self.assertEqual(out["text"], routine_ask.APPROVED_TG)
		row = self.run_row(run)
		self.assertEqual(row.status, "queued")
		self.assertEqual(
			frappe.db.get_value(APPROVAL, row.approval_request, ["status", "decided_by"]), ("Approved", OWNER)
		)
		self.assertEqual(frappe.db.get_value(CARD, card.name, "status"), "Approved")
		# a second press is answered, nothing runs twice
		again = routine_ask.decide_telegram(card, OWNER, True)
		self.assertIn("already answered", again["text"])
		with _as(OWNER), self.assertRaises(frappe.ValidationError):
			approvals_api.decide(row.approval_request, "Approve", 1)

	def test_a_press_by_another_person_or_with_telegram_changes_off_does_nothing(self):
		self.telegram()
		run = self.run_now(self.ask_routine())
		card = frappe.db.get_value(CARD, {"routine_run": run}, "*", as_dict=True)
		out = routine_ask.decide_telegram(card, OTHER, True)
		self.assertEqual(self.run_row(run).status, "waiting_approval", out)
		with patch("jarvis.agents.telegram_cards.may_card", return_value=False):
			out = routine_ask.decide_telegram(card, OWNER, True)
		self.assertEqual(out["text"], routine_ask.CANNOT_NOW)
		self.assertEqual(self.run_row(run).status, "waiting_approval")

	def test_a_routine_card_never_blocks_a_chat_change_card(self):
		self.telegram()
		run = self.run_now(self.ask_routine())
		self.assertFalse(
			frappe.db.exists(
				CARD,
				{
					"account": "1234567890",
					"user": OWNER,
					"status": "Pending",
					"routine_run": ["is", "not set"],
				},
			)
		)
		from jarvis.agents import telegram_cards

		# The shared test site can hold live chat cards other suites committed; the sweep would
		# count them. Dropped inside this test's transaction, so only routine cards are left.
		frappe.db.delete(CARD, {"routine_run": ["is", "not set"], "status": ["in", telegram_cards.LIVE]})
		frappe.db.set_value(
			CARD, {"routine_run": ["is", "set"]}, "expires_at", now_datetime() - timedelta(minutes=1)
		)
		# the chat card sweep commits per card: patched, and it must find no routine card at all
		with patch("jarvis.agents.telegram_cards.edit_message"), patch.object(frappe.db, "commit") as commit:
			self.assertEqual(telegram_cards.expire_cards(), 0)
		commit.assert_not_called()
		self.assertEqual(frappe.db.get_value(CARD, {"routine_run": run}, "status"), "Pending")

	def test_narrowing_mid_run_asks_at_the_first_write(self):
		routine = self.routine(self.list_step(), self.create_step())
		with patch("jarvis.agents.steps.plan.build", wraps=plan.build) as build:
			name = runner.start(routine, trigger="manual", run_user=OWNER)
			frappe.db.set_value(ROUTINE, routine, "ask_first", 1)
			runner.execute(name)
		self.assertEqual(build.call_count, 1)
		self.assertEqual(self.run_row(name).status, "waiting_approval")

	# 4. migration

	def migrate(self):
		# the DocTypes are already synced on the test site: no reload (and no DDL) in a test
		with patch("frappe.reload_doc"):
			patch_v2_36.execute()

	def gated_routine(self, **values):
		"""A routine as it was stored before: list, approval step, create."""
		name = self.routine(self.list_step(), self.create_step(), **values)
		frappe.db.set_value("Jarvis Routine Step", {"parent": name, "step_no": 2}, "step_no", 3)
		frappe.get_doc(
			{
				"doctype": "Jarvis Routine Step",
				"parent": name,
				"parenttype": ROUTINE,
				"parentfield": "steps",
				"idx": 9,
				"step_no": 2,
				"step": "gate.approval",
				"params_json": json.dumps({"show": ["description"], "input_from": "todos"}),
			}
		).db_insert()
		return name

	def test_migration_gives_a_gated_routine_ask_first_and_keeps_its_steps(self):
		name = self.gated_routine()
		frappe.db.set_value(ROUTINE, name, "enabled", 1)
		for _twice in (1, 2):
			self.migrate()
			steps = [r["step"] for r in runner._routine_steps(name)]
			self.assertEqual(steps, ["erp.list", "erp.create_draft"])
			row = frappe.db.get_value(ROUTINE, name, ["ask_first", "enabled", "needs_fix"], as_dict=True)
			self.assertEqual((row.ask_first, row.enabled, row.needs_fix), (1, 1, None))

	def test_migration_switches_off_a_vague_routine_with_a_note_until_it_is_saved_clear(self):
		name = self.routine(self.list_step(), self.update_step())
		frappe.db.set_value(ROUTINE, name, "enabled", 1)
		vague = {"doctype": "ToDo", "values_from": "todos", "defaults": {"priority": "High"}}
		frappe.db.set_value(
			"Jarvis Routine Step", {"parent": name, "step_no": 2}, "params_json", json.dumps(vague)
		)
		self.migrate()
		row = frappe.db.get_value(ROUTINE, name, ["enabled", "needs_fix"], as_dict=True)
		self.assertEqual(row.enabled, 0)
		self.assertIn("which ToDo should it update", row.needs_fix)
		with _as(OWNER):
			(entry,) = [
				r for r in self_routines.list_routines(self.agent.name, OWNER) if r["routine"] == name
			]
		self.assertTrue(entry["note"].startswith("Needs a clearer step: "))
		rows = [{**r, "params_json": r["params_json"]} for r in runner._routine_steps(name)]
		rows[1]["params_json"] = json.dumps({**vague, "name_from": "name"})
		routine_store.save_routine({"steps": rows}, owner=OWNER, name=name)
		self.assertIsNone(frappe.db.get_value(ROUTINE, name, "needs_fix"))

	def test_migration_ends_a_run_waiting_at_an_old_approval_step(self):
		name = self.routine(self.list_step(), self.create_step())
		run = frappe.get_doc(
			{
				"doctype": RUN,
				"routine": name,
				"run_user": OWNER,
				"status": "waiting_approval",
				"state_json": json.dumps({"__steps__": [{"step": "gate.approval"}]}),
			}
		)
		run.flags.from_runner = True
		run.insert(ignore_permissions=True)
		self.migrate()
		row = self.run_row(run.name)
		self.assertEqual(row.status, "stopped")
		self.assertIn("Nothing more was written", row.error)


class TestSettingFromChat(SelfRoutineCase):
	def test_ask_first_is_immediate_and_by_itself_parks_a_card(self):
		conv = self.thread()
		r, token, _card = self.call("save_routine", {"action": "ask_first", "routine": self.mine}, conv=conv)
		self.assertTrue(r["ok"], r)
		self.assertIsNone(token, "narrowing needs no card")
		self.assertEqual(frappe.db.get_value(ROUTINE, self.mine, "ask_first"), 1)
		r, token, card = self.call("save_routine", {"action": "by_itself", "routine": self.mine}, conv=conv)
		self.assertEqual(r["data"]["status"], "pending_confirmation", r)
		self.assertEqual(
			frappe.db.get_value(ROUTINE, self.mine, "ask_first"), 1, "nothing before the confirm"
		)
		values = {row["label"]: row["value"] for row in card["rows"]}
		self.assertEqual(
			(values["Now"], values["New"]), ("Changes: asks you first", "Changes: runs by itself")
		)
		self.assertTrue(self.confirm(token)["ok"])
		self.assertEqual(frappe.db.get_value(ROUTINE, self.mine, "ask_first"), 0)

	def test_another_person_cannot_change_the_setting(self):
		conv = self.thread(OTHER)
		r, token, _card = self.call(
			"save_routine", {"action": "ask_first", "routine": self.mine}, user=OTHER, conv=conv
		)
		self.assertFalse(r["ok"], r)
		self.assertIsNone(token)


for _name in [n for n in dir(_Base) if n.startswith("test_")]:
	setattr(TestDeterministicRoutines, _name, None)  # the unittest loader skips a non-callable
for _name in [n for n in dir(SelfRoutineCase) if n.startswith("test_")]:
	setattr(TestSettingFromChat, _name, None)


class TestPlainWords(unittest.TestCase):
	def test_a_record_type_takes_the_right_article(self):
		# Catches: "Create a Event" on the card a person approves.
		for name in ("Event", "Issue", "Item", "Address", "Employee"):
			self.assertEqual(a_type(name), f"an {name}")
		for name in ("ToDo", "Sales Order", "User", "UOM", "Unit of Measure"):
			self.assertEqual(a_type(name), f"a {name}")

	def test_a_notice_ends_with_one_full_stop(self):
		# Catches: "Tell you: Done.." when the person's own text ends with a stop.
		for template, words in (("Done.", "Done."), ("Done", "Done."), ("Ready?", "Ready?")):
			rows = [_row(1, "notify.owner", {"template": template})]
			self.assertEqual(step_words.plain_steps(rows), [f"1. Tell you: {words}"])

	def test_a_step_says_its_filters_in_full_and_once(self):
		# Catches: a routine approved with a filter (the wrong company) the card never showed.
		names = [f"Customer {n}" for n in range(20)]
		rows = [
			_row(
				1,
				"erp.report",
				{"report": "Dues", "fields": ["party"], "filters": {"company": "Aerele (Demo)"}},
			),
			_row(
				2,
				"erp.list",
				{
					"doctype": "Sales Order",
					"fields": ["name"],
					"filters": [["grand_total", ">", 1000], ["customer", "in", names]],
				},
				"orders",
			),
			_row(
				3,
				"check.exists",
				{
					"input_from": "orders",
					"doctype": "Issue",
					"match_from": {"customer": "customer"},
					"filters": {"status": "Open"},
				},
			),
			_row(4, "erp.list", {"doctype": "ToDo", "fields": ["name"]}),
		]
		report, orders, issues, plain = step_words.plain_steps(rows)
		self.assertEqual(report, "1. Run the report Dues: party, with company = Aerele (Demo).")
		self.assertIn("only records where grand_total > 1000; customer is one of Customer 0, ", orders)
		self.assertIn("Customer 19", orders)
		self.assertTrue(issues.endswith("only records where status = Open."), issues)
		self.assertEqual(plain, "4. Find ToDo records: name.")
		self.assertEqual(step_words.full_details(rows), ([], ""))
