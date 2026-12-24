"""A new routine from chat is only proposed (owner, 2026-12-23): the card opens the routine page
filled in, and only the page's Save makes the routine, switched off.

Every call goes through the real gate in a real thread of the agent, and the proposal is the real
parked ``Jarvis Pending Action``. No model is called."""

from __future__ import annotations

import json
from unittest.mock import patch

import frappe

from jarvis.agents import api_routine_editor, routine_forms, routine_proposal
from jarvis.chat import agent_notes
from jarvis.chat.pending_actions import _store
from jarvis.tests._user_agent_helpers import OTHER, OWNER, _as
from jarvis.tests.test_agents_builder import drop_chat
from jarvis.tests.test_agents_self_routines import ROUTINE, SelfRoutineCase
from jarvis.tools import _agent_run_ctx

STEP = {
	"step": "erp.list",
	"params": {"doctype": "ToDo", "fields": ["name"], "limit": 5},
	"out": "todos",
	"label": "Find to dos",
}
NEW = {"title": "Monday to dos", "steps": [STEP], "trigger": {"type": "schedule", "cron": "0 9 * * 1"}}


class ProposalCase(SelfRoutineCase):
	def propose(self):
		"""``(result, proposal id, card)`` of a new routine asked for in the agent's own chat."""
		conv = self.thread()
		self.addCleanup(drop_chat, conv)  # parking commits the card and its chat
		r, token, card = self.call("save_routine", dict(NEW), conv=conv)
		_agent_run_ctx.clear_session_key()  # the page is the person's own browser, no agent session
		return r, token, card

	def page(self, fn, *args, user=OWNER, **kwargs):
		with _as(user):
			return getattr(api_routine_editor, fn)(*args, **kwargs)["data"]

	def save(self, token, user=OWNER, **values):
		body = {"title": "Monday to dos", "steps": json.dumps([STEP]), "ask_first": 0, **values}
		return self.page("save_routine_proposal", token, user=user, **body)

	def made(self):
		return frappe.get_all(
			ROUTINE, filters={"agent": self.agent.name, "name": ["!=", self.mine]}, pluck="name"
		)


class TestPark(ProposalCase):
	def test_a_new_routine_is_only_proposed_and_no_confirm_route_saves_it(self):
		r, token, card = self.propose()
		self.assertTrue(r["ok"], r)
		self.assertEqual(r["data"]["status"], "pending_confirmation")
		self.assertEqual(r["data"]["note"], routine_proposal.MODEL_NOTE)
		self.assertEqual(
			(card["kind"], card["action"], card["title"]), ("routine", "propose", "Monday to dos")
		)
		self.assertEqual(self.made(), [])
		# A typed yes, the board and Telegram all confirm through here: refused, card kept.
		out = self.confirm(token)
		self.assertFalse(out["ok"])
		self.assertEqual(out["reason_code"], "review_steps")
		self.assertEqual(_store.get_row(token).status, "Pending")
		self.assertEqual(self.made(), [])


class TestReads(ProposalCase):
	def test_the_owner_reads_the_page_shapes_and_another_person_is_refused(self):
		_r, token, _card = self.propose()
		found = self.page("get_routine_proposal", token)
		routine = found["editor"]["routine"]
		self.assertEqual((routine["name"], routine["title"], routine["enabled"]), ("", "Monday to dos", 0))
		self.assertEqual([s["step"] for s in routine["steps"]], ["erp.list"])
		self.assertEqual(routine["steps"][0]["params"], STEP["params"])
		self.assertEqual(
			(found["start"]["kind"], found["start"]["schedule"]["cron"]), ("schedule", "0 9 * * 1")
		)
		with _as(OWNER):
			self.assertEqual(found["lists"], routine_forms.lists_for(self.agent.name, OWNER))
		self.assertEqual(found["saved_as"], "")
		self.assertEqual(self.page("get_proposal_record_fields", token, "ToDo")["doctype"], "ToDo")
		# OTHER may use this shared agent, but the proposal is not theirs.
		for fn, args in (("get_routine_proposal", (token,)), ("get_proposal_record_fields", (token, "ToDo"))):
			with self.subTest(fn=fn), self.assertRaises(frappe.PermissionError):
				self.page(fn, *args, user=OTHER)
		# the report calls take a proposal by name, and judge it by the same rule
		with _as(OWNER):
			self.assertIsInstance(api_routine_editor.search_reports(proposal=token)["data"], list)
		with _as(OTHER), self.assertRaises(frappe.PermissionError):
			api_routine_editor.search_reports(proposal=token)
		with self.assertRaises(frappe.PermissionError):
			self.save(token, user=OTHER)
		self.assertEqual(self.made(), [])


