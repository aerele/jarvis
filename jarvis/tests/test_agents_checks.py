"""Code checks on a routine's think output (agents framework F5)."""

from __future__ import annotations

import copy

from frappe.tests.utils import FrappeTestCase

from jarvis.agents import checks

# The T3 fixtures (tools/e2e-agents-f0/t3_think_step.py): five open opportunities.
INPUT = [
	{"opportunity": "CRM-OPP-0001", "customer": "Acme Traders", "amount": 125000.0, "days_quiet": 12},
	{"opportunity": "CRM-OPP-0002", "customer": "Bharat Steel", "amount": 48000.5, "days_quiet": 30},
	{"opportunity": "CRM-OPP-0003", "customer": "Coastal Foods", "amount": 9900.0, "days_quiet": 5},
	{"opportunity": "CRM-OPP-0004", "customer": "Delta Pumps", "amount": 310000.0, "days_quiet": 44},
	{"opportunity": "CRM-OPP-0005", "customer": "Everest Paper", "amount": 15250.75, "days_quiet": 21},
]
MAIL = {
	"type": "object",
	"additionalProperties": False,
	"required": ["opportunity", "customer", "amount", "subject", "body"],
	"properties": {
		"opportunity": {"type": "string"},
		"customer": {"type": "string"},
		"amount": {"type": "number"},
		"subject": {"type": "string", "maxLength": 120},
		"body": {"type": "string", "maxLength": 1200},
	},
}
SCHEMA = {
	"type": "object",
	"additionalProperties": False,
	"required": ["mails"],
	"properties": {"mails": {"type": "array", "minItems": 5, "maxItems": 5, "items": MAIL}},
}


def _good() -> dict:
	return {
		"mails": [
			{
				"opportunity": row["opportunity"],
				"customer": row["customer"],
				"amount": row["amount"],
				"subject": f"Following up, {row['customer']}",
				"body": f"Hello {row['customer']}, we are still keen to help.",
			}
			for row in INPUT
		]
	}


class TestRoutineChecks(FrappeTestCase):
	def test_names_and_numbers_from_input(self):
		rule = ["names_and_numbers_from_input"]
		self.assertEqual(checks.validate(_good(), SCHEMA, rule, INPUT), [])

		planted_name = _good()
		planted_name["mails"][0]["customer"] = "Acme Wrong Ltd."
		errors = checks.validate(planted_name, SCHEMA, rule, INPUT)
		self.assertTrue(any("Acme Wrong Ltd." in e for e in errors), errors)

		planted_amount = _good()
		planted_amount["mails"][1]["amount"] += 1000
		errors = checks.validate(planted_amount, SCHEMA, rule, INPUT)
		self.assertTrue(any("amount" in e for e in errors), errors)

		unknown = _good()
		unknown["mails"][2]["opportunity"] = "CRM-OPP-9999"
		self.assertTrue(checks.validate(unknown, SCHEMA, rule, INPUT))

		# One item at a time (a for_each think step): the item is the whole input.
		one = copy.deepcopy(_good()["mails"][3])
		self.assertEqual(checks.validate(one, MAIL, rule, [INPUT[3]]), [])
		one["customer"] = "Bharat Steel"  # a real name, but not this item's
		self.assertTrue(checks.validate(one, MAIL, rule, [INPUT[3]]))

	def test_schema_shape_errors(self):
		self.assertTrue(checks.validate({"mails": "no"}, SCHEMA, [], INPUT))
		self.assertTrue(checks.validate([], SCHEMA, [], INPUT))
		extra = _good()
		extra["mails"][0]["note"] = "x"
		self.assertTrue(checks.validate(extra, SCHEMA, [], INPUT))
		short = _good()
		short["mails"].pop()
		self.assertTrue(checks.validate(short, SCHEMA, [], INPUT))

	def test_other_rules(self):
		missing = _good()
		missing["mails"][0]["subject"] = ""
		self.assertTrue(checks.validate(missing, SCHEMA, ["required_fields"], INPUT))
		self.assertTrue(checks.validate(_good(), SCHEMA, ["max_length:10"], INPUT))
		promise = _good()
		promise["mails"][4]["body"] = "We guarantee the lowest price and 20% off this week."
		self.assertTrue(checks.validate(promise, SCHEMA, ["no_price_promises"], INPUT))
		self.assertEqual(checks.validate(_good(), SCHEMA, ["no_price_promises"], INPUT), [])

	def test_unknown_rule_is_an_error(self):
		self.assertFalse(checks.rule_ok("drop_tables"))
		self.assertTrue(checks.rule_ok("max_length:40"))
		self.assertFalse(checks.rule_ok("max_length:x"))

	def test_keep_if_is_a_rule_for_one_item_only(self):
		# ``check.rule`` judges an item against a number; a think step may not list it as a check.
		self.assertFalse(checks.rule_ok("keep_if:days_quiet>30"))
		self.assertEqual(checks.parse_keep_if("keep_if:days_quiet>30"), ("days_quiet", ">", "30"))
		self.assertIn("unknown check", checks.validate(_good(), SCHEMA, ["keep_if:days_quiet>30"], INPUT)[0])
