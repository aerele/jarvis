"""The Runs view endpoints: the caller's own runs only, practice vs live, outcome words, the
records a run made, and a failed run's reason with its fix."""

from __future__ import annotations

import json
from unittest.mock import patch

import frappe

from jarvis.agents import api_run_view, run_summary, runner
from jarvis.agents import steps as S
from jarvis.tests._user_agent_helpers import OTHER, OWNER, _as
from jarvis.tests.test_agents_engine_b2 import EngineCase
from jarvis.tests.test_agents_runner import RUN, RUN_STEP


class TestRunView(EngineCase):
	def start(self, routine=None, trigger="manual") -> str:
		routine = routine or self.routine(self.list_step())
		return runner.start(routine, trigger=trigger, run_user=OWNER)

	def finish(self, run, status="completed", **values):
		frappe.db.set_value(RUN, run, {"status": status, **values})

	def step_row(self, run, step_no, step, status, code=None):
		frappe.get_doc(
			{
				"doctype": RUN_STEP,
				"run": run,
				"step_no": step_no,
				"step": step,
				"status": status,
				"error_code": code,
			}
		).insert(ignore_permissions=True)

	def detail(self, run) -> dict:
		with _as(OWNER):
			return api_run_view.get_run_view(run)["data"]

	def test_only_the_run_person_sees_a_run(self):
		routine = self.routine(self.list_step())
		run = self.start(routine)
		agent = frappe.db.get_value("Jarvis Routine", routine, "agent")
		with _as(OWNER):
			self.assertEqual([r["name"] for r in api_run_view.list_run_view(agent)["data"]], [run])
		with _as(OTHER):
			self.assertEqual(api_run_view.list_run_view(agent)["data"], [])
			with self.assertRaises(frappe.PermissionError):
				api_run_view.get_run_view(run)

	def test_a_dry_run_is_practice_and_any_other_is_live(self):
		self.assertEqual(self.detail(self.start(trigger="dry_run"))["kind"], "practice")
		self.assertEqual(self.detail(self.start(trigger="manual"))["kind"], "live")

	def test_a_done_run_lists_the_records_it_made(self):
		run = self.start()
		with _as(OWNER):
			todo = frappe.get_doc({"doctype": "ToDo", "description": f"{self.marker} made"}).insert().name
		self.finish(run, state_json=json.dumps({S.DRAFTS_KEY: [{"doctype": "ToDo", "name": todo}]}))
		out = self.detail(run)
		self.assertEqual(out["status"], "done")
		self.assertEqual(out["outcome"], "1 draft made")
		(rec,) = out["records"]
		self.assertEqual((rec["doctype"], rec["name"], rec["url"]), ("ToDo", todo, f"/app/todo/{todo}"))
		self.assertEqual(rec["status"], "Draft")

	def test_a_practice_run_shows_the_records_it_worked_on_and_the_mail_it_would_send(self):
		run = self.start(trigger="dry_run")
		with _as(OWNER):
			todo = frappe.get_doc({"doctype": "ToDo", "description": f"{self.marker} read"}).insert().name
		item = {
			"tool": "send_email",
			"args": {"recipients": "a@x.com"},
			"shown": {"subject": "Overdue", "text": "Hello. Please pay."},
			"check": {"doctype": "ToDo", "name": todo, "modified": None},
		}
		self.finish(run, state_json=json.dumps({S.GATE_KEY: {"1": {"items": [item]}}}))
		out = self.detail(run)
		self.assertEqual([(r["doctype"], r["name"]) for r in out["worked_on"]], [("ToDo", todo)])
		self.assertEqual(out["worked_on"][0]["url"], f"/app/todo/{todo}")
		self.assertEqual(
			out["would_send"], {"to": "a@x.com", "subject": "Overdue", "body": "Hello. Please pay."}
		)
		# a live run never shows a would-send, and a record she cannot read is left out
		live = self.start()
		self.finish(live, state_json=json.dumps({S.GATE_KEY: {"1": {"items": [item]}}}))
		self.assertIsNone(self.detail(live)["would_send"])
		with _as(OTHER):
			self.assertEqual(run_summary._worked_on([item], set()), [])

	def test_a_record_is_offered_for_submit_all_only_when_the_person_may_submit_it(self):
		# No approval workflow on the ToDo that stands in for a submittable record.
		self._start(patch("jarvis.agents.draft_submit.get_workflow_name", return_value=None))
		run = self.start()
		with _as(OWNER):
			todo = frappe.get_doc({"doctype": "ToDo", "description": f"{self.marker} sub"}).insert().name
			kept = {
				"doctype": "ToDo",
				"name": todo,
				"creation": str(frappe.db.get_value("ToDo", todo, "creation")),
			}
		self.finish(run, state_json=json.dumps({S.DRAFTS_KEY: [kept]}))
		self.assertTrue(self.detail(run)["records"][0]["modified"])
		self.assertFalse(self.detail(run)["records"][0]["can_submit"])  # no submit right on a ToDo
		with patch("frappe.has_permission", return_value=True):
			self.assertTrue(self.detail(run)["records"][0]["can_submit"])
		frappe.db.set_value(
			RUN, run, "state_json", json.dumps({S.DRAFTS_KEY: [{"doctype": "ToDo", "name": todo}]})
		)
		with patch("frappe.has_permission", return_value=True):
			self.assertFalse(
				self.detail(run)["records"][0]["can_submit"]
			)  # kept without its creation stamp: Open only

	def test_a_failed_sign_in_gives_the_reason_a_connect_fix_and_stops_the_steps(self):
		routine = self.routine(self.list_step(), self.write_step())
		run = self.start(routine)
		frappe.db.set_value(
			"Jarvis Routine Step",
			{"parent": routine, "step_no": 1},
			"params_json",
			json.dumps({"app": "gmail"}),
		)
		self.step_row(run, 1, "erp.list", "error", "sign_in_ended")
		self.finish(run, "failed", error="It stopped.")
		out = self.detail(run)
		self.assertEqual(out["status"], "failed")
		self.assertIn("sign-in has ended", out["reason"])
		self.assertTrue(out["made_nothing"])
		self.assertEqual(out["fix"]["kind"], "connect")
		self.assertEqual(out["fix"]["app_connect"]["app"], "gmail")
		self.assertEqual([s["state"] for s in out["steps"]], ["wrong"])

	def test_a_running_run_shows_the_step_in_hand(self):
		routine = self.routine(self.list_step(), self.write_step())
		run = self.start(routine)
		self.finish(run, "running")
		self.step_row(run, 1, "erp.list", "ok")
		out = self.detail(run)
		self.assertEqual([s["state"] for s in out["steps"]], ["ok", "running"])
		self.assertTrue(out["can_stop"])
