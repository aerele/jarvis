"""The ``erp.report`` step: a real report of 120 lines, run by the real report engine."""

from __future__ import annotations

import json

import frappe

from jarvis.agents import step_registry
from jarvis.agents.site_templates import reach, strip
from jarvis.agents.steps import report as report_step
from jarvis.tests._user_agent_helpers import OTHER, OWNER
from jarvis.tests.test_agents_runner import TOOLS
from jarvis.tests.test_agents_runner import TestRoutineRunner as _Base

LINES = 120
TOTAL = sum(range(1, LINES + 1))
SQL = f"""select concat('Party ', seq) as `Party:Data:120`, seq as `Due:Currency:120`
from seq_1_to_{LINES} where seq >= %(from_line)s"""


def row(n, step, out, **params):
	return {"step_no": n, "step": step, "params_json": json.dumps(params), "out": out, "label": ""}


class TestReportStep(_Base):
	def setUp(self):
		super().setUp()
		tools = json.dumps([*json.loads(TOOLS), "run_report"])
		frappe.db.set_value("Jarvis User Agent", self.agent.name, "tools_json", tools)
		self.report = self.make_report()

	def make_report(self, **values) -> str:
		doc = {
			"doctype": "Report",
			"report_name": f"AF due {frappe.generate_hash(length=8)}",
			"ref_doctype": "ToDo",
			"report_type": "Query Report",
			"is_standard": "No",
			"query": SQL,
			"add_total_row": 1,
			**values,
		}
		return frappe.get_doc(doc).insert(ignore_permissions=True).name

	def step(self, **over):
		params = {"report": self.report, "filters": {"from_line": 1}, "fields": ["party", "due"], **over}
		return ("erp.report", params, "owed")

	def output(self, run) -> dict:
		self.assertEqual(self.run_row(run).status, "completed", self.run_row(run).error)
		return json.loads(self.run_row(run).state_json)["owed"]

	def test_the_total_and_the_count_cover_every_line_not_only_the_rows_given(self):
		out = self.output(self.run_now(self.routine(self.step(order_by="due desc", limit=5))))
		self.assertEqual((out["count"], out["totals"]), (LINES, {"due": TOTAL}))
		self.assertEqual([r["due"] for r in out["rows"]], [120, 119, 118, 117, 116])
		self.assertEqual(out["rows"][0]["party"], "Party 120")

	def test_with_no_limit_the_rows_stop_at_the_run_cap_and_the_total_line_is_no_row(self):
		out = self.output(self.run_now(self.routine(self.step())))
		self.assertEqual(len(out["rows"]), 50)
		out = self.output(self.run_now(self.routine(self.step(filters={"from_line": 119}))))
		self.assertEqual([r["party"] for r in out["rows"]], ["Party 119", "Party 120"])

	def test_a_report_without_a_total_line_gives_no_total_and_keeps_its_last_row(self):
		self.report = self.make_report(add_total_row=0)
		out = self.output(self.run_now(self.routine(self.step(filters={"from_line": 119}))))
		self.assertEqual((out["count"], out["totals"], len(out["rows"])), (2, {}, 2))

	def test_a_later_check_judges_the_rows(self):
		check = ("check.rule", {"input_from": "owed.rows", "rule": "keep_if:due>118"}, "big")
		run = self.run_now(self.routine(self.step(order_by="due desc"), check))
		self.assertEqual([r["due"] for r in json.loads(self.run_row(run).state_json)["big"]], [120, 119])
		wrong = ("check.rule", {"input_from": "owed.rows", "rule": "keep_if:overdue>1"}, "big")
		with self.assertRaisesRegex(frappe.ValidationError, "overdue"):
			self.routine(self.step(), wrong)

	def test_a_wrong_column_stops_the_run_and_names_the_columns(self):
		run = self.run_now(self.routine(self.step(fields=["party", "nope"])))
		self.assertEqual(self.run_row(run).status, "failed")
		self.assertIn("nope", self.run_row(run).error)
		self.assertIn("party, due", self.run_row(run).error)

	def test_a_person_without_the_report_role_gets_no_rows(self):
		self.report = self.make_report(roles=[{"role": "Accounts Manager"}])
		self.assertFalse(report_step.may_run(self.report, OWNER))
		run = self.run_now(self.routine(self.step()))
		self.assertEqual(self.run_row(run).status, "failed")
		self.assertNotIn("owed", json.loads(self.run_row(run).state_json or "{}"))
		[line] = reach.warnings([self.template_routine()], OWNER)
		self.assertIn(self.report, line)

	def test_a_report_a_routine_cannot_run_is_refused_when_saved(self):
		cases = {
			"no report": "AF no such report",
			"background": self.make_report(prepared_report=1),
			"switched off": self.make_report(disabled=1),
		}
		for words, name in cases.items():
			with self.subTest(words), self.assertRaisesRegex(frappe.ValidationError, words):
				self.routine(self.step(report=name))

	def test_a_report_made_heavy_after_the_save_stops_the_run_and_starts_nothing(self):
		routine = self.routine(self.step())
		frappe.db.set_value("Report", self.report, "prepared_report", 1)
		before = frappe.db.count("Prepared Report")
		try:
			self.assertEqual(self.run_row(self.run_now(routine)).status, "failed")
		except frappe.ValidationError as e:
			self.assertIn("background", str(e))
		self.assertEqual(frappe.db.count("Prepared Report"), before)

	def test_a_change_never_takes_its_record_from_a_report_line(self):
		update = {
			"doctype": "ToDo",
			"values_from": "owed.rows",
			"name_from": "party",
			"defaults": {"priority": "High"},
		}
		with self.assertRaises(step_registry.VagueSteps):
			self.routine(self.step(), ("erp.update", update, "changed"))

	def test_report_lines_are_the_owners_own_data_not_outside_text(self):
		rows = [row(1, "erp.report", "owed", report=self.report, fields=["party"])]
		self.assertFalse(step_registry.outside_fed(rows, "owed.rows"))
		self.assertFalse(step_registry.web_fed(rows, "owed"))

	def test_a_date_placeholder_works_in_a_filter_and_not_in_the_report_name(self):
		step_registry.check_shape(
			[row(1, "erp.report", "o", **self.step(filters={"from_line": "{{today-30}}"})[1])]
		)
		with self.assertRaises(frappe.ValidationError):
			step_registry.check_shape([row(1, "erp.report", "o", report="{{today}}", fields=["party"])])

	def test_a_template_may_not_carry_a_fixed_company_in_a_report_filter(self):
		def fields(filters):
			return strip._record_filters({"report": self.report}, filters)

		self.assertEqual(fields({"company": "Aerele Ltd", "range": "30, 60"}), ["company"])
		self.assertEqual(fields({"company": "{{person.company}}", "party_type": "Customer"}), [])

	def test_the_routine_counts_as_about_the_record_type_of_its_report(self):
		self.assertEqual(reach.doctypes_of([self.template_routine()]), ["ToDo"])
		self.assertEqual(reach.warnings([self.template_routine()], OTHER), [])

	# helpers

	def template_routine(self) -> dict:
		return {"title": "Due", "steps": [{"step": "erp.report", "params": self.step()[1]}]}


for _name in [n for n in dir(_Base) if n.startswith("test_")]:
	# Only the fixtures of the base are reused.
	setattr(TestReportStep, _name, None)
