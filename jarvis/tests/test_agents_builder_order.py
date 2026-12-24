"""BO1 to BO4 (live demo 4, 2026-12-07): the order-mail routine, built from the exact first ask.

* BO1: a stock Sales Order needs a warehouse of its own company. The guide says so, and the save
  looks a fixed Warehouse or Company up (``step_registry._check_link_defaults``).
* BO2: the first ask is built, not answered with "paste the mail".
* BO3: a second routine of the same design: the refusal names the old routine and says how to make
  a new one; the routine list says an off routine does not run.
* BO4: a web call routine can be changed from chat: same address and secret, saved off, the card
  shows a change of the names the call sends.

Nothing here commits. The Link checks run on stand-ins, so the test site needs no Company."""

from __future__ import annotations

import json
from copy import deepcopy
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis.agents import app_step_guide, builder, routine_store, self_routines, step_registry, telegram_cards
from jarvis.chat import agent_persona
from jarvis.tests._user_agent_helpers import OWNER, _as
from jarvis.tests.test_agents_builder_outside import TITLE, OutsideCase
from jarvis.tests.test_agents_builder_routine_update import NOTE_STEPS, UpdateCase

ROUTINE = "Jarvis Routine"


class FakeMeta:
	def __init__(self, fields: dict):
		self.fields = fields

	def get_field(self, name):
		return self.fields.get(name)


ORDER_META = FakeMeta(
	{
		"set_warehouse": frappe._dict(fieldtype="Link", options="Warehouse"),
		"company": frappe._dict(fieldtype="Link", options="Company"),
		"delivery_date": frappe._dict(fieldtype="Date", options=""),
		"customer": frappe._dict(fieldtype="Link", options="Customer"),
	}
)
WAREHOUSES = {
	"Stores - ATD": frappe._dict(name="Stores - ATD", company="Demo Co", is_group=0),
	"Stores - AT": frappe._dict(name="Stores - AT", company="Other Co", is_group=0),
	"All Warehouses": frappe._dict(name="All Warehouses", company="Demo Co", is_group=1),
}


def look_up(doctype, filters=None, fields=None):
	"""A stand-in for ``frappe.get_all`` over the rows above: one read per link type."""
	names = filters["name"][1]
	if doctype == "Warehouse":
		return [WAREHOUSES[n] for n in names if n in WAREHOUSES]
	if doctype == "Company":
		return [frappe._dict(name=n) for n in names if n in ("Demo Co", "Other Co")]
	raise AssertionError(f"unexpected read of {doctype}")


