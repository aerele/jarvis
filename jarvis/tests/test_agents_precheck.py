"""W55: a routine that asks tries every change before its card (``agents.steps.trial``).

A change that can never save (ERPNext's own "Please enter Delivery Date") is set aside before
the person is asked; the card shows only the changes that passed; the trial leaves nothing
behind (rows, naming series, mail, jobs, after-commit callbacks); a run that fails after the
approval marks the approval ``Failed`` with the plain error.

The job's commit, the enqueue and the sleep are patched by the base fixtures. The real trial is
switched on here (``real_trial_check``); the other agent tests pass it through.
"""

from __future__ import annotations

import json
from unittest.mock import patch

import frappe
from frappe.utils import add_days, today

from jarvis.agents import error_words, runner
from jarvis.agents import steps as S
from jarvis.agents.steps import plan, trial
from jarvis.tests._user_agent_helpers import OWNER, _as
from jarvis.tests.test_agents_match_and_trust import MatchCase as _MatchCase
from jarvis.tests.test_agents_runner import APPROVAL
from jarvis.tests.test_agents_runner import TestRoutineRunner as _Base

BAD = "Urgent"  # a ToDo priority the site's own validation refuses


def _series() -> list:
	return [list(r) for r in frappe.db.sql("select name, current from tabSeries where name like 'SAL-ORD-%'")]


