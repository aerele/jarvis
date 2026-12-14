"""Practice after creation (M-164): the chat lock, the verdicts, turn off, owner only, go live."""

from __future__ import annotations

import json
from unittest.mock import patch

import frappe

from jarvis.agents import api_agents, door, runner
from jarvis.agents.creation import api, create, practice
from jarvis.agents.creation import engine as engine_mod
from jarvis.tests._user_agent_helpers import DOCTYPE, OTHER, OWNER, _as
from jarvis.tests.test_agents_creation_engine import CreationCase, _make_part, _make_setup


class PracticeCase(CreationCase):
	def setUp(self):
		super().setUp()
		self._start(patch("jarvis.chat.user_agent_scheduler.entitlement_code", return_value=None))
		self._start(patch.object(runner, "start", side_effect=lambda routine, **kw: f"RUN-{routine}"))
		self._start(patch.object(practice, "_run_status", return_value="completed"))

	def made_agent(self, two: bool = False) -> str:
		"""A draft agent made by the creation flow with one routine (two when asked)."""
		parts = [_make_part(OWNER, key="je", title="Journal Entry")]
		if two:
			parts.append(_make_part(OWNER, key="pe", title="Payment Entry", doctype="Payment Entry"))
		setup = _make_setup(
			OWNER,
			parts,
			identity_json=json.dumps({"agent_name": "Practice helper"}),
			answers_json=json.dumps({"never": ["Never pay"], "never_confirmed": True}),
		)
		with _as(OWNER):
			return create.create(setup.name)["agent"]

	def routines(self, agent: str) -> list[str]:
		return [r["routine"] for r in json.loads(frappe.db.get_value(DOCTYPE, agent, "practice_json"))["routines"]]

	def chat_refusal(self, agent: str):
		try:
			door.check(agent, OWNER, kind="chat")
		except frappe.ValidationError as e:
			return e
		return None


class TestChatLock(PracticeCase):
	def test_chat_stays_closed_until_every_routine_is_right_but_try_is_open(self):
		"""A new draft must not chat before its routines are practised; the practice itself must still run."""
		agent = self.made_agent()
		refusal = self.chat_refusal(agent)
		self.assertEqual(door.refusal_code(refusal), "practice_needed")
		self.assertIn("Run the practice first", str(refusal))
		door.check(agent, OWNER, kind="try")
		with _as(OWNER):
			practice.start(agent)
			self.assertFalse(practice.report(agent)["chat_open"])
			wrong = practice.mark(agent, self.routines(agent)[0], "wrong")
		self.assertFalse(wrong["chat_open"])
		self.assertIsNotNone(self.chat_refusal(agent))
		with _as(OWNER):
			right = practice.mark(agent, self.routines(agent)[0], "right")
		self.assertTrue(right["chat_open"])
		self.assertIsNone(self.chat_refusal(agent))

	def test_an_old_draft_without_the_practice_flag_keeps_chatting(self):
		"""Drafts made before this change have no practice; locking them would strand them."""
		agent = self.make_agent(OWNER, is_draft=1)
		self.assertIsNone(self.chat_refusal(agent.name))

	def test_a_run_that_did_not_finish_cannot_be_marked_right(self):
		"""'Right' on a run that stopped with an error would open the chat on broken work."""
		agent = self.made_agent()
		with _as(OWNER):
			practice.start(agent)
			with patch.object(practice, "_run_status", return_value="failed"), self.assertRaises(frappe.ValidationError):
				practice.mark(agent, self.routines(agent)[0], "right")


class TestTurnOff(PracticeCase):
	def test_turning_off_the_wrong_routine_opens_the_chat_when_the_rest_are_right(self):
		"""A routine she drops must stop blocking the chat, and must leave the plan so it stays off."""
		agent = self.made_agent(two=True)
		first, second = self.routines(agent)
		with _as(OWNER):
			practice.start(agent)
			practice.mark(agent, first, "right")
			self.assertFalse(practice.report(agent)["chat_open"])
			report = practice.turn_off(agent, second)
		self.assertTrue(report["chat_open"])
		setup_plan = json.loads(frappe.db.get_value("Jarvis Agent Setup", {"agent": agent}, "plan_json"))
		self.assertEqual({p["enabled"] for p in setup_plan if p["work_part"]}, {True, False})


