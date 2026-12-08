"""Routine engine, wave 3 (track B2): the pause inside a running routine, the start order
(door first, then the hourly count), a draft agent's "Try it", the dry run, the read-back
after each write and the money cap (BASE-6).

Reuses the runner fixtures (an agent, a routine helper; the job's commit, the enqueue and the
backoff sleep patched). A bare ``frappe.db.rollback`` (a best-effort notice path that failed)
is swallowed so it never drops the test's transaction; savepoint rollbacks still run."""

from __future__ import annotations

import json
from unittest.mock import patch

import frappe

from jarvis.agents import door, runner
from jarvis.agents import steps as S
from jarvis.agents.steps import flow, plan, readback
from jarvis.chat import user_agents
from jarvis.tests._user_agent_helpers import DOCTYPE, OWNER
from jarvis.tests.test_agents_runner import ROUTINE, RUN, RUN_STEP
from jarvis.tests.test_agents_runner import TestRoutineRunner as _Runner

SETTINGS = "Jarvis Settings"


class EngineCase(_Runner):
	def setUp(self):
		super().setUp()
		real = frappe.db.rollback

		def rollback(*args, **kwargs):
			if args or kwargs.get("save_point"):
				return real(*args, **kwargs)
			return None  # a bare rollback would end the test's own transaction

		self._start(patch.object(frappe.db, "rollback", side_effect=rollback))
		# Registered last, so it runs first: before the settings snapshot's restore commits.
		self.addCleanup(self._wipe)

	def _wipe(self):
		"""What a commit in the code under test (or the settings restore) could keep."""
		runs = frappe.get_all(RUN, filters={"run_user": OWNER}, pluck="name")
		if runs:
			frappe.db.delete(RUN_STEP, {"run": ["in", runs]})
			frappe.db.delete("Jarvis Approval Request", {"routine_run": ["in", runs]})
			frappe.db.delete("Jarvis Agent Write", {"provenance_name": ["in", runs]})
			frappe.db.delete(RUN, {"name": ["in", runs]})
		routines = frappe.get_all(ROUTINE, filters={"routine_owner": OWNER}, pluck="name")
		if routines:
			frappe.db.delete("Jarvis Routine Step", {"parent": ["in", routines]})
			frappe.db.delete(ROUTINE, {"name": ["in", routines]})
		frappe.db.delete("ToDo", {"description": ["like", f"{self.marker}%"]})
		frappe.db.delete("Notification Log", {"for_user": OWNER, "subject": ["like", "%AF routine%"]})

	def pause(self, on: bool = True):
		frappe.db.set_single_value(SETTINGS, user_agents.PAUSE_FLAG, 1 if on else 0)

	def write_step(self):
		return (
			"erp.create_draft",
			{"doctype": "ToDo", "values_from": "todos", "fields": ["description"]},
			"made",
		)

	def failed_runs(self, routine) -> int:
		return frappe.db.get_value(ROUTINE, routine, "failed_runs") or 0


# Item 1: the pause inside a running routine


