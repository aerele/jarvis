"""The ``erp.report`` step: a real report of 120 lines, run by the real report engine."""

from __future__ import annotations

import json
from unittest.mock import patch

import frappe

from jarvis.agents import api_routine_editor as editor
from jarvis.agents import report_forms, step_registry, step_words
from jarvis.agents.builder import write_scope
from jarvis.agents.site_templates import api, modules, reach, strip
from jarvis.agents.steps import report as report_step
from jarvis.tests._user_agent_helpers import OTHER, OWNER, _as
from jarvis.tests.test_agents_builder_templates_use import TemplateUseCase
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

	def test_a_sum_over_the_lines_stops_when_the_report_has_more_than_a_run_reads(self):
		add = {"method": "group_sum", "input_from": "owed.rows", "inputs": {"key": "party", "value": "due"}}
		add["keep"] = "total"
		run = self.run_now(self.routine(self.step(), ("code.method", add, "sums")))
		self.assertEqual(self.run_row(run).status, "failed")
		self.assertIn("more than 50 records", self.run_row(run).error)
		# every line read (the last 50), or a short list the person asked for: no stop
		for over in ({"filters": {"from_line": LINES - 49}}, {"limit": 5}):
			with self.subTest(over=over):
				run = self.run_now(self.routine(self.step(**over), ("code.method", add, "sums")))
				self.assertEqual(self.run_row(run).status, "completed", self.run_row(run).error)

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
			"switched off": self.make_report(disabled=1),
		}
		for words, name in cases.items():
			with self.subTest(words), self.assertRaisesRegex(frappe.ValidationError, words):
				self.routine(self.step(report=name))

	def test_a_report_frappe_made_a_background_report_still_runs_now(self):
		"""Frappe marks a report prepared by itself once it takes 15 seconds."""
		routine = self.routine(self.step())
		frappe.db.set_value("Report", self.report, "prepared_report", 1)
		frappe.clear_document_cache("Report", self.report)
		before = frappe.db.count("Prepared Report")
		self.assertEqual(self.output(self.run_now(routine))["totals"], {"due": TOTAL})
		self.assertEqual(frappe.db.count("Prepared Report"), before)

	def test_the_form_gives_the_columns_and_never_a_line(self):
		# Catches: a line of the report on the page, or a run that ignores the day and the filters.
		name = self.routine(self.step())
		with _as(OWNER):
			out = editor.get_report_columns(self.report, {"from_line": 119}, name=name)["data"]
			none = editor.get_report_columns(self.report, {}, name=name)["data"]
		self.assertEqual(
			[(c["fieldname"], c["label"], c["kind"]) for c in out["columns"]],
			[("party", "Party", "text"), ("due", "Due", "number")],
		)
		self.assertNotIn("Party 119", json.dumps(out))
		self.assertEqual(none["columns"], [])
		self.assertTrue(none["problem"])

	def test_the_form_offers_only_reports_the_person_may_run(self):
		shut = self.make_report(roles=[{"role": "Accounts Manager"}])
		off = self.make_report(disabled=1)
		name = self.routine(self.step())
		with _as(OWNER):
			found = {r["name"] for r in editor.search_reports(name=name, query="AF due")["data"]}
			for call in (editor.get_report_settings, editor.get_report_columns):
				with self.subTest(call=call.__name__), self.assertRaises(frappe.PermissionError):
					call(shut, name=name)
			# the list and the step must agree on every report
			both = {n: report_step.may_run(n, OWNER) for n in (self.report, shut)}
		self.assertEqual(both, {self.report: True, shut: False})
		self.assertIn(self.report, found)
		self.assertFalse(found & {shut, off})
		with _as(OTHER), self.assertRaises(frappe.PermissionError):
			editor.search_reports(name=name)

	def test_a_custom_role_of_a_report_takes_the_place_of_its_own_roles_in_the_list(self):
		# Catches: a report shown by its old roles after the site changed who may run it.
		closed = self.make_report(roles=[{"role": "All"}])
		opened = self.make_report(roles=[{"role": "Accounts Manager"}])
		for name, role in ((closed, "Accounts Manager"), (opened, "All")):
			frappe.get_doc(
				{"doctype": "Custom Role", "report": name, "ref_doctype": "ToDo", "roles": [{"role": role}]}
			).insert(ignore_permissions=True)
		with _as(OWNER):
			found = {r["name"] for r in report_forms.search("AF due", OWNER)}
			may = {name: report_step.may_run(name, OWNER) for name in (closed, opened)}
		self.assertEqual(may, {closed: False, opened: True})
		self.assertEqual(found & {closed, opened}, {opened})

	def test_the_form_reads_the_filters_a_standard_report_declares(self):
		# Catches: a list, a choice or a "record type named by another filter" shown as plain text.
		found = report_forms.settings("Accounts Payable Summary", "Administrator")
		by = {f["fieldname"]: f for f in found["filters"]}
		self.assertEqual((by["company"]["kind"], by["company"]["link_doctype"]), ("link", "Company"))
		self.assertEqual((by["report_date"]["kind"], by["report_date"]["start"]), ("date", "{{today}}"))
		self.assertEqual([o["value"] for o in by["ageing_based_on"]["options"]], ["Posting Date", "Due Date"])
		self.assertEqual((by["party"]["kind"], by["party"]["type_from"]), ("many", "party_type"))
		self.assertIsNone(by["cost_center"]["start"])

	def test_the_sentence_names_every_picked_value_of_a_list_filter(self):
		# Catches: a list of two values read as a test and its value ("cost_center A B").
		params = {"report": self.report, "fields": ["party"], "filters": {"cost_center": ["A", "B"]}}
		line = step_words.step_line(1, row(1, "erp.report", "o", **params), [])
		self.assertIn("cost_center is one of A, B", line)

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

	def test_a_template_may_not_carry_a_fixed_record_in_a_report_filter(self):
		def fields(filters, paths=False):
			return strip._record_filters({"report": "Accounts Receivable Summary"}, filters, paths)

		fixed = {"company": "Aerele Ltd", "party": ["Asha Traders"], "made_up": "Asha"}
		self.assertEqual(fields(fixed), ["company", "party", "made_up"])
		same_everywhere = {
			"company": "{{person.company}}",
			"party_type": "Customer",
			"range": "30, 60, 90",
			"ageing_based_on": "Due Date",
			"report_date": "2026-01-31",
		}
		self.assertEqual(fields(same_everywhere), [])
		# a question that fills a date may keep its default; one that names a party may not
		self.assertEqual(fields({"party": "{{ask.who}}", "report_date": "{{today-7}}"}, True), ["party"])

	def test_the_routine_counts_as_about_the_record_type_of_its_report(self):
		self.assertEqual(reach.doctypes_of([self.template_routine()]), ["ToDo"])
		self.assertEqual(reach.warnings([self.template_routine()], OTHER), [])

	# helpers

	def template_routine(self) -> dict:
		return {"title": "Due", "steps": [{"step": "erp.report", "params": self.step()[1]}]}


