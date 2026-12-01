"""An agent never reads or changes Jarvis's own records through the generic tools (Amendments 25).

The owner's live test, 2026-12-01: asked "list my routines?", the agent called ``get_list`` on
``Jarvis Routine`` and listed a routine of another agent of the same person. Every call here goes
through the real gate (``api._run_tool``) in a real thread of the agent. No model is called.
"""

from __future__ import annotations

import json
from unittest.mock import patch

import frappe

from jarvis import api
from jarvis.agents import routine_store, self_routines
from jarvis.api import dispatch
from jarvis.chat import user_agents
from jarvis.exceptions import PermissionDeniedError
from jarvis.tests._user_agent_helpers import DOCTYPE, OWNER, _as
from jarvis.tests.test_agents_abilities import AbilityCase
from jarvis.tools import _agent_run_ctx, _level_methods, _own_records

CHANGE = user_agents.LEVEL_CHANGE
ROUTINE = "Jarvis Routine"
OTHERS_TITLE = "Monday overdue invoice reminders"
JARVIS = ("Jarvis Routine", "Jarvis User Agent", "Jarvis Chat Message")
CORE = {
	"get_schema": lambda dt: {"doctype": dt},
	"get_list": lambda dt: {"doctype": dt, "fields": ["name", "title"]},
	"get_doc": lambda dt: {"doctype": dt, "name": "x"},
	"query": lambda dt: {"spec": {"from": dt, "select": ["name"]}},
	"create_doc": lambda dt: {"doctype": dt, "values": {"title": "x"}},
	"update_doc": lambda dt: {"doctype": dt, "name": "x", "changes": {"title": "y"}},
	"delete_doc": lambda dt: {"doctype": dt, "name": "x"},
	"submit_doc": lambda dt: {"doctype": dt, "name": "x"},
	"cancel_doc": lambda dt: {"doctype": dt, "name": "x"},
	"run_method": lambda dt: {"method": "frappe.client.get_list", "args": {"doctype": dt}},
}


class OwnRecordsCase(AbilityCase):
	def setUp(self):
		super().setUp()
		self.agent_a = self.level_agent(CHANGE, agent_name="Sales Helper")
		self.agent_b = self.level_agent(CHANGE, agent_name="Customers Follow Up")
		self.mine = self.routine(self.agent_a, "Daily sales summary")
		self.others = self.routine(self.agent_b, OTHERS_TITLE)

	def routine(self, agent, title) -> str:
		step = {
			"step_no": 1,
			"step": "erp.list",
			"params_json": json.dumps({"doctype": "ToDo", "fields": ["name"], "limit": 5}),
			"out": "todos",
			"label": "Find to dos",
		}
		fields = {"agent": agent.name, "title": title, "steps": [step], "trigger_type": "schedule"}
		return routine_store.save_routine({**fields, "cron": "0 8 * * *"}, owner=OWNER)

	def thread(self, agent):
		row = frappe.db.get_value(DOCTYPE, agent.name, "*", as_dict=True)
		with _as(OWNER):
			conv = user_agents.open_conversation(row)
		_agent_run_ctx.set_session_key(frappe.db.get_value("Jarvis Conversation", conv, "session_key"))
		return conv

	def call(self, tool, args, conv=None):
		with _as(OWNER):
			return api._run_tool(tool, dict(args), conversation=conv)

	def refused_with(self, result, sentence):
		self.assertFalse(result["ok"], result)
		self.assertEqual(result["error"]["message"], sentence)
		text = json.dumps(result)
		for leak in (self.mine, self.others, OTHERS_TITLE, "Daily sales summary"):
			self.assertNotIn(leak, text)

	def child_table(self) -> str:
		rows = frappe.get_all(
			"DocType",
			filters={"module": "Jarvis", "istable": 1, "name": ["not like", "Jarvis Routine%"]},
			pluck="name",
			limit=1,
		)
		self.assertTrue(rows, "the premise: a Jarvis child table that is not a routine's")
		return rows[0]


