"""w74: a person cannot have two agents with the same name.

Every way to make an agent refuses a name the person already uses (case, spacing and Unicode
compatibility ignored): the builder's card, the template make, the Agents page create and the
rename on the card. The card controller checks again inside the save, so a Confirm that waited
cannot slip a duplicate in. An update that keeps its own name passes. Another person may use the
same name. No database unique key: an old duplicate stays editable.
"""

from __future__ import annotations

import frappe

from jarvis.agents import agent_names, api_agents, builder, builder_rename
from jarvis.chat.actions_api import confirm_tool
from jarvis.tests._user_agent_helpers import DOCTYPE, OTHER, OWNER, _as
from jarvis.tests.test_agents_builder import CardCase
from jarvis.tests.test_agents_builder_templates_use import USE, ReviewCase

SPEC = {"tools": ["get_list"]}


class TestHelper(CardCase):
	def test_case_spacing_and_compatibility_forms_are_one_name(self):
		self.make_agent(agent_name="Quote Chaser")
		for name in ("quote chaser", "  QUOTE   Chaser ", "Quote Chaser", "Ｑuote Chaser"):
			with self.subTest(name):
				self.assertTrue(agent_names.name_taken(name, OWNER))
		self.assertFalse(agent_names.name_taken("Quote Chasers", OWNER))
		self.assertFalse(agent_names.name_taken("", OWNER))

	def test_the_old_import_path_still_works(self):
		self.make_agent(agent_name="Quote Chaser")
		self.assertTrue(builder_rename.name_taken("quote chaser", OWNER))

	def test_the_agent_itself_is_excluded(self):
		agent = self.make_agent(agent_name="Quote Chaser")
		self.assertFalse(agent_names.name_taken("Quote Chaser", OWNER, exclude=agent.name))
		self.assertTrue(agent_names.name_taken("Quote Chaser", OWNER))

	def test_another_person_may_use_the_same_name(self):
		self.make_agent(agent_name="Quote Chaser")
		self.assertFalse(agent_names.name_taken("Quote Chaser", OTHER))
		self.make_agent(OTHER, agent_name="Quote Chaser")
		self.assertEqual(frappe.db.count(DOCTYPE, {"agent_name": "Quote Chaser"}), 2)


class TestBuilderCreate(CardCase):
	def test_a_create_with_a_name_in_use_parks_nothing_and_says_what_to_do(self):
		self.make_agent(agent_name="Quote Chaser")
		message = self.refused("save_agent", {"agent_name": "Quote Chaser", **SPEC})
		self.assertIn("You already have an agent called Quote Chaser. Pick another name.", message)

	def test_case_and_spacing_clash(self):
		self.make_agent(agent_name="Quote Chaser")
		message = self.refused("save_agent", {"agent_name": "  quote   CHASER ", **SPEC})
		self.assertIn("already have an agent called", message)

	def test_another_person_may_use_the_name(self):
		self.make_agent(OTHER, agent_name="Quote Chaser")
		card, _sealed, token = self.parked("save_agent", {"agent_name": "Quote Chaser", **SPEC})
		self.assertTrue(token)
		self.assertEqual(card["name"], "Quote Chaser")

	def test_an_update_that_keeps_its_own_name_passes(self):
		agent = self.make_agent(agent_name="Quote Chaser")
		_card, sealed, token = self.parked(
			"save_agent", {"agent": agent.name, "agent_name": "Quote Chaser", "description": "New words."}
		)
		self.assertTrue(token)
		self.assertEqual(sealed["agent"], agent.name)

	def test_an_old_duplicate_stays_editable(self):
		first = self.make_agent(agent_name="Twin")
		second = self.make_agent(agent_name="Twin2")
		frappe.db.set_value(DOCTYPE, second.name, "agent_name", "Twin")  # data from before the rule
		for agent in (first, second):
			with _as(OWNER):
				doc = api_agents.update_card(agent.name, {"instructions": "Edited."})
			self.assertEqual(doc.agent_name, "Twin")

	def test_a_rename_to_another_agents_name_is_refused(self):
		self.make_agent(agent_name="Quote Chaser")
		other = self.make_agent(agent_name="Invoice Watch")
		message = self.refused("save_agent", {"agent": other.name, "agent_name": "quote chaser"})
		self.assertIn("already have an agent called", message)

	def test_confirm_checks_again_inside_the_save(self):
		_card, _sealed, token = self.parked("save_agent", {"agent_name": "Late Clash", **SPEC})
		# A second card was confirmed first: the name is taken by the time this one is confirmed.
		self.make_agent(agent_name="late clash")
		with _as(OWNER):
			out = confirm_tool(token)
		self.assertFalse(out["ok"], out)
		self.assertEqual(frappe.db.count(DOCTYPE, {"owner": OWNER}), 1)

	def test_the_controller_refuses_a_second_insert_and_a_rename_clash(self):
		self.make_agent(agent_name="Quote Chaser")
		with _as(OWNER), self.assertRaises(frappe.ValidationError):
			api_agents.create_card("Quote Chaser", fields={})
		other = self.make_agent(agent_name="Invoice Watch")
		with _as(OWNER), self.assertRaises(frappe.ValidationError):
			api_agents.update_card(other.name, {"agent_name": "QUOTE CHASER"})


