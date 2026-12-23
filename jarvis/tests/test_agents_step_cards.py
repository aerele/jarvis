"""STEP-7 step words and cards, SLC-RC2 outcome table of a test run.

Pure checks: they build the state a run keeps and read what the new helpers say, so they need no
agent, routine or run. The ``try_result`` and RoutineDTO keys are checked through the same helpers
the endpoints call."""

from __future__ import annotations

import json

from frappe.tests.utils import FrappeTestCase

from jarvis.agents import api_routines, outcome_table, step_registry, step_words
from jarvis.agents import steps as S

UNKNOWN = "Unknown step."


def row(no: int, step: str, params: dict, out: str = "", label: str = "") -> dict:
	return {"step_no": no, "step": step, "params_json": json.dumps(params), "out": out, "label": label}


FIND = row(1, "erp.list", {"doctype": "Sales Invoice", "fields": ["name", "email"]}, "inv")
CALC = row(
	2,
	"code.method",
	{
		"method": "reorder_qty",
		"input_from": "inv",
		"inputs": {"level": "a", "stock": "b"},
		"keep": "qty",
		"settings": {"pack_size": 5},
	},
	"calc",
)
CUSTOMER = row(
	3,
	"erp.upsert",
	{"doctype": "Customer", "values_from": "inv", "key": {"email_id": "email"}, "fields": ["customer_name"]},
	"cust",
)
ORDER = row(
	4,
	"erp.create_draft",
	{
		"doctype": "Sales Order",
		"values_from": "inv",
		"fields": ["x"],
		"from_write": {"customer": "cust.name"},
	},
	"so",
)
ROWS = [FIND, CALC, CUSTOMER, ORDER]


def state_of(*items: dict) -> dict:
	steps = [{**r, "params": json.loads(r["params_json"])} for r in ROWS]
	return {S.STEPS_KEY: steps, S.GATE_KEY: {"3": {"items": list(items)}}}


class TestEveryStepKindHasWords(FrappeTestCase):
	"""STEP-7: no step kind of the registry reads as "Unknown step." on the routine screen."""

	SAMPLE = {
		"erp.list": {"doctype": "ToDo", "fields": ["name"]},
		"erp.get": {"doctype": "ToDo", "name": "T-1", "fields": ["name"]},
		"erp.report": {"report": "Accounts Receivable Summary", "fields": ["party", "outstanding"]},
		"think.json": {"input_from": "context", "output_schema": {"properties": {"a": {}}}},
		"check.rule": {"input_from": "context", "rule": "keep_if:total>10"},
		"check.exists": {"input_from": "context", "doctype": "ToDo", "match_from": {"name": "id"}},
		"code.method": {"method": "reorder_qty", "input_from": "context", "inputs": {}, "keep": "q"},
		"app.read": {"app": "shop", "action": "orders", "fields": ["id"]},
		"app.act": {"app": "shop", "action": "note", "input_from": "context", "args_from": {"id": "id"}},
		"file.read": {"from_record": True},
		"erp.create_draft": {"doctype": "ToDo", "values_from": "context", "fields": ["description"]},
		"erp.update": {"doctype": "ToDo", "name": "T-1", "values_from": "context", "fields": ["status"]},
		"erp.upsert": {"doctype": "ToDo", "values_from": "context", "key": {"name": "id"}},
		"erp.send_email": {
			"doctype": "ToDo",
			"to": "a@b.c",
			"input_from": "context",
			"subject_from": "s",
			"body_from": "b",
		},
		"agent.task": {
			"agent": "a1",
			"task": "Find the three cheapest quotes for these items.",
			"input_from": "items",
		},
		"agent.ask": {
			"agent": "a1",
			"question": "How much stock is there for these items?",
			"input_from": "items",
		},
		"notify.owner": {"template": "Done"},
	}

	def test_the_sample_names_every_kind_of_the_registry(self):
		self.assertEqual(set(self.SAMPLE), set(step_registry.STEPS))

	def test_each_kind_has_plain_words(self):
		for name, params in self.SAMPLE.items():
			with self.subTest(step=name):
				words = step_words.step_cards([row(1, name, params)])[1]["words"]
				self.assertTrue(words)
				self.assertNotIn(UNKNOWN, words)

	def test_a_step_that_cannot_be_worded_does_not_hide_the_others(self):
		bad = row(1, "think.json", {"output_schema": "text", "input_from": "context"}, label="Think")
		cards = step_words.step_cards([bad, row(2, "notify.owner", {"template": "Done"})])
		self.assertEqual(cards[1], {"words": "Think", "calc": None})
		self.assertIn("Done", cards[2]["words"])


