"""Routine suggestions after agent creation: the job, the clamp, and the owner-only API."""

from __future__ import annotations

import json
from unittest.mock import patch

import frappe

from jarvis.agents import api_agents, api_routine_suggest
from jarvis.agents.creation import create, routine_suggest
from jarvis.tests._user_agent_helpers import DOCTYPE, OTHER, OWNER, UserAgentCase, _as
from jarvis.tests.test_agents_creation_engine import CreationCase, _make_part, _make_setup

CLIENT = "jarvis.agents.creation.routine_suggest.llm_task_client.llm_task_complete"


def _routine(i: int, **over) -> dict:
	return {
		"name": f"Routine {i}",
		"when": "Every weekday at 9:00",
		"steps": ["Read new mail", "Find the customer", "Prepare the entry"],
		"outcome": "A draft entry waits for you.",
		"needs": ["Gmail"],
		**over,
	}


class TestJob(UserAgentCase):
	def made(self) -> str:
		with _as(OWNER):
			return api_agents.create_card("Suggest helper").name

	def stored(self, agent: str) -> str:
		return frappe.db.get_value(DOCTYPE, agent, "suggested_routines") or ""

	def test_a_record_type_is_no_app_to_connect(self):
		"""A model that says a ToDo routine needs "ToDo" must not make the chat ask to connect it."""
		(routine,) = routine_suggest.clamp({"routines": [_routine(1, needs=["ToDo", "Gmail"])]})
		self.assertEqual(routine["needs"], ["Gmail"])

	def test_good_answer_is_clamped_and_stored(self):
		"""A model that returns 3 routines with HTML and huge text must not put more than 2, or markup, on the agent."""
		agent = self.made()
		long = "x" * 500
		answer = {
			"routines": [
				_routine(1, name="<b>Pay</b> " + long, steps=["<i>Read</i> mail", long, "a", "b", "c", "d"]),
				_routine(2),
				_routine(3),
			]
		}
		with patch(CLIENT, return_value=answer):
			routine_suggest.run(agent, "I check receipts", ["Payment Entry: Create"], [])
		got = json.loads(self.stored(agent))
		self.assertEqual(len(got), 2)
		self.assertLessEqual(len(got[0]["title"]), routine_suggest.MAX_TITLE)
		self.assertNotIn("<", got[0]["title"] + got[0]["steps"][0])
		self.assertEqual(len(got[0]["steps"]), routine_suggest.MAX_STEPS)
		self.assertLessEqual(len(got[0]["steps"][1]), routine_suggest.MAX_STEP)

	def test_llm_error_stores_nothing_and_does_not_raise(self):
		"""A gateway failure must never reach the person or leave a half answer on the agent."""
		agent = self.made()
		for err in (
			routine_suggest.llm_task_client.LLMTaskError("boom"),
			routine_suggest.llm_task_client.LLMTaskNotAvailableError("old"),
		):
			with patch(CLIENT, side_effect=err), patch.object(frappe, "log_error") as log:
				routine_suggest.run(agent, "I check receipts", [], [])
			log.assert_called_once()
			self.assertEqual(self.stored(agent), "")

	def test_bad_shape_stores_nothing(self):
		"""A reply that is not the routines object (a string, a route with one step) must store nothing."""
		agent = self.made()
		for bad in (
			"text",
			{"routines": "x"},
			{"routines": [_routine(1, steps=["only one"])]},
			{"routines": [{"name": ""}]},
		):
			with patch(CLIENT, return_value=bad):
				routine_suggest.run(agent, "day", [], [])
			self.assertEqual(self.stored(agent), "")

	def test_empty_day_text_enqueues_nothing(self):
		"""No day text means no model call at all."""
		with patch("frappe.enqueue") as enq:
			routine_suggest.enqueue("A-1", "  <>  ", [], {})
		enq.assert_not_called()

	def test_day_text_enqueues_one_unique_job(self):
		"""The job id must be per agent so two agents never share (or drop) a job."""
		with patch("frappe.enqueue") as enq:
			routine_suggest.enqueue("A-1", "I check receipts", [], {"never": ["Never pay"]})
		kw = enq.call_args.kwargs
		self.assertTrue(kw["enqueue_after_commit"])
		self.assertIn("A-1", kw["job_id"])


class TestCreateHook(CreationCase):
	def test_create_enqueues_the_job_and_survives_without_day_text(self):
		"""Create must queue the suggestions with the day text, and must still succeed when it is empty."""
		part = _make_part(OWNER)
		for day, queued in (("I check receipts by mail", 1), ("", 0)):
			setup = _make_setup(
				OWNER,
				[part],
				day_text=day,
				identity_json=json.dumps({"agent_name": f"Helper {queued}"}),
				answers_json=json.dumps({"never": ["Never pay"], "never_confirmed": True}),
			)
			with patch("frappe.enqueue") as enq, _as(OWNER):
				out = create.create(setup.name)
			self.assertTrue(out["created"])
			jobs = [c for c in enq.call_args_list if "routine_suggest" in str(c)]
			self.assertEqual(len(jobs), queued)


