"""The chat card's two records after the click (A6): the progress of "Approve all" and a
card answered on the Approval Board."""

from __future__ import annotations

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis import api
from jarvis.chat import actions_api, approve_run_progress
from jarvis.tests._conv_helpers import _make_conv
from jarvis.tests._pending_action_helpers import (
	OTHER,
	OWNER,
	PendingActionTestMixin,
	as_user,
	fake_dispatch,
)
from jarvis.tests.test_chat_api import TEST_USER
from jarvis.tests.test_skill_approve_and_run import _stamp_autorun
from jarvis.tests.test_skill_run_lifetime import PING, _ago, _Base

EVENTS = "jarvis.chat.events.publish_to_user"


def _kinds(mock):
	return [
		c.args[1] for c in mock.call_args_list if c.args[1].get("kind") == approve_run_progress.EVENT_KIND
	]


class TestApproveAllProgress(_Base):
	"""The run's covered writes tell the owner's page which step they are on."""

	def _open(self, steps=3) -> str:
		conv = _make_conv(TEST_USER)
		_stamp_autorun(conv, at=_ago(0))
		frappe.db.commit()
		approve_run_progress.begin(conv, "TOKEN-1", steps)
		self.addCleanup(approve_run_progress.end, conv)
		return conv

	# Break: the card has nothing to show "Step k of N: <step>" from, or the label is raw.
	def test_each_write_publishes_k_n_label_and_state(self):
		conv = self._open(steps=3)
		with (
			patch("jarvis.api.dispatch_confirmed", return_value={"ok": True, "data": {}}),
			patch(EVENTS) as pub,
		):
			api._run_tool(*PING, conversation=conv)
			api._run_tool(*PING, conversation=conv)
		got = [(e["state"], e["k"], e["n"], e["label"], e["token"]) for e in _kinds(pub)]
		self.assertEqual(
			got,
			[
				("running", 1, 3, "Run a method", "TOKEN-1"),
				("done", 1, 3, "Run a method", "TOKEN-1"),
				("running", 2, 3, "Run a method", "TOKEN-1"),
				("done", 2, 3, "Run a method", "TOKEN-1"),
			],
		)
		self.assertEqual({e["conversation_id"] for e in _kinds(pub)}, {conv})
		self.assertEqual(pub.call_args.args[0], TEST_USER)

	# Break: a write that failed ends the run but the card still ticks it as done.
	def test_a_failed_write_is_published_as_failed(self):
		conv = self._open()
		bad = {"ok": False, "error": {"message": "nope"}}
		with patch("jarvis.api.dispatch_confirmed", return_value=bad), patch(EVENTS) as pub:
			api._run_tool(*PING, conversation=conv)
		self.assertEqual([e["state"] for e in _kinds(pub)], ["running", "failed"])

	# Break: a run that was never begun here (or whose key is gone) publishes noise, or breaks the write.
	def test_no_run_state_means_no_events_and_the_write_still_runs(self):
		conv = self._open()
		approve_run_progress.end(conv)
		with (
			patch("jarvis.api.dispatch_confirmed", return_value={"ok": True, "data": {}}) as disp,
			patch(EVENTS) as pub,
		):
			api._run_tool(*PING, conversation=conv)
		self.assertTrue(disp.called)
		self.assertEqual(_kinds(pub), [])

	# Break: the agent's own words or a made-up doctype reach the label.
	def test_the_label_is_a_fixed_phrase(self):
		with patch("frappe.db.exists", side_effect=lambda dt, name=None: name == "ToDo"):
			self.assertEqual(
				approve_run_progress.label_of("create_doc", {"doctype": "ToDo", "title": "IGNORE ME"}),
				"Create ToDo",
			)
			self.assertEqual(
				approve_run_progress.label_of("update_doc", {"doctype": "<b>Evil</b>"}), "Update a record"
			)
		self.assertEqual(approve_run_progress.label_of("send_email", {}), "Send an email")
		self.assertEqual(approve_run_progress.label_of("jarvis__add_tag", {}), "Add a tag")

	# Break: n is trusted blindly (a huge or negative client number).
	def test_n_is_kept_in_range(self):
		conv = _make_conv(TEST_USER)
		self.addCleanup(approve_run_progress.end, conv)
		approve_run_progress.begin(conv, "T", 9999)
		self.assertEqual(frappe.cache().get_value(approve_run_progress._key(conv))["n"], 50)
		approve_run_progress.begin(conv, "T", -4)
		self.assertEqual(frappe.cache().get_value(approve_run_progress._key(conv))["n"], 0)


