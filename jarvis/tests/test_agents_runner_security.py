"""Routine runner security fixes (contract Amendments 7): what the approver saw is what
is written, recipients and targets come from fetched records, the reaper race, caps,
limits and the run row guard. Each test is named for the attack it stops.

Model calls are mocked at ``llm_task_client._call_route``; commit, enqueue and the
backoff sleep are patched by the base fixtures."""

from __future__ import annotations

import json
from datetime import timedelta
from unittest.mock import patch

import frappe
from frappe.utils import now_datetime

from jarvis.agents import door, routine_store, runner, triggers
from jarvis.agents import steps as S
from jarvis.agents.steps import flow
from jarvis.tests._user_agent_helpers import OTHER, OWNER, _as
from jarvis.tests.test_agents_runner import APPROVAL, RUN, SM_USER, TOOLS, model_route
from jarvis.tests.test_agents_runner import TestRoutineRunner as _Base

ROUTE = "jarvis.triggers.llm_task_client._call_route"
START = "jarvis.agents.runner.start"


class TestRunnerSecurity(_Base):
	"""Reuses the runner fixtures; the inherited tests are switched off below."""

	# helpers

	def long_todo(self, text: str) -> str:
		with _as(OWNER):
			doc = frappe.get_doc({"doctype": "ToDo", "description": text}).insert()
		return doc.name

	def written(self):
		"""Patch ``runner._write`` with a spy that keeps every (tool, args) and writes."""
		real = runner._write
		seen = []

		def spy(tool, args, run_name):
			seen.append((tool, json.loads(json.dumps(args, default=str))))
			return real(tool, args, run_name)

		return patch("jarvis.agents.runner._write", side_effect=spy), seen

	def ctx_for(self, run: str, state: dict, step_no: int) -> S.StepContext:
		return S.StepContext(
			run=run,
			routine=self.run_row(run).routine,
			title="AF routine",
			agent=self.agent.name,
			run_user=OWNER,
			step_no=step_no,
			label="Gate",
			state=state,
			max_items=50,
			max_model_calls=60,
			model_calls=0,
		)

	def rows(self, *steps) -> list[dict]:
		return [
			{
				"step_no": i + 1,
				"step": s[0],
				"params_json": json.dumps(s[1]),
				"out": s[2] if len(s) > 2 else "",
			}
			for i, s in enumerate(steps)
		]

	def a_run(self) -> str:
		return runner.start(self.routine(self.list_step()), trigger="manual", run_user=OWNER)

	# B1: what the approver saw is what is written

	def test_gate_shows_exactly_what_is_written(self):
		text = f"{self.marker} long\nline two | a pipe ``` a fence **bold** [a](link) & co\n" + "x" * 900
		name = self.long_todo(text)
		stored = frappe.db.get_value("ToDo", name, "description")
		routine = self.routine(
			(
				"erp.list",
				{"doctype": "ToDo", "filters": {"name": name}, "fields": ["name", "description"]},
				"todos",
			),
			("gate.approval", {"show": ["description"], "input_from": "todos"}),
			("erp.create_draft", {"doctype": "ToDo", "values_from": "todos", "fields": ["description"]}),
		)
		run = self.run_now(routine)
		row = self.run_row(run)
		card = frappe.db.get_value(APPROVAL, row.approval_request, "context_md")
		self.assertIn(stored, card)  # in full, newlines, pipes and fences kept
		with _as(OWNER):
			from jarvis.agents import api_routines

			approval = api_routines.get_run(run)["data"]["approval"]
		self.assertEqual(approval["items"], [{"description": stored}])
		self.assertTrue(any("Will create 1 ToDo draft" in line for line in approval["will"]))
		spy, seen = self.written()
		with spy:
			self.approve_and_resume(run)
		self.assertEqual(seen, [("create_doc", {"doctype": "ToDo", "values": {"description": stored}})])

	def test_long_value_goes_to_exceptions_not_to_gate(self):
		self.long_todo(f"{self.marker} source 3 " + "y" * 6000)
		run = self.run_now(self.gated())
		row = self.run_row(run)
		card = frappe.db.get_value(APPROVAL, row.approval_request, "context_md")
		self.assertNotIn("y" * 100, card)
		exceptions = json.loads(row.exceptions_json)
		self.assertEqual(len(exceptions), 1)
		self.assertIn("too long", json.dumps(exceptions))
		self.assertEqual(self.approve_and_resume(run).status, "completed")
		self.assertEqual(self.todos(), 5)  # 3 sources + 2 drafts: the long one was not offered

	def test_value_the_card_cannot_show_exactly_goes_to_exceptions(self):
		rows = [
			{"description": f"{self.marker} plain & fine"},
			{"description": "Hello <!-- hidden from the card --> there"},
			{"description": "<script>alert(1)</script>"},
			{"description": "Hi <Name> & co"},
			{"description": "line one\n```\nnot in the block"},
		]
		routine = self.routine(
			("gate.approval", {"show": ["description"], "input_from": "context.rows"}),
			(
				"erp.create_draft",
				{"doctype": "ToDo", "values_from": "context.rows", "fields": ["description"]},
			),
		)
		run = self.run_now(routine, context={"rows": rows})
		row = self.run_row(run)
		card = frappe.db.get_value(APPROVAL, row.approval_request, "context_md")
		self.assertIn(f"{self.marker} plain & fine", card)
		self.assertNotIn("<", card)
		self.assertEqual(len(json.loads(row.exceptions_json)), 4)
		spy, seen = self.written()
		with spy:
			self.assertEqual(self.approve_and_resume(run).status, "completed")
		self.assertEqual([a["values"]["description"] for _t, a in seen], [f"{self.marker} plain & fine"])

	def test_link_value_from_model_output_is_refused(self):
		run = self.a_run()
		rows = self.rows(
			("erp.list", {"doctype": "ToDo", "fields": ["name", "allocated_to"]}, "todos"),
			(
				"think.json",
				{"prompt": "x", "input_from": "todos", "output_schema": {"type": "object"}},
				"drafts",
			),
			("gate.approval", {"show": ["allocated_to", "description"], "input_from": "drafts"}),
			(
				"erp.create_draft",
				{"doctype": "ToDo", "values_from": "drafts", "fields": ["allocated_to", "description"]},
			),
		)
		drafts = [{"allocated_to": OTHER, "description": "x"}, {"allocated_to": OWNER, "description": "y"}]
		state = {
			S.STEPS_KEY: rows,
			"todos": [{"name": "T-1", "allocated_to": OWNER}],
			"drafts": drafts,
			S.SOURCES_KEY: {"drafts": [[["todos", 0]], [["todos", 0]]]},
			S.COMMITTED_KEY: [],
		}
		ctx = self.ctx_for(run, state, 3)
		with self.assertRaises(S.GateParked):
			flow.gate(ctx, {"show": ["allocated_to", "description"], "input_from": "drafts"})
		self.assertEqual(len(ctx.exceptions), 1)
		self.assertIn(OTHER, json.dumps(ctx.exceptions))
		(entry,) = state[S.GATE_KEY]["3"]["items"]
		self.assertEqual(entry["writes"]["4"]["args"]["values"], {"allocated_to": OWNER, "description": "y"})

	def test_write_reads_the_approved_snapshot_not_the_state(self):
		run = self.run_now(self.gated())
		state = json.loads(self.run_row(run).state_json)
		state["todos"][0]["description"] = "changed after approval"
		frappe.db.set_value(RUN, run, "state_json", json.dumps(state))
		spy, seen = self.written()
		with spy:
			self.approve_and_resume(run)
		self.assertNotIn("changed after approval", json.dumps(seen))
		self.assertEqual(len(seen), 2)

	def test_tampered_snapshot_is_not_written(self):
		run = self.run_now(self.gated())
		state = json.loads(self.run_row(run).state_json)
		gate = state[S.GATE_KEY]["2"]
		gate["items"][0]["writes"]["3"]["args"]["values"]["description"] = "forged"
		frappe.db.set_value(RUN, run, "state_json", json.dumps(state))
		row = self.approve_and_resume(run)
		self.assertEqual(row.status, "failed")
		self.assertEqual(self.todos(), 2)

	def test_recipient_with_comma_or_newline_refused(self):
		run = self.a_run()
		todo = self.a_todo()
		rows = self.rows(
			("erp.list", {"doctype": "ToDo", "fields": ["name", "owner"]}, "todos"),
			("gate.approval", {"show": ["name", "owner", "description"], "input_from": "todos"}),
			(
				"erp.send_email",
				{
					"input_from": "todos",
					"to_from": "owner",
					"subject_from": "description",
					"body_from": "description",
					"doctype": "ToDo",
					"name_from": "name",
				},
			),
		)
		bad = [f"{OWNER},{OTHER}", f"{OWNER}\nBcc: {OTHER}", f"{OWNER};{OTHER}", f"Me <{OWNER}>"]
		todos = [{"name": todo, "owner": v, "description": "hello"} for v in bad]
		state = {S.STEPS_KEY: rows, "todos": todos, S.COMMITTED_KEY: []}
		ctx = self.ctx_for(run, state, 2)
		self.assertEqual(
			flow.gate(ctx, {"show": ["name", "owner", "description"], "input_from": "todos"}), []
		)
		self.assertEqual(len(ctx.exceptions), len(bad))

	# B2: recipients and targets come from fetched records

	def test_recipient_from_model_output_is_refused(self):
		# End to end: the model plants an address no input record has.
		todo = self.a_todo()
		evil = "attacker@evil.example"
		planted = {"name": todo, "to": evil, "subject": "Hi", "body": "Hello"}
		fake, _calls = model_route(planted, planted)  # asked twice, refused twice
		schema = {
			"type": "object",
			"required": ["name", "to", "subject", "body"],
			"properties": {k: {"type": "string"} for k in ("name", "to", "subject", "body")},
		}
		routine = self.routine(
			(
				"erp.list",
				{"doctype": "ToDo", "filters": {"name": todo}, "fields": ["name", "owner"]},
				"todos",
			),
			(
				"think.json",
				{
					"prompt": "Write a mail.",
					"input_from": "todos",
					"output_schema": schema,
					"validators": ["names_and_numbers_from_input"],
					"for_each": True,
				},
				"mails",
			),
			("gate.approval", {"show": ["name", "to", "subject", "body"], "input_from": "mails"}),
			(
				"erp.send_email",
				{
					"input_from": "mails",
					"to_from": "to",
					"subject_from": "subject",
					"body_from": "body",
					"doctype": "ToDo",
					"name_from": "name",
				},
			),
		)
		with patch(ROUTE, side_effect=fake):
			run = self.run_now(routine)
		row = self.run_row(run)
		self.assertFalse(row.approval_request)
		self.assertIn(evil, row.exceptions_json or "", (row.status, row.error, self.steps_of(run)))
		# In code, without the validator: another fetched record's address is refused too.
		run = self.a_run()
		todos = [{"name": todo, "owner": OWNER}, {"name": "OTHER-TODO", "owner": OTHER}]
		rows = self.rows(
			("erp.list", {"doctype": "ToDo", "fields": ["name", "owner"]}, "todos"),
			("think.json", {"prompt": "x", "input_from": "todos", "output_schema": schema}, "mails"),
			("gate.approval", {"show": ["name", "to", "subject", "body"], "input_from": "mails"}),
			(
				"erp.send_email",
				{
					"input_from": "mails",
					"to_from": "to",
					"subject_from": "subject",
					"body_from": "body",
					"doctype": "ToDo",
					"name_from": "name",
				},
			),
		)
		mails = [
			{"name": todo, "to": OTHER, "subject": "s", "body": "b"},  # record 2's address on record 1
			{"name": todo, "to": OWNER, "subject": "s", "body": "b"},
		]
		state = {
			S.STEPS_KEY: rows,
			"todos": todos,
			"mails": mails,
			S.SOURCES_KEY: {"mails": [[["todos", 0]], [["todos", 0]]]},
			S.COMMITTED_KEY: [],
		}
		ctx = self.ctx_for(run, state, 3)
		with self.assertRaises(S.GateParked):
			flow.gate(ctx, {"show": ["name", "to", "subject", "body"], "input_from": "mails"})
		self.assertEqual(len(ctx.exceptions), 1)
		(entry,) = state[S.GATE_KEY]["3"]["items"]
		self.assertEqual(entry["writes"]["4"]["args"]["recipients"], OWNER)

	def test_update_target_from_model_output_is_refused(self):
		run = self.a_run()
		todo = self.a_todo()
		rows = self.rows(
			("erp.list", {"doctype": "ToDo", "fields": ["name"]}, "todos"),
			(
				"think.json",
				{"prompt": "x", "input_from": "todos", "output_schema": {"type": "object"}},
				"changes",
			),
			("gate.approval", {"show": ["name", "description"], "input_from": "changes"}),
			(
				"erp.update",
				{"doctype": "ToDo", "name_from": "name", "values_from": "changes", "fields": ["description"]},
			),
		)
		changes = [{"name": "SOMEONE-ELSES-TODO", "description": "x"}]
		state = {
			S.STEPS_KEY: rows,
			"todos": [{"name": todo}],
			"changes": changes,
			S.SOURCES_KEY: {"changes": [[["todos", 0]]]},
			S.COMMITTED_KEY: [],
		}
		ctx = self.ctx_for(run, state, 3)
		self.assertEqual(flow.gate(ctx, {"show": ["name", "description"], "input_from": "changes"}), [])
		self.assertEqual(len(ctx.exceptions), 1)
		self.assertEqual(state[S.GATE_KEY]["3"]["items"], [])

	def test_think_feeding_write_requires_validator(self):
		think = (
			"think.json",
			{"prompt": "x", "input_from": "todos", "output_schema": {"type": "object"}, "for_each": True},
			"mails",
		)
		check = ("check.rule", {"rule": "required_fields", "input_from": "mails"}, "kept")
		for label, middle, source in (("direct", (), "mails"), ("through a check", (check,), "kept")):
			with self.subTest(label), self.assertRaises(frappe.ValidationError) as raised:
				self.routine(
					self.list_step(),
					think,
					*middle,
					("gate.approval", {"show": ["description"], "input_from": source}),
					(
						"erp.create_draft",
						{"doctype": "ToDo", "values_from": source, "fields": ["description"]},
					),
				)
			self.assertIn("names_and_numbers_from_input", str(raised.exception))

	def test_validator_refuses_an_invented_address(self):
		from jarvis.agents import checks

		item = {"name": "T-1", "owner": OWNER}
		rule = ["names_and_numbers_from_input"]
		self.assertEqual(checks.validate({"name": "T-1", "to": OWNER}, {}, rule, [item]), [])
		self.assertTrue(checks.validate({"name": "T-1", "to": "x@evil.example"}, {}, rule, [item]))
		self.assertTrue(checks.validate({"name": "T-1", "contact_name": "Mallory"}, {}, rule, [item]))
		self.assertTrue(checks.validate({"name": "T-1", "cc": {"a": "x@evil.example"}}, {}, rule, [item]))

	# S1: the gate states the write target and the defaults

	def test_gate_states_the_write_target_and_defaults(self):
		routine = self.routine(
			self.list_step(),
			("gate.approval", {"show": ["description"], "input_from": "todos"}),
			(
				"erp.create_draft",
				{
					"doctype": "ToDo",
					"values_from": "todos",
					"fields": ["description"],
					"defaults": {"priority": "High"},
				},
			),
		)
		run = self.run_now(routine)
		card = frappe.db.get_value(APPROVAL, self.run_row(run).approval_request, "context_md")
		self.assertIn("Will create 2 ToDo drafts", card)
		self.assertIn("priority", card)
		self.assertIn("High", card)
		spy, seen = self.written()
		with spy:
			self.approve_and_resume(run)
		self.assertTrue(all(args["values"]["priority"] == "High" for _tool, args in seen))
		for key in ("owner", "docstatus", "parenttype", "modified_by", "_liked_by"):
			with self.subTest(key), self.assertRaises(frappe.ValidationError):
				self.routine(
					self.list_step(),
					("gate.approval", {"show": ["description"], "input_from": "todos"}),
					(
						"erp.create_draft",
						{
							"doctype": "ToDo",
							"values_from": "todos",
							"fields": ["description"],
							"defaults": {key: "x"},
						},
					),
				)

	# S3: the reaper race

	def test_reaped_job_cannot_commit(self):
		run, request = self.park()
		self.approve(request)
		real = runner._write
		calls = []

		def reaped_after_first(tool, args, run_name):
			calls.append(args)
			out = real(tool, args, run_name)
			# The reaper fails the run while this job is still alive.
			frappe.db.set_value(RUN, run, {"status": "failed", "error": runner.STUCK})
			return out

		with patch("jarvis.agents.runner._write", side_effect=reaped_after_first):
			runner.resume(run, OWNER)
		self.assertEqual(len(calls), 1)
		self.assertEqual(self.todos(), 3)
		row = self.run_row(run)
		self.assertEqual((row.status, row.error), ("failed", runner.STUCK))
		# A retry writes only the item the reaped job did not commit.
		self.forget_budget(self.agent.name)
		retry = runner.retry(run, OWNER)
		runner.execute(retry)
		self.assertEqual(self.todos(), 4)

	def test_job_that_lost_the_run_cannot_commit(self):
		run, request = self.park()
		self.approve(request)
		real = runner._write

		def stolen(tool, args, run_name):
			out = real(tool, args, run_name)
			frappe.db.set_value(RUN, run, "job_token", "another-job")
			return out

		with patch("jarvis.agents.runner._write", side_effect=stolen):
			runner.resume(run, OWNER)
		self.assertEqual(self.todos(), 3)

	def test_reaper_spares_a_run_with_a_fresh_heartbeat(self):
		run = self.a_run()
		old = now_datetime() - timedelta(minutes=31)
		frappe.db.set_value(
			RUN,
			run,
			{"status": "running", "modified": old, "heartbeat_at": now_datetime()},
			update_modified=False,
		)
		runner.reap_stuck_runs()
		self.assertEqual(self.run_row(run).status, "running")
		frappe.db.set_value(RUN, run, "heartbeat_at", old, update_modified=False)
		runner.reap_stuck_runs()
		self.assertEqual(self.run_row(run).status, "failed")

	def test_waiting_run_expires_after_seven_days(self):
		run, request = self.park()
		queued = self.a_run()
		old = now_datetime() - timedelta(days=8)
		for name in (run, queued):
			frappe.db.set_value(RUN, name, "modified", old, update_modified=False)
		fresh, fresh_request = self.park()
		runner.reap_stuck_runs()
		self.assertEqual(self.run_row(run).status, "stopped")
		self.assertEqual(frappe.db.get_value(APPROVAL, request, "status"), "Dismissed")
		self.assertEqual(self.run_row(queued).status, "stopped")
		self.assertEqual(self.run_row(fresh).status, "waiting_approval")
		self.assertEqual(frappe.db.get_value(APPROVAL, fresh_request, "status"), "Pending")

	# S4: caps

	def test_step_output_cap(self):
		huge = {"ok": True, "data": [{"name": "n" * 30_000} for _ in range(10)]}
		with patch("jarvis.agents.runner._read", return_value=huge):
			run = self.run_now(self.routine(self.list_step()))
		row = self.run_row(run)
		self.assertEqual(row.status, "failed")
		self.assertEqual(row.error, "This step returned too much data. Narrow the filters or the fields.")
		self.assertNotIn("todos", json.loads(row.state_json))
		# A think step over one big input is refused before any model call.
		fake, calls = model_route()
		think = (
			"think.json",
			{"prompt": "x", "input_from": "context.rows", "output_schema": {"type": "object"}},
			"summary",
		)
		with patch(ROUTE, side_effect=fake):
			run = self.run_now(self.routine(think), context={"rows": [{"n": "n" * 1000}] * 300})
		self.assertEqual(calls, [])
		self.assertEqual(self.run_row(run).status, "failed")

	def test_fetch_needs_an_explicit_field_list(self):
		for params in (
			{"doctype": "ToDo"},
			{"doctype": "ToDo", "fields": []},
			{"doctype": "ToDo", "fields": ["*"]},
			{"doctype": "ToDo", "fields": ["name", "`tabToDo`.*"]},
		):
			with self.subTest(params), self.assertRaises(frappe.ValidationError):
				self.routine(("erp.list", params, "rows"))
		with self.assertRaises(frappe.ValidationError):
			self.routine(("erp.get", {"doctype": "ToDo", "name": "x"}, "one"))

	# S5: limits

	def test_retry_keeps_model_calls(self):
		opps = [{"opportunity": "A", "customer": "B", "amount": 1.0}] * 2
		fake, _calls = model_route({"opportunity": "A", "customer": "B", "amount": 1.0, "subject": "s"})
		routine = self.routine(self.think_step(opps), max_model_calls=1)
		with patch(ROUTE, side_effect=fake):
			run = self.run_now(routine, context={"opps": opps})
		self.assertEqual(self.run_row(run).status, "stopped")
		self.forget_budget(self.agent.name)
		retry = runner.retry(run, OWNER)
		self.assertEqual(self.run_row(retry).model_calls, 1)
		fake, calls = model_route()
		with patch(ROUTE, side_effect=fake):
			runner.execute(retry)
		self.assertEqual(calls, [])
		self.assertEqual(self.run_row(retry).status, "stopped")

	def test_routine_rate_cap(self):
		routine = self.routine(self.list_step())
		key = runner._starts_key(routine)
		self.addCleanup(lambda: frappe.cache.delete(key))
		frappe.cache.delete(key)
		with patch("jarvis.agents.runner.MAX_STARTS_PER_HOUR", 2):
			for _i in range(2):
				first = runner.start(routine, trigger="manual", run_user=OWNER)
				frappe.db.set_value(RUN, first, "status", "completed")  # one run at a time
			with self.assertRaises(frappe.ValidationError) as ctx:
				runner.start(routine, trigger="manual", run_user=OWNER)
			self.assertEqual(str(ctx.exception), runner.TOO_OFTEN)
		self.assertEqual(door.runs_today(self.agent.name, OWNER), 2)  # the refused start used no budget

	def test_document_event_skipped_while_a_run_is_active(self):
		routine = self.routine(self.list_step())
		routine_store.set_enabled(routine, True, owner=OWNER)  # a trigger starts only a routine that is on
		runner.start(routine, trigger="manual", run_user=OWNER)
		with self.assertRaises(frappe.ValidationError):
			runner.start(
				routine,
				trigger="document_event",
				run_user=OWNER,
				context={"dedupe_key": f"{self.marker}-busy"},
			)
		self.assertEqual(frappe.db.count(RUN, {"routine": routine}), 1)

	def test_start_refused_after_admit_gives_the_run_back_once(self):
		routine = self.routine(self.list_step())
		self.enqueue.side_effect = RuntimeError("queue full")
		self.assertFalse(triggers._start(routine, "schedule", OWNER, {"dedupe_key": f"{self.marker}-refund"}))
		self.assertEqual(door.runs_today(self.agent.name, OWNER), 0)
		self.assertFalse(frappe.db.exists(RUN, {"routine": routine}))

	def test_touched_doc_does_not_retrigger(self):
		run = self.run_now(self.gated())
		self.approve_and_resume(run)
		made = [m["name"] for m in json.loads(self.run_row(run).state_json)["made"]]
		watcher = routine_store.save_routine(
			{
				"agent": self.agent.name,
				"title": "watch",
				"trigger_type": "document_event",
				"event_doctype": "ToDo",
				"event": "on_update",
				"steps": self.rows(self.list_step()),
			},
			owner=OWNER,
		)
		routine_store.set_enabled(watcher, True, owner=OWNER)
		triggers.clear_cache()
		self.addCleanup(triggers.clear_cache)
		self.assertIn(watcher, [r[0] for r in triggers._routine_map().get("ToDo", [])])
		sources = frappe.get_all(
			"ToDo", filters={"description": ["like", f"{self.marker} source%"]}, pluck="name"
		)
		fresh = next(n for n in sources if n not in made)  # a source record, not one the run wrote
		self.assertTrue(triggers.touched("ToDo", made[0]))
		self.assertFalse(triggers.touched("ToDo", fresh))
		with patch(START, return_value="RUN-X") as start:
			triggers.on_doc_event(frappe.get_doc("ToDo", made[0]), "on_update")
			start.assert_not_called()  # a touched record starts no routine at all
			triggers.on_doc_event(frappe.get_doc("ToDo", fresh), "on_update")
			# Other routines on the shared test site may also fire; this one must.
			self.assertIn(watcher, [c.args[0] for c in start.call_args_list])

	# nits

	def test_duplicate_step_no_refused(self):
		rows = self.rows(self.list_step(), ("erp.list", {"doctype": "ToDo", "fields": ["name"]}, "more"))
		rows[1]["step_no"] = 1
		with self.assertRaises(frappe.ValidationError):
			routine_store.save_routine({"agent": self.agent.name, "title": "dup", "steps": rows}, owner=OWNER)

	def test_notify_escapes_html(self):
		routine = self.routine(
			self.list_step(),
			("gate.approval", {"show": ["description"], "input_from": "todos"}),
			("notify.owner", {"template": "<img src=x onerror=alert(1)> {title}", "input_from": "todos"}),
			title=f"<b>{self.marker}</b>",
		)
		run = self.run_now(routine)
		self.approve_and_resume(run)
		notes = frappe.get_all(
			"Notification Log",
			filters={"for_user": OWNER, "subject": ["like", f"%{self.marker}%"]},
			fields=["subject", "email_content"],
		)
		self.assertTrue(notes)
		text = json.dumps([dict(n) for n in notes])
		self.assertIn("&lt;img", text)
		self.assertNotIn("<img", text)
		self.assertNotIn(f"<b>{self.marker}</b>", text)

	def test_event_doctype_deny_list(self):
		for doctype in ("Jarvis Routine Run", "Comment", "Communication", "Version", "Error Log"):
			with self.subTest(doctype), self.assertRaises(frappe.ValidationError):
				triggers.validate_condition(doctype, None, OWNER)
		triggers.validate_condition("ToDo", None, OWNER)
		routine = ("R-1", OWNER, "on_update")
		comment = frappe.get_doc({"doctype": "Comment", "comment_type": "Comment", "name": "C-1"})
		with (
			patch("jarvis.agents.triggers._routine_map", return_value={"Comment": [routine]}),
			patch("frappe.has_permission", return_value=True),
			patch(START, return_value="RUN-X") as start,
		):
			triggers.on_doc_event(comment, "on_update")
		start.assert_not_called()

	def test_run_fields_not_editable_by_owner(self):
		agent = self.make_agent(owner=SM_USER, tools_json=TOOLS, schedule_prompt="")
		self.forget_budget(agent.name)
		routine = self.routine(self.list_step(), owner=SM_USER, agent=agent.name)
		run = runner.start(routine, trigger="manual", run_user=SM_USER)
		meta = frappe.get_meta(RUN)
		for field in ("status", "state_json", "approval_request", "model_calls", "current_step"):
			self.assertTrue(meta.get_field(field).read_only, field)
		changes = {
			"status": "completed",
			"state_json": json.dumps({S.APPROVER_KEY: SM_USER}),
			"model_calls": 7,
			"current_step": 9,
		}
		for field, value in changes.items():
			with self.subTest(field), _as(SM_USER), self.assertRaises(frappe.PermissionError):
				doc = frappe.get_doc(RUN, run)
				doc.set(field, value)
				doc.save()
		with _as(SM_USER), self.assertRaises(frappe.PermissionError):
			frappe.get_doc(
				{
					"doctype": RUN,
					"routine": routine,
					"run_user": SM_USER,
					"status": "failed",
					"trigger": "manual",
				}
			).insert()
		self.assertEqual(self.run_row(run).status, "queued")

	def test_missing_and_not_yours_read_the_same(self):
		routine = self.routine(self.list_step())
		with self.assertRaises(frappe.PermissionError) as missing:
			runner.start("no-such-routine", trigger="manual", run_user=OWNER)
		with self.assertRaises(frappe.PermissionError) as not_yours:
			runner.start(routine, trigger="manual", run_user=OTHER)
		self.assertEqual(str(missing.exception), str(not_yours.exception))
		run = self.run_now(self.routine(("erp.list", {"doctype": "Item Price", "fields": ["name"]}, "p")))
		with self.assertRaises(frappe.PermissionError) as missing:
			runner.retry("no-such-run", OWNER)
		with self.assertRaises(frappe.PermissionError) as not_yours:
			runner.retry(run, OTHER)
		self.assertEqual(str(missing.exception), str(not_yours.exception))


for _name in [n for n in dir(_Base) if n.startswith("test_")]:
	setattr(TestRunnerSecurity, _name, None)  # the unittest loader skips a non-callable
