"""Routine runner loose ends: deleting with history, the server-only gate request,
the owner's approvals surfaces, and stopping a run (contract Amendments 6)."""

from __future__ import annotations

import json

import frappe

from jarvis.agents import api_agents, api_routines, routine_store, runner
from jarvis.agents import steps as S
from jarvis.chat import approvals_api
from jarvis.tests._user_agent_helpers import DOCTYPE, OTHER, OWNER, _as
from jarvis.tests.test_agents_runner import APPROVAL, RUN, RUN_STEP, SM_USER
from jarvis.tests.test_agents_runner import TestRoutineRunner as _Base

IN_PROGRESS = "This routine has a run in progress. Wait for it to finish or stop it first."
OTHERS = "Other people still have routines on this agent. Unshare it first."


class TestRunnerGaps(_Base):
	"""Reuses the runner fixtures; the inherited tests are switched off below."""

	def finished_run(self):
		routine = self.routine(self.list_step())
		run = self.run_now(routine)
		self.assertEqual(self.run_row(run).status, "completed")
		return routine, run

	def parked(self):
		routine = self.gated()
		run = self.run_now(routine)
		return routine, run, self.run_row(run).approval_request

	# 1. delete with history

	def test_delete_routine_removes_its_runs_and_steps(self):
		routine, run = self.finished_run()
		self.assertTrue(self.steps_of(run))
		routine_store.delete_routine(routine, owner=OWNER)
		self.assertFalse(frappe.db.exists("Jarvis Routine", routine))
		self.assertFalse(frappe.db.exists(RUN, run))
		self.assertFalse(frappe.db.exists(RUN_STEP, {"run": run}))

	def test_delete_routine_removes_a_stopped_runs_gate_request(self):
		routine, run, request = self.parked()
		with _as(OWNER):
			api_routines.stop_run(run)
		routine_store.delete_routine(routine, owner=OWNER)
		self.assertFalse(frappe.db.exists(APPROVAL, request))
		self.assertFalse(frappe.db.exists(RUN, run))

	def test_delete_routine_refused_while_a_run_is_queued(self):
		queued = runner.start(self.routine(self.list_step()), trigger="manual", run_user=OWNER)
		name = self.run_row(queued).routine
		with self.assertRaises(frappe.ValidationError) as ctx:
			routine_store.delete_routine(name, owner=OWNER)
		self.assertEqual(str(ctx.exception), IN_PROGRESS)
		self.assertTrue(frappe.db.exists("Jarvis Routine", name))
		self.assertTrue(frappe.db.exists(RUN, queued))

	def test_delete_routine_stops_a_run_that_only_waits_and_goes_ahead(self):
		routine, run, request = self.parked()
		routine_store.delete_routine(routine, owner=OWNER)
		self.assertFalse(frappe.db.exists("Jarvis Routine", routine))
		self.assertFalse(frappe.db.exists(RUN, run))
		self.assertFalse(frappe.db.exists(APPROVAL, request))

	def test_delete_routine_refused_for_a_running_run(self):
		routine, run = self.finished_run()
		frappe.db.set_value(RUN, run, "status", "running")
		with self.assertRaises(frappe.ValidationError):
			routine_store.delete_routine(routine, owner=OWNER)

	def test_delete_routine_of_another_person_still_permission_error(self):
		routine, _run = self.finished_run()
		with self.assertRaises(frappe.PermissionError):
			routine_store.delete_routine(routine, owner=OTHER)
		self.assertTrue(frappe.db.exists("Jarvis Routine", routine))

	def test_delete_agent_deletes_own_routines_and_their_runs(self):
		routine, run = self.finished_run()
		with _as(OWNER):
			api_agents.delete_agent(self.agent.name)
		self.assertFalse(frappe.db.exists(DOCTYPE, self.agent.name))
		self.assertFalse(frappe.db.exists("Jarvis Routine", routine))
		self.assertFalse(frappe.db.exists(RUN, run))

	def test_delete_agent_refused_while_another_person_has_a_routine(self):
		self.share(OTHER)
		self.routine(self.list_step(), owner=OTHER)
		mine = self.routine(self.list_step())
		with _as(OWNER), self.assertRaises(frappe.ValidationError) as ctx:
			api_agents.delete_agent(self.agent.name)
		self.assertEqual(str(ctx.exception), OTHERS)
		self.assertTrue(frappe.db.exists(DOCTYPE, self.agent.name))
		self.assertTrue(frappe.db.exists("Jarvis Routine", mine))

	def test_delete_agent_with_a_waiting_run_stops_it_and_deletes(self):
		routine, run, _request = self.parked()
		with _as(OWNER):
			api_agents.delete_agent(self.agent.name)
		self.assertFalse(frappe.db.exists(DOCTYPE, self.agent.name))
		self.assertFalse(frappe.db.exists("Jarvis Routine", routine))
		self.assertFalse(frappe.db.exists(RUN, run))

	def test_delete_agent_refused_while_a_run_is_running(self):
		routine, run, _request = self.parked()
		frappe.db.set_value(RUN, run, "status", "running")
		with _as(OWNER), self.assertRaises(frappe.ValidationError) as ctx:
			api_agents.delete_agent(self.agent.name)
		self.assertEqual(str(ctx.exception), IN_PROGRESS)
		self.assertTrue(frappe.db.exists("Jarvis Routine", routine))
		self.assertTrue(frappe.db.exists(DOCTYPE, self.agent.name))

	# 2. the gate request is server-only

	def test_client_cannot_create_a_routine_request_or_name_a_run(self):
		_routine, run, _request = self.parked()
		for values in (
			{"source": "Routine"},
			{"source": "Routine", "routine_run": run},
			{"routine_run": run},
		):
			with self.subTest(values=values), _as(OWNER), self.assertRaises(frappe.PermissionError):
				frappe.get_doc({"doctype": APPROVAL, "title": "x", "question": "x", **values}).insert()

	def test_client_cannot_attach_a_run_to_an_existing_request(self):
		_routine, run, _request = self.parked()
		# A System Manager may write any approval request (has_approval_permission), so for
		# them only the server-only field guard stands between a save and naming a run:
		# the harmless save must pass and the run must be refused, through the same ORM
		# save a client call makes, with no server flag.
		with _as(SM_USER):
			doc = frappe.get_doc({"doctype": APPROVAL, "title": "x", "question": "x"}).insert()
			doc.title = "y"
			doc.save()
			doc.reload()
			doc.routine_run = run
			with self.assertRaises(frappe.PermissionError):
				doc.save()
		self.assertFalse(frappe.db.get_value(APPROVAL, doc.name, "routine_run"))
		# A Jarvis User cannot even write a request outside their own conversation.
		with _as(OWNER):
			mine = frappe.get_doc({"doctype": APPROVAL, "title": "x", "question": "x"}).insert()
			mine.routine_run = run
			with self.assertRaises(frappe.PermissionError):
				mine.save()

	# 3. the owner sees and acts on the gate

	def listed(self, user):
		with _as(user):
			return [r["name"] for r in approvals_api.list_approvals("All")]

	def test_owner_lists_and_acts_on_the_gate_request(self):
		_routine, _run, request = self.parked()
		self.assertIn(request, self.listed(OWNER))
		with _as(OWNER):
			dto = approvals_api.get_approval(request)
		self.assertEqual((dto["can_act"], dto["source"]), (1, "Routine"))
		self.assertEqual(self.approve(request)["status"], "Approved")

	def test_nobody_else_sees_or_acts_on_the_gate_request(self):
		_routine, _run, request = self.parked()
		self.share(OTHER)
		frappe.share.add(APPROVAL, request, OTHER, read=1, flags={"ignore_share_permission": True})
		for user in (OTHER, SM_USER):
			with self.subTest(user=user):
				self.assertNotIn(request, self.listed(user))
				with _as(user), self.assertRaises(frappe.PermissionError):
					approvals_api.get_approval(request)
				with self.assertRaises(frappe.PermissionError):
					self.approve(request, user=user)
		self.assertEqual(frappe.db.get_value(APPROVAL, request, "status"), "Pending")

	def test_may_act_on_a_routine_request_is_the_owner_only(self):
		_routine, _run, request = self.parked()
		doc = frappe.get_doc(APPROVAL, request)
		for user, expected in ((OWNER, True), (OTHER, False), (SM_USER, False)):
			with self.subTest(user=user), _as(user):
				self.assertEqual(approvals_api._may_act_on(None, doc), expected)

	def test_a_system_manager_still_acts_on_a_chat_request(self):
		with _as(SM_USER):
			self.assertTrue(approvals_api._may_act_on(None))

	def test_dismiss_and_restore_are_the_owners_and_dismiss_stops_the_run(self):
		_routine, run, request = self.parked()
		for user in (OTHER, SM_USER):
			with self.subTest(user=user), _as(user):
				with self.assertRaises(frappe.PermissionError):
					approvals_api.dismiss_approval(request)
				with self.assertRaises(frappe.PermissionError):
					approvals_api.restore_approval(request)
		self.assertEqual(self.run_row(run).status, "waiting_approval")
		with _as(OWNER):
			self.assertEqual(approvals_api.dismiss_approval(request)["status"], "Dismissed")
		self.assertEqual(self.run_row(run).status, "stopped")
		self.assertEqual(frappe.db.get_value(APPROVAL, request, "status"), "Dismissed")
		with _as(OWNER), self.assertRaises(frappe.ValidationError):
			approvals_api.restore_approval(request)
		self.assertEqual(frappe.db.get_value(APPROVAL, request, "status"), "Dismissed")

	def test_the_paged_list_hides_the_gate_from_others(self):
		_routine, _run, request = self.parked()
		for user, expected in ((OWNER, True), (OTHER, False), (SM_USER, False)):
			with self.subTest(user=user), _as(user):
				page = approvals_api.list_approvals_page(page_length=200)
				names = [r["name"] for r in (page["rows"])]
				self.assertEqual(request in names, expected)

	# 4. stop_run and the RunDTO approval

	def test_stop_run_stops_a_waiting_run_and_closes_its_request(self):
		_routine, run, request = self.parked()
		with _as(OWNER):
			dto = api_routines.stop_run(run)["data"]
		self.assertEqual((dto["name"], dto["status"], dto["approval"]), (run, "stopped", None))
		self.assertEqual(frappe.db.get_value(APPROVAL, request, "status"), "Dismissed")
		self.assertEqual(self.todos(), 2)
		runner.resume(run, OWNER)  # a stray job changes nothing
		self.assertEqual(self.run_row(run).status, "stopped")
		self.assertEqual(self.todos(), 2)
		self.assertIsNotNone(self.run_row(run).finished_at)

	def test_stop_run_stops_queued_and_running_runs(self):
		for status in ("queued", "running"):
			with self.subTest(status=status):
				run = runner.start(self.routine(self.list_step()), trigger="manual", run_user=OWNER)
				frappe.db.set_value(RUN, run, "status", status)
				with _as(OWNER):
					self.assertEqual(api_routines.stop_run(run)["data"]["status"], "stopped")
				runner.execute(run)
				self.assertEqual(self.run_row(run).status, "stopped")
				self.assertFalse(self.steps_of(run))

	def test_stop_run_refuses_a_finished_run_and_other_people(self):
		_routine, run = self.finished_run()
		with _as(OWNER), self.assertRaises(frappe.ValidationError):
			api_routines.stop_run(run)
		_routine, waiting, _request = self.parked()
		for user in (OTHER, SM_USER):
			with self.subTest(user=user), _as(user), self.assertRaises(frappe.PermissionError):
				api_routines.stop_run(waiting)
		self.assertEqual(self.run_row(waiting).status, "waiting_approval")

	def test_a_stopped_run_is_not_finished_as_completed(self):
		routine = self.routine(self.list_step())
		run = runner.start(routine, trigger="manual", run_user=OWNER)
		frappe.db.set_value(RUN, run, "status", "stopped")
		runner._drive(run)
		self.assertEqual(self.run_row(run).status, "stopped")

	def test_run_dto_carries_the_gate_for_a_waiting_run(self):
		_routine, run, request = self.parked()
		with _as(OWNER):
			approval = api_routines.get_run(run)["data"]["approval"]
		self.assertEqual((approval["name"], approval["status"], approval["can_act"]), (request, "Pending", 1))
		self.assertEqual(len(approval["items"]), 2)
		self.assertEqual(
			sorted(i["description"] for i in approval["items"]),
			[f"{self.marker} source 1", f"{self.marker} source 2"],
		)

	def test_run_dto_labels_the_item_keys_beside_the_unchanged_snapshot(self):
		_routine, run, _request = self.parked()
		with _as(OWNER):
			approval = api_routines.get_run(run)["data"]["approval"]
		self.assertEqual(approval["labels"]["description"], "Description")
		self.assertEqual(approval["labels"]["change"], "Change")
		# The planned keys are untouched.
		self.assertTrue(all(set(i) == {"change", "description"} for i in approval["items"]))

	def test_field_labels_use_the_meta_then_a_readable_name(self):
		from jarvis.agents.steps import plan

		labels = plan.field_labels("ToDo", ["description", "name", "priority", "no_such_field"])
		self.assertEqual(labels["description"], "Description")
		self.assertEqual(labels["priority"], "Priority")
		self.assertEqual(labels["name"], "ToDo")
		self.assertEqual(labels["no_such_field"], "No such field")
		self.assertEqual(plan.field_labels(None, ["actual_qty"]), {"actual_qty": "Actual qty"})

	def test_run_dto_approval_is_null_when_not_waiting(self):
		_routine, run = self.finished_run()
		with _as(OWNER):
			self.assertIsNone(api_routines.get_run(run)["data"]["approval"])
			rows = api_routines.list_agent_runs(self.agent.name)["data"]
		self.assertTrue(all("approval" in r for r in rows))

	def test_run_dto_items_are_capped_at_fifty(self):
		_routine, run, _request = self.parked()
		state = json.loads(self.run_row(run).state_json)
		snapshot = state[S.GATE_KEY][str(self.run_row(run).current_step)]
		snapshot["items"] = [{"shown": {"description": f"row {i}"}, "args": {}} for i in range(80)]
		frappe.db.set_value(RUN, run, "state_json", json.dumps(state))
		with _as(OWNER):
			self.assertEqual(len(api_routines.get_run(run)["data"]["approval"]["items"]), 50)

	def test_run_dto_items_are_the_approved_values_in_full(self):
		text = f"{self.marker} source 3 | a pipe\n" + "z" * 400
		with _as(OWNER):
			frappe.get_doc({"doctype": "ToDo", "description": text}).insert()
		stored = frappe.db.get_value(
			"ToDo", {"description": ["like", f"{self.marker} source 3%"]}, "description"
		)
		_routine, run, _request = self.parked()
		with _as(OWNER):
			approval = api_routines.get_run(run)["data"]["approval"]
		self.assertIn({"change": "Create a ToDo", "description": stored}, approval["items"])
		self.assertEqual(approval["will"], ["Will create 3 ToDo drafts."])


for _name in [n for n in dir(_Base) if n.startswith("test_")]:
	setattr(TestRunnerGaps, _name, None)  # the unittest loader skips a non-callable
