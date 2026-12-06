"""The builder after wave 3 (track F2).

* The routine engine's new steps in the builder (``check.exists``, ``code.method`` with the
  ready calculations, ``erp.upsert``, item ``rows``, ``from_write``) and ``{{ask.x}}`` in steps
  the builder writes itself.
* BLD-3 (M-131, M-132, design 3b): ``propose_agent`` answers ``reuse``, ``apps`` and
  ``features``; the card and the call carry memory, web, the app list and the look.
* BLD-4 (U22): an app the job needs that the person has not connected comes back in
  ``connect`` with the link where they connect it.

The shared cases come from ``test_agents_builder`` as a module, so its own tests are not
collected twice."""

from __future__ import annotations

import json

import frappe

from jarvis.agents import builder, calculations
from jarvis.tests import test_agents_builder as base
from jarvis.tests._user_agent_helpers import OWNER, _as

TOOLS = '["get_list", "get_doc", "create_doc", "update_doc", "send_email"]'


def _action_steps(note="{{ask.note}}"):
	"""Every new step shape in one routine: find open ToDos due before today, skip the ones
	that already have a follow-up, count the days late, find each by its text, then make a
	follow-up linked to the record the find step gave (a chained write)."""
	return [
		{
			"step": "erp.list",
			"out": "todos",
			"params": {
				"doctype": "ToDo",
				"fields": ["name", "description", "date"],
				"filters": {"status": "Open", "date": ["<", "{{today}}"]},
			},
		},
		{
			"step": "check.exists",
			"out": "clear",
			"params": {"input_from": "todos", "doctype": "ToDo", "match_from": {"reference_name": "name"}},
		},
		{
			"step": "code.method",
			"out": "aged",
			"params": {
				"method": "days_overdue",
				"input_from": "clear",
				"inputs": {"due_date": "date"},
				"keep": "late",
			},
		},
		{
			"step": "erp.upsert",
			"out": "t",
			"params": {
				"doctype": "ToDo",
				"values_from": "aged",
				"key": {"description": "description"},
				"when_found": "use",
			},
		},
		{
			"step": "erp.create_draft",
			"out": "kids",
			"params": {
				"doctype": "ToDo",
				"values_from": "aged",
				"defaults": {"description": f"Follow up: {note}", "reference_type": "ToDo"},
				"from_write": {"reference_name": "t.name"},
			},
		},
	]


class TestRoutineGuideKnowsTheNewSteps(base.BuilderCase):
	def test_the_guide_names_every_new_step_and_each_ready_calculation(self):
		guide = builder.routine_guide()
		text = json.dumps(guide)
		for words in ("check.exists", "code.method", "erp.upsert", "rows_from", "from_write", "{{ask.key}}"):
			with self.subTest(words=words):
				self.assertIn(words, text)
		named = {line.split(" ", 1)[0] for line in guide["calculations"]}
		self.assertEqual(named, set(calculations.CALCULATIONS))
		self.assertIn("pack_size > 0 (default 1)", " ".join(guide["calculations"]))
		self.assertNotIn("Agents page", text)
		skill = builder.guide_text()
		for words in ("check.exists", "code.method", "erp.upsert"):
			with self.subTest(words=words):
				self.assertIn(words, skill)
		self.assertLess(len(skill), 8000)

	def test_an_action_routine_with_every_new_step_is_checked_and_described(self):
		agent = self.make_agent(tools_json=TOOLS, enabled=1)
		out = self.tool(
			"propose_routine",
			agent=agent.name,
			title="Follow up late tasks",
			steps=_action_steps(),
			answers={"note": "late tasks"},
		)
		self.assertTrue(out["valid"], out)
		self.assertEqual(self.routines(), 0)
		self.assertEqual(len(out["plain_steps"]), 5)
		self.assertEqual(
			[s["step"] for s in out["steps"]][1:4], ["check.exists", "code.method", "erp.upsert"]
		)
		made = out["steps"][4]["params"]
		self.assertEqual(made["defaults"]["description"], "Follow up: late tasks", "the answer is filled")
		self.assertEqual(made["from_write"], {"reference_name": "t.name"})
		# A run-time placeholder stays for the run to fill.
		self.assertEqual(out["steps"][0]["params"]["filters"]["date"], ["<", "{{today}}"])

	def test_the_sealed_call_holds_the_answer_not_the_question(self):
		agent = self.make_agent(tools_json=TOOLS, enabled=1)
		args = {
			"agent": agent.name,
			"title": "Follow up late tasks",
			"steps": _action_steps(),
			"answers": {"note": "late tasks"},
		}
		with _as(OWNER):
			sealed = builder.precheck("save_routine", args)
			self.assertEqual(builder.precheck("save_routine", sealed), sealed, "the sealed form is final")
		self.assertNotIn("answers", sealed)
		self.assertNotIn("{{ask.", json.dumps(sealed))
		out = self.tool("save_routine", **sealed)
		stored = frappe.get_all(
			"Jarvis Routine Step", filters={"parent": out["routine"]}, pluck="params_json", order_by="idx asc"
		)
		self.assertIn("Follow up: late tasks", stored[4])

	def test_an_unanswered_question_or_bad_answers_are_refused(self):
		agent = self.make_agent(tools_json=TOOLS, enabled=1)
		kwargs = {"agent": agent.name, "title": "Ask", "steps": _action_steps()}
		out = self.tool("propose_routine", **kwargs)
		self.assertFalse(out["valid"])
		self.assertIn("still has the question {{ask.note}}", out["problems"][0])
		out = self.tool("propose_routine", answers="late tasks", **kwargs)
		self.assertFalse(out["valid"])
		self.assertIn("answers must be an object", out["problems"][0])
		self.assertEqual(self.routines(), 0)

	def test_a_calculation_jarvis_does_not_have_is_refused(self):
		agent = self.make_agent(tools_json=TOOLS, enabled=1)
		steps = _action_steps("x")
		steps[2]["params"]["method"] = "run_my_code"
		out = self.tool("propose_routine", agent=agent.name, title="Code", steps=steps)
		self.assertFalse(out["valid"])
		self.assertIn("calculation Jarvis does not have", out["problems"][0])
