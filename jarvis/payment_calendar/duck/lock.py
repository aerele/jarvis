"""Site-scoped MariaDB advisory locks on DuckDB file names."""

import hashlib
from contextlib import contextmanager
from contextvars import ContextVar

import frappe

from jarvis.payment_calendar.open_index.lock import HeldLock, LockLost, _acquire

_held = ContextVar("pcal_duck_locks", default=())


@contextmanager
def duck_lock(name: str, *, wait_s: int = 0):
	"""Hold a file lock on its own connection. Raise WriterBusy when the name is held."""
	lock_name = _lock_name(name)
	connection, connection_id = _acquire(lock_name, wait_s)
	held = HeldLock(connection, lock_name, connection_id)
	token = _held.set((*_held.get(), held))
	try:
		yield held
	finally:
		_held.reset(token)
		held.release()


def assert_held(name: str) -> None:
	lock_name = _lock_name(name)
	for held in reversed(_held.get()):
		if held.name == lock_name:
			held.assert_held()
			return
	raise LockLost("This operation requires the DuckDB file lock.")


def _lock_name(name: str) -> str:
	digest = hashlib.sha1(f"{frappe.db.cur_db_name}\0{name}".encode()).hexdigest()
	return f"jpcal2_duck_{digest}"