class TestPauseInsideARun(EngineCase):
	def test_a_run_admitted_before_the_pause_runs_nothing(self):
		routine = self.routine(self.list_step(), self.write_step())
		run = runner.start(routine, trigger="manual", run_user=OWNER)
		self.pause()  # set behind the sweep's back: the job itself must notice
		runner.execute(run)
		row = self.run_row(run)
		self.assertEqual(row.status, "stopped")
		self.assertEqual(row.error, user_agents.PAUSED_SENTENCE)
		self.assertEqual(self.steps_of(run), [])
		self.assertEqual(self.todos(), 2)
		self.assertEqual(self.failed_runs(routine), 0, "a pause never counts to the switch-off")

	def test_a_pause_between_steps_stops_before_the_write(self):
		routine = self.routine(self.list_step(), self.write_step())
		run = runner.start(routine, trigger="manual", run_user=OWNER)
		# Paused once the first step is on record (any other caller sees the same switch).
		paused = lambda: bool(frappe.db.exists(RUN_STEP, {"run": run}))  # noqa: E731
		with patch.object(user_agents, "is_paused", side_effect=paused):
			runner.execute(run)
		row = self.run_row(run)
		self.assertEqual(row.status, "stopped")
		self.assertEqual(row.error, user_agents.PAUSED_SENTENCE)
		self.assertEqual([s.status for s in self.steps_of(run)], ["ok"])
		self.assertEqual(self.todos(), 2, "nothing written")

	def test_an_approved_run_resumed_while_paused_writes_nothing(self):
		run, request = self.park()
		self.approve(request)
		self.assertEqual(self.run_row(run).status, "queued")
		self.pause()
		runner.resume(run, OWNER)
		row = self.run_row(run)
		self.assertEqual(row.status, "stopped")
		self.assertEqual(row.error, user_agents.PAUSED_SENTENCE)
		self.assertEqual(self.todos(), 2)
		self.assertEqual([s.status for s in self.steps_of(run)], ["ok", "skipped"])

	def test_an_unreadable_switch_stops_the_run_too(self):
		routine = self.routine(self.list_step())
		run = runner.start(routine, trigger="manual", run_user=OWNER)
		real = frappe.db.get_single_value

		def broken(doctype, fieldname, *args, **kwargs):
			if fieldname == user_agents.PAUSE_FLAG:
				raise RuntimeError("database gone")
			return real(doctype, fieldname, *args, **kwargs)

		with patch.object(frappe.db, "get_single_value", side_effect=broken):
			runner.execute(run)
		self.assertEqual(self.run_row(run).status, "stopped")

	def test_without_a_pause_the_run_completes(self):
		run = self.run_now(self.routine(self.list_step(), self.write_step()))
		self.assertEqual(self.run_row(run).status, "completed")
		self.assertEqual(self.todos(), 4)


# Item 2: the door first, then the hourly count


class TestStartOrder(EngineCase):
	def setUp(self):
		super().setUp()
		self.routine_name = self.routine(self.list_step())
		key = runner._starts_key(self.routine_name)
		self.addCleanup(lambda: frappe.cache.delete(key))
		frappe.cache.delete(key)

	def starts_this_hour(self) -> int:
		raw = frappe.cache.get(runner._starts_key(self.routine_name))
		return int(raw.decode() if isinstance(raw, bytes) else raw or 0)

	def test_a_start_the_door_refuses_uses_no_hourly_start(self):
		self.pause()
		for _i in range(3):
			with self.assertRaises(user_agents.AgentsPausedError):
				runner.start(self.routine_name, trigger="manual", run_user=OWNER)
		self.assertEqual(self.starts_this_hour(), 0)
		self.assertFalse(frappe.db.exists(RUN, {"routine": self.routine_name}))

	def test_a_used_up_budget_uses_no_hourly_start(self):
		with patch.object(door, "DEFAULT_MAX_RUNS", 0), self.assertRaises(door.RunBudgetUsedError):
			runner.start(self.routine_name, trigger="manual", run_user=OWNER)
		self.assertEqual(self.starts_this_hour(), 0)

	def test_a_start_the_hourly_count_refuses_gives_its_run_back(self):
		with patch.object(runner, "MAX_STARTS_PER_HOUR", 1):
			first = runner.start(self.routine_name, trigger="manual", run_user=OWNER)
			frappe.db.set_value(RUN, first, "status", "completed")  # one run at a time
			with self.assertRaises(frappe.ValidationError) as raised:
				runner.start(self.routine_name, trigger="manual", run_user=OWNER)
		self.assertEqual(str(raised.exception), runner.TOO_OFTEN)
		self.assertEqual(door.runs_today(self.agent.name, OWNER), 1)
		self.assertEqual(self.starts_this_hour(), 2)

	def test_a_retry_counts_in_the_same_order(self):
		run = runner.start(self.routine_name, trigger="manual", run_user=OWNER)
		frappe.db.set_value(RUN, run, "status", "failed")
		before = self.starts_this_hour()
		self.pause()
		with self.assertRaises(user_agents.AgentsPausedError):
			runner.retry(run, OWNER)
		self.assertEqual(self.starts_this_hour(), before)


# Item 3 and SLC-RC2: "Try it" (a dry run) and the draft agent