class TestReportTemplate(TemplateUseCase):
	"""A routine with a report goes from its maker to another person as a template."""

	REPORT = "Accounts Receivable Summary"

	def prepare(self) -> None:
		steps = [
			{
				"step_no": 1,
				"step": "erp.report",
				"out": "owed",
				"params_json": json.dumps(
					{
						"report": self.REPORT,
						"filters": {"company": "{{person.company}}", "range": "30, 60, 90, 120"},
						"fields": ["party", "outstanding"],
						"order_by": "outstanding desc",
						"limit": 20,
					}
				),
			},
			{
				"step_no": 2,
				"step": "notify.owner",
				"params_json": json.dumps({"template": "{count} owe us", "input_from": "owed.rows"}),
			},
		]
		frappe.db.set_value(
			"Jarvis User Agent",
			frappe.db.get_value("Jarvis Routine", self.routine_name, "agent"),
			"tools_json",
			json.dumps([*json.loads(TOOLS), "run_report"]),
		)
		with _as(OWNER), write_scope():
			doc = frappe.get_doc("Jarvis Routine", self.routine_name)
			doc.set("steps", steps)
			doc.save(ignore_permissions=True)
		self.finish_run(self.routine_name)

	def test_a_person_with_the_right_gets_the_step_and_one_without_is_told_early(self):
		self.share()
		[step, _tell] = self.snapshot()["routines"][0]["steps"]
		self.assertEqual(step["params"]["report"], self.REPORT)
		with _as(OTHER):
			warned = api.get_template(self.row.name)["data"]["warnings"]
		self.assertTrue(any(self.REPORT in line for line in warned), warned)
		with patch.object(modules, "shipped_roles", return_value={self.tid: ["Accounts User"]}):
			refused = self.tool("propose_agent", user=OTHER, **self.make_args())
			self.assertIn("Ask your admin for this role: Accounts User.", refused["problems"])
			self.assertIn(self.REPORT, json.dumps(refused))
			answer = self.park("save_agent", self.make_args(), user=OTHER)[0]
			self.assertFalse(answer["ok"])
			self.assertIn("Ask your admin for this role: Accounts User.", json.dumps(answer))
		# A card commits, so the role is taken back by hand.
		self.addCleanup(lambda: frappe.get_doc("User", OTHER).remove_roles("Accounts User"))
		frappe.get_doc("User", OTHER).add_roles("Accounts User")
		card, _sealed, _token = self.parked("save_agent", self.make_args(), user=OTHER)
		self.assertIn("Run the report", json.dumps(card))


for _name in [n for n in dir(_Base) if n.startswith("test_")]:
	# Only the fixtures of the base are reused.
	setattr(TestReportStep, _name, None)