class TestAWarehouseOfTheSameCompany(FrappeTestCase):
	"""BO1: the save looks a fixed Warehouse or Company up."""

	def check(self, defaults, owner="a@example.com", company="Demo Co", may_read=True):
		params = {"doctype": "Sales Order", "defaults": defaults}
		with (
			patch.object(step_registry.frappe, "get_meta", return_value=ORDER_META),
			patch.object(step_registry.frappe.db, "exists", return_value=True),
			patch.object(step_registry.frappe, "get_all", side_effect=look_up),
			patch.object(step_registry.frappe.defaults, "get_user_default", return_value=company),
			patch.object(step_registry.frappe, "has_permission", return_value=may_read) as allowed,
		):
			step_registry._check_link_defaults(4, params, owner)
		return allowed

	def refused(self, defaults, **kw) -> str:
		with self.assertRaises(frappe.ValidationError) as caught:
			self.check(defaults, **kw)
		return str(caught.exception)

	def test_a_warehouse_of_the_owners_company_passes(self):
		self.check({"set_warehouse": "Stores - ATD", "delivery_date": "{{today+7}}"})

	def test_a_warehouse_of_another_company_is_refused_by_name(self):
		# The live fault: "Stores - AT" belongs to another company.
		message = self.refused({"set_warehouse": "Stores - AT"})
		self.assertIn("Stores - AT", message)
		self.assertIn("Demo Co", message)
		self.assertIn("is_group 0", message)
		# The other company's name is a record the saver may not be allowed to see.
		self.assertNotIn("Other Co", message)

	def test_the_steps_own_company_default_is_the_company_it_is_compared_with(self):
		message = self.refused({"set_warehouse": "Stores - ATD", "company": "Other Co"}, company="Demo Co")
		self.assertIn("Other Co", message)

	def test_a_warehouse_that_does_not_exist_is_refused(self):
		message = self.refused({"set_warehouse": "Nowhere - X"})
		self.assertIn("no Warehouse with that name", message)
		self.assertIn("Never guess", message)

	def test_a_group_warehouse_is_refused(self):
		self.assertIn("is a group", self.refused({"set_warehouse": "All Warehouses"}))

	def test_a_company_that_does_not_exist_is_refused(self):
		self.assertIn("no Company with that name", self.refused({"company": "Ghost Co"}))

	def test_a_run_time_value_and_other_fields_are_not_looked_at(self):
		self.check(
			{"set_warehouse": "{{ask.warehouse}}", "delivery_date": "2026-12-14", "customer": "No One"}
		)

	def test_with_no_known_company_only_existence_is_checked(self):
		self.check({"set_warehouse": "Stores - AT"}, company="")

	def test_a_record_the_saver_may_not_read_gets_the_answer_of_a_missing_one(self):
		missing = self.refused({"set_warehouse": "Nowhere - X"})
		hidden = self.refused({"set_warehouse": "Stores - AT"}, may_read=False)
		self.assertEqual(hidden.replace("Stores - AT", "N"), missing.replace("Nowhere - X", "N"))
		self.assertNotIn("Other Co", hidden)
		self.assertNotIn("Demo Co", hidden)

	def test_the_read_is_asked_with_the_savers_own_permission(self):
		allowed = self.check({"set_warehouse": "Stores - ATD"}, owner="a@example.com")
		allowed.assert_called_once_with("Warehouse", "read", doc="Stores - ATD", user="a@example.com")

	def test_a_run_has_no_owner_and_does_not_look_anything_up(self):
		row = {
			"step_no": 1,
			"step": "erp.create_draft",
			"params_json": json.dumps(
				{"doctype": "Sales Order", "values_from": "x", "defaults": {"set_warehouse": "Nowhere - X"}}
			),
		}
		with (
			patch.object(step_registry, "check_shape"),
			patch.object(step_registry, "_agent_level_and_tools", return_value=("change", {"create_doc"})),
			patch.object(step_registry, "_check_link_defaults") as looked,
		):
			step_registry.check_steps([row], agent="x")
			looked.assert_not_called()
			step_registry.check_steps([row], agent="x", owner="a@example.com")
			looked.assert_called_once()

	def test_it_runs_at_save_and_not_at_each_run(self):
		# check_filled (each run, after the placeholders) must not read the database for a warehouse.
		rows = [
			{
				"step_no": 1,
				"step": "erp.create_draft",
				"params_json": json.dumps(
					{
						"doctype": "Sales Order",
						"values_from": "x",
						"defaults": {"set_warehouse": "Nowhere - X"},
					}
				),
			}
		]
		with patch.object(step_registry, "_check_link_defaults") as looked:
			step_registry.check_filled(rows)
		looked.assert_not_called()


class TestTheGuideSaysWhichWarehouse(FrappeTestCase):
	def test_the_guide_names_set_warehouse_for_both_orders_and_the_lookup(self):
		text = app_step_guide.GUIDE["warehouse"]
		for words in (
			"Sales Order",
			"Purchase",
			"set_warehouse",
			"same company",
			"is_group 0",
			"read tools",
			"Never guess a name",
		):
			with self.subTest(words=words):
				self.assertIn(words, text)
		self.assertIn("set_warehouse", app_step_guide.GUIDE["rules"])
		self.assertIn("see warehouse", app_step_guide.GUIDE["rules"])

	def test_the_demo_steps_do_not_name_a_warehouse(self):
		# The demo is saved as it is by test_agents_builder_outside: a made-up name would be a guess.
		(draft,) = [s for s in app_step_guide.STEPS if s["step"] == "erp.create_draft"]
		self.assertEqual(draft["params"]["defaults"], {"delivery_date": "{{today+7}}"})


class TestTheFirstAskIsBuilt(FrappeTestCase):
	"""BO2: five runs of five asked for a sample mail."""

	def test_the_persona_says_no_sample_is_needed(self):
		# FT3: the persona keeps the 41-character form (the budget); the rest rides in the per-turn note.
		self.assertEqual(agent_persona.ROUTINE_WHEN, '"When X, do Y" is a routine to build now.')

	def test_the_guide_says_build_now_and_no_sample(self):
		when = app_step_guide.GUIDE["when"]
		self.assertIn("Build it now", when)
		self.assertIn("never ask for a sample mail", when)

	def test_the_always_on_skill_has_the_same_row(self):
		from jarvis.agents import base_skills

		body = (base_skills.DIR / "missing-facts" / "SKILL.md").read_text(encoding="utf-8")
		self.assertIn("Build the routine now", body)
		self.assertIn("never ask for a sample", body)


