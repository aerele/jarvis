"""Releasing Fleet sign-ins this site no longer holds.

Fleet keeps a user's tokens on a connection until the site that claimed it asks
Fleet to release it. When that request fails (Fleet down, a timeout), the
connection is kept in a Jarvis Fleet Release row and the hourly sweep tries again,
so a dropped sign-in never leaves live tokens on Fleet for nobody.
"""

from __future__ import annotations

import frappe

DT = "Jarvis Fleet Release"
#: Minutes to wait after each failed attempt; the last value repeats.
BACKOFF_MINUTES = (15, 60, 180, 720)
#: A connection still not released this long after its first failure is given up,
#: with one Error Log. Fleet's own cleanup is then the only way it goes.
GIVE_UP_AFTER_DAYS = 7
SWEEP_BATCH = 50


def release(connection: str) -> bool:
	"""Ask Fleet to delete (and, when it can, revoke) ``connection``. A failure is
	kept for the hourly sweep. Never raises; returns whether Fleet released it."""
	from jarvis import admin_client

	if not connection:
		return False
	try:
		admin_client.oauth_gateway_disconnect(connection=connection)
	except Exception as exc:
		frappe.logger("jarvis.connectors").warning("releasing a Fleet connection failed", exc_info=True)
		_remember(connection, exc)
		return False
	# Fleet answers success for a connection it no longer knows, so this always settles it.
	frappe.db.delete(DT, {"name": connection})
	return True


def retry_due() -> None:
	"""Hourly: release the kept connections whose retry time has come, oldest first.
	Stops at the first failure: Fleet is down or refusing this site, and the rest
	would fail the same way."""
	due = frappe.get_all(
		DT,
		filters={"next_retry_at": ["<=", frappe.utils.now_datetime()]},
		order_by="next_retry_at asc",
		limit=SWEEP_BATCH,
		pluck="name",
	)
	for connection in due:
		if not release(connection):
			break


def _remember(connection: str, exc: Exception) -> None:
	now = frappe.utils.now_datetime()
	row = frappe.db.get_value(DT, connection, ["attempts", "creation"], as_dict=True)
	if row is None:
		frappe.get_doc(
			{
				"doctype": DT,
				"connection": connection,
				"attempts": 1,
				"next_retry_at": _after(now, 1),
				"last_error": _error_text(exc),
			}
		).insert(ignore_permissions=True, ignore_if_duplicate=True)
		return
	if frappe.utils.time_diff_in_seconds(now, row.creation) > GIVE_UP_AFTER_DAYS * 86400:
		frappe.log_error(
			title="Fleet sign-in never released",
			message=f"Gave up releasing Fleet connection {connection} after {row.attempts + 1} attempts.",
		)
		frappe.db.delete(DT, {"name": connection})
		return
	attempts = row.attempts + 1
	frappe.db.set_value(
		DT,
		connection,
		{"attempts": attempts, "next_retry_at": _after(now, attempts), "last_error": _error_text(exc)},
		update_modified=False,
	)


def _after(now, attempts: int):
	minutes = BACKOFF_MINUTES[min(attempts, len(BACKOFF_MINUTES)) - 1]
	return frappe.utils.add_to_date(now, minutes=minutes)


def _error_text(exc: Exception) -> str:
	from jarvis.exceptions import JarvisError

	# admin_client scrubs its own messages; anything else may hold more than it should.
	return (str(exc) if isinstance(exc, JarvisError) else type(exc).__name__)[:200]
