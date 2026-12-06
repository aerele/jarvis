"""Schedule index work when an authorized user opens the calendar."""

from datetime import timedelta

import frappe
from frappe.utils import now_datetime

from jarvis.payment_calendar import redis_slots
from jarvis.payment_calendar.open_index import jobs as index_jobs
from jarvis.payment_calendar.open_index import metrics, rebuild, state
from jarvis.payment_calendar.open_index.constants import LOCK_TIMEOUT_S
from jarvis.payment_calendar.v2 import constants, jobs, keys

ACTIVE_FOR = timedelta(days=7)


def page_open(gate, snap) -> None:
	if not constants.TRIGGERS_ENABLED:
		return

	company = gate.company
	now = now_datetime()
	current = snap.state
	if current is None:
		if not state.create(company):
			return
		jobs.enqueue_first_fill(company)
	else:
		due = state.reconcile_due(current, now)
		idle = current.last_opened is None or now - current.last_opened >= ACTIVE_FOR
		if due != "none" or idle:
			index_jobs.enqueue_reconcile(company, due == "full")
		elif redis_slots.claim(keys.delta_req_key(company), "1", constants.DELTA_REQ_TTL_S):
			index_jobs.enqueue_delta(company)

	if redis_slots.claim(keys.last_opened_key(company), now.isoformat(), constants.LAST_OPENED_EVERY_S):
		jobs.enqueue_note_opened(company, now)


def first_fill(company) -> None:
	"""Start a first fill after the state insert has committed."""
	try:
		current = state.get(company)
		if current and not (current.build_version or current.building_version):
			rebuild.start_rebuild(company, reason="first_fill")
	finally:
		frappe.db.rollback()
		metrics.flush_alerts()


def note_opened(company, opened_at) -> None:
	"""Move the activity stamp forward. Frappe commits this job's update."""
	previous = None
	try:
		previous = frappe.db.sql("SELECT @@SESSION.innodb_lock_wait_timeout")[0][0]
		frappe.db.sql("SET SESSION innodb_lock_wait_timeout = %s", (LOCK_TIMEOUT_S,))
		frappe.db.sql(
			f"UPDATE `{state.TABLE}` SET last_opened = GREATEST(IFNULL(last_opened, '1970-01-01'), %s) "
			"WHERE name = %s",
			(opened_at, company),
		)
		frappe.db.after_commit.add(metrics.flush_alerts)
	except Exception as exc:
		frappe.db.rollback()
		metrics.flush_alerts()
		if not isinstance(exc, frappe.QueryTimeoutError):
			raise
		redis_slots.release(keys.last_opened_key(company), opened_at.isoformat())
	finally:
		if previous is not None:
			frappe.db.sql("SET SESSION innodb_lock_wait_timeout = %s", (previous,))
