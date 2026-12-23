"""A routine offer when the owner keeps asking an agent the same kind of thing (routine_offer)."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import frappe
from frappe.utils import get_datetime

from jarvis.agents import api_routine_suggest, routine_offer
from jarvis.tests._user_agent_helpers import DOCTYPE, OTHER, OWNER, UserAgentCase, _as

CONV = "Jarvis Conversation"
MSG = "Jarvis Chat Message"
T0 = get_datetime("2026-12-01 09:00:00")
SECRET = "Please list the invoices of ACME-SECRET-7781"


class _MemoryStore:
	"""Stands in for ``Jarvis Ask Count`` on a site that has not migrated it yet; it keeps the
	same row shape and goes through the same window rule."""

	def __init__(self):
		self.rows = {}

	def bump(self, agent, user, kind, now):
		key = routine_offer.ask_key(agent, user, kind)
		row = self.rows.setdefault(
			key,
			{
				"name": key,
				"agent": agent,
				"user": user,
				"ask_doctype": kind[0],
				"ask_action": kind[1],
				**routine_offer._no_dates(),
				"offer_state": "",
				"offered_at": None,
			},
		)
		dates = routine_offer.window(routine_offer._dates(row), now)
		row.update({**routine_offer._no_dates(), **{f"asked_{i}": d for i, d in enumerate(dates, 1)}})
		return dict(row)

	def offered_since(self, agent, user, since):
		return any(
			r["agent"] == agent and r["user"] == user and r["offered_at"] and r["offered_at"] > since
			for r in self.rows.values()
		)

	def open_offer(self, agent, user):
		rows = [
			r
			for r in self.rows.values()
			if r["agent"] == agent and r["user"] == user and r["offer_state"] == "offered"
		]
		return dict(max(rows, key=lambda r: r["offered_at"])) if rows else None

	def mark(self, name, values):
		self.rows[name].update(values)


class OfferCase(UserAgentCase):
	def setUp(self):
		super().setUp()
		self.on = self._start(patch.object(routine_offer, "enabled", return_value=True))
		if not frappe.db.table_exists(routine_offer.DOCTYPE):
			self.store = self._start(patch.object(routine_offer, "store", _MemoryStore()))
		else:
			self.store = routine_offer.store
		self.agent = self.make_agent(OWNER)
		# Live, and its first-routine card already answered (that card holds the offer back).
		live = {"enabled": 1, "is_draft": 0, "routine_suggestion_state": "dismissed"}
		frappe.db.set_value(DOCTYPE, self.agent.name, live)
		self.conv = self.thread(OWNER, self.agent)
		self.seq = 0
		self.clock = T0

	def thread(self, owner, agent, **values) -> str:
		conv = frappe.get_doc({"doctype": CONV, "title": "Agent chat", "status": "Active"})
		conv.insert(ignore_permissions=True)
		fields = {
			"owner": owner,
			"user_agent": agent.agent_id,
			"session_key": f"agent:{agent.agent_id}:{conv.name}",
		}
		frappe.db.set_value(CONV, conv.name, {**fields, **values}, update_modified=False)
		return conv.name

	def msg(self, conv, role, **values) -> str:
		self.seq += 1
		doc = frappe.get_doc({"doctype": MSG, "conversation": conv, "seq": self.seq, "role": role, **values})
		doc.flags.jarvis_server_write = True
		doc.insert(ignore_permissions=True)
		frappe.db.set_value(MSG, doc.name, "creation", self.clock, update_modified=False)
		return doc.name

	def turn(self, days=0.0, *, conv=None, user=OWNER, doctype="ToDo", tool="get_list", origin="human"):
		"""One finished turn: the ask, one tool row and the answer. Returns the offered row or None."""
		conv = conv or self.conv
		self.clock = T0 + timedelta(days=days)
		self.msg(conv, "user", content=SECRET, origin=origin)
		args = {"doctype": doctype, "filters": {"name": "ACME-SECRET-7781"}}
		self.msg(conv, "tool", tool_name=tool, tool_args=json.dumps(args), tool_status="completed")
		reply = self.msg(conv, "assistant", content="Here they are.")
		with patch.object(routine_offer, "now_datetime", return_value=self.clock):
			return routine_offer._note_turn(conv, user, reply)

	def rows(self) -> list[dict]:
		if isinstance(self.store, _MemoryStore):
			return list(self.store.rows.values())
		return frappe.get_all(routine_offer.DOCTYPE, filters={"agent": self.agent.name}, fields=["*"])


class TestCount(OfferCase):
	def test_switch_off_counts_and_offers_nothing(self):
		"""With the Jarvis Settings switch off, three asks must leave no count and no offer."""
		self.on.return_value = False
		with patch("frappe.enqueue") as enq:
			routine_offer.enqueue(self.conv, OWNER, "any-reply")
		enq.assert_not_called()
		self.assertEqual([self.turn(d) for d in (0, 1, 2)], [None, None, None])
		self.assertEqual(self.rows(), [])

	def test_three_asks_in_two_weeks_offer_once(self):
		"""The third ask of one kind inside 14 days makes the offer; the first two do not."""
		self.assertIsNone(self.turn(0))
		self.assertIsNone(self.turn(3))
		self.assertTrue(self.turn(6))
		row = self.rows()[0]
		self.assertEqual(
			(row["ask_doctype"], row["ask_action"], row["offer_state"]), ("ToDo", "read_list", "offered")
		)

	def test_three_asks_spread_over_more_than_two_weeks_do_not_offer(self):
		"""Asks at day 0, 10 and 20: the first has left the window, so only 2 count."""
		self.assertEqual([self.turn(d) for d in (0, 10, 20)], [None, None, None])
		self.assertEqual(sum(1 for i in (1, 2, 3) if self.rows()[0][f"asked_{i}"]), 2)

	def test_one_offer_a_week_and_not_now_is_final(self):
		"""A second kind due within 7 days is not offered; after Not now its kind never comes back."""
		self.assertTrue([self.turn(d) for d in (0, 1, 2)][-1])
		with _as(OWNER):
			api_routine_suggest.decline_repeat_offer(self.agent.name)
		self.assertEqual([self.turn(d, doctype="User") for d in (3, 4, 5)], [None, None, None])
		# The declined kind, asked 3 more times well after the week: still nothing.
		self.assertEqual([self.turn(d) for d in (20, 21, 22)], [None, None, None])
		# Another kind after the week is offered.
		self.assertTrue([self.turn(d, doctype="User") for d in (20, 21, 22)][-1])

	def test_turns_that_are_not_the_owner_in_the_agent_chat_are_not_counted(self):
		"""A shared person, a draft agent, a Telegram session, a routine run and a run's seed message
		must not count."""
		shared = self.thread(OTHER, self.agent)
		telegram = self.thread(
			OWNER, self.agent, session_key=f"agent:{self.agent.agent_id}:telegram:direct:42"
		)
		run = self.thread(OWNER, self.agent, agent_initiated=1)
		cases = {
			"shared person": {"conv": shared, "user": OTHER},
			"telegram": {"conv": telegram},
			"routine run": {"conv": run},
			"seed message": {"origin": "macro"},
		}
		for label, kw in cases.items():
			with self.subTest(label):
				self.assertEqual([self.turn(d, **kw) for d in (0, 1, 2)], [None, None, None])
				self.assertEqual(self.rows(), [])
		frappe.db.set_value(DOCTYPE, self.agent.name, "is_draft", 1)
		self.assertEqual([self.turn(d) for d in (0, 1, 2)], [None, None, None])
		self.assertEqual(self.rows(), [])

	def test_store_keeps_no_words_and_no_record_names(self):
		"""The count row holds the agent, person, kind, dates and offer state, never what was asked."""
		self.turn(0)
		row = self.rows()[0]
		self.assertNotIn("ACME-SECRET-7781", json.dumps(row, default=str))
		path = Path(
			frappe.get_app_path("jarvis", "jarvis", "doctype", "jarvis_ask_count", "jarvis_ask_count.json")
		)
		fields = {f["fieldname"] for f in json.loads(path.read_text())["fields"]}
		allowed = {"ask_key", "agent", "user", "ask_doctype", "ask_action", "offer_state", "offered_at"}
		self.assertEqual(fields, allowed | {"asked_1", "asked_2", "asked_3"})

	def test_a_counter_failure_never_fails_the_turn(self):
		"""A broken store or queue is logged and swallowed by both after-turn entry points."""
		self.msg(self.conv, "user", content="Open tasks?", origin="human")
		self.msg(
			self.conv, "tool", tool_name="get_list", tool_args='{"doctype": "ToDo"}', tool_status="completed"
		)
		reply = self.msg(self.conv, "assistant", content="Here.")
		for entry, broken in (
			(lambda: routine_offer.note_turn(self.conv, OWNER, reply), patch.object(self.store, "bump")),
			(lambda: routine_offer.enqueue(self.conv, OWNER, reply), patch("frappe.enqueue")),
		):
			with self.subTest(entry=entry), broken as fail, patch.object(frappe, "log_error") as log:
				fail.side_effect = RuntimeError("down")
				entry()
				fail.assert_called_once()
				log.assert_called_once()


class TestKind(OfferCase):
	def test_a_write_names_the_turn_and_bad_args_do_not(self):
		"""A parked create beats the list read in the same turn; a made-up record type counts nothing."""
		rows = [
			{"tool_name": "get_list", "tool_args": '{"doctype": "User"}', "tool_status": "completed"},
			# A parked card has no args yet: its record type comes from the card.
			{
				"tool_name": "jarvis__create_doc",
				"pending_card": '{"doctype": "todo"}',
				"tool_status": "pending",
			},
			{"tool_name": "get_doc", "tool_args": '{"doctype": "Not A Type"}', "tool_status": "completed"},
			{"tool_name": "update_doc", "tool_args": '{"doctype": "User"}', "tool_status": "error"},
		]
		self.assertEqual(routine_offer.kind_of(rows), ("ToDo", "create"))
		self.assertIsNone(routine_offer.kind_of(rows[2:]))


class TestApi(OfferCase):
	def test_owner_reads_the_offer_and_set_it_up_says_ask_first(self):
		"""The open offer shows to its owner only, until they send again; Set it up names the kind
		and keeps the ask-first rule."""
		for d in (0, 1, 2):
			self.turn(d)
		with _as(OTHER), self.assertRaises(frappe.PermissionError):
			api_routine_suggest.get_repeat_offer(self.agent.name)
		with _as(OWNER):
			self.assertTrue(api_routine_suggest.get_repeat_offer(self.agent.name)["data"]["offer"])
			message = api_routine_suggest.start_repeat_offer(self.agent.name)["data"]["message"]
			self.assertFalse(api_routine_suggest.get_repeat_offer(self.agent.name)["data"]["offer"])
		self.assertIn("list ToDo records", message)
		self.assertIn("ask me first before any change", message)
		self.assertNotIn("ACME", message)
