"""The computer in a scheduled run: the switch, the 30 minute card, the open box, the stop."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

import frappe

from jarvis.agents import api_agents, api_computer, computer, computer_routine
from jarvis.chat import agent_persona, user_agents
from jarvis.chat.actions_api import dismiss_tool
from jarvis.tests._user_agent_helpers import DOCTYPE, OWNER, _as
from jarvis.tests.test_agents_card import TELEGRAM_KEY, data
from jarvis.tests.test_agents_computer import TestPayApproval, _SignInBase
from jarvis.tests.test_agents_self_knowledge import SiteOffers, framework_of, stand_in

CONV = "Jarvis Conversation"


class RoutineCase(_SignInBase):
	"""``TestPayApproval``'s open computer and pay helpers, but on a scheduled run's chat."""

	CHECKOUT = TestPayApproval.CHECKOUT
	pay = TestPayApproval.pay
	clicks = TestPayApproval.clicks
	park_pay = TestPayApproval.park_pay
	yes = TestPayApproval.yes
	run_sealed = TestPayApproval.run_sealed

	def setUp(self):
		super().setUp()
		self.pool.page = dict(self.CHECKOUT)
		frappe.db.set_value(DOCTYPE, self.agent_row.name, "computer_in_routines", 1)
		self.agent_row = frappe.get_doc(DOCTYPE, self.agent_row.name)
		# the live chat stays the one the parent made; the scheduled run's chat is a second one
		self.live_key, self.live_conv = self.key, self.conv
		self.use_routine_chat()

	def use_routine_chat(self):
		self.key = self.thread(self.agent_row, agent_initiated=True)
		self.conv = frappe.db.get_value(CONV, {"session_key": self.key}, "name")
		frappe.db.set_value(
			DOCTYPE,
			self.agent_row.name,
			{"last_run_conversation": self.conv, "last_run_status": computer_routine.STARTED},
			update_modified=False,
		)
		# the computer the live chat opened is the same box: one per (agent, person)

	def check(self):
		"""The one-minute check of this agent's waiting run (the cron only queues it)."""
		computer_routine.check_job(self.agent_row.name)

	def run_status(self):
		return frappe.db.get_value(
			DOCTYPE, self.agent_row.name, ["last_run_status", "last_run_message"], as_dict=True
		)

	def card_age(self, token, seconds):
		frappe.db.set_value(
			"Jarvis Pending Action",
			token,
			"creation",
			frappe.utils.now_datetime() - timedelta(seconds=seconds),
			update_modified=False,
		)


class TestRoutineSwitch(RoutineCase):
	def test_a_scheduled_run_with_the_switch_off_is_refused_in_plain_words(self):
		# Catches a scheduled run reaching the computer without the owner's say.
		frappe.db.set_value(DOCTYPE, self.agent_row.name, "computer_in_routines", 0)
		before = len(self.pool.calls)
		self.refused(self.call("computer_look", self.key), computer.ROUTINE_OFF)
		self.assertEqual(len(self.pool.calls), before)

	def test_a_scheduled_run_with_the_switch_on_uses_the_computer(self):
		# Catches the switch changing nothing.
		self.assertTrue(self.ok(self.call("computer_look", self.key)))

	def test_telegram_is_still_refused_with_the_switch_on(self):
		# Catches the switch opening the computer to a Telegram chat.
		key = TELEGRAM_KEY.format(self.agent_row.agent_id)
		self.assertEqual(user_agents.tool_refusal(key, OWNER, "computer_look"), user_agents.COMPUTER_WEB_ONLY)

	def test_a_macro_run_and_a_flagged_routine_step_are_still_refused(self):
		# Catches "routine" meaning any agent-initiated chat: an armed macro run must stay out.
		frappe.db.set_value(CONV, self.conv, "skip_confirmation", 1)
		self.refused(self.call("computer_look", self.key), computer.NOT_HERE)
		frappe.flags.in_agent_routine = True
		frappe.flags.agent_routine_agent = self.agent_row.name
		try:
			with _as(OWNER), self.assertRaises(computer.PermissionDeniedError):
				computer.open_computer()
		finally:
			self._clear_routine_flags()

	def test_a_person_the_agent_is_shared_with_gets_no_scheduled_run_computer(self):
		# Catches a shared person's agent-initiated chat inheriting the owner's switch.
		from jarvis.tests._user_agent_helpers import OTHER

		self.share(self.agent_row, OTHER)
		key = self.thread(self.agent_row, user=OTHER, agent_initiated=True)
		self.refused(self.call("computer_look", key), computer.NOT_HERE)

	def test_the_switch_is_saved_and_shown_with_the_other_computer_fields(self):
		# Catches the field missing from update_agent or get_agent.
		frappe.db.set_value(DOCTYPE, self.agent_row.name, "computer_in_routines", 0)
		with _as(OWNER):
			api_agents.update_agent(self.agent_row.name, computer_in_routines=1)
			shown = data(api_agents.get_agent(self.agent_row.name))
		self.assertEqual(frappe.db.get_value(DOCTYPE, self.agent_row.name, "computer_in_routines"), 1)
		self.assertTrue(shown["computer_in_routines"])


