""" "Only when" and "Otherwise" on a routine step (``jarvis/agents/steps/when.py``)."""

from __future__ import annotations

import json
import unittest
from unittest.mock import patch

import frappe
from frappe.utils import add_days, nowdate

from jarvis.agents import runner, step_registry
from jarvis.agents.site_templates import strip
from jarvis.agents.steps import plan as steps_plan
from jarvis.agents.steps import when
from jarvis.tests._user_agent_helpers import OWNER, _as
from jarvis.tests.test_agents_routine_engine import EngineCase
from jarvis.tests.test_agents_runner import model_route

RUN_STEP = "Jarvis Routine Run Step"
ROUTE = "jarvis.triggers.llm_task_client._call_route"
TEXT = {"type": "string"}


def _think(source: str, *keys, for_each=True, **over) -> tuple:
	schema = {"type": "object", "required": list(keys), "properties": {k: TEXT for k in keys}}
	return (
		"think.json",
		{"prompt": "Write it", "input_from": source, "for_each": for_each, "output_schema": schema, **over},
		"text",
	)


class TestJudge(unittest.TestCase):
	def judge(self, kind, op, value, stored):
		with patch.object(when, "kind_of", return_value=kind):
			return when.judge([], "x", [["f", op, value]], {"f": stored})

	def test_one_test_per_kind_of_field(self):
		# Catches: a number read as text ("9" > "10"), a day that ends at midnight, an empty value
		# that counts as 0 or as "not equal".
		cases = [
			("number", "<", 100000, 99999.5, True),
			("number", ">", "10", "9", False),
			("number", "=", 0, 0, True),
			("number", "<", 5, None, None),
			("text", "=", "overdue", "Overdue", True),
			("text", "!=", "Paid", "", None),
			("text", "in", ["Paid", "Draft"], "Unpaid", False),
			("text", "not in", ["Paid", "Draft"], "Unpaid", True),
			("text", "not in", ["Paid"], None, None),
			("date", "<=", "2026-12-23", "2026-12-23 17:00:00", True),
			("date", ">", "2026-12-23", "2026-12-23 17:00:00", False),
			("check", "=", 0, None, True),
			(None, ">", 5, "12", True),
			(None, "<", "2026-12-23", "2026-12-01", True),
			("text", "is", "set", "", False),
			("text", "is", "not set", None, True),
		]
		for kind, op, value, stored, expected in cases:
			with self.subTest(kind=kind, op=op, value=value, stored=stored):
				self.assertIs(self.judge(kind, op, value, stored), expected)

	def test_a_failed_test_wins_over_a_missing_value(self):
		# Catches: an item that fails one test reported as "no path" because another field is empty.
		with patch.object(when, "kind_of", return_value="number"):
			tests = [["a", ">", 1], ["b", ">", 1]]
			self.assertIs(when.judge([], "x", tests, {"a": None, "b": 0}), False)
			self.assertIsNone(when.judge([], "x", tests, {"a": None, "b": 2}))


class WhenCase(EngineCase):
	"""Three ToDos of the owner: High due yesterday, Low due in 5 days, Medium with no date."""

	def setUp(self):
		super().setUp()
		self.names = []
		with _as(OWNER):
			for priority, date in (("High", -1), ("Low", 5), ("Medium", None)):
				doc = frappe.get_doc(
					{
						"doctype": "ToDo",
						"description": f"{self.marker} {priority}",
						"priority": priority,
						"date": add_days(nowdate(), date) if date is not None else None,
					}
				).insert()
				if date is None:
					# The field's own default ("Today") fills an empty date on insert.
					frappe.db.set_value("ToDo", doc.name, "date", None)
				self.names.append(doc.name)

	def find(self, **over) -> tuple:
		params = {
			"doctype": "ToDo",
			"fields": ["name", "description", "priority", "date"],
			"filters": {"name": ["in", self.names]},
			"order_by": "creation asc",
		}
		return ("erp.list", {**params, **over}, "todos")

	def change(self, status: str, source="todos", **over) -> tuple:
		params = {"doctype": "ToDo", "values_from": source, "name_from": "name", **over}
		return ("erp.update", {**params, "defaults": {"status": status}})

	def statuses(self) -> list:
		return [frappe.db.get_value("ToDo", name, "status") for name in self.names]

	def steps_of(self, run: str) -> list:
		return frappe.get_all(RUN_STEP, filters={"run": run}, fields=["*"], order_by="step_no asc")

	def completed(self, run: str):
		row = self.run_row(run)
		self.assertEqual(row.status, "completed", row.error)
		return row


