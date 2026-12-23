"""Routine app steps, slice 2 (design ``2026-12-07-routine-app-steps-design``): a routine started
with outside text (a web call's or an app message's ``context.data``) turns names in that text
into ERP records and makes a DRAFT behind a card. Nothing is guessed.

One class per safety rule:

1. the think-fed lookup refusal is relaxed only for the three text matches (``TestRelaxedOnlyForMatches``);
2. ``found_in_text`` judges the RAW outside text (``TestFoundInText``);
3. a match reads as the run person, exact or unique, and answers no oracle (``TestTheMatch``);
4. ``apps_by_itself`` is set only by the owner's own answer (``TestAppsByItself``);
5. a plan fed by outside text asks first and marks every value (``TestOutsidePlanAsksFirst``);
6. never twice (``TestNeverTwice``);
7. the schema (``TestSchema``).

Same set-up as ``test_agents_routine_engine``: the job's commit, the enqueue and the backoff sleep
are patched, so nothing here commits or waits. The records are made here and rolled back."""

from __future__ import annotations

import inspect
import json
import unicodedata
from types import SimpleNamespace
from unittest.mock import patch

import frappe

from jarvis.agents import (
	api_routines,
	calculations,
	checks,
	outside_text,
	routine_store,
	runner,
	self_routines,
	step_registry,
	trigger_webhook,
)
from jarvis.agents import steps as S
from jarvis.agents.site_templates import strip
from jarvis.agents.steps import code, plan
from jarvis.tests._try_helpers import pass_try
from jarvis.tests._user_agent_helpers import OWNER, _as
from jarvis.tests.test_agents_routine_engine import ROUTINE, TOOLS, EngineCase

SCHEMA = {
	"type": "object",
	"required": ["customer_text", "lines"],
	"properties": {
		"customer_text": {"type": "string"},
		"lines": {
			"type": "array",
			"items": {
				"type": "object",
				"required": ["text", "qty"],
				"properties": {"text": {"type": "string"}, "qty": {"type": "number"}},
			},
		},
	},
}
ROLES = ("Sales User", "Stock User")


def _model(*replies):
	"""A fake llm-task route: the model list, then one reply per think call."""
	from jarvis.tests.test_agents_runner import model_route

	fake, calls = model_route(*replies)
	return patch("jarvis.triggers.llm_task_client._call_route", side_effect=fake), calls


def _leaf(doctype: str, name_field: str, parent_field: str, root: str) -> str:
	"""A record of a tree doctype a Customer or Item may point at (a leaf, not a group): any
	existing one, else a new one under the root (made too when the site has none). Read first, so a
	site with its own groups is left as it is; what is made here rolls back with the test."""
	found = frappe.db.get_value(doctype, {"is_group": 0}, "name")
	if found:
		return found
	if not frappe.db.exists(doctype, root):
		frappe.get_doc({"doctype": doctype, name_field: root, "is_group": 1}).insert(ignore_permissions=True)
	name = f"Test {doctype} Leaf"
	frappe.get_doc({"doctype": doctype, name_field: name, "is_group": 0, parent_field: root}).insert(
		ignore_permissions=True
	)
	return name


def _uom() -> str:
	""" "Nos" when the site has it, else any UOM, else a new "Nos"."""
	found = frappe.db.get_value("UOM", "Nos", "name") or frappe.db.get_value("UOM", {}, "name")
	if found:
		return found
	return frappe.get_doc({"doctype": "UOM", "uom_name": "Nos"}).insert(ignore_permissions=True).name


class MatchCase(EngineCase):
	"""An agent that may read and create, a Customer and two Items, and the steps of the demo:
	think the mail, match the customer, match the lines, make a draft Sales Order."""

	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")
		self.user = frappe.get_doc("User", OWNER)
		self.user.add_roles(*ROLES)
		self.addCleanup(lambda: frappe.get_doc("User", OWNER).remove_roles(*ROLES))
		self._drop_permissions()
		self.customer_group = _leaf(
			"Customer Group", "customer_group_name", "parent_customer_group", "All Customer Groups"
		)
		self.territory = _leaf("Territory", "territory_name", "parent_territory", "All Territories")
		self.item_group = _leaf("Item Group", "item_group_name", "parent_item_group", "All Item Groups")
		self.uom = _uom()
		self.customer_name = f"Acme {self.marker}"
		self.customer = self.make_customer(self.customer_name)
		self.shirt = self.make_item(f"SHIRT-{self.marker}", f"Blue Shirt {self.marker}")
		self.cap = self.make_item(f"CAP-{self.marker}", f"Red Cap {self.marker}")

	def allow(self, doctype: str, *names: str) -> None:
		"""User Permissions so the owner may read only these records of ``doctype``. FrappeTestCase
		rolls back once per CLASS, so a row made here would hide records from every later test of
		the class: it is deleted again when this test ends."""
		for name in names:
			# ignore_links: the name may be a record that does not exist, so the person sees none else.
			frappe.get_doc(
				{
					"doctype": "User Permission",
					"user": OWNER,
					"allow": doctype,
					"for_value": name,
					"apply_to_all_doctypes": 0,
					"applicable_for": doctype,
				}
			).insert(ignore_permissions=True, ignore_links=True)
		self.addCleanup(self._drop_permissions)
		frappe.clear_cache(user=OWNER)

	@staticmethod
	def _drop_permissions() -> None:
		frappe.db.delete("User Permission", {"user": OWNER})
		frappe.clear_cache(user=OWNER)

	def make_customer(self, name: str, email: str | None = None) -> str:
		doc = frappe.get_doc(
			{
				"doctype": "Customer",
				"customer_name": name,
				"customer_type": "Company",
				"customer_group": self.customer_group,
				"territory": self.territory,
			}
		).insert(ignore_permissions=True)
		if email:
			frappe.db.set_value("Customer", doc.name, "email_id", email)
		return doc.name

	def make_item(self, code: str, name: str) -> str:
		doc = frappe.get_doc(
			{
				"doctype": "Item",
				"item_code": code,
				"item_name": name,
				"item_group": self.item_group,
				"stock_uom": self.uom,
				"is_stock_item": 0,
			}
		).insert(ignore_permissions=True)
		return doc.name

	def mail(self, customer=None, *lines) -> dict:
		customer = customer or self.customer_name
		lines = lines or (f"3 Blue Shirt {self.marker}", f"10 Red Cap {self.marker}")
		return {"mail": f"Hi, this is {customer}. Please send {' and '.join(lines)}. Thanks."}

	def reply(self, customer=None, lines=None) -> dict:
		return {
			"customer_text": customer or self.customer_name,
			"lines": lines
			if lines is not None
			else [
				{"text": f"Blue Shirt {self.marker}", "qty": 3},
				{"text": f"Red Cap {self.marker}", "qty": 10},
			],
		}

	def think(self, validators=("found_in_text",), input_from="context.data"):
		params = {
			"prompt": "Read the mail. Give the customer name and the order lines.",
			"input_from": input_from,
			"output_schema": SCHEMA,
			"validators": list(validators),
		}
		return ("think.json", params, "order")

	def match_customer(self, input_from="order", out="with_customer"):
		params = {"method": "match_customer", "input_from": input_from, "keep": "customer"}
		return ("code.method", {**params, "inputs": {"text": "customer_text"}}, out)

	def match_rows(self, input_from="with_customer"):
		params = {"method": "match_rows_to_items", "input_from": input_from, "keep": "rows"}
		return ("code.method", {**params, "inputs": {"lines": "lines"}}, "matched")

	def sales_order(self, **over):
		params = {
			"doctype": "Sales Order",
			"values_from": "matched",
			"fields": ["customer"],
			"rows": {"table": "items", "rows_from": "rows", "fields": ["item_code", "qty"]},
			**over,
		}
		return ("erp.create_draft", params, "")

	def demo(self, **values) -> str:
		steps = (self.think(), self.match_customer(), self.match_rows(), self.sales_order())
		return self.routine(*steps, **values)

	def run_mail(self, name, data=None, reply=None, **kw):
		"""One run with the mail as the run's own context and the model's reply."""
		patcher, calls = _model(reply or self.reply())
		with patcher:
			run = self.run_now(name, context={"event": "webhook", "data": data or self.mail()}, **kw)
		self.calls = calls
		return self.run_row(run)

	def snapshot(self, row) -> dict:
		return plan.snapshot(json.loads(row.state_json))[1]

	def exceptions(self, row) -> list:
		return json.loads(row.exceptions_json or "[]")