class TestRoutineCardLife(RoutineCase):
	def test_the_routine_card_lives_30_minutes_and_a_live_chat_card_5(self):
		# Catches one TTL for both: a person at the screen has 5 minutes, a scheduled run 30.
		_token, sealed, _p = self.park_pay()

		def at(seconds):
			return SimpleNamespace(
				time=lambda: sealed["parked_at"] + seconds, monotonic=__import__("time").monotonic
			)

		with patch.object(computer, "time", at(1799)):
			self.assertTrue(self.run_sealed(sealed).get("clicked"))
		self.assertEqual(len(self.clicks()), 1)

	def test_a_routine_card_answered_after_30_minutes_clicks_nothing(self):
		_token, sealed, _p = self.park_pay()
		late = SimpleNamespace(
			time=lambda: sealed["parked_at"] + computer.PAY_CARD_TTL_ROUTINE_S + 5,
			monotonic=__import__("time").monotonic,
		)
		with patch.object(computer, "time", late):
			self.assertEqual(self.run_sealed(sealed)["message"], computer.PAY_CARD_OLD)
		self.assertEqual(self.clicks(), [])

	def test_a_live_chat_card_older_than_5_minutes_clicks_nothing_even_with_the_switch_on(self):
		self.key, self.conv = self.live_key, self.live_conv
		_token, sealed, _p = self.park_pay()
		late = SimpleNamespace(
			time=lambda: sealed["parked_at"] + computer.PAY_CARD_TTL_S + 5,
			monotonic=__import__("time").monotonic,
		)
		with patch.object(computer, "time", late):
			self.assertEqual(self.run_sealed(sealed)["message"], computer.PAY_CARD_OLD)
		self.assertEqual(self.clicks(), [])

	def test_pay_in_the_window_clicks_once_and_the_run_goes_on(self):
		# Catches a routine answer that clicks twice, never, or leaves the run showing "waiting".
		token = self.park_pay()[0]
		self.assertEqual(self.run_status().last_run_status, computer_routine.WAITING)
		with patch("jarvis.chat.actions_api.enqueue_continuation") as cont:
			self.assertTrue(self.yes(token)["continued"])
		self.assertEqual([c.args[0] for c in cont.call_args_list], [self.conv])
		self.assertEqual(len(self.clicks()), 1)
		self.assertEqual(self.run_status().last_run_status, computer_routine.STARTED)
		with self.assertRaises(frappe.PermissionError):
			self.yes(token)
		self.assertEqual(len(self.clicks()), 1)


class TestRoutineWaiting(RoutineCase):
	def test_the_run_shows_waiting_and_the_owner_gets_a_bell_with_the_chat_link(self):
		# Catches a parked card nobody hears about.
		frappe.db.delete("Notification Log", {"for_user": OWNER})
		self.park_pay()
		self.assertEqual(self.run_status().last_run_status, "Waiting for your approval")
		bell = frappe.get_all(
			"Notification Log", filters={"for_user": OWNER}, fields=["subject", "link"], limit=5
		)
		self.assertEqual(
			[(b.subject, b.link) for b in bell],
			[("Approve payment on example.com", f"/jarvis/c/{self.conv}")],
		)

	def test_telegram_gets_a_pointer_with_no_approve_button_and_no_card(self):
		# Catches an approval being possible from Telegram.
		sent = {}

		def send(agent, chat, lines, keyboard=None):
			sent.update(
				agent=agent, chat=chat, text=" ".join(line.plain for line in lines), keyboard=keyboard
			)

		cards_before = frappe.db.count("Jarvis Channel Card")
		with (
			patch("jarvis.agents.telegram_out.chat_of", return_value=("acct", "42")),
			patch("jarvis.agents.telegram_out.send", side_effect=send),
			patch(
				"jarvis.agents.telegram_out.url_button",
				return_value={"text": "Open Jarvis", "url": "https://x/jarvis/c/1"},
			),
		):
			computer_routine.tell_telegram(self.agent_row.name, OWNER, "example.com", "pay", self.conv)
		self.assertIn("Open Jarvis to approve this payment", sent["text"])
		self.assertIn(f"/jarvis/c/{self.conv}", sent["text"])
		buttons = [b for row in sent["keyboard"] for b in row]
		self.assertTrue(buttons and all("callback_data" not in b for b in buttons))
		self.assertNotIn("Approve", " ".join(b["text"] for b in buttons))
		self.assertEqual(frappe.db.count("Jarvis Channel Card"), cards_before)

	def test_parking_queues_the_telegram_pointer_after_the_commit(self):
		with patch("frappe.enqueue") as enq:
			self.park_pay()
		queued = [c for c in enq.call_args_list if c.args and c.args[0].endswith("tell_telegram")]
		self.assertEqual(len(queued), 1)
		self.assertTrue(queued[0].kwargs["enqueue_after_commit"])

	def test_a_live_chat_card_changes_no_run_and_rings_no_bell(self):
		# Catches the notice firing for a chat with the person present.
		self.key, self.conv = self.live_key, self.live_conv
		frappe.db.delete("Notification Log", {"for_user": OWNER})
		self.park_pay()
		self.assertEqual(self.run_status().last_run_status, computer_routine.STARTED)
		self.assertFalse(frappe.db.exists("Notification Log", {"for_user": OWNER}))


