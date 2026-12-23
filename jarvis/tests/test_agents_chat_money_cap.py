"""BASE-6, the chat half: the money cap on a user agent's chat writes.

``jarvis.agents.chat_money_cap`` asks the same question as a routine's plan (``plan.cap_line``):
a write above the agent's ``money_cap``, or one whose amount cannot be worked out, parks a card
in every mode, and the card says so. No amount is really worked out here (``amount_of`` is a
stand-in; ToDo has no total), and no model is called.
"""

from __future__ import annotations

from unittest.mock import patch

import frappe
from frappe.utils import now_datetime

from jarvis import api
from jarvis.agents import chat_money_cap, telegram_cards
from jarvis.agents.steps import plan
from jarvis.chat import user_agents
from jarvis.tests._user_agent_helpers import DOCTYPE, OWNER, _as
from jarvis.tests.test_agents_abilities import AbilityCase
from jarvis.tests.test_agents_card import WEB_KEY
from jarvis.tests.test_confirm_gate import _spy_mint
from jarvis.tools import _agent_run_ctx

CHANGE = user_agents.LEVEL_CHANGE
INVOICE = {"doctype": "Sales Invoice", "values": {"customer": "C"}}
NEVER = AssertionError("never priced")


class CapCase(AbilityCase):
	def setUp(self):
		super().setUp()
		# ToDo has no amount; everything else here has one, whether or not ERPNext is installed.
		self._start(patch.object(plan, "_has_money", side_effect=lambda doctype: doctype != "ToDo"))
		self._start(patch.object(plan, "_known_total", side_effect=lambda doctype: doctype != "ToDo"))

	def _start(self, patcher):
		mock = patcher.start()
		self.addCleanup(patcher.stop)
		return mock

	def capped_agent(self, cap=1000):
		agent = self.level_agent(CHANGE)
		frappe.db.set_value(DOCTYPE, agent.name, plan.CAP_FIELD, cap)
		return agent

	def in_web_chat(self, agent):
		_agent_run_ctx.set_session_key(WEB_KEY.format(agent.agent_id))