class TestAgentSession(OwnRecordsCase):
	def test_every_core_tool_refuses_jarvis_records_in_the_right_words(self):
		conv = self.thread(self.agent_a)
		for tool, make in CORE.items():
			for doctype in JARVIS + (self.child_table(), "Jarvis Routine Step"):
				sentence = (
					_own_records.ROUTINES_REFUSED
					if doctype.startswith("Jarvis Routine")
					else _own_records.OTHER_REFUSED
				)
				with self.subTest(tool=tool, doctype=doctype):
					self.refused_with(self.call(tool, make(doctype), conv), sentence)

	def test_the_report_tools_refuse_a_jarvis_report(self):
		conv = self.thread(self.agent_a)
		for tool in ("run_report", "get_report_filters"):
			with self.subTest(tool=tool):
				r = self.call(tool, {"report_name": "Jarvis User Activity"}, conv)
				self.refused_with(r, _own_records.OTHER_REFUSED)

	def test_a_run_method_on_a_document_and_a_json_argument_are_judged_too(self):
		conv = self.thread(self.agent_a)
		for args in (
			{"method": "save", "doctype": ROUTINE, "name": self.others},
			{"method": "frappe.client.get_list", "args": json.dumps({"doctype": ROUTINE})},
		):
			self.refused_with(self.call("run_method", args, conv), _own_records.ROUTINES_REFUSED)

	def test_a_query_that_joins_or_sub_selects_a_jarvis_table_is_refused(self):
		conv = self.thread(self.agent_a)
		join = {
			"from": "ToDo",
			"alias": "t",
			"joins": [{"type": "left", "doctype": ROUTINE, "alias": "r", "on": {"r.name": "t.name"}}],
			"select": ["t.name", "r.title"],
		}
		sub = {
			"from": "ToDo",
			"alias": "t",
			"select": ["t.name"],
			"where": [{"op": "exists", "value": {"from": "Jarvis User Agent", "select": ["name"]}}],
		}
		for spec in (join, sub):
			self.refused_with(
				self.call("query", {"spec": spec}, conv),
				_own_records.ROUTINES_REFUSED if spec is join else _own_records.OTHER_REFUSED,
			)

	def test_a_filter_naming_a_jarvis_type_is_refused(self):
		conv = self.thread(self.agent_a)
		args = {"doctype": "ToDo", "filters": [[ROUTINE, "title", "like", "%"]]}
		self.refused_with(self.call("get_list", args, conv), _own_records.ROUTINES_REFUSED)

	def test_erp_record_types_still_work_and_so_does_the_case_of_a_name(self):
		conv = self.thread(self.agent_a)
		self.assertTrue(self.call("get_list", {"doctype": "ToDo", "fields": ["name"]}, conv)["ok"])
		self.assertTrue(self.call("get_schema", {"doctype": "ToDo"}, conv)["ok"])
		r = self.call("get_list", {"doctype": " jarvis routine ", "fields": ["name"]}, conv)
		self.refused_with(r, _own_records.ROUTINES_REFUSED)

	def test_a_confirmed_card_is_checked_again_without_a_session_key(self):
		conv = self.thread(self.agent_a)
		_agent_run_ctx.clear_session_key()  # a human click carries no agent session
		with _as(OWNER):
			r = api.dispatch_confirmed(
				"update_doc",
				{"doctype": ROUTINE, "name": self.mine, "changes": {"title": "Renamed"}},
				conversation=conv,
			)
		self.refused_with(r, _own_records.ROUTINES_REFUSED)
		self.assertEqual(frappe.db.get_value(ROUTINE, self.mine, "title"), "Daily sales summary")

	def test_dispatch_itself_refuses_so_no_other_path_gets_round_the_gate(self):
		self.thread(self.agent_a)
		with _as(OWNER), self.assertRaises(PermissionDeniedError) as ctx:
			dispatch("get_list", {"doctype": ROUTINE, "fields": ["name"]})
		self.assertEqual(str(ctx.exception), _own_records.ROUTINES_REFUSED)


