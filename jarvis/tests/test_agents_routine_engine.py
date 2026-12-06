"""Routine engine, wave 1 (track B): switch off after failed runs (BASE-4), token use of
think steps (BASE-5).

Same set-up as ``test_agents_runner``: the job's commit, the enqueue and the backoff sleep
are patched, so nothing here commits or waits."""

from __future__ import annotations

import json
from unittest.mock import patch

import frappe

from jarvis.agents import door, routine_store, runner
from jarvis.agents.steps import think
from jarvis.chat import plugin_routes, usage
from jarvis.tests._user_agent_helpers import OTHER, OWNER, UserAgentCase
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
