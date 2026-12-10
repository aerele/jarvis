"""Decide the overview and calendar states and their polling hints."""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from hashlib import sha256
from zoneinfo import ZoneInfo

import frappe
from frappe.utils import get_datetime, get_system_timezone, now_datetime
from frappe.utils.background_jobs import get_job_status
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import RedisError
from redis.exceptions import TimeoutError as RedisTimeoutError
from rq.job import JobStatus

from jarvis.payment_calendar.open_index import book_month, metrics, rebuild
from jarvis.payment_calendar.open_index import keys as index_keys
from jarvis.payment_calendar.open_index.constants import RECONCILE_INTERVAL
from jarvis.payment_calendar.open_index.jobs import UNKNOWN, chain_job_active, stale_after
from jarvis.payment_calendar.v2 import constants, jobs, keys, switches
from jarvis.payment_calendar.v2.errors import TemporarilyUnavailable
from jarvis.payment_calendar.v2.updating import TooLarge

_REDIS_ERRORS = (RedisConnectionError, RedisTimeoutError)
_PROGRESS_SINCE = """
local previous = redis.call('GET', KEYS[1])
local prefix = ARGV[1]
if previous and string.sub(previous, 1, #prefix) == prefix then
	redis.call('EXPIRE', KEYS[1], ARGV[3])
	return string.sub(previous, #prefix + 1)
end
redis.call('SET', KEYS[1], prefix .. ARGV[2], 'EX', ARGV[3])
return ARGV[2]
"""
_RESET_REFRESH = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
	return redis.call('SET', KEYS[1], ARGV[2], 'EX', ARGV[3])
end
"""
_CLEAR_REFRESH = """
local previous = redis.call('GET', KEYS[1])
if previous then
	local generation = tonumber(string.match(previous, '^([^|]+)|')) or -1
	if generation <= tonumber(ARGV[1]) then
		return redis.call('DEL', KEYS[1])
	end
end
"""


@dataclass(frozen=True)
class StateInfo:
	state: str
	job: dict | None = None
	is_empty: bool = False


def overview_state(state, now, *, updating=None, job_id=None) -> StateInfo:
	"""Use the snapshot's resolved updating set and the previous Index State timestamps."""
	if state is None:
		return StateInfo("preparing", _job_hint())
	_check_scheduler(state, now)
	reconcile_overdue = _older_than(state.last_reconcile_at, now, RECONCILE_INTERVAL + stale_after())
	if (
		state.build_version
		and not reconcile_overdue
		and updating is not None
		and not isinstance(updating, TooLarge)
	):
		return StateInfo("ready")
	if state.building_version and (not state.build_version or not job_id):
		return StateInfo("preparing", _rebuild_job(state, now))
	job = check_progress(state.company, now, job_id=job_id)
	return StateInfo("preparing", job)


def calendar_state(
	snap, side, ym, now, *, stale=False, calculating=False, job_id=None, window_known=True
) -> StateInfo:
	"""Decide the state of one side and month after source and window selection."""
	if calculating:
		return StateInfo("calculating", check_progress(snap.company, now, job_id=job_id))
	empty = empty_side_state(snap, side) if window_known else None
	if not window_known or empty == "calculating":
		if snap.state and snap.state.building_version:
			return StateInfo("calculating", _rebuild_job(snap.state, now))
		return StateInfo("calculating", check_progress(snap.company, now, job_id=job_id))
	if empty == "ready":
		return StateInfo("ready", is_empty=True)
	last_delta_at = snap.state.last_delta_at if snap.state else None
	if stale or _updating_month(snap, ym) or _older_than(last_delta_at, now, stale_after()):
		return StateInfo("refreshing")
	return StateInfo("ready")


def empty_side_state(snap, side) -> str | None:
	"""Return a state for a side marked empty. Other sides use the normal state rules."""
	state = snap.state
	if state is None or side not in rebuild.empty_sides(state, building=not state.build_version):
		return None
	from jarvis.payment_calendar.v2 import due_book

	return "ready" if due_book.side_is_empty(state, side, snap) else "calculating"


def refresh_overdue(company, key: tuple[str, str], refreshing, *, now=None) -> bool:
	"""Track a (month, basis) refresh for the current book generation."""
	month = date.fromisoformat(f"{key[0]}-01")
	db = frappe.db
	try:
		rows = db.sql(
			f"SELECT generation FROM `{book_month.TABLE}` WHERE name = %s AND company = %s",
			(book_month.book_month_name(company, month), company),
		)
	except (
		frappe.QueryTimeoutError,
		frappe.QueryDeadlockError,
		db.OperationalError,
		db.SQLError,
		db.InternalError,
	):
		return False
	except Exception as exc:
		if db.is_interface_error(exc):
			return False
		raise
	generation = int(rows[0][0] or 0) if rows else 0
	redis_key = index_keys.key(company, "refresh-since", *key)
	try:
		if not refreshing:
			frappe.cache.eval(_CLEAR_REFRESH, 1, redis_key, generation)
			return False
		now = now if now is not None else now_datetime()
		ttl = constants.REFRESH_SINCE_TTL_S
		value = f"{generation}|{now.isoformat()}"
		frappe.cache.set(  # nosemgrep: frappe-cache-breaks-multitenancy -- index_keys.key adds the site prefix, NX preserves the first timestamp
			redis_key,
			value,
			nx=True,
			ex=ttl,
		)
		previous = frappe.cache.get(  # nosemgrep: frappe-cache-breaks-multitenancy -- site refresh key
			redis_key,
		)
		if previous is None:
			return False
		recorded, separator, since = previous.decode().partition("|")
		previous_generation = int(recorded) if separator else -1
		if previous_generation > generation:
			# An older database snapshot can finish after a poll for the new generation.
			return False
		if previous_generation < generation:
			frappe.cache.eval(_RESET_REFRESH, 1, redis_key, previous, value, ttl)
			return False
		elapsed = now - datetime.fromisoformat(since)
		if elapsed >= timedelta(seconds=ttl):
			frappe.cache.eval(_RESET_REFRESH, 1, redis_key, previous, value, ttl)
			return False
	except _REDIS_ERRORS:
		return False
	if elapsed <= constants.REFRESH_OVERDUE:
		return False
	metrics.queue_alert("refresh_overdue", company, "month_refresh_overdue")
	return True


