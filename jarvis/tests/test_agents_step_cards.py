"""STEP-7 step words and cards, SLC-RC2 outcome table of a test run.

Pure checks: they build the state a run keeps and read what the new helpers say, so they need no
agent, routine or run. The ``try_result`` and RoutineDTO keys are checked through the same helpers
the endpoints call."""

from __future__ import annotations

import json

from frappe.tests.utils import FrappeTestCase

from jarvis.agents import step_registry, step_words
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
		"think.json": {"input_from": "context", "output_schema": {"properties": {"a": {}}}},
		"check.rule": {"input_from": "context", "rule": "keep_if:total>10"},
		"check.exists": {"input_from": "context", "doctype": "ToDo", "match_from": {"name": "id"}},
		"code.method": {"method": "reorder_qty", "input_from": "context", "inputs": {}, "keep": "q"},
		"app.read": {"app": "shop", "action": "orders", "fields": ["id"]},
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
