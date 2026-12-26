"""The routine page's API (``jarvis.agents.api_routine_editor``) and the stop of a total over a
list that was cut at the run's record limit."""

from __future__ import annotations

import json
from unittest.mock import patch

import frappe

from jarvis.agents import api_routine_editor as editor
from jarvis.agents import api_routines, runner
from jarvis.tests._user_agent_helpers import OTHER, OWNER, _as
from jarvis.tests.test_agents_trigger_kinds import KindsCase

RUN = "Jarvis Routine Run"
TELL = {"step": "notify.owner", "label": "Tell me", "out": "", "params": {"template": "Hi"}}
FIND = {
	"step": "erp.list",
	"label": "Find",
	"out": "todos",
	"params": {"doctype": "ToDo", "fields": ["name", "allocated_to", "priority"]},
}


class TestRoutineEditor(KindsCase):
	def new(self, user=OWNER) -> dict:
		with _as(user):
			return editor.create_routine(self.agent.name)["data"]

	def save(self, data: dict, steps: list, user=OWNER, **over) -> dict:
		name = data["routine"]["name"]
		args = {"seen": data["seen"], "title": data["routine"]["title"], "ask_first": 0, **over}
		with _as(user):
			return editor.save_routine_steps(name, steps=json.dumps(steps), **args)["data"]

	def test_a_new_routine_is_empty_off_and_cannot_be_switched_on(self):
		routine = self.new()["routine"]
		self.assertEqual(
			(routine["enabled"], routine["steps"], routine["trigger"]["type"]), (0, [], "manual")
		)
		with _as(OWNER), self.assertRaisesRegex(frappe.ValidationError, "no steps yet"):
			api_routines.set_routine_enabled(routine["name"], 1)

	def test_an_empty_routine_starts_no_run(self):
		name = self.new()["routine"]["name"]
		with _as(OWNER):
			for run in (api_routines.run_routine_now, api_routines.try_routine):
				with (
					self.subTest(run=run.__name__),
					self.assertRaisesRegex(frappe.ValidationError, "no steps yet"),
				):
					run(name)
		self.assertFalse(frappe.db.exists(RUN, {"routine": name}))

	def test_nobody_else_can_make_open_or_save_it(self):
		data = self.new()
		name = data["routine"]["name"]
		with _as(OTHER):
			with self.assertRaises(frappe.PermissionError):
				editor.create_routine(self.agent.name)
			for read in (editor.get_routine_editor, editor.get_step_lists):
				with self.subTest(read=read.__name__), self.assertRaises(frappe.PermissionError):
					read(name)
			with self.assertRaises(frappe.PermissionError):
				editor.get_record_fields(name, "ToDo")
		with self.assertRaises(frappe.PermissionError):
			self.save(data, [TELL], user=OTHER)

	def test_new_steps_switch_it_off_and_a_new_name_does_not(self):
		data = self.save(self.new(), [TELL])
		self.assertEqual((data["saved"], data["routine"]["steps"][0]["params"]), (1, TELL["params"]))
		with _as(OWNER):
			api_routines.set_routine_enabled(data["routine"]["name"], 1)
			data = editor.get_routine_editor(data["routine"]["name"])["data"]
		data = self.save(data, [TELL], title="Morning note")
		self.assertEqual((data["routine"]["title"], data["routine"]["enabled"]), ("Morning note", 1))
		data = self.save(data, [TELL], ask_first=1)
		self.assertEqual((data["routine"]["ask_first"], data["routine"]["enabled"]), (1, 0))

	def test_refused_steps_name_the_step_and_change_nothing(self):
		data = self.new()
		unknown = {**TELL, "params": {"input_from": "nothing"}}
		vague = {"step": "erp.create_draft", "label": "", "out": "", "params": {"doctype": "ToDo"}}
		for bad in (unknown, vague):
			with self.subTest(step=bad["step"]):
				answer = self.save(data, [FIND, bad])
				self.assertEqual((answer["saved"], answer["seen"]), (0, data["seen"]))
				self.assertEqual({p["step"] for p in answer["problems"]}, {2})
				self.assertTrue(all(p["text"] for p in answer["problems"]))
		self.assertEqual(frappe.db.count("Jarvis Routine Step", {"parent": data["routine"]["name"]}), 0)

	def test_an_old_page_or_a_working_run_blocks_the_save(self):
		data = self.new()
		self.save(data, [TELL])
		with self.assertRaisesRegex(frappe.ValidationError, "changed since you opened it"):
			self.save({**data, "seen": "2020-01-01 00:00:00.000000"}, [TELL, FIND])
		name = data["routine"]["name"]
		with _as(OWNER):
			fresh = editor.get_routine_editor(name)["data"]
			api_routines.try_routine(name)
		with self.assertRaisesRegex(frappe.ValidationError, "run in progress"):
			self.save(fresh, [TELL, FIND])

	def test_the_field_lists_leave_out_what_the_person_may_not_set(self):
		name = self.new()["routine"]["name"]
		with _as(OWNER):
			fields = editor.get_record_fields(name, "ToDo")["data"]
			with self.assertRaisesRegex(frappe.PermissionError, "cannot use that kind of record"):
				editor.get_record_fields(name, "DocType")
		read = {f["fieldname"] for f in fields["read"]}
		write = {f["fieldname"] for f in fields["write"]}
		self.assertTrue({"name", "status", "description"} <= read)
		self.assertIn("description", write)
		self.assertFalse(write & {"name", "owner", "sender"})

	def test_the_lists_name_every_calculation(self):
		name = self.new()["routine"]["name"]
		with _as(OWNER):
			lists = editor.get_step_lists(name)["data"]
		self.assertFalse([c["name"] for c in lists["calculations"] if c["label"].lower() == c["name"]])

	def test_the_routines_own_agent_may_be_given_a_task_but_not_asked(self):
		name = self.new()["routine"]["name"]
		with _as(OWNER):
			lists = editor.get_step_lists(name)["data"]
		own = next(a for a in lists["agents"] if a["name"] == self.agent.name)
		self.assertIsNone(own["task"])
		self.assertIn("cannot ask itself", own["ask"])


