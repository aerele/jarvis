"""Routine engine, wave 1 (track B): switch off after failed runs (BASE-4), token use of
think steps (BASE-5), placeholders and ``check.exists`` (STEP-1), ready calculations (STEP-4), action routine writes:
chained writes, item rows and upsert (STEP-2).

Same set-up as ``test_agents_runner``: the job's commit, the enqueue and the backoff sleep
are patched, so nothing here commits or waits."""

from __future__ import annotations

import copy
import json
import time
from decimal import Decimal
from unittest.mock import patch

import frappe

from jarvis.agents import (
	calculations,
	checks,
	date_forms,
	door,
	routine_store,
	runner,
	step_registry,
	templates,
)
from jarvis.agents.site_templates import strip
from jarvis.agents.stacks import lint
from jarvis.agents.steps import flow, placeholders, plan, think
from jarvis.chat import approvals_api, plugin_routes, usage
from jarvis.tests._user_agent_helpers import OTHER, OWNER, UserAgentCase, _as
from jarvis.tests.test_agents_runner import MAIL, MODEL, OPPS, _mail, model_route

RUN = "Jarvis Routine Run"
ROUTINE = "Jarvis Routine"
NOTE = "Notification Log"
TOOLS = '["get_list", "get_doc", "create_doc", "update_doc", "send_email"]'


class EngineCase(UserAgentCase):
	"""Shared set-up for the engine tests (no test of its own)."""

	def setUp(self):
		super().setUp()
		self._start(patch("jarvis.chat.user_agent_scheduler.entitlement_code", return_value=None))
		self.commit = self._start(patch("jarvis.agents.runner._commit"))
		self.enqueue = self._start(patch("jarvis.agents.runner._enqueue"))
		self.sleep = self._start(patch("jarvis.agents.runner._sleep"))
		self.agent = self.make_agent(tools_json=TOOLS, schedule_prompt="")
		keys = [door.budget_key(self.agent.name, user) for user in (OWNER, OTHER)]
		self.addCleanup(lambda: frappe.cache.delete(*keys))
		frappe.cache.delete(*keys)
		self.marker = f"afe-{frappe.generate_hash(length=8)}"

	def tearDown(self):
		frappe.set_user("Administrator")
		super().tearDown()

	def routine(self, *steps, owner=OWNER, **values) -> str:
		rows = [
			{
				"step_no": i + 1,
				"step": step[0],
				"params_json": json.dumps(step[1]),
				"out": step[2] if len(step) > 2 else "",
				"label": f"Step {i + 1}",
			}
			for i, step in enumerate(steps)
		]
		fields = {"agent": self.agent.name, "title": f"AF {self.marker}", "steps": rows, **values}
		return routine_store.save_routine(fields, owner=owner)

	def run_now(self, routine, user=OWNER, **kw) -> str:
		name = runner.start(routine, trigger=kw.pop("trigger", "manual"), run_user=user, **kw)
		runner.execute(name)
		return name

	def run_row(self, name):
		return frappe.db.get_value(RUN, name, "*", as_dict=True)

	def notes(self, like: str) -> list:
		return frappe.get_all(
			NOTE,
			filters={"for_user": OWNER, "subject": ["like", like]},
			fields=["subject", "email_content", "document_type", "document_name"],
		)


def _failing_step():
	# OWNER may not read Item Price: the step fails with permission_denied.
	return ("erp.list", {"doctype": "Item Price", "fields": ["name"]}, "prices")


class TestSwitchOffAfterFailures(EngineCase):
	"""BASE-4 (M-114): 3 failed runs in a row switch the routine off and tell the owner."""

	def good_step(self):
		return ("erp.list", {"doctype": "ToDo", "fields": ["name"], "limit": 1}, "todos")

	def enabled(self, *steps) -> str:
		name = self.routine(*steps)
		routine_store.set_enabled(name, True, owner=OWNER)
		self.assertEqual(frappe.db.get_value(ROUTINE, name, "enabled"), 1)
		return name

	def test_three_failures_in_a_row_switch_it_off_with_one_notice(self):
		name = self.enabled(_failing_step())
		for expected in (1, 2):
			self.assertEqual(self.run_row(self.run_now(name)).status, "failed")
			row = frappe.db.get_value(ROUTINE, name, ["enabled", "failed_runs"], as_dict=True)
			self.assertEqual((row.enabled, row.failed_runs), (1, expected))
		self.run_now(name)
		row = frappe.db.get_value(ROUTINE, name, ["enabled", "failed_runs", "next_run_at"], as_dict=True)
		self.assertEqual((row.enabled, row.failed_runs, row.next_run_at), (0, 3, None))
		off = self.notes(f"%{self.marker} is off%")
		self.assertEqual(len(off), 1)
		self.assertIn("stopped after 3 failed runs", off[0].email_content)
		self.assertIn("Last error:", off[0].email_content)
		self.assertEqual((off[0].document_type, off[0].document_name), (ROUTINE, name))
		# The third failure sends the "is off" notice instead of a second "failed" one.
		self.assertEqual(len(self.notes(f"%{self.marker} failed%")), 2)

	def test_a_completed_run_starts_the_count_again(self):
		name = self.enabled(_failing_step())
		self.run_now(name)
		self.run_now(name)
		self.assertEqual(frappe.db.get_value(ROUTINE, name, "failed_runs"), 2)
		# The owner fixes the step (an edit, the routine stays on).
		step, params, out = self.good_step()
		rows = [
			{"step_no": 1, "step": step, "params_json": json.dumps(params), "out": out, "label": "Step 1"}
		]
		routine_store.save_routine({"steps": rows}, owner=OWNER, name=name)
		self.assertEqual(self.run_row(self.run_now(name)).status, "completed")
		self.assertEqual(frappe.db.get_value(ROUTINE, name, "failed_runs"), 0)
		self.assertEqual(frappe.db.get_value(ROUTINE, name, "enabled"), 1)

	def test_a_stopped_run_does_not_count(self):
		name = self.enabled(_failing_step())
		self.run_now(name)
		# A run that ends "stopped" (its budget, its time, a person) leaves the count alone.
		run = runner.start(name, trigger="manual", run_user=OWNER)
		runner._finish(run, "stopped", "The run used all its model calls, so it stopped.")
		self.assertEqual(self.run_row(run).status, "stopped")
		self.assertEqual(frappe.db.get_value(ROUTINE, name, "failed_runs"), 1)

	def test_turning_it_back_on_starts_the_count_at_zero(self):
		name = self.enabled(_failing_step())
		for _i in range(3):
			self.run_now(name)
		self.assertEqual(frappe.db.get_value(ROUTINE, name, "enabled"), 0)
		routine_store.set_enabled(name, True, owner=OWNER)
		row = frappe.db.get_value(ROUTINE, name, ["enabled", "failed_runs"], as_dict=True)
		self.assertEqual((row.enabled, row.failed_runs), (1, 0))
		# One more failure does not switch it off again at once.
		self.run_now(name)
		row = frappe.db.get_value(ROUTINE, name, ["enabled", "failed_runs"], as_dict=True)
		self.assertEqual((row.enabled, row.failed_runs), (1, 1))

	def test_a_routine_that_is_off_only_counts(self):
		name = self.routine(_failing_step())  # saved off; "Run now" still works
		for _i in range(4):
			self.run_now(name)
		row = frappe.db.get_value(ROUTINE, name, ["enabled", "failed_runs"], as_dict=True)
		self.assertEqual((row.enabled, row.failed_runs), (0, 4))
		self.assertEqual(self.notes(f"%{self.marker} is off%"), [])

	def test_the_count_is_a_server_field(self):
		name = self.routine(_failing_step())
		self.run_now(name)
		routine_store.save_routine({"failed_runs": 0, "title": f"AF {self.marker} 2"}, owner=OWNER, name=name)
		self.assertEqual(frappe.db.get_value(ROUTINE, name, "failed_runs"), 1)

	def test_a_count_error_never_blocks_the_end_of_a_run(self):
		name = self.enabled(_failing_step())
		real = frappe.db.get_value

		def broken(doctype, *args, **kwargs):
			if doctype == ROUTINE and kwargs.get("for_update"):
				raise RuntimeError("db down")
			return real(doctype, *args, **kwargs)

		run = runner.start(name, trigger="manual", run_user=OWNER)
		with patch.object(frappe.db, "get_value", side_effect=broken):
			runner.execute(run)
		self.assertEqual(self.run_row(run).status, "failed")
		self.assertEqual(frappe.db.get_value(ROUTINE, name, "enabled"), 1)