class TestPathsInARun(WhenCase):
	def test_each_item_takes_one_path_and_an_empty_value_takes_none(self):
		# Catches: a wrong split, a date form ({{today}}) not filled in a condition, an empty value
		# that falls into Otherwise, the same item listed by each write step.
		first = self.change("Closed", only_when=[["date", "<", "{{today}}"]])
		run = self.run_now(self.routine(self.find(), first, self.change("Cancelled", otherwise=True)))
		row = self.completed(run)
		self.assertEqual(self.statuses(), ["Closed", "Cancelled", "Open"])
		(listed,) = json.loads(row.exceptions_json)
		self.assertEqual((listed["code"], listed["item"]), (when.NO_VALUE, 2))

	def test_a_write_after_a_condition_changes_the_record_of_its_own_item(self):
		# Catches: the source records counted in the filtered list (item 2 would change record 1).
		think = _think("todos", "name", "note", only_when=[["priority", "=", "Low"]])
		think[1]["validators"] = [step_registry.NAMES_RULE]
		fake, calls = model_route({"name": self.names[1], "note": "x"})
		with patch(ROUTE, side_effect=fake):
			run = self.run_now(self.routine(self.find(), think, self.change("Closed", source="text")))
		self.completed(run)
		self.assertEqual(len(calls), 1)
		self.assertEqual(self.statuses(), ["Open", "Closed", "Open"])
		state = json.loads(self.run_row(run).state_json)
		self.assertEqual(len(state["todos"]), 3)

	def test_an_item_set_aside_on_a_path_keeps_its_number_of_the_full_list(self):
		# Catches: "Item 1" in the exceptions for what is item 2 of the list the person sees.
		think = _think("todos", "name", only_when=[["priority", "=", "Low"]])
		think[1]["validators"] = [step_registry.NAMES_RULE]
		wrong = {"name": "no such record"}
		fake, _calls = model_route(wrong, wrong)
		with patch(ROUTE, side_effect=fake):
			run = self.run_now(self.routine(self.find(), think))
		(listed,) = json.loads(self.run_row(run).exceptions_json)
		self.assertEqual((listed["step_no"], listed["item"]), (2, 1))

	def test_a_field_only_one_path_needs_drops_no_item_of_the_other(self):
		# Catches: the think step setting aside an item without a value that only the other path uses.
		think = _think("todos", "name", "priority", validators=[step_registry.NAMES_RULE])
		mail = {
			"doctype": "ToDo",
			"input_from": "text",
			"name_from": "name",
			"to_from": "allocated_to",
			"subject_from": "priority",
			"body_from": "priority",
			"only_when": [["priority", "=", "High"]],
		}
		answers = [
			{"name": n, "priority": p} for n, p in zip(self.names, ("High", "Low", "Medium"), strict=True)
		]
		fake, _calls = model_route(*answers)
		find = self.find(fields=["name", "description", "priority", "allocated_to"])
		routine = self.routine(
			find,
			think,
			("erp.send_email", mail),
			self.change("Closed", source="text", otherwise=True),
			ask_first=1,
		)
		with patch(ROUTE, side_effect=fake):
			run = self.run_now(routine)
		self.assertEqual(self.run_row(run).status, "waiting_approval")
		planned = steps_plan.snapshot(json.loads(self.run_row(run).state_json))[1]["items"]
		self.assertEqual([(e["step"], e["i"]) for e in planned], [(4, 1), (4, 2)])

	def test_the_card_names_the_condition(self):
		# Catches: a person who approves changes without reading which items they are for.
		rows = (self.find(), self.change("Closed", only_when=[["priority", "=", "High"]]))
		run = self.run_now(self.routine(*rows, ask_first=1))
		_no, snap = steps_plan.snapshot(json.loads(self.run_row(run).state_json))
		self.assertIn("Will update 1 ToDo record: status. Only when priority = High.", snap["will"])

	def test_nothing_on_the_path_skips_the_step_and_what_reads_it(self):
		# Catches: a model call or a notice for no items, a skipped run that counts as failed or that
		# ends with no word.
		routine = self.routine(
			self.find(),
			_think("todos", "summary", for_each=False, only_when=[["priority", "=", "Urgent"]]),
			("notify.owner", {"template": "Look", "body_from": "text.summary"}),
		)
		fake, calls = model_route({"summary": "x"})
		with patch(ROUTE, side_effect=fake):
			run = self.run_now(routine)
		row = self.completed(run)
		self.assertEqual(calls, [])
		self.assertEqual([s.status for s in self.steps_of(run)], ["ok", "skipped", "skipped"])
		self.assertEqual(row.error, when.NOTHING)
		self.assertEqual(self.notes(f"%{self.marker}%"), [])
		self.assertEqual(frappe.db.get_value("Jarvis Routine", routine, "failed_runs"), 0)

	def test_the_drafts_are_told_though_the_text_step_was_skipped(self):
		# Catches: drafts made in the run that the person never hears about.
		make = {"doctype": "ToDo", "values_from": "todos", "fields": ["description"]}
		run = self.run_now(
			self.routine(
				self.find(),
				_think("todos", "summary", for_each=False, only_when=[["priority", "=", "Urgent"]]),
				("erp.create_draft", make),
				("notify.owner", {"body_from": "text.summary", "review_drafts": True}),
			)
		)
		self.completed(run)
		self.assertEqual(self.steps_of(run)[-1].status, "ok")

	def test_a_notice_counts_the_items_it_takes(self):
		# Catches: {count} of the whole list.
		tell = {"template": "{count} late", "input_from": "todos", "only_when": [["priority", "!=", "Low"]]}
		run = self.run_now(self.routine(self.find(), ("notify.owner", tell)))
		self.completed(run)
		self.assertEqual(json.loads(self.steps_of(run)[1].output_json)["text"], "2 late")

	def test_a_total_over_a_cut_list_still_stops(self):
		# Catches: a condition that drops the "more records than a run reads" mark, so a total is too low.
		total = {
			"method": "group_sum",
			"input_from": "todos",
			"inputs": {"key": "priority", "value": "idx"},
			"keep": "total",
			"only_when": [["priority", "!=", "Low"]],
		}
		find = self.find(fields=["name", "priority", "idx"], limit=2)
		run = self.run_now(self.routine(find, ("code.method", total), max_items=2))
		self.assertEqual([s.error_code for s in self.steps_of(run)], [None, "too_much_data"])

	def test_a_retry_keeps_each_item_on_its_path(self):
		# Catches: Otherwise judged from what succeeded, so a failed item moves to the other path.
		real, failed = runner._write, []

		def fail_once(tool, args, run, provenance="approval"):
			if not failed:
				failed.append(args)
				raise RuntimeError("db hiccup")
			return real(tool, args, run, provenance)

		first = self.change("Closed", only_when=[["priority", "=", "High"]])
		routine = self.routine(self.find(), first, self.change("Cancelled", otherwise=True))
		with patch("jarvis.agents.runner._write", side_effect=fail_once):
			run = self.run_now(routine)
		self.assertEqual(self.run_row(run).status, "failed")
		again = runner.retry(run, OWNER)
		runner.execute(again)
		self.completed(again)
		self.assertEqual(self.statuses(), ["Closed", "Cancelled", "Cancelled"])


