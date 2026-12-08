"""BASE-10: run checks C2 (no duplicate create in a run) and C4 (numbers of a run report come from
the data). Contract rows RK1 to RK12 (docs/agents-framework-contract.md).

Pure checks on the helpers (``jarvis.agents.run_checks``) and on the two places that call them
(``steps.plan._set_aside_repeat``, ``steps.flow.notify_owner`` on a test run, which sends
nothing). No agent, routine or run is made."""

from __future__ import annotations

import json

from frappe.tests.utils import FrappeTestCase

from jarvis.agents import run_checks
from jarvis.agents import steps as S
from jarvis.agents.steps import flow, plan

SLOT = {"from_write": "cust.name"}


def create(i, values, *, step=3, doctype="Sales Order", key=None, tool="create_doc") -> dict:
	entry = {"step": step, "i": i, "tool": tool, "args": {"doctype": doctype, "values": values}}
	if key is not None:
		entry["key"] = key
		entry["action"] = "create"
	return entry


def repeat_of(*entries: dict):
	"""The index of the first entry that repeats an earlier kept one, else None."""
	seen: dict = {}
	for n, entry in enumerate(entries):
		if run_checks.same_create(seen, entry):
			return n
		run_checks.remember(seen, entry)
	return None


class TestSameCreate(FrappeTestCase):
	def test_rk1_same_values_are_a_repeat(self):
		values = {"customer": "Acme", "items": [{"item_code": "A", "qty": 2}]}
		self.assertEqual(repeat_of(create(0, values), create(1, json.loads(json.dumps(values)))), 1)

	def test_rk2_text_and_numbers_are_read_alike(self):
		first = create(0, {"customer": "Acme  Traders", "qty": 2, "note": ""})
		second = create(1, {"customer": " acme traders", "qty": 2.0, "note": None})
		self.assertEqual(repeat_of(first, second), 1)
		self.assertEqual(repeat_of(create(0, {"rate": "10"}), create(1, {"rate": 10})), None)

	def test_rk3_one_other_value_is_not_a_repeat(self):
		base = {"customer": "Acme", "delivery_date": "2026-12-10"}
		self.assertIsNone(repeat_of(create(0, base), create(1, {**base, "delivery_date": "2026-12-11"})))
		rows = [{"item_code": "A"}, {"item_code": "B"}]
		first = create(0, {"customer": "Acme", "items": rows})
		self.assertIsNone(repeat_of(first, create(1, {"customer": "Acme", "items": rows[::-1]})))
		self.assertIsNone(repeat_of(first, create(1, {"customer": "Acme", "items": rows[:1]})))

	def test_rk4_another_record_type_is_not_a_repeat(self):
		values = {"customer": "Acme"}
		self.assertIsNone(repeat_of(create(0, values), create(1, values, doctype="Quotation")))

	def test_rk5_an_upsert_with_the_same_key_is_a_repeat(self):
		key = {"email_id": "a@acme.test"}
		first = create(0, {"customer_name": "Acme", **key}, doctype="Customer", key=key)
		second = create(1, {"customer_name": "Acme Ltd", **key}, doctype="Customer", key=dict(key))
		self.assertEqual(repeat_of(first, second), 1)
		other = create(1, {"customer_name": "Acme", "email_id": "b@acme.test"}, doctype="Customer")
		self.assertIsNone(repeat_of(first, {**other, "key": {"email_id": "b@acme.test"}}))

	def test_rk6_a_slot_is_the_same_only_for_the_same_item(self):
		values = {"customer": SLOT, "po_no": "X"}
		self.assertIsNone(repeat_of(create(0, values, step=4), create(1, values, step=4)))
		self.assertEqual(repeat_of(create(0, values, step=4), create(0, values, step=5)), 1)

	def test_rk7_only_creates_are_compared(self):
		update = {
			"step": 3,
			"i": 0,
			"tool": "update_doc",
			"args": {"doctype": "Item", "name": "A", "changes": {}},
		}
		self.assertIsNone(repeat_of(update, {**update, "i": 1}))
		email = {"step": 3, "i": 0, "tool": "send_email", "args": {"subject": "x"}}
		self.assertIsNone(repeat_of(email, {**email, "i": 1}))


class TestSetAsideRepeat(FrappeTestCase):
	def ctx(self):
		return type("Ctx", (), {"exceptions": [], "state": {}})()

	def test_rk8_the_reason_is_plain(self):
		ctx = self.ctx()
		first = create(0, {"customer": "Acme"})
		plan._set_aside_repeat(ctx, 3, 1, create(1, {"customer": "Acme"}), first)
		self.assertEqual(
			ctx.exceptions,
			[
				{
					"step_no": 3,
					"item": 1,
					"code": "duplicate",
					"errors": ["The same Sales Order is already planned in this run (item 1)."],
				}
			],
		)
		self.assertEqual(
			ctx.state[S.NOTES_KEY], ["Item 2: the same Sales Order is already planned in this run (item 1)."]
		)

	def test_rk8_another_step_is_named(self):
		ctx = self.ctx()
		plan._set_aside_repeat(ctx, 5, 0, create(0, {"a": 1}), create(2, {"a": 1}, step=3))
		self.assertIn("(item 3 of step 3)", ctx.exceptions[0]["errors"][0])


def steps_of(*rows) -> list:
	return [
		{"step_no": no, "step": step, "out": out, "params_json": json.dumps(params)}
		for no, step, out, params in rows
	]


def report_state(data, prompt="Write a short summary.", summary=None) -> dict:
	return {
		"inv": data,
		"summary": summary or {"text": ""},
		S.STEPS_KEY: steps_of(
			(1, "erp.list", "inv", {"doctype": "Sales Invoice"}),
			(2, "think.json", "summary", {"prompt": prompt, "input_from": "inv"}),
			(3, "notify.owner", "", {"body_from": "summary.text"}),
		),
	}


