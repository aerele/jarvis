"""R1a-AC20 to AC22: the single writer lock of the open-item index (design 4.2, S-7, A5).

The lock lives on a connection of its own, so every test that takes it needs an Index State row that
the lock's connection can see: the row is committed and deleted by prefix in `tearDownClass`.
"""

from unittest import TestCase
from unittest.mock import MagicMock, patch
from uuid import uuid4

import frappe
from frappe.utils import now

from jarvis.payment_calendar.open_index import lock as lock_mod
from jarvis.payment_calendar.open_index.constants import DOCTYPE_STATE
from jarvis.payment_calendar.open_index.lock import (
	LockLost,
	LockUnavailable,
	WriterBusy,
	site_lock,
	writer_lock,
)
from jarvis.tests.payment_calendar_acceptance_support import run_isolated

PREFIX = "_JPC2_"
TABLE = f"tab{DOCTYPE_STATE}"


def _company() -> str:
	return f"{PREFIX}{uuid4().hex[:12]}"


def _seed_state(company: str, epoch: int | None = 0) -> None:
	stamp = now()
	frappe.db.sql(
		f"INSERT INTO `{TABLE}` (name, company, writer_epoch, creation, modified, owner, modified_by) "
		"VALUES (%s, %s, %s, %s, %s, 'Administrator', 'Administrator')",
		(company, company, epoch, stamp, stamp),
	)
	frappe.db.commit()


def _epoch_of(company: str) -> int:
	frappe.db.rollback()  # a fresh snapshot: the epoch was committed by another connection
	return frappe.db.sql(f"SELECT writer_epoch FROM `{TABLE}` WHERE name = %s", (company,))[0][0]


def _lock_is_free(name: str) -> bool:
	return frappe.db.sql("SELECT IS_FREE_LOCK(%s)", (name,))[0][0] == 1