class TestTryIt(EngineCase):
	def notices(self) -> int:
		return frappe.db.count("Notification Log", {"for_user": OWNER})

	def writes_of(self, run) -> int:
		return frappe.db.count("Jarvis Agent Write", {"provenance_name": run})

	def test_a_dry_run_prepares_the_plan_and_writes_nothing(self):
		routine = self.routine(self.list_step(), self.write_step(), ask_first=1)
		before = self.notices()
		run = self.run_now(routine, trigger=runner.DRY_RUN)
		row = self.run_row(run)
		self.assertEqual(row.status, "completed")
		self.assertFalse(row.error, "a finished test stores no error text")
		self.assertEqual(
			runner.test_line(json.loads(row.state_json)), f"{runner.TEST_DONE} Will create 2 ToDo drafts."
		)
		self.assertFalse(row.approval_request, "a test never asks, even with Ask me first")
		self.assertEqual(self.todos(), 2)
		self.assertEqual(self.writes_of(run), 0)
		self.assertEqual([s.step for s in self.steps_of(run)], ["erp.list", runner.PREPARE])
		state = json.loads(row.state_json)
		self.assertEqual(len(state[S.GATE_KEY]["2"]["items"]), 2)
		self.assertEqual(state.get(S.COMMITTED_KEY), [])
		self.assertEqual(self.notices(), before, "a test sends no notice")

	def test_a_dry_run_never_sends_the_owner_notice(self):
		routine = self.routine(
			self.list_step(), ("notify.owner", {"template": "Found {count}.", "input_from": "todos"})
		)
		before = self.notices()
		run = self.run_now(routine, trigger=runner.DRY_RUN)
		row = self.run_row(run)
		self.assertEqual(row.status, "completed")
		self.assertEqual(self.notices(), before)
		notice = self.steps_of(run)[-1]
		out = json.loads(notice.output_json)
		self.assertEqual((out["would_notify"], out["test"], out["text"]), (OWNER, True, "Found 2."))
		self.assertNotIn("sent_to", out)

	def test_a_failed_dry_run_does_not_count_to_the_switch_off(self):
		routine = self.routine(("erp.list", {"doctype": "Item Price", "fields": ["name"]}, "prices"))
		before = self.notices()
		run = self.run_now(routine, trigger=runner.DRY_RUN)
		self.assertEqual(self.run_row(run).status, "failed")
		self.assertEqual(self.failed_runs(routine), 0)
		self.assertEqual(self.notices(), before)
		# A real failure still counts.
		self.run_now(routine)
		self.assertEqual(self.failed_runs(routine), 1)

	def test_a_dry_run_leaves_a_waiting_real_run_alone(self):
		run, request = self.park()
		routine = self.run_row(run).routine
		with self.assertRaises(runner.RoutineBusy) as raised:
			runner.start(routine, trigger=runner.DRY_RUN, run_user=OWNER)
		self.assertEqual(str(raised.exception), runner.WAITS_FOR_ANSWER)
		self.assertEqual(self.run_row(run).status, "waiting_approval")
		self.assertEqual(frappe.db.get_value("Jarvis Approval Request", request, "status"), "Pending")

	def test_a_write_in_a_test_run_is_refused_if_it_is_ever_reached(self):
		ctx = S.StepContext(
			run="x",
			routine="x",
			title="",
			agent=self.agent.name,
			run_user=OWNER,
			step_no=2,
			label="",
			state={},
			max_items=50,
			max_model_calls=60,
			model_calls=0,
			test=True,
		)
		with self.assertRaises(S.StepError) as raised:
			runner._check_writer(ctx)
		self.assertEqual(raised.exception.code, "test_run")

	def test_the_door_kind_of_each_trigger(self):
		self.assertEqual(runner.door_kind(runner.DRY_RUN), "try")
		for trigger in ("manual", "schedule", "document_event"):
			self.assertEqual(runner.door_kind(trigger), "routine")


