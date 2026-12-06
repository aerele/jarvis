"""Read one fenced version of the open index (G-5)."""

from datetime import datetime, timezone
from functools import lru_cache
from zoneinfo import ZoneInfo

import frappe

from jarvis.payment_calendar.open_index import metrics, state
from jarvis.payment_calendar.v2.errors import TemporarilyUnavailable


def stamp(company, *, conn=None):
	rows = select(
		f"SELECT writer_epoch, build_version, modified FROM `{state.TABLE}` WHERE name = %s",
		(company,),
		conn=conn,
	)
	if not rows:
		return None
	row = rows[0]
	return row.writer_epoch, row.build_version, row.modified


def consistent(company, fn, *, conn=None):
	"""Retry a read once if the writer changed the index during it."""
	for _ in range(2):
		before = stamp(company, conn=conn)
		answer = fn()
		if before == stamp(company, conn=conn):
			return answer
	raise TemporarilyUnavailable


def isolation_ok() -> bool:
	ok = _repeatable_read(frappe.local.site)
	if not ok:
		metrics.queue_alert("isolation_not_rr", "", "session_isolation")
	return ok


def clear():
	_repeatable_read.cache_clear()


def select(query, params=(), *, conn=None):
	"""Run a buffered read on the caller's connection."""
	if conn is None:
		return frappe.db.sql(query, params, as_dict=True)
	with conn.cursor() as cursor:
		cursor.execute(query, params)
		columns = [column[0] for column in cursor.description]
		return [frappe._dict(zip(columns, row, strict=True)) for row in cursor]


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
