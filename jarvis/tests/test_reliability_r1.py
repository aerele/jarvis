"""R1: a chat send lost the user's message when its gate bookkeeping wrote to Jarvis
Settings inside the send's transaction (that write turns the conflict replay off).
"""

from __future__ import annotations

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis import announcement
from jarvis.chat import api as chat_api
from jarvis.chat import txn
from jarvis.chat.api import CONV, create_conversation, send_message
from jarvis.tests._transport_helpers import provision_legacy_site
from jarvis.tests.race_harness import open_read_view, other_connection, snapshot_isolation_on
from jarvis.tests.test_chat_api import _ChatTestCase

_PAYLOAD = {
	"active": True,
	"id": "ANN-FX1",
	"title": "Maintenance",
	"message": "We update on Sunday.",
	"severity": "Warning",
	"link_url": "",
	"link_label": "",
	"interval_days": 2,
}


def _snapshot_announcement() -> dict:
	s = frappe.get_single("Jarvis Settings")
	return {f: s.get(f) for f in announcement._FIELDS}


def _restore_announcement(snap: dict) -> None:
	s = frappe.get_single("Jarvis Settings")
	for f, v in snap.items():
		s.db_set(f, v)
	frappe.db.commit()


class TestAnnouncementPersistIsIdempotent(FrappeTestCase):
	"""R1a: the second persist of the same payload must not write."""

	def setUp(self):
		self._snap = _snapshot_announcement()

	def tearDown(self):
		_restore_announcement(self._snap)

	def _second_call_writes(self, payload: dict) -> bool:
		announcement.persist(payload)
		with patch.object(frappe.db, "set_single_value") as write:
			announcement.persist(payload)
		return write.called

	def test_payload_without_expiry_is_not_rewritten(self):
		self.assertFalse(self._second_call_writes(_PAYLOAD))

	def test_empty_payload_is_not_rewritten(self):
		self.assertFalse(self._second_call_writes({}))

	def test_payload_with_expiry_is_not_rewritten(self):
		self.assertFalse(self._second_call_writes({**_PAYLOAD, "expires_on": "2099-01-01 00:00:00"}))

	def test_a_changed_payload_still_writes(self):
		announcement.persist(_PAYLOAD)
		with patch.object(frappe.db, "set_single_value") as write:
			announcement.persist({**_PAYLOAD, "title": "Another"})
		self.assertTrue(write.called)

	def test_minimum_datetime_equals_empty(self):
		import datetime

		self.assertEqual(announcement._norm("announcement_expires_on", datetime.datetime(1, 1, 1)), "")
		self.assertEqual(announcement._norm("announcement_expires_on", "0001-01-01 00:00:00"), "")
		self.assertEqual(announcement._norm("announcement_expires_on", None), "")


class TestSendGateBookkeepingKeepsReplay(_ChatTestCase):
	"""R1b: the gate runs inside the send's transaction. Its Jarvis Settings writes
	(a changed announcement here) must not turn the conversation write's conflict
	replay off, or a lost race drops the user's message."""

	def setUp(self):
		super().setUp()
		provision_legacy_site(self)
		self._snap = _snapshot_announcement()

	def tearDown(self):
		_restore_announcement(self._snap)
		super().tearDown()

	def test_a_send_with_a_not_ready_gate_verdict_still_replays_a_conflict(self):
		conv = create_conversation()
		frappe.db.commit()
		not_ready = {
			"chat_readiness": "Provisioning",
			"chat_readiness_reason": "",
			"announcement": {**_PAYLOAD, "id": "ANN-FX1-" + frappe.generate_hash(length=6)},
		}
		with snapshot_isolation_on():
			open_read_view()
			with other_connection() as other:
				other.sql(f"UPDATE `tab{CONV}` SET title=%s, modified=NOW(6) WHERE name=%s", ("Raced", conv))
				other.commit()
			with (
				patch("jarvis.account.admin_client.get_connection", return_value=not_ready),
				patch.object(chat_api, "_ensure_session_key", return_value="agent:fake"),
				patch("frappe.enqueue"),
			):
				result = send_message(conv, "hello again", thinking_override="low")
		self.assertTrue(result.get("ok"), result)
		self.assertEqual(frappe.db.get_value(CONV, conv, "thinking_override"), "low")
		self.assertEqual(frappe.db.count("Jarvis Chat Message", {"conversation": conv, "role": "user"}), 1)

	def test_the_gate_of_a_send_leaves_the_replay_on(self):
		conv = create_conversation()
		frappe.db.commit()
		not_ready = {
			"chat_readiness": "Provisioning",
			"chat_readiness_reason": "",
			"announcement": {**_PAYLOAD, "id": "ANN-FX1-" + frappe.generate_hash(length=6)},
		}
		seen = []

		def spy(fn, **kw):
			seen.append(txn.replay_is_safe())
			raise _StopAtReplay

		with (
			patch("jarvis.account.admin_client.get_connection", return_value=not_ready),
			patch.object(txn, "replay_on_conflict", side_effect=spy),
			self.assertRaises(_StopAtReplay),
		):
			send_message(conv, "hello again")
		self.assertEqual(seen, [True])

	def test_a_send_still_mirrors_notices_and_redaction_rules_after_its_write(self):
		"""The held-back bookkeeping is written once the conversation write is down, so a
		send is never the reason the redaction patterns stay stale for the next turn."""
		from jarvis.account import _CHAT_GATE_CACHE_KEY
		from jarvis.chat import egress_rules

		# A verdict cached by an earlier test would skip the fetch this test is about.
		frappe.cache().delete_keys(_CHAT_GATE_CACHE_KEY)
		self.addCleanup(frappe.cache().delete_keys, _CHAT_GATE_CACHE_KEY)
		field = egress_rules._PATTERNS_FIELD
		old_patterns = frappe.db.get_single_value("Jarvis Settings", field, cache=False)
		self.addCleanup(lambda: frappe.db.set_single_value("Jarvis Settings", field, old_patterns))
		patterns = [{"name": "fx1", "pattern": "FX1-[0-9]{4}"}]
		conn = {
			"chat_readiness": "Ready",
			"announcement": {**_PAYLOAD, "id": "ANN-FX1-" + frappe.generate_hash(length=6)},
			"redaction_patterns": patterns,
		}
		conv = create_conversation()
		frappe.db.commit()
		with (
			patch("jarvis.account.admin_client.get_connection", return_value=conn),
			patch.object(chat_api, "_ensure_session_key", return_value="agent:fake"),
			patch("frappe.enqueue"),
		):
			result = send_message(conv, "hello again")
		self.assertTrue(result.get("ok"), result)
		stored = frappe.db.get_single_value("Jarvis Settings", field, cache=False)
		self.assertEqual(stored, frappe.as_json(patterns))
		self.assertEqual(
			frappe.db.get_single_value("Jarvis Settings", "announcement_id", cache=False),
			conn["announcement"]["id"],
		)

	def test_a_send_does_not_cache_the_verdict_it_did_not_mirror(self):
		from jarvis import account

		conv_conn = {"chat_readiness": "Ready", "announcement": {}}
		with (
			patch("jarvis.account.admin_client.get_connection", return_value=conv_conn),
			account.no_gate_bookkeeping(),
		):
			account._admin_chat_gate()
		self.assertIsNotNone(frappe.local.jarvis_gate_pending)
		frappe.local.jarvis_gate_pending = None
		with patch("jarvis.account.admin_client.get_connection", return_value=conv_conn) as fetch:
			account._admin_chat_gate()
		self.assertTrue(fetch.called, "the next gate call outside a send must fetch and mirror")


class _StopAtReplay(Exception):
	pass