class TestAWhenAskIsNotSearchedFirst(FrappeTestCase):
	"""FA1 (live demo 5): the Gmail app was connected, and the exact ask searched the mailbox three
	times and asked for a forward. Every text the model reads says the same short thing."""

	def test_the_persona_keeps_the_short_form_and_the_note_names_the_searches_it_forbids(self):
		# The persona is held to its budget (FT3); the per-turn note carries the full rule.
		self.assertIn('"When X, do Y"', agent_persona.ROUTINE_WHEN)
		self.assertIn("Search no mail, apps or records for an example", agent_persona.WHEN_NOTE)
		self.assertIn("whenever, every time", agent_persona.WHEN_NOTE)

	def test_the_per_turn_note_is_plain_text_with_no_bracket(self):
		note = agent_persona.WHEN_NOTE
		self.assertEqual(
			note,
			"a when ask (when, whenever, every time X, do Y) is a routine: build it now. Search no mail, "
			"apps or records for an example and ask for none: it comes when the routine runs",
		)
		self.assertFalse(set(note) & set("[]`"))

	def test_the_always_on_skill_does_not_send_a_when_ask_to_the_records(self):
		from jarvis.agents import base_skills

		body = (base_skills.DIR / "missing-facts" / "SKILL.md").read_text(encoding="utf-8")
		self.assertIn("never search mail, apps or records for an example", body)
		self.assertIn('Do not look for an example for a "when X happens, do Y" ask', body)

	def test_the_guide_says_no_search_for_a_sample(self):
		self.assertIn("never search a mailbox, an app or records for one", app_step_guide.GUIDE["when"])


class TestAChangeCardSaysSavingSwitchesItOff(UpdateCase):
	"""FA2 (live demo 5): the card said "It is on now. Test it again, then switch it on." for a
	routine that the change then saved OFF. The words are plain and only for a routine that is on."""

	def test_the_line_is_exact_and_on_the_card_while_the_routine_is_on(self):
		self.assertEqual(builder.SAVING_SWITCHES_OFF, "Saving switches it off. Test it, then switch it on.")
		routine_store.set_enabled(self.name, True, owner=OWNER)
		card, _sealed, _token = self.parked(
			"save_routine", {"agent": self.agent.name, "routine": self.name, "steps": NOTE_STEPS}
		)
		self.assertEqual(card["will"].count(builder.SAVING_SWITCHES_OFF), 1)
		self.assertTrue(card["on_now"])

	def test_a_change_of_a_routine_that_is_off_has_no_such_line(self):
		card, _sealed, _token = self.parked(
			"save_routine", {"agent": self.agent.name, "routine": self.name, "steps": NOTE_STEPS}
		)
		self.assertNotIn(builder.SAVING_SWITCHES_OFF, card["will"])
		self.assertFalse(card["on_now"])

	def test_the_fixed_it_is_on_now_text_is_never_fed(self):
		routine_store.set_enabled(self.name, True, owner=OWNER)
		card, _sealed, _token = self.parked(
			"save_routine", {"agent": self.agent.name, "routine": self.name, "steps": NOTE_STEPS}
		)
		self.assertFalse(card.get("was_on"))
		text = telegram_cards.self_card_text(card)
		self.assertIn(builder.SAVING_SWITCHES_OFF, text)
		self.assertNotIn("It is on now", text)

	def test_a_new_routine_has_no_such_line(self):
		card, _sealed, _token = self.parked(
			"save_routine", {"agent": self.agent.name, "title": "Fresh", "steps": NOTE_STEPS}
		)
		self.assertNotIn(builder.SAVING_SWITCHES_OFF, card["will"])
		self.assertFalse(card["on_now"])


class TestASecondRoutineOfTheSameDesign(OutsideCase):
	"""BO3: the refusal names the old routine and both next calls."""

	def test_the_title_refusal_names_the_routine_and_how_to_make_a_new_one(self):
		first = self.save()["routine"]
		message = self.refused("save_routine", self.spec())
		self.assertIn("already have a routine with this title", message)
		self.assertIn(TITLE, message)
		self.assertIn(first, message)
		self.assertIn("switched off", message)
		self.assertIn("call again with routine " + first, message)
		self.assertIn("use another title", message)

	def test_an_on_routine_is_named_as_on(self):
		first = self.save()["routine"]
		frappe.db.set_value(ROUTINE, first, "enabled", 1)
		self.assertIn("switched on", self.refused("save_routine", self.spec()))

	def test_another_title_makes_a_second_routine_of_the_same_design(self):
		self.save()
		self.save(title="Order mail v2")
		self.assertEqual(frappe.db.count(ROUTINE, {"agent": self.agent.name}), 2)

	def test_the_refusal_constant_has_both_next_calls(self):
		text = builder.TITLE_TAKEN
		self.assertIn("To change that one", text)
		self.assertIn("To make a new one", text)

	def test_the_list_says_an_off_routine_does_not_run(self):
		self.save()
		scope = frappe._dict(agent=self.agent.name, user=OWNER, telegram=None)
		with _as(OWNER), patch.object(self_routines, "person_scope", return_value=scope):
			out = self_routines.read("list")
		self.assertEqual(out["note"], self_routines.LIST_NOTE)
		for words in ("on false is switched off", "does not run", "make a new one"):
			self.assertIn(words, out["note"])
		self.assertFalse(out["routines"][0]["on"])


