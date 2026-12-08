"""Security review fixes, 2026-12-07 (Telegram buttons and notices, the builder cards, the SPA
working line, the agent caps). Contract rows ST1 and up (``docs/agents-framework-contract.md``).

* ST1 to ST3: ``steps.tool_error`` keeps the ERP sentence only for a missing field.
* ST4: [Turn back on] works only while the routine is off by the 3-failure rule.
* ST5: the switch-off message is never sent twice.
* ST6: ``suggestions.offer_in`` matches only a reply that STARTS with the offer line.
* ST7: the card of a changed web call routine says it keeps its web address and secret.
* ST9: the per-owner agent cap is a locking read, after the DocType row.
* ST10: the Warehouse and Company defaults are read once per link type.

ST8, the working line (``toolLabels.js``), is checked in ``frontend/src/lib/toolLabels.spec.js``.
"""

from __future__ import annotations

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis.agents import (
	builder,
	routine_store,
	step_registry,
	suggestions,
	telegram_buttons,
	telegram_turn_on,
)
from jarvis.agents import steps as S
from jarvis.chat import user_agents
from jarvis.tests import test_agents_builder_outside as outside
from jarvis.tests import test_agents_builder_routine_update as update
from jarvis.tests import test_agents_telegram_experience as base
from jarvis.tests import test_agents_turn_back_on as turn_back_on
from jarvis.tests._user_agent_helpers import DOCTYPE, OWNER, UserAgentCase, _as

HTTPS = turn_back_on.HTTPS
ROUTINE = turn_back_on.ROUTINE
NOTE_STEPS = update.NOTE_STEPS

SECRET = "Credit limit has been crossed for customer ACME Ltd (9,40,000 / 5,00,000)"


def envelope(message, code="InvalidArgumentError", **error):
	return {"ok": False, "error": {"code": code, "message": message, **error}}


class TestOnlyAMissingFieldKeepsTheErpSentence(FrappeTestCase):
	"""ST1 to ST3."""

	def test_st1_a_secret_looking_validation_sentence_gets_the_fixed_words(self):
		for extra in ({}, {"kind": "not_fixable"}, {"kind": "fixable"}):
			with self.subTest(extra=extra):
				err = S.tool_error(envelope(SECRET, **extra))
				self.assertEqual(err.code, "invalid_input")
				self.assertEqual(err.message, S.error_words.sentence(S.error_words.INVALID))
				for word in ("ACME", "5,00,000", "Credit"):
					self.assertNotIn(word, err.message)
				self.assertIn("ACME", err.detail, "kept for the Error Log")

	def test_st1_a_duplicate_or_stock_sentence_is_fixed_words_too(self):
		for text in (
			"A Customer named 'Jane Roy' already exists",
			"Item X needs 5 more units in Stores - AT",
		):
			with self.subTest(text=text):
				err = S.tool_error(envelope(text, kind="fixable"))
				self.assertEqual(err.message, S.error_words.sentence(S.error_words.INVALID))

	def test_st2_a_missing_field_keeps_the_sentence_in_its_shapes(self):
		for text in (
			"Please enter Delivery Date",
			"Delivery Date is mandatory",
			"Error: Value missing for Sales Order: Delivery Date",
			"Value missing for: Customer.",
			"[Sales Order, new-sales-order-ab12]: delivery_date, customer",
		):
			with self.subTest(text=text):
				err = S.tool_error(envelope(text, kind="fixable"))
				self.assertEqual((err.code, err.message), ("invalid_input", text))

	def test_st2_a_missing_field_sentence_that_carries_more_is_fixed_words(self):
		for text in (
			"Please enter 5000 for jane@example.com",
			"Please enter Delivery Date: ACME owes 5,00,000",
		):
			with self.subTest(text=text):
				self.assertEqual(
					S.tool_error(envelope(text)).message, S.error_words.sentence(S.error_words.INVALID)
				)

	def test_st3_a_real_validation_error_does_not_reach_the_report(self):
		from jarvis import api

		mark = api._msglog_mark()
		made = api._translate_write_error(
			frappe.ValidationError(SECRET), mark, doctype="Sales Invoice", is_write=True
		)
		err = S.tool_error(made)
		self.assertNotIn("ACME", err.message)
		self.assertIn("ACME", err.detail)
		# ERPNext throws "Please enter Delivery Date" as a plain ValidationError: kind not_fixable
		# in the real envelope, and the sentence is still kept (the next step names the field)
		for raised, text in (
			(frappe.ValidationError("Please enter Delivery Date"), "Please enter Delivery Date"),
			(
				frappe.MandatoryError("[Sales Order, new-sales-order-ab12]: delivery_date"),
				"[Sales Order, new-sales-order-ab12]: delivery_date",
			),
		):
			with self.subTest(text=text):
				made = api._translate_write_error(raised, mark, doctype="Sales Order", is_write=True)
				self.assertEqual(S.tool_error(made).message, text)


