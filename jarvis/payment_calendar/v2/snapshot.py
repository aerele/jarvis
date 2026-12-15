"""Read one fenced version of the open index (G-5)."""

from datetime import datetime, timezone
from functools import lru_cache
from zoneinfo import ZoneInfo

import frappe

from jarvis.payment_calendar import pcal_gate
from jarvis.payment_calendar.open_index import metrics, state
from jarvis.payment_calendar.pcal_gate import index_stamp as stamp
from jarvis.payment_calendar.pcal_gate import select as select
from jarvis.payment_calendar.v2.errors import TemporarilyUnavailable


def build_version(index_stamp):
	if index_stamp is None:
		return 0
	_, version, *_ = index_stamp
	return version or 0


def changed_stamp(company, previous):
	"""Get a fresh stamp after a build mismatch. Retry only when the stamp has moved."""
	current = stamp(company)
	if current == previous:
		raise TemporarilyUnavailable
	return current


def consistent(company, fn, *, conn=None):
	"""Retry a read once if the writer changed the index during it."""
	for _ in range(2):
		before = stamp(company, conn=conn)
		answer = fn()
		if before == stamp(company, conn=conn):
			return answer
		pcal_gate.clear_indexed_master_masks()
	raise TemporarilyUnavailable


def isolation_ok() -> bool:
	ok = _repeatable_read(frappe.local.site)
	if not ok:
		metrics.queue_alert("isolation_not_rr", "", "session_isolation")
	return ok


def clear():
	_repeatable_read.cache_clear()


def index_state(company, *, conn=None):
	if conn is None:
		current = state.get(company)
		return current, state.get_seen(company) if current else state.SeenSet.dropped_set()
	columns = ", ".join(f"`{column}`" for column in state.STATE_COLUMNS)
	rows = select(f"SELECT {columns}, seen_set FROM `{state.TABLE}` WHERE name = %s", (company,), conn=conn)
	if not rows:
		return None, state.SeenSet.dropped_set()
	row = rows[0]
	seen = state.SeenSet.decode(row.pop("seen_set"))
	return state.IndexState.from_row(row), seen


def system_date(*, conn):
	rows = select(
		"SELECT value FROM `tabSingles` WHERE doctype = %s AND field = %s LIMIT 1",
		("System Settings", "time_zone"),
		conn=conn,
	)
	zone = rows[0].value if rows else None
	return datetime.now(timezone.utc).astimezone(ZoneInfo(zone or "Asia/Kolkata")).date()


@lru_cache
def _repeatable_read(site):
	# SHOW omits variables that this server does not support.
	rows = select(
		"SHOW SESSION VARIABLES WHERE Variable_name IN (%s, %s)",
		("transaction_isolation", "tx_isolation"),
	)
	values = {row.Variable_name: row.Value for row in rows}
	return values.get("transaction_isolation", values.get("tx_isolation")) == "REPEATABLE-READ"