class TestChangingAWebCallRoutine(OutsideCase):
	"""BO4: the steps and the field names of a web call routine change from chat."""

	def setUp(self):
		super().setUp()
		self.hook = self.save()["routine"]
		# What the routine's screen made: an address and a secret, then switched on.
		frappe.db.set_value(
			ROUTINE,
			self.hook,
			{"webhook_id": "afbohook0123456789ab", "webhook_secret_hash": "a" * 64, "enabled": 1},
		)

	def stored(self):
		return frappe.db.get_value(
			ROUTINE,
			self.hook,
			["trigger_type", "trigger_config", "webhook_id", "webhook_secret_hash", "enabled", "title"],
			as_dict=True,
		)

	def update(self, **args):
		_card, sealed, _token = self.parked(
			"save_routine", {"agent": self.agent.name, "routine": self.hook, **args}
		)
		return _card, sealed, self.tool("save_routine", **sealed)

	def test_a_change_of_steps_keeps_the_fields_the_address_and_the_secret_and_saves_off(self):
		_card, sealed, out = self.update(steps=NOTE_STEPS)
		row = self.stored()
		self.assertEqual(frappe.db.count(ROUTINE, {"agent": self.agent.name}), 1, "no second routine")
		self.assertEqual(json.loads(row.trigger_config), {"fields": app_step_guide.FIELDS})
		self.assertEqual((row.webhook_id, row.webhook_secret_hash), ("afbohook0123456789ab", "a" * 64))
		self.assertEqual((row.trigger_type, row.enabled, row.title), ("webhook", 0, TITLE))
		self.assertTrue(out["updated"])
		self.assertEqual(sealed["trigger"]["fields"], app_step_guide.FIELDS)
		self.assertIn(app_step_guide.KEPT_WEBHOOK, out["note"])
		self.assertNotIn(app_step_guide.START_WEBHOOK, out["note"])

	def test_a_change_of_the_field_names_shows_on_the_card_and_is_saved(self):
		card, _sealed, _out = self.update(trigger={"type": "webhook", "fields": ["body", "subject"]})
		(change,) = [d for d in card["diff"] if d["label"] == "When"]
		self.assertIn("sender, subject, body", change["from"])
		self.assertIn("body, subject", change["to"])
		self.assertIn("sender, subject, body", card["before"])
		self.assertEqual(json.loads(self.stored().trigger_config), {"fields": ["body", "subject"]})
		self.assertEqual(self.stored().webhook_id, "afbohook0123456789ab")

	def test_a_change_that_names_no_fields_keeps_the_stored_ones(self):
		out = self.tool(
			"propose_routine", agent=self.agent.name, routine=self.hook, title="Order mail, changed"
		)
		self.assertTrue(out["valid"], out)
		self.assertEqual(out["trigger"]["type"], "webhook")
		self.assertEqual(out["trigger"]["fields"], app_step_guide.FIELDS)
		self.assertIn(app_step_guide.KEPT_WEBHOOK, out["note"])

	def test_a_change_that_leaves_the_fields_empty_is_still_refused(self):
		message = self.refused(
			"save_routine",
			{"agent": self.agent.name, "routine": self.hook, "trigger": {"type": "webhook", "fields": []}},
		)
		self.assertEqual(message, app_step_guide.NO_FIELDS)

	def test_a_change_the_web_call_may_not_make_is_refused_on_an_update_too(self):
		steps = deepcopy(app_step_guide.STEPS)
		steps[-1] = {
			"step": "erp.update",
			"params": {"doctype": "Sales Order", "values_from": "matched", "name_from": "x", "fields": ["a"]},
		}
		out = self.tool("propose_routine", agent=self.agent.name, routine=self.hook, steps=steps)
		self.assertFalse(out["valid"], out)

	def test_a_trigger_that_is_not_an_object_gets_the_plain_refusal(self):
		out = self.tool("propose_routine", agent=self.agent.name, routine=self.hook, trigger="webhook")
		self.assertFalse(out["valid"], out)
		self.assertIn("must be an object", out["problems"][0])

	def test_the_kind_is_still_never_changed_to_or_from_a_web_call(self):
		self.assertEqual(
			self.refused(
				"save_routine",
				{"agent": self.agent.name, "routine": self.hook, "trigger": {"type": "manual"}},
			),
			builder.UPDATE_FROM_WEBHOOK,
		)
		frappe.db.set_value(ROUTINE, self.hook, "trigger_type", "state_reached")
		self.assertEqual(
			self.refused(
				"save_routine", {"agent": self.agent.name, "routine": self.hook, "steps": NOTE_STEPS}
			),
			builder.UPDATE_OTHER_TRIGGER,
		)
