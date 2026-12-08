"""STEP-3: the RunDTO lists the drafts a run made (``drafts``), only the ones still in draft
that the session user may read, at most ``MAX_DRAFTS``."""

from __future__ import annotations

import json
from unittest.mock import patch

import frappe

from jarvis.agents import api_routines, draft_submit, runner
from jarvis.agents import steps as S
from jarvis.agents.steps import flow
from jarvis.tests._user_agent_helpers import OWNER, _as
from jarvis.tests.test_agents_engine_b2 import EngineCase
from jarvis.tests.test_agents_runner import RUN


class TestRunDrafts(EngineCase):
	def run_with(self, drafts) -> str:
		run = runner.start(self.routine(self.list_step()), trigger="manual", run_user=OWNER)
		state = {S.DRAFTS_KEY: drafts} if drafts is not None else {}
		frappe.db.set_value(RUN, run, "state_json", json.dumps(state))
		return run

	def todo(self) -> str:
		with _as(OWNER):
			return frappe.get_doc({"doctype": "ToDo", "description": f"{self.marker} d"}).insert().name

	def drafts_of(self, run) -> list:
		with _as(OWNER):
			return api_routines.get_run(run)["data"]["drafts"]

	def test_a_run_without_drafts_has_an_empty_list(self):
		self.assertEqual(self.drafts_of(self.run_with(None)), [])

	def test_a_draft_still_in_draft_is_listed_with_its_desk_url(self):
		name = self.todo()
		run = self.run_with([{"doctype": "ToDo", "name": name}])
		(found,) = self.drafts_of(run)
		self.assertEqual(
			{k: found[k] for k in ("doctype", "name", "url")},
			{"doctype": "ToDo", "name": name, "url": f"/app/todo/{name}"},
		)
		# STEP-3: the stamp the Submit button sends back, and no money on a ToDo
		self.assertEqual(found["modified"], str(frappe.db.get_value("ToDo", name, "modified")))
		self.assertIsNone(found["total"])
		self.assertFalse(found["priced"])

	def test_a_submitted_or_deleted_draft_is_left_out(self):
		name = self.todo()
		run = self.run_with([{"doctype": "ToDo", "name": name}, {"doctype": "ToDo", "name": "gone"}])
		frappe.db.set_value("ToDo", name, "docstatus", 1)
		self.assertEqual(self.drafts_of(run), [])

	def test_a_record_the_caller_may_not_read_is_never_returned(self):
		name = self.todo()
		run = self.run_with([{"doctype": "ToDo", "name": name}])
		with patch.object(frappe, "get_list", side_effect=frappe.PermissionError):
			self.assertEqual(self.drafts_of(run), [])

	def test_an_error_gives_an_empty_list(self):
		run = self.run_with([{"doctype": "ToDo", "name": "x"}])
		with patch.object(flow, "review_drafts", side_effect=ValueError("boom")):
			self.assertEqual(self.drafts_of(run), [])

	def test_the_list_is_cut_at_the_limit(self):
		many = [{"doctype": "ToDo", "name": f"T{i}", "url": f"/app/todo/T{i}"} for i in range(60)]
		run = self.run_with([{"doctype": "ToDo", "name": "x"}])
		with (
			patch.object(flow, "review_drafts", return_value=many),
			patch.object(draft_submit, "with_facts", side_effect=lambda found: found),
		):
			self.assertEqual(len(self.drafts_of(run)), api_routines.MAX_DRAFTS)