class TestRelaxedOnlyForMatches(MatchCase):
	"""Safety rule 1: a lookup fed by a think step stays refused, except the three text matches,
	and those only behind ``found_in_text``."""

	def test_a_think_fed_match_needs_the_found_in_text_check(self):
		with self.assertRaisesRegex(frappe.ValidationError, "not codes a think step"):
			self.routine(self.think(validators=()), self.match_customer())

	def test_a_think_fed_match_with_the_check_is_saved(self):
		self.assertTrue(self.routine(self.think(), self.match_customer(), self.match_rows()))

	def test_a_match_may_read_the_runs_own_context(self):
		step = self.match_customer(input_from="context.data")
		self.assertTrue(self.routine(step))

	def test_the_old_lookup_stays_refused_on_every_outside_way(self):
		def by_code(input_from):
			params = {"method": "match_items_by_code", "input_from": input_from, "keep": "item"}
			return ("code.method", {**params, "inputs": {"code": "customer_text"}}, "found")

		for steps in (
			(self.think(), by_code("order")),
			(by_code("context.data"),),
			(self.think(validators=("names_and_numbers_from_input",)), by_code("order")),
		):
			with self.subTest(steps=[s[0] for s in steps]):
				with self.assertRaisesRegex(frappe.ValidationError, "codes the routine read|think step"):
					self.routine(*steps)

	def test_other_checks_do_not_open_the_way(self):
		# A model that only says "required" or "max length" proves nothing about the text.
		with self.assertRaisesRegex(frappe.ValidationError, "not codes a think step"):
			self.routine(self.think(validators=("required_fields",)), self.match_customer())

	def test_the_check_is_only_for_a_step_that_reads_the_runs_context(self):
		first = self.think(validators=())
		second = ("think.json", {**self.think()[1], "input_from": "order"}, "again")
		with self.assertRaisesRegex(frappe.ValidationError, "run's own context"):
			self.routine(first, second)
		fetched = (
			"erp.list",
			{"doctype": "ToDo", "fields": ["name", "description"], "limit": 1},
			"todos",
		)
		with self.assertRaisesRegex(frappe.ValidationError, "run's own context"):
			self.routine(fetched, self.think(input_from="todos"))

	def test_a_write_may_use_a_think_step_that_has_the_check_and_not_one_that_has_none(self):
		def todo(validators):
			think = (
				"think.json",
				{
					"prompt": "Write the note.",
					"input_from": "context.data",
					"output_schema": {
						"type": "object",
						"properties": {"description": {"type": "string"}},
					},
					"validators": validators,
				},
				"note",
			)
			return think, (
				"erp.create_draft",
				{"doctype": "ToDo", "values_from": "note", "fields": ["description"]},
				"",
			)

		self.assertTrue(self.routine(*todo(["found_in_text"])))
		with self.assertRaisesRegex(frappe.ValidationError, "must use the"):
			self.routine(*todo([]))


class TestFoundInText(MatchCase):
	"""Safety rule 2: every string and number is in the RAW outside text, never in another answer."""

	def validate(self, output, outside, inputs=()):
		return checks.validate(output, {}, ["found_in_text"], list(inputs), outside)

	def test_a_value_copied_from_the_text_passes(self):
		text = {"mail": "Hi, this is Acme Traders. Please send 3 Blue Shirt and 1,200.50 rupees."}
		out = {"c": "acme   traders", "lines": [{"text": "Blue Shirt", "qty": 3}], "amount": 1200.5}
		self.assertEqual(self.validate(out, text), [])

	def test_an_invented_name_or_number_fails(self):
		text = {"mail": "This is Acme Traders. Send 3 Blue Shirt. Order 2026."}
		self.assertEqual(len(self.validate({"c": "Bharat Steel"}, text)), 1)
		self.assertEqual(len(self.validate({"q": 4}, text)), 1)
		# 2 is not in 2026: a number must be a whole number of the text, not a digit of one.
		self.assertEqual(len(self.validate({"q": 2}, text)), 1)
		self.assertEqual(self.validate({"q": 2026}, text), [])

	def test_a_full_width_or_hidden_character_does_not_hide_a_difference(self):
		text = {"mail": "Send 5 Widgets"}
		wide = unicodedata.normalize("NFKC", "ＷＩＤＧＥＴＳ")
		self.assertEqual(self.validate({"t": "ＷＩＤＧＥＴＳ"}, text), [])
		self.assertEqual(wide, "WIDGETS")
		self.assertEqual(len(self.validate({"t": "Gadgets"}, text)), 1)

	def test_it_compares_with_the_raw_text_and_never_with_the_models_input(self):
		# What the model was given (another step's answer) holds the name; the raw text does not.
		given = [{"customer_text": "Bharat Steel"}]
		self.assertEqual(len(self.validate({"c": "Bharat Steel"}, {"mail": "no names"}, inputs=given)), 1)

	def test_without_the_raw_text_every_value_fails(self):
		errors = checks.validate({"c": "Acme"}, {}, ["found_in_text"], [{"c": "Acme"}])
		self.assertEqual(len(errors), 1)

	def test_a_string_is_found_at_word_boundaries_only(self):
		# MT3 (F1): "a" is not in "banana", "10" is not in "1000", a cut name is not the name.
		self.assertEqual(len(self.validate({"c": "a"}, {"mail": "banana"})), 1)
		self.assertEqual(len(self.validate({"c": "10"}, {"mail": "order 1000"})), 1)
		self.assertEqual(len(self.validate({"c": "100"}, {"mail": "order 1000"})), 1)
		self.assertEqual(len(self.validate({"c": "ban"}, {"mail": "banana"})), 1)
		self.assertEqual(self.validate({"c": "10"}, {"mail": "order 10 pieces"}), [])
		self.assertEqual(self.validate({"c": "1200.5"}, {"mail": "total 1,200.50 rupees"}), [])

	def test_a_name_is_not_found_as_the_start_of_a_longer_name(self):
		text = {"mail": "Please invoice Acme Corporation today."}
		self.assertEqual(len(self.validate({"c": "Acme"}, text)), 1)
		self.assertEqual(self.validate({"c": "Acme Corporation"}, text), [])
		# Alone on its line, after a colon or a comma, or named alone somewhere else, it is found.
		self.assertEqual(self.validate({"c": "Acme"}, {"mail": "Customer: Acme\nItems: 3 shirts"}), [])
		self.assertEqual(self.validate({"c": "Acme"}, {"mail": "Dear Acme, thanks."}), [])
		self.assertEqual(self.validate({"c": "Acme"}, {"a": "Acme Corporation", "b": "ship to Acme."}), [])
		# A code with a digit or a hyphen is not a name: a capitalized word after it does not matter.
		self.assertEqual(self.validate({"c": "ITEM-001"}, {"mail": "ITEM-001 Blue Widget"}), [])

	def test_a_one_letter_string_is_found_only_as_a_whole_text(self):
		self.assertEqual(self.validate({"c": "a"}, {"mail": "a"}), [])
		self.assertEqual(len(self.validate({"c": "a"}, {"mail": "a b c"})), 1)

	def test_a_hidden_character_in_the_answer_is_refused(self):
		text = {"mail": "This is Acme Traders."}
		for value in (
			"\u202eAcme Traders\u202c",
			"Acme\u200b Traders",
			"Acme\u00adTraders",
			"Acme Traders\ufeff",
		):
			with self.subTest(value=value):
				errors = self.validate({"c": value}, text)
				self.assertEqual(len(errors), 1)
				self.assertIn("hidden character", errors[0])

	def test_each_item_is_judged_against_its_own_text(self):
		# F7: with for_each over ``context.data`` the answer for item 1 may not use item 2's value.
		step = (
			"think.json",
			{
				"prompt": "Name the customer.",
				"input_from": "context.data",
				"for_each": True,
				"output_schema": {
					"type": "object",
					"required": ["name"],
					"properties": {"name": {"type": "string"}},
				},
				"validators": ["found_in_text"],
			},
			"named",
		)
		name = self.routine(step)
		data = [{"t": "Acme Traders"}, {"t": "Zeta Works"}]
		wrong, right = {"name": "Zeta Works"}, {"name": "Zeta Works"}
		patcher, _calls = _model(wrong, wrong, right)
		with patcher:
			row = self.run_row(self.run_now(name, context={"event": "webhook", "data": data}))
		self.assertEqual(len(self.exceptions(row)), 1)
		self.assertEqual(self.exceptions(row)[0]["item"], 0)
		self.assertIn("is not in the text", row.exceptions_json)

	def test_the_think_step_uses_the_runs_context_data(self):
		name = self.routine(self.think(), self.match_customer(), self.match_rows(), self.sales_order())
		# A name the mail never said: the answer is refused, asked again, then set aside.
		bad = self.reply(customer="Bharat Steel")
		patcher, calls = _model(bad, bad)
		with patcher:
			row = self.run_row(self.run_now(name, context={"data": self.mail()}))
		self.assertEqual(len(calls), 2)
		self.assertEqual(row.status, "completed")
		self.assertIn("is not in the text", row.exceptions_json)