class TestOwnerOnly(PracticeCase):
	def test_another_person_cannot_use_any_practice_endpoint(self):
		"""Practice runs the owner's routines and shows her records: nobody else may call it."""
		agent = self.made_agent()
		routine = self.routines(agent)[0]
		with _as(OTHER):
			for call in (
				lambda: api.practice_start(agent),
				lambda: api.practice(agent),
				lambda: api.practice_mark(agent, routine, "right"),
				lambda: api.practice_turn_off(agent, routine),
			):
				with self.assertRaises(frappe.PermissionError):
					call()


class TestGoLive(PracticeCase):
	def test_go_live_switches_on_only_the_routines_left_on(self):
		"""A routine she turned off in practice must not start running when the agent goes live."""
		agent = self.made_agent(two=True)
		first, second = self.routines(agent)
		with _as(OWNER):
			practice.start(agent)
			practice.mark(agent, first, "right")
			practice.turn_off(agent, second)
			with patch.object(create, "take_live_check"):
				api_agents.take_live(agent)
		self.assertEqual(frappe.db.get_value("Jarvis Routine", first, "enabled"), 1)
		self.assertEqual(frappe.db.get_value("Jarvis Routine", second, "enabled"), 0)


class TestLiveAgentAndChatOnly(PracticeCase):
	def test_all_routines_off_means_chat_is_open(self):
		"""A chat-only helper has nothing to practise."""
		agent = self.made_agent()
		with _as(OWNER):
			report = practice.turn_off(agent, self.routines(agent)[0])
		self.assertTrue(report["chat_open"])
		self.assertIsNone(self.chat_refusal(agent))

	def test_a_plan_with_every_routine_off_creates_an_agent_whose_chat_is_open(self):
		part = _make_part(OWNER)
		setup = _make_setup(
			OWNER,
			[part],
			identity_json=json.dumps({"agent_name": "Quiet helper"}),
			answers_json=json.dumps({"never": ["Never pay"], "never_confirmed": True}),
		)
		with _as(OWNER):
			engine_mod.set_plan(setup.name, [{"key": "journal_entry", "enabled": False}])
			agent = create.create(setup.name)["agent"]
			self.assertTrue(practice.report(agent)["chat_open"])
		self.assertIsNone(self.chat_refusal(agent))

	def test_practice_runs_for_a_live_agent_and_a_pass_switches_its_routines_on(self):
		"""Routines added to a live agent are practised like a draft's; the chat lock stays drafts-only."""
		agent = self.made_agent()
		frappe.db.set_value(DOCTYPE, agent, "is_draft", 0)
		self.assertIsNone(self.chat_refusal(agent))
		routine = self.routines(agent)[0]
		with _as(OWNER):
			practice.start(agent)
			self.assertEqual(frappe.db.get_value("Jarvis Routine", routine, "enabled"), 0)
			practice.mark(agent, routine, "right")
		self.assertEqual(frappe.db.get_value("Jarvis Routine", routine, "enabled"), 1)

	def test_practice_refuses_a_live_agent_with_nothing_to_practise(self):
		agent = self.make_agent(OWNER)
		with _as(OWNER), self.assertRaises(frappe.ValidationError):
			practice.report(agent.name)