class TestDraftAgentTry(EngineCase):
	def setUp(self):
		super().setUp()
		self.draft = self.make_agent(agent_name="Draft bot", tools_json=self.agent.tools_json, is_draft=1)
		self.forget_budget(self.draft.name)
		self.draft_routine = self.routine(self.list_step(), self.write_step(), agent=self.draft.name)

	def test_the_owner_may_try_a_routine_of_a_draft(self):
		run = self.run_now(self.draft_routine, trigger=runner.DRY_RUN)
		row = self.run_row(run)
		self.assertEqual(row.status, "completed", row.error)
		self.assertFalse(row.error)
		self.assertEqual(self.todos(), 2)
		self.assertEqual(door.runs_today(self.draft.name, OWNER), 1, "a try counts as a run")

	def test_a_real_run_of_a_draft_is_refused_and_counts_nothing(self):
		for trigger in ("manual", "schedule", "document_event"):
			with self.subTest(trigger=trigger), self.assertRaisesRegex(frappe.PermissionError, "draft"):
				if trigger != "manual":
					frappe.db.set_value(ROUTINE, self.draft_routine, "enabled", 1)
				runner.start(self.draft_routine, trigger=trigger, run_user=OWNER)
		self.assertFalse(frappe.db.exists(RUN, {"routine": self.draft_routine}))
		self.assertEqual(door.runs_today(self.draft.name, OWNER), 0)

	def test_a_retry_of_a_try_stays_a_try(self):
		run = runner.start(self.draft_routine, trigger=runner.DRY_RUN, run_user=OWNER)
		frappe.db.set_value(RUN, run, "status", "failed")
		again = runner.retry(run, OWNER)
		self.assertEqual(self.run_row(again).trigger, runner.DRY_RUN)
		runner.execute(again)
		self.assertEqual(self.todos(), 2)


# Item 5: the money cap (BASE-6)


class _Meta:
	def __init__(self, fields):
		self.fields = set(fields)

	def has_field(self, name):
		return name in self.fields


class _PricedDoc:
	"""A stand-in record: its totals are qty x rate of its rows; base total = total x rate."""

	def __init__(self, doctype, fields=("grand_total", "base_grand_total", "company", "currency")):
		self.doctype, self.meta, self.data, self.calls = doctype, _Meta(fields), {}, []

	def update(self, values):
		self.data.update(values)
		for row in values.get("items") or []:
			row["doctype"] = "Child"  # what Frappe does to the rows it is given

	def get(self, key, default=None):
		return self.data.get(key, default)

	def set_missing_values(self):
		self.calls.append("set_missing_values")

	def calculate_taxes_and_totals(self):
		self.calls.append("calculate_taxes_and_totals")
		total = sum(r["qty"] * r["rate"] for r in self.data.get("items") or [])
		self.data["grand_total"] = total
		self.data["base_grand_total"] = total * self.data.get("conversion_rate", 1)


