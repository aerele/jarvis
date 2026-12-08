"""The own-records guard reads deep enough for a routine's steps (live match demo, 2026-12-07).

The chat builder's ``propose_routine`` / ``save_routine`` call for the "order mail to draft Sales
Order" routine holds a think step whose ``output_schema`` has a list of objects. That is 9 levels
deep, past the old limit of 8, so the guard refused every save with "part of Jarvis itself".
No model is called; ``refusal`` is called with ``in_agent_call`` as a confirmed card does.
"""

from __future__ import annotations

import json

from frappe.tests import IntegrationTestCase

from jarvis.tools import _own_records


def _demo_args(as_text: bool = False) -> dict:
	schema = {
		"type": "object",
		"properties": {
			"customer": {"type": "string"},
			"lines": {
				"type": "array",
				"items": {
					"type": "object",
					"properties": {"item": {"type": "string"}, "qty": {"type": "number"}},
				},
			},
		},
	}
	steps = [
		{
			"step": "think.json",
			"params": {
				"prompt": "Read {{context.data.body}}",
				"output_schema": schema,
				"validators": ["found_in_text"],
			},
			"out": "order",
		},
		{
			"step": "calc",
			"params": {"calculation": "match_customer", "name_from": "order.customer"},
			"out": "cust",
		},
		{
			"step": "calc",
			"params": {"calculation": "match_rows_to_items", "rows_from": "order.lines"},
			"out": "rows",
		},
		{
			"step": "erp.create_draft",
			"params": {"doctype": "Sales Order", "values": {"customer": "{{cust.name}}"}},
		},
	]
	return {
		"agent": "x",
		"title": "Order mail to draft",
		"trigger": {"type": "webhook", "fields": ["sender", "subject", "body"]},
		"steps": json.dumps(steps) if as_text else steps,
	}


def _nest(levels: int, leaf) -> dict:
	value = leaf
	for _ in range(levels):
		value = {"a": value}
	return value


class TestOwnRecordsDepth(IntegrationTestCase):
	def refusal(self, args):
		return _own_records.refusal("propose_routine", args, in_agent_call=True)

	def test_the_demo_routine_with_a_list_of_objects_passes(self):
		for as_text in (False, True):
			with self.subTest(as_text=as_text):
				self.assertIsNone(self.refusal(_demo_args(as_text)))

	def test_a_jarvis_type_deep_in_the_steps_is_still_refused(self):
		args = _demo_args()
		args["steps"][3]["params"]["doctype"] = "Jarvis Routine"
		self.assertEqual(self.refusal(args), _own_records.ROUTINES_REFUSED)
		hidden = _nest(20, {"doctype": "Jarvis User Agent"})
		self.assertEqual(self.refusal(hidden), _own_records.OTHER_REFUSED)

	def test_a_call_past_the_limit_is_refused_with_its_own_words(self):
		deep = _nest(_own_records._MAX_DEPTH + 2, {"doctype": "ToDo"})
		self.assertEqual(self.refusal(deep), _own_records.TOO_DEEP)
		self.assertNotEqual(_own_records.TOO_DEEP, _own_records.OTHER_REFUSED)