def as_of(state, now, *, computed_at=None, live=False) -> dict:
	"""Return the site-local timestamp of the figures and the date flag for the page."""
	at = now if live else computed_at
	if at is None and state is not None:
		at = state.last_delta_at or state.last_rebuild_at
	if at is None:
		return {"at": None, "is_today": False}
	at = get_datetime(at)
	if at.tzinfo is not None:
		at = at.astimezone(ZoneInfo(get_system_timezone())).replace(tzinfo=None)
	return {"at": at.isoformat(), "is_today": at.date() == now.date()}


def check_progress(company, now, *, job_id=None, progress=None, heartbeat=None, queued=None) -> dict:
	"""Build the polling hint. Use a heartbeat when the job supplies one."""
	try:
		if queued is None:
			queued = bool(job_id and get_job_status(job_id) == JobStatus.QUEUED)
		if job_id and heartbeat is None:
			heartbeat = _observed_since(company, job_id, progress, now, queued)
	except _REDIS_ERRORS:
		raise TemporarilyUnavailable from None
	if not queued and heartbeat is not None and now - heartbeat >= constants.NO_PROGRESS:
		metrics.queue_alert("no_progress", company, "job_progress_stalled")
		raise TemporarilyUnavailable
	return _job_hint(progress, queued=queued)


def compute_failed(company, view, ym, basis) -> bool:
	"""Check the backoff before the caller starts a read or enqueues a compute job."""
	try:
		marker = frappe.cache.get(  # nosemgrep: frappe-cache-breaks-multitenancy -- compute_fail_key is site-prefixed
			keys.compute_fail_key(company, view, ym, basis),
		)
	except _REDIS_ERRORS:
		raise TemporarilyUnavailable from None
	failed = marker is not None
	if failed:
		metrics.queue_alert("compute_failed", company, "month_compute_in_backoff")
	return failed


def record_compute_failure(company, view, ym, basis) -> int:
	"""Set the backoff and keep the count beyond the end of the backoff."""
	return jobs.set_backoff(
		keys.compute_fail_count_key(company, view, ym, basis),
		keys.compute_fail_key(company, view, ym, basis),
		constants.COMPUTE_BACKOFF_S,
	)


def clear_compute_failure(company, view, ym, basis) -> None:
	frappe.cache.delete(
		keys.compute_fail_key(company, view, ym, basis),
		keys.compute_fail_count_key(company, view, ym, basis),
	)


def _rebuild_job(state, now):
	job_id = rebuild.pending_job_id(state)
	try:
		status = get_job_status(job_id) if job_id is not None else UNKNOWN
	except RedisError:
		status = UNKNOWN
	if rebuild.is_parked(state) or (status != JobStatus.STARTED and chain_job_active(status)):
		return _job_hint(queued=True)
	progress = rebuild.progress(state)
	total = progress["total"]
	percent = min(100, 100 * progress["done"] // total) if total else None
	return check_progress(
		state.company,
		now,
		job_id=job_id,
		progress=percent,
		heartbeat=state.building_heartbeat or state.building_started,
		queued=False,
	)


def _job_hint(progress=None, *, queued=False):
	return {
		"progress": None if queued else progress,
		"queued": queued,
		"retry_after_ms": constants.RETRY_AFTER_MS["queued" if queued else "running"],
	}


def _observed_since(company, job_id, progress, now, queued):
	digest = sha256(job_id.encode()).hexdigest()
	key = index_keys.key(company, "job-progress", digest)
	if queued:
		frappe.cache.delete(key)
		return None
	# Keep the timer while polls continue and let it expire after the caller stops.
	ttl = 2 * constants.NO_PROGRESS // timedelta(seconds=1)
	since = frappe.cache.eval(_PROGRESS_SINCE, 1, key, f"{progress}:", now.isoformat(), ttl)
	return datetime.fromisoformat(since.decode())


def _updating_month(snap, ym):
	return (
		snap.updating is not None
		and not isinstance(snap.updating, TooLarge)
		and date.fromisoformat(f"{ym}-01") in snap.updating.months
	)


def _check_scheduler(state, now):
	if not switches.triggers_allowed() or _older_than(state.last_opened, now, timedelta(days=7)):
		return
	if not state.build_version:
		return
	first_stamp = state.last_rebuild_at
	if not _older_than(state.last_opened, now, constants.SCHEDULER_DOWN["delta"]) and _older_than(
		state.last_delta_at or first_stamp, now, constants.SCHEDULER_DOWN["delta"]
	):
		metrics.queue_alert("scheduler_down", state.company, "delta_overdue")
	elif _older_than(state.last_reconcile_at or first_stamp, now, constants.SCHEDULER_DOWN["reconcile"]):
		metrics.queue_alert("scheduler_down", state.company, "reconcile_overdue")
	elif _older_than(first_stamp, now, constants.SCHEDULER_DOWN["rebuild"]):
		metrics.queue_alert("scheduler_down", state.company, "rebuild_overdue")


def _older_than(stamp, now, limit):
	return stamp is None or now - stamp > limit