class TestSaveRules(WhenCase):
	def test_a_condition_that_cannot_work_is_refused(self):
		# Catches: a condition that can never be right saved, and found out in a run at night.
		only = {"only_when": [["priority", "=", "High"]]}
		link = {
			"doctype": "ToDo",
			"values_from": "todos",
			"from_write": {"reference_name": "made.name"},
			"defaults": {"description": "x", "reference_type": "ToDo"},
		}
		make = {"doctype": "ToDo", "values_from": "todos", "fields": ["description"], **only}
		tell = ("notify.owner", {"template": "x", **only})
		cases = [
			([self.change("Closed", **only, otherwise=True)], "cannot have both"),
			([tell], "needs a list"),
			([self.change("Closed", only_when=[])], "with no condition"),
			([self.change("Closed", only_when=["priority"])], "cannot read"),
			([self.change("Closed", only_when=[["priority", "like", "H%"]])], "sign Jarvis does not know"),
			([self.change("Closed", only_when=[["color", "=", "x"]])], "does not give color"),
			([self.change("Closed", only_when=[["date", "<", 5]])], "does not fit"),
			([self.change("Closed", only_when=[["priority", ">", "High"]])], "does not fit"),
			([self.change("Closed", otherwise=True)], "no earlier step"),
			([("erp.create_draft", make, "made"), ("erp.create_draft", link)], "the same condition"),
		]
		for steps, words in cases:
			with self.subTest(words=words, params=steps[0][1]):
				with self.assertRaisesRegex(frappe.ValidationError, words):
					self.routine(self.find(), *steps)

	def test_a_template_never_carries_a_record_of_this_site(self):
		# Catches: a customer or person named in a condition that leaves the site with a template.
		todos = {
			"step": "erp.list",
			"out": "todos",
			"params": {"doctype": "ToDo", "fields": ["name", "allocated_to"]},
		}
		# the lines of a report have no record type to ask
		owed = {"step": "erp.report", "out": "owed", "params": {"report": "x", "fields": ["party"]}}
		# a field another step made is no field of the ToDo, also when the ToDo has one of that name
		look = {"method": "match_customer", "input_from": "todos", "keep": "status"}
		found_one = {"step": "code.method", "out": "known", "params": look}
		says = {"input_from": "todos", "for_each": True, "output_schema": {"properties": {"who": TEXT}}}
		think = {"step": "think.json", "out": "text", "params": says}
		cases = (
			([todos], "todos", "allocated_to"),
			([owed], "owed.rows", "party"),
			([todos, found_one], "known", "status"),
			([todos, think], "text", "who"),
			([todos], "todos.lines", "item"),
		)
		for before, source, field in cases:
			tell = {"template": "x", "input_from": source, "only_when": [[field, "=", OWNER]]}
			steps = [*before, {"step": "notify.owner", "params": tell}]
			with self.subTest(source=source):
				found = strip.problems_of({"routines": [{"key": "r1", "title": "T", "steps": steps}]})
				where = f"routines.r1.steps.{len(steps)}.only_when.{field}"
				self.assertEqual([p["where"] for p in found], [where])
		plain = {"template": "x", "input_from": "known", "only_when": [["priority", "=", "High"]]}
		steps = [todos, found_one, {"step": "notify.owner", "params": plain}]
		self.assertEqual(strip.problems_of({"routines": [{"key": "r1", "title": "T", "steps": steps}]}), [])