class TestRoutineTokenUsage(EngineCase):
	"""BASE-5 (M-115 Q14): a think step's model calls count toward the person's token caps."""

	def think_routine(self):
		params = {
			"prompt": "Write one short follow-up email per opportunity.",
			"input_from": "context.opps",
			"output_schema": MAIL,
			"validators": ["names_and_numbers_from_input"],
			"for_each": True,
		}
		return self.routine(("think.json", params, "mails"))

	def totals(self):
		usage.get_or_create_user_settings(OWNER)
		total = frappe.db.get_value(usage.USER_SETTINGS, {"user": OWNER}, "total_tokens") or 0
		per_model = frappe.db.sql(
			"""SELECT COALESCE(SUM(month_input_tokens + month_output_tokens), 0) FROM `tabJarvis User Model Usage`
			WHERE parent = %s AND model = %s AND month_key = %s""",
			(
				frappe.db.get_value(usage.USER_SETTINGS, {"user": OWNER}, "name"),
				MODEL["model"],
				usage.current_month_key(),
			),
		)[0][0]
		return int(total), int(per_model or 0)

	def test_a_think_step_counts_its_tokens(self):
		before_total, before_model = self.totals()
		reply = _mail(OPPS[0])
		fake, calls = model_route(reply)
		with patch("jarvis.triggers.llm_task_client._call_route", side_effect=fake):
			run = self.run_now(self.think_routine(), context={"opps": OPPS[:1]})
		self.assertEqual(self.run_row(run).status, "completed")
		args = calls[0]["args"]
		sent = (
			think._SYSTEM_CHARS
			+ len(args["prompt"])
			+ len(args["input"])
			+ len(json.dumps(args["schema"], separators=(",", ":")))
		)
		expected = think._estimate(sent) + think._estimate(len(json.dumps(reply, separators=(",", ":"))))
		after_total, after_model = self.totals()
		self.assertGreater(expected, 0)
		self.assertEqual(after_total - before_total, expected)
		self.assertEqual(after_model - before_model, expected)

	def test_counts_from_the_runtime_win_over_the_estimate(self):
		before_total, _model = self.totals()

		def fake(path, body, timeout):
			if path == plugin_routes.LLM_TASK_MODELS_PATH:
				return 200, json.dumps({"ok": True, "models": [MODEL]}).encode()
			details = {"json": _mail(OPPS[0]), **MODEL, "usage": {"input": 1234, "output": 56}}
			return 200, json.dumps({"ok": True, "result": {"content": [], "details": details}}).encode()

		with patch("jarvis.triggers.llm_task_client._call_route", side_effect=fake):
			self.run_now(self.think_routine(), context={"opps": OPPS[:1]})
		self.assertEqual(self.totals()[0] - before_total, 1290)

	def test_a_bad_answer_still_counts(self):
		before_total, _model = self.totals()
		bad = (500, b'{"ok": false, "error": {"message": "LLM JSON did not match schema: x"}}')
		fake, calls = model_route(bad, bad)
		with patch("jarvis.triggers.llm_task_client._call_route", side_effect=fake):
			run = self.run_now(self.think_routine(), context={"opps": OPPS[:1]})
		self.assertEqual(len(calls), 2)
		self.assertEqual(self.run_row(run).status, "completed")  # the item went to the exceptions
		self.assertGreater(self.totals()[0] - before_total, 0)

	def test_no_answer_from_the_route_counts_nothing(self):
		before_total, _model = self.totals()
		fake, _calls = model_route((502, b'{"ok": false, "error": {"message": "gateway down"}}'))
		with patch("jarvis.triggers.llm_task_client._call_route", side_effect=fake):
			self.run_now(self.think_routine(), context={"opps": OPPS[:1]})
		self.assertEqual(self.totals()[0] - before_total, 0)

	def test_an_accounting_error_never_fails_the_step(self):
		fake, _calls = model_route(_mail(OPPS[0]))
		with (
			patch("jarvis.triggers.llm_task_client._call_route", side_effect=fake),
			patch("jarvis.chat.usage.record_routine_usage", side_effect=RuntimeError("db down")),
		):
			run = self.run_now(self.think_routine(), context={"opps": OPPS[:1]})
		row = self.run_row(run)
		self.assertEqual(row.status, "completed")
		self.assertEqual(len(json.loads(row.state_json)["mails"]), 1)

	def test_record_routine_usage_ignores_nothing_and_strangers(self):
		self.assertFalse(usage.record_routine_usage(OWNER, 0, 0, MODEL["model"]))
		self.assertFalse(usage.record_routine_usage("", 10, 10))


class TestPlaceholders(EngineCase):
	"""STEP-1 (design 1f): one placeholder syntax; run-time values only in value positions,
	filled once per run."""

	def shape(self, *steps):
		rows = [
			{
				"step_no": i + 1,
				"step": s[0],
				"params_json": json.dumps(s[1]),
				"out": s[2] if len(s) > 2 else "",
			}
			for i, s in enumerate(steps)
		]
		step_registry.check_shape(rows)

	def todo_list(self, **params):
		return ("erp.list", {"doctype": "ToDo", "fields": ["name", "description"], **params}, "todos")

	def test_fill_ask_keeps_the_type_of_a_whole_value(self):
		node = {"filters": {"qty": ["<", "{{ask.threshold}}"]}, "prompt": "Below {{ ask.threshold }} units"}
		out = placeholders.fill_ask(node, {"threshold": 12})
		self.assertEqual(out, {"filters": {"qty": ["<", 12]}, "prompt": "Below 12 units"})
		self.assertEqual(placeholders.fill_ask("{{ask.missing}}", {}), "{{ask.missing}}")

	def test_templates_fill_the_new_and_the_old_form(self):
		template = {
			"title": "T",
			"questions": [{"key": "threshold", "text": "How many?", "default": 5, "min": 0, "max": 9}],
			"steps": [
				{
					"step": "erp.list",
					"params": {"a": "@threshold", "b": "{{ask.threshold}}", "c": "x {{ask.threshold}}"},
				}
			],
		}
		params = templates.render(template, {"threshold": 7})["steps"][0]["params"]
		self.assertEqual(params, {"a": 7, "b": 7, "c": "x 7"})

	def test_run_time_values_only_in_value_positions(self):
		allowed = [
			self.todo_list(filters={"date": ["<", "{{today}}"]}),
			self.todo_list(filters=[["date", "<", "{{today}}"]]),
			self.todo_list(filters={"allocated_to": "{{person.email}}"}),
		]
		for step in allowed:
			with self.subTest(step=step):
				self.shape(step)
		self.shape(
			self.todo_list(),
			(
				"notify.owner",
				{"template": "Hi {{person.first_name}}, {count} on {{today}}", "input_from": "todos"},
			),
		)
		self.shape(
			self.todo_list(),
			(
				"erp.create_draft",
				{
					"doctype": "ToDo",
					"values_from": "todos",
					"defaults": {"description": "By {{person.full_name}}"},
				},
			),
		)
		refused = [
			self.todo_list(doctype="{{person.company}}"),
			("erp.list", {"doctype": "ToDo", "fields": ["{{today}}"]}, "todos"),
			self.todo_list(filters={"{{person.company}}": "x"}),
			self.todo_list(filters={"date": ["{{today}}", "x"]}),
			self.todo_list(filters=[["{{today}}", "=", "x"]]),
			self.todo_list(order_by="{{today}}"),
		]
		for step in refused:
			with (
				self.subTest(step=step),
				self.assertRaisesRegex(frappe.ValidationError, "value filled at run time"),
			):
				self.shape(step)

	def test_a_target_never_comes_from_a_placeholder(self):
		write = (
			"erp.update",
			{
				"doctype": "ToDo",
				"values_from": "todos",
				"name": "{{person.email}}",
				"fields": ["description"],
			},
		)
		with self.assertRaisesRegex(frappe.ValidationError, "value filled at run time"):
			self.shape(self.todo_list(), write)

	def test_unknown_unanswered_and_settings_are_refused(self):
		cases = {
			"{{todya}}": "does not know",
			"{{person.password}}": "does not know",
			"{{ask.threshold}}": "still has the question",
			"{{settings.pack_size}}": "has no setting with that name",
		}
		for text, words in cases.items():
			with self.subTest(text=text), self.assertRaisesRegex(frappe.ValidationError, words):
				self.shape(self.todo_list(filters={"description": text}))
		# Text in double braces that is not a name (a sample in a prompt) stays text.
		self.shape(self.todo_list(filters={"description": "{{ not a name }}"}))

	def test_fill_run_fills_once_and_rechecks_fixed_values(self):
		rows = [
			{
				"step_no": 1,
				"step": "erp.create_draft",
				"params_json": json.dumps(
					{
						"doctype": "ToDo",
						"values_from": "context",
						"defaults": {"description": "{{person.full_name}}"},
					}
				),
			}
		]
		with patch(
			"jarvis.agents.steps.placeholders.run_values",
			return_value={"today": "2026-12-06", "person.full_name": "<script>"},
		):
			filled = placeholders.fill_run(rows, OWNER)
		self.assertEqual(json.loads(filled[0]["params_json"])["defaults"]["description"], "<script>")
		with self.assertRaisesRegex(frappe.ValidationError, "with < or >"):
			step_registry.check_filled(filled)

	def test_the_run_keeps_the_values_of_its_start(self):
		"""Ask me first: the card shows today's date; an answer the next day writes that date."""
		with _as(OWNER):
			frappe.get_doc({"doctype": "ToDo", "description": f"{self.marker} source"}).insert()
		name = self.routine(
			self.todo_list(filters={"description": ["like", f"{self.marker} source%"]}),
			(
				"erp.create_draft",
				{
					"doctype": "ToDo",
					"values_from": "todos",
					"defaults": {"description": f"{self.marker} made {{{{today}}}} by {{{{person.email}}}}"},
				},
			),
			ask_first=1,
		)
		with patch("frappe.utils.today", return_value="2026-12-06"):
			run = self.run_now(name)
		row = self.run_row(run)
		self.assertEqual(row.status, "waiting_approval")
		self.assertIn(
			"2026-12-06", frappe.db.get_value("Jarvis Approval Request", row.approval_request, "context_md")
		)
		steps = json.loads(row.state_json)["__steps__"]
		self.assertNotIn("{{", json.dumps(steps))
		self.assertIn(
			"{{today}}",
			frappe.db.get_value("Jarvis Routine Step", {"parent": name, "step_no": 2}, "params_json"),
		)
		with _as(OWNER):
			approvals_api.decide(row.approval_request, "Approve", 1)
		with patch("frappe.utils.today", return_value="2026-12-07"):
			runner.resume(run, OWNER)
		self.assertEqual(self.run_row(run).status, "completed")
		made = frappe.get_all(
			"ToDo", filters={"description": ["like", f"{self.marker} made%"]}, pluck="description"
		)
		self.assertEqual(made, [f"{self.marker} made 2026-12-06 by {OWNER}"])