class TestWizardCreate(CardCase):
	def create(self, name, user=OWNER):
		with _as(user):
			return api_agents.create_agent(agent_name=name, job="Chase quotes.", enabled=0)

	def test_a_name_in_use_is_refused(self):
		self.make_agent(agent_name="Quote Chaser")
		with self.assertRaises(frappe.ValidationError) as caught:
			self.create(" quote  chaser")
		self.assertIn("You already have an agent called", str(caught.exception))
		self.assertEqual(frappe.db.count(DOCTYPE, {"owner": OWNER}), 1)

	def test_a_new_name_and_another_persons_name_pass(self):
		self.make_agent(OTHER, agent_name="Quote Chaser")
		self.assertTrue(self.create("Quote Chaser")["ok"])
		self.assertTrue(self.create("Quote Chaser Two")["ok"])


class TestTemplateMake(ReviewCase):
	def test_a_name_in_use_is_a_problem_and_the_name_is_asked_again(self):
		self.make_agent(agent_name="My notes")
		out = self.ask(**self.make_args())
		self.assertFalse(out["valid"])
		self.assertTrue(any("You already have an agent called My notes" in p for p in out["problems"]), out)
		self.assertIn(USE.NAME_QUESTION, [q["q"] for q in out["ask"]])

	def test_case_clash_refuses_the_card(self):
		self.make_agent(agent_name="My Notes")
		message = self.refused("save_agent", self.make_args(agent_name="my  notes"))
		self.assertIn("already have an agent called", message)

	def test_another_person_may_use_the_name(self):
		self.share()
		self.make_agent(agent_name="My notes")
		out = self.ask(user=OTHER, **self.make_args())
		self.assertTrue(out["valid"], out)

	def test_confirm_checks_again_inside_the_make(self):
		self.share()
		_card, _sealed, token = self.parked("save_agent", self.make_args(), user=OTHER)
		self.make_agent(OTHER, agent_name="my notes")
		out = self.confirm_as(OTHER, token)
		self.assertFalse(out["ok"], out)
		self.assertEqual(frappe.db.count(DOCTYPE, {"owner": OTHER}), 1)


class TestRename(CardCase):
	def test_rename_uses_the_shared_message(self):
		self.make_agent(agent_name="Taken")
		with _as(OWNER), self.assertRaises(frappe.ValidationError) as caught:
			agent_names.require_free("taken", OWNER)
		self.assertEqual(str(caught.exception), "You already have an agent called taken. Pick another name.")
		self.assertTrue(builder.MAX_NAME)