class TestTotalOfACutList(KindsCase):
	"""49, 50, 51 and 1,000 records with the limit of 50: the total is right, or the run stops."""

	STEPS = (
		("erp.list", FIND["params"], "todos"),
		("check.rule", {"rule": "required_fields", "fields": ["name"], "input_from": "todos"}, "good"),
		(
			"code.method",
			{
				"method": "group_sum",
				"input_from": "good",
				"inputs": {"key": "allocated_to", "value": "priority"},
				"keep": "total",
			},
			"totals",
		),
	)

	def run_with(self, count: int, limit: int | None = None):
		records = [{"name": f"T{i}", "allocated_to": "asha", "priority": 1} for i in range(count)]
		steps = [
			{"step_no": n, "step": step, "out": out, "params_json": json.dumps(params)}
			for n, (step, params, out) in enumerate(self.STEPS, start=1)
		]
		if limit:
			steps[0]["params_json"] = json.dumps({**FIND["params"], "limit": limit})
		name = self.routine(steps=steps, enabled=False)

		def read(_tool, args):
			return {"ok": True, "data": records[: args["limit"]]}

		with patch("jarvis.agents.runner._read", side_effect=read):
			with _as(OWNER):
				run = api_routines.run_routine_now(name)["data"]["name"]
			runner.execute(run)
		return frappe.db.get_value(RUN, run, ["status", "error", "state_json"], as_dict=True)

	def test_up_to_the_limit_the_total_is_whole(self):
		for count in (49, 50):
			with self.subTest(count=count):
				run = self.run_with(count)
				self.assertEqual(run.status, "completed", run.error)
				self.assertEqual(json.loads(run.state_json)["totals"][0]["total"], count)

	def test_past_the_limit_the_run_stops_also_after_a_check(self):
		for count in (51, 1000):
			with self.subTest(count=count):
				run = self.run_with(count)
				self.assertEqual(run.status, "failed")
				self.assertIn("more than 50 records", run.error)
				self.assertNotIn("totals", json.loads(run.state_json))

	def test_a_smaller_limit_the_person_chose_is_no_cut(self):
		self.assertEqual(self.run_with(60, limit=5).status, "completed")