class TestTheLines(CapCase):
	def test_an_ordinary_chat_a_routine_and_no_cap_are_never_priced(self):
		agent = self.capped_agent()
		with patch.object(plan, "amount_of", side_effect=NEVER):
			_agent_run_ctx.clear_session_key()
			self.assertEqual(chat_money_cap.lines("create_doc", INVOICE), [], "the main chat")
			frappe.flags.in_agent_routine = True
			frappe.flags.agent_routine_agent = agent.name
			self.assertEqual(chat_money_cap.lines("create_doc", INVOICE), [], "a routine has its own gate")
			self._clear_routine_flags()
			frappe.db.set_value(DOCTYPE, agent.name, plan.CAP_FIELD, 0)
			self.in_web_chat(agent)
			self.assertEqual(chat_money_cap.lines("create_doc", INVOICE), [], "the cap is off")

	def test_a_tool_with_no_amount_is_never_priced(self):
		self.in_web_chat(self.capped_agent())
		with patch.object(plan, "amount_of", side_effect=NEVER):
			for tool in ("get_doc", "delete_doc", "cancel_doc", "run_method", "send_email"):
				self.assertEqual(chat_money_cap.lines(tool, {"doctype": "Sales Invoice", "name": "X"}), [])
			todo = {"doctype": "ToDo", "values": {"description": "d"}}
			self.assertEqual(chat_money_cap.lines("create_doc", todo), [], "a record with no amount")

	def test_over_the_cap_gets_one_plain_line_naming_the_cap(self):
		self.in_web_chat(self.capped_agent())
		with patch.object(plan, "amount_of", return_value=(5000.0, "INR")):
			(line,) = chat_money_cap.lines("create_doc", INVOICE)
		self.assertTrue(line.startswith("Above the money cap of"), line)
		self.assertIn("for this agent:", line)
		self.assertIn("5,000", line)
		self.assertNotIn("Change 1", line, "one write needs no number")

	def test_under_the_cap_or_exactly_at_it_has_no_line(self):
		self.in_web_chat(self.capped_agent())
		for amount in (999.0, 1000.0, -1000.0):
			with patch.object(plan, "amount_of", return_value=(amount, "INR")):
				self.assertEqual(chat_money_cap.lines("create_doc", INVOICE), [], amount)

	def test_an_amount_that_cannot_be_worked_out_asks(self):
		self.in_web_chat(self.capped_agent())
		with patch.object(plan, "amount_of", return_value=(None, None)):
			(line,) = chat_money_cap.lines("update_doc", {**INVOICE, "name": "SINV-1", "changes": {}})
		self.assertIn("could not be worked out", line)

	def test_a_check_that_fails_asks_never_lets_the_write_pass(self):
		self.in_web_chat(self.capped_agent())
		with patch.object(plan, "amount_of", side_effect=RuntimeError("boom")):
			(line,) = chat_money_cap.lines("create_doc", INVOICE)
		self.assertIn("could not be worked out", line)

	def test_a_session_whose_agent_cannot_be_found_asks(self):
		_agent_run_ctx.set_session_key("agent:agent-u-0000000000:dashboard:x")
		with patch.object(plan, "amount_of", side_effect=NEVER):
			(line,) = chat_money_cap.lines("create_doc", INVOICE)
		self.assertIn("money cap of this agent could not be read", line)

	def test_a_record_made_from_another_is_unknown_without_a_calculation(self):
		self.in_web_chat(self.capped_agent())
		args = {**INVOICE, "mapped_from": {"source_doctype": "Sales Order", "source_name": "SO-1"}}
		with patch.object(plan, "amount_of", side_effect=NEVER):
			(line,) = chat_money_cap.lines("create_doc", args)
		self.assertIn("could not be worked out", line)

	def test_a_submit_a_workflow_action_and_an_amend_price_the_stored_record(self):
		self.in_web_chat(self.capped_agent())
		seen = []

		def price(entry):
			seen.append(entry)
			return 5000.0, "INR"

		with patch.object(plan, "amount_of", side_effect=price):
			for tool in ("submit_doc", "apply_workflow_action", "amend_doc"):
				found = chat_money_cap.lines(tool, {"doctype": "Sales Invoice", "name": "SINV-1"})
				self.assertEqual(len(found), 1, tool)
		self.assertEqual(
			seen[0],
			{"tool": "update_doc", "args": {"doctype": "Sales Invoice", "name": "SINV-1", "changes": {}}},
		)
		self.assertEqual(len(seen), 3)

	def test_a_batch_numbers_each_write_that_is_over(self):
		self.in_web_chat(self.capped_agent())
		amounts = iter([(5000.0, "INR"), (10.0, "INR"), (9000.0, "INR")])
		docs = {"docs": [INVOICE, INVOICE, INVOICE]}
		with patch.object(plan, "amount_of", side_effect=lambda entry: next(amounts)):
			found = chat_money_cap.lines("create_doc", docs)
		self.assertEqual(len(found), 2)
		self.assertTrue(found[0].startswith("Change 1: Above the money cap"), found)
		self.assertTrue(found[1].startswith("Change 3: Above the money cap"), found)
		names = {"doctype": "Sales Invoice", "names": ["A", "B"]}
		with patch.object(plan, "amount_of", return_value=(5000.0, "INR")):
			self.assertEqual(len(chat_money_cap.lines("submit_doc", names)), 2)
		updates = {"doctype": "Sales Invoice", "updates": [{"name": "A", "changes": {"x": 1}}]}
		with patch.object(plan, "amount_of", return_value=(5000.0, "INR")):
			self.assertEqual(len(chat_money_cap.lines("update_doc", updates)), 1)

	def test_every_record_of_a_one_card_create_is_priced_not_only_the_first_twenty(self):
		self.in_web_chat(self.capped_agent())
		# a card holds up to 100 records: the one over the cap is at index 25
		amounts = [(10.0, "INR")] * 25 + [(9000.0, "INR")] + [(10.0, "INR")] * 24
		priced = iter(amounts)
		docs = {"docs": [INVOICE] * 50}
		with patch.object(plan, "amount_of", side_effect=lambda entry: next(priced)):
			found = chat_money_cap.lines("create_doc", docs)
		self.assertEqual(len(found), 1)
		self.assertTrue(found[0].startswith("Change 26: Above the money cap"), found)

	def test_records_past_what_is_checked_fail_closed(self):
		from jarvis.tools._bulk import MAX_CARD_RECORDS

		self.in_web_chat(self.capped_agent())
		docs = {"docs": [INVOICE] * (MAX_CARD_RECORDS + 1)}
		with patch.object(plan, "amount_of", return_value=(1.0, "INR")):
			found = chat_money_cap.lines("create_doc", docs)
		self.assertEqual(len(found), 1, "the record past the cut cannot be priced, so the card asks")
		self.assertIn(f"Change {MAX_CARD_RECORDS + 1}:", found[0])

	def test_the_text_names_the_cap_and_the_next_step(self):
		self.assertEqual(chat_money_cap.text_of([]), "")
		text = chat_money_cap.text_of(["Above the money cap of 1,000 for this agent: 5,000."])
		self.assertEqual(
			text,
			"Above the money cap of 1,000 for this agent: 5,000. Confirm to go ahead, or cancel to stop.",
		)

	def test_attach_puts_the_text_on_the_card_and_the_preview(self):
		card = {"warning": {"jobs": 2}}
		preview = {"would": "x"}
		chat_money_cap.attach(["Above the cap."], card, preview)
		self.assertEqual(card["warning"]["jobs"], 2, "the trial's warning stays")
		self.assertEqual(card["warning"]["money_cap"], preview["money_cap"])
		self.assertIn("Confirm to go ahead", preview["money_cap"])
		plain, bare = {}, {}
		chat_money_cap.attach([], plain, bare)
		self.assertEqual((plain, bare), ({}, {}), "nothing to say, nothing added")
		chat_money_cap.attach(
			["Above the cap."], None, bare
		)  # no card (the raw fallback): the preview still says it
		self.assertIn("money_cap", bare)