class TestPrecheckOfChanges(_Base):
	"""The generic mechanics, on ToDo drafts (the one doctype every site can make)."""

	real_trial_check = True

	# helpers

	def drafts_routine(self, **values) -> str:
		return self.routine(
			(
				"erp.create_draft",
				{
					"doctype": "ToDo",
					"values_from": "context.rows",
					"fields": ["description", "priority"],
				},
			),
			ask_first=values.pop("ask_first", 1),
			**values,
		)

	def rows(self, *priorities) -> list[dict]:
		return [
			{"description": f"{self.marker} draft {i}", "priority": priority}
			for i, priority in enumerate(priorities, start=1)
		]

	def ctx_for(self, run: str, state: dict) -> S.StepContext:
		return S.StepContext(
			run=run,
			routine=self.run_row(run).routine,
			title="AF routine",
			agent=self.agent.name,
			run_user=OWNER,
			step_no=1,
			label="Check",
			state=state,
			max_items=50,
			max_model_calls=60,
			model_calls=0,
		)

	def planned(self, rows: list[dict]):
		"""``(ctx, entries)`` of a ToDo plan built the way the run builds it."""
		run = runner.start(self.routine(self.list_step()), trigger="manual", run_user=OWNER)
		steps = [
			{
				"step_no": 1,
				"step": "erp.create_draft",
				"params_json": json.dumps(
					{"doctype": "ToDo", "values_from": "drafts", "fields": ["description", "priority"]}
				),
				"out": "",
			}
		]
		state = {S.STEPS_KEY: steps, "drafts": rows, S.COMMITTED_KEY: []}
		ctx = self.ctx_for(run, state)
		with _as(OWNER):
			entries = plan.build(ctx)
		self.assertEqual(len(entries), len(rows))
		return ctx, entries

	def snapshot(self, row) -> dict:
		return plan.snapshot(json.loads(row.state_json))[1]

	def made(self) -> int:
		"""ToDo drafts of this test (the two sources of the fixture start with 'source')."""
		return frappe.db.count("ToDo", {"description": ["like", f"{self.marker} draft%"]})

	def run_drafts(self, *priorities, **values):
		run = self.run_now(self.drafts_routine(**values), context={"rows": self.rows(*priorities)})
		return self.run_row(run)

	# the card shows only what passed

	def test_a_mix_of_good_and_bad_items_puts_only_the_good_ones_on_the_card(self):
		row = self.run_drafts("Low", BAD, "High")
		self.assertEqual(row.status, "waiting_approval")
		snap = self.snapshot(row)
		self.assertEqual([e["i"] for e in snap["items"]], [0, 2])
		card = frappe.db.get_value(APPROVAL, row.approval_request, "context_md")
		self.assertIn(f"{self.marker} draft 1", card)
		self.assertNotIn(f"{self.marker} draft 2", card)
		self.assertIn(f"{self.marker} draft 3", card)
		(set_aside,) = json.loads(row.exceptions_json)
		self.assertEqual((set_aside["step_no"], set_aside["item"], set_aside["code"]), (1, 1, "precheck"))
		# ST (TG-F1): a non-mandatory error shows the fixed invalid sentence, never the ERP's own words.
		self.assertEqual(
			set_aside["errors"][0],
			error_words.WORDS[error_words.INVALID].format(error_words.SLOT_OF[error_words.INVALID]),
		)
		notes = json.loads(row.state_json)[S.NOTES_KEY]
		self.assertTrue(notes[0].startswith("Item 2: "))
		self.assertEqual(self.made(), 0)  # nothing of the trial is left

	def test_when_every_item_is_bad_there_is_no_card_and_the_run_completes(self):
		row = self.run_drafts(BAD, BAD)
		self.assertEqual(row.status, "completed")
		self.assertFalse(row.approval_request)
		self.assertIn("Nothing to change. 2 items were set aside.", row.error)
		self.assertIn("Item 1: ", row.error)
		self.assertIn("Item 2: ", row.error)
		self.assertEqual(len(json.loads(row.exceptions_json)), 2)
		self.assertEqual(self.made(), 0)

	def test_one_bad_item_reads_like_one_item_set_aside(self):
		row = self.run_drafts(BAD)
		self.assertEqual(row.status, "completed")
		self.assertTrue(row.error.startswith("Nothing to change. 1 item was set aside. Item 1: "))

	def test_good_items_reach_the_card_and_the_approved_write_still_works(self):
		row = self.run_drafts("Low", "High")
		self.assertEqual(row.status, "waiting_approval")
		self.assertEqual(len(self.snapshot(row)["items"]), 2)
		self.assertEqual(self.made(), 0)  # asking made nothing
		done = self.approve_and_resume(row.name)
		self.assertEqual(done.status, "completed")
		self.assertEqual(self.made(), 2)
		# the approval says it landed
		self.assertEqual(frappe.db.get_value(APPROVAL, row.approval_request, "apply_status"), "Applied")

	def test_a_plan_that_does_not_ask_is_not_tried(self):
		by_itself = self.routine(
			self.list_step(),
			("erp.create_draft", {"doctype": "ToDo", "values_from": "todos", "fields": ["description"]}),
			ask_first=0,
		)
		with patch("jarvis.agents.runner._trial_write") as tried:
			run = self.run_now(by_itself)
		tried.assert_not_called()
		self.assertEqual(self.run_row(run).status, "completed")
		self.assertEqual(self.todos(), 4)  # 2 sources + 2 drafts

	def test_a_trial_that_raises_sets_the_item_aside_and_logs_one_error(self):
		# Error Log keeps the title of ``frappe.log_error`` in its ``method`` field.
		titles = {"method": ["like", "Routine trial failed%"]}
		before = frappe.db.count("Error Log", titles)
		with patch("jarvis.agents.runner._trial_write", side_effect=RuntimeError("boom")):
			row = self.run_drafts("Low")
		self.assertEqual(row.status, "completed")
		self.assertIn(trial.NOT_CHECKED, row.error)
		self.assertEqual(frappe.db.count("Error Log", titles), before + 1)

	def test_the_trial_is_capped_at_the_plan_cap(self):
		# SE: the cap is trial.TRIAL_MAX (20); the one past it passes untried.
		extra = trial.TRIAL_MAX + 1
		ctx, entries = self.planned(self.rows(*["Low"] * extra))
		seen = []

		def ok(tool, args, run):
			seen.append(args)
			return {"ok": True, "data": {"name": f"T-{len(seen)}"}}

		with patch("jarvis.agents.runner._trial_write", side_effect=ok):
			kept = trial.check(ctx, entries)
		self.assertEqual(len(seen), trial.TRIAL_MAX)
		self.assertEqual(len(kept), extra)

	# nothing is left behind

	def test_a_trial_leaves_no_mail_job_callback_or_realtime_event(self):
		ctx, entries = self.planned(self.rows("Low"))
		fired = []

		def side_effects(tool, args, run):
			frappe.sendmail(recipients=["precheck@example.com"], subject="precheck trial", message="x")
			frappe.enqueue("jarvis.agents.runner._sleep", seconds=0, enqueue_after_commit=True)
			frappe.db.after_commit.add(lambda: fired.append("after_commit"))
			frappe.publish_realtime("precheck_trial", {"x": 1}, after_commit=True)
			frappe.get_doc(
				{
					"doctype": "Communication",
					"communication_type": "Communication",
					"sent_or_received": "Sent",
					"subject": "precheck trial",
					"content": "x",
				}
			).insert(ignore_permissions=True)
			return {"ok": True, "data": {"name": "T-1"}}

		queue = frappe.db.count("Email Queue")
		comms = frappe.db.count("Communication", {"subject": "precheck trial"})
		callbacks = len(frappe.db.after_commit._functions)
		realtime = list(getattr(frappe.local, "_realtime_log", []))
		muted = frappe.flags.mute_emails
		with patch("jarvis.agents.runner._trial_write", side_effect=side_effects):
			kept = trial.check(ctx, entries)
		self.assertEqual(kept, entries)
		self.assertEqual(frappe.db.count("Email Queue"), queue)
		self.assertEqual(frappe.db.count("Communication", {"subject": "precheck trial"}), comms)
		self.assertEqual(len(frappe.db.after_commit._functions), callbacks)
		self.assertEqual(list(getattr(frappe.local, "_realtime_log", [])), realtime)
		self.assertEqual(fired, [])
		self.assertEqual(frappe.flags.mute_emails, muted)

	def test_a_failed_item_leaves_nothing_and_does_not_hide_the_next_one(self):
		ctx, entries = self.planned(self.rows(BAD, "Low"))
		with patch("jarvis.agents.runner._trial_write", wraps=runner._trial_write) as tried:
			kept = trial.check(ctx, entries)
		self.assertEqual(tried.call_count, 2)
		self.assertEqual([e["i"] for e in kept], [1])
		self.assertEqual(len(ctx.exceptions), 1)
		self.assertEqual(self.made(), 0)

	def test_the_trial_records_no_audit_row(self):
		ctx, entries = self.planned(self.rows("Low"))
		before = frappe.db.count("Jarvis Agent Write")
		trial.check(ctx, entries)
		self.assertEqual(frappe.db.count("Jarvis Agent Write"), before)

	# apply_status of the approval

	def test_a_run_that_fails_after_the_approval_marks_the_approval_failed(self):
		run, request = self.park()
		self.approve(request)
		refused = {
			"ok": False,
			"error": {"code": "InvalidArgumentError", "message": "Please enter Delivery Date"},
		}
		with patch("jarvis.agents.runner._write", return_value=refused):
			runner.resume(run, OWNER)
		self.assertEqual(self.run_row(run).status, "failed")
		row = frappe.db.get_value(APPROVAL, request, ["status", "apply_status", "apply_reason"], as_dict=True)
		self.assertEqual(row.status, "Approved")
		self.assertEqual(row.apply_status, "Failed")
		# SE9: the counts come first, then the run's plain error
		self.assertRegex(row.apply_reason, r"^0 of \d+ changes were written\. Please enter Delivery Date$")

	def test_a_rejected_approval_keeps_its_apply_status(self):
		run, request = self.park()
		self.approve(request, approve=0)
		self.assertEqual(self.run_row(run).status, "stopped")
		self.assertEqual(frappe.db.get_value(APPROVAL, request, "apply_status"), "Pending")

	# the inherited runner tests are not repeated here


