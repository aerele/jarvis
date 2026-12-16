"""``jarvis__get_conversation_history``: the model reads back its OWN chat's earlier messages.

The conversation comes from the caller's session key (never an argument); the message the
model is answering right now, and anything queued after it, is never returned.

Nothing here commits: every row lives in the test transaction and rolls back.
"""

import json

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis import api as jarvis_api
from jarvis.chat import connector_focus
from jarvis.exceptions import InvalidArgumentError
from jarvis.tools._agent_run_ctx import clear_session_key, set_session_key
from jarvis.tools.get_conversation_history import LIMIT_MAX, NOTICE, get_conversation_history

CONV = "Jarvis Conversation"
MSG = "Jarvis Chat Message"
TURN = "Jarvis Chat Turn"
OWNER = "jarvis-history-tool@example.com"
OTHER = "jarvis-history-tool-other@example.com"


def _ensure_user(user: str) -> None:
	if frappe.db.exists("User", user):
		return
	doc = frappe.get_doc(
		{
			"doctype": "User",
			"email": user,
			"first_name": "Jarvis",
			"last_name": "History",
			"enabled": 1,
			"send_welcome_email": 0,
			"user_type": "System User",
		}
	)
	doc.insert(ignore_permissions=True)
	doc.add_roles("System Manager")


class TestGetConversationHistory(FrappeTestCase):
	def setUp(self):
		_ensure_user(OWNER)
		_ensure_user(OTHER)
		self._orig_user = frappe.session.user
		frappe.set_user(OWNER)
		# FrappeTestCase rolls back per class, not per test: each test needs its own key.
		self.key = f"agent:main:dashboard:history-tool-{frappe.generate_hash(length=10)}"
		self.conv = (
			frappe.get_doc({"doctype": CONV, "title": "History tool", "session_key": self.key})
			.insert(ignore_permissions=True)
			.name
		)
		self.seq = 0
		set_session_key(self.key)

	def tearDown(self):
		clear_session_key()
		frappe.set_user(self._orig_user)

	def _msg(self, role, **kw) -> str:
		self.seq += 1
		row = {"doctype": MSG, "conversation": self.conv, "seq": self.seq, "role": role, **kw}
		doc = frappe.get_doc(row)
		doc.flags.jarvis_server_write = True
		return doc.insert(ignore_permissions=True).name

	def _turn(self, state, seed) -> None:
		doc = frappe.get_doc(
			{
				"doctype": TURN,
				"run_id": frappe.generate_hash(length=12),
				"conversation": self.conv,
				"state": state,
				"seed_message": seed,
			}
		)
		doc.flags.ignore_mandatory = True
		doc.insert(ignore_permissions=True)

	def _history(self):
		self._msg("user", content="Make Sales Order SO-0042 for 40 units")
		self._msg("assistant", content="Created SO-0042 for 40 units")

	def _texts(self, out):
		return [r["text"] for r in out["rows"]]

	# -- scope ----------------------------------------------------------------

	def test_returns_the_callers_own_chat(self):
		self._history()
		out = get_conversation_history()
		self.assertEqual(
			self._texts(out), ["Make Sales Order SO-0042 for 40 units", "Created SO-0042 for 40 units"]
		)
		self.assertEqual(list(out), ["notice", "has_more", "next_before_seq", "total_messages", "rows"])
		self.assertEqual(out["notice"], NOTICE)
		self.assertEqual(out["total_messages"], 2)

	def test_refuses_without_a_session_key(self):
		clear_session_key()
		with self.assertRaises(InvalidArgumentError):
			get_conversation_history()

	def test_refuses_a_key_no_chat_owns(self):
		set_session_key("agent:main:dashboard:nobody-owns-this")
		with self.assertRaises(InvalidArgumentError):
			get_conversation_history()

	def test_refuses_another_users_session(self):
		self._history()
		frappe.set_user(OTHER)
		with self.assertRaises(InvalidArgumentError):
			get_conversation_history()

	# -- the message being answered is never returned ---------------------------

	def test_pump_turn_in_flight_hides_its_own_message_and_queued_ones(self):
		self._history()
		current = self._msg("user", content="what quantity was it?")
		self._turn("streaming", current)
		queued = self._msg("user", content="and the customer?")
		self._turn("queued", queued)
		texts = self._texts(get_conversation_history())
		self.assertNotIn("what quantity was it?", texts)
		self.assertNotIn("and the customer?", texts)
		self.assertEqual(len(texts), 2)

	def test_recovering_pump_turn_also_hides_its_message(self):
		self._history()
		current = self._msg("user", content="current question")
		self._turn("recovering", current)
		# its reply row exists, parked by the restart: only the turn keeps the question out
		self._msg("assistant", content="partial", recovering=1)
		self.assertNotIn("current question", self._texts(get_conversation_history()))

	def test_legacy_turn_hides_the_user_row_before_the_streaming_reply(self):
		self._history()
		self._msg("user", content="current legacy question")
		self._msg("assistant", content="", streaming=1)
		self.assertNotIn("current legacy question", self._texts(get_conversation_history()))
		self.assertEqual(len(self._texts(get_conversation_history())), 2)

	def test_a_finalizing_previous_turn_is_history(self):
		question = self._msg("user", content="previous question")
		self._msg("assistant", content="previous answer")
		self._turn("finalizing", question)
		current = self._msg("user", content="current question")
		self._turn("streaming", current)
		self.assertEqual(self._texts(get_conversation_history()), ["previous question", "previous answer"])

	def test_total_leaves_out_error_only_replies(self):
		self._history()
		self._msg("user", content="again")
		self._msg("assistant", content="", error="provider failed")
		self._msg("assistant", content="answered")
		self.assertEqual(get_conversation_history()["total_messages"], 4)

	def test_refuses_an_agent_run_session(self):
		from unittest import mock

		self._history()
		with mock.patch("jarvis.tools._delegate_capability.resolve", return_value={"run": "R-1"}):
			with self.assertRaises(InvalidArgumentError):
				get_conversation_history()

	def test_no_running_turn_reads_up_to_the_newest_reply(self):
		self._history()
		self._msg("user", content="unanswered question")
		self.assertNotIn("unanswered question", self._texts(get_conversation_history()))

	# -- arguments ----------------------------------------------------------------

	def test_limit_is_clamped(self):
		for i in range(60):
			self._msg("user", content=f"q{i}")
		self._msg("assistant", content="last")
		self.assertEqual(len(get_conversation_history(limit=500)["rows"]), LIMIT_MAX)
		self.assertEqual(len(get_conversation_history(limit=0)["rows"]), 2)  # 1, widened to its turn
		self.assertEqual(len(get_conversation_history(limit="junk")["rows"]), 20)

	def test_paging_back_and_total_on_first_page_only(self):
		for i in range(30):
			self._msg("user", content=f"q{i}")
			self._msg("assistant", content=f"a{i}")
		first = get_conversation_history(limit=10)
		self.assertTrue(first["has_more"])
		self.assertEqual(first["total_messages"], 60)
		second = get_conversation_history(before_seq=first["next_before_seq"], limit=10)
		self.assertNotIn("total_messages", second)
		self.assertLess(second["rows"][-1]["seq"], first["rows"][0]["seq"])

	def test_before_seq_above_the_bound_cannot_reach_the_current_message(self):
		self._history()
		current = self._msg("user", content="current")
		self._turn("dispatching", current)
		self.assertNotIn("current", self._texts(get_conversation_history(before_seq=10_000)))

	# -- wiring -------------------------------------------------------------------

	def test_registered_and_in_the_contract(self):
		from jarvis.tools import _tool_contract, registry

		self.assertIn("get_conversation_history", registry._TOOL_NAMES)
		self.assertIn("get_conversation_history", _tool_contract.load_contract()["tools"])

	def test_shared_chats_refuse_it_with_its_own_message(self):
		self.assertEqual(
			jarvis_api._SHARED_CHAT_REFUSALS["get_conversation_history"],
			"Chat history is not available in shared chats.",
		)
		self.assertEqual(
			jarvis_api._SHARED_CHAT_REFUSALS["recall"], "Private memory is unavailable in shared chats."
		)

	def test_connector_focus_permits_it(self):
		self.assertTrue(connector_focus._permitted("get_conversation_history", {}, "github"))
		self.assertFalse(connector_focus._permitted("get_list", {}, "github"))

	def test_stored_receipt_carries_no_history_text(self):
		self._history()
		result = {"ok": True, "data": get_conversation_history()}
		args, stored = jarvis_api._history_receipt_payload(
			"jarvis__get_conversation_history", {"limit": 20}, result
		)
		blob = json.dumps(stored)
		self.assertNotIn("SO-0042", blob)
		self.assertLess(len(blob), 500)
		self.assertEqual(stored["data"]["row_count"], 2)
		self.assertEqual(args, {"limit": 20})

	def test_other_tools_receipts_pass_through(self):
		result = {"ok": True, "data": {"rows": [1]}}
		self.assertIs(jarvis_api._history_receipt_payload("jarvis__get_list", {}, result)[1], result)

	def test_standard_tier_allows_it(self):
		from jarvis.chat import role_profiles

		self.assertIn("jarvis__get_conversation_history", role_profiles._STANDARD_TOOLS_ALLOW)