class TestTheMatch(MatchCase):
	"""Safety rule 3: exact or unique, read as the run person, no oracle."""

	def test_the_demo_makes_one_plan_with_the_matched_records(self):
		row = self.run_mail(self.demo())
		self.assertEqual(row.status, "waiting_approval", row.error)
		snap = self.snapshot(row)
		(entry,) = snap["items"]
		self.assertEqual(entry["tool"], "create_doc")
		values = entry["args"]["values"]
		self.assertEqual(values["customer"], self.customer)
		self.assertEqual(
			values["items"],
			[{"item_code": self.shirt, "qty": 3}, {"item_code": self.cap, "qty": 10}],
		)
		state = json.loads(row.state_json)
		self.assertEqual(state["__read__"]["matched"][0]["Customer"], [self.customer])
		self.assertEqual(sorted(state["__read__"]["matched"][0]["Item"]), sorted([self.shirt, self.cap]))

	def test_a_name_is_matched_whole_never_in_part(self):
		half = self.reply(customer=self.customer_name.split()[0])
		row = self.run_mail(self.demo(), data=self.mail(), reply=half)
		self.assertEqual(row.status, "completed")
		(set_aside,) = self.exceptions(row)
		self.assertEqual(set_aside["code"], "no_match")
		self.assertIn("No Customer has", set_aside["errors"][0])
		self.assertEqual(self.snapshot(row)["items"], [])

	def test_the_case_of_a_name_does_not_matter(self):
		shout = self.reply(customer=self.customer_name.upper())
		row = self.run_mail(self.demo(), data=self.mail(self.customer_name.upper()), reply=shout)
		self.assertEqual(row.status, "waiting_approval", row.exceptions_json)

	def test_an_email_must_be_one_customers_email(self):
		sender = f"orders-{self.marker}@acme.example"
		frappe.db.set_value("Customer", self.customer, "email_id", sender)
		mail = {"mail": f"From {sender}: send 3 Blue Shirt {self.marker}."}
		reply = self.reply(customer=sender, lines=[{"text": f"Blue Shirt {self.marker}", "qty": 3}])
		row = self.run_mail(self.demo(), data=mail, reply=reply)
		self.assertEqual(row.status, "waiting_approval", row.exceptions_json)
		self.assertEqual(self.snapshot(row)["items"][0]["args"]["values"]["customer"], self.customer)

	def test_an_unknown_customer_asks_and_names_no_record(self):
		row = self.run_mail(self.demo(), data=self.mail("Nobody Ltd"), reply=self.reply("Nobody Ltd"))
		self.assertEqual(row.status, "completed")
		(set_aside,) = self.exceptions(row)
		self.assertEqual(set_aside["code"], "no_match")
		self.assertEqual(set_aside["errors"], ["No Customer has that name."])
		self.assertNotIn(self.customer, row.exceptions_json + (row.error or ""))
		self.assertEqual(self.snapshot(row)["items"], [])
		# The owner reads it in the run result, not only in the exception rows.
		self.assertIn("No Customer has that name.", (row.error or "") + row.state_json)
		# F8: the sentence never echoes the outside text (the owner reads it in the exception's input).
		self.assertNotIn("Nobody Ltd", set_aside["errors"][0])
		self.assertNotIn(
			"Nobody Ltd", (row.error or "") + json.dumps(json.loads(row.state_json).get(S.NOTES_KEY))
		)

	def test_two_customers_with_one_name_are_not_picked_between(self):
		twin = f"Twin {self.marker}"
		first, second = self.make_customer(twin), self.make_customer(twin)
		row = self.run_mail(self.demo(), data=self.mail(twin), reply=self.reply(twin))
		(set_aside,) = self.exceptions(row)
		self.assertEqual(set_aside["code"], "ambiguous")
		self.assertIn(first, set_aside["errors"][0])
		self.assertIn(second, set_aside["errors"][0])
		self.assertEqual(self.snapshot(row)["items"], [])

	def test_one_bad_line_sets_the_whole_order_aside_and_names_the_line(self):
		lines = [{"text": f"Blue Shirt {self.marker}", "qty": 3}, {"text": "Green Hat", "qty": 2}]
		mail = self.mail(None, f"3 Blue Shirt {self.marker}", "2 Green Hat")
		row = self.run_mail(self.demo(), data=mail, reply=self.reply(lines=lines))
		self.assertEqual(row.status, "completed")
		(set_aside,) = self.exceptions(row)
		self.assertTrue(set_aside["errors"][0].startswith("Line 2: No Item has that code or name"))
		self.assertEqual(self.snapshot(row)["items"], [])

	def test_two_items_with_one_name_are_not_picked_between(self):
		self.make_item(f"CAP2-{self.marker}", f"Red Cap {self.marker}")
		row = self.run_mail(self.demo())
		(set_aside,) = self.exceptions(row)
		self.assertEqual(set_aside["code"], "ambiguous")
		self.assertTrue(set_aside["errors"][0].startswith("Line 2:"))

	def test_an_item_code_wins_over_a_name(self):
		lines = [{"text": f"SHIRT-{self.marker}", "qty": 1}]
		mail = {"mail": f"Hi, this is {self.customer_name}. Send 1 SHIRT-{self.marker}."}
		row = self.run_mail(self.demo(), data=mail, reply=self.reply(lines=lines))
		self.assertEqual(row.status, "waiting_approval", row.exceptions_json)

	def test_a_quantity_must_be_a_number_above_zero(self):
		lines = [{"text": f"Blue Shirt {self.marker}", "qty": 0}]
		mail = self.mail(None, f"0 Blue Shirt {self.marker}")
		row = self.run_mail(self.demo(), data=mail, reply=self.reply(lines=lines))
		(set_aside,) = self.exceptions(row)
		self.assertIn("quantity is not a number above 0", set_aside["errors"][0])

	def test_a_disabled_record_is_not_found(self):
		frappe.db.set_value("Item", self.cap, "disabled", 1)
		row = self.run_mail(self.demo())
		(set_aside,) = self.exceptions(row)
		self.assertEqual(set_aside["code"], "no_match")

	def test_a_record_the_person_cannot_read_reads_like_one_that_does_not_exist(self):
		hidden = f"Hidden {self.marker}"
		self.make_customer(hidden)
		self.make_customer(f"Visible {self.marker}")
		with_hidden = self.visible_only(f"Visible {self.marker}")
		self.assertTrue(with_hidden)
		sentences = {}
		for label, text in (("hidden", hidden), ("missing", f"Missing {self.marker}")):
			row = self.run_mail(self.demo(), data=self.mail(text), reply=self.reply(text))
			(set_aside,) = self.exceptions(row)
			sentences[label] = set_aside["errors"][0]
			self.assertEqual(set_aside["code"], "no_match")
		self.assertEqual(sentences["hidden"], sentences["missing"])
		self.assertEqual(sentences["hidden"], "No Customer has that name.")

	def visible_only(self, name: str) -> bool:
		"""A User Permission so the owner may read only this one Customer of the two."""
		self.allow("Customer", frappe.db.get_value("Customer", {"customer_name": name}, "name"))
		return True

	def test_the_match_reads_with_get_list_and_never_get_all(self):
		source = inspect.getsource(__import__("jarvis.agents.steps.code", fromlist=["code"]))
		match_part = source[source.index("# The record match") :]
		self.assertIn('"get_list"', match_part)
		self.assertNotIn("get_all", match_part)
		calls = []
		real = runner._read

		def spy(tool, args):
			calls.append((tool, args["doctype"]))
			return real(tool, args)

		with patch("jarvis.agents.runner._read", side_effect=spy):
			self.run_mail(self.demo())
		self.assertEqual({t for t, _d in calls}, {"get_list"})
		self.assertTrue({"Customer", "Item"} <= {d for _t, d in calls})

	def test_the_calculations_are_in_the_registry_with_their_flag(self):
		for name in ("match_customer", "match_supplier", "match_rows_to_items"):
			calc = calculations.get(name)
			self.assertTrue(calc.from_text and calc.returns.startswith("records_of"), name)
		self.assertFalse(calculations.get("match_items_by_code").from_text)