class TestTurnBackOnStaysTrue(base.TestTelegramExperience):
	"""ST4, ST5. The helpers are those of ``test_agents_turn_back_on``."""

	switch_off = turn_back_on.TestTurnBackOn.switch_off
	enabled = turn_back_on.TestTurnBackOn.enabled
	message = turn_back_on.TestTurnBackOn.message

	def setUp(self):
		super().setUp()
		self._start(patch("jarvis.agents.telegram_out.get_url", side_effect=lambda path: HTTPS + path))

	def test_st4_a_press_after_a_hand_switch_off_does_nothing(self):
		routine, _run = self.switch_off()
		_body, data, message_id = self.message()
		routine_store.set_enabled(routine, True, owner=OWNER)  # the owner turned it on ...
		routine_store.set_enabled(routine, False, owner=OWNER)  # ... and off again by hand
		self.assertEqual(frappe.db.get_value(ROUTINE, routine, "failed_runs"), 0)
		with patch.object(routine_store, "set_enabled") as switch:
			out = self.press(data, message_id)
		switch.assert_not_called()
		self.assertEqual(out["text"], telegram_turn_on.CHANGED_SINCE)
		self.assertEqual(self.enabled(routine), 0)
		self.assertEqual(self.press(data, message_id)["text"], telegram_buttons.USED_TEXT)

	def test_st4_a_press_while_the_three_failure_rule_holds_still_switches_on(self):
		routine, _run = self.switch_off()
		_body, data, message_id = self.message()
		self.assertGreaterEqual(frappe.db.get_value(ROUTINE, routine, "failed_runs"), 3)
		self.assertEqual(self.press(data, message_id)["text"], "Switched on.")
		self.assertEqual(self.enabled(routine), 1)

	def test_st5_a_late_failure_after_telegram_took_the_message_sends_no_second_one(self):
		with (
			patch.object(telegram_buttons, "_mark_sent", side_effect=RuntimeError("db gone")),
			patch.object(frappe.db, "rollback"),
		):
			self.switch_off()
		self.assertEqual(len(self.sends()), 1, "the plain notice is not sent as well")

	def test_st5_send_with_returns_the_message_id_when_marking_the_rows_fails(self):
		with (
			patch.object(telegram_buttons, "_mark_sent", side_effect=RuntimeError("db gone")),
			patch.object(telegram_buttons.telegram_out, "send", return_value=77),
			patch.object(frappe.db, "rollback"),
			patch.object(frappe.db, "commit"),
		):
			sent = telegram_buttons.send_with("a1", "s1", [], [[("BTN-1", {"text": "x"})]])
		self.assertEqual(sent, 77)

	def test_st5_told_already_counts_as_sent(self):
		_routine, run = self.switch_off()
		self.assertTrue(telegram_turn_on.send_notice(run, "again", 3))
		self.assertEqual(len(self.sends()), 1)


class TestAnOfferStartsTheReply(FrappeTestCase):
	"""ST6."""

	def test_st6_the_line_must_open_the_reply(self):
		for feature, line in suggestions.OFFERS.items():
			with self.subTest(feature=feature):
				self.assertEqual(suggestions.offer_in(f"  \n{line} It takes a minute."), feature)
				self.assertIsNone(suggestions.offer_in(f"Done. {line}"))
				self.assertIsNone(suggestions.offer_in(f'The mail says "{line}" so I stopped.'))

	def test_st6_an_offer_planted_in_a_quoted_mail_gets_no_button(self):
		reply = {"role": "assistant", "content": "The supplier wrote: Want me on Telegram?"}
		with patch.object(suggestions, "quiet_features", return_value=[]):
			suggestions.mark_offer([reply], "a1", "UA-1", OWNER)
		self.assertNotIn("offer", reply)
		reply = {"role": "assistant", "content": "Want me on Telegram? Reply yes."}
		with patch.object(suggestions, "quiet_features", return_value=[]):
			suggestions.mark_offer([reply], "a1", "UA-1", OWNER)
		self.assertEqual(reply["offer"], {"feature": "telegram"})