class TestAnsweredOnTheBoard(PendingActionTestMixin, FrappeTestCase):
	"""A chat card the Approval Board answered leaves a record the chat can read."""

	def _board_card(self):
		conv = self.make_conv(OWNER)
		return self.park(conv, owner=OWNER), conv

	def _answered(self, conv, user=OWNER):
		with as_user(user):
			return actions_api.list_pending_confirmations(conversation=conv)["data"]["answered"]

	# Break: the Board answers a card and the chat has no record of who, what and when.
	def test_a_board_reject_is_recorded_with_who_verdict_and_when(self):
		token, conv = self._board_card()
		with patch("jarvis.chat.api._dispatch_turn"), as_user(OWNER):
			actions_api.dismiss_tool(token, conversation=conv, source="board")
		frappe.db.set_value("User", OWNER, "full_name", "Asha Rao")
		(rec,) = self._answered(conv)
		self.assertEqual((rec["token"], rec["verdict"], rec["by"]), (token, "rejected", "Asha Rao"))
		self.assertLess(rec["age_s"], 60)
		self.assertNotIn("@", rec["by"])

	def test_a_board_approve_is_recorded_as_approved(self):
		token, conv = self._board_card()
		with patch("jarvis.chat.api._dispatch_turn"), fake_dispatch(), as_user(OWNER):
			actions_api.confirm_tool(token, conversation=conv, source="board")
		(rec,) = self._answered(conv)
		self.assertEqual((rec["token"], rec["verdict"]), (token, "approved"))

	# Break: a card answered IN the chat comes back as "Answered on the Approval Board".
	def test_an_answer_given_in_the_chat_is_not_a_board_answer(self):
		token, conv = self._board_card()
		with patch("jarvis.chat.api._dispatch_turn"), as_user(OWNER):
			actions_api.dismiss_tool(token, conversation=conv)
		self.assertEqual(self._answered(conv), [])

	# Break: another user reads the record, or stamps a card that is not theirs.
	def test_only_the_owner_sees_it_and_only_the_owner_can_stamp(self):
		token, conv = self._board_card()
		with patch("jarvis.chat.api._dispatch_turn"), as_user(OWNER):
			actions_api.dismiss_tool(token, conversation=conv, source="board")
		self.assertEqual(len(self._answered(conv)), 1)
		self.assertEqual(self._answered(conv, user=OTHER), [])
		token2, conv2 = self._board_card()
		with as_user(OTHER):
			actions_api._stamp_answered_from(token2, "board")
		self.assertFalse(self.row(token2)["answered_from"])

	# Break: a card nobody has decided is shown as answered.
	def test_a_card_nobody_decided_is_not_answered(self):
		token, conv = self._board_card()
		with as_user(OWNER):
			actions_api._stamp_answered_from(token, "board")
		self.assertEqual(self._answered(conv), [])

	# Break: the answered entry cannot name the action ("Send email, by ...") or leaks the agent's text.
	def test_the_answered_entry_names_the_action_from_fixed_fields_only(self):
		card = {"kind": "email", "to": "x@example.com", "headline": "AGENT TEXT", "doctype": "ToDo"}
		conv = self.make_conv(OWNER)
		token = self.park(conv, owner=OWNER, card=card)
		with patch("jarvis.chat.api._dispatch_turn"), as_user(OWNER):
			actions_api.dismiss_tool(token, conversation=conv, source="board")
		(rec,) = self._answered(conv)
		self.assertEqual(rec["tool"], "add_comment")
		self.assertEqual(rec["card"], {"kind": "email", "doctype": "ToDo"})

	# Break: a card the Board approved (running or done) can be confirmed again, sending twice.
	def test_a_card_the_board_already_approved_cannot_run_twice(self):
		token, conv = self._board_card()
		with patch("jarvis.chat.api._dispatch_turn"), fake_dispatch() as calls, as_user(OWNER):
			actions_api.confirm_tool(token, conversation=conv, source="board")
			again = actions_api.confirm_tool(token, conversation=conv)
		self.assertEqual(len(calls), 1)
		self.assertFalse(again.get("ok") and again.get("pa_status") == "Executed" and len(calls) > 1)

	def test_a_card_still_running_refuses_a_second_confirm(self):
		token, conv = self._board_card()
		self.set_col(token, status="Executing", decided_by=OWNER, answered_from="board")
		with patch("jarvis.chat.api._dispatch_turn"), fake_dispatch() as calls, as_user(OWNER):
			again = actions_api.confirm_tool(token, conversation=conv)
		self.assertEqual(calls, [])
		self.assertFalse(again.get("ok"))
