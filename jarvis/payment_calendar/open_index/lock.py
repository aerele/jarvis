"""The single writer of the open-item index (design 4.2, S-7, A5).

One writer per company runs at a time, across processes. The lock is a MariaDB `GET_LOCK` on a
connection of its own. A database lock belongs to its session, so no commit or rollback of the request's
connection releases it, and it is gone the moment a worker dies (its connection closes): no stale lock
waits to expire. The `writer_epoch` of the Index State row rises by one at every grant. A writer reads
its epoch back under `FOR UPDATE` before it writes, so a writer whose lock was lost cannot commit.

Lock names are server-wide in MariaDB, so each name carries a hash of the database name: the same
company on two sites never shares a lock.
"""

import hashlib
from contextlib import contextmanager, suppress

import frappe

from jarvis.payment_calendar.errors import TIMEOUTS
from jarvis.payment_calendar.open_index.constants import DOCTYPE_STATE, LOCK_TIMEOUT_S

_BUSY_ERRNOS = (1205, 1213)  # lock wait timeout, deadlock


class WriterBusy(Exception):
	"""Another process holds the lock. The caller changes nothing and tries again later."""


class LockUnavailable(WriterBusy):
	"""The database could not be asked for the lock (a failed connection or statement), not "held elsewhere".

	A `WriterBusy` too, so a caller that waits and retries is unchanged; the class and the log line tell them apart."""


class LockLost(Exception):
	"""The caller no longer holds the lock (or never had a state row to fence on). Stop before commit."""


def writer_lock_name(company: str) -> str:
	"""`jpcal2_` + 40 hex = 47 characters (MariaDB allows 64)."""
	digest = hashlib.sha1(f"{frappe.db.cur_db_name}\0{company}".encode()).hexdigest()[:40]
	return f"jpcal2_{digest}"


def site_lock_name(name: str) -> str:
	"""`jpcal2_site_` + 30 hex = 42 characters; never equal to a writer name."""
	digest = hashlib.sha1(f"{frappe.db.cur_db_name}\0{name}".encode()).hexdigest()[:30]
	return f"jpcal2_site_{digest}"


class HeldLock:
	"""A named lock held on a dedicated connection, until `release`."""

	def __init__(self, connection, name: str, connection_id: int):
		self.connection = connection
		self.name = name
		self.connection_id = connection_id
		self.released = False

	def assert_held(self) -> None:
		"""Raise `LockLost` unless this connection still owns the name (checked in the database)."""
		if self.released:
			raise LockLost(f"The lock {self.name} was released.")
		try:
			with self.connection.cursor() as cursor:
				# IS_USED_LOCK names the connection that owns the lock: this one, or nobody.
				cursor.execute("SELECT IS_USED_LOCK(%s)", (self.name,))
				owner = cursor.fetchone()[0]
		except Exception as error:
			raise LockLost(f"The lock {self.name} could not be checked.") from error
		if owner != self.connection_id:
			raise LockLost(f"The lock {self.name} is no longer held by this connection.")

	def release(self) -> None:
		if self.released:
			return
		self.released = True
		with suppress(Exception), self.connection.cursor() as cursor:
			cursor.execute("SELECT RELEASE_LOCK(%s)", (self.name,))
		with suppress(Exception):
			self.connection.close()  # closing the connection releases the lock too


class Lock(HeldLock):
	"""The writer lock of one company. `epoch` is the fence value of this grant."""

	def __init__(self, connection, name: str, connection_id: int, company: str):
		super().__init__(connection, name, connection_id)
		self.company = company
		self.epoch = 0


def _acquire(name: str, timeout: int) -> tuple[object, int]:
	"""Take `name` on a new connection. `WriterBusy` when it is held, `LockUnavailable` when the database fails.

	A failed connection or statement is logged by class (never its text) and chained, so it is told apart from
	a name that is held (OPS-M4)."""
	connection = None
	won, connection_id = None, None
	failure = None
	try:
		connection = frappe.db.get_connection()
		with connection.cursor() as cursor:
			# GET_LOCK takes the named lock on this dedicated connection.
			cursor.execute("SELECT GET_LOCK(%s, %s), CONNECTION_ID()", (name, timeout))
			won, connection_id = cursor.fetchone()
	except TIMEOUTS:
		_close(connection)
		raise
	except Exception as exc:
		failure = exc
	if won != 1:
		_close(connection)
		if failure is None and won == 0:
			raise WriterBusy("The lock is held by another process.")
		# GET_LOCK returned NULL (it failed inside the server) or the statement or connection failed.
		frappe.logger("payment_calendar").warning(
			"pcal2_lock_failed class=%s", type(failure).__name__ if failure else "NullResult"
		)
		raise LockUnavailable("The database could not be asked for the lock.") from failure
	return connection, connection_id


def _close(connection) -> None:
	with suppress(Exception):
		if connection is not None:
			connection.close()


def _grant_epoch(connection, company: str) -> int:
	"""In a short transaction of the lock's own connection: raise the epoch by one and commit.

	Exactly one row must change; no Index State row (or a missing table) means there is nothing to fence
	on, so the grant is refused. The lock's connection carries no other transaction, so the caller's
	pending changes are never committed by this."""
	table = f"tab{DOCTYPE_STATE}"
	try:
		with connection.cursor() as cursor:
			cursor.execute(
				f"UPDATE `{table}` SET writer_epoch = COALESCE(writer_epoch, 0) + 1 WHERE name = %s",
				(company,),
			)
			if cursor.rowcount != 1:
				raise LockLost("No Index State row for the company: the lock is refused.")
			cursor.execute(f"SELECT writer_epoch FROM `{table}` WHERE name = %s", (company,))
			epoch = int(cursor.fetchone()[0])
		connection.commit()
	except BaseException as exc:
		with suppress(Exception):
			connection.rollback()
		if _is_lock_conflict(exc):
			# A purge (or another writer's row lock) holds the state row: the grant waited and gave up.
			raise WriterBusy("The Index State row is locked by another transaction.") from exc
		raise
	return epoch


def _is_lock_conflict(error: BaseException) -> bool:
	"""A lock wait timeout or deadlock of the grant statement (a native 1205 / 1213, or Frappe's own class)."""
	if isinstance(error, frappe.QueryDeadlockError | frappe.QueryTimeoutError):
		return True
	return (
		isinstance(error, frappe.db.OperationalError) and bool(error.args) and error.args[0] in _BUSY_ERRNOS
	)


@contextmanager
def writer_lock(company: str):
	"""Hold the writer lock of `company`; yield a `Lock` whose `epoch` fences this grant.

	Raises `WriterBusy` (held elsewhere, waited `LOCK_TIMEOUT_S` seconds) or `LockLost` (no Index State
	row). The lock is released on leaving the block, whatever happens inside it."""
	name = writer_lock_name(company)
	connection, connection_id = _acquire(name, _timeout())
	held = Lock(connection, name, connection_id, company)
	try:
		held.epoch = _grant_epoch(connection, company)
		yield held
	finally:
		held.release()


@contextmanager
def site_lock(name: str):
	"""A site-wide named lock (the rebuild slot). Never waits: `WriterBusy` at once when held."""
	lock_name = site_lock_name(name)
	connection, connection_id = _acquire(lock_name, 0)
	held = HeldLock(connection, lock_name, connection_id)
	try:
		yield held
	finally:
		held.release()


def _timeout() -> int:
	return LOCK_TIMEOUT_S
