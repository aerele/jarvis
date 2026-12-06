"""Routine engine, wave 1 (track B): switch off after failed runs (BASE-4), token use of
think steps (BASE-5), placeholders and ``check.exists`` (STEP-1), ready calculations (STEP-4).

Same set-up as ``test_agents_runner``: the job's commit, the enqueue and the backoff sleep
are patched, so nothing here commits or waits."""

from __future__ import annotations

import json
from unittest.mock import patch

import frappe

from jarvis.agents import calculations, door, routine_store, runner, step_registry, templates
from jarvis.agents.steps import flow, placeholders, think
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
			"{{settings.pack_size}}": "has no settings",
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

	def test_the_list_is_the_first_list_of_the_design(self):
		self.assertEqual(
			set(calculations.CALCULATIONS),
			{
				"reorder_qty",
				"round_up_to_pack",
				"total_per",
				"days_overdue",
				"percent_change",
				"match_items_by_code",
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
		]
		for steps, words in cases:
			with self.subTest(words=words), self.assertRaisesRegex(frappe.ValidationError, words):
				self.routine(*steps)

	def test_a_lookup_needs_the_get_list_tool(self):
		agent = self.make_agent(tools_json='["create_doc"]', schedule_prompt="", agent_name="No list")
		rows = [
			{
				"step_no": 1,
				"step": "code.method",
				"params_json": json.dumps(
					{
						"method": "match_items_by_code",
						"input_from": "context.items",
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