class TestCheckExists(EngineCase):
	"""STEP-1 (design 1d): skip or keep each item when a matching record exists."""

	def blocker(self, description, status="Open", user=OWNER):
		with _as(user):
			return (
				frappe.get_doc({"doctype": "ToDo", "description": description, "status": status})
				.insert()
				.name
			)

	def exists_step(self, **over):
		params = {
			"input_from": "context.items",
			"doctype": "ToDo",
			"match_from": {"description": "customer"},
			**over,
		}
		return ("check.exists", params, "clear")

	def run_items(self, items, *extra, **step):
		name = self.routine(self.exists_step(**step), *extra)
		run = self.run_now(name, context={"items": items})
		return self.run_row(run)

	def test_skips_an_item_that_has_a_record(self):
		a, b = f"{self.marker} A", f"{self.marker} B"
		self.blocker(a)
		row = self.run_items([{"customer": a}, {"customer": b}, {"other": 1}])
		self.assertEqual(row.status, "completed")
		self.assertEqual(json.loads(row.state_json)["clear"], [{"customer": b}, {"other": 1}])
		(skipped,) = json.loads(row.exceptions_json)
		self.assertEqual((skipped["item"], skipped["code"]), (0, "skipped"))
		self.assertIn("exists", skipped["errors"][0])

	def test_keep_keeps_only_items_that_have_a_record(self):
		a, b = f"{self.marker} A", f"{self.marker} B"
		self.blocker(a)
		row = self.run_items([{"customer": a}, {"customer": b}, {}], when_found="keep")
		self.assertEqual(json.loads(row.state_json)["clear"], [{"customer": a}])
		self.assertEqual(len(json.loads(row.exceptions_json)), 2)

	def test_the_filters_of_the_step_hold(self):
		a = f"{self.marker} A"
		self.blocker(a, status="Closed")
		row = self.run_items([{"customer": a}], filters={"status": ["in", ["Open"]]})
		self.assertEqual(json.loads(row.state_json)["clear"], [{"customer": a}])

	def test_several_pairs_match_together_not_field_by_field(self):
		a, b = f"{self.marker} A", f"{self.marker} B"
		self.blocker(a, status="Closed")
		self.blocker(b, status="Open")
		items = [{"customer": a, "state": "Open"}, {"customer": b, "state": "Open"}]
		row = self.run_items(items, match_from={"description": "customer", "status": "state"})
		# (A, Open) has no record even though A and Open each appear.
		self.assertEqual(json.loads(row.state_json)["clear"], [items[0]])

	def test_reads_as_the_run_person(self):
		a = f"{self.marker} A"
		self.blocker(a, user=OTHER)  # OWNER cannot see OTHER's own ToDo
		row = self.run_items([{"customer": a}])
		self.assertEqual(json.loads(row.state_json)["clear"], [{"customer": a}])

	def test_a_read_that_may_be_cut_fails_the_step(self):
		a, b = f"{self.marker} A", f"{self.marker} B"
		self.blocker(a)
		self.blocker(b)
		with patch.object(flow, "EXISTS_PAGE", 1), patch.object(flow, "EXISTS_MAX_PAGES", 1):
			row = self.run_items([{"customer": a}, {"customer": b}])
		self.assertEqual(row.status, "failed")
		self.assertIn("too many ToDo records to check", row.error)

	def test_lineage_passes_through_to_a_write(self):
		with _as(OWNER):
			first, _second = (
				frappe.get_doc({"doctype": "ToDo", "description": f"{self.marker} source {n}"}).insert().name
				for n in (1, 2)
			)
			# A note on the first source: that one is skipped.
			frappe.get_doc(
				{
					"doctype": "ToDo",
					"description": f"{self.marker} note",
					"reference_type": "ToDo",
					"reference_name": first,
				}
			).insert()
		name = self.routine(
			(
				"erp.list",
				{
					"doctype": "ToDo",
					"fields": ["name", "description"],
					"filters": {"description": ["like", f"{self.marker} source%"]},
				},
				"todos",
			),
			(
				"check.exists",
				{"input_from": "todos", "doctype": "ToDo", "match_from": {"reference_name": "name"}},
				"clear",
			),
			(
				"erp.update",
				{
					"doctype": "ToDo",
					"values_from": "clear",
					"name_from": "name",
					"defaults": {"status": "Closed"},
				},
			),
		)
		row = self.run_row(self.run_now(name))
		self.assertEqual(row.status, "completed")
		closed = frappe.get_all(
			"ToDo",
			filters={"description": ["like", f"{self.marker} source%"], "status": "Closed"},
			pluck="name",
		)
		self.assertEqual(len(closed), 1)
		self.assertNotIn(first, closed)

	def test_save_refusals(self):
		cases = [
			(self.exists_step(match_from={}), "must match 1 to 3"),
			(self.exists_step(match_from={"no_such_field": "customer"}), "has no field"),
			(self.exists_step(match_from={"description": "bad key!"}), "bad item key"),
			(
				self.exists_step(doctype="DocField", match_from={"fieldname": "customer"}),
				"table inside another",
			),
			(self.exists_step(when_found="update"), "wrong setting"),
			(("check.exists", {"input_from": "context.items", "doctype": "ToDo"}, "clear"), "wrong setting"),
		]
		for step, words in cases:
			with self.subTest(step=step), self.assertRaisesRegex(frappe.ValidationError, words):
				self.routine(step)

	def test_an_item_key_the_items_do_not_have_is_refused(self):
		todos = ("erp.list", {"doctype": "ToDo", "fields": ["name", "description"]}, "todos")
		step = (
			"check.exists",
			{"input_from": "todos", "doctype": "ToDo", "match_from": {"description": "customer"}},
			"c",
		)
		with self.assertRaisesRegex(frappe.ValidationError, "does not give customer"):
			self.routine(todos, step)


class TestCalculations(UserAgentCase):
	"""STEP-4 (M-125): each ready calculation with its worked example."""

	def test_round_up_to_pack(self):
		self.assertEqual(calculations.round_up_to_pack(12, 5), 15)
		self.assertEqual(calculations.round_up_to_pack(15, 5), 15)
		self.assertEqual(calculations.round_up_to_pack(0, 5), 0)
		self.assertEqual(calculations.round_up_to_pack(-3, 5), 0)
		self.assertEqual(calculations.round_up_to_pack("1,201", 100), 1300)
		# Decimal, not float: 0.3 / 0.1 is 3 packs, never 4.
		self.assertEqual(calculations.round_up_to_pack(0.3, 0.1), 0.3)
		for bad in (0, -1, "x", None, True):
			with self.subTest(pack=bad), self.assertRaises(calculations.Unanswerable):
				calculations.round_up_to_pack(12, bad)

	def test_reorder_qty(self):
		self.assertEqual(calculations.reorder_qty(50, 12, 5), 40)
		self.assertEqual(calculations.reorder_qty(50, 12), 38)
		self.assertEqual(calculations.reorder_qty(10, 12, 5), 0)
		with self.assertRaises(calculations.Unanswerable):
			calculations.reorder_qty("lots", 12)

	def test_total_per(self):
		items = [
			{"customer": "Asha", "due": 100},
			{"customer": "Ravi", "due": 30},
			{"customer": "Asha", "due": "50.5"},
			{"customer": "Ravi", "due": None},
			{"due": 7},
		]
		self.assertEqual(
			calculations.total_per(items, "customer", "due", "total"),
			[{"customer": "Asha", "total": 150.5}, {"customer": "Ravi", "total": 30}],
		)

	def test_days_overdue(self):
		self.assertEqual(calculations.days_overdue("2026-12-01", "2026-12-06"), 5)
		self.assertEqual(calculations.days_overdue("2026-12-09", "2026-12-06"), 0)
		with self.assertRaises(calculations.Unanswerable):
			calculations.days_overdue("soon", "2026-12-06")
		with self.assertRaises(calculations.Unanswerable):
			calculations.days_overdue(None)

	def test_percent_change(self):
		self.assertEqual(calculations.percent_change(80, 100), 25.0)
		self.assertEqual(calculations.percent_change(100, 80), -20.0)
		self.assertEqual(calculations.percent_change(-50, -25), 50.0)
		with self.assertRaises(calculations.Unanswerable):
			calculations.percent_change(0, 10)

	def test_the_list_is_the_design_list_and_the_calculations_added_since(self):
		self.assertEqual(
			set(calculations.CALCULATIONS),
			{
				"reorder_qty",
				"round_up_to_pack",
				"total_per",
				"days_overdue",
				"percent_change",
				"match_items_by_code",
				# routine app steps, slice 2: the text match (test_agents_match_and_trust)
				"match_customer",
				"match_supplier",
				"match_rows_to_items",
				# lane H1: two sums, a join, a credit check and the five record lookups
				"group_sum",
				"ageing_buckets",
				"join_rows",
				"credit_check",
				"match_purchase_order",
				"match_sales_invoice",
				"match_purchase_invoice",
				"match_project",
				"match_user",
			},
		)
		for row in calculations.describe():
			self.assertTrue(row["sentence"] and row["example"], row["name"])