class TestOtherSessions(OwnRecordsCase):
	def test_the_root_chat_is_unchanged(self):
		_agent_run_ctx.clear_session_key()
		args = {"doctype": ROUTINE, "fields": ["name"], "filters": {"name": self.others}}
		self.assertIsNone(_own_records.refusal("get_list", args))
		with _as("Administrator"):
			rows = dispatch("get_list", args)
		self.assertIn(self.others, json.dumps(rows, default=str))

	def test_a_routine_run_reads_erp_data_and_not_jarvis_tables(self):
		frappe.flags.in_agent_routine = True
		frappe.flags.agent_routine_agent = self.agent_a.name
		self.assertIsNotNone(_own_records.refusal("get_list", {"doctype": ROUTINE}))
		self.assertIsNone(_own_records.refusal("get_list", {"doctype": "ToDo", "fields": ["name"]}))
		with _as(OWNER):
			dispatch("get_list", {"doctype": "ToDo", "fields": ["name"]})  # no refusal raised


class TestTheTypesAreDecidedByModule(OwnRecordsCase):
	def test_the_set_holds_jarvis_types_and_children_and_no_erp_type(self):
		mine = _own_records.own_types()
		for name in (*JARVIS, "Jarvis Routine Step", self.child_table()):
			self.assertIn(name.casefold(), mine)
		for name in ("ToDo", "Sales Invoice", "Note"):
			self.assertNotIn(name.casefold(), mine)
		by_module = set(
			n.casefold() for n in frappe.get_all("DocType", filters={"module": "Jarvis"}, pluck="name")
		)
		self.assertEqual(mine, frozenset(by_module))


class TestTheOwnersCase(OwnRecordsCase):
	def test_the_routine_list_of_one_agent_never_shows_the_routine_of_another(self):
		conv = self.thread(self.agent_a)
		r = self.call("propose_routine", {"action": "list"}, conv)
		self.assertTrue(r["ok"], r)
		self.assertEqual([e["routine"] for e in r["data"]["routines"]], [self.mine])
		self.assertNotIn(OTHERS_TITLE, json.dumps(r))
		with _as(OWNER):
			titles = [e["title"] for e in self_routines.list_routines(self.agent_b.name, OWNER)]
		self.assertEqual(titles, [OTHERS_TITLE])


class TestReportsByAnyDoor(OwnRecordsCase):
	REPORT = "Jarvis User Activity"

	def test_a_jarvis_report_is_refused_whatever_tool_or_depth_names_it(self):
		conv = self.thread(self.agent_a)
		cases = (
			("export_query", {"report_name": self.REPORT}),
			("report_pdf", {"report_name": self.REPORT}),
			("run_method", {"method": "frappe.desk.query_report.run", "args": {"report_name": self.REPORT}}),
			(
				"run_method",
				{
					"method": "frappe.desk.query_report.export_query",
					"args": json.dumps({"report_name": self.REPORT, "file_format_type": "CSV"}),
				},
			),
			("summarize_dataset", {"rows": [], "columns": [{"report": self.REPORT}]}),
		)
		for tool, args in cases:
			with self.subTest(tool=tool, args=args):
				self.refused_with(self.call(tool, args, conv), _own_records.OTHER_REFUSED)

	def test_a_prepared_report_is_judged_by_the_report_it_holds(self):
		conv = self.thread(self.agent_a)
		with _as("Administrator"):
			prepared = frappe.get_doc(
				{"doctype": "Prepared Report", "report_name": self.REPORT, "status": "Completed"}
			).insert(ignore_permissions=True)
		self.addCleanup(lambda: frappe.delete_doc("Prepared Report", prepared.name, force=True))
		r = self.call("query_report", {"prepared_report": prepared.name}, conv)
		self.refused_with(r, _own_records.OTHER_REFUSED)

	def test_an_erp_report_name_is_not_refused(self):
		self.thread(self.agent_a)
		self.assertIsNone(_own_records.refusal("run_report", {"report_name": "General Ledger"}))

	def test_a_level_agent_cannot_run_method_a_report_path_at_all(self):
		for path in ("frappe.desk.query_report.run", "frappe.desk.query_report.export_query"):
			self.assertEqual(_level_methods.canonical(path), "")
			self.assertNotIn(path, _level_methods.LEVEL_METHODS)
			self.assertEqual(_level_methods.refusal({"method": path}, CHANGE), user_agents.NOT_SET_UP, path)