class TestCalculationCard(FrappeTestCase):
	def test_a_calculation_step_gets_name_sentence_settings_and_example(self):
		card = step_words.step_cards(ROWS)[2]["calc"]
		self.assertEqual(card["name"], "Reorder qty")
		self.assertIn("rounded up to the pack size", card["sentence"])
		self.assertEqual(card["settings"], [{"label": "Pack size", "value": 5}])
		self.assertIn("order 40", card["example"])

	def test_a_setting_the_step_leaves_out_shows_its_default(self):
		bare = row(1, "code.method", {"method": "reorder_qty", "input_from": "x", "inputs": {}, "keep": "q"})
		self.assertEqual(
			step_words.step_cards([bare])[1]["calc"]["settings"], [{"label": "Pack size", "value": 1}]
		)

	def test_other_steps_have_no_card(self):
		cards = step_words.step_cards(ROWS)
		self.assertEqual([cards[n]["calc"] for n in (1, 3, 4)], [None, None, None])

	def test_an_unknown_method_has_no_card(self):
		odd = row(1, "code.method", {"method": "nothing_like_it"})
		self.assertIsNone(step_words.calculation_card(odd))


class TestOutcomeTable(FrappeTestCase):
	CUST_NEW = {"step": 3, "i": 0, "tool": "create_doc", "args": {"doctype": "Customer"}, "action": "create"}
	ORDER_NEW = {"step": 4, "i": 0, "tool": "create_doc", "args": {"doctype": "Sales Order"}}
	CUST_USE = {
		"step": 3,
		"i": 1,
		"tool": None,
		"args": {"doctype": "Customer", "name": "CUST-1"},
		"action": "use",
	}

	def test_a_planned_item_would_do_and_a_new_record_is_named_new(self):
		out = outcome_table.build(state_of(self.CUST_NEW), [])
		self.assertEqual(out["total"], 1)
		got = out["rows"][0]
		self.assertEqual((got["record"], got["name"], got["action"]), ("Customer", "new", "Create"))
		self.assertEqual((got["outcome"], got["status"], got["reason"]), ("Would do", "would_do", ""))

	def test_an_update_names_its_record_and_an_email_is_an_email(self):
		update = {"step": 4, "i": 0, "tool": "update_doc", "args": {"doctype": "ToDo", "name": "T-1"}}
		email = {"step": 4, "i": 1, "tool": "send_email", "args": {"doctype": "ToDo", "name": "T-2"}}
		rows = outcome_table.build(state_of(update, email), [])["rows"]
		self.assertEqual([(r["name"], r["action"]) for r in rows], [("T-1", "Update"), ("T-2", "Send email")])

	def test_an_upsert_that_finds_its_record_is_a_skip_that_uses_it(self):
		got = outcome_table.build(state_of(self.CUST_USE), [])["rows"][0]
		self.assertEqual((got["name"], got["action"]), ("CUST-1", "Skip, use as it is"))

	def test_a_set_aside_item_says_why(self):
		exception = {"step_no": 2, "item": 4, "errors": ["The item has no level."]}
		got = outcome_table.build(state_of(), [exception])["rows"][0]
		self.assertEqual((got["item"], got["action"], got["outcome"]), (5, "Skip", "Set aside"))
		self.assertEqual((got["status"], got["reason"]), ("set_aside", "The item has no level."))

	def test_a_refused_item_says_refused(self):
		for code in ("differs", "permission_denied"):
			with self.subTest(code=code):
				exception = {"step_no": 4, "item": 0, "code": code, "errors": ["Not allowed."]}
				got = outcome_table.build(state_of(), [exception])["rows"][0]
				self.assertEqual((got["outcome"], got["status"], got["name"]), ("Refused", "refused", "new"))

	def test_an_exception_with_no_item_is_not_a_row(self):
		self.assertEqual(
			outcome_table.build(state_of(), [{"step_no": 4, "code": "changed", "errors": ["x"]}])["total"], 0
		)

	def test_a_chained_write_says_which_earlier_record_it_uses_and_the_item_reads_together(self):
		other = {**self.CUST_NEW, "i": 1}
		order2 = {**self.ORDER_NEW, "i": 1}
		rows = outcome_table.build(state_of(self.CUST_NEW, other, self.ORDER_NEW, order2), [])["rows"]
		self.assertEqual(
			[(r["item"], r["record"]) for r in rows],
			[(1, "Customer"), (1, "Sales Order"), (2, "Customer"), (2, "Sales Order")],
		)
		self.assertEqual(rows[1]["uses"], "Uses the Customer made in step 3.")
		self.assertEqual(rows[0]["uses"], "")

	def test_a_check_step_skip_stays_out_of_an_items_chain(self):
		# step 2's item 2 counts in its own list: it must not sit inside the chain of write item 2
		skip = {"step_no": 2, "item": 1, "errors": ["Not enough stock."]}
		entries = [
			{**self.CUST_NEW, "i": 0},
			{**self.ORDER_NEW, "i": 0},
			{**self.CUST_NEW, "i": 1},
			{**self.ORDER_NEW, "i": 1},
		]
		rows = outcome_table.build(state_of(*entries), [skip])["rows"]
		self.assertEqual([(r["step"], r["item"]) for r in rows], [(2, 2), (3, 1), (4, 1), (3, 2), (4, 2)])

	def test_a_target_made_by_an_earlier_write_reads_as_the_new_record(self):
		entry = {
			"step": 4,
			"i": 0,
			"tool": "update_doc",
			"args": {"doctype": "Sales Order", "name": {"from_write": "so.name"}},
		}
		got = outcome_table.build(state_of(entry), [])["rows"][0]
		self.assertEqual(got["name"], "the new Sales Order")

	def test_the_table_is_capped_and_keeps_the_total(self):
		items = [{**self.CUST_NEW, "i": n} for n in range(outcome_table.MAX_ROWS + 3)]
		out = outcome_table.build(state_of(*items), [])
		self.assertEqual(
			(len(out["rows"]), out["total"]), (outcome_table.MAX_ROWS, outcome_table.MAX_ROWS + 3)
		)

	def test_an_unreadable_state_gives_an_empty_table(self):
		self.assertEqual(outcome_table.build("not a dict", None), {"rows": [], "total": 0})


class TestTryResultCarriesTheTable(FrappeTestCase):
	def test_the_test_result_has_the_table_and_a_missing_exception_list_is_fine(self):
		state = state_of({"step": 3, "i": 0, "tool": "create_doc", "args": {"doctype": "Customer"}})
		out = api_routines.try_result("completed", state, [])
		self.assertEqual(out["outcome"]["total"], 1)
		out = api_routines.try_result("completed", state, [], [{"step_no": 2, "item": 0, "errors": ["No."]}])
		self.assertEqual([r["status"] for r in out["outcome"]["rows"]], ["set_aside", "would_do"])

	def test_a_run_with_no_plan_has_an_empty_table(self):
		self.assertEqual(api_routines.try_result("failed", {}, [])["outcome"], {"rows": [], "total": 0})