class TestOverCap(EngineCase):
	def setUp(self):
		super().setUp()
		# Whether ERPNext is on the test site or not: ToDo has no amount, anything else here has.
		self._start(patch.object(plan, "_has_money", side_effect=lambda doctype: doctype != "ToDo"))
		# Finding 5: a type whose total is elsewhere (here "Journal Entry") is never priced.
		self._start(
			patch.object(
				plan, "_known_total", side_effect=lambda doctype: doctype not in ("ToDo", "Journal Entry")
			)
		)

	def entry(self, tool="create_doc", doctype="Sales Invoice", **args):
		key = "values" if tool == "create_doc" else "changes"
		return {"tool": tool, "args": {"doctype": doctype, key: args}}

	def test_off_when_the_cap_is_zero_or_not_set(self):
		with patch.object(plan, "amount_of", return_value=(10**9, "INR")):
			self.assertEqual(plan.over_cap([self.entry()], 0), [])
			self.assertEqual(plan.over_cap([self.entry()], -5), [])
		self.assertEqual(plan.money_cap(None), 0.0)
		self.assertEqual(plan.money_cap(self.agent.name), 0.0, "default 0 = off")

	def test_the_agents_cap_is_read_fresh(self):
		frappe.db.set_value(DOCTYPE, self.agent.name, plan.CAP_FIELD, 1000)
		self.assertEqual(plan.money_cap(self.agent.name), 1000.0)
		frappe.db.set_value(DOCTYPE, self.agent.name, plan.CAP_FIELD, -1)
		self.assertEqual(plan.money_cap(self.agent.name), 0.0)

	def test_only_a_change_above_the_cap_gets_a_line(self):
		entries = [self.entry(), self.entry(), self.entry()]
		amounts = iter([(5000.0, "INR"), (999.0, "INR"), (-2500.0, "INR")])
		with patch.object(plan, "amount_of", side_effect=lambda e: next(amounts)):
			lines = plan.over_cap(entries, 1000)
		self.assertEqual(len(lines), 2)
		self.assertTrue(lines[0].startswith("Change 1: Above the money cap of"), lines)
		self.assertIn("for this agent:", lines[0])
		self.assertIn("5,000", lines[0])
		self.assertTrue(lines[1].startswith("Change 3:"), "a return counts by its size")

	def test_an_amount_that_cannot_be_worked_out_asks(self):
		with patch.object(plan, "amount_of", return_value=(None, None)):
			(line,) = plan.over_cap([self.entry()], 1000)
		self.assertIn("could not be worked out", line)

	def test_a_change_with_no_amount_is_never_capped(self):
		entries = [
			self.entry(doctype="ToDo", description="x"),
			{"tool": None, "args": {"doctype": "Sales Invoice", "name": "SINV-1"}},  # an upsert "use"
			{"tool": "send_email", "args": {"doctype": "Sales Invoice", "name": "SINV-1"}},
		]
		with patch.object(plan, "amount_of", side_effect=AssertionError("never priced")):
			self.assertEqual(plan.over_cap(entries, 1), [])

	def test_the_amount_is_worked_out_without_saving_and_the_plan_stays_as_prepared(self):
		values = {
			"company": "_Test Company",
			"customer": {plan.SLOT: "cust.name"},  # a chained value, not filled yet
			"items": [{"item_code": "A", "qty": 2, "rate": 2500}],
		}
		entry = self.entry(**values)
		before = json.dumps(entry, sort_keys=True)
		made = []

		def new_doc(doctype):
			made.append(_PricedDoc(doctype))
			return made[-1]

		with (
			patch.object(frappe, "new_doc", side_effect=new_doc),
			patch.object(frappe, "get_cached_value", return_value="INR"),
		):
			amount, currency = plan.amount_of(entry)
		self.assertEqual((amount, currency), (5000.0, "INR"))
		self.assertEqual(json.dumps(entry, sort_keys=True), before, "the plan is never changed")
		self.assertNotIn("customer", made[0].data, "a chained value is left out")
		self.assertEqual(made[0].calls, ["set_missing_values", "calculate_taxes_and_totals"])

	def test_the_company_currency_total_is_compared_when_there_is_one(self):
		doc = _PricedDoc("Sales Invoice")
		doc.data.update(
			{"company": "_Test Company", "grand_total": 100.0, "base_grand_total": 8300.0, "currency": "USD"}
		)
		with patch.object(frappe, "get_cached_value", return_value="INR"):
			self.assertEqual(plan._read_amount(doc), (8300.0, "INR"))
			# No base total and a foreign total: not compared, so the change asks.
			doc.data["base_grand_total"] = 0
			self.assertEqual(plan._read_amount(doc), (None, None))
			# No base total, the company's own currency: the plain total.
			doc.data["currency"] = "INR"
			self.assertEqual(plan._read_amount(doc), (100.0, "INR"))
		paid = _PricedDoc("Payment Entry", fields=("paid_amount",))
		paid.data["paid_amount"] = 700
		self.assertEqual(plan._read_amount(paid), (700.0, None))
		paid.data.update({"company": "_Test Company", "paid_from_account_currency": "USD"})
		with patch.object(frappe, "get_cached_value", return_value="INR"):
			self.assertEqual(plan._read_amount(paid), (None, None))

	def test_a_submittable_type_with_another_total_asks_without_pricing(self):
		"""Security review finding 5: Journal Entry (``total_debit``) and its kind ask first."""
		with patch.object(plan, "amount_of", side_effect=AssertionError("never priced")):
			(line,) = plan.over_cap([self.entry(doctype="Journal Entry", total_debit=10**9)], 1000)
		self.assertIn("could not be worked out", line)

	def test_a_currency_the_company_currency_cannot_be_told_for_asks(self):
		"""A total in a named currency on a record with no company: not compared, it asks."""
		doc = _PricedDoc("Sales Invoice", fields=("grand_total", "currency"))
		doc.data.update({"grand_total": 50000.0, "currency": "USD"})
		self.assertEqual(plan._read_amount(doc), (None, None))

	def test_a_calculation_that_fails_gives_no_amount(self):
		def broken(doctype):
			doc = _PricedDoc(doctype)
			doc.calculate_taxes_and_totals = lambda: frappe.throw("Conversion rate is mandatory")
			return doc

		with patch.object(frappe, "new_doc", side_effect=broken):
			self.assertEqual(plan.amount_of(self.entry(items=[])), (None, None))

	def test_an_update_of_a_record_that_is_gone_gives_no_amount(self):
		entry = {"tool": "update_doc", "args": {"doctype": "ToDo", "name": "nope", "changes": {}}}
		self.assertEqual(plan.amount_of(entry), (None, None))


