"""Routines: step library, runner, checks and "Ask me first" (agents framework F5, Amendments 35).

Model calls are mocked at ``llm_task_client._call_route``. The job's commit, the
enqueue and the backoff sleep are patched, so nothing here commits or waits."""

from __future__ import annotations

import json
from datetime import timedelta
from unittest.mock import patch

import frappe
from frappe.utils import now_datetime

from jarvis.agents import api_routines, door, routine_store, runner, step_registry
from jarvis.chat import approvals_api, plugin_routes
from jarvis.tests._user_agent_helpers import DOCTYPE, OTHER, OWNER, UserAgentCase, _as
from jarvis.tests.test_part3_security import _ensure_user

RUN = "Jarvis Routine Run"
RUN_STEP = "Jarvis Routine Run Step"
APPROVAL = "Jarvis Approval Request"
ROUTINE = "Jarvis Routine"
SM_USER = "af-runner-sm@example.com"
TOOLS = '["get_list", "get_doc", "create_doc", "update_doc", "send_email"]'
MODEL = {"provider": "anthropic", "model": "claude-opus-5"}
OPPS = [
	{"opportunity": "CRM-OPP-0001", "customer": "Acme Traders", "amount": 125000.0},
	{"opportunity": "CRM-OPP-0002", "customer": "Bharat Steel", "amount": 48000.5},
]
MAIL = {
	"type": "object",
	"required": ["opportunity", "customer", "amount", "subject"],
	"properties": {
		"opportunity": {"type": "string"},
		"customer": {"type": "string"},
		"amount": {"type": "number"},
		"subject": {"type": "string"},
	},
}


def _mail(opp: dict, **over) -> dict:
	return {**{k: opp[k] for k in ("opportunity", "customer", "amount")}, "subject": "Hello", **over}


def model_route(*replies, models=None):
	"""A fake ``_call_route``: the model list, then one reply per think call. A reply is
	the JSON the model returned, or a ``(status, raw)`` tuple for a gateway error."""
	queue = list(replies)
	calls = []

	def fake(path, body, timeout):
		if path == plugin_routes.LLM_TASK_MODELS_PATH:
			listed = [MODEL] if models is None else models
			return 200, json.dumps({"ok": True, "models": listed}).encode()
		calls.append(body)
		reply = queue.pop(0)
		if isinstance(reply, tuple):
			return reply
		details = {"json": reply, **MODEL}
		return 200, json.dumps({"ok": True, "result": {"content": [], "details": details}}).encode()

	return fake, calls