class LockCase(TestCase):
	@classmethod
	def tearDownClass(cls):
		frappe.db.rollback()
		frappe.db.sql(f"DELETE FROM `{TABLE}` WHERE name LIKE %s", (f"{PREFIX}%",))
		frappe.db.commit()

	def test_name_length_and_site_scope(self):
		long_company = "C" * 140
		for company in (long_company, "Acme", "Ünï çøde Ltd"):
			self.assertLessEqual(len(lock_mod.writer_lock_name(company)), 64)
		self.assertLessEqual(len(lock_mod.site_lock_name("x" * 200)), 64)
		self.assertTrue(lock_mod.writer_lock_name("Acme").startswith("jpcal2_"))
		self.assertTrue(lock_mod.site_lock_name("slot").startswith("jpcal2_site_"))
		# per company
		self.assertNotEqual(lock_mod.writer_lock_name("Acme"), lock_mod.writer_lock_name("Acme 2"))
		self.assertNotEqual(lock_mod.site_lock_name("a"), lock_mod.site_lock_name("b"))
		# per site: the same company on another database has another name (server-wide GET_LOCK namespace)
		here = lock_mod.writer_lock_name("Acme")
		here_site = lock_mod.site_lock_name("slot")
		with patch.object(frappe.db, "cur_db_name", "another_database"):
			self.assertNotEqual(lock_mod.writer_lock_name("Acme"), here)
			self.assertNotEqual(lock_mod.site_lock_name("slot"), here_site)
		# the writer and the site namespaces never meet
		self.assertNotEqual(lock_mod.writer_lock_name("slot"), lock_mod.site_lock_name("slot"))

	def test_epoch_increments_per_grant(self):
		company = _company()
		_seed_state(company, epoch=7)
		with writer_lock(company) as first:
			self.assertEqual(first.epoch, 8)
			self.assertEqual(_epoch_of(company), 8)
		with writer_lock(company) as second:
			self.assertEqual(second.epoch, 9)
		self.assertEqual(_epoch_of(company), 9)

	def test_null_epoch_starts_at_one(self):
		company = _company()
		_seed_state(company, epoch=None)  # the column is nullable
		with writer_lock(company) as held:
			self.assertEqual(held.epoch, 1)

	def test_grant_without_state_row_lost(self):
		company = _company()
		with self.assertRaises(LockLost) as caught, writer_lock(company):
			self.fail("a grant without an Index State row must not run the body")
		self.assertNotIn(
			company, str(caught.exception)
		)  # SEC-m4: an Error Log row never holds a company name
		# the lock that was granted for a moment is released again
		self.assertTrue(_lock_is_free(lock_mod.writer_lock_name(company)))

	def test_second_writer_busy(self):
		company = _company()
		_seed_state(company)

		def second_writer():
			lock_mod.LOCK_TIMEOUT_S = 0  # the child's copy only: it never waits the 5 s
			try:
				with writer_lock(company):
					return {"busy": False}
			except WriterBusy:
				return {"busy": True}

		with writer_lock(company) as held:
			result, _ = run_isolated(second_writer, reopen=True)
			self.assertTrue(result["busy"])
			held.assert_held()
		# nothing the loser did changed the epoch
		self.assertEqual(_epoch_of(company), held.epoch)
		# once released, another process gets it
		result, _ = run_isolated(second_writer, reopen=True)
		self.assertFalse(result["busy"])

	def test_busy_in_same_process_uses_a_second_connection(self):
		company = _company()
		_seed_state(company)
		with patch.object(lock_mod, "LOCK_TIMEOUT_S", 0), writer_lock(company):
			with self.assertRaises(WriterBusy), writer_lock(company):
				self.fail("the second grant must not run the body")

	def test_other_company_not_blocked(self):
		first, second = _company(), _company()
		_seed_state(first)
		_seed_state(second)
		with patch.object(lock_mod, "LOCK_TIMEOUT_S", 0), writer_lock(first) as held_first:
			with writer_lock(second) as held_second:
				held_first.assert_held()
				held_second.assert_held()

	def test_lock_released_on_exception(self):
		company = _company()
		_seed_state(company)
		name = lock_mod.writer_lock_name(company)
		with self.assertRaises(ZeroDivisionError), writer_lock(company) as held:
			self.assertFalse(_lock_is_free(name))
			1 / 0
		self.assertTrue(_lock_is_free(name))
		with self.assertRaises(LockLost):
			held.assert_held()  # a released lock is not held

	def test_assert_held_after_kill_raises(self):
		company = _company()
		_seed_state(company)
		with writer_lock(company) as held:
			held.assert_held()
			frappe.db.sql(f"KILL {int(held.connection_id)}")
			with self.assertRaises(LockLost):
				held.assert_held()
		# leaving the block after the kill does not raise a second error
		self.assertTrue(_lock_is_free(lock_mod.writer_lock_name(company)))

	def test_assert_held_when_another_connection_owns_the_name(self):
		"""IS_USED_LOCK must equal this connection's id: a name held by someone else is not "held"."""
		company = _company()
		_seed_state(company)
		with writer_lock(company) as held:
			with patch.object(held, "connection_id", held.connection_id + 1):
				with self.assertRaises(LockLost):
					held.assert_held()

	def test_get_lock_database_failure_is_logged_and_chained(self):
		"""OPS-M4: a database failure is not just "busy": its class is logged, it is chained, it has its own class."""
		boom = frappe.db.OperationalError(2013, "Lost connection to server")
		with (
			patch.object(frappe.db, "get_connection", side_effect=boom),
			patch.object(lock_mod.frappe, "logger") as logger,
			self.assertRaises(LockUnavailable) as caught,
		):
			lock_mod._acquire("jpcal2_x", 0)
		self.assertIsInstance(caught.exception, WriterBusy)  # callers that wait and retry keep working
		self.assertIs(caught.exception.__cause__, boom)
		line = logger.return_value.warning.call_args
		self.assertIn("pcal2_lock_failed", line.args[0])
		self.assertIn("OperationalError", line.args)
		self.assertNotIn("Lost connection", str(caught.exception))

	def test_get_lock_timeout_is_plain_busy(self):
		"""A name that is held (GET_LOCK returns 0) is WriterBusy, not the database-failure class."""
		company = _company()
		_seed_state(company)
		with patch.object(lock_mod, "LOCK_TIMEOUT_S", 0), writer_lock(company):
			with self.assertRaises(WriterBusy) as caught, writer_lock(company):
				self.fail("the second grant must not run the body")
		self.assertNotIsInstance(caught.exception, LockUnavailable)

	def test_grant_lock_wait_and_deadlock_are_busy(self):
		"""PERF-m4: a purge holds the state row; the grant UPDATE times out (1205) or deadlocks (1213): busy."""
		for errno in (1205, 1213):
			with self.subTest(errno=errno):
				connection = MagicMock()
				cursor = connection.cursor.return_value.__enter__.return_value
				cursor.execute.side_effect = frappe.db.OperationalError(errno, "text")
				with self.assertRaises(WriterBusy) as caught:
					lock_mod._grant_epoch(connection, "Any Company")
				self.assertNotIsInstance(caught.exception, LockUnavailable)
				self.assertNotIn("Any Company", str(caught.exception))
				connection.rollback.assert_called_once()

	def test_grant_other_database_error_propagates(self):
		connection = MagicMock()
		cursor = connection.cursor.return_value.__enter__.return_value
		cursor.execute.side_effect = frappe.db.OperationalError(1146, "no table")
		with self.assertRaises(frappe.db.OperationalError):
			lock_mod._grant_epoch(connection, "Any Company")

	def test_writer_lock_state_row_held_elsewhere_is_busy_and_released(self):
		"""The real thing: another connection holds the state row FOR UPDATE; the grant waits and gives up as busy."""
		company = _company()
		_seed_state(company)
		blocker = frappe.db.get_connection()
		self.addCleanup(blocker.close)
		with blocker.cursor() as cursor:
			cursor.execute("START TRANSACTION")
			cursor.execute(f"SELECT name FROM `{TABLE}` WHERE name = %s FOR UPDATE", (company,))
		real_acquire = lock_mod._acquire

		def acquire_with_short_wait(name, timeout):
			connection, connection_id = real_acquire(name, timeout)
			with connection.cursor() as cursor:
				cursor.execute("SET SESSION innodb_lock_wait_timeout = 1")
			return connection, connection_id

		with (
			patch.object(lock_mod, "_acquire", acquire_with_short_wait),
			self.assertRaises(WriterBusy),
			writer_lock(company),
		):
			self.fail("the body must not run")
		blocker.rollback()
		self.assertTrue(_lock_is_free(lock_mod.writer_lock_name(company)))


class SiteLockCase(TestCase):
	def test_site_lock_is_exclusive_and_never_waits(self):
		with site_lock("slot") as held:
			held.assert_held()
			with self.assertRaises(WriterBusy), site_lock("slot"):
				self.fail("the second holder must not run the body")
			with site_lock("other-slot"):
				pass  # another name is not blocked
		self.assertTrue(_lock_is_free(lock_mod.site_lock_name("slot")))
		with site_lock("slot"):
			pass  # free again

	def test_site_lock_released_on_exception(self):
		with self.assertRaises(ZeroDivisionError), site_lock("boom"):
			1 / 0
		self.assertTrue(_lock_is_free(lock_mod.site_lock_name("boom")))