class TestALongerNameIsNotGuessedBetween(MatchCase):
	"""Safety rule 3 (W46): an exact match on "Acme" is not taken when the raw text names a longer
	record that starts with it ("acme corporation"), which a lowercase text hides from
	``found_in_text``. The sentence is the ordinary ambiguous one and never names the longer record."""

	def setUp(self):
		super().setUp()
		self.longer_name = f"{self.customer_name} Corporation"
		self.longer = self.make_customer(self.longer_name)

	def lowercase_mail(self, customer: str) -> dict:
		return {
			"mail": f"quote for {customer.lower()} please, 3 blue shirt {self.marker}, 10 red cap {self.marker}"
		}

	def direct(self, method: str, text: str, outside, key: str = "t"):
		"""One item through the match as the owner, with ``outside`` as the run's raw text."""
		ctx = SimpleNamespace(
			state={S.CONTEXT: {"data": outside}},
			read=lambda tool, args: runner._read(tool, args)["data"],
		)
		with _as(OWNER):
			if method == "match_rows_to_items":
				return code._match_lines(ctx, [{key: [{"text": text, "qty": 1}]}], key)[0]
			return code._match_parties(ctx, method, [{key: text}], key)[0]

	def test_a_lowercase_text_naming_the_longer_customer_is_ambiguous(self):
		# The mail names "acme ... corporation"; the model answers the short name, which a lowercase
		# text lets through ``found_in_text``.
		reply = self.reply(customer=self.customer_name.lower())
		row = self.run_mail(self.demo(), data=self.lowercase_mail(self.longer_name), reply=reply)
		self.assertEqual(row.status, "completed", row.error)
		(set_aside,) = self.exceptions(row)
		self.assertEqual(set_aside["code"], "ambiguous")
		self.assertTrue(set_aside["errors"][0].startswith("More than one Customer has that name:"))
		self.assertNotIn("Corporation", set_aside["errors"][0])
		self.assertEqual(self.snapshot(row)["items"], [])

	def test_a_lowercase_text_naming_only_the_short_name_matches(self):
		# The longer customer exists, but the text never names it.
		reply = self.reply(customer=self.customer_name.lower())
		row = self.run_mail(self.demo(), data=self.lowercase_mail(self.customer_name), reply=reply)
		self.assertEqual(row.status, "waiting_approval", row.exceptions_json)
		self.assertEqual(self.snapshot(row)["items"][0]["args"]["values"]["customer"], self.customer)

	def test_a_longer_customer_the_person_cannot_read_never_gets_in_the_way(self):
		self.allow("Customer", self.customer)
		reply = self.reply(customer=self.customer_name.lower())
		row = self.run_mail(self.demo(), data=self.lowercase_mail(self.longer_name), reply=reply)
		self.assertEqual(row.status, "waiting_approval", row.exceptions_json)
		self.assertEqual(self.exceptions(row), [])
		self.assertNotIn("Corporation", (row.error or "") + (row.exceptions_json or ""))

	def test_the_longer_name_needs_a_break_after_the_short_one(self):
		# "Acme Corp" is not a name that starts with "Acme" and a break in "acmecorp": whole tokens only.
		self.assertFalse(code._starts_longer("Acmeland", "acme"))
		self.assertTrue(code._starts_longer("Acme, Inc.", "acme"))
		self.assertTrue(code._starts_longer("ACME Corporation", "acme"))
		self.assertFalse(code._starts_longer("Acme", "acme"))

	def test_a_text_that_does_not_come_from_outside_changes_nothing(self):
		# No raw text (a start with no outside text): the exact match stands and nothing is read for it.
		ctx = SimpleNamespace(state={}, read=lambda *a: self.fail("no read without raw text"))
		self.assertFalse(code._longer_named(ctx, "Customer", ("customer_name",), "Acme", ["Acme"], {}))

	def test_a_longer_item_named_in_lowercase_text_sets_the_order_aside(self):
		self.make_item(f"CAP-L-{self.marker}", f"Red Cap {self.marker} Large")
		mail = {
			"mail": f"hi {self.customer_name.lower()}: 3 blue shirt {self.marker}, 10 red cap {self.marker} large"
		}
		reply = self.reply(
			customer=self.customer_name.lower(),
			lines=[
				{"text": f"blue shirt {self.marker}", "qty": 3},
				{"text": f"red cap {self.marker}", "qty": 10},
			],
		)
		row = self.run_mail(self.demo(), data=mail, reply=reply)
		(set_aside,) = self.exceptions(row)
		self.assertEqual(set_aside["code"], "ambiguous")
		self.assertTrue(set_aside["errors"][0].startswith("Line 2: More than one Item has that code or name"))
		self.assertNotIn("Large", set_aside["errors"][0])

	def test_an_item_only_the_short_name_is_in_the_text_matches(self):
		self.make_item(f"CAP-L-{self.marker}", f"Red Cap {self.marker} Large")
		one = self.direct("match_rows_to_items", f"red cap {self.marker}", {"m": f"10 red cap {self.marker}"})
		self.assertEqual(one.code, "")
		self.assertEqual(one.value[0]["item_code"], self.cap)

	def test_a_longer_item_the_person_cannot_read_does_not_count(self):
		self.make_item(f"CAP-L-{self.marker}", f"Red Cap {self.marker} Large")
		self.allow("Item", self.shirt, self.cap)
		outside = {"m": f"10 red cap {self.marker} large"}
		one = self.direct("match_rows_to_items", f"red cap {self.marker}", outside)
		self.assertEqual(one.code, "")
		self.assertEqual(one.value[0]["item_code"], self.cap)
		self.assertNotIn("Large", one.sentence)

	def test_a_longer_item_code_is_met_the_same_way(self):
		self.make_item(f"CAP-{self.marker}-XL", f"Red Cap XL {self.marker}")
		one = self.direct("match_rows_to_items", f"cap-{self.marker}", {"m": f"2 cap-{self.marker}-xl"})
		self.assertEqual(one.code, "ambiguous")

	# Live match demo 3 (2026-12-07): a mail line "Coffee Mug (SKU006)" found no Item, because only the
	# whole text was looked up. A name with its code in brackets now matches when both agree.
	def test_a_name_with_its_code_in_brackets_matches(self):
		for text in (
			f"Blue Shirt {self.marker} (SHIRT-{self.marker})",
			f"Blue Shirt {self.marker} [shirt-{self.marker}]",
		):
			with self.subTest(text=text):
				one = self.direct("match_rows_to_items", text, {"m": f"send 1 {text}"})
				self.assertEqual(one.code, "", one.sentence)
				self.assertEqual(one.value[0]["item_code"], self.shirt)

	def test_a_code_in_brackets_with_an_unknown_name_matches_the_code(self):
		text = f"the shirts (SHIRT-{self.marker})"
		one = self.direct("match_rows_to_items", text, {"m": f"send 1 {text}"})
		self.assertEqual(one.value[0]["item_code"], self.shirt)

	def test_an_unknown_code_in_brackets_falls_back_to_the_name(self):
		text = f"Blue Shirt {self.marker} (OLD-{self.marker})"
		one = self.direct("match_rows_to_items", text, {"m": f"send 1 {text}"})
		self.assertEqual(one.value[0]["item_code"], self.shirt)

	def test_a_name_and_a_code_of_two_items_are_not_picked_between(self):
		text = f"Red Cap {self.marker} (SHIRT-{self.marker})"
		one = self.direct("match_rows_to_items", text, {"m": f"send 1 {text}"})
		self.assertEqual(one.code, "ambiguous")

	def test_the_demo_order_mail_makes_a_card(self):
		lines = [
			{"text": f"Blue Shirt {self.marker} (SHIRT-{self.marker})", "qty": 2},
			{"text": f"Red Cap {self.marker} (CAP-{self.marker})", "qty": 1},
		]
		mail = self.mail(None, *(f"{ln['qty']} {ln['text']}" for ln in lines))
		row = self.run_mail(self.demo(), data=mail, reply=self.reply(lines=lines))
		self.assertEqual(row.status, "waiting_approval", row.exceptions_json)

	def test_a_longer_supplier_is_met_the_same_way(self):
		roles = ("Purchase User",)
		frappe.get_doc("User", OWNER).add_roles(*roles)
		self.addCleanup(lambda: frappe.get_doc("User", OWNER).remove_roles(*roles))
		frappe.clear_cache(user=OWNER)
		group = _leaf("Supplier Group", "supplier_group_name", "parent_supplier_group", "All Supplier Groups")
		names = {}
		for name in (f"Bolt {self.marker}", f"Bolt {self.marker} Traders"):
			names[name] = (
				frappe.get_doc({"doctype": "Supplier", "supplier_name": name, "supplier_group": group})
				.insert(ignore_permissions=True)
				.name
			)
		short, longer = names
		both = {"m": f"order from {longer.lower()}, 2 chairs"}
		self.assertEqual(self.direct("match_supplier", short.lower(), both).code, "ambiguous")
		only_short = {"m": f"order from {short.lower()}, 2 chairs"}
		self.assertEqual(self.direct("match_supplier", short.lower(), only_short).value, names[short])
		# The person may read only the short one: the longer never gets in the way, never shows.
		self.allow("Supplier", names[short])
		one = self.direct("match_supplier", short.lower(), both)
		self.assertEqual(one.value, names[short])
		self.assertEqual(one.sentence, "")