class TestApi(UserAgentCase):
	def setUp(self):
		super().setUp()
		with _as(OWNER):
			self.agent = api_agents.create_card("Suggest helper").name
		frappe.db.set_value(
			DOCTYPE,
			self.agent,
			"suggested_routines",
			json.dumps(routine_suggest.clamp({"routines": [_routine(1), _routine(2)]})),
		)

	def test_owner_reads_the_suggestions(self):
		"""The chat needs the stored routines and their state."""
		with _as(OWNER):
			data = api_routine_suggest.get_routine_suggestions(self.agent)["data"]
		self.assertEqual(len(data["routines"]), 2)
		self.assertEqual(data["state"], "")

	def test_other_user_is_refused_on_every_endpoint(self):
		"""Someone else's agent must not leak or change suggestions."""
		with _as(OTHER):
			for fn in (
				api_routine_suggest.get_routine_suggestions,
				api_routine_suggest.dismiss_routine_suggestions,
				lambda a: api_routine_suggest.start_routine_suggestion(a, 0),
			):
				with self.assertRaises(frappe.PermissionError):
					fn(self.agent)
		self.assertEqual(frappe.db.get_value(DOCTYPE, self.agent, "routine_suggestion_state") or "", "")

	def test_dismiss_hides_them(self):
		"""After No thanks the suggestions must not come back."""
		with _as(OWNER):
			api_routine_suggest.dismiss_routine_suggestions(self.agent)
			data = api_routine_suggest.get_routine_suggestions(self.agent)["data"]
		self.assertEqual(data, {"state": "dismissed", "has_routine": False, "routines": []})

	def test_start_returns_message_and_sets_state(self):
		"""Yes must hand the chat a message that names the routine and the step-by-step way, and remember it."""
		with _as(OWNER):
			data = api_routine_suggest.start_routine_suggestion(self.agent, 1)["data"]
		self.assertIn("Routine 2", data["message"])
		self.assertIn("Connect card", data["message"])
		self.assertIn("Try it once", data["message"])
		self.assertEqual(frappe.db.get_value(DOCTYPE, self.agent, "routine_suggestion_state"), "started")

	def test_start_with_bad_index_changes_nothing(self):
		"""A stale index must not flip the state to started."""
		with _as(OWNER), self.assertRaises(frappe.ValidationError):
			api_routine_suggest.start_routine_suggestion(self.agent, 5)
		self.assertEqual(frappe.db.get_value(DOCTYPE, self.agent, "routine_suggestion_state") or "", "")


class TestStarters(CreationCase):
	def agent(self, parts: list, title: str = "Starter helper") -> str:
		with _as(OWNER):
			name = api_agents.create_card(title).name
		with _as(OWNER):
			doc = frappe.get_doc(DOCTYPE, name)
			for part in parts:
				doc.append("work_parts", {"work_part": part.name})
			doc.flags.ignore_permissions = True
			doc.save()
		return name

	def test_starters_come_from_the_agents_record_types(self):
		"""An agent with nothing stored must still offer a job from its own work, and invent none
		when it has no record type."""
		agent = self.agent([_make_part(OWNER)])
		bare = self.agent([], "Bare helper")
		with _as(OWNER):
			got = api_routine_suggest.get_routine_suggestions(agent)["data"]["routines"]
			none = api_routine_suggest.get_routine_suggestions(bare)["data"]["routines"]
		self.assertEqual([r["title"] for r in got], ["Morning list of Journal Entries"])
		self.assertTrue(got[0]["starter"])
		self.assertEqual(none, [])

	def test_a_starter_and_an_own_job_can_be_started_by_the_owner_only(self):
		"""Set it up on a starter must not answer "not found", and the new call must refuse others."""
		agent = self.agent([_make_part(OWNER)])
		with _as(OTHER), self.assertRaises(frappe.PermissionError):
			api_routine_suggest.describe_own_routine(agent)
		self.assertEqual(frappe.db.get_value(DOCTYPE, agent, "routine_suggestion_state") or "", "")
		with _as(OWNER):
			data = api_routine_suggest.start_routine_suggestion(agent, 0)["data"]
			own = api_routine_suggest.describe_own_routine(agent)["data"]
		self.assertIn("Morning list of Journal Entries", data["message"])
		self.assertIn("do a job on your own", own["message"])
		self.assertEqual(frappe.db.get_value(DOCTYPE, agent, "routine_suggestion_state"), "started")

	def test_start_takes_the_routine_the_person_saw(self):
		"""The suggestions are stored while the card still shows the starter: the title decides, not
		the place. A title nobody offers starts nothing. A stored "ToDo" need is no app to connect."""
		agent = self.agent([_make_part(OWNER)])
		stored = [{"title": "Routine 1", "when": "", "steps": ["a", "b"], "outcome": "", "needs": ["ToDo"]}]
		frappe.db.set_value(DOCTYPE, agent, "suggested_routines", json.dumps(stored))
		start = api_routine_suggest.start_routine_suggestion
		with _as(OWNER):
			with self.assertRaises(frappe.ValidationError):
				start(agent, 0, "Gone")
			self.assertEqual(frappe.db.get_value(DOCTYPE, agent, "routine_suggestion_state") or "", "")
			starter = start(agent, 0, "Morning list of Journal Entries")["data"]["message"]
			own = start(agent, 0, "Routine 1")["data"]["message"]
		self.assertIn("Morning list of Journal Entries", starter)
		self.assertIn("Routine 1", own)
		self.assertNotIn("Connect card", own)