class TestHistoryReceiptPersisted(FrappeTestCase):
	"""The real persistence path stores only counts. It commits, so tearDown deletes its rows."""

	def setUp(self):
		self.key = f"agent:main:dashboard:history-receipt-{frappe.generate_hash(length=10)}"
		self.conv = (
			frappe.get_doc({"doctype": CONV, "title": "History receipt", "session_key": self.key})
			.insert(ignore_permissions=True)
			.name
		)

	def tearDown(self):
		frappe.db.delete(MSG, {"conversation": self.conv})
		frappe.db.delete(CONV, self.conv)
		frappe.db.commit()

	def test_stored_row_and_realtime_event_hold_counts_not_text(self):
		from unittest import mock

		page = {
			"rows": [
				{"seq": 3, "role": "user", "at": "", "text": "secret SO-0042 detail"},
				{"seq": 4, "role": "assistant", "at": "", "text": "more SO-0042"},
			],
			"has_more": True,
			"next_before_seq": 3,
			"notice": NOTICE,
		}
		with mock.patch.object(jarvis_api, "publish_realtime_tool_result") as publish:
			jarvis_api._persist_and_publish_tool_call(
				session_key=self.key,
				tool="jarvis__get_conversation_history",
				args={"limit": 20},
				result={"ok": True, "data": page},
			)
		self.assertNotIn("SO-0042", repr(publish.call_args))
		stored = frappe.get_all(MSG, filters={"conversation": self.conv, "role": "tool"}, pluck="tool_result")
		self.assertEqual(len(stored), 1)
		self.assertNotIn("SO-0042", stored[0])
		self.assertEqual(
			json.loads(stored[0])["data"], {"first_seq": 3, "last_seq": 4, "row_count": 2, "has_more": True}
		)
