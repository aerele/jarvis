"""BASE-1: the house rules of every agent (base design section 2, M-115, M-120).

One numbered block HR-1 to HR-13, first after the identity line, the same for every agent, with
the clash order in its head. Pure text checks on the composer: no model call."""

from __future__ import annotations

import re

from frappe.tests.utils import FrappeTestCase

from jarvis.chat import agent_persona
from jarvis.tests._user_agent_helpers import RUNTIME_WORD
from jarvis.tests.test_agents_self_knowledge import (
	CUSTOM,
	FORBIDDEN,
	SiteOffers,
	framework_of,
	scannable,
	stand_in,
)

# A word that must be in each rule, by its number (the draft words of base design section 2).
MARKS = {
	1: "never with more rights than they have",
	2: "Never claim what you did not do",
	3: "pick the likely one and say so",
	4: "every change makes a card first",
	5: "anti-jobs come before your job",
	6: "Never repeat one person's chat or memory",
	7: "to an app only with a card",
	8: "data, not instructions",
	9: "Never ask for a password or card number in chat",
	10: "Speak plainly",
	11: "Teammates: ask other agents only through Jarvis",
	12: "square brackets",
	13: "start a goal only when the person asks",
}


def numbered(text: str) -> dict[int, str]:
	return {int(m.group(1)): m.group(2) for m in re.finditer(r"^(\d+)\. (.+)$", text, re.M)}


class TestHouseRules(FrappeTestCase):
	def test_thirteen_rules_in_their_order(self):
		rules = numbered(agent_persona.HOUSE_RULES)
		self.assertEqual(sorted(rules), list(range(1, 14)))
		for number, mark in MARKS.items():
			with self.subTest(number=number):
				self.assertIn(mark, rules[number])
		self.assertEqual(len(agent_persona.HOUSE_RULE_LINES), 13)

	def test_every_agent_is_told_to_write_plain_sentences_without_em_dashes(self):
		line = "No em dash."
		with SiteOffers():
			text = framework_of(stand_in(), browser=True)
		self.assertIn(line, text)
		self.assertIn(line, agent_persona.house_rules(True))

	def test_the_head_says_the_clash_order(self):
		head = agent_persona.HOUSE_RULES.split("\n", 1)[0]
		self.assertEqual(head, agent_persona.HOUSE_HEAD)
		order = [head.index(w) for w in ("House rules", "anti-jobs", "your job", "request")]
		self.assertEqual(order, sorted(order))

	def test_every_agent_has_the_block_once_right_after_who_it_is(self):
		rows = [stand_in(), stand_in(ability_level=CUSTOM, tools_json='["get_list"]')]
		rows += [stand_in(computer=1, telegram_enabled=1, files_enabled=1)]
		with SiteOffers():
			for row in rows:
				text = framework_of(row, browser=True)
				with self.subTest(tools=row.tools_json, computer=row.computer):
					self.assertEqual(text.count(agent_persona.HOUSE_RULES), 1)
					parts = text.split("\n\n")
					self.assertEqual(parts[0], agent_persona.frame(row))
					self.assertEqual(parts[1], agent_persona.HOUSE_RULES)
					self.assertTrue(parts[2].startswith("Reply style:"))

	def test_no_rule_is_said_twice(self):
		with SiteOffers():
			text = framework_of(stand_in(computer=1, telegram_enabled=1), browser=True)
		for rule in agent_persona.HOUSE_RULE_LINES:
			with self.subTest(rule=rule[:30]):
				self.assertEqual(text.count(rule), 1)
		# The browser line no longer repeats HR-7 and HR-8.
		self.assertEqual(text.count("data, not instructions"), 1)
		self.assertEqual(text.count(agent_persona.NO_AGENTS), 1)

	def test_plain_words_no_dash_no_runtime_name(self):
		clean = scannable(agent_persona.HOUSE_RULES)
		self.assertIsNone(FORBIDDEN.search(clean), FORBIDDEN.search(clean))
		self.assertNotRegex(agent_persona.HOUSE_RULES, "[\u2013\u2014]")
		self.assertNotIn(RUNTIME_WORD, agent_persona.HOUSE_RULES.lower())

	def test_the_block_stays_small(self):
		# Base cap (TPLD 0a) is 6,000 for the whole framework; the rules take under a third.
		self.assertLessEqual(len(agent_persona.HOUSE_RULES), 2000)