def unfound(data, text, **kw) -> list:
	return run_checks.unfound_numbers(report_state(data, **kw), text, out="summary.text")


class TestReportNumbers(FrappeTestCase):
	DATA = [
		{"name": "SINV-0001", "total": 125000.5, "days": 41},
		{"name": "SINV-0002", "total": 48000, "days": 9},
	]

	def test_rk9_a_number_of_the_data_is_found(self):
		text = "Two invoices. SINV-0001 is 1,25,000.50, overdue 41 days. SINV-0002 is 48,000."
		self.assertEqual(unfound(self.DATA, text), [])
		self.assertEqual(unfound(self.DATA, "Total 125,000.5 and 125000.50 and 125000.499"), [])

	def test_rk9_a_number_not_in_the_data_is_listed(self):
		text = "Total 173,000.50 over 3 invoices. SINV-0001 is 1,25,000.50 and 999 is late."
		self.assertEqual(unfound(self.DATA, text), ["173,000.50", "3", "999"])
		self.assertEqual(unfound(self.DATA, "99 99 and 99"), ["99"])

	def test_rk10_the_count_of_a_list_is_found(self):
		self.assertEqual(unfound(self.DATA, "2 invoices are open."), [])

	def test_rk10_a_rounded_number_is_found(self):
		self.assertEqual(unfound(self.DATA, "About 125,001 and 125000.5"), [])

	def test_rk11_dates_ordinals_list_numbers_and_codes_are_left_out(self):
		text = (
			"Report of 2026-12-07 (07/12/2026), 7 Dec 2026, Dec 7th, December 2026, at 10:30.\n"
			"1. SINV-0001 is late.\n2) Q3 plan v2 and SO-00012."
		)
		self.assertEqual(unfound(self.DATA, text), [])

	def test_rk11_a_small_number_of_the_prompt_is_left_out(self):
		prompt = "Name the top 5 invoices and flag anything over 30000."
		self.assertEqual(unfound(self.DATA, "Top 5. Over 48,000.", prompt=prompt), [])
		self.assertEqual(unfound(self.DATA, "Top 6. Over 30000.", prompt=prompt), ["6", "30000"])

	def test_rk12_the_text_does_not_find_itself(self):
		own = {"text": "Total 173,000", "total": 173000}
		self.assertEqual(unfound(self.DATA, "Total 173,000", summary=own), ["173,000"])

	def test_rk12_only_a_think_step_is_checked(self):
		state = report_state(self.DATA)
		state[S.STEPS_KEY][1]["step"] = "code.method"
		self.assertEqual(run_checks.unfound_numbers(state, "Total 77,777", out="summary.text"), [])
		self.assertEqual(run_checks.unfound_numbers({}, "Total 77,777", out="summary.text"), [])

	def test_rk12_by_step_number(self):
		state = report_state(self.DATA)
		self.assertEqual(run_checks.unfound_numbers(state, "Total 77,777", step_no=2), ["77,777"])
		self.assertEqual(run_checks.unfound_numbers(state, "Total 77,777", step_no=1), [])

	def test_rk12_the_context_is_data(self):
		state = report_state(self.DATA)
		state["context"] = {"body": "Please pay 5,500 by Friday"}
		self.assertEqual(run_checks.unfound_numbers(state, "They asked for 5,500", out="summary.text"), [])

	def test_warning_line_words(self):
		self.assertEqual(run_checks.warning_line([]), "")
		self.assertEqual(
			run_checks.warning_line(["173,000.50", "3"]),
			"Check these numbers: 173,000.50, 3 (not found in the data)",
		)
		many = [str(1000 + n) for n in range(10)]
		self.assertTrue(run_checks.warning_line(many).endswith("and 2 more (not found in the data)"))


class TestNotifyOwnerReport(FrappeTestCase):
	def ctx(self, state, test=True) -> S.StepContext:
		return S.StepContext(
			run="r",
			routine="rt",
			title="Daily",
			agent="a",
			run_user="u@x.test",
			step_no=3,
			label="",
			state=state,
			max_items=50,
			max_model_calls=5,
			model_calls=0,
			test=test,
		)

	def test_rk13_the_report_is_kept_and_the_warning_added(self):
		state = report_state(TestReportNumbers.DATA)
		state["summary"] = {"text": "Total 173,000.50 of 2 invoices; SINV-0002 is 48,000."}
		out = flow.notify_owner(self.ctx(state), {"body_from": "summary.text"})
		self.assertEqual(out["numbers_not_found"], ["173,000.50"])
		self.assertTrue(out["text"].startswith("Total 173,000.50 of 2 invoices"))
		self.assertTrue(out["text"].endswith("Check these numbers: 173,000.50 (not found in the data)"))

	def test_rk13_a_clean_report_has_no_warning(self):
		state = report_state(TestReportNumbers.DATA)
		state["summary"] = {"text": "2 invoices, SINV-0002 is 48,000."}
		out = flow.notify_owner(self.ctx(state), {"body_from": "summary.text"})
		self.assertNotIn("numbers_not_found", out)
		self.assertNotIn("Check these numbers", out["text"])

	def test_rk13_a_long_report_keeps_the_warning(self):
		state = report_state(TestReportNumbers.DATA)
		state["summary"] = {"text": "Total 173,000.50. " + "word " * 600}
		out = flow.notify_owner(self.ctx(state), {"body_from": "summary.text"})
		self.assertLessEqual(len(out["text"]), flow.MAX_NOTICE)
		self.assertTrue(out["text"].endswith("(not found in the data)"))