class TestCodeMethodStep(EngineCase):
	"""STEP-4: the ``code.method`` step runs a ready calculation by name."""

	def calc(self, method, inputs, keep="answer", input_from="context.items", **params):
		return (
			"code.method",
			{"method": method, "input_from": input_from, "inputs": inputs, "keep": keep, **params},
			"calc",
		)

	def run_items(self, items, *steps, **values):
		"""Run with ``items`` given in the run's context. In a real routine a lookup's codes
		come from a fetch step: the context a caller sends is not read data (security review
		finding 4). These tests are about the calculations, so ``context.items`` is trusted
		here, and only here."""
		real = step_registry._from_read_data

		def trusted(rows, ref):
			return ref == "context.items" or real(rows, ref)

		with patch.object(step_registry, "_from_read_data", side_effect=trusted):
			run = self.run_now(self.routine(*steps, **values), context={"items": items})
		return self.run_row(run)

	def test_a_per_item_calculation_adds_one_key(self):
		row = self.run_items(
			[{"sku": "A", "short": 12}, {"sku": "B", "short": "x"}],
			self.calc("round_up_to_pack", {"qty": "short"}, keep="order_qty", settings={"pack_size": 5}),
		)
		self.assertEqual(row.status, "completed")
		self.assertEqual(json.loads(row.state_json)["calc"], [{"sku": "A", "short": 12, "order_qty": 15}])
		(bad,) = json.loads(row.exceptions_json)
		self.assertEqual(bad["item"], 1)
		self.assertIn("not a number", bad["errors"][0])

	def test_a_default_setting_is_used(self):
		row = self.run_items(
			[{"level": 50, "stock": 12}], self.calc("reorder_qty", {"level": "level", "stock": "stock"})
		)
		self.assertEqual(json.loads(row.state_json)["calc"][0]["answer"], 38)

	def test_total_per_makes_rows(self):
		row = self.run_items(
			[{"c": "Asha", "v": 100}, {"c": "Asha", "v": 50}],
			self.calc("total_per", {"key": "c", "value": "v"}, keep="total"),
		)
		self.assertEqual(json.loads(row.state_json)["calc"], [{"c": "Asha", "total": 150}])

	def lookup_read(self, found, has_more=False):
		calls = []

		def fake(tool, args):
			calls.append((tool, args))
			rows = [{"name": code, "item_code": code} for code in found if code in args["filters"][0][2]]
			return {"ok": True, "data": {"rows": rows, "coverage": {"has_more": has_more}}}

		return fake, calls

	def test_match_items_by_code(self):
		fake, calls = self.lookup_read(["SKU-1"])
		with patch("jarvis.agents.runner._read", side_effect=fake):
			row = self.run_items(
				[{"sku": "SKU-1"}, {"sku": "SKU-9"}, {}],
				self.calc("match_items_by_code", {"code": "sku"}, keep="item"),
			)
		self.assertEqual(row.status, "completed")
		((tool, args),) = calls
		self.assertEqual(
			(tool, args["doctype"], args["filters"]),
			("get_list", "Item", [["item_code", "in", ["SKU-1", "SKU-9"]]]),
		)
		state = json.loads(row.state_json)
		self.assertEqual(state["calc"], [{"sku": "SKU-1", "item": "SKU-1"}])
		self.assertEqual(state["__read__"]["calc"], [{"Item": ["SKU-1"]}])
		self.assertEqual(len(json.loads(row.exceptions_json)), 2)

	def test_a_lookup_that_may_be_cut_fails(self):
		fake, _calls = self.lookup_read(["SKU-1"], has_more=True)
		with patch("jarvis.agents.runner._read", side_effect=fake):
			row = self.run_items(
				[{"sku": "SKU-1"}], self.calc("match_items_by_code", {"code": "sku"}, keep="item")
			)
		self.assertEqual(row.status, "failed")

	def test_a_write_may_link_to_what_a_lookup_read(self):
		fake, _calls = self.lookup_read(["SKU-1"])
		write = (
			"erp.create_draft",
			{"doctype": "Item Price", "values_from": "calc", "fields": ["item_code"]},
		)
		with patch("jarvis.agents.runner._read", side_effect=fake):
			row = self.run_items(
				[{"sku": "SKU-1", "item_code": "SKU-1"}],
				self.calc("match_items_by_code", {"code": "sku"}, keep="item"),
				write,
				ask_first=1,
			)
		self.assertEqual(row.status, "waiting_approval")  # the Link check passed: one change
		# Without the lookup, the same Link names a record the routine never read.
		row = self.run_items(
			[{"item_code": "SKU-1"}],
			(
				"erp.create_draft",
				{"doctype": "Item Price", "values_from": "context.items", "fields": ["item_code"]},
			),
			ask_first=1,
		)
		self.assertEqual(row.status, "completed")
		self.assertIn("not a record this routine read", row.exceptions_json)

	def test_save_refusals(self):
		think = (
			"think.json",
			{
				"prompt": "Codes",
				"input_from": "context.items",
				"output_schema": {"type": "object", "properties": {"sku": {"type": "string"}}},
				"for_each": True,
				"validators": ["names_and_numbers_from_input"],
			},
			"codes",
		)
		cases = [
			((self.calc("no_such", {"qty": "q"}),), "does not have"),
			(
				(self.calc("round_up_to_pack", {"amount": "q"}, settings={"pack_size": 5}),),
				"needs these inputs",
			),
			((self.calc("round_up_to_pack", {"qty": "q"}),), "needs the setting pack_size"),
			((self.calc("round_up_to_pack", {"qty": "q"}, settings={"pack_size": 0}),), "more than 0"),
			((self.calc("round_up_to_pack", {"qty": "q"}, settings={"pack_size": "5"}),), "must be a number"),
			(
				(self.calc("round_up_to_pack", {"qty": "q"}, settings={"size": 5, "pack_size": 5}),),
				"no setting size",
			),
			((self.calc("days_overdue", {"due_date": "d"}, keep="name"),), "new key"),
			(
				(think, self.calc("match_items_by_code", {"code": "sku"}, input_from="codes")),
				"not codes a think step",
			),
			# What a caller sent (a webhook's or an app event's data) is not read data.
			(
				(self.calc("match_items_by_code", {"code": "sku"}, input_from="context.data"),),
				"codes the routine read",
			),
		]
		for steps, words in cases:
			with self.subTest(words=words), self.assertRaisesRegex(frappe.ValidationError, words):
				self.routine(*steps)

	def test_only_the_record_events_own_context_is_read_data(self):
		for ref, want in {
			"context.docname": True,
			"context.doctype": True,
			"context.data": False,
			"context.app": False,
			"context.items": False,
			"context": False,
		}.items():
			self.assertIs(step_registry._from_read_data([], ref), want, ref)

	def test_a_lookup_needs_the_get_list_tool(self):
		agent = self.make_agent(tools_json='["create_doc"]', schedule_prompt="", agent_name="No list")
		rows = [
			{
				"step_no": 1,
				"step": "code.method",
				"params_json": json.dumps(
					{
						"method": "match_items_by_code",
						"input_from": "context.docname",
						"inputs": {"code": "sku"},
						"keep": "item",
					}
				),
			}
		]
		with self.assertRaisesRegex(frappe.ValidationError, "get_list"):
			step_registry.check_steps(rows, agent=agent.name)
		rows[0]["params_json"] = json.dumps(
			{
				"method": "days_overdue",
				"input_from": "context.items",
				"inputs": {"due_date": "d"},
				"keep": "late",
			}
		)
		step_registry.check_steps(rows, agent=agent.name)  # a pure calculation calls no tool


SM_USER = "af-engine-sm@example.com"