class TestAppsByItself(MatchCase):
	"""Safety rule 4: ``apps_by_itself`` is set only by the owner's own answer."""

	def test_no_values_dict_sets_it(self):
		name = self.demo(apps_by_itself=1)
		self.assertEqual(frappe.db.get_value(ROUTINE, name, "apps_by_itself"), 0)
		routine_store.save_routine({"apps_by_itself": 1, "title": "Again"}, owner=OWNER, name=name)
		self.assertEqual(frappe.db.get_value(ROUTINE, name, "apps_by_itself"), 0)
		doc = frappe.get_doc(ROUTINE, name)
		doc.apps_by_itself = 1
		doc.flags.from_agents_api = True
		doc.save(ignore_permissions=True)
		self.assertEqual(frappe.db.get_value(ROUTINE, name, "apps_by_itself"), 0)

	def test_the_owners_answer_sets_it_and_a_change_of_steps_resets_it(self):
		name = self.demo()
		version = frappe.db.get_value(ROUTINE, name, "version")
		routine_store.set_apps_by_itself(name, True, owner=OWNER)
		self.assertEqual(frappe.db.get_value(ROUTINE, name, "apps_by_itself"), 1)
		self.assertGreater(frappe.db.get_value(ROUTINE, name, "version"), version)
		# A title, the on/off switch or a limit keep it.
		routine_store.save_routine({"title": "Renamed", "max_items": 5}, owner=OWNER, name=name)
		self.assertEqual(frappe.db.get_value(ROUTINE, name, "apps_by_itself"), 1)
		# Other steps put it off: what the person allowed was the steps they saw.
		rows = [
			{
				"step_no": 1,
				"step": "notify.owner",
				"params_json": json.dumps({"template": "Hi"}),
				"out": "",
				"label": "Step 1",
			}
		]
		routine_store.save_routine({"steps": rows}, owner=OWNER, name=name)
		self.assertEqual(frappe.db.get_value(ROUTINE, name, "apps_by_itself"), 0)

	def test_only_the_owner_may_set_it(self):
		name = self.demo()
		with self.assertRaises(frappe.PermissionError):
			routine_store.set_apps_by_itself(name, True, owner="ua-other@example.com")
		self.assertEqual(frappe.db.get_value(ROUTINE, name, "apps_by_itself"), 0)

	def test_a_model_cannot_send_it(self):
		from jarvis.agents import builder
		from jarvis.tools import save_routine as tool

		self.assertNotIn("apps_by_itself", inspect.signature(tool.save_routine).parameters)
		with self.assertRaises(TypeError):
			tool.save_routine(agent=self.agent.name, apps_by_itself=True)
		# The builder's own call shape never carries it either.
		self.assertNotIn("apps_by_itself", inspect.getsource(builder))

	def test_a_template_never_carries_it_and_a_made_routine_starts_off(self):
		self.assertIn(("apps_by_itself", "outside_seen_json"), [r.fields for r in strip.ROUTINE_RULES])
		rule = next(r for r in strip.ROUTINE_RULES if "apps_by_itself" in r.fields)
		self.assertEqual(rule.result, strip.STRIP)
		row = frappe._dict(
			title="Mail orders",
			agent="a",
			routine_owner=OWNER,
			enabled=1,
			ask_first=0,
			apps_by_itself=1,
			outside_seen_json='{"x": "y"}',
			trigger_type="manual",
			max_items=0,
			max_model_calls=0,
			steps=[],
		)
		built = strip.Built(snapshot={})
		routine = strip.strip_routine(row, "r1", built)
		self.assertNotIn("apps_by_itself", json.dumps(routine))
		self.assertNotIn("outside_seen_json", json.dumps(routine))

	def test_a_copy_starts_off(self):
		self.assertNotIn("apps_by_itself", api_routines._COPY_FIELDS)
		name = self.demo()
		routine_store.set_apps_by_itself(name, True, owner=OWNER)
		with _as(OWNER):
			copy = api_routines.copy_routine(name)["data"]["name"]
		self.assertEqual(frappe.db.get_value(ROUTINE, copy, "apps_by_itself"), 0)

	def test_a_change_of_trigger_or_agent_resets_it_too(self):
		# F6: the steps are not the only thing the owner saw: the senders (trigger) and the limits (agent).
		name = self.demo()
		routine_store.set_apps_by_itself(name, True, owner=OWNER)
		routine_store.save_routine(
			{"trigger_type": "schedule", "cron": "0 9 * * *", "timezone": "UTC"}, owner=OWNER, name=name
		)
		self.assertEqual(frappe.db.get_value(ROUTINE, name, "apps_by_itself"), 0)
		routine_store.set_apps_by_itself(name, True, owner=OWNER)
		routine_store.save_routine({"cron": "0 10 * * *"}, owner=OWNER, name=name)
		self.assertEqual(frappe.db.get_value(ROUTINE, name, "apps_by_itself"), 0, "trigger settings")
		routine_store.set_apps_by_itself(name, True, owner=OWNER)
		other = self.make_agent(tools_json=TOOLS, schedule_prompt="")
		routine_store.save_routine({"agent": other.name}, owner=OWNER, name=name)
		self.assertEqual(frappe.db.get_value(ROUTINE, name, "apps_by_itself"), 0, "agent")
		# a title or a limit still keeps it
		routine_store.set_apps_by_itself(name, True, owner=OWNER)
		routine_store.save_routine({"title": "Renamed"}, owner=OWNER, name=name)
		self.assertEqual(frappe.db.get_value(ROUTINE, name, "apps_by_itself"), 1)

	def test_the_routine_dto_shows_it_to_the_owner(self):
		name = self.demo()
		with _as(OWNER):
			self.assertEqual(api_routines.get_routine(name)["data"]["apps_by_itself"], 0)
			routine_store.set_apps_by_itself(name, True, owner=OWNER)
			self.assertEqual(api_routines.get_routine(name)["data"]["apps_by_itself"], 1)
			listed = {r["name"]: r for r in api_routines.list_routines(self.agent.name)["data"]}
			self.assertEqual(listed[name]["apps_by_itself"], 1)

	def test_the_owner_turns_it_off_with_no_card_and_only_off(self):
		name = self.demo()
		routine_store.set_apps_by_itself(name, True, owner=OWNER)
		# off only: the endpoint takes no value, so it cannot raise it
		self.assertEqual(
			list(inspect.signature(api_routines.set_routine_apps_by_itself_off).parameters), ["name"]
		)
		with _as(OWNER):
			out = api_routines.set_routine_apps_by_itself_off(name)
			self.assertEqual(out["data"]["apps_by_itself"], 0)
			self.assertEqual(frappe.db.get_value(ROUTINE, name, "apps_by_itself"), 0)
			# off again stays off, and never turns it on
			self.assertEqual(api_routines.set_routine_apps_by_itself_off(name)["data"]["apps_by_itself"], 0)
		self.assertEqual(frappe.db.get_value(ROUTINE, name, "apps_by_itself"), 0)

	def test_another_person_cannot_turn_it_off(self):
		from jarvis.tests._user_agent_helpers import OTHER

		name = self.demo()
		routine_store.set_apps_by_itself(name, True, owner=OWNER)
		with _as(OTHER), self.assertRaises(frappe.PermissionError):
			api_routines.set_routine_apps_by_itself_off(name)
		self.assertEqual(frappe.db.get_value(ROUTINE, name, "apps_by_itself"), 1)

	def test_the_card_says_what_it_is_now(self):
		name = self.demo()
		call = {"action": "apps_by_itself", "routine": name, "agent": self.agent.name}
		call["seen"] = str(frappe.db.get_value(ROUTINE, name, "modified"))

		def now():
			with _as(OWNER):
				rows = self_routines.card(call)["rows"]
			return next(r["value"] for r in rows if r["label"] == "Now")

		self.assertEqual(now(), "Asks you first")
		routine_store.set_apps_by_itself(name, True, owner=OWNER)
		call["seen"] = str(frappe.db.get_value(ROUTINE, name, "modified"))
		self.assertEqual(now(), "No question")

	def test_the_card_action_sets_it_and_a_stale_card_does_nothing(self):
		name = self.demo()
		call = {
			"action": "apps_by_itself",
			"routine": name,
			"agent": self.agent.name,
			"seen": str(frappe.db.get_value(ROUTINE, name, "modified")),
		}
		self.assertIn("apps_by_itself", self_routines.CARD)
		with _as(OWNER):
			card = self_routines.card(call)
			self.assertIn("no question", card["headline"].lower() + json.dumps(card["rows"]).lower())
			routine_store.save_routine({"title": "Moved"}, owner=OWNER, name=name)
			with self.assertRaises(frappe.ValidationError):
				self_routines.apply(call)
		self.assertEqual(frappe.db.get_value(ROUTINE, name, "apps_by_itself"), 0)
		call["seen"] = str(frappe.db.get_value(ROUTINE, name, "modified"))
		with _as(OWNER):
			self_routines.apply(call)
		self.assertEqual(frappe.db.get_value(ROUTINE, name, "apps_by_itself"), 1)