class TestHasMoney(EngineCase):
	def test_a_record_type_carries_an_amount_only_with_a_total_field(self):
		self.assertFalse(plan._has_money("ToDo"))
		self.assertFalse(plan._has_money("No Such Type"))
		self.assertFalse(plan._has_money(None))
		for doctype in ("Sales Invoice", "Payment Entry"):
			if frappe.db.exists("DocType", doctype):  # ERPNext on this site
				self.assertTrue(plan._has_money(doctype), doctype)
				self.assertTrue(plan._known_total(doctype), doctype)

	def test_a_submittable_type_with_another_money_total_counts_as_unknown(self):
		for doctype in ("Journal Entry", "Stock Entry"):
			if frappe.db.exists("DocType", doctype):  # ERPNext on this site
				self.assertTrue(plan._has_money(doctype), doctype)
				self.assertFalse(plan._known_total(doctype), doctype)

	def test_a_submittable_type_without_money_is_not_capped(self):
		meta = frappe._dict(
			is_submittable=1,
			fields=[frappe._dict(fieldtype="Data")],
			has_field=lambda field: False,
		)
		with (
			patch.object(frappe.db, "exists", return_value=True),
			patch.object(frappe, "get_meta", return_value=meta),
		):
			self.assertFalse(plan._has_money("Some Approval"))
			meta.fields.append(frappe._dict(fieldtype="Currency"))
			self.assertTrue(plan._has_money("Some Approval"))


class TestMoneyCapInARun(EngineCase):
	"""A "Run by itself" routine whose change is above the cap parks one card; under it, it
	writes at once. The amount itself is a stand-in (ToDo has no total)."""

	def setUp(self):
		super().setUp()
		self._start(patch.object(plan, "money_cap", return_value=1000.0))
		self._start(patch.object(plan, "_has_money", return_value=True))
		self._start(patch.object(plan, "_known_total", return_value=True))

	def test_above_the_cap_a_run_by_itself_waits_for_an_answer(self):
		routine = self.routine(self.list_step(), self.write_step())  # Run by itself
		with patch.object(plan, "amount_of", return_value=(5000.0, "INR")):
			run = self.run_now(routine)
		row = self.run_row(run)
		self.assertEqual(row.status, "waiting_approval")
		self.assertEqual(self.todos(), 2, "nothing written before the answer")
		card = frappe.db.get_value("Jarvis Approval Request", row.approval_request, "context_md")
		self.assertIn("Above the money cap of", card)
		self.approve(row.approval_request)
		runner.resume(run, OWNER)
		self.assertEqual(self.run_row(run).status, "completed")
		self.assertEqual(self.todos(), 4)

	def test_under_the_cap_it_writes_at_once(self):
		routine = self.routine(self.list_step(), self.write_step())
		with patch.object(plan, "amount_of", return_value=(999.0, "INR")):
			run = self.run_now(routine)
		row = self.run_row(run)
		self.assertEqual(row.status, "completed")
		self.assertFalse(row.approval_request)
		self.assertEqual(self.todos(), 4)

	def test_a_try_shows_the_cap_line_and_never_asks(self):
		routine = self.routine(self.list_step(), self.write_step())
		with patch.object(plan, "amount_of", return_value=(5000.0, "INR")):
			run = self.run_now(routine, trigger=runner.DRY_RUN)
		row = self.run_row(run)
		self.assertEqual(row.status, "completed")
		self.assertFalse(row.approval_request)
		# A finished test stores no error: the cap line is in the note built from its state.
		self.assertFalse(row.error)
		self.assertIn("Above the money cap of", runner.test_line(json.loads(row.state_json)))