class TestActionWrites(EngineCase):
	"""STEP-2 (M-121, design 1i-2 to 1i-4): chained writes, item rows and upsert, with every
	old guard still in place: the saved step, the Link check, "Ask me first", never twice."""

	def setUp(self):
		super().setUp()
		with _as(OWNER):
			self.sources = [
				frappe.get_doc({"doctype": "ToDo", "description": f"{self.marker} source {n}"}).insert().name
				for n in (1, 2)
			]
		self.writes = []
		real = runner._write

		def spy(tool, args, run, provenance="approval"):
			# As sent: the save adds ``doctype`` to each child row of the dict it is given.
			self.writes.append((tool, copy.deepcopy(args)))
			return real(tool, args, run, provenance)

		self._start(patch("jarvis.agents.runner._write", side_effect=spy))

	def todo_list(self):
		return (
			"erp.list",
			{
				"doctype": "ToDo",
				"fields": ["name", "description"],
				"filters": {"description": ["like", f"{self.marker} source%"]},
			},
			"todos",
		)

	def find(self, when_found="use", **over):
		params = {"doctype": "ToDo", "values_from": "todos", "key": {"description": "description"}, **over}
		if when_found:
			params["when_found"] = when_found
		return ("erp.upsert", params, "t")

	def child_note(self, **over):
		params = {
			"doctype": "ToDo",
			"values_from": "todos",
			"defaults": {"description": f"{self.marker} child", "reference_type": "ToDo"},
			"from_write": {"reference_name": "t.name"},
			**over,
		}
		return ("erp.create_draft", params, "kids")

	def children(self):
		return frappe.get_all(
			"ToDo",
			filters={"description": f"{self.marker} child"},
			fields=["name", "reference_name", "owner"],
			order_by="reference_name asc",
		)

	def approve(self, run, user=OWNER):
		request = self.run_row(run).approval_request
		with _as(user):
			return approvals_api.decide(request, "Approve", 1)

	# upsert

	def test_upsert_uses_a_found_record_and_changes_nothing(self):
		row = self.run_row(self.run_now(self.routine(self.todo_list(), self.find())))
		self.assertEqual(row.status, "completed")
		self.assertEqual(self.writes, [])
		state = json.loads(row.state_json)
		self.assertEqual({v["name"] for v in state["__chain__"]["t"].values()}, set(self.sources))
		self.assertEqual({v["made"] for v in state["__chain__"]["t"].values()}, {"found"})

	def test_upsert_creates_when_nothing_is_found(self):
		name = self.routine(
			self.todo_list(),
			(
				"erp.upsert",
				{
					"doctype": "ToDo",
					"values_from": "context.items",
					"key": {"description": "text"},
					"when_found": "use",
				},
				"t",
			),
		)
		row = self.run_row(self.run_now(name, context={"items": [{"text": f"{self.marker} new"}]}))
		self.assertEqual(row.status, "completed")
		(made,) = frappe.get_all("ToDo", filters={"description": f"{self.marker} new"}, pluck="name")
		self.assertEqual(
			json.loads(row.state_json)["__chain__"]["t"]["0"],
			{"doctype": "ToDo", "name": made, "made": "new"},
		)
		# A second run finds it and creates nothing.
		self.run_now(name, context={"items": [{"text": f"{self.marker} new"}]})
		self.assertEqual(frappe.db.count("ToDo", {"description": f"{self.marker} new"}), 1)

	def test_upsert_update_sets_only_its_fields(self):
		name = self.routine(
			self.todo_list(),
			self.find(when_found="update", defaults={"status": "Closed"}),
		)
		row = self.run_row(self.run_now(name))
		self.assertEqual(row.status, "completed")
		self.assertEqual({t for t, _a in self.writes}, {"update_doc"})
		self.assertEqual({frappe.db.get_value("ToDo", s, "status") for s in self.sources}, {"Closed"})

	def test_two_found_records_set_the_item_aside(self):
		with _as(OWNER):
			frappe.get_doc({"doctype": "ToDo", "description": f"{self.marker} source 1"}).insert()
		row = self.run_row(self.run_now(self.routine(self.todo_list(), self.find())))
		self.assertEqual(row.status, "completed")
		self.assertIn("2 ToDo records have", row.exceptions_json)

	def test_upsert_update_needs_a_key_the_routine_read(self):
		step = (
			"erp.upsert",
			{
				"doctype": "ToDo",
				"values_from": "context.items",
				"key": {"description": "text"},
				"when_found": "update",
				"defaults": {"status": "Closed"},
			},
			"t",
		)
		with self.assertRaisesRegex(frappe.ValidationError, "only when it finds it by fields"):
			self.routine(step)

	def test_a_create_is_refused_when_the_record_appeared_meanwhile(self):
		name = self.routine(
			(
				"erp.upsert",
				{"doctype": "ToDo", "values_from": "context.items", "key": {"description": "text"}},
				"t",
			),
			ask_first=1,
		)
		text = f"{self.marker} raced"
		run = self.run_now(name, context={"items": [{"text": text}]})
		self.assertEqual(self.run_row(run).status, "waiting_approval")
		with _as(OWNER):
			frappe.get_doc({"doctype": "ToDo", "description": text}).insert()
		self.approve(run)
		runner.resume(run, OWNER)
		self.assertEqual(frappe.db.count("ToDo", {"description": text}), 1)
		self.assertIn("exists now", self.run_row(run).exceptions_json)
		self.assertEqual(self.writes, [])

	# chained writes

	def test_a_chain_links_each_item_to_what_the_earlier_write_made(self):
		run = self.run_now(self.routine(self.todo_list(), self.find(), self.child_note()))
		self.assertEqual(self.run_row(run).status, "completed")
		kids = self.children()
		self.assertEqual(sorted(k.reference_name for k in kids), sorted(self.sources))
		self.assertEqual({k.owner for k in kids}, {OWNER})

	def test_ask_me_first_gates_the_whole_chain(self):
		run = self.run_now(self.routine(self.todo_list(), self.find(), self.child_note(), ask_first=1))
		row = self.run_row(run)
		self.assertEqual(row.status, "waiting_approval")
		self.assertEqual(self.writes, [])  # not one write before the answer
		card = frappe.db.get_value("Jarvis Approval Request", row.approval_request, "context_md")
		self.assertIn("the ToDo made for this item as t", card)
		self.assertEqual(self.children(), [])
		# Another person cannot answer it.
		with self.assertRaises(frappe.PermissionError):
			self.approve(run, user=OTHER)
		self.assertEqual(self.run_row(run).status, "waiting_approval")
		# A resume without an approved answer writes nothing.
		runner.resume(run, OWNER)
		self.assertEqual(self.writes, [])
		self.approve(run)
		runner.resume(run, OWNER)
		self.assertEqual(self.run_row(run).status, "completed")
		self.assertEqual(len(self.children()), 2)

	def test_ask_me_first_gates_an_upsert_update(self):
		run = self.run_now(
			self.routine(
				self.todo_list(), self.find(when_found="update", defaults={"status": "Closed"}), ask_first=1
			)
		)
		self.assertEqual(self.run_row(run).status, "waiting_approval")
		runner.resume(run, OWNER)
		self.assertEqual(self.writes, [])
		self.assertEqual({frappe.db.get_value("ToDo", s, "status") for s in self.sources}, {"Open"})
		self.approve(run)
		runner.resume(run, OWNER)
		self.assertEqual(self.run_row(run).status, "completed")
		self.assertEqual({frappe.db.get_value("ToDo", s, "status") for s in self.sources}, {"Closed"})

	def test_ask_me_first_gates_item_rows(self):
		agent = self.sm_agent()
		name = self.rows_routine(agent)
		frappe.db.set_value(ROUTINE, name, "ask_first", 1)
		first = f"Af{frappe.generate_hash(length=6)}"
		item = {"first_name": first, "emails": [{"email_id": f"{first}@example.com", "is_primary": 1}]}
		run = runner.start(name, trigger="manual", run_user=SM_USER, context={"items": [item]})
		runner.execute(run)
		self.assertEqual(self.run_row(run).status, "waiting_approval")
		self.assertEqual(self.writes, [])
		self.assertFalse(frappe.db.exists("Contact", {"first_name": first}))

	def test_a_target_from_a_used_upsert_is_refused(self):
		update = (
			"erp.update",
			{
				"doctype": "ToDo",
				"values_from": "todos",
				"name_from": "t.name",
				"defaults": {"status": "Closed"},
			},
		)
		with self.assertRaisesRegex(frappe.ValidationError, "values the routine did not read"):
			self.routine(self.todo_list(), self.find(), update)
		# With "update" the key is bound to the fetched record: allowed.
		self.routine(self.todo_list(), self.find(when_found="update", defaults={"priority": "High"}), update)

	def test_a_changed_plan_after_the_card_writes_nothing(self):
		run = self.run_now(self.routine(self.todo_list(), self.find(), self.child_note(), ask_first=1))
		state = json.loads(self.run_row(run).state_json)
		snap = state["__gate__"][max(state["__gate__"], key=int)]
		for entry in snap["items"]:
			if entry["tool"] == "create_doc":
				entry["args"]["values"]["reference_name"] = "SOMETHING-ELSE"
		frappe.db.set_value("Jarvis Routine Run", run, "state_json", json.dumps(state))
		self.approve(run)
		runner.resume(run, OWNER)
		self.assertEqual(self.run_row(run).status, "failed")
		self.assertEqual(self.writes, [])
		self.assertEqual(self.children(), [])

	def test_a_chain_stops_for_an_item_its_earlier_write_did_not_make(self):
		with _as(OWNER):
			frappe.get_doc({"doctype": "ToDo", "description": f"{self.marker} source 1"}).insert()
		row = self.run_row(self.run_now(self.routine(self.todo_list(), self.find(), self.child_note())))
		self.assertEqual(row.status, "completed")
		# "source 1" matches 2 records: no chain for it, so no child for it.
		kids = self.children()
		self.assertEqual([k.reference_name for k in kids], [self.sources[1]])
		self.assertIn("chain_stopped", row.exceptions_json)

	def test_a_retry_goes_on_with_the_chain_and_writes_nothing_twice(self):
		calls = {"n": 0}
		real = runner._write

		def fail_second_create(tool, args, run, provenance="approval"):
			if tool == "create_doc":
				calls["n"] += 1
				if calls["n"] == 2:
					raise RuntimeError("db hiccup")
			return real(tool, args, run, provenance)

		with patch("jarvis.agents.runner._write", side_effect=fail_second_create):
			first = self.run_now(self.routine(self.todo_list(), self.find(), self.child_note()))
		self.assertEqual(self.run_row(first).status, "failed")
		self.assertEqual(len(self.children()), 1)
		again = runner.retry(first, OWNER)
		runner.execute(again)
		self.assertEqual(self.run_row(again).status, "completed")
		self.assertEqual(sorted(k.reference_name for k in self.children()), sorted(self.sources))

	def test_chain_save_rules(self):
		cases = [
			# not an earlier write's record
			(
				(self.todo_list(), self.child_note(from_write={"reference_name": "todos.name"})),
				"not a record an earlier change made",
			),
			# another set of items than the step that made it
			(
				(
					self.todo_list(),
					self.find(),
					self.child_note(
						values_from="context.items", defaults={"description": "x", "reference_type": "ToDo"}
					),
				),
				"same items as step 2",
			),
			# a field that does not name that kind of record
			(
				(self.todo_list(), self.find(), self.child_note(from_write={"allocated_to": "t.name"})),
				"does not name a ToDo",
			),
			# only the name of what it made
			(
				(self.todo_list(), self.find(), self.child_note(from_write={"reference_name": "t.doctype"})),
				"not a record an earlier change made",
			),
		]
		for steps, words in cases:
			with self.subTest(words=words), self.assertRaisesRegex(frappe.ValidationError, words):
				self.routine(*steps)

	def test_a_record_found_by_model_values_is_never_a_target(self):
		think = (
			"think.json",
			{
				"prompt": "Name a task",
				"input_from": "todos",
				"output_schema": {
					"type": "object",
					"properties": {"description": {"type": "string"}, "name": {"type": "string"}},
				},
				"for_each": True,
				"validators": ["names_and_numbers_from_input"],
			},
			"named",
		)
		upsert = (
			"erp.upsert",
			{"doctype": "ToDo", "values_from": "named", "key": {"description": "description"}},
			"t",
		)
		update = (
			"erp.update",
			{
				"doctype": "ToDo",
				"values_from": "named",
				"name_from": "t.name",
				"defaults": {"status": "Closed"},
			},
		)
		with self.assertRaisesRegex(frappe.ValidationError, "values the routine did not read"):
			self.routine(self.todo_list(), think, upsert, update)

	# item rows

	def rows_routine(self, agent, **rows):
		spec = {"table": "email_ids", "rows_from": "emails", "fields": ["email_id", "is_primary"], **rows}
		return self.routine(
			(
				"erp.create_draft",
				{
					"doctype": "Contact",
					"values_from": "context.items",
					"fields": ["first_name"],
					"rows": spec,
				},
			),
			owner=SM_USER,
			agent=agent,
		)

	def sm_agent(self):
		from jarvis.tests.test_part3_security import _ensure_user

		_ensure_user(SM_USER, ["Jarvis User", "System Manager"])
		agent = self.make_agent(owner=SM_USER, tools_json=TOOLS, schedule_prompt="", agent_name="Rows")
		keys = [door.budget_key(agent.name, SM_USER)]
		self.addCleanup(lambda: frappe.cache.delete(*keys))
		frappe.cache.delete(*keys)
		return agent.name

	def test_rows_go_into_the_table(self):
		agent = self.sm_agent()
		first = f"Af{frappe.generate_hash(length=6)}"
		item = {
			"first_name": first,
			"emails": [{"email_id": f"{first}@example.com", "is_primary": 1, "extra": "x"}],
		}
		run = runner.start(
			self.rows_routine(agent), trigger="manual", run_user=SM_USER, context={"items": [item]}
		)
		runner.execute(run)
		self.assertEqual(self.run_row(run).status, "completed")
		contact = frappe.db.get_value("Contact", {"first_name": first}, "name")
		rows = frappe.get_all("Contact Email", filters={"parent": contact}, fields=["email_id", "is_primary"])
		self.assertEqual([(r.email_id, r.is_primary) for r in rows], [(f"{first}@example.com", 1)])
		approved = [{"email_id": f"{first}@example.com", "is_primary": 1}]
		((_tool, args),) = self.writes
		self.assertEqual(args["values"]["email_ids"], approved)
		# The save does not change the stored plan: it stays as approved (the digest covers it).
		state = json.loads(self.run_row(run).state_json)
		snap = state["__gate__"][max(state["__gate__"], key=int)]
		(entry,) = [e for e in snap["items"] if e["tool"] == "create_doc"]
		self.assertEqual(entry["args"]["values"]["email_ids"], approved)

	def test_bad_rows_set_the_item_aside(self):
		agent = self.sm_agent()
		cases = {
			"no rows": [],
			"too many": [{"email_id": f"a{n}@example.com"} for n in range(101)],
			"not plain": [{"email_id": {"x": 1}}],
			"markup": [{"email_id": "<b>@example.com"}],
		}
		for label, emails in cases.items():
			with self.subTest(label):
				item = {"first_name": f"Af {label}", "emails": emails}
				run = runner.start(
					self.rows_routine(agent), trigger="manual", run_user=SM_USER, context={"items": [item]}
				)
				runner.execute(run)
				row = self.run_row(run)
				self.assertEqual(row.status, "completed")
				self.assertTrue(json.loads(row.exceptions_json))
		self.assertEqual(self.writes, [])

	def test_row_save_rules(self):
		agent = self.sm_agent()
		cases = [
			({"table": "no_table"}, "has no table"),
			({"fields": ["no_field"]}, "has no field"),
			({"fields": ["parent"]}, "has no field"),
			({"rows_from": "bad key!"}, "rows_from"),
			({"extra": 1}, "take only"),
		]
		for rows, words in cases:
			with self.subTest(words=words), self.assertRaisesRegex(frappe.ValidationError, words):
				self.rows_routine(agent, **rows)

	# the check right before each write

	def test_match_saved_checks_chains_rows_and_upserts(self):
		row = {"step": "erp.create_draft", "params_json": json.dumps(self.child_note()[1])}
		entry = {
			"tool": "create_doc",
			"args": {
				"doctype": "ToDo",
				"values": {
					"description": "x",
					"reference_type": "ToDo",
					"reference_name": {"from_write": "t.name"},
				},
			},
		}
		self.assertIn("not filled", plan.match_saved(row, entry))
		entry["args"]["values"]["reference_name"] = "TD-1"
		self.assertIsNone(plan.match_saved(row, entry, {"reference_name": "TD-1"}))
		self.assertIn("one the chain made", plan.match_saved(row, entry, {"reference_name": "TD-2"}))
		self.assertIn("one the chain made", plan.match_saved(row, entry))
		rows_row = {
			"step": "erp.create_draft",
			"params_json": json.dumps(
				{
					"doctype": "Contact",
					"values_from": "x",
					"fields": ["first_name"],
					"rows": {"table": "email_ids", "rows_from": "e", "fields": ["email_id"]},
				}
			),
		}
		good = {
			"tool": "create_doc",
			"args": {
				"doctype": "Contact",
				"values": {"first_name": "A", "email_ids": [{"email_id": "a@x.com"}]},
			},
		}
		self.assertIsNone(plan.match_saved(rows_row, good))
		for rows, words in (
			([{"email_id": "a@x.com", "is_primary": 1}], "a row sets is_primary"),
			([{"email_id": "a@x.com"}] * 101, "more than 100 rows"),
			([{"email_id": ["a"]}], "not plain"),
		):
			bad = json.loads(json.dumps(good))
			bad["args"]["values"]["email_ids"] = rows
			self.assertIn(words, plan.match_saved(rows_row, bad))
		up_row = {
			"step": "erp.upsert",
			"params_json": json.dumps(self.find(defaults={"status": "Closed"})[1]),
		}
		create = {
			"tool": "create_doc",
			"action": "create",
			"key": {"description": "A"},
			"args": {"doctype": "ToDo", "values": {"description": "A"}},
		}
		self.assertIsNone(plan.match_saved(up_row, create))
		create["args"]["values"]["description"] = "B"
		self.assertIn("other key values", plan.match_saved(up_row, create))
		update = {
			"tool": "update_doc",
			"action": "update",
			"target": "TD-1",
			"args": {"doctype": "ToDo", "name": "TD-1", "changes": {"status": "Closed"}},
		}
		self.assertIn("changes a found record", plan.match_saved(up_row, update))
		self.assertIn("another action", plan.match_saved(up_row, {**update, "action": "use"}))


