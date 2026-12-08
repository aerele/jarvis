"""BASE-14 / STK-8: the "Not now" button under an offer the agent made in its own chat.

The server finds the offer by its fixed opening line (``suggestions.OFFERS``) in the newest agent
reply and marks that reply (``offer``); the chat shows one "Not now" under it. These tests cover the
finding rule, the per-turn note that gives the lines, the marker, and the per-routine stack offer
(OFF until a share action exists). Fixtures from ``_user_agent_helpers``; no model, no network.
"""

from __future__ import annotations

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis.agents import api_agents, suggestions
from jarvis.chat import agent_persona
from jarvis.tests._user_agent_helpers import OTHER, OWNER, UserAgentCase, _as


def reply(text, **extra):
	return {"role": "assistant", "content": text, **extra}


class TestOfferIn(FrappeTestCase):
	def test_each_opening_line_is_found_with_its_feature(self):
		for feature, line in suggestions.OFFERS.items():
			with self.subTest(feature=feature):
				self.assertEqual(suggestions.offer_in(f"{line} It takes a minute."), feature)

	def test_case_spacing_and_punctuation_do_not_count(self):
		self.assertEqual(suggestions.offer_in("want   me ON telegram"), "telegram")
		self.assertEqual(suggestions.offer_in("**Want me on Telegram?**"), "telegram")

	def test_other_text_is_no_offer(self):
		for text in ("", None, "I can tell you about Telegram.", "Here are your invoices."):
			with self.subTest(text=text):
				self.assertIsNone(suggestions.offer_in(text))

	def test_the_stack_line_counts_only_when_the_offer_is_on(self):
		text = f"{suggestions.STACK_LEAD} It takes a minute."
		self.assertIsNone(suggestions.offer_in(text))
		with patch.object(suggestions, "STACK_OFFER_READY", True):
			self.assertEqual(suggestions.offer_in(text), suggestions.STACK)


class TestMarkOffer(FrappeTestCase):
	def mark(self, messages, quiet=()):
		with patch.object(suggestions, "quiet_features", return_value=list(quiet)):
			suggestions.mark_offer(messages, "a1", "UA-1", OWNER)
		return messages

	def test_the_newest_reply_with_an_offer_line_is_marked(self):
		rows = self.mark([reply("Hi"), {"role": "user", "content": "yes"}, reply("Want me on Telegram?")])
		self.assertEqual(rows[2]["offer"], {"feature": "telegram"})
		self.assertNotIn("offer", rows[0])

	def test_only_the_newest_reply_is_looked_at(self):
		rows = self.mark([reply("Want me on Telegram?"), reply("Here you go.")])
		self.assertNotIn("offer", rows[0])
		self.assertNotIn("offer", rows[1])

	def test_a_turned_down_offer_is_not_marked(self):
		rows = self.mark([reply("Want me on Telegram?")], quiet=["telegram"])
		self.assertNotIn("offer", rows[0])

	def test_a_streaming_or_failed_reply_is_not_marked(self):
		for extra in ({"streaming": 1}, {"error": "boom"}):
			with self.subTest(extra=extra):
				self.assertNotIn("offer", self.mark([reply("Want me on Telegram?", **extra)])[0])

	def test_a_stack_offer_carries_its_routine_and_needs_a_candidate(self):
		text = suggestions.STACK_LEAD
		with patch.object(suggestions, "STACK_OFFER_READY", True):
			with patch.object(suggestions, "stack_candidate", return_value="R-1"):
				self.assertEqual(self.mark([reply(text)])[0]["offer"], {"feature": "stack", "routine": "R-1"})
			with patch.object(suggestions, "stack_candidate", return_value=None):
				self.assertNotIn("offer", self.mark([reply(text)])[0])

	def test_a_failure_leaves_the_history_alone(self):
		rows = [reply("Want me on Telegram?")]
		with patch.object(suggestions, "offer_in", side_effect=RuntimeError("x")):
			suggestions.mark_offer(rows, "a1", "UA-1", OWNER)
		self.assertNotIn("offer", rows[0])


class TestOfferNote(FrappeTestCase):
	def note(self, quiet=(), shared=False, available=True, **row):
		row = frappe._dict({"owner": OWNER, "name": "UA-1", **row})
		with (
			patch.object(suggestions, "quiet_features", return_value=list(quiet)),
			patch("jarvis.agents.computer.available", return_value=available),
		):
			return suggestions.offer_note("a1", OWNER, row, shared)

	def test_the_note_gives_each_line_in_quotes(self):
		text = self.note()
		for line in suggestions.OFFERS.values():
			self.assertIn(f'"{line}"', text)
		self.assertNotIn(suggestions.STACK_LEAD, text, "the stack offer is off")

	def test_what_was_turned_down_or_is_on_already_is_left_out(self):
		text = self.note(quiet=["computer"], telegram_enabled=1)
		self.assertNotIn(suggestions.OFFERS["computer"], text)
		self.assertNotIn(suggestions.OFFERS["telegram"], text)
		self.assertIn(suggestions.OFFERS["sharing"], text)

	def test_sharing_is_for_the_owner_of_an_agent_not_shared_yet(self):
		self.assertNotIn(suggestions.OFFERS["sharing"], self.note(shared=True))
		with (
			patch.object(suggestions, "quiet_features", return_value=[]),
			patch("jarvis.agents.computer.available", return_value=True),
		):
			other = suggestions.offer_note("a1", OTHER, frappe._dict({"owner": OWNER}), False)
		self.assertNotIn(suggestions.OFFERS["sharing"], other)

	def test_the_computer_is_offered_only_where_the_site_has_one_and_the_agent_lacks_it(self):
		self.assertNotIn(suggestions.OFFERS["computer"], self.note(available=False))
		with patch("jarvis.chat.user_agents.computer_on", return_value=True):
			self.assertNotIn(suggestions.OFFERS["computer"], self.note())
		self.assertIn(suggestions.OFFERS["computer"], self.note())

	def test_nothing_left_is_an_empty_note(self):
		self.assertEqual(self.note(quiet=["telegram", "computer"], shared=True), "")