class TestRoutineBoxStaysOpen(RoutineCase):
	def test_a_quiet_box_with_a_waiting_card_gets_a_page_read_so_the_pool_keeps_it(self):
		# Catches the pool's 10 minute idle close ending a box while its card waits.
		self.park_pay()
		before = len([c for c in self.pool.calls if c[1].endswith("/browser")])
		self.pool.idle_s = 10
		self.check()
		self.assertEqual(len([c for c in self.pool.calls if c[1].endswith("/browser")]), before)
		self.pool.idle_s = computer_routine.KEEP_AFTER_IDLE_S + 1
		self.check()
		reads = [
			c
			for c in self.pool.calls
			if c[1].endswith("/browser") and (c[2] or {}).get("action") == "snapshot"
		]
		self.assertGreater(len(reads), 0)
		self.assertEqual(self.clicks(), [])
		self.assertEqual(self.run_status().last_run_status, computer_routine.WAITING)

	def test_a_box_the_pool_lost_stops_the_run_at_once_and_the_card_is_cancelled(self):
		# Catches a run left "waiting" for 30 minutes on a box that is gone (Pay would click nothing).
		token = self.park_pay()[0]
		self.pool.leases.clear()
		self.check()
		self.assertEqual(self.live_rows(self.agent_row), [])
		self.assertEqual(frappe.db.get_value("Jarvis Pending Action", token, "status"), "Cancelled")
		self.assertEqual(
			tuple(self.run_status().values()), ("Stopped", "Stopped at checkout, nothing was paid.")
		)


class TestRoutineStops(RoutineCase):
	def test_an_unanswered_card_closes_the_box_records_stopped_and_clicks_nothing(self):
		# Catches a card that waits forever or a late Pay after the stop.
		token, sealed, _p = self.park_pay()
		self.card_age(token, computer.PAY_CARD_TTL_ROUTINE_S + 60)
		self.check()
		self.assertEqual(self.clicks(), [])
		self.assertEqual(self.live_rows(self.agent_row), [])
		self.assertTrue(self.deletes())
		self.assertEqual(
			tuple(self.run_status().values()), ("Stopped", "Stopped at checkout, nothing was paid.")
		)
		self.assertEqual(frappe.db.get_value("Jarvis Pending Action", token, "status"), "Cancelled")
		with self.assertRaises(frappe.PermissionError):
			self.yes(token)
		self.assertEqual(self.clicks(), [])

	def test_a_card_inside_its_30_minutes_is_left_alone(self):
		token = self.park_pay()[0]
		self.card_age(token, 29 * 60)
		self.check()
		self.assertEqual(frappe.db.get_value("Jarvis Pending Action", token, "status"), "Pending")
		self.assertEqual(len(self.live_rows(self.agent_row)), 1)

	def test_not_now_stops_the_run_on_the_second_check_not_the_first(self):
		# Catches a declined card leaving the box open until the pool's own limit.
		token = self.park_pay()[0]
		with _as(OWNER):
			dismiss_tool(token, self.conv)
		self.check()
		self.assertEqual(len(self.live_rows(self.agent_row)), 1)
		self.check()
		self.assertEqual(self.live_rows(self.agent_row), [])
		self.assertEqual(self.run_status().last_run_status, "Stopped")
		self.assertEqual(self.clicks(), [])

	def test_an_answered_card_is_not_stopped(self):
		token = self.park_pay()[0]
		self.yes(token)
		self.check()
		self.check()
		self.assertEqual(len(self.live_rows(self.agent_row)), 1)
		self.assertEqual(self.run_status().last_run_status, computer_routine.STARTED)