class TestDatePlaceholders(EngineCase):
	"""G7: ``{{today-N}}``, ``{{today+N}}``, ``{{week_start}}`` and ``{{month_start}}``, all counted
	from the one ``today`` a run starts with."""

	def shape(self, *steps):
		rows = [
			{
				"step_no": i + 1,
				"step": s[0],
				"params_json": json.dumps(s[1]),
				"out": s[2] if len(s) > 2 else "",
			}
			for i, s in enumerate(steps)
		]
		step_registry.check_shape(rows)

	def todo_list(self, **params):
		return ("erp.list", {"doctype": "ToDo", "fields": ["name", "description"], **params}, "todos")

	def test_only_the_exact_forms_are_dates(self):
		for name in ("today", "today-7", "today+30", "today-0", "today-3650", "week_start", "month_start"):
			with self.subTest(name=name):
				self.assertTrue(placeholders.is_date(name) and placeholders.is_known(name))
		for name in (
			"today-3651",
			"today-07",
			"today - 7",
			"today-7.5",
			"today--7",
			"today-",
			"today-x",
			"week_start+1",
			"month_start-1",
			"yesterday",
		):
			with self.subTest(name=name):
				self.assertFalse(placeholders.is_date(name))

	def test_dates_count_from_one_today(self):
		value = placeholders.date_value
		self.assertEqual(value("today", "2026-12-07"), "2026-12-07")
		self.assertEqual(value("today-7", "2026-12-07"), "2026-11-30")
		self.assertEqual(value("today+30", "2026-12-07"), "2027-01-06")
		self.assertEqual(value("today-0", "2026-12-07"), "2026-12-07")
		self.assertEqual(value("today-365", "2026-12-07"), "2025-12-07")
		# The week starts on Monday: a Sunday is the end of the week, a Monday its start.
		self.assertEqual(value("week_start", "2026-12-06"), "2026-11-30")
		self.assertEqual(value("week_start", "2026-12-07"), "2026-12-07")
		self.assertEqual(value("week_start", "2026-12-09"), "2026-12-07")
		self.assertEqual(value("month_start", "2026-12-31"), "2026-12-01")
		self.assertEqual(value("month_start", "2026-12-01"), "2026-12-01")

	def test_dates_are_allowed_where_a_run_time_value_is_and_refused_elsewhere(self):
		self.shape(self.todo_list(filters={"modified": ["<", "{{today-7}}"]}))
		self.shape(self.todo_list(filters=[["date", ">=", "{{week_start}}"], ["date", "<", "{{today+3}}"]]))
		self.shape(
			self.todo_list(),
			("notify.owner", {"template": "Since {{month_start}}: {count}", "input_from": "todos"}),
		)
		for bad in (
			self.todo_list(order_by="{{today-7}}"),
			("erp.list", {"doctype": "ToDo", "fields": ["{{week_start}}"]}, "todos"),
			self.todo_list(filters={"date": ["{{today-7}}", "x"]}),
		):
			with (
				self.subTest(step=bad),
				self.assertRaisesRegex(frappe.ValidationError, "value filled at run time"),
			):
				self.shape(bad)

	def test_a_wrong_date_form_is_refused_and_names_the_forms(self):
		for text in (
			"{{today - 7}}",
			"{{today-7.5}}",
			"{{today-3651}}",
			"{{today-07}}",
			"{{today-}}",
			"{{today-x}}",
			"{{week_start+1}}",
			"{{month_start-1}}",
		):
			with (
				self.subTest(text=text),
				self.assertRaisesRegex(
					frappe.ValidationError, r"date placeholder Jarvis does not know.*\{\{today-7\}\}"
				),
			):
				self.shape(self.todo_list(filters={"modified": ["<", text]}))
		# Not a date at all stays as before: plain text, or the old refusal.
		self.shape(self.todo_list(filters={"description": "{{ today is a word }}"}))
		with self.assertRaisesRegex(frappe.ValidationError, "does not know"):
			self.shape(self.todo_list(filters={"description": "{{todya}}"}))

	def test_fill_run_fills_every_date_from_the_one_today(self):
		rows = [
			{
				"step_no": 1,
				"step": "erp.list",
				"params_json": json.dumps(
					{
						"doctype": "ToDo",
						"fields": ["name"],
						"filters": {
							"modified": ["<", "{{today-7}}"],
							"date": ["between", ["{{week_start}}", "{{today+2}}"]],
							"description": "like {{month_start}}%",
						},
					}
				),
			},
			# A row whose only placeholder is a new date must still be filled.
			{
				"step_no": 2,
				"step": "erp.list",
				"params_json": json.dumps(
					{"doctype": "ToDo", "fields": ["name"], "filters": {"date": "{{week_start}}"}}
				),
			},
		]
		values = {"today": "2026-12-09", "person.email": OWNER}
		with patch("jarvis.agents.steps.placeholders.run_values", return_value=values):
			first, second = placeholders.fill_run(rows, OWNER)
		self.assertEqual(
			json.loads(first["params_json"])["filters"],
			{
				"modified": ["<", "2026-12-02"],
				"date": ["between", ["2026-12-07", "2026-12-11"]],
				"description": "like 2026-12-01%",
			},
		)
		self.assertEqual(json.loads(second["params_json"])["filters"], {"date": "2026-12-07"})
		self.assertNotIn("{{", json.dumps([first, second]))

	def test_a_question_gives_the_number_of_days(self):
		node = {"filters": {"modified": ["<", "{{today-{{ask.days}}}}"]}}
		filled = placeholders.fill_ask(node, {"days": 7})
		self.assertEqual(filled, {"filters": {"modified": ["<", "{{today-7}}"]}})
		# A whole number sent as a float (JSON 7.0) fills the same text.
		self.assertEqual(placeholders.fill_ask(node, {"days": 7.0}), filled)
		self.shape(("erp.list", {"doctype": "ToDo", "fields": ["name"], **filled}, "todos"))
		# Before the answer the question is still open.
		with self.assertRaisesRegex(frappe.ValidationError, "still has the question"):
			self.shape(("erp.list", {"doctype": "ToDo", "fields": ["name"], **node}, "todos"))
		# A wrong answer (a fraction, a negative number, too many days) is refused at save.
		for answer in (7.5, -7, 4000):
			with self.subTest(answer=answer), self.assertRaisesRegex(frappe.ValidationError, "does not know"):
				self.shape(
					(
						"erp.list",
						{
							"doctype": "ToDo",
							"fields": ["name"],
							**placeholders.fill_ask(node, {"days": answer}),
						},
						"todos",
					)
				)

	def test_a_template_question_fills_the_days(self):
		template = {
			"title": "Old notes",
			"questions": [{"key": "days", "text": "How many days?", "default": 7, "min": 1, "max": 365}],
			"steps": [
				{
					"step": "erp.list",
					"params": {
						"doctype": "ToDo",
						"fields": ["name"],
						"filters": {"modified": ["<", "{{today-{{ask.days}}}}"]},
					},
				}
			],
		}
		self.assertEqual(
			templates.render(template)["steps"][0]["params"]["filters"], {"modified": ["<", "{{today-7}}"]}
		)
		self.assertEqual(
			templates.render(template, {"days": 30})["steps"][0]["params"]["filters"],
			{"modified": ["<", "{{today-30}}"]},
		)
		with self.assertRaisesRegex(frappe.ValidationError, "whole number from 1 to 365"):
			templates.render(template, {"days": 4000})

	def test_a_routine_with_a_date_runs_with_the_date_of_its_start(self):
		with _as(OWNER):
			frappe.get_doc({"doctype": "ToDo", "description": f"{self.marker} item"}).insert()
		name = self.routine(
			self.todo_list(
				filters={"description": ["like", f"{self.marker}%"], "creation": [">=", "{{today-7}}"]}
			)
		)
		run = self.run_now(name)
		self.assertEqual(self.run_row(run).status, "completed")
		self.assertEqual(len(json.loads(self.run_row(run).state_json)["todos"]), 1)
		stored = frappe.db.get_value("Jarvis Routine Step", {"parent": name, "step_no": 1}, "params_json")
		self.assertIn("{{today-7}}", stored)

	def test_a_hostile_text_is_scanned_in_linear_time(self):
		"""W41 F1: the date placeholder regex was quadratic on a run of spaces (50k spaces took
		2.8 s, 200k about 40 s). A 200 KB hostile text must now be scanned in well under a second."""
		for head in ("{{today-", "{{week_start+", "{{month_start-", "{{today", "{{ ", "{{a.b"):
			text = head + " " * 200_000
			with self.subTest(head=head):
				started = time.monotonic()
				self.assertEqual(placeholders.tokens(text), [])
				self.assertEqual(placeholders.plain_words(text), text)
				self.assertEqual(placeholders.fill_ask({"x": text}, {"k": 1}), {"x": text})
				self.assertLess(time.monotonic() - started, 2)
		repeated = ("{{today-" + " " * 50) * 3000
		started = time.monotonic()
		placeholders.tokens(repeated)
		self.assertLess(time.monotonic() - started, 2)

	def test_the_name_has_no_spaces_around_it(self):
		self.assertEqual(
			placeholders.tokens("{{today - 7 }} {{ today-7}} {{ask.k }} {{ person.email }}"),
			["today - 7", "today-7", "ask.k", "person.email"],
		)
		self.assertEqual(placeholders.fill_ask("{{ask.k }}", {"k": 5}), 5)
		self.assertEqual(placeholders.plain_words("before {{today-7 }}"), "before 7 days ago")

	def test_a_text_over_the_cap_is_refused(self):
		with self.assertRaisesRegex(frappe.ValidationError, "too long"):
			placeholders.check(1, "think.json", {"prompt": "x" * (placeholders.MAX_TEXT + 1)})
		placeholders.check(1, "think.json", {"prompt": "x" * placeholders.MAX_TEXT})

	def test_a_name_that_only_starts_like_a_date_is_unknown_not_a_wrong_date(self):
		for text in ("{{today_total}}", "{{todays}}", "{{today.x}}", "{{week_starts}}"):
			with self.subTest(text=text), self.assertRaises(frappe.ValidationError) as caught:
				self.shape(self.todo_list(filters={"description": text}))
			message = str(caught.exception)
			self.assertIn("a placeholder Jarvis does not know", message)
			self.assertNotIn("date placeholder", message)
		for text in ("{{today -7}}", "{{today-}}", "{{week_start+1}}"):
			with self.subTest(text=text), self.assertRaises(frappe.ValidationError) as caught:
				self.shape(self.todo_list(filters={"description": text}))
			self.assertIn("date placeholder Jarvis does not know", str(caught.exception))

	def test_lint_and_strip_read_the_same_date_forms(self):
		"""W41 F9: one helper (``date_forms``) says what a date is, for the step check, the stack
		lint and the template strip."""
		good = ("today", "today-7", "today+30", "today-0", "today-3650", "week_start", "month_start")
		bad = (
			"today-3651",
			"today-9999",
			"today-07",
			"today - 7",
			"today-7.5",
			"week_start+1",
			"month_start-1",
			"person-1.email",
			"today.x",
		)
		for name in good:
			with self.subTest(name=name):
				self.assertTrue(date_forms.is_date(name) and placeholders.is_date(name))
				self.assertTrue(strip._is_run_time("{{" + name + "}}"))
				self.assertTrue(lint.WHOLE_PLACEHOLDER_RE.match("{{" + name + "}}"))
		for name in bad:
			with self.subTest(name=name):
				self.assertFalse(date_forms.is_date(name) or placeholders.is_date(name))
				self.assertFalse(strip._is_run_time("{{" + name + "}}"))
		self.assertTrue(strip._is_run_time("{{person.email}}"))
		self.assertFalse(strip._is_run_time("{{settings.x}}"))
		self.assertFalse(date_forms.date_like("today_total") or date_forms.date_like("todays"))
		self.assertTrue(date_forms.date_like("today - 7") and date_forms.date_like("week_start+1"))

	def test_lint_refuses_a_date_the_routine_save_would_refuse(self):
		def found(text):
			out = []
			step = {"step": "erp.list", "params": {"doctype": "ToDo", "filters": {"modified": ["<", text]}}}
			lint._l5_dates("playbooks/a.json", [step], lambda where, message, level=None: out.append(message))
			return out

		for text in ("{{today-9999}}", "{{week_start+1}}", "{{today-7.5}}", "{{today - 7}}"):
			with self.subTest(text=text):
				[message] = found(text)
				self.assertIn("date placeholder Jarvis does not know", message)
				self.assertIn("{{today-7}}", message)
		for text in ("{{today-3650}}", "{{week_start}}", "{{person.email}}", "{{today_total}}"):
			with self.subTest(text=text):
				self.assertEqual(found(text), [])