for _name in [n for n in dir(_Base) if n.startswith("test_") and n not in vars(TestPrecheckOfChanges)]:
	setattr(TestPrecheckOfChanges, _name, None)  # the unittest loader skips a non-callable


class TestPrecheckSalesOrder(_MatchCase):
	"""The live fault (2026-12-07): a Sales Order made without a delivery date was put on the card,
	approved, and then refused by ERPNext's validate."""

	real_trial_check = True

	def setUp(self):
		super().setUp()
		reason = self.cannot_make_a_sales_order()
		if reason:
			self.skipTest(reason)

	@staticmethod
	def cannot_make_a_sales_order() -> str:
		""" "" when the site can really make a Sales Order, else the plain reason it cannot: a Company,
		a selling price list (the Company's own, or the Selling Settings one) and a Fiscal Year that
		covers today."""
		company = frappe.db.get_value("Company", {}, "name")
		if not company:
			return "the test site has no Company"
		price_list = frappe.db.get_single_value("Selling Settings", "selling_price_list")
		if not price_list and frappe.get_meta("Company").has_field("default_price_list"):
			price_list = frappe.db.get_value("Company", company, "default_price_list")
		if not price_list:
			return "the test site has no selling price list"
		try:
			from erpnext.accounts.utils import get_fiscal_year

			get_fiscal_year(today(), company=company)
		except Exception:
			return "the test site has no Fiscal Year that covers today"
		return ""

	def order_routine(self, *, dated: bool) -> str:
		# The test user has no default company, so the step names the site's own (a fixed value of
		# the saved step, as an owner would set it).
		company = frappe.db.get_value("Company", {}, "name")
		if not company:
			# A Sales Order needs a Company; a bare test site has none (CI's has one). The live owner
			# run on agents.localhost proves this case there (WAVES 2026-12-07).
			self.skipTest("the test site has no Company")
		defaults = {"company": company}
		if dated:
			defaults["delivery_date"] = add_days(today(), 7)
		steps = (
			self.think(),
			self.match_customer(),
			self.match_rows(),
			self.sales_order(defaults=defaults),
		)
		return self.routine(*steps, ask_first=1)

	def orders(self) -> int:
		return frappe.db.count("Sales Order", {"customer": self.customer})

	def test_a_sales_order_without_a_delivery_date_is_set_aside_before_the_card(self):
		row = self.run_mail(self.order_routine(dated=False))
		self.assertEqual(row.status, "completed")
		self.assertFalse(row.approval_request)
		self.assertIn("Nothing to change. 1 item was set aside.", row.error)
		self.assertIn("Item 1: Please enter Delivery Date", row.error)
		self.assertEqual(self.orders(), 0)

	def test_the_same_order_with_a_valid_date_reaches_the_card(self):
		row = self.run_mail(self.order_routine(dated=True))
		self.assertEqual(row.status, "waiting_approval", row.error)
		self.assertEqual(len(self.snapshot(row)["items"]), 1)
		self.assertEqual(self.orders(), 0)  # asking made nothing

	def test_the_naming_series_is_unchanged_by_the_trial(self):
		before = _series()
		row = self.run_mail(self.order_routine(dated=True))
		self.assertEqual(row.status, "waiting_approval", row.error)
		self.assertEqual(_series(), before)

	def test_the_approved_order_is_still_written(self):
		from jarvis.chat import approvals_api

		row = self.run_mail(self.order_routine(dated=True))
		self.assertEqual(row.status, "waiting_approval", row.error)
		with _as(OWNER):
			approvals_api.decide(row.approval_request, "Approve", 1)
		runner.resume(row.name, OWNER)
		self.assertEqual(self.run_row(row.name).status, "completed")
		self.assertEqual(self.orders(), 1)
		self.assertEqual(frappe.db.get_value(APPROVAL, row.approval_request, "apply_status"), "Applied")


del _Base, _MatchCase
