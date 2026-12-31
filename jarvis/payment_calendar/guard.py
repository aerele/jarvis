"""The one error policy of the cache's housekeeping steps.

A step that is not the main work (a purge hook, an alert row, a tick step, a company hook) must not stop the
caller for any small reason, and must never hide a reason that is big. So, for every such step:

- a job deadline (`TIMEOUTS`) propagates;
- a database error that may have rolled the transaction back or ended the connection propagates
  (`may_have_rolled_back`): the caller's transaction is no longer what it was;
- with `all_database_errors` every other database error propagates too (the company hooks, which run in the
  transaction of someone else's delete and must fail it as one unit);
- anything else is logged by class (never a message, never a name) and the caller goes on.
"""

import frappe

from jarvis.payment_calendar.errors import TIMEOUTS

# MariaDB errors that roll back the transaction or end the connection: deadlock, lock wait, server gone
# away, connection lost, shutdown, killed, idle transaction timeout, and a row changed since the read view
# (1020, with snapshot isolation on; an older Frappe does not map it to a deadlock error).
_ROLLBACK_ERRNOS = frozenset({1213, 1205, 2006, 2013, 2055, 1927, 4031, 1020})

# The driver errors of one failed statement, by their names on `frappe.db`.
_DRIVER_ERRORS = (
	"OperationalError",
	"ProgrammingError",
	"InternalError",
	"DataError",
	"InterfaceError",
	"IntegrityError",
)


def database_errors() -> tuple[type, ...]:
	"""Every database error: the driver's classes and the two Frappe wraps for a deadlock and a lock wait."""
	driver = (getattr(frappe.db, name, None) for name in _DRIVER_ERRORS)
	return (*(error for error in driver if error), frappe.QueryDeadlockError, frappe.QueryTimeoutError)


def may_have_rolled_back(exc) -> bool:
	"""True when `exc` is a database error that may have rolled back the transaction or ended the connection.

	Driver-agnostic and safe on v15: the interface check is the driver's own (`frappe.db.is_interface_error`),
	and the other classes come from `frappe.db` when it has them. A statement error (an unknown column, a
	statement timeout) is not one.
	"""
	if exc is None:
		return False
	if isinstance(exc, (frappe.QueryDeadlockError, frappe.QueryTimeoutError)):
		return True
	if frappe.db.is_interface_error(exc):
		return True
	driver = tuple(
		c for c in (getattr(frappe.db, n, None) for n in ("OperationalError", "InternalError")) if c
	)
	return bool(driver) and isinstance(exc, driver) and bool(exc.args) and exc.args[0] in _ROLLBACK_ERRNOS


def propagates(exc: BaseException, *, all_database_errors: bool = False) -> bool:
	"""True when a housekeeping step must not swallow `exc`."""
	if isinstance(exc, TIMEOUTS) or may_have_rolled_back(exc):
		return True
	return all_database_errors and isinstance(exc, database_errors())


def guarded(step, label: str, *, all_database_errors: bool = False, on_swallow=None) -> None:
	"""Run `step`; raise what `propagates`, log any other error as `<label> failed class=<name>`.

	`on_swallow(exc)` is called for an error that was logged, so that a caller can count it.
	"""
	try:
		step()
	except Exception as exc:
		if propagates(exc, all_database_errors=all_database_errors):
			raise
		frappe.logger("payment_calendar").warning("%s failed class=%s", label, type(exc).__name__)
		if on_swallow:
			on_swallow(exc)