class TestAddToKeepsRoutines(PracticeCase):
	def add_to(self, agent: str, part_names: list[str]) -> dict:
		setup = _make_setup(
			OWNER,
			[frappe.get_doc("Jarvis Work Part", n) for n in part_names],
			identity_json=json.dumps({"agent_name": "x"}),
			answers_json=json.dumps({"add_to": agent, "never": ["Never pay"], "never_confirmed": True}),
		)
		with _as(OWNER):
			return create.create(setup.name)

	def linked(self, agent: str) -> dict:
		return {r.work_part: r.routine for r in frappe.get_doc(DOCTYPE, agent).work_parts}

	def test_adding_with_an_overlapping_part_keeps_both_routines_linked_and_in_the_report(self):
		"""A part the agent already has a routine for is skipped: its routine must stay linked, in
		the practice and in the report, with its verdict (it was dropped when practice_json was reset)."""
		agent = self.made_agent(two=True)
		before = self.linked(agent)
		self.assertEqual(len(self.routines(agent)), 2)
		first = self.routines(agent)[0]
		with _as(OWNER):
			practice.start(agent)
			practice.mark(agent, first, "right")
		invoice = _make_part(OWNER, key="si", title="Sales Invoice", doctype="Sales Invoice")
		out = self.add_to(agent, [*before, invoice.name])  # both old parts again, plus a new one
		self.assertEqual(out["routines"], 1)
		after = self.linked(agent)
		self.assertEqual({k: after[k] for k in before}, before)  # no old link lost or re-pointed
		self.assertTrue(after[invoice.name])
		data = json.loads(frappe.db.get_value(DOCTYPE, agent, "practice_json"))
		self.assertEqual({r["routine"] for r in data["routines"]}, set(after.values()))
		self.assertEqual([r["verdict"] for r in data["routines"] if r["routine"] == first], ["right"])
		with _as(OWNER):
			report = practice.report(agent)
		self.assertEqual({r["routine"] for r in report["routines"]}, set(after.values()))
		self.assertEqual(report["routines_on"], 3)
		self.assertEqual(report["routines_right"], 1)
		for routine in after.values():
			self.assertTrue(frappe.db.exists("Jarvis Routine", routine))

	def test_adding_only_a_part_it_already_has_changes_nothing(self):
		agent = self.made_agent()
		before, routines = self.linked(agent), self.routines(agent)
		self.add_to(agent, list(before))
		self.assertEqual(self.linked(agent), before)
		self.assertEqual(self.routines(agent), routines)
		self.assertEqual(frappe.db.get_value(DOCTYPE, agent, "needs_practice"), 1)


class TestReportShowsWhatItWouldSend(PracticeCase):
	def reminder_agent(self) -> tuple[str, str]:
		part = _make_part(OWNER, key="si", title="Sales Invoice", doctype="Sales Invoice")
		setup = _make_setup(
			OWNER,
			[part],
			identity_json=json.dumps({"agent_name": "Reminder helper"}),
			answers_json=json.dumps({"never": ["Never pay"], "never_confirmed": True}),
		)
		with _as(OWNER):
			agent = create.create(setup.name)["agent"]
		return agent, self.routines(agent)[0]

	def test_a_routine_that_ends_with_an_email_shows_the_mail_and_stops_before_send(self):
		agent, routine = self.reminder_agent()
		dto = {
			"steps": [{"step_no": n, "status": "ok"} for n in (1, 2, 3)],
			"test": {"changes": [{"to": "a@b.com", "subject": "Overdue", "body": "Please pay <b>SINV-1</b>"}]},
		}
		with _as(OWNER), patch("jarvis.agents.api_routines.run_dto", return_value=dto):
			practice.start(agent)
			item = practice.report(agent)["routines"][0]
		self.assertEqual(item["would_send"], {"to": "a@b.com", "subject": "Overdue", "body": "Please pay SINV-1"})
		self.assertEqual(item["steps"][-1]["state"], "stopped")
		self.assertEqual(item["steps"][-1]["note"], "stopped before send")
		self.assertNotIn("note", item["steps"][0])

	def test_a_routine_with_no_planned_write_has_no_mail_to_show(self):
		agent, _routine = self.reminder_agent()
		with _as(OWNER), patch("jarvis.agents.api_routines.run_dto", return_value={"steps": [], "test": {"changes": []}}):
			practice.start(agent)
			self.assertIsNone(practice.report(agent)["routines"][0]["would_send"])
