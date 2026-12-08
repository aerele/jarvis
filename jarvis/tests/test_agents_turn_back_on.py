"""BASE-4: the Telegram message with [Open] and [Turn back on] when a routine switches itself off.

Reuses the fixtures of ``test_agents_telegram_experience`` (a fake Bot API, a linked chat, the
runner's mocks). No model, no real Telegram. The code under test commits, so its rows are wiped
at the end. Contract rows TO1 and up (``docs/agents-framework-contract.md``).
"""

from __future__ import annotations

from unittest.mock import patch

import frappe

from jarvis.agents import routine_store, runner, telegram_buttons, telegram_turn_on, trigger_apps
from jarvis.chat import user_agents
from jarvis.tests import test_agents_telegram_experience as base
from jarvis.tests._user_agent_helpers import DOCTYPE, OTHER, OWNER

ROUTINE = base.ROUTINE
BUTTON = base.BUTTON
OTHER_SENDER = base.OTHER_SENDER
HTTPS = "https://erp.example.com"


class TestTurnBackOn(base.TestTelegramExperience):
	def setUp(self):
		super().setUp()
		self._start(patch("jarvis.agents.telegram_out.get_url", side_effect=lambda path: HTTPS + path))

	# helpers

	def switch_off(self, error="The step could not read Item Price.", routine=None):
		"""A routine whose next failed run is its third: ``(routine, run)`` after it switched off."""
		routine = routine or self.routine(self.list_step(), title="Stock report")
		routine_store.set_enabled(routine, True, owner=OWNER)
		frappe.db.set_value(ROUTINE, routine, "failed_runs", runner.MAX_FAILED_RUNS - 1)
		run = runner.start(routine, trigger="manual", run_user=OWNER)
		runner._finish(run, "failed", error)
		return routine, run

	def enabled(self, routine) -> int:
		return frappe.db.get_value(ROUTINE, routine, "enabled")

	def message(self):
		"""The one message the switch-off sent: ``(body, callback data of Turn back on, id)``."""
		(body,) = self.sends()
		return body, self.buttons(body).get("Turn back on"), self.next_id

	# TO1, TO2: the message

	def test_to1_one_message_with_the_words_open_and_turn_back_on(self):
		routine, _run = self.switch_off()
		self.assertEqual(self.enabled(routine), 0)
		body, data, _id = self.message()  # ONE message: the plain channel notice is not also sent
		self.assertEqual(body["chat_id"], base.SENDER)
		self.assertEqual(
			body["text"],
			"Stock report switched itself off after 3 failed runs. "
			"Last error: The step could not read Item Price.",
		)
		labels = self.buttons(body)
		self.assertEqual(list(labels), ["Open", "Turn back on"])
		self.assertTrue(labels["Open"].startswith(f"{HTTPS}/jarvis/agents?agent="))
		self.assertRegex(data, r"^jv:n:[A-Za-z0-9_-]{22}$")
		self.assertLessEqual(len(data.encode()), 64)
		# the bell is still there
		notes = frappe.get_all(
			"Notification Log",
			filters={"for_user": OWNER, "document_type": ROUTINE, "document_name": routine},
		)
		self.assertEqual(len(notes), 1)

	def test_to2_the_error_is_one_plain_line_of_at_most_140_characters(self):
		text = telegram_turn_on.words("Stock report", 3, "<b>Bad</b>\nline " + "x" * 300)
		self.assertTrue(text.startswith("Stock report switched itself off after 3 failed runs. Last error: "))
		last = text.split("Last error: ", 1)[1]
		self.assertNotIn("\n", last)
		self.assertNotIn("<b>", last)
		self.assertEqual(len(last), telegram_turn_on.MAX_ERROR)
		self.assertTrue(last.endswith("..."), last)
		self.assertEqual(
			telegram_turn_on.words("R", 3, None),
			"R switched itself off after 3 failed runs. Last error: not known.",
		)
		# an error that ends in a full stop does not get two
		self.assertTrue(telegram_turn_on.words("R", 3, "It broke.").endswith("Last error: It broke."))

	def test_to3_without_a_public_https_site_the_open_line_is_text(self):
		with patch("jarvis.agents.telegram_out.get_url", side_effect=lambda p: "http://site.local" + p):
			self.switch_off()
		body, data, _id = self.message()
		self.assertEqual(list(self.buttons(body)), ["Turn back on"])
		self.assertIn("Open it in Jarvis: /jarvis/agents?agent=", body["text"])

	# TO4, TO5: nobody to tell, and a failed send never fails the run

	def test_to4_no_link_or_telegram_off_sends_nothing_and_the_run_still_ends(self):
		frappe.db.delete(base.LINK)
		routine, run = self.switch_off()
		self.assertEqual(self.sends(), [])
		self.assertEqual(frappe.db.get_value(base.RUN, run, "status"), "failed")
		self.assertEqual(self.enabled(routine), 0)
		# Telegram off for the agent
		frappe.db.set_value(DOCTYPE, self.agent.name, "telegram_enabled", 0)
		self.link(OWNER, base.SENDER)
		self.switch_off(routine=self.routine(self.list_step(), title="Second"))
		self.assertEqual(self.sends(), [])

	def test_to5_a_failed_send_never_fails_the_run(self):
		# the send's own rollback is checked, not run: the test's rows are not committed
		with (
			patch.object(telegram_turn_on, "_send", side_effect=RuntimeError("bot down")),
			patch.object(frappe.db, "rollback") as rollback,
		):
			routine, run = self.switch_off()
		rollback.assert_called()
		self.assertEqual(frappe.db.get_value(base.RUN, run, "status"), "failed")
		self.assertEqual(self.enabled(routine), 0)
		self.assertEqual(
			frappe.db.get_value(telegram_buttons.DOCTYPE, {"routine": routine}, "name"), None, "no button row"
		)

	def test_to6_at_most_one_message_per_switch_off(self):
		routine, run = self.switch_off()
		self.assertEqual(len(self.sends()), 1)
		# told already: True, so the caller sends no plain notice as a second message (SEC F5)
		self.assertTrue(telegram_turn_on.send_notice(run, "again", 3))
		self.assertEqual(len(self.sends()), 1)
		# a routine that is on again and switches off again (another run) gets a new message
		frappe.db.set_value(ROUTINE, routine, {"failed_runs": 2, "enabled": 1})
		run2 = runner.start(routine, trigger="manual", run_user=OWNER)
		runner._finish(run2, "failed", "second time")
		self.assertEqual(len(self.sends()), 2)

	def test_to7_a_run_that_does_not_switch_it_off_sends_no_such_message(self):
		routine = self.routine(self.list_step(), title="Stock report")
		routine_store.set_enabled(routine, True, owner=OWNER)
		run = runner.start(routine, trigger="manual", run_user=OWNER)
		runner._finish(run, "failed", "first failure")
		self.assertEqual(self.enabled(routine), 1)
		self.assertEqual([b for b in self.sends() if "Turn back on" in self.buttons(b)], [])

	# TO8 to TO13: the press

	def test_to8_the_press_switches_it_on_and_the_button_is_used_up(self):
		routine, _run = self.switch_off()
		_body, data, message_id = self.message()
		out = self.press(data, message_id)
		self.assertEqual(out, {"ok": True, "action": "reply", "text": "Switched on."})
		self.assertEqual(self.enabled(routine), 1)
		# the count starts again (the routine's own save rule)
		self.assertEqual(frappe.db.get_value(ROUTINE, routine, "failed_runs"), 0)
		self.assertEqual(self.press(data, message_id)["text"], telegram_buttons.USED_TEXT)

	def test_to9_the_switch_on_is_the_routines_own_save_as_its_owner(self):
		routine, _run = self.switch_off()
		_body, data, message_id = self.message()
		with patch.object(routine_store, "set_enabled", wraps=routine_store.set_enabled) as spy:
			self.press(data, message_id)
		spy.assert_called_once_with(routine, True, owner=OWNER)

	def test_to10_a_save_check_that_refuses_gives_the_button_back(self):
		routine, _run = self.switch_off()
		_body, data, message_id = self.message()
		refusal = frappe.ValidationError("A step needs a tool this agent lacks.")
		with patch.object(routine_store, "set_enabled", side_effect=refusal):
			out = self.press(data, message_id)
		self.assertFalse(out["ok"])
		self.assertEqual(out["text"], "A step needs a tool this agent lacks.")
		self.assertEqual(self.enabled(routine), 0)
		row = frappe.db.get_value(telegram_buttons.DOCTYPE, {"routine": routine}, "status")
		self.assertEqual(row, telegram_buttons.LIVE)
		# fixed: the same button works
		self.assertEqual(self.press(data, message_id)["text"], "Switched on.")

	def test_to11_while_all_agents_are_paused_nothing_is_switched_on(self):
		routine, _run = self.switch_off()
		_body, data, message_id = self.message()
		with patch.object(user_agents, "is_paused", return_value=True):
			out = self.press(data, message_id)
		self.assertEqual(out["text"], user_agents.PAUSED_SENTENCE)
		self.assertEqual(self.enabled(routine), 0)
		self.assertEqual(self.press(data, message_id)["text"], "Switched on.")

	def test_to12_an_agent_that_is_off_refuses_and_the_routine_stays_off(self):
		routine, _run = self.switch_off()
		_body, data, message_id = self.message()
		frappe.db.set_value(DOCTYPE, self.agent.name, "enabled", 0)
		out = self.press(data, message_id)
		self.assertEqual(out["text"], telegram_buttons.CANNOT)
		self.assertEqual(self.enabled(routine), 0)

	def test_to13_only_the_owner_in_their_own_chat_on_that_message(self):
		routine, _run = self.switch_off()
		_body, data, message_id = self.message()
		self.link(OTHER, OTHER_SENDER)
		# another linked person, their own chat, the owner's button
		self.assertEqual(self.press(data, message_id, sender=OTHER_SENDER)["text"], telegram_buttons.NEUTRAL)
		# the owner's chat, another message
		self.assertEqual(self.press(data, message_id + 1)["text"], telegram_buttons.NEUTRAL)
		# a key signed for another chat, a token of the wrong shape, a letter that is not its own
		other_key = base.channels.session_key_for(self.account, OTHER_SENDER)
		self.assertEqual(self.press(data, message_id, signed=other_key)["text"], telegram_buttons.NEUTRAL)
		self.assertEqual(self.press("jv:n:short", message_id)["text"], telegram_buttons.NEUTRAL)
		token = data.split(":", 2)[2]
		self.assertEqual(self.press(f"jv:g:{token}", message_id)["text"], telegram_buttons.NEUTRAL)
		self.assertEqual(self.enabled(routine), 0)

	def test_to14_a_routine_that_is_not_the_presser_s_own_is_refused(self):
		routine, _run = self.switch_off()
		_body, data, message_id = self.message()
		# the button names a routine that is gone (or is another person's): not theirs
		frappe.db.set_value(telegram_buttons.DOCTYPE, {"routine": routine}, "routine", "nope")
		self.assertEqual(self.press(data, message_id)["text"], telegram_buttons.NOT_YOURS)
		self.assertEqual(self.enabled(routine), 0)

	def test_to15_an_app_event_whose_switch_on_read_refuses_says_so_and_keeps_the_button(self):
		routine, _run = self.switch_off()
		_body, data, message_id = self.message()
		watch = {"ok": False, "code": "no_access", "count": 0, "text": "The app refused the read."}
		with patch.object(trigger_apps, "take_watch", return_value=watch):
			out = self.press(data, message_id)
		self.assertFalse(out["ok"])
		self.assertEqual(out["text"], trigger_apps.OFF_NOTE.format("The app refused the read."))
		row = frappe.db.get_value(telegram_buttons.DOCTYPE, {"routine": routine}, "status")
		self.assertEqual(row, telegram_buttons.LIVE)

	def test_to16_a_routine_that_is_on_already_says_so_and_uses_the_button_up(self):
		routine, _run = self.switch_off()
		_body, data, message_id = self.message()
		routine_store.set_enabled(routine, True, owner=OWNER)
		self.assertEqual(self.press(data, message_id)["text"], telegram_turn_on.ALREADY_ON)
		self.assertEqual(self.press(data, message_id)["text"], telegram_buttons.USED_TEXT)

	# TO17: the callback letter

	def test_to17_it_rides_the_letter_n_like_the_draft_buttons(self):
		self.assertEqual(telegram_buttons.LETTERS["turn_on"], "n")
		self.assertTrue(telegram_buttons._letter_ok("turn_on", "n"))
		for letter in ("g", "m"):
			self.assertFalse(telegram_buttons._letter_ok("turn_on", letter))
		self.assertFalse(telegram_buttons._letter_ok("run_again", "n"))
		self.assertEqual(telegram_buttons.LABELS["turn_on"], "Turn back on")
		options = frappe.get_meta(telegram_buttons.DOCTYPE).get_field("verb").options.split("\n")
		self.assertIn("turn_on", options)


for _name in [n for n in dir(base.TestTelegramExperience) if n.startswith("test_")]:
	setattr(TestTurnBackOn, _name, None) if _name not in TestTurnBackOn.__dict__ else None
