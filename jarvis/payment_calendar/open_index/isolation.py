"""One guard for the optional steps of a build: the selector, c2, the compare, the marks and the summary (Fix B).

Such a step must never fail the build. It runs in a savepoint; an error that is the caller's own (a job deadline, a
deadlock or a lost lock, a lost fence) goes up; any other error rolls the step back to its savepoint and is left to the
caller to report by class (a database error text holds a query, and a query holds a company name).

    with isolated("pcal_select") as step:
        ...                      # the work of the step
    if step.error:               # the step failed and its savepoint is rolled back
        ...
"""

from contextlib import contextmanager

import frappe

from jarvis.payment_calendar import guard
from jarvis.payment_calendar.open_index import writer
from jarvis.payment_calendar.open_index.lock import LockLost, WriterBusy

_CALLERS = (writer.WriteConflict, LockLost, WriterBusy)


class Step:
	"""What a guarded step left behind: the error it ended with, or None."""

	error: Exception | None = None


@contextmanager
def isolated(savepoint: str):
	"""Run the body after `savepoint`; roll back to it and keep the error in the yielded `Step` for any other error."""
	step = Step()
	frappe.db.savepoint(savepoint)
	try:
		yield step
	except Exception as exc:
		if guard.propagates(exc) or isinstance(exc, _CALLERS):
			raise
		frappe.db.rollback(save_point=savepoint)
		step.error = exc