class TestOutsidePlanAsksFirst(MatchCase):
	"""Safety rule 5: a plan fed by outside text asks first unless allowed, says where the text
	came from, marks every value from it, and the money cap still applies."""

	def test_the_demo_parks_a_card_even_when_the_routine_runs_by_itself(self):
		name = self.demo(ask_first=0)
		row = self.run_mail(name)
		self.assertEqual(row.status, "waiting_approval")
		self.assertEqual(frappe.db.get_value(runner.RUN, row.name, "approval_request") is None, False)
		snap = self.snapshot(row)
		self.assertTrue(snap["ask"])
		self.assertIn(outside_text.line(snap["outside"]), snap["will"])
		self.assertIn("Sales Order", snap["will"][0])

	def test_the_taint_line_has_the_chat_wording(self):
		from jarvis.chat import app_taint

		self.assertEqual(
			outside_text.LINE.replace("{0}", "X"),
			app_taint.LINE.replace("after reading {0}", "from X").replace("{0}", "X"),
		)

	def test_every_value_from_the_text_is_marked_and_a_fixed_value_is_not(self):
		step = self.sales_order(defaults={"order_type": "Sales"})
		row = self.run_mail(self.routine(self.think(), self.match_customer(), self.match_rows(), step))
		(entry,) = self.snapshot(row)["items"]
		marked = entry["shown"]["from_outside"]
		self.assertIn("customer", marked)
		self.assertIn("items", marked)
		self.assertNotIn("order_type", marked)
		self.assertIn("the text this run started with", marked)
		# A rate that can come from the text is marked too: it is a row value like the others.
		self.assertEqual(plan.entry_labels([entry])["from_outside"], "Came from outside text")

	def test_the_card_text_shows_the_taint_line_and_the_marks(self):
		from jarvis.agents import routine_ask

		row = self.run_mail(self.demo())
		text, full = routine_ask.card_text("Mail orders", self.snapshot(row))
		self.assertTrue(full)
		self.assertIn("This came from the text this run started with", text)
		self.assertIn("customer, items", text)
		rendered = plan.render("Mail orders", row.name, self.snapshot(row)["items"], [], 0)
		self.assertIn("from\\_outside", rendered)

	def test_the_web_call_and_the_app_name_the_source(self):
		state = {S.START_KEY: "webhook"}
		self.assertEqual(outside_text.source_words(state, "x"), "the web call")
		routine = self.demo()
		frappe.db.set_value(ROUTINE, routine, "trigger_config", json.dumps({"app": "gmail"}))
		# The app's name is the label of the connector the person sees; a fresh site ships one for gmail.
		with patch("jarvis.agents.agent_apps.labels", return_value={"gmail": "Gmail"}):
			self.assertEqual(outside_text.source_words({S.START_KEY: "app_event"}, routine), "Gmail")

	def test_a_plan_that_follows_only_the_owners_own_records_is_unchanged(self):
		with _as(OWNER):
			frappe.get_doc({"doctype": "ToDo", "description": f"{self.marker} src"}).insert()
		fetch = (
			"erp.list",
			{
				"doctype": "ToDo",
				"fields": ["name", "description"],
				"filters": {"description": f"{self.marker} src"},
			},
			"todos",
		)
		write = (
			"erp.create_draft",
			{"doctype": "ToDo", "values_from": "todos", "fields": ["description"]},
			"",
		)
		row = self.run_row(self.run_now(self.routine(fetch, write, ask_first=0)))
		self.assertEqual(row.status, "completed", row.error)
		snap = self.snapshot(row)
		self.assertFalse(snap["ask"])
		self.assertIsNone(snap["outside"])
		self.assertNotIn("from_outside", snap["items"][0]["shown"])

	def test_outside_fed_follows_think_check_and_calculation_steps(self):
		rows = [
			{
				"step_no": 1,
				"step": "think.json",
				"out": "a",
				"params_json": json.dumps({"input_from": "context.data"}),
			},
			{"step_no": 2, "step": "code.method", "out": "b", "params_json": json.dumps({"input_from": "a"})},
			{"step_no": 3, "step": "erp.list", "out": "c", "params_json": json.dumps({"doctype": "ToDo"})},
			{"step_no": 4, "step": "think.json", "out": "d", "params_json": json.dumps({"input_from": "c"})},
		]
		self.assertTrue(step_registry.outside_fed(rows, "b"))
		self.assertFalse(step_registry.outside_fed(rows, "d"))
		self.assertFalse(step_registry.outside_fed(rows, "context.docname"))
		# Only ``data`` is outside text: other keys a caller or a test puts in the context are not.
		self.assertFalse(step_registry.outside_fed(rows, "context.items"))
		self.assertFalse(step_registry.outside_fed(rows, "context"))
		self.assertTrue(step_registry.outside_fed(rows, "context", "webhook"))
		self.assertTrue(step_registry.outside_fed(rows, "context.data"))

	def test_the_walk_follows_every_param_that_carries_an_earlier_output(self):
		# F2: erp.get takes its record from ``name_from`` (an earlier output); the walk follows it.
		def row(no, step, out, **params):
			return {"step_no": no, "step": step, "out": out, "params_json": json.dumps(params)}

		think = row(1, "think.json", "t", input_from="context.data")

		def get(**p):
			return row(2, "erp.get", "rec", doctype="Customer", fields=["name"], **p)

		# text -> think -> erp.get(name_from t.customer) -> write(values_from rec)
		self.assertTrue(step_registry.outside_fed([think, get(name_from="t.customer")], "rec"))
		self.assertTrue(step_registry.outside_fed([think, get(name_from="t.customer")], "t"))
		# name_from straight from the run's text, from a check step, from a calculation
		self.assertTrue(step_registry.outside_fed([get(name_from="context.data")], "rec"))
		check = row(2, "check.rule", "c", rule="required_fields", input_from="t", fields=["customer"])
		after_check = row(3, "erp.get", "rec", doctype="Customer", fields=["name"], name_from="c.customer")
		self.assertTrue(step_registry.outside_fed([think, check, after_check], "rec"))
		calc = row(2, "code.method", "m", method="match_customer", input_from="t", keep="customer")
		after_calc = row(3, "erp.get", "rec", doctype="Customer", fields=["name"], name_from="m.customer")
		self.assertTrue(step_registry.outside_fed([think, calc, after_calc], "rec"))
		# an app read feeds a get the same way
		app = row(1, "app.read", "mail")
		self.assertTrue(step_registry.outside_fed([app, get(name_from="mail.id")], "rec"))
		# a fixed name, an item key of the owner's own fetch, or a get fed by owner's data is not outside
		self.assertFalse(step_registry.outside_fed([get(name="CUST-1")], "rec"))
		self.assertFalse(step_registry.outside_fed([get(name_from="customer")], "rec"))
		fetched = row(1, "erp.list", "todos", doctype="ToDo", fields=["name"])
		self.assertFalse(step_registry.outside_fed([fetched, get(name_from="todos.name")], "rec"))
		# a get fed by an earlier get that is fed by text
		again = row(3, "erp.get", "rec2", doctype="Customer", fields=["name"], name_from="rec.name")
		self.assertTrue(step_registry.outside_fed([think, get(name_from="t.customer"), again], "rec2"))

	def test_only_the_context_data_of_a_web_call_or_an_app_message_is_outside_text(self):
		# B: the whole context is the site's own for a document event, a schedule or a manual start.
		rows = []
		for start in (None, "manual", "schedule", "document_event", "state_reached"):
			with self.subTest(start=start):
				self.assertFalse(step_registry.outside_fed(rows, "context", start))
				self.assertFalse(step_registry.outside_fed(rows, "context.doc", start))
				self.assertTrue(step_registry.outside_fed(rows, "context.data", start))
		for start in ("webhook", "app_event"):
			with self.subTest(start=start):
				self.assertTrue(step_registry.outside_fed(rows, "context", start))
				self.assertFalse(step_registry.outside_fed(rows, "context.doc", start))

	def test_a_text_checked_think_step_always_asks_whatever_the_start(self):
		# The matrix: a think step checked against the text (found_in_text) may feed a match to a
		# record, so whatever follows it is outside fed for every start, the record event's own
		# text included (an Issue written from a mail). Without the check it follows the start.
		def think(validators):
			return {
				"step_no": 1,
				"step": "think.json",
				"out": "t",
				"params_json": json.dumps(
					{"prompt": "Pick the customer.", "input_from": "context", "validators": validators}
				),
			}

		match = {
			"step_no": 2,
			"step": "code.method",
			"out": "m",
			"params_json": json.dumps({"calculation": "match_customer", "input_from": "t", "keep": "c"}),
		}
		for start in (None, "manual", "schedule", "document_event", "state_reached", "webhook", "app_event"):
			with self.subTest(start=start):
				checked = [think([checks.FOUND_RULE]), match]
				self.assertTrue(step_registry.outside_fed(checked, "m", start))
				self.assertTrue(step_registry.outside_fed(checked, "t", start))
				plain = [think([]), match]
				self.assertEqual(
					step_registry.outside_fed(plain, "m", start), start in ("webhook", "app_event")
				)

	def test_a_document_event_write_from_the_context_stays_automatic(self):
		write = {
			"step_no": 1,
			"step": "erp.create_draft",
			"out": "",
			"params_json": json.dumps({"doctype": "ToDo", "values_from": "context", "defaults": {}}),
		}
		for start, expected in (("document_event", None), ("manual", None), ("schedule", None)):
			state = {S.STEPS_KEY: [write], S.START_KEY: start}
			self.assertEqual(outside_text.plan_source(state, "R", 0), expected, start)
			self.assertFalse(outside_text.fed(state, write))
		state = {S.STEPS_KEY: [write], S.START_KEY: "webhook"}
		self.assertEqual(outside_text.plan_source(state, "R", 0), outside_text.WEB_CALL)
		self.assertTrue(outside_text.fed(state, write))

	def test_apps_by_itself_lets_a_small_plan_run_and_the_money_cap_still_asks(self):
		# Allowed and under any cap: nothing asks. Allowed with a cap the order is over (or cannot
		# be priced): the cap asks, with its own line.
		name = self.demo()
		routine_store.set_apps_by_itself(name, True, owner=OWNER)
		frappe.db.set_value("Jarvis User Agent", self.agent.name, "money_cap", 1)
		row = self.run_mail(name)
		self.assertEqual(row.status, "waiting_approval", row.error)
		snap = self.snapshot(row)
		self.assertTrue(snap["ask"])
		self.assertTrue(any("money cap" in line for line in snap["will"]), snap["will"])

	def test_the_column_before_migrate_counts_as_off(self):
		meta = frappe.get_meta(ROUTINE)
		with patch.object(meta, "has_field", return_value=False):
			self.assertFalse(outside_text.by_itself("any"))


