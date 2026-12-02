"""Saved logins (S1/S2 of the review): two sign-ins to one site on two database connections.

The limit is decided and the attempt written under the lock of the person's counter row for
the site (``computer._claim_attempt``). A sign-in that waited on that lock must see the
attempts the other one committed meanwhile, and its locking read must not fail with 1020
(``txn.current_reads``). Each test commits its counter row, opens this connection's
snapshot, and lets a second connection (``race_harness.other_connection``) commit first.
"""

from __future__ import annotations

import json
import threading
import time

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis.agents import computer
from jarvis.tests._user_agent_helpers import OWNER
from jarvis.tests.race_harness import open_read_view, other_connection, snapshot_isolation_on

HOST = "race.example.com"
TABLE = "`tabJarvis Site Login Limit`"


class TestSignInLimitOnTwoConnections(FrappeTestCase):
	def setUp(self):
		self.name = computer._limit_name(OWNER, HOST)
		frappe.db.delete(computer.LIMIT, {"name": self.name})
		computer._limit_row(OWNER, HOST)
		frappe.db.commit()  # the second connection must see the counter row
		self.addCleanup(self._drop)

	def _drop(self):
		frappe.db.rollback()
		# system context: test cleanup of the row this test committed
		frappe.db.delete(computer.LIMIT, {"name": self.name})
		frappe.db.commit()

	def other_claims(self, count: int, hold_s: float):
		"""The other sign-in: it holds the row lock, writes ``count`` attempts and commits
		after ``hold_s`` seconds, while this connection's claim waits."""
		with other_connection() as other:
			other.sql(f"SELECT name FROM {TABLE} WHERE name=%s FOR UPDATE", self.name)
			other.sql(
				f"UPDATE {TABLE} SET attempts=%s WHERE name=%s",
				(json.dumps([time.time()] * count), self.name),
			)
			done = threading.Timer(hold_s, other._conn.commit)
			done.start()
			began = time.monotonic()
			try:
				result = computer._claim_attempt(OWNER, HOST)
			finally:
				done.join()
		return result, time.monotonic() - began

	def test_a_sign_in_that_waited_sees_the_attempts_committed_meanwhile(self):
		with snapshot_isolation_on():
			open_read_view()  # this sign-in's snapshot is older than the other's attempts
			(refusal, stamp), waited = self.other_claims(computer.LOGIN_ATTEMPTS_PER_HOUR, 1.5)
		self.assertGreater(waited, 1.0)  # it really waited on the other sign-in's lock
		self.assertEqual(refusal, computer.LOGIN_LIMIT.format(host=HOST))
		self.assertIsNone(stamp)

	def test_the_last_free_attempt_goes_to_one_sign_in_only(self):
		with snapshot_isolation_on():
			open_read_view()
			(refusal, stamp), _waited = self.other_claims(computer.LOGIN_ATTEMPTS_PER_HOUR - 1, 1.0)
			self.assertIsNone(refusal)
			self.assertTrue(stamp)
			again, _stamp = computer._claim_attempt(OWNER, HOST)
		self.assertEqual(again, computer.LOGIN_LIMIT.format(host=HOST))

	def test_an_attempt_survives_a_rollback_of_the_tool_call(self):
		"""An error after the password went to the pool rolls the tool call back; the attempt
		and the pause are written again and committed on their own."""
		frappe.flags.jarvis_keep_attempts_in_test = True
		try:
			refusal, stamp = computer._claim_attempt(OWNER, HOST)
			self.assertIsNone(refusal)
			computer._keep_if_rolled_back(OWNER, HOST, stamp)
			frappe.db.rollback()  # the crash after typing
		finally:
			frappe.flags.jarvis_keep_attempts_in_test = False
		with other_connection() as other:
			raw, failed_at = other.sql(f"SELECT attempts, failed_at FROM {TABLE} WHERE name=%s", self.name)[0]
		self.assertEqual(json.loads(raw), [stamp])
		self.assertIsNotNone(failed_at)
		self.assertEqual(computer.login_limit(OWNER, HOST), computer.LOGIN_PAUSED)