# SLC-RC2: the read-back after each write (R13)


class TestReadBack(EngineCase):
	def todo(self, **values) -> str:
		doc = frappe.get_doc({"doctype": "ToDo", "description": f"{self.marker} rb", **values}).insert()
		return doc.name

	def test_a_value_that_held_gives_nothing(self):
		name = self.todo(priority="High")
		args = {"doctype": "ToDo", "name": name, "changes": {"priority": "High"}}
		self.assertEqual(readback.check(2, "update_doc", args, None), [])
		made = {"doctype": "ToDo", "values": {"priority": "High", "description": "x"}}
		self.assertEqual(readback.check(2, "create_doc", made, {"name": name}), [])

	def test_a_value_the_save_changed_is_reported(self):
		name = self.todo(priority="Low")
		args = {"doctype": "ToDo", "name": name, "changes": {"priority": "High"}}
		(line,) = readback.check(3, "update_doc", args, None)
		self.assertIn(f"Step 3: ToDo {name}", line)
		self.assertIn("= Low after it was saved, not High.", line)

	def test_a_record_that_is_gone_is_reported(self):
		args = {"doctype": "ToDo", "values": {"priority": "High"}}
		(line,) = readback.check(2, "create_doc", args, {"name": "no-such-todo"})
		self.assertIn("could not be found after it was saved", line)

	def test_an_email_and_rich_text_are_not_compared(self):
		self.assertEqual(readback.check(2, "send_email", {"doctype": "ToDo", "name": "x"}, None), [])
		name = self.todo()
		# ToDo.description is a Text Editor: Frappe cleans it on save, so it is never compared.
		args = {"doctype": "ToDo", "name": name, "changes": {"description": "<b>other</b>"}}
		self.assertEqual(readback.check(2, "update_doc", args, None), [])

	def test_a_check_that_fails_never_raises(self):
		with patch.object(readback, "_check", side_effect=RuntimeError("boom")):
			self.assertEqual(readback.check(2, "update_doc", {}, None), [])

	def test_values_are_compared_by_field_type(self):
		df = frappe._dict
		self.assertTrue(readback.same(df(fieldtype="Check"), True, 1))
		self.assertTrue(readback.same(df(fieldtype="Int"), "3", 3))
		self.assertTrue(readback.same(df(fieldtype="Currency", precision="2"), 1234.5, 1234.50))
		self.assertFalse(readback.same(df(fieldtype="Currency", precision="2"), 1234.5, 1234.0))
		self.assertTrue(readback.same(df(fieldtype="Date"), "2026-12-06", frappe.utils.getdate("2026-12-06")))
		self.assertTrue(readback.same(df(fieldtype="Link"), "acme traders", "Acme Traders"))
		self.assertTrue(readback.same(df(fieldtype="Data"), " x ", "x"))
		self.assertTrue(readback.same(df(fieldtype="Data"), None, ""))
		self.assertFalse(readback.same(df(fieldtype="Data"), "a", "b"))

	def test_a_run_reports_what_did_not_hold_and_still_completes(self):
		routine = self.routine(self.list_step(), self.write_step())
		line = "Step 2: ToDo X has Priority = Low after it was saved, not High."
		with patch.object(readback, "check", return_value=[line]) as checked:
			run = self.run_now(routine)
		row = self.run_row(run)
		self.assertEqual(row.status, "completed")
		self.assertEqual(checked.call_count, 2, "one read-back per write")
		self.assertEqual(self.todos(), 4)
		self.assertIn(line, row.error)
		codes = [e.get("code") for e in json.loads(row.exceptions_json)]
		self.assertEqual(codes, ["readback", "readback"])
		# the committed keys were on disk before the check ran
		self.assertEqual(sorted(json.loads(row.state_json)[S.COMMITTED_KEY]), ["2:0", "2:1"])


