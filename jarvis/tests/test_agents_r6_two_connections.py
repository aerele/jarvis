"""R6 review: two starts of one routine on two database connections.

Under REPEATABLE READ a plain read made after the routine row lock still reads the
snapshot this transaction took before it waited, so the second of two parallel starts
saw no run and queued a second one. With ``innodb_snapshot_isolation`` on, a locking read
or write of a row committed after that snapshot fails with 1020 instead, and the server
then aborts the whole transaction: in a document event that is the user's own save.

Each test commits its fixtures, opens this connection's snapshot, lets a second
connection (``race_harness.other_connection``) commit the competing change, and only
then calls the runner here.
"""

from __future__ import annotations

import threading
import time

import frappe

from jarvis.agents import routine_store, runner, triggers
from jarvis.tests._user_agent_helpers import DOCTYPE, OWNER
from jarvis.tests.race_harness import (
	fix_disabled,
	open_read_view,
	other_connection,
	snapshot_isolation_on,
)
from jarvis.tests.test_agents_runner import RUN, RUN_STEP
from jarvis.tests.test_agents_runner import TestRoutineRunner as _Base

ROUTINE = "Jarvis Routine"
ROUTINE_STEP = "Jarvis Routine Step"
ACTIVE_NOW = (
	"SELECT COUNT(*) FROM `tabJarvis Routine Run`"
	" WHERE routine=%s AND status IN ('queued', 'running', 'waiting_approval')"
)


class TestParallelStartsOnTwoConnections(_Base):
	"""Reuses the runner fixtures; the inherited tests are switched off below."""

	def setUp(self):
		super().setUp()
		self.rname = self.routine(self.list_step())
		routine_store.set_enabled(self.rname, True, owner=OWNER)
		# The run the other connection brings back to life: "another start queued a run".
		self.first = runner.start(self.rname, trigger="manual", run_user=OWNER)
		frappe.db.set_value(RUN, self.first, "status", "completed")
		frappe.db.commit()  # the second connection must see the routine and its run
		self.addCleanup(self._drop_fixtures)

	def _drop_fixtures(self):
		frappe.db.rollback()
		# system context: test cleanup of rows this test committed
		runs = frappe.get_all(RUN, filters={"routine": self.rname}, pluck="name")
		if runs:
			frappe.db.delete(RUN_STEP, {"run": ["in", runs]})
			frappe.db.delete(RUN, {"name": ["in", runs]})
		frappe.db.delete(ROUTINE_STEP, {"parent": self.rname})
		frappe.db.delete(ROUTINE, {"name": self.rname})
		frappe.db.delete("ToDo", {"description": ["like", f"{self.marker}%"]})
		frappe.db.delete(DOCTYPE, {"name": self.agent.name})
		frappe.db.commit()

	def caller_write(self) -> str:
		"""A write the caller made before the start (a document save, the slot of a tick)."""
		return (
			frappe.get_doc({"doctype": "ToDo", "description": f"{self.marker} caller"})
			.insert(ignore_permissions=True)
			.name
		)

	def active_now(self) -> int:
		with other_connection() as other:
			return other.sql(ACTIVE_NOW, self.rname)[0][0]

	def test_a_start_that_waited_on_the_lock_sees_the_run_committed_meanwhile(self):
		"""The probe's shape: the other start holds the routine lock, queues its run and
		commits while this start waits on the lock."""
		with snapshot_isolation_on():
			open_read_view()  # this start's snapshot is older than the other start's run
			mine = self.caller_write()
			with other_connection() as other:
				other.sql("SELECT name FROM `tabJarvis Routine` WHERE name=%s FOR UPDATE", self.rname)
				other.sql("UPDATE `tabJarvis Routine Run` SET status='queued' WHERE name=%s", self.first)
				done = threading.Timer(1.5, other._conn.commit)
				done.start()
				began = time.monotonic()
				try:
					started = triggers._start(
						self.rname, "schedule", OWNER, {"dedupe_key": f"{self.marker}-1"}
					)
				finally:
					done.join()
				waited = time.monotonic() - began
		self.assertGreater(waited, 1.0)  # it really waited on the other start's lock
		self.assertFalse(started)  # busy: skipped, no second run
		self.assertEqual(self.active_now(), 1)
		self.assertTrue(frappe.db.exists("ToDo", mine))  # the caller's own write is still there

	def test_run_now_sees_a_run_committed_after_its_snapshot(self):
		with snapshot_isolation_on():
			open_read_view()
			mine = self.caller_write()
			frappe.db.savepoint("caller")
			with other_connection() as other:
				other.sql("UPDATE `tabJarvis Routine Run` SET status='running' WHERE name=%s", self.first)
				other.commit()
			with self.assertRaises(runner.RoutineBusy):
				runner.start(self.rname, trigger="manual", run_user=OWNER)
			frappe.db.rollback(save_point="caller")  # the transaction is still the caller's
		self.assertTrue(frappe.db.exists("ToDo", mine))
		self.assertEqual(self.active_now(), 1)

	def test_a_routine_edit_committed_after_the_snapshot_does_not_abort_the_start(self):
		"""The routine row lock itself must not fail with 1020 and take the caller's
		transaction with it."""
		with snapshot_isolation_on():
			open_read_view()
			mine = self.caller_write()
			with other_connection() as other:
				other.sql("UPDATE `tabJarvis Routine` SET modified=NOW(6) WHERE name=%s", self.rname)
				other.commit()
			run = runner.start(self.rname, trigger="manual", run_user=OWNER)
		self.assertTrue(run)
		self.assertNotEqual(run, self.first)
		self.assertTrue(frappe.db.exists("ToDo", mine))

	def test_without_the_current_read_the_busy_check_drops_the_caller_transaction(self):
		"""The defence is what keeps the caller's transaction: switched off, the locking
		busy read meets the newer run, fails with 1020 and the server aborts it all."""
		with snapshot_isolation_on(), fix_disabled():
			open_read_view()
			mine = self.caller_write()
			with other_connection() as other:
				other.sql("UPDATE `tabJarvis Routine Run` SET status='running' WHERE name=%s", self.first)
				other.commit()
			with self.assertRaises(frappe.QueryDeadlockError):
				runner.start(self.rname, trigger="manual", run_user=OWNER)
		frappe.db.rollback()
		self.assertFalse(frappe.db.exists("ToDo", mine))  # gone with the aborted transaction


for _name in [n for n in dir(_Base) if n.startswith("test_")]:
	setattr(TestParallelStartsOnTwoConnections, _name, None)  # the unittest loader skips a non-callable