class TestNeverTwice(MatchCase):
	"""Safety rule 6: a retried run, or the same outside text again, makes no second draft."""

	def note_routine(self, **values) -> str:
		think = (
			"think.json",
			{
				"prompt": "Copy the note.",
				"input_from": "context.data",
				"output_schema": {"type": "object", "properties": {"description": {"type": "string"}}},
				"validators": ["found_in_text"],
			},
			"note",
		)
		write = (
			"erp.create_draft",
			{"doctype": "ToDo", "values_from": "note", "fields": ["description"]},
			"",
		)
		name = self.routine(
			think,
			write,
			trigger_type="webhook",
			trigger_config=json.dumps({"fields": ["note"]}),
			**values,
		)
		routine_store.set_apps_by_itself(name, True, owner=OWNER)
		with _as(OWNER):
			trigger_webhook.rotate_secret(name, OWNER)
		pass_try(name)
		routine_store.set_enabled(name, True, owner=OWNER)
		return name

	def call(self, name, text, number):
		patcher, _calls = _model({"description": text})
		with patcher:
			run = runner.start(
				name,
				trigger="webhook",
				run_user=OWNER,
				context={"dedupe_key": f"{name}:wh:{number}", "event": "webhook", "data": {"note": text}},
			)
			runner.execute(run)
		return self.run_row(run)

	def test_the_same_web_call_text_makes_one_draft_even_under_a_new_call_id(self):
		name = self.note_routine()
		text = f"{self.marker} please remember the milk"
		first = self.call(name, text, 1)
		self.assertEqual(first.status, "completed", first.error)
		self.assertEqual(frappe.db.count("ToDo", {"description": text}), 1)
		again = self.call(name, text, 2)
		self.assertEqual(again.status, "completed")
		self.assertIn(outside_text.ALREADY, again.error)
		self.assertEqual(frappe.db.count("ToDo", {"description": text}), 1)
		# Other text is another item.
		other = self.call(name, f"{text} and bread", 3)
		self.assertEqual(frappe.db.count("ToDo", {"description": f"{text} and bread"}), 1)
		self.assertEqual(other.status, "completed")

	def test_a_retry_of_the_run_that_made_the_change_is_not_blocked(self):
		name = self.note_routine()
		text = f"{self.marker} retry me"
		first = self.call(name, text, 1)
		state = json.loads(first.state_json)
		self.assertFalse(outside_text.already(state, name, first.name))
		# A retry is a new run of the same lineage (``__origin__``): the same text, not "another run".
		retry_state = {**state, S.ORIGIN_KEY: first.name}
		self.assertFalse(outside_text.already(retry_state, name, "RUN-RETRY"))
		# Any other run of that text is blocked.
		self.assertTrue(outside_text.already(state, name, "RUN-OTHER"))

	def test_the_second_claim_of_one_text_is_refused_under_the_routine_lock(self):
		name = self.note_routine()
		state = {
			S.START_KEY: "webhook",
			S.CONTEXT: {"data": {"note": f"{self.marker} race"}},
			S.GATE_KEY: {"2": {"outside": "the web call"}},
		}
		reads = []
		real = frappe.db.get_value

		def spy(doctype, name_, fieldname=None, *args, **kwargs):
			if fieldname == "outside_seen_json":
				reads.append(bool(kwargs.get("for_update")))
			return real(doctype, name_, fieldname, *args, **kwargs)

		with patch.object(frappe.db, "get_value", side_effect=spy):
			self.assertFalse(outside_text.blocked(state, name, "RUN-A"))
			outside_text.remember(state, name, "RUN-A")  # the first run's change is written
			self.assertTrue(outside_text.blocked(state, name, "RUN-B"))  # the second is refused
			self.assertFalse(outside_text.blocked(state, name, "RUN-A"))  # not its own lineage
		# Every read that decides takes the row lock (a plain read could miss the other run's mark).
		self.assertTrue(reads and all(reads), reads)

	def test_the_lock_and_the_mark_read_the_row_as_committed_now(self):
		# F5: under MariaDB snapshot isolation a locking read or a write of a row another connection
		# changed after the run's snapshot fails with 1020. ``txn.current_reads`` is the way out.
		name = self.note_routine()
		state = {
			S.START_KEY: "webhook",
			S.CONTEXT: {"data": {"note": f"{self.marker} snap"}},
			S.GATE_KEY: {"2": {"outside": "the web call"}},
		}
		with patch.object(outside_text.txn, "current_reads", wraps=outside_text.txn.current_reads) as spy:
			outside_text._seen(name)  # a plain read: no lock, no switch
			self.assertEqual(spy.call_count, 0)
			outside_text.blocked(state, name, "RUN-A")
			self.assertEqual(spy.call_count, 1)
			outside_text.remember(state, name, "RUN-A")
			self.assertGreaterEqual(spy.call_count, 3)  # the locked read and the write

	def test_a_plan_that_only_asked_leaves_no_mark(self):
		name = self.demo()
		row = self.run_mail(name)
		self.assertEqual(row.status, "waiting_approval")
		self.assertFalse(frappe.db.get_value(ROUTINE, name, "outside_seen_json"))

	def test_only_a_web_call_uses_the_text_mark_and_the_mark_is_bounded(self):
		name = self.note_routine()
		state = {S.START_KEY: "app_event", S.CONTEXT: {"data": {"note": "x"}}}
		self.assertFalse(outside_text.already(state, name, "RUN"))
		seen = {f"{i:032d}": "RUN" for i in range(outside_text.SEEN_MAX + 5)}
		frappe.db.set_value(ROUTINE, name, "outside_seen_json", json.dumps(seen))
		web = {
			S.START_KEY: "webhook",
			S.CONTEXT: {"data": {"note": "new text"}},
			S.GATE_KEY: {"2": {"outside": "the web call"}},
		}
		outside_text.remember(web, name, "RUN-NEW")
		kept = json.loads(frappe.db.get_value(ROUTINE, name, "outside_seen_json"))
		self.assertEqual(len(kept), outside_text.SEEN_MAX)
		self.assertIn(outside_text.content_key(web), kept)


class TestSchema(MatchCase):
	"""Safety rule 7: the new fields of Jarvis Routine."""

	def test_the_fields(self):
		meta = frappe.get_meta(ROUTINE)
		field = meta.get_field("apps_by_itself")
		self.assertEqual(
			(field.fieldtype, str(field.default), field.read_only, field.no_copy), ("Check", "0", 1, 1)
		)
		seen = meta.get_field("outside_seen_json")
		self.assertEqual((seen.fieldtype, seen.hidden, seen.read_only), ("Long Text", 1, 1))

	def test_a_new_routine_has_it_off(self):
		name = self.demo()
		self.assertEqual(frappe.db.get_value(ROUTINE, name, "apps_by_itself"), 0)