class TestRoutineRunner(UserAgentCase):
	def setUp(self):
		super().setUp()
		_ensure_user(SM_USER, ["Jarvis User", "System Manager"])
		self._start(patch("jarvis.chat.user_agent_scheduler.entitlement_code", return_value=None))
		self.commit = self._start(patch("jarvis.agents.runner._commit"))
		self.enqueue = self._start(patch("jarvis.agents.runner._enqueue"))
		self.sleep = self._start(patch("jarvis.agents.runner._sleep"))
		self.agent = self.make_agent(tools_json=TOOLS, schedule_prompt="")
		self.forget_budget(self.agent.name)
		self.marker = f"afr-{frappe.generate_hash(length=8)}"
		with _as(OWNER):
			for i in (1, 2):
				frappe.get_doc({"doctype": "ToDo", "description": f"{self.marker} source {i}"}).insert()

	def tearDown(self):
		frappe.set_user("Administrator")
		super().tearDown()

	# helpers

	def forget_budget(self, agent_name):
		keys = [door.budget_key(agent_name, user) for user in (OWNER, OTHER, SM_USER)]
		self.addCleanup(lambda: frappe.cache.delete(*keys))
		frappe.cache.delete(*keys)

	def routine(self, *steps, owner=OWNER, agent=None, **values) -> str:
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
		fields = {"agent": agent or self.agent.name, "title": "AF routine", "steps": rows, **values}
		return routine_store.save_routine(fields, owner=owner)

	def share(self, *users):
		with _as(OWNER):
			doc = frappe.get_doc(DOCTYPE, self.agent.name)
			doc.visibility = "Shared" if users else "Private"
			doc.set("access", [{"principal_type": "User", "principal": u} for u in users])
			doc.save()

	def list_step(self):
		return (
			"erp.list",
			{
				"doctype": "ToDo",
				"filters": {"description": ["like", f"{self.marker} source%"]},
				"fields": ["name", "description"],
				"limit": 10,
			},
			"todos",
		)

	def gated(self, *extra):
		"""A routine set to "Ask me first" (Amendments 35: the setting replaced the gate step)."""
		return self.routine(
			self.list_step(),
			(
				"erp.create_draft",
				{"doctype": "ToDo", "values_from": "todos", "fields": ["description"]},
				"made",
			),
			*extra,
			ask_first=1,
		)

	def todos(self) -> int:
		return frappe.db.count("ToDo", {"description": ["like", f"{self.marker}%"]})

	def run_row(self, name):
		return frappe.db.get_value(RUN, name, "*", as_dict=True)

	def steps_of(self, run):
		return frappe.get_all(
			RUN_STEP, filters={"run": run}, fields=["*"], order_by="step_no asc, creation asc"
		)

	def run_now(self, routine, user=OWNER, **kw) -> str:
		name = runner.start(routine, trigger=kw.pop("trigger", "manual"), run_user=user, **kw)
		runner.execute(name)
		return name

	def park(self) -> tuple[str, str]:
		run = self.run_now(self.gated())
		row = self.run_row(run)
		self.assertEqual(row.status, "waiting_approval")
		return run, row.approval_request

	def approve(self, request, user=OWNER, approve=1):
		with _as(user):
			return approvals_api.decide(request, "Approve" if approve else "Reject", approve)

	# fetch, identity

	def test_fetch_runs_as_run_user(self):
		routine = self.routine(("erp.list", {"doctype": "Item Price", "fields": ["name"]}, "prices"))
		run = self.run_now(routine)
		row = self.run_row(run)
		self.assertEqual(row.status, "failed")
		(step,) = self.steps_of(run)
		self.assertEqual((step.status, step.run_as, step.error_code), ("error", OWNER, "permission_denied"))
		self.assertNotIn("prices", json.loads(row.state_json or "{}"))
		self.assertNotIn("\n", step.error_message)

	def test_steps_run_as_run_user_and_set_the_routine_flag(self):
		seen = []
		real = runner._read

		def spy(tool, args):
			flags = frappe.flags
			seen.append((frappe.session.user, bool(flags.in_agent_routine), flags.agent_routine_agent))
			return real(tool, args)

		with patch("jarvis.agents.runner._read", side_effect=spy):
			run = self.run_now(self.routine(self.list_step()))
		self.assertEqual(seen, [(OWNER, True, self.agent.name)])
		self.assertEqual(self.run_row(run).status, "completed")
		self.assertFalse(frappe.flags.in_agent_routine)
		self.assertFalse(frappe.flags.agent_routine_agent)
		self.assertEqual(frappe.session.user, "Administrator")

	def test_routine_flags_cleared_after_a_failing_step(self):
		with patch("jarvis.agents.runner._read", side_effect=RuntimeError("boom")):
			run = self.run_now(self.routine(self.list_step()))
		row = self.run_row(run)
		self.assertEqual(row.status, "failed")
		(step,) = self.steps_of(run)
		self.assertEqual(step.error_code, "internal")
		self.assertTrue(step.error_log)
		self.assertNotIn("boom", step.error_message)
		self.assertFalse(frappe.flags.in_agent_routine)
		self.assertFalse(frappe.flags.agent_routine_agent)
		self.assertEqual(frappe.session.user, "Administrator")

	# think

	def test_think_invalid_shape_retried_then_exception(self):
		bad = {"opportunity": "CRM-OPP-0001"}  # misses required fields
		fake, calls = model_route(bad, (500, b'{"ok": false, "error": {"message": "did not match schema"}}'))
		routine = self.routine(self.think_step(OPPS[:1]))
		with patch("jarvis.triggers.llm_task_client._call_route", side_effect=fake):
			run = self.run_now(routine, context={"opps": OPPS[:1]})
		row = self.run_row(run)
		self.assertEqual(len(calls), 2)  # one retry, no more
		self.assertEqual(row.status, "completed")
		exceptions = json.loads(row.exceptions_json)
		self.assertEqual(len(exceptions), 1)
		self.assertEqual(exceptions[0]["step_no"], 1)
		self.assertEqual(json.loads(row.state_json)["mails"], [])
		self.assertEqual(row.model_calls, 2)

	def test_think_planted_wrong_customer_goes_to_exceptions(self):
		wrong = _mail(OPPS[0], customer="Acme Wrong Ltd.")
		fake, calls = model_route(wrong, wrong, _mail(OPPS[1]))
		routine = self.routine(
			self.think_step(OPPS),
			(
				"erp.create_draft",
				{"doctype": "ToDo", "values_from": "mails", "defaults": {"description": "Follow up"}},
			),
			ask_first=1,
		)
		with patch("jarvis.triggers.llm_task_client._call_route", side_effect=fake):
			run = self.run_now(routine, context={"opps": OPPS})
		row = self.run_row(run)
		self.assertEqual(len(calls), 3)
		mails = json.loads(row.state_json)["mails"]
		self.assertEqual([m["customer"] for m in mails], ["Bharat Steel"])
		exceptions = json.loads(row.exceptions_json)
		self.assertEqual(len(exceptions), 1)
		self.assertIn("Acme Wrong Ltd.", json.dumps(exceptions))
		# The prompt states the top-level shape (T3 lesson) and the schema is closed.
		args = calls[0]["args"]
		self.assertIn("Return ONLY a JSON object of the form", args["prompt"])
		self.assertIs(args["schema"]["additionalProperties"], False)
		# Only the good mail reaches the card: one change.
		self.assertEqual(row.status, "waiting_approval")
		self.assertIn("Change 1", frappe.db.get_value(APPROVAL, row.approval_request, "context_md"))
		self.assertNotIn("Change 2", frappe.db.get_value(APPROVAL, row.approval_request, "context_md"))

	def think_step(self, items, **over):
		params = {
			"prompt": "Write one short follow-up email per opportunity.",
			"input_from": "context.opps",
			"output_schema": MAIL,
			"validators": ["names_and_numbers_from_input"],
			"for_each": True,
			**over,
		}
		return ("think.json", params, "mails")

	def test_model_used_recorded(self):
		fake, _calls = model_route(_mail(OPPS[0]))
		with patch("jarvis.triggers.llm_task_client._call_route", side_effect=fake):
			run = self.run_now(self.routine(self.think_step(OPPS[:1])), context={"opps": OPPS[:1]})
		(step,) = self.steps_of(run)
		self.assertEqual(step.model_used, "anthropic/claude-opus-5")

	def test_budget_max_model_calls_stops_run(self):
		fake, calls = model_route(_mail(OPPS[0]), _mail(OPPS[1]))
		routine = self.routine(self.think_step(OPPS), max_model_calls=1)
		with patch("jarvis.triggers.llm_task_client._call_route", side_effect=fake):
			run = self.run_now(routine, context={"opps": OPPS})
		row = self.run_row(run)
		self.assertEqual(len(calls), 1)
		self.assertEqual(row.status, "stopped")
		self.assertIn("model calls", row.error)
		self.assertEqual(row.model_calls, 1)

	def test_model_ref_equal_to_default_accepted_on_one_model_tenant(self):
		frappe.db.set_value(DOCTYPE, self.agent.name, "model_ref", "anthropic/claude-opus-5")
		fake, calls = model_route(_mail(OPPS[0]), models=[MODEL])
		with patch("jarvis.triggers.llm_task_client._call_route", side_effect=fake):
			run = self.run_now(self.routine(self.think_step(OPPS[:1])), context={"opps": OPPS[:1]})
		self.assertEqual(self.run_row(run).status, "completed")
		self.assertEqual(len(calls), 1)

	def test_a_model_routines_cannot_use_runs_on_the_main_model(self):
		"""Every think step of an agent with its own model failed: the server takes only pool models."""
		frappe.db.set_value(DOCTYPE, self.agent.name, "model_ref", "openai/gpt-9")
		fake, calls = model_route(_mail(OPPS[0]), models=[MODEL])
		with patch("jarvis.triggers.llm_task_client._call_route", side_effect=fake):
			run = self.run_now(self.routine(self.think_step(OPPS[:1])), context={"opps": OPPS[:1]})
		self.assertEqual(self.run_row(run).status, "completed")
		self.assertEqual(len(calls), 1)
		self.assertNotIn("model", calls[0]["args"])
		(step,) = self.steps_of(run)
		self.assertEqual(step.model_used, "anthropic/claude-opus-5")

	# gate

	def test_gate_parks_run_waiting_approval_and_creates_request(self):
		run, request = self.park()
		req = frappe.db.get_value(APPROVAL, request, "*", as_dict=True)
		self.assertEqual((req.status, req.source, req.routine_run), ("Pending", "Routine", run))
		self.assertIn("AF routine", req.title)
		self.assertIn(f"{self.marker} source 1", req.context_md)
		self.assertTrue(frappe.has_permission(APPROVAL, "read", doc=request, user=OWNER))
		self.assertFalse(frappe.has_permission(APPROVAL, "read", doc=request, user=OTHER))
		self.assertEqual(self.todos(), 2)  # nothing committed before the gate
		statuses = [s.status for s in self.steps_of(run)]
		self.assertEqual(statuses, ["ok", "waiting"])

	def test_resume_commit_runs_as_approver(self):
		run, request = self.park()
		self.approve(request)
		self.assertEqual(self.run_row(run).status, "queued")
		self.enqueue.assert_called()
		runner.resume(run, OWNER)
		row = self.run_row(run)
		self.assertEqual(row.status, "completed")
		self.assertEqual(self.todos(), 4)
		made = frappe.get_all("ToDo", filters={"description": ["like", f"{self.marker}%"]}, pluck="owner")
		self.assertEqual(set(made), {OWNER})
		steps = self.steps_of(run)
		self.assertEqual([s.status for s in steps], ["ok", "ok", "ok"])
		self.assertEqual(steps[2].run_as, OWNER)
		self.assertEqual(frappe.db.get_value(APPROVAL, request, "decided_by"), OWNER)
		# The write is audited as an approved routine write.
		self.assertTrue(
			frappe.db.exists("Jarvis Agent Write", {"provenance": "approval", "provenance_name": run})
		)

	def test_rejected_gate_stops_run(self):
		run, request = self.park()
		self.approve(request, approve=0)
		row = self.run_row(run)
		self.assertEqual(row.status, "stopped")
		self.assertEqual(self.todos(), 2)
		runner.resume(run, OWNER)  # a stray job changes nothing
		self.assertEqual(self.todos(), 2)

	def test_gate_decided_by_non_owner_refused(self):
		run, request = self.park()
		self.share(OTHER)
		for user in (OTHER, SM_USER):
			with self.subTest(user=user), self.assertRaises(frappe.PermissionError):
				self.approve(request, user=user)
		self.assertEqual(frappe.db.get_value(APPROVAL, request, "status"), "Pending")
		self.assertEqual(self.run_row(run).status, "waiting_approval")

	def test_forged_request_naming_a_run_does_not_resume_it(self):
		run, _request = self.park()
		# A client cannot insert this row any more (see test_agents_runner_gaps); this is
		# the defence in depth: a row server code made wrongly still does not resume the run.
		forged = frappe.get_doc(
			{"doctype": APPROVAL, "title": "x", "question": "x", "source": "Routine", "routine_run": run}
		)
		forged.flags.jarvis_server_write = True
		forged.insert(ignore_permissions=True)
		with self.assertRaises(frappe.ValidationError):
			self.approve(forged.name)
		self.assertEqual(self.run_row(run).status, "waiting_approval")

	def test_resume_refused_when_approver_lost_access(self):
		run, request = self.park()
		self.approve(request)
		frappe.db.set_value(DOCTYPE, self.agent.name, "enabled", 0)
		runner.resume(run, OWNER)
		row = self.run_row(run)
		self.assertEqual(row.status, "failed")
		self.assertEqual(self.todos(), 2)

	# the other steps

	def approve_and_resume(self, run):
		self.approve(self.run_row(run).approval_request)
		runner.resume(run, OWNER)
		return self.run_row(run)

	def a_todo(self) -> str:
		return frappe.get_all("ToDo", filters={"description": f"{self.marker} source 1"}, pluck="name")[0]

	def test_erp_get_and_check_rule(self):
		todo = self.a_todo()
		routine = self.routine(
			("erp.get", {"doctype": "ToDo", "name_from": "context.todo", "fields": ["description"]}, "one"),
			(
				"check.rule",
				{"rule": "required_fields", "input_from": "context.rows", "fields": ["a"]},
				"kept",
			),
		)
		run = self.run_now(routine, context={"todo": todo, "rows": [{"a": "x"}, {"a": ""}]})
		row = self.run_row(run)
		self.assertEqual(row.status, "completed")
		state = json.loads(row.state_json)
		self.assertEqual(state["one"]["description"], f"{self.marker} source 1")
		self.assertEqual(state["kept"], [{"a": "x"}])
		self.assertEqual(len(json.loads(row.exceptions_json)), 1)

	def test_erp_update_runs_as_approver(self):
		# The target name comes from a fetched record (Amendments 7), the new text from
		# a think step that carries the names check.
		todo = self.a_todo()
		schema = {
			"type": "object",
			"required": ["name", "description"],
			"properties": {"name": {"type": "string"}, "description": {"type": "string"}},
		}
		fake, _calls = model_route({"name": todo, "description": f"{self.marker} changed"})
		routine = self.routine(
			("erp.list", {"doctype": "ToDo", "filters": {"name": todo}, "fields": ["name"]}, "todos"),
			(
				"think.json",
				{
					"prompt": "Rewrite the description.",
					"input_from": "todos",
					"output_schema": schema,
					"validators": ["names_and_numbers_from_input"],
					"for_each": True,
				},
				"rows",
			),
			(
				"erp.update",
				{"doctype": "ToDo", "name_from": "name", "values_from": "rows", "fields": ["description"]},
			),
			ask_first=1,
		)
		with patch("jarvis.triggers.llm_task_client._call_route", side_effect=fake):
			run = self.run_now(routine)
		self.assertEqual(self.approve_and_resume(run).status, "completed")
		self.assertEqual(
			frappe.db.get_value("ToDo", todo, ["description", "modified_by"]),
			(f"{self.marker} changed", OWNER),
		)

	def test_erp_send_email_queues_once(self):
		self._start(patch("jarvis.agents.runner.mail_blocked", return_value=False))  # CI has no mail account
		# The address is a fetched record's value (Amendments 7): the ToDo's owner.
		todo = self.a_todo()
		subject = f"{self.marker} source 1"
		params = {
			"input_from": "todos",
			"to_from": "owner",
			"subject_from": "description",
			"body_from": "description",
			"doctype": "ToDo",
			"name_from": "name",
		}
		routine = self.routine(
			(
				"erp.list",
				{"doctype": "ToDo", "filters": {"name": todo}, "fields": ["name", "owner", "description"]},
				"todos",
			),
			("erp.send_email", params),
			ask_first=1,
		)
		run = self.run_now(routine)
		row = self.approve_and_resume(run)
		if row.status == "completed":
			self.assertEqual(frappe.db.count("Communication", {"subject": subject}), 1)
		else:  # a site with no outgoing email account
			self.assertEqual(self.steps_of(run)[-1].error_code, "email_not_set_up")
			# never "the site is busy, try again": a retry cannot help
			self.assertIn("no email account", row.error)
		runner.resume(run, OWNER)
		self.assertLessEqual(frappe.db.count("Communication", {"subject": subject}), 1)

	def test_notify_owner_never_asks(self):
		routine = self.routine(
			self.list_step(),
			("notify.owner", {"template": "Done {count} for {title}", "input_from": "todos"}),
			ask_first=1,
		)
		run = self.run_now(routine)
		self.assertEqual(self.run_row(run).status, "completed")
		self.assertTrue(
			frappe.db.exists(
				"Notification Log", {"for_user": OWNER, "email_content": "Done 2 for AF routine"}
			)
		)

	def test_structure_and_sensitive_writes_refused_even_for_a_system_manager(self):
		agent = self.make_agent(owner=SM_USER, tools_json=TOOLS, schedule_prompt="")
		self.forget_budget(agent.name)
		# A Link value written must come from a fetched record or a fixed default
		# (Amendments 7), so the Custom Field's DocType is a fixed default here.
		cases = {
			"Custom Field": (
				{"fieldname": "af_routine_x", "label": "AF X", "fieldtype": "Data"},
				{"dt": "ToDo"},
			),
			"Role": ({"role_name": "AF Routine Role", "desk_access": 1}, {}),
		}
		for doctype, (values, defaults) in cases.items():
			with self.subTest(doctype):
				fields = list(values)
				routine = self.routine(
					(
						"erp.create_draft",
						{
							"doctype": doctype,
							"values_from": "context.rows",
							"fields": fields,
							"defaults": defaults,
						},
					),
					owner=SM_USER,
					agent=agent.name,
				)
				run = self.run_now(routine, user=SM_USER, context={"rows": [values]})
				self.assertEqual(self.run_row(run).status, "failed")
				self.assertEqual(self.steps_of(run)[-1].error_code, "write_refused")
		self.assertFalse(frappe.db.exists("Custom Field", {"dt": "ToDo", "fieldname": "af_routine_x"}))
		self.assertFalse(frappe.db.exists("Role", "AF Routine Role"))

	# dedupe, retry

	def test_rerun_same_dedupe_key_no_second_commit(self):
		run, request = self.park()
		self.approve(request)
		runner.resume(run, OWNER)
		self.assertEqual(self.todos(), 4)
		runner.execute(run)  # a second job for the same run
		runner.resume(run, OWNER)
		self.assertEqual(self.todos(), 4)

	def test_start_with_same_context_dedupe_key_starts_once(self):
		routine = self.routine(self.list_step())
		routine_store.set_enabled(routine, True, owner=OWNER)  # a trigger starts only a routine that is on
		key = f"{routine}:202611270900"
		first = runner.start(routine, trigger="schedule", run_user=OWNER, context={"dedupe_key": key})
		second = runner.start(routine, trigger="schedule", run_user=OWNER, context={"dedupe_key": key})
		self.assertEqual(first, second)
		self.assertEqual(frappe.db.count(RUN, {"routine": routine}), 1)
		self.assertEqual(frappe.db.get_value(RUN, first, "dedupe_key"), key)
		self.assertEqual(door.runs_today(self.agent.name, OWNER), 1)  # the duplicate used no budget

	def test_runs_without_a_key_store_null(self):
		routine = self.routine(self.list_step())
		a = runner.start(routine, trigger="manual", run_user=OWNER)
		frappe.db.set_value(RUN, a, "status", "completed")  # one run at a time
		b = runner.start(routine, trigger="manual", run_user=OWNER)
		self.assertNotEqual(a, b)
		self.assertEqual(frappe.get_all(RUN, filters={"routine": routine}, pluck="dedupe_key"), [None, None])

	def test_retry_resumes_from_failed_step_without_recommit(self):
		run, request = self.park()
		self.approve(request)
		real = runner._write
		calls = []

		def second_fails(tool, args, run_name, *rest):
			calls.append(args)
			if len(calls) == 2:
				return {"ok": False, "error": {"code": "InvalidArgumentError", "message": "Bad value."}}
			return real(tool, args, run_name, *rest)

		with patch("jarvis.agents.runner._write", side_effect=second_fails):
			runner.resume(run, OWNER)
		row = self.run_row(run)
		self.assertEqual(row.status, "failed")
		self.assertEqual(row.current_step, 2)
		self.assertEqual(self.todos(), 3)
		self.forget_budget(self.agent.name)
		with _as(OWNER):
			data = api_routines.retry_run(run)["data"]
		retry = data["name"]
		self.assertNotEqual(retry, run)
		self.assertEqual(frappe.db.get_value(RUN, retry, "dedupe_key"), f"retry:{run}")
		runner.execute(retry)
		# The retry prepares its changes again and, as the routine asks first, asks again: only
		# the item not made yet is on the new card.
		self.assertEqual(self.run_row(retry).status, "waiting_approval")
		self.assertEqual(self.run_row(self.approve_and_resume(retry).name).status, "completed")
		self.assertEqual(self.todos(), 4)  # the first item was not made again
		retry_steps = self.steps_of(retry)
		self.assertEqual(
			[(s.step_no, s.step) for s in retry_steps], [(2, "prepare"), (2, "erp.create_draft")]
		)
		with _as(OWNER):
			self.assertEqual(api_routines.retry_run(run)["data"]["name"], retry)
		with _as(OTHER), self.assertRaises(frappe.PermissionError):
			api_routines.retry_run(run)

	def test_transient_erp_error_retried_permission_error_not(self):
		busy = {"ok": False, "error": {"code": "RetryLaterError", "message": "Busy.", "kind": "retry_later"}}
		ok = {"ok": True, "data": [{"name": "x"}]}
		with patch("jarvis.api._dispatch_and_wrap", side_effect=[busy, busy, ok]) as wrap:
			run = self.run_now(self.routine(self.list_step()))
		self.assertEqual(wrap.call_count, 3)
		self.assertEqual([c.args[0] for c in self.sleep.call_args_list], [5, 30])
		self.assertEqual(self.run_row(run).status, "completed")

		self.sleep.reset_mock()
		denied = {
			"ok": False,
			"error": {"code": "PermissionDeniedError", "message": "No read.", "kind": "fixable"},
		}
		with patch("jarvis.api._dispatch_and_wrap", side_effect=[denied, ok]) as wrap:
			run = self.run_now(self.routine(self.list_step()))
		self.assertEqual(wrap.call_count, 1)
		self.sleep.assert_not_called()
		self.assertEqual(self.run_row(run).status, "failed")

	# save and run checks

	def test_unknown_step_name_refused_on_save(self):
		with self.assertRaises(frappe.ValidationError) as raised:
			self.routine(("erp.drop_table", {"doctype": "ToDo"}))
		self.assertIn("erp.drop_table", str(raised.exception))
		with self.assertRaises(frappe.ValidationError):
			self.routine(("erp.list", {"doctype": "ToDo", "nope": 1}, "rows"))
		with self.assertRaises(frappe.ValidationError):  # a write that does not say what it sets
			self.routine(
				self.list_step(),
				("erp.create_draft", {"doctype": "ToDo", "values_from": "todos"}),
			)
		with self.assertRaises(frappe.ValidationError):  # an input that no earlier step makes
			self.routine(("notify.owner", {"body_from": "later.text"}))
		with self.assertRaises(frappe.ValidationError):  # the retired approval step
			self.routine(self.list_step(), ("gate.approval", {"show": ["x"], "input_from": "todos"}))

	def test_write_step_sets_only_fields_its_items_give(self):
		cases = {
			"field not read": {"doctype": "ToDo", "values_from": "todos", "fields": ["priority"]},
			"no field list": {"doctype": "ToDo", "values_from": "todos"},
		}
		for label, params in cases.items():
			with self.subTest(label), self.assertRaises(step_registry.VagueSteps):
				self.routine(self.list_step(), ("erp.create_draft", params))
		fetch_again = ("erp.list", {"doctype": "ToDo", "fields": ["name", "description"]}, "other")
		with self.assertRaises(frappe.ValidationError):  # a read after a change
			self.routine(
				self.list_step(),
				("erp.create_draft", {"doctype": "ToDo", "values_from": "todos", "fields": ["description"]}),
				fetch_again,
			)

	def test_step_tool_not_on_agent_refused_at_save_and_run(self):
		frappe.db.set_value(DOCTYPE, self.agent.name, "tools_json", '["get_list"]')
		with self.assertRaises(frappe.ValidationError) as raised:
			self.gated()
		self.assertIn("create_doc", str(raised.exception))
		frappe.db.set_value(DOCTYPE, self.agent.name, "tools_json", TOOLS)
		routine = self.gated()
		frappe.db.set_value(DOCTYPE, self.agent.name, "tools_json", '["get_list"]')
		with self.assertRaises(frappe.ValidationError):
			runner.start(routine, trigger="manual", run_user=OWNER)
		self.assertFalse(frappe.db.exists(RUN, {"routine": routine}))
		# Switched off later: a run already queued stops at the step.
		frappe.db.set_value(DOCTYPE, self.agent.name, "tools_json", TOOLS)
		run = runner.start(routine, trigger="manual", run_user=OWNER)
		frappe.db.set_value(DOCTYPE, self.agent.name, "tools_json", '["get_list"]')
		runner.execute(run)
		row = self.run_row(run)
		self.assertEqual(row.status, "failed")
		self.assertIn("create_doc", row.error)
		# Switching the routine off still works after the tool was removed.
		routine_store.set_enabled(routine, False, owner=OWNER)

	def test_non_owner_cannot_run_routine(self):
		routine = self.routine(self.list_step())
		self.share(OTHER)
		with self.assertRaises(frappe.PermissionError):
			runner.start(routine, trigger="manual", run_user=OTHER)
		with _as(OTHER), self.assertRaises(frappe.PermissionError):
			api_routines.run_routine_now(routine)
		with _as(OTHER), self.assertRaises(frappe.PermissionError):
			api_routines.set_routine_enabled(routine, 1)
		self.assertFalse(frappe.db.exists(RUN, {"routine": routine}))

	def test_copy_routine_runs_as_copier(self):
		routine = self.routine(self.list_step())
		self.share(OTHER)
		with _as(OTHER):
			listed = api_routines.list_routines(self.agent.name)["data"]
			template = next(r for r in listed if r["name"] == routine)
			self.assertTrue(template["is_template"])
			self.assertFalse(template["is_owner"])
			copy = api_routines.copy_routine(routine)["data"]
		self.assertEqual(frappe.db.get_value(ROUTINE, copy["name"], ["routine_owner", "enabled"]), (OTHER, 0))
		self.assertTrue(copy["is_owner"])
		seen = []
		real = runner._read

		def spy(tool, args):
			seen.append(frappe.session.user)
			return real(tool, args)

		with _as(OTHER):
			run = api_routines.run_routine_now(copy["name"])["data"]
		self.assertEqual(run["run_user"], OTHER)
		with patch("jarvis.agents.runner._read", side_effect=spy):
			runner.execute(run["name"])
		self.assertEqual(seen, [OTHER])
		# The owner never sees the copier's run.
		with _as(OWNER):
			self.assertEqual(api_routines.list_agent_runs(self.agent.name)["data"], [])
			with self.assertRaises(frappe.PermissionError):
				api_routines.get_run(run["name"])
		with _as(OTHER):
			(dto,) = api_routines.list_agent_runs(self.agent.name)["data"]
		self.assertEqual(dto["name"], run["name"])
		self.assertEqual(dto["routine_title"], "AF routine")
		self.assertEqual(dto["steps"][0]["label"], "Step 1")

	def test_enabled_routine_stops_after_owner_unshared(self):
		self.share(OTHER)
		routine = self.routine(self.list_step(), owner=OTHER)
		routine_store.set_enabled(routine, True, owner=OTHER)
		self.share()  # unshared
		with self.assertRaises(frappe.PermissionError):
			runner.start(routine, trigger="schedule", run_user=OTHER, context={"dedupe_key": "k1"})
		self.share(OTHER)
		frappe.db.set_value("User", OTHER, "enabled", 0)
		self.addCleanup(lambda: frappe.db.set_value("User", OTHER, "enabled", 1))
		with self.assertRaises(frappe.PermissionError):
			runner.start(routine, trigger="document_event", run_user=OTHER, context={"dedupe_key": "k2"})
		frappe.db.set_value("User", OTHER, "enabled", 1)
		frappe.db.set_value(DOCTYPE, self.agent.name, "enabled", 0)
		with self.assertRaises(frappe.PermissionError):
			runner.start(routine, trigger="manual", run_user=OTHER)
		self.assertFalse(frappe.db.exists(RUN, {"routine": routine}))

	# set-aside rules (Amendments 8)

	INVOICE = {"type": "object", "required": ["name", "customer", "contact_email", "subject", "body"]}
	INVOICE_ROWS = {
		"A": {"name": "SINV-SA-A", "customer": "Acme", "contact_email": "a@example.com"},
		"B": {"name": "SINV-SA-B", "customer": "Bharat", "contact_email": None},
		"C": {"name": "SINV-SA-C", "customer": "Citadel", "contact_email": "c@example.com"},
		"D": {"name": "SINV-SA-D", "customer": "Delta", "contact_email": None},
	}
	TOOL_ERROR = (500, b'{"ok": false, "error": {"message": "tool_error"}}')

	def invoice_routine(self):
		keys = ["name", "customer", "contact_email", "subject", "body"]
		schema = {
			"type": "object",
			"required": keys,
			"properties": {k: {"type": "string"} for k in keys},
		}
		return self.routine(
			(
				"erp.list",
				{
					"doctype": "Sales Invoice",
					"fields": ["name", "customer", "contact_email"],
					"limit": 10,
				},
				"invoices",
			),
			(
				"think.json",
				{
					"prompt": "Write a reminder.",
					"input_from": "invoices",
					"for_each": True,
					"output_schema": schema,
					"validators": ["names_and_numbers_from_input"],
				},
				"mails",
			),
			(
				"erp.send_email",
				{
					"input_from": "mails",
					"to_from": "contact_email",
					"subject_from": "subject",
					"body_from": "body",
					"doctype": "Sales Invoice",
					"name_from": "name",
				},
			),
			ask_first=1,
		)

	def run_invoices(self, rows, *replies):
		fake, calls = model_route(*replies)
		read = {"ok": True, "data": [self.INVOICE_ROWS[k] for k in rows]}
		with (
			patch("jarvis.agents.runner._read", return_value=read),
			patch("jarvis.triggers.llm_task_client._call_route", side_effect=fake),
		):
			run = self.run_now(self.invoice_routine())
		return self.run_row(run), calls

	def reminder(self, key):
		row = self.INVOICE_ROWS[key]
		return {**row, "subject": f"About {row['name']}", "body": "Please pay."}

	def test_item_without_recipient_email_is_set_aside_before_the_model(self):
		row, calls = self.run_invoices("AB", self.reminder("A"))
		self.assertEqual(len(calls), 1)  # no model call for the invoice without an email
		self.assertEqual(row.model_calls, 1)
		self.assertNotIn("null", calls[0]["args"]["input"])
		self.assertEqual(row.status, "waiting_approval")
		(exc,) = json.loads(row.exceptions_json)
		self.assertEqual(
			exc["errors"],
			["Sales Invoice SINV-SA-B has no contact email. Add one to the sales invoice, then run again."],
		)
		self.assertEqual(exc["item"], 1)
		self.assertEqual(json.loads(row.state_json)["mails"][0]["name"], "SINV-SA-A")

	def test_run_continues_when_one_item_think_fails(self):
		row, calls = self.run_invoices("AC", self.TOOL_ERROR, self.reminder("C"))
		self.assertEqual(len(calls), 2)
		self.assertEqual(row.status, "waiting_approval")
		(exc,) = json.loads(row.exceptions_json)
		self.assertEqual(
			exc["errors"], ["The model did not answer for Sales Invoice SINV-SA-A. Try the run again later."]
		)
		self.assertEqual([m["name"] for m in json.loads(row.state_json)["mails"]], ["SINV-SA-C"])

	def test_run_fails_plainly_when_every_item_think_fails(self):
		row, calls = self.run_invoices("AC", self.TOOL_ERROR, self.TOOL_ERROR)
		self.assertEqual(len(calls), 2)
		self.assertEqual(row.status, "failed")
		self.assertEqual(
			row.error, "The model did not answer for any of the 2 items. Try the run again later."
		)

	def test_nothing_to_change_completes_with_plain_line(self):
		row, calls = self.run_invoices("BD")
		self.assertEqual(calls, [])
		self.assertEqual(row.model_calls, 0)
		self.assertEqual(row.status, "completed")
		self.assertEqual(row.error, "Nothing to change. 2 items were set aside.")
		self.assertFalse(row.approval_request)
		self.assertEqual(len(json.loads(row.exceptions_json)), 2)
		note = frappe.db.exists(
			"Notification Log",
			{"for_user": OWNER, "email_content": ["like", "%Nothing to change. 2 items were set aside.%"]},
		)
		self.assertTrue(note)

	# failures

	def test_failed_run_notifies_owner(self):
		routine = self.routine(("erp.list", {"doctype": "Item Price", "fields": ["name"]}, "prices"))
		self.run_now(routine)
		notes = frappe.get_all(
			"Notification Log", filters={"for_user": OWNER}, fields=["subject", "email_content"]
		)
		self.assertTrue(any("AF routine" in n.subject for n in notes), notes)
		self.assertTrue(any("Step 1" in (n.email_content or "") for n in notes), notes)

	def test_reaper_marks_stuck_run_failed(self):
		run = runner.start(self.routine(self.list_step()), trigger="manual", run_user=OWNER)
		old = now_datetime() - timedelta(minutes=31)
		frappe.db.set_value(RUN, run, {"status": "running", "modified": old}, update_modified=False)
		fresh = runner.start(self.routine(self.list_step()), trigger="manual", run_user=OWNER)
		frappe.db.set_value(RUN, fresh, "status", "running")
		runner.reap_stuck_runs()
		self.assertEqual(self.run_row(run).status, "failed")
		self.assertEqual(self.run_row(run).error, "The run stopped responding.")
		self.assertEqual(self.run_row(fresh).status, "running")

	def test_list_steps_is_the_registry(self):
		with _as(OWNER):
			data = api_routines.list_steps()["data"]
		self.assertEqual({row["step"] for row in data}, set(step_registry.STEPS))
		self.assertIn("erp.send_email", step_registry.STEPS)
		self.assertEqual(step_registry.STEPS["erp.list"].tools, ("get_list",))