# STEP-3: the drafts go to the owner (a routine never submits)


class TestReviewDrafts(EngineCase):
	def ctx(self, state):
		return S.StepContext(
			run="x",
			routine="x",
			title="AF routine",
			agent=self.agent.name,
			run_user=OWNER,
			step_no=3,
			label="",
			state=state,
			max_items=50,
			max_model_calls=60,
			model_calls=0,
		)

	def test_only_a_draft_of_a_submittable_type_is_kept(self):
		state = {}
		S.keep_draft(state, "ToDo", "TD-1")  # live at once: nothing to submit
		self.assertEqual(state.get(S.DRAFTS_KEY), None)
		with (
			patch.object(frappe, "get_meta", return_value=frappe._dict(is_submittable=1)),
			patch.object(S, "_creation_of", return_value=None),
		):
			S.keep_draft(state, "Sales Invoice", "SINV-1")
			S.keep_draft(state, "Sales Invoice", "SINV-1")  # once
			S.keep_draft(state, "Sales Invoice", None)
		self.assertEqual(state[S.DRAFTS_KEY], [{"doctype": "Sales Invoice", "name": "SINV-1"}])

	def test_a_draft_that_is_gone_or_submitted_is_left_out(self):
		name = frappe.get_doc({"doctype": "ToDo", "description": f"{self.marker} d"}).insert().name
		state = {S.DRAFTS_KEY: [{"doctype": "ToDo", "name": name}, {"doctype": "ToDo", "name": "gone"}]}
		drafts = flow.review_drafts(self.ctx(state))
		self.assertEqual([d["name"] for d in drafts], [name])
		self.assertEqual(drafts[0]["url"], f"/app/todo/{name}")
		self.assertIn("Drafts to review and submit (1):", flow.drafts_text(drafts))
		self.assertEqual(flow.drafts_text([]), flow.NO_DRAFTS)

	def test_a_step_may_send_only_the_drafts(self):
		routine = self.routine(
			self.list_step(),
			self.write_step(),
			("notify.owner", {"review_drafts": True}),
		)
		self.assertTrue(routine)

	def test_the_notice_lists_the_runs_drafts(self):
		def keep(state, doctype, name):  # ToDo stands in for a submittable type
			state.setdefault(S.DRAFTS_KEY, []).append({"doctype": doctype, "name": name})

		routine = self.routine(
			self.list_step(),
			self.write_step(),
			("notify.owner", {"template": "Done.", "review_drafts": True}),
		)
		with patch.object(S, "keep_draft", side_effect=keep):
			run = self.run_now(routine)
		self.assertEqual(self.run_row(run).status, "completed")
		out = json.loads(self.steps_of(run)[-1].output_json)
		self.assertEqual(len(out["drafts"]), 2)
		self.assertTrue(out["text"].startswith("Done.\nDrafts to review and submit (2):"), out["text"])
		state = json.loads(self.run_row(run).state_json)
		self.assertEqual(len(state[S.DRAFTS_KEY]), 2)

	def test_a_retry_keeps_the_drafts_of_the_first_run(self):
		routine = self.routine(self.list_step())
		run = runner.start(routine, trigger="manual", run_user=OWNER)
		state = json.loads(self.run_row(run).state_json)
		state[S.DRAFTS_KEY] = [{"doctype": "Sales Invoice", "name": "SINV-1"}]
		frappe.db.set_value(RUN, run, {"status": "failed", "state_json": json.dumps(state)})
		again = runner.retry(run, OWNER)
		kept = json.loads(self.run_row(again).state_json)[S.DRAFTS_KEY]
		self.assertEqual(kept, [{"doctype": "Sales Invoice", "name": "SINV-1"}])


# The inherited runner tests run in their own module, not again here.
for _name in [n for n in dir(_Runner) if n.startswith("test_")]:
	setattr(EngineCase, _name, None)