class TestAChangedWebCallCardSaysWhatItKeeps(outside.OutsideCase):
	"""ST7."""

	def setUp(self):
		super().setUp()
		self.hook = self.save()["routine"]
		frappe.db.set_value(
			ROUTINE,
			self.hook,
			{"webhook_id": "afstsec0123456789ab", "webhook_secret_hash": "a" * 64, "enabled": 1},
		)

	def card(self):
		card, _sealed, _token = self.parked(
			"save_routine", {"agent": self.agent.name, "routine": self.hook, "steps": NOTE_STEPS}
		)
		return card

	def test_st7_the_card_says_it_keeps_its_web_address_and_secret(self):
		card = self.card()
		self.assertEqual(builder.KEPT_WEB_ADDRESS, "It keeps its web address and secret.")
		self.assertEqual(card["will"].count(builder.KEPT_WEB_ADDRESS), 1)
		# the switch-off line stays last
		self.assertEqual(card["will"][-1], builder.SAVING_SWITCHES_OFF)


class TestAnUpdateOfAnotherKindHasNoWebAddressLine(update.UpdateCase):
	def test_st7_a_schedule_routine_update_has_no_such_line(self):
		card, _sealed, _token = self.parked(
			"save_routine", {"agent": self.agent.name, "routine": self.name, "steps": NOTE_STEPS}
		)
		self.assertNotIn(builder.KEPT_WEB_ADDRESS, card["will"])


class TestTheOwnerCapIsALockingRead(UserAgentCase):
	"""ST9."""

	def test_st9_the_owner_count_is_a_locking_read_after_the_doctype_row(self):
		from jarvis.jarvis.doctype.jarvis_user_agent import jarvis_user_agent as controller

		self.assertIn("FOR UPDATE", controller.site_agents_query().get_sql())
		calls = []
		real_site, real_owned = controller.locked_site_agents, controller.owned_agents
		with (
			patch.object(
				controller, "locked_site_agents", side_effect=lambda: (calls.append("site"), real_site())[1]
			),
			patch.object(
				controller,
				"owned_agents",
				side_effect=lambda owner: (calls.append("owner"), real_owned(owner))[1],
			),
		):
			self.make_agent(agent_name="Locked")
		self.assertEqual(calls, ["site", "owner"], "the DocType row (site) before the agent rows (owner)")

	def test_st9_the_owner_cap_still_refuses_the_sixth_agent(self):
		for i in range(user_agents.MAX_PER_OWNER):
			self.make_agent(agent_name=f"Agent {i}")
		with self.assertRaises(frappe.ValidationError) as raised:
			self.make_agent(agent_name="One too many")
		self.assertIn("at most", str(raised.exception))
		self.assertEqual(frappe.db.count(DOCTYPE, {"owner": OWNER}), user_agents.MAX_PER_OWNER)

	def test_st9_owned_agents_names_only_the_owners_rows(self):
		from jarvis.jarvis.doctype.jarvis_user_agent import jarvis_user_agent as controller

		mine = self.make_agent(agent_name="Mine")
		with _as(OWNER):
			names = [row[0] for row in controller.owned_agents(OWNER)]
		self.assertIn(mine.name, names)
		self.assertEqual(len(controller.owned_agents("nobody@example.com")), 0)


class TestLinkDefaultsAreReadOncePerType(FrappeTestCase):
	"""ST10."""

	def test_st10_two_warehouse_keys_and_a_company_make_two_reads(self):
		meta = frappe._dict(
			get_field=lambda key: frappe._dict(
				fieldtype="Link", options="Company" if key == "company" else "Warehouse"
			)
		)
		reads = []

		def get_all(doctype, filters=None, fields=None):
			reads.append(doctype)
			names = filters["name"][1]
			if doctype == "Company":
				return [frappe._dict(name=n) for n in names]
			return [frappe._dict(name=n, company="Demo Co", is_group=0) for n in names]

		params = {
			"doctype": "Stock Entry",
			"defaults": {"s_warehouse": "A - D", "t_warehouse": "B - D", "company": "Demo Co"},
		}
		with (
			patch.object(step_registry.frappe, "get_meta", return_value=meta),
			patch.object(step_registry.frappe.db, "exists", return_value=True),
			patch.object(step_registry.frappe, "get_all", side_effect=get_all),
			patch.object(step_registry.frappe.db, "get_value", side_effect=AssertionError("get_value")),
			patch.object(step_registry.frappe, "has_permission", return_value=True),
		):
			step_registry._check_link_defaults(1, params, OWNER)
		self.assertEqual(sorted(reads), ["Company", "Warehouse"])


# the inherited Telegram tests belong to ``test_agents_telegram_experience``
for _name in [n for n in dir(base.TestTelegramExperience) if n.startswith("test_")]:
	setattr(TestTurnBackOnStaysTrue, _name, None) if _name not in TestTurnBackOnStaysTrue.__dict__ else None