class TestRoutineDone(RoutineCase):
	def test_a_finished_turn_ends_the_run_as_done_but_not_while_a_card_waits(self):
		# Catches a run that stays "Started" after the agent's last turn, or a Done that hides a
		# card still waiting for the person's press.
		token = self.park_pay()[0]
		computer_routine.turn_finished(self.conv)
		self.assertEqual(self.run_status().last_run_status, computer_routine.WAITING)
		with patch("jarvis.chat.actions_api.enqueue_continuation"):
			self.yes(token)
		self.assertEqual(self.run_status().last_run_status, computer_routine.STARTED)
		computer_routine.turn_finished(self.conv)
		self.assertEqual(self.run_status().last_run_status, computer_routine.DONE)

	def test_a_turn_of_another_chat_does_not_end_the_run(self):
		# Catches the live chat's turn ending a scheduled run it is not part of.
		computer_routine.turn_finished(self.live_conv)
		self.assertEqual(self.run_status().last_run_status, computer_routine.STARTED)


class TestRoutinePersona(RoutineCase):
	def test_the_routine_line_shows_only_with_the_switch_on_and_fits_the_budgets(self):
		# Catches the line costing every computer agent's persona, or breaking its ceiling.
		with SiteOffers(computer_on=True):
			off = framework_of(stand_in(computer=1))
			on = framework_of(stand_in(computer=1, computer_in_routines=1))
		self.assertNotIn(agent_persona.ROUTINE_NOTE, off)
		self.assertIn(agent_persona.ROUTINE_NOTE, on)
		self.assertLessEqual(len(on), agent_persona.FRAMEWORK_CEILING)
		print("persona sizes: computer off-routine", len(off), "with routine line", len(on))


class TestRoutineOpensAndSignsIn(RoutineCase):
	def test_a_scheduled_run_opens_the_computer_itself_for_its_owner(self):
		# Catches the open path (not only look and act) refusing or asking a card nobody can answer.
		self.ok(self.call("computer_close", self.live_key))
		frappe.db.set_value(DOCTYPE, self.agent_row.name, "computer_ask_first", 0)
		opened = self.call("computer_open", self.key, confirm=False)
		self.assertTrue(
			opened["ok"] and not opened.get("data", {}).get("status") == "pending_confirmation", opened
		)
		self.assertEqual(len(self.live_rows(self.agent_row)), 1)

	def test_a_sign_in_card_in_a_scheduled_run_waits_30_minutes_and_tells_the_owner(self):
		# Catches the sign-in card keeping its 15 minutes, or a bell that says payment.
		self.save_login(ask=True)
		frappe.db.delete("Notification Log", {"for_user": OWNER})
		token, sealed, _p = self.park()
		self.assertEqual(
			self.run_status().last_run_message, "Waiting for you to approve the sign-in on example.com."
		)
		subjects = frappe.get_all("Notification Log", filters={"for_user": OWNER}, pluck="subject")
		self.assertEqual(subjects, ["Approve the sign-in on example.com"])
		inside = SimpleNamespace(
			time=lambda: sealed["parked_at"] + 1000, monotonic=__import__("time").monotonic
		)
		with patch.object(computer, "time", inside), _as(OWNER):
			self.assertTrue(data(api_computer.confirm_site_login(token, conversation=self.conv))["continued"])
		self.assertEqual(len(self.pool.logins), 1)

	def test_a_sign_in_card_answered_after_30_minutes_types_nothing(self):
		self.save_login(ask=True)
		token, sealed, _p = self.park()
		late = SimpleNamespace(
			time=lambda: sealed["parked_at"] + computer.LOGIN_CARD_TTL_ROUTINE_S + 5,
			monotonic=__import__("time").monotonic,
		)
		with patch.object(computer, "time", late), _as(OWNER):
			api_computer.confirm_site_login(token, conversation=self.conv)
		self.assertEqual(self.pool.logins, [])

	def test_an_unanswered_sign_in_card_stops_the_run_with_the_sign_in_sentence(self):
		self.save_login(ask=True)
		token = self.park()[0]
		self.card_age(token, computer.LOGIN_CARD_TTL_ROUTINE_S + 60)
		self.check()
		self.assertEqual(self.run_status().last_run_message, computer_routine.STOPPED_LOGIN)
		self.assertEqual(self.pool.logins, [])