class TestWhatComesBack(OwnRecordsCase):
	def test_linked_groups_of_jarvis_types_are_dropped_from_the_answer(self):
		self.thread(self.agent_a)
		with _as(OWNER):
			todo = frappe.get_doc({"doctype": "ToDo", "description": "own rows"}).insert()
		self.addCleanup(lambda: frappe.delete_doc("ToDo", todo.name, force=True, ignore_permissions=True))
		linked = {
			"Jarvis Routine": [{"name": self.others}],
			"Jarvis Chat Message": [{"name": "m1"}],
			"Note": [{"name": "n1"}],
		}
		with _as(OWNER), patch("frappe.desk.form.linked_with.get", return_value=linked):
			out = dispatch("get_linked_docs", {"doctype": "ToDo", "name": todo.name})
		self.assertEqual(out["linked"], {"Note": [{"name": "n1"}]})

	def test_submitted_links_resolve_links_query_report_and_run_method_drop_jarvis_rows(self):
		self.thread(self.agent_a)
		keep = {"doctype": "Sales Order", "name": "SO-1"}
		own = {"doctype": "Jarvis Routine", "name": self.others}
		child = {"parenttype": "Jarvis User Agent", "name": "c1"}
		for tool, shape in (
			("get_submitted_linked_docs", lambda rows: {"linked": rows}),
			("resolve_links", lambda rows: {"matches": rows}),
			("query_report", lambda rows: {"result": rows}),
			("run_method", lambda rows: {"message": {"results": rows}}),
		):
			with self.subTest(tool=tool):
				out = _own_records.scrub(tool, shape([keep, own, child]))
				self.assertNotIn(self.others, json.dumps(out))
				self.assertNotIn("c1", json.dumps(out))
				self.assertIn("SO-1", json.dumps(out))

	def test_the_root_chat_and_other_tools_get_their_answer_whole(self):
		rows = {"linked": {"Jarvis Routine": [{"name": self.others}]}}
		_agent_run_ctx.clear_session_key()
		self.assertEqual(_own_records.scrub("get_linked_docs", rows), rows)
		self.thread(self.agent_a)
		self.assertEqual(_own_records.scrub("get_list", rows), rows)

	def test_the_doctypes_list_of_the_access_tool_is_judged(self):
		self.thread(self.agent_a)
		self.assertEqual(
			_own_records.refusal("get_my_access", {"doctypes": ["ToDo", "Jarvis User Agent"]}),
			_own_records.OTHER_REFUSED,
		)


class TestConfirmedCardScrub(OwnRecordsCase):
	"""A confirmed card has no session key: once its caller marks the request, the answer
	scrub acts like in the agent's own call."""

	def tearDown(self):
		frappe.flags.pop(_own_records.CONFIRM_FLAG, None)

	def test_marked_confirm_scrubs_the_answer(self):
		answer = {"Jarvis Routine": [{"name": "x"}], "ToDo": [{"name": "t"}]}
		self.assertEqual(_own_records.scrub("run_method", dict(answer)), answer)
		_own_records.mark_agent_confirm()
		self.assertEqual(_own_records.scrub("run_method", dict(answer)), {"ToDo": [{"name": "t"}]})
