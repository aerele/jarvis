"""What goes back to the person on WhatsApp when a turn ends."""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis.chat.approvals_api import decide_whatsapp_draft
from jarvis.exceptions import AdminUnreachableError, AdminValidationError
from jarvis.tests._pending_action_helpers import OTHER, OWNER, as_user
from jarvis.tests.whatsapp._assistant_helpers import MESSAGE_DT, NUMBER, SETTINGS_DT, AssistantCase, admin
from jarvis.whatsapp import recheck
from jarvis.whatsapp.assistant import answer, card, chat, privacy, turn_end


class TestAnswer(AssistantCase):
	def setUp(self):
		super().setUp()
		self.conv = self.assistant_chat()

	def _end(self, content, **over):
		self.say(self.conv, content, role="assistant", **over)
		turn_end.on_turn_end(self.conv)

	def _disconnect(self):
		frappe.db.set_single_value(SETTINGS_DT, "connected", 0)
		frappe.db.commit()

	def _rows(self):
		return frappe.get_all(
			MESSAGE_DT, filters={"to_number": NUMBER}, fields=["name", "status", "sent_by", "error_code"]
		)

	def test_it_goes_once_to_the_number_that_asked(self):
		self._end("You have **269** items in stock.")
		turn_end.on_turn_end(self.conv)
		self.assertEqual(self.sent_texts(), ["You have *269* items in stock."])
		(row,) = self._rows()
		self.assertEqual((row.status, row.sent_by), ("Sent", OWNER))

	def test_the_text_is_not_kept_on_the_message_row(self):
		"""Accounts users may read that row, but not the chat."""
		self._end("Salary of Ravi is 1000.")
		self.sent_texts()
		(row,) = self._rows()
		self.assertNotIn("Salary", frappe.as_json(frappe.get_doc(MESSAGE_DT, row.name).as_dict()))

	def test_a_reply_typed_in_the_app_stays_in_the_app(self):
		self.say(self.conv, "and chairs?")
		self._end("12 chairs.")
		self.assertEqual((self.sent_texts(), self.bell()), ([], []))

	def test_the_turn_after_an_approval_goes_where_the_request_came_from(self):
		self.say(self.conv, "receipt", origin="continuation", hidden=1)
		self._end("The ToDo was created.")
		self.assertEqual(self.sent_texts(), ["The ToDo was created."])
		self.say(self.conv, "and one more")
		self.say(self.conv, "receipt", origin="continuation", hidden=1)
		self._end("Created too.")
		self.assertEqual(self.sent_texts(), [])

	def test_a_message_that_waits_in_the_queue_is_not_the_one_answered(self):
		later = self.say(self.conv, "Priya, and chairs?", origin="whatsapp")
		turn = frappe.get_doc(
			{
				"doctype": "Jarvis Chat Turn",
				"run_id": frappe.generate_hash(length=12),
				"conversation": self.conv,
				"seed_message": later,
				"relay_target_id": "test",
				"state": "queued",
			}
		)
		turn.insert(ignore_permissions=True)
		self.addCleanup(frappe.db.delete, "Jarvis Chat Turn", {"name": turn.name})
		self._end("269 tables.")
		frappe.db.set_value("Jarvis Chat Turn", turn.name, "state", "finalizing")
		self._end("12 chairs.")
		self.assertEqual(self.sent_texts(), ["269 tables.", "12 chairs."])

	def _request(self) -> str:
		"""The message the chat began with."""
		return frappe.db.get_value(chat.MSG, {"conversation": self.conv, "seq": 1}, "name")

	def test_the_next_turn_may_have_started_when_this_one_ends(self):
		"""The newest reply row of the chat is then the next turn's, empty or half written."""
		reply = self.say(self.conv, "269 tables.", role="assistant")
		later = self.say(self.conv, "Priya, and chairs?", origin="whatsapp")
		writing = self.say(self.conv, "12 ch", role="assistant", streaming=1)
		ended = self.turn(self.conv, self._request(), reply)
		self.turn(self.conv, later, writing, state="streaming")
		turn_end.on_turn_end(self.conv, ended)
		self.assertEqual(self.sent_texts(), ["269 tables."])

	def test_a_request_that_waited_is_not_answered_with_the_card_before_it(self):
		later = self.say(self.conv, "Priya, how many tables?", origin="whatsapp")
		card_name = self.propose(self.conv)  # the first turn's card, made after the second request
		first = self.turn(self.conv, self._request(), self.say(self.conv, "On the board.", role="assistant"))
		turn_end.on_turn_end(self.conv, first)
		self.assertEqual(len(self.sent_texts()), 1)  # the card, to the first request
		for decided in (False, True):
			with self.subTest(decided=decided):
				if decided:
					with as_user(OWNER):
						decide_whatsapp_draft(card_name, "reject")
					self.later.reset_mock()
				again = self.say(self.conv, "Priya, and chairs?", origin="whatsapp") if decided else later
				second = self.turn(self.conv, again, self.say(self.conv, "269 tables.", role="assistant"))
				turn_end.on_turn_end(self.conv, second)
				self.assertEqual(self.sent_texts(), ["269 tables."])

	def test_an_answer_that_was_cut_off_is_not_sent_as_the_answer(self):
		cut = self.say(self.conv, "The total is 4", role="assistant", streaming=1)
		turn_end.on_turn_end(self.conv, self.turn(self.conv, self._request(), cut))
		self.assertEqual(self.sent_texts(), [answer.FAILED_TEXT])

	def test_a_number_in_the_answer_is_hidden_on_the_way_out(self):
		self._end("Call Ravi on 98765 01234, a/c 001122334455")
		hidden = privacy.HIDDEN
		self.assertEqual(self.sent_texts(), [f"Call Ravi on {hidden}, a/c {hidden}"])

	def test_hidden_numbers_never_push_an_answer_over_the_limit(self):
		self._end("\n".join(f"Barcode {8901234500000 + n}" for n in range(400)))
		(text,) = self.sent_texts()
		self.assertLessEqual(len(text), card.MAX_REPLY)
		self.assertNotRegex(text, r"\d{6}")

	def test_an_answer_whose_job_has_not_run_is_not_asked_about(self):
		"""Asking admin closes the key there, and the answer could then never go out."""
		self._end("269 tables.")
		(row,) = self._rows()
		old = frappe.utils.add_to_date(None, minutes=-5)
		frappe.db.set_value(MESSAGE_DT, row.name, {"creation": old, "modified": old}, update_modified=False)
		frappe.db.set_single_value(SETTINGS_DT, "connected", 1)
		frappe.db.commit()
		self.addCleanup(self._disconnect)  # else the bench's own recheck job acts on later tests' rows
		with admin() as call:
			recheck.settle_queued()
		self.assertEqual([c.args[0] for c in call.call_args_list], [])
		self.assertEqual(self.sent_texts(), ["269 tables."])

	def test_a_job_that_runs_after_the_row_was_closed_sends_nothing(self):
		self._end("269 tables.")
		(row,) = self._rows()
		frappe.db.set_value(MESSAGE_DT, row.name, "status", "Failed")
		frappe.db.commit()
		self.assertEqual(self.sent_texts(), [])

	def test_a_waiting_change_is_told_in_our_words(self):
		"""The model may say that it is done."""
		out = self.tool(self.conv, "create_doc", {"doctype": "ToDo", "values": {"description": "Call"}})
		self.assertTrue(out["ok"], out)
		self._end("Done, I created it.")
		(text,) = self.sent_texts()
		self.assertIn("waiting for your approval in Jarvis", text)
		self.assertNotIn("Done", text)
		self.assertTrue(self.bell()[0].startswith("Approval needed"))

	def test_a_sales_draft_is_told_and_rings_once(self):
		self.propose(self.conv)
		self._end("It is on the board.")
		(text,) = self.sent_texts()
		self.assertIn("Sales Invoice: draft for your approval", text)
		self.assertEqual(len([b for b in self.bell() if b.startswith("Approval needed")]), 1)

	def test_nothing_goes_out_when_the_person_may_no_longer_ask(self):
		cases = {
			"turned off": lambda: self.sender(enabled=0),
			"not verified": lambda: self.sender(verified=0),
			"given to someone else": lambda: self.sender(OTHER),
			"assistant off": lambda: frappe.db.set_single_value(SETTINGS_DT, "assistant_enabled", 0),
		}
		for case, change in cases.items():
			for when in ("before the turn ended", "before the job ran"):
				with self.subTest(case=case, when=when):
					self.sender()
					frappe.db.set_single_value(SETTINGS_DT, "assistant_enabled", 1)
					self.conv = self.assistant_chat()
					if when == "before the turn ended":
						change()
						self._end("269")
					else:
						self._end("269")
						change()
					self.assertEqual(self.sent_texts(), [])
					self.assertTrue(self.bell())
					frappe.db.delete("Notification Log", {"for_user": OWNER})

	def test_a_refused_answer_is_told_in_the_chat(self):
		self._end("269")
		error = AdminValidationError("too late")
		error.code = "OutsideWindow"
		with admin(error=error):
			answer.deliver(*self.later.call_args.args)
		self.assertEqual(self._rows()[0].status, "Failed")
		note = frappe.get_last_doc(chat.MSG, {"conversation": self.conv, "role": "assistant"})
		self.assertIn("not sent on WhatsApp", note.content)
		self.assertIn("24 hours", note.content)
		turn_end.on_turn_end(self.conv)  # the note is not a new answer
		self.assertEqual(len(self._rows()), 1)

	def test_a_lost_reply_is_never_sent_again(self):
		self._end("269")
		with admin(error=AdminUnreachableError("no answer")):
			answer.deliver(*self.later.call_args.args)
		turn_end.on_turn_end(self.conv)
		self.assertEqual((self.later.call_count, self._rows()[0].status), (1, "Queued"))

	def test_another_user_in_the_session_changes_nothing(self):
		with as_user(OTHER), patch.object(answer, "_later") as later:
			self.say(self.conv, "269", role="assistant")
			turn_end.on_turn_end(self.conv)
		self.assertEqual(later.call_count, 1)
		self.assertEqual(self._rows()[0].sent_by, OWNER)