class TestStackCandidate(FrappeTestCase):
	def candidate(self, rows, declined=(), ready=True):
		with (
			patch.object(suggestions, "STACK_OFFER_READY", ready),
			patch.object(suggestions, "_routines_with_runs", return_value=[frappe._dict(r) for r in rows]),
			patch.object(suggestions, "stack_declined", side_effect=lambda a, u, r: r in declined),
		):
			return suggestions.stack_candidate("a1", OWNER, "UA-1")

	def test_the_routine_with_most_finished_runs_is_offered(self):
		self.assertEqual(self.candidate([{"name": "R-2", "runs": 9}, {"name": "R-1", "runs": 5}]), "R-2")

	def test_a_turned_down_routine_is_never_offered_again(self):
		rows = [{"name": "R-2", "runs": 9}, {"name": "R-1", "runs": 5}]
		self.assertEqual(self.candidate(rows, declined=["R-2"]), "R-1")
		self.assertIsNone(self.candidate(rows, declined=["R-2", "R-1"]))

	def test_off_until_a_share_action_exists(self):
		self.assertFalse(suggestions.STACK_OFFER_READY)
		self.assertIsNone(self.candidate([{"name": "R-1", "runs": 5}], ready=False))

	def test_a_failed_read_is_no_offer(self):
		with (
			patch.object(suggestions, "STACK_OFFER_READY", True),
			patch.object(suggestions, "_routines_with_runs", side_effect=RuntimeError("no table")),
		):
			self.assertIsNone(suggestions.stack_candidate("a1", OWNER, "UA-1"))


class TestTheNoteInTheTurn(UserAgentCase):
	def setUp(self):
		super().setUp()
		self.agent = self.make_agent()

	def tearDown(self):
		for feature in suggestions.FEATURES:
			frappe.defaults.clear_user_default(
				suggestions.KEY.format(agent_id=self.agent.agent_id, feature=feature), OWNER
			)
		super().tearDown()

	def test_the_per_turn_note_gives_the_lines_before_what_was_turned_down(self):
		with _as(OWNER):
			suggestions.not_now(self.agent.name, "sharing")
		text = agent_persona.who_is_chatting(self.agent.agent_id, OWNER)
		self.assertIn(suggestions.OFFERS["telegram"], text)
		self.assertNotIn(suggestions.OFFERS["sharing"], text)
		self.assertIn(agent_persona.WHEN_NOTE, text)  # a default agent has the routine tools
		self.assertLess(text.index(suggestions.OFFERS["telegram"]), text.index(agent_persona.WHEN_NOTE))
		self.assertTrue(text.endswith("; do not suggest sharing to them for now"), text)

	def test_a_shared_person_gets_no_sharing_line(self):
		with _as(OWNER):
			api_agents.set_access(self.agent.name, "Shared", [{"type": "User", "principal": OTHER}])
		with patch("jarvis.chat.agent_persona.display_name", return_value="Pat"):
			text = agent_persona.who_is_chatting(self.agent.agent_id, OTHER)
		self.assertNotIn(suggestions.OFFERS["sharing"], text)

	def test_not_now_to_a_stack_needs_a_routine_of_this_agent(self):
		with _as(OWNER), self.assertRaises(frappe.ValidationError):
			suggestions.not_now(self.agent.name, "stack")
		with _as(OWNER), self.assertRaises(frappe.ValidationError):
			suggestions.not_now(self.agent.name, "stack", "no-such-routine")

	def test_not_now_to_a_stack_is_kept_per_routine_for_good(self):
		key = suggestions.STACK_KEY.format(agent_id=self.agent.agent_id, routine="R-1")
		real = frappe.db.get_value

		def fake(doctype, *args, **kwargs):
			if doctype == suggestions.ROUTINE:
				return frappe._dict(agent=self.agent.name, routine_owner=OWNER)
			return real(doctype, *args, **kwargs)

		with _as(OWNER), patch.object(frappe.db, "get_value", side_effect=fake):
			out = suggestions.not_now(self.agent.name, "stack", "R-1")
		try:
			self.assertEqual(out["data"], {"feature": "stack", "routine": "R-1", "quiet_until": None})
			self.assertTrue(suggestions.stack_declined(self.agent.agent_id, OWNER, "R-1"))
			self.assertFalse(suggestions.stack_declined(self.agent.agent_id, OWNER, "R-2"))
		finally:
			frappe.defaults.clear_user_default(key, OWNER)