class TestTelegramText(CapCase):
	def test_the_line_is_added_escaped_and_a_text_that_no_longer_fits_has_no_approve(self):
		preview = {"money_cap": "Above the cap <b>& more</b>."}
		text, full = chat_money_cap.with_telegram_text("Create ToDo", True, "create_doc", {}, preview)
		self.assertTrue(full)
		self.assertEqual(text, "Create ToDo\nAbove the cap &lt;b&gt;&amp; more&lt;/b&gt;.")
		self.assertEqual(
			chat_money_cap.with_telegram_text("Create ToDo", True, "create_doc", {}, {}),
			("Create ToDo", True),
		)
		self.assertEqual(
			chat_money_cap.with_telegram_text("Too long", False, "create_doc", {}, preview),
			("Too long", False),
		)
		from jarvis.agents.telegram_card_text import MAX_TEXT

		long_text, long_full = chat_money_cap.with_telegram_text(
			"x" * (MAX_TEXT - 3), True, "create_doc", {"doctype": "ToDo"}, preview
		)
		self.assertFalse(long_full)
		self.assertIn("too long to show here", long_text)

	def test_the_park_uses_it(self):
		self.assertIs(telegram_cards.chat_money_cap, chat_money_cap)


class TestTheCardInEveryMode(CapCase):
	"""With the agent's own always-card rule switched off (so only the cap can force a card),
	an over-the-cap write still parks in every mode, and a write under the cap does not."""

	def modes(self):
		fresh = str(now_datetime())
		return {
			"ordinary": {},
			"auto mode": {"auto_mode": 1},
			"armed macro": {"skip_confirmation": 1},
			"approved skill run": {"skill_autorun": 1, "skill_autorun_at": fresh},
			"confirm all": {"request_autorun": 1, "request_autorun_at": fresh},
		}

	def attempt(self, agent, flags, amount):
		with _as(OWNER):
			conv = user_agents.open_conversation(frappe.db.get_value(DOCTYPE, agent.name, "*", as_dict=True))
		if flags:
			frappe.db.set_value("Jarvis Conversation", conv, flags)
		_agent_run_ctx.set_session_key(frappe.db.get_value("Jarvis Conversation", conv, "session_key"))
		patcher, captured = _spy_mint()
		args = {"doctype": "ToDo", "values": {"description": "d"}}
		with (
			_as(OWNER),
			patch("jarvis.api.dispatch"),
			patch("jarvis.api._run_covered_write") as covered,
			patch.object(api, "_agent_always_card", return_value=False),
			patch.object(plan, "_has_money", return_value=True),  # ToDo stands in for an invoice
			patch.object(plan, "_known_total", return_value=True),
			patch.object(plan, "amount_of", return_value=(amount, "INR")),
			patcher,
		):
			result = api._run_tool("create_doc", dict(args), conversation=conv)
		return result, captured, covered

	def test_over_the_cap_parks_with_the_line_in_every_mode(self):
		agent = self.capped_agent(1000)
		for mode, flags in self.modes().items():
			with self.subTest(mode=mode):
				result, captured, covered = self.attempt(agent, flags, 5000.0)
				self.assertEqual(result["data"]["status"], "pending_confirmation", result)
				covered.assert_not_called()
				preview = captured["kwargs"]["preview"]
				self.assertIn("Above the money cap of", preview["money_cap"])
				self.assertIn("Confirm to go ahead", preview["money_cap"])
				self.assertIn("money_cap", result["data"]["preview"], "the model reads it too")
				card = preview.get("card")
				if isinstance(card, dict):
					self.assertEqual(card["warning"]["money_cap"], preview["money_cap"])

	def test_under_the_cap_the_write_goes_the_way_it_always_did(self):
		agent = self.capped_agent(1000)
		_result, captured, covered = self.attempt(agent, {"auto_mode": 1}, 500.0)
		covered.assert_called_once()
		self.assertNotIn("kwargs", captured, "no card was parked")