class TestForPhone(FrappeTestCase):
	def test_it_reads_well_on_a_phone(self):
		for given, wanted in (
			("## Stock\n\n**Mouse**: 5", "*Stock*\n\n*Mouse*: 5"),
			("* one\n* two", "- one\n- two"),
			("See [the item](https://x.example/a)", "See the item"),
			("| Item | Qty |\n|---|---:|\n| Mouse | 5 |", "Item | Qty\nMouse | 5"),
			("Here\n```jarvis-chart\n{}\n```", "Here"),
			("Cut\n```jarvis-chart\n{", "Cut"),
			("a\u202eb\u200b", "ab"),
			("2 * 3 * 4 and snake_case_name", "2 * 3 * 4 and snake_case_name"),
		):
			with self.subTest(given):
				self.assertEqual(answer.for_phone(given), wanted)

	def test_a_long_answer_fits_and_says_so(self):
		text = answer.for_phone("word " * 3000)
		self.assertLessEqual(len(text), card.MAX_REPLY)
		self.assertTrue(text.endswith("in your Jarvis chat."))

	def test_odd_text_does_not_stall(self):
		import time

		started = time.monotonic()
		for odd in ("**a" * 9000, "[" * 20000, "|" * 20000, "#" * 20000, "-|" * 10000, "![" * 9000):
			answer.for_phone(odd)
		self.assertLess(time.monotonic() - started, 5)