class TestSave(ProposalCase):
	def test_save_makes_one_routine_off_and_a_second_save_returns_the_first(self):
		_r, token, _card = self.propose()
		two = json.dumps([STEP, {**STEP, "out": "more", "label": "Find more"}])
		out = self.save(token, title="Weekly to dos", steps=two, ask_first=1)
		self.assertEqual((out["saved"], out["problems"]), (1, []))
		name = out["routine"]["name"]
		row = frappe.db.get_value(
			ROUTINE,
			name,
			["title", "enabled", "ask_first", "trigger_type", "cron", "routine_owner"],
			as_dict=True,
		)
		self.assertEqual(
			(row.title, row.enabled, row.ask_first, row.trigger_type, row.cron, row.routine_owner),
			("Weekly to dos", 0, 1, "schedule", "0 9 * * 1", OWNER),
		)
		self.assertEqual([s["label"] for s in out["routine"]["steps"]], ["Find to dos", "Find more"])
		self.assertEqual(out["start"]["name"], name)
		pa = _store.get_row(token)
		self.assertEqual((pa.status, pa.result_doctype, pa.result_name), ("Executed", ROUTINE, name))
		again = self.save(token, title="Another name")
		self.assertEqual((again["saved"], again["routine"]["name"]), (1, name))
		self.assertEqual(self.made(), [name])
		self.assertEqual(self.page("get_routine_proposal", token)["saved_as"], name)

	def test_the_save_settles_with_a_note_for_the_agent_and_no_turn(self):
		_r, token, _card = self.propose()
		conv = _store.get_row(token).conversation
		name = self.save(token)["routine"]["name"]
		# The page's save settles after its commit; settle commits too, so it is kept out here.
		with patch("frappe.db.commit"):
			routine_proposal._settle(token)
		self.assertEqual(_store.get_row(token).settled, 1)
		row = frappe.db.get_value("Jarvis Conversation", conv, "*", as_dict=True)
		notes = [n["text"] for n in agent_notes.read(row)]
		self.assertTrue(any(name in n and "Monday to dos" in n for n in notes), notes)
		self.assertEqual(frappe.db.count("Jarvis Chat Turn", {"conversation": conv}), 0)

	def test_a_refused_step_writes_nothing_and_the_proposal_stays_open(self):
		_r, token, _card = self.propose()
		bad = json.dumps([STEP, {"step": "erp.no_such_step", "params": {}, "out": "", "label": ""}])
		out = self.save(token, steps=bad)
		self.assertEqual(out["saved"], 0)
		self.assertEqual([p["step"] for p in out["problems"]], [2])
		self.assertEqual(self.made(), [])
		self.assertEqual(_store.get_row(token).status, "Pending")

	def test_a_discarded_or_expired_proposal_is_refused_in_plain_words(self):
		for status, reason, words in (
			("Discarded", "discarded", "was discarded"),
			("Cancelled", "expired", "not open any more"),
		):
			with self.subTest(status=status):
				_r, token, _card = self.propose()
				_store._terminal_update(token, ["Pending"], status, reason_code=reason)
				for call in (lambda: self.page("get_routine_proposal", token), lambda: self.save(token)):
					with self.assertRaises(frappe.ValidationError) as caught:
						call()
					self.assertIn(words, str(caught.exception))
		self.assertEqual(self.made(), [])
