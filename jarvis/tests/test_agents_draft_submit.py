"""STEP-3: the person submits the drafts a routine made (``draft_submit``, the endpoint
``api_routines.submit_run_drafts``). A ToDo stands in for a submittable record: it is never
submitted for real, ``Document.submit`` is replaced by a function that sets ``docstatus`` and
records who called it. Nothing here commits; the Telegram side is in
``test_agents_telegram_experience``."""

from __future__ import annotations

import json
from unittest.mock import patch

import frappe
from frappe.model.document import Document

from jarvis.agents import access, api_controls, api_routines, draft_submit, runner
from jarvis.agents import steps as S
from jarvis.chat import user_agents
from jarvis.tests._user_agent_helpers import DOCTYPE, OTHER, OWNER, _as
from jarvis.tests.test_agents_engine_b2 import EngineCase
from jarvis.tests.test_agents_runner import RUN
from jarvis.tests.test_part3_security import _ensure_user


class TestDraftSubmit(EngineCase):
	def setUp(self):
		super().setUp()
		_ensure_user(OTHER, ["Jarvis User"])
		self.submitted_by: list[tuple[str, str]] = []
		self.fail_for: set[str] = set()
		self.addCleanup(frappe.set_user, "Administrator")

		def fake_submit(doc):
			if doc.name in self.fail_for:
				frappe.throw(f"The rules refused {doc.name}.")
			self.submitted_by.append((doc.name, frappe.session.user))
			frappe.db.set_value(doc.doctype, doc.name, "docstatus", 1)

		self._start(patch.object(Document, "submit", fake_submit))
		self.may = self._start(patch.object(draft_submit, "_may_submit", return_value=True))
		# A ToDo stands in for a submittable record, so no approval workflow may be on it; the tests
		# that want one patch it themselves (a workflow another test left would otherwise refuse all).
		self._start(patch.object(draft_submit, "get_workflow_name", return_value=None))

	def todo(self, label="d") -> str:
		with _as(OWNER):
			return frappe.get_doc({"doctype": "ToDo", "description": f"{self.marker} {label}"}).insert().name

	def run_of(self, names) -> str:
		run = runner.start(self.routine(self.list_step()), trigger="manual", run_user=OWNER)
		kept = [{"doctype": "ToDo", "name": n, "creation": self.created(n)} for n in names]
		frappe.db.set_value(RUN, run, "state_json", json.dumps({S.DRAFTS_KEY: kept}))
		return run

	def created(self, name) -> str:
		return str(frappe.db.get_value("ToDo", name, "creation"))

	def item(self, name, modified=None) -> dict:
		stamp = modified or str(frappe.db.get_value("ToDo", name, "modified"))
		return {"doctype": "ToDo", "name": name, "modified": stamp}

	def docstatus(self, name) -> int:
		return frappe.db.get_value("ToDo", name, "docstatus")

	# the rules of one record

	def test_a_draft_is_submitted_as_the_person_and_only_the_person(self):
		name = self.todo()
		run = self.run_of([name])
		with _as(OWNER):
			(result,) = draft_submit.submit(run, [self.item(name)], OWNER)
		self.assertTrue(result["ok"], result)
		self.assertEqual(result["message"], f"Submitted ToDo {name}.")
		self.assertEqual(self.docstatus(name), 1)
		self.assertEqual(self.submitted_by, [(name, OWNER)])

	def test_the_session_is_the_person_even_when_a_job_calls_it(self):
		name = self.todo()
		run = self.run_of([name])
		frappe.set_user("Administrator")
		draft_submit.submit(run, [self.item(name)], OWNER)
		self.assertEqual(self.submitted_by, [(name, OWNER)])
		self.assertEqual(frappe.session.user, "Administrator", "the caller's session is back")

	def test_the_persons_own_submit_right_decides(self):
		name = self.todo()
		run = self.run_of([name])
		self.may.return_value = False
		with _as(OWNER):
			(result,) = draft_submit.submit(run, [self.item(name)], OWNER)
		self.assertFalse(result["ok"])
		self.assertEqual(result["message"], f"You may not submit ToDo {name}.")
		self.assertEqual(self.docstatus(name), 0)
		self.assertEqual(self.submitted_by, [])

	def test_a_record_changed_after_it_was_shown_is_refused(self):
		name = self.todo()
		run = self.run_of([name])
		shown = self.item(name)
		frappe.db.set_value("ToDo", name, "description", f"{self.marker} edited", update_modified=True)
		with _as(OWNER):
			(result,) = draft_submit.submit(run, [shown], OWNER)
		self.assertFalse(result["ok"])
		self.assertIn("was changed after you saw it", result["message"])
		self.assertEqual(self.docstatus(name), 0)

	def test_a_record_that_is_no_longer_a_draft_or_is_gone_is_refused(self):
		name, other = self.todo("a"), self.todo("b")
		run = self.run_of([name, other, "nope"])
		frappe.db.set_value("ToDo", name, "docstatus", 1)
		with _as(OWNER):
			results = draft_submit.submit(
				run, [self.item(name), self.item(other, "2020-01-01 00:00:00"), self.item("nope")], OWNER
			)
		self.assertIn("is not a draft any more", results[0]["message"])
		self.assertIn("was changed after you saw it", results[1]["message"])
		self.assertIn("does not exist any more", results[2]["message"])
		self.assertFalse(any(r["ok"] for r in results))

	def test_an_item_with_no_stamp_is_refused(self):
		name = self.todo()
		run = self.run_of([name])
		with _as(OWNER):
			(result,) = draft_submit.submit(run, [{"doctype": "ToDo", "name": name, "modified": ""}], OWNER)
		self.assertFalse(result["ok"])
		self.assertIn("Reload the run", result["message"])

	def test_a_record_this_run_did_not_make_is_never_submitted(self):
		mine, not_mine = self.todo("a"), self.todo("b")
		run = self.run_of([mine])
		with _as(OWNER):
			results = draft_submit.submit(run, [self.item(not_mine)], OWNER)
		self.assertEqual(
			results[0]["message"], f"ToDo {not_mine} was not made by this run, so it was not submitted."
		)
		self.assertEqual(self.docstatus(not_mine), 0)
		self.assertEqual(self.submitted_by, [])

	def test_only_the_runs_own_person_may_submit_its_drafts(self):
		name = self.todo()
		run = self.run_of([name])
		with _as(OTHER), self.assertRaises(frappe.PermissionError):
			draft_submit.submit(run, [self.item(name)], OTHER)
		with self.assertRaises(frappe.PermissionError):
			draft_submit.submit("no-such-run", [self.item(name)], OWNER)
		self.assertEqual(self.submitted_by, [])

	# Submit all

	def test_one_record_failing_never_undoes_or_stops_the_others(self):
		a, b, c = self.todo("a"), self.todo("b"), self.todo("c")
		run = self.run_of([a, b, c])
		self.fail_for = {b}
		with _as(OWNER):
			results = draft_submit.submit(run, [self.item(n) for n in (a, b, c)], OWNER)
		self.assertEqual([r["ok"] for r in results], [True, False, True])
		self.assertEqual(results[1]["message"], f"ToDo {b} was not submitted: The rules refused {b}.")
		self.assertEqual([self.docstatus(n) for n in (a, b, c)], [1, 0, 1])

	def test_the_limiter_counts_records_not_calls(self):
		names = [self.todo(str(i)) for i in range(3)]
		run = self.run_of(names)
		with (
			patch("jarvis.api_errors._over_report_rate_limit", return_value=False) as limiter,
			_as(OWNER),
		):
			draft_submit.submit(run, [self.item(n) for n in names], OWNER)
		self.assertEqual(limiter.call_args.kwargs, {"cost": 3})

	def test_the_real_limiter_lets_fifty_records_a_minute_through_and_stops_the_next(self):
		probe = "submit-limit-probe@example.com"
		frozen = 1_800_000_000
		key = f"{frappe.local.site}:jarvis.{draft_submit.RATE_SCOPE}.{probe}.{frozen // 60}"
		frappe.cache.delete(key)
		self.addCleanup(frappe.cache.delete, key)
		self.addCleanup(setattr, frappe.flags, "in_test", frappe.flags.in_test)
		frappe.flags.in_test = False  # the limiter stands down under test; this test needs it
		with patch("jarvis.api_errors.time.time", return_value=frozen):
			self.assertEqual(draft_submit.RATE_PER_MIN, 50)
			self.assertFalse(draft_submit.over_limit(probe, 30))
			self.assertFalse(draft_submit.over_limit(probe, 20), "50 records in the minute is the ceiling")
			self.assertTrue(draft_submit.over_limit(probe, 1))

	def test_the_limiter_stops_a_flood_before_anything_is_submitted(self):
		name = self.todo()
		run = self.run_of([name])
		with (
			patch("jarvis.api_errors._over_report_rate_limit", return_value=True) as limiter,
			_as(OWNER),
			self.assertRaises(frappe.TooManyRequestsError),
		):
			draft_submit.submit(run, [self.item(name)], OWNER)
		self.assertEqual(limiter.call_args.args[:2], (OWNER, draft_submit.RATE_SCOPE))
		self.assertEqual(self.docstatus(name), 0)

	def test_the_items_a_client_sends_are_checked_in_shape_and_count(self):
		self.assertEqual(
			draft_submit.clean_items('[{"doctype": "ToDo", "name": "T1", "modified": "x"}]'),
			[{"doctype": "ToDo", "name": "T1", "modified": "x"}],
		)
		for bad in (None, [], "not json", [1], [{"doctype": "ToDo"}], [{"doctype": 1, "name": "x"}]):
			with self.subTest(bad=bad), self.assertRaises(frappe.ValidationError):
				draft_submit.clean_items(bad)
		many = [{"doctype": "ToDo", "name": f"T{i}"} for i in range(draft_submit.MAX_ITEMS + 10)]
		self.assertEqual(len(draft_submit.clean_items(many)), draft_submit.MAX_ITEMS)

	# the total on the confirm

	def test_the_total_adds_what_is_known_and_names_what_is_not(self):
		line = draft_submit.total_line(
			[
				{"priced": True, "total": 100.0, "currency": "INR"},
				{"priced": True, "total": 50.5, "currency": "INR"},
				{"priced": True, "total": None, "currency": None},
				{"priced": False, "total": None, "currency": None},
			]
		)
		self.assertTrue(line.startswith("Total: "), line)
		self.assertIn("150.50", line)
		self.assertIn("not counting 1", line)

	def test_the_total_is_never_a_guess(self):
		self.assertEqual(draft_submit.total_line([{"priced": True, "total": None}]), "Total: not known.")
		self.assertEqual(draft_submit.total_line([{"priced": False, "total": None}]), "")
		self.assertEqual(draft_submit.total_line([]), "")

	# the endpoint

	def test_the_endpoint_submits_and_returns_the_run_again(self):
		name, left = self.todo("a"), self.todo("b")
		run = self.run_of([name, left])
		with _as(OWNER):
			shown = api_routines.get_run(run)["data"]["drafts"]
			stamp = next(d["modified"] for d in shown if d["name"] == name)
			out = api_routines.submit_run_drafts(run, [{"doctype": "ToDo", "name": name, "modified": stamp}])
		data = out["data"]
		self.assertEqual(data["submitted"], 1)
		self.assertTrue(data["results"][0]["ok"])
		self.assertEqual([d["name"] for d in data["run"]["drafts"]], [left])

	def test_the_endpoint_takes_the_items_as_json_text(self):
		name = self.todo()
		run = self.run_of([name])
		with _as(OWNER):
			out = api_routines.submit_run_drafts(run, json.dumps([self.item(name)]))
		self.assertEqual(out["data"]["submitted"], 1)

	def test_the_endpoint_refuses_another_persons_run_and_a_tool_call(self):
		name = self.todo()
		run = self.run_of([name])
		with _as(OTHER), self.assertRaises(frappe.PermissionError):
			api_routines.submit_run_drafts(run, [self.item(name)])
		with (
			patch("jarvis.tools.registry.in_tool_dispatch", return_value=True),
			_as(OWNER),
			self.assertRaises(frappe.PermissionError) as raised,
		):
			api_routines.submit_run_drafts(run, [self.item(name)])
		self.assertIn("inside a tool", str(raised.exception))
		self.assertEqual(self.submitted_by, [])

	# the review of STEP-3 (W47): workflow, audit, switches, creation stamp

	# F1: a workflow doctype is never submitted from here

	def test_a_record_with_an_approval_workflow_is_never_submitted(self):
		name = self.todo()
		run = self.run_of([name])
		with patch.object(draft_submit, "get_workflow_name", return_value="Approval"), _as(OWNER):
			(result,) = draft_submit.submit(run, [self.item(name)], OWNER)
			(listed,) = draft_submit.current(run, OWNER)
		self.assertFalse(result["ok"])
		self.assertEqual(
			result["message"], f"ToDo {name} goes through an approval workflow. Open it to move it on."
		)
		self.assertEqual(self.docstatus(name), 0)
		self.assertEqual(self.submitted_by, [])
		self.assertTrue(listed["workflow"])
		self.assertFalse(listed["can_submit"], "Open only")

	def test_the_run_view_lists_a_draft_that_can_be_submitted_with_can_submit_true(self):
		name = self.todo()
		run = self.run_of([name])
		with _as(OWNER):
			(shown,) = api_routines.get_run(run)["data"]["drafts"]
		self.assertTrue(shown["can_submit"])
		self.assertFalse(shown["workflow"])
		self.assertNotIn("creation", shown)

	# F2: one durable audit row per submitted record

	def writes(self, run) -> list:
		return frappe.get_all(
			"Jarvis Agent Write",
			filters={"provenance_name": run},
			fields=["actor", "tool", "outcome", "provenance", "ref_doctype", "ref_name", "agent"],
			order_by="creation asc",
		)

	def test_a_submit_leaves_one_audit_row_per_record_and_activity_shows_it(self):
		a, b, c = self.todo("a"), self.todo("b"), self.todo("c")
		run = self.run_of([a, b, c])
		self.fail_for = {b}
		with _as(OWNER):
			draft_submit.submit(run, [self.item(n) for n in (a, b, c)], OWNER)
		self.assertEqual(
			self.writes(run),
			[
				{
					"actor": OWNER,
					"tool": "submit_doc",
					"outcome": "applied",
					"provenance": "approval",
					"ref_doctype": "ToDo",
					"ref_name": n,
					"agent": self.agent.name,
				}
				for n in (a, c)
			],
		)
		rows = [
			api_controls._activity_row(r, OWNER, False)
			for r in api_controls._activity_rows(self.agent.name, None, 0, 20)
		]
		mine = [r for r in rows if r["run"] == run]
		self.assertEqual(sorted(r["record"]["name"] for r in mine), sorted([a, c]))
		self.assertEqual({r["change"] for r in mine}, {"Submitted"})
		self.assertEqual({r["approved_by"] for r in mine}, {OWNER})
		self.assertFalse(any(r["run_by_itself"] for r in mine))

	def test_a_refused_submit_leaves_no_audit_row(self):
		name = self.todo()
		run = self.run_of([name])
		self.may.return_value = False
		with _as(OWNER):
			draft_submit.submit(run, [self.item(name)], OWNER)
		self.assertEqual(self.writes(run), [])

	# F3: the web path follows the same switches as Telegram

	def test_the_web_path_stops_when_the_agent_is_off_or_lost_or_the_site_is_paused(self):
		name = self.todo()
		run = self.run_of([name])

		def attempt(sentence):
			with _as(OWNER), self.assertRaises(frappe.PermissionError) as raised:
				api_routines.submit_run_drafts(run, [self.item(name)])
			self.assertIn(sentence, str(raised.exception))

		with self.subTest("agent off"):
			frappe.db.set_value(DOCTYPE, self.agent.name, "enabled", 0)
			attempt(draft_submit.AGENT_OFF)
			frappe.db.set_value(DOCTYPE, self.agent.name, "enabled", 1)
		with self.subTest("access revoked"), patch.object(access, "may_use", return_value=False):
			attempt(draft_submit.AGENT_OFF)
		with self.subTest("site paused"):
			self.pause(True)
			attempt(user_agents.PAUSED_SENTENCE)
			self.pause(False)
		self.assertEqual(self.docstatus(name), 0)
		self.assertEqual(self.submitted_by, [])
		self.assertEqual(self.writes(run), [])

	# F5: a name that is reused is not the run's draft

	def run_kept(self, kept) -> str:
		run = runner.start(self.routine(self.list_step()), trigger="manual", run_user=OWNER)
		frappe.db.set_value(RUN, run, "state_json", json.dumps({S.DRAFTS_KEY: kept}))
		return run

	def test_a_name_reused_by_another_record_is_not_listed_and_never_submitted(self):
		name = self.todo()
		stale = "2020-01-01 00:00:00.000000"
		run = self.run_kept([{"doctype": "ToDo", "name": name, "creation": stale}])
		with _as(OWNER):
			self.assertEqual(api_routines.get_run(run)["data"]["drafts"], [])
			(result,) = draft_submit.submit(run, [self.item(name)], OWNER)
		self.assertEqual(result["message"], f"ToDo {name} was not made by this run, so it was not submitted.")
		self.assertEqual(self.docstatus(name), 0)

	def test_a_run_kept_before_the_creation_stamp_gives_open_only(self):
		name = self.todo()
		run = self.run_kept([{"doctype": "ToDo", "name": name}])
		with _as(OWNER):
			(shown,) = api_routines.get_run(run)["data"]["drafts"]
			(result,) = draft_submit.submit(run, [self.item(name)], OWNER)
		self.assertFalse(shown["can_submit"])
		self.assertEqual(shown["url"], f"/app/todo/{name}")
		self.assertEqual(
			result["message"], f"ToDo {name} cannot be submitted from here. Open it and submit it there."
		)
		self.assertEqual(self.submitted_by, [])

	def test_keep_draft_stores_the_creation_time(self):
		name = self.todo()
		state = {}
		with patch.object(frappe, "get_meta", return_value=frappe._dict(is_submittable=1)):
			with patch.object(S, "_creation_of", return_value="2026-12-07 10:00:00.250000"):
				S.keep_draft(state, "Sales Invoice", "SINV-1")
		self.assertEqual(
			state[S.DRAFTS_KEY],
			[{"doctype": "Sales Invoice", "name": "SINV-1", "creation": "2026-12-07 10:00:00.250000"}],
		)
		self.assertEqual(S._creation_of("ToDo", name), self.created(name))
		self.assertIsNone(S._creation_of("ToDo", "no-such-todo"))