class TestKeepIf(EngineCase):
	"""G7: ``check.rule`` with ``keep_if:<field><op><number>``."""

	def shape(self, *steps):
		rows = [
			{
				"step_no": i + 1,
				"step": s[0],
				"params_json": json.dumps(s[1]),
				"out": s[2] if len(s) > 2 else "",
			}
			for i, s in enumerate(steps)
		]
		step_registry.check_shape(rows)

	def files(self):
		return (
			"erp.list",
			{"doctype": "File", "fields": ["name", "file_size", "file_name", "creation"]},
			"files",
		)

	def keep(self, rule, input_from="files"):
		return ("check.rule", {"rule": rule, "input_from": input_from}, "kept")

	def test_the_rule_is_read_exactly(self):
		parse = checks.parse_keep_if
		self.assertEqual(parse("keep_if:days_overdue>30"), ("days_overdue", ">", "30"))
		self.assertEqual(parse("keep_if:a>=-5.25"), ("a", ">=", "-5.25"))
		self.assertEqual(parse("keep_if:a<=0"), ("a", "<=", "0"))
		self.assertEqual(parse("keep_if:a<10"), ("a", "<", "10"))
		for bad in (
			"keep_if:a=5",
			"keep_if:a > 5",
			"keep_if:a>five",
			"keep_if:a>1e3",
			"keep_if:a>",
			"keep_if:>5",
			"keep_if:1a>5",
			"keep_if:a>5;b>3",
			"max_length:5",
			None,
			5,
		):
			with self.subTest(rule=bad):
				self.assertIsNone(parse(bad))
		# It judges one item, so a think step cannot name it as a check on its answer.
		self.assertFalse(checks.rule_ok("keep_if:a>5"))

	def test_words(self):
		self.assertEqual(checks.keep_if_words("keep_if:days_overdue>30"), "days overdue above 30")
		self.assertEqual(checks.keep_if_words("keep_if:qty<=5"), "qty at most 5")
		self.assertEqual(checks.keep_if_words("keep_if:total>=1000"), "total at least 1000")
		self.assertEqual(checks.keep_if_words("keep_if:total<1000"), "total below 1000")
		self.assertIsNone(checks.keep_if_words("required_fields"))

	def test_a_good_rule_saves_on_a_read_field_and_on_a_calculated_key(self):
		self.shape(self.files(), self.keep("keep_if:file_size>1000"))
		self.shape(
			self.files(),
			(
				"code.method",
				{
					"method": "days_overdue",
					"input_from": "files",
					"inputs": {"due_date": "creation"},
					"keep": "days_old",
				},
				"aged",
			),
			self.keep("keep_if:days_old>=30", input_from="aged"),
		)

	def test_a_bad_rule_is_refused_with_the_rules_and_an_example(self):
		for rule in ("keep_if:file_size=5", "keep_if:file_size > 5", "keep_if:file_size>big", "keep_if:"):
			with (
				self.subTest(rule=rule),
				self.assertRaisesRegex(
					frappe.ValidationError,
					r"keep_if with a field, a sign and a number.*keep_if:days_overdue>30",
				),
			):
				self.shape(self.files(), self.keep(rule))

	def test_a_field_the_items_do_not_have_is_refused_with_the_next_call(self):
		with self.assertRaisesRegex(
			frappe.ValidationError, r"step 1 does not give days_overdue.*Calculate step.*keep days_overdue"
		):
			self.shape(self.files(), self.keep("keep_if:days_overdue>30"))

	def test_a_field_that_is_not_a_number_is_refused(self):
		with self.assertRaisesRegex(
			frappe.ValidationError, r"file_name of File is not a number \(it is Data\)"
		):
			self.shape(self.files(), self.keep("keep_if:file_name>3"))

	def test_a_calculation_that_answers_with_a_record_is_not_a_number(self):
		items = ("erp.list", {"doctype": "Item", "fields": ["name", "item_code"]}, "items")
		match = (
			"code.method",
			{
				"method": "match_items_by_code",
				"input_from": "items",
				"inputs": {"code": "item_code"},
				"keep": "item",
			},
			"matched",
		)
		with self.assertRaisesRegex(frappe.ValidationError, "is not a number"):
			self.shape(items, match, self.keep("keep_if:item>1", input_from="matched"))

	def test_a_think_step_cannot_list_it_as_its_check(self):
		think_step = (
			"think.json",
			{
				"prompt": "Write.",
				"input_from": "files",
				"output_schema": {"type": "object", "properties": {"a": {"type": "string"}}},
				"validators": ["keep_if:file_size>1"],
			},
			"words",
		)
		with self.assertRaisesRegex(frappe.ValidationError, "unknown check"):
			self.shape(self.files(), think_step)

	def run_items(self, items, rule):
		run = self.run_now(
			self.routine(self.keep(rule, input_from="context.items")), context={"items": items}
		)
		return self.run_row(run)

	def test_the_run_keeps_the_items_that_pass(self):
		items = [
			{"n": "a", "days_overdue": 31},
			{"n": "b", "days_overdue": 30},
			{"n": "c", "days_overdue": "45"},
			{"n": "d", "days_overdue": 2.5},
		]
		row = self.run_items(items, "keep_if:days_overdue>30")
		self.assertEqual(row.status, "completed")
		self.assertEqual(json.loads(row.state_json)["kept"], [items[0], items[2]])
		skipped = {e["item"]: e for e in json.loads(row.exceptions_json)}
		self.assertEqual(set(skipped), {1, 3})
		self.assertEqual(skipped[1]["code"], "skipped")
		self.assertEqual(skipped[1]["errors"], ["days_overdue is 30, not above 30."])

	def test_each_operator(self):
		items = [{"v": 1}, {"v": 5}, {"v": 10}]
		cases = {
			"keep_if:v>5": [10],
			"keep_if:v>=5": [5, 10],
			"keep_if:v<5": [1],
			"keep_if:v<=5": [1, 5],
			"keep_if:v>-1": [1, 5, 10],
		}
		steps = [
			("check.rule", {"rule": rule, "input_from": "context.items"}, f"kept{n}")
			for n, rule in enumerate(cases, start=1)
		]
		run = self.run_now(self.routine(*steps), context={"items": items})
		state = json.loads(self.run_row(run).state_json)
		for n, (rule, expected) in enumerate(cases.items(), start=1):
			with self.subTest(rule=rule):
				self.assertEqual([i["v"] for i in state[f"kept{n}"]], expected)

	def test_an_item_with_no_number_is_an_exception_not_a_pass(self):
		items = [{"v": None}, {"v": "soon"}, {"v": True}, {"other": 1}, {"v": "1,200.50"}]
		row = self.run_items(items, "keep_if:v>1000")
		self.assertEqual(json.loads(row.state_json)["kept"], [{"v": "1,200.50"}])
		errors = json.loads(row.exceptions_json)
		self.assertEqual([e["item"] for e in errors], [0, 1, 2, 3])
		self.assertTrue(all("v is not a number" in e["errors"][0] for e in errors))
		self.assertTrue(all("code" not in e for e in errors))

	def test_a_trailing_newline_is_not_a_rule(self):
		"""W41 F8: ``$`` let ``keep_if:x>30`` plus a newline through; the rule is the whole text."""
		self.assertIsNone(checks.parse_keep_if("keep_if:x>30\n"))
		self.assertIsNone(checks.keep_if_words("keep_if:x>30\n"))
		self.assertEqual(checks.parse_keep_if("keep_if:x>30"), ("x", ">", "30"))

	HOSTILE = (
		"1E5000",
		"-1E5000",
		"1E999999999",
		"-1E999999999",
		"1E-999999999",
		"NaN",
		"-NaN",
		"sNaN",
		"Infinity",
		"-Infinity",
		True,
		False,
		"9" * 5000,
		"0." + "0" * 5000 + "1",
		"1" + "0" * 40,
		"1" * 41,
		" 1E5000 ",
		"1,E5000",
	)

	def test_a_hostile_number_is_not_a_number_and_never_hangs(self):
		"""W41 F2: ``1E5000`` made ``int()`` raise (4300 digits) and ``1E999999999`` run for minutes."""
		started = time.monotonic()
		for value in (*self.HOSTILE, 10**5000, -(10**5000), 10**15, 1e300, float("inf"), float("nan")):
			# a huge int cannot be printed (4300 digit limit): label it by its type
			label = f"int of {value.bit_length()} bits" if isinstance(value, int) else str(value)[:20]
			with self.subTest(value=label), self.assertRaises(calculations.Unanswerable):
				calculations.number(value, "v")
		self.assertLess(time.monotonic() - started, 2)

	def test_a_number_inside_the_bounds_still_counts(self):
		number = calculations.number
		self.assertEqual(number("1,200.50", "v"), Decimal("1200.50"))
		self.assertEqual(number("1E10", "v"), Decimal("1E10"))
		self.assertEqual(number(999999999999999, "v"), Decimal(999999999999999))
		self.assertEqual(number("-0", "v"), 0)
		self.assertEqual(number("0E999999999", "v"), 0)
		self.assertEqual(number(2.5, "v"), Decimal("2.5"))
		self.assertEqual(calculations.plain_number(number("-0", "v")), 0)
		# A huge Decimal that did not come through ``number`` is a float, never an int() of it.
		self.assertEqual(calculations.plain_number(Decimal("1E999999999")), float("inf"))

	def test_a_hostile_item_is_set_aside_and_the_run_goes_on(self):
		good = {"v": 5, "n": "good"}
		items = [{"v": value, "n": i} for i, value in enumerate(self.HOSTILE)] + [good]
		for rule, kept in (("keep_if:v<30", [good]), ("keep_if:v>30", [])):
			with self.subTest(rule=rule):
				started = time.monotonic()
				row = self.run_items(items, rule)
				self.assertLess(time.monotonic() - started, 30)
				self.assertEqual(row.status, "completed")
				self.assertEqual(json.loads(row.state_json)["kept"], kept)
				errors = {e["item"]: e for e in json.loads(row.exceptions_json)}
				for i in range(len(self.HOSTILE)):
					self.assertIn("v is not a number", errors[i]["errors"][0])
					self.assertNotIn("code", errors[i])
