"""Scheduled entry points and read-only health for Payment Calendar v2."""

import os
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from time import monotonic, time

import frappe
from frappe.utils import now_datetime
from frappe.utils.background_jobs import get_queue
from redis.exceptions import RedisError
from rq.job import Job

from jarvis.payment_calendar import guard
from jarvis.payment_calendar.duck import build as duck_build
from jarvis.payment_calendar.duck import gate as duck_gate
from jarvis.payment_calendar.duck import jobs as duck_jobs
from jarvis.payment_calendar.duck import parity
from jarvis.payment_calendar.errors import TIMEOUTS
from jarvis.payment_calendar.open_index import (
	bench_slots,
	metrics,
	open_selector,
	purge,
	rebuild,
	rebuild_flip,
	state,
)
from jarvis.payment_calendar.open_index import jobs as index_jobs
from jarvis.payment_calendar.open_index.constants import DOCTYPE_BUILD_SUMMARY, DOCTYPE_STATE
from jarvis.payment_calendar.v2 import constants, export_job, switches, warm
from jarvis.payment_calendar.v2.triggers import ACTIVE_FOR, duck_recovery_due

_METHODS = (
	"pcal_tick",
	"pcal_duck_turns",
	"pcal_export_janitor",
	"pcal_warm",
	"pcal_duck_janitor",
	"pcal_daily",
	"pcal_parity_due",
)
_PARK_KEY = "jarvis:pcal2:bench_parked"
_PARK_REPORT_TTL_S = 3 * 8 * 60  # Three worst-case v16 tick intervals.
_TICK_SCAN_SHARE = 0.8


def pcal_tick():
	if not switches.jobs_allowed():
		return "stopped"
	return _run("schedule_tick", lambda: _Tick().run())


def pcal_duck_turns():
	if not switches.jobs_allowed():
		return "stopped"
	return _run("duck_scheduled_turns", duck_jobs.scheduled_turns)


def pcal_export_janitor():
	return _run("export_janitor", export_job.janitor)


def pcal_warm():
	if not switches.jobs_allowed():
		return "stopped"
	return _run("schedule_warm", warm.dispatch)


def pcal_duck_janitor():
	if not switches.jobs_allowed():
		return "stopped"
	return _run("duck_janitor", parity.janitor)


def pcal_daily():
	if not switches.jobs_allowed():
		return "stopped"
	_run(purge.RETENTION_OPERATION, lambda: purge.retention_drop(now_datetime() - constants.RETENTION))
	_run("schedule_summaries", purge.drop_old_summaries)
	swept = _run("schedule_orphans", rebuild_flip.sweep_orphans, flush=True)
	_run("schedule_janitors", _requeue_janitors, flush=True)
	return swept


def pcal_parity_due():
	if not switches.jobs_allowed():
		return "stopped"
	return _run("duck_parity_weekly", parity.weekly)


def recover(company):
	"""Recover builds using the current Index State."""
	if not switches.jobs_allowed():
		return "stopped"
	return _run("recover", lambda: _recover(company), flush=True)


# The selector report of a site that has no table to read (before `migrate`): company counts, all zero.
_NO_SELECTOR = {"on": 0, "fell_back": 0, "failed": 0, "held": 0}


def _selector_report() -> dict:
	"""The key `mode` and the company counts of `open_selector.selector_counts`: on, fell_back, failed, held.

	A report that cannot be read must not take the health check down with it: any error that the caller's transaction
	survives is logged by class and the counts read as zeros.
	"""
	mode = {"mode": switches.open_selector_mode() or "unreadable"}  # the site key: off, shadow, on
	if not frappe.db.table_exists(DOCTYPE_BUILD_SUMMARY):
		return mode | _NO_SELECTOR
	try:
		return mode | open_selector.selector_counts()
	except Exception as exc:
		if guard.propagates(exc):
			raise
		frappe.logger("payment_calendar").warning(
			"pcal2_health selector_report failed class=%s", type(exc).__name__
		)
		return mode | _NO_SELECTOR


def health() -> dict:
	"""Return site counts and bench queue ages, with no row or job identifiers."""
	now = now_datetime()
	if frappe.db.table_exists(DOCTYPE_STATE):
		counts, oldest_delta = rebuild.index_health(now - ACTIVE_FOR)
		selector = _selector_report()
	else:
		counts, oldest_delta = dict.fromkeys(("ready", "building", "parked", "failed"), 0), None
		selector = {"mode": switches.open_selector_mode() or "unreadable"} | _NO_SELECTOR
	errors, slot_wait, backlog = _error_health(now)
	allowed, reason = switches.gate_state()
	ci = os.environ.get("CI")
	if allowed and ci:
		# Frappe enables test mode in async workers even when this command runs outside one.
		allowed, reason = False, "in_test"
	return {
		"index_state": counts,
		"oldest_delta_age_s": _age_s(oldest_delta, now),
		"error_log_last_hour": errors,
		"alerts_last_hour": {"slot_wait": slot_wait, "queue_backlog": backlog},
		"open_selector": selector,
		"queues": {name: _queue_health(name) for name in ("long", "default")},
		"last_execution": _last_execution(),
		"jobs_allowed": allowed,
		"gate_reason": reason,
		"ci_env": ci is not None,
	}


def _requeue_janitors():
	"""Queue the janitor for each company that still has rows in a build that is not live.

	A janitor or purge job that stopped for maintenance mode queued nothing, so this daily pass restarts it (D1).
	The janitor job dedupes by job id. Maintenance mode ends the pass."""
	if not frappe.db.table_exists(DOCTYPE_STATE) or switches.maintenance_on():
		return
	for company in rebuild_flip.companies_with_orphaned_builds():
		if switches.maintenance_on():
			return
		index_jobs.enqueue_janitor(company)


def _recover(company):
	row = state.get(company)
	if row is None:
		return
	rebuild.resume_if_dead(company, row)
	rebuild.resume_parked(company, row)
	if duck_recovery_due(company, row, now_datetime()):
		duck_build.recover_if_stale(company, row)


class _Tick:
	def __init__(self):
		self.started = monotonic()
		self.deadline = self.started + constants.TICK_BUDGET_S
		self.scan_deadline = self.started + constants.TICK_BUDGET_S * _TICK_SCAN_SHARE
		self.now = now_datetime()
		self.active_since = self.now - ACTIVE_FOR
		self.delta_since = self.now - constants.DELTA_ACTIVE
		self.reconciles = []
		self.periodic_starts = 0
		self.visited = 0
		self.total = 0

	def run(self):
		try:
			frappe.db.rollback()
			companies = rebuild.active_or_building_rows(self.active_since, self.delta_since)
			self.total = len(companies)
			bench_park_count = _bench_park_count(sum(bool(parked) for _, parked in companies))
			for company, _ in companies:
				if monotonic() >= self.scan_deadline:
					break
				frappe.db.rollback()
				self.visited += 1
				_run("schedule_visit", lambda: self._visit(company, bench_park_count))
			self._enqueue_reconciles()
		finally:
			frappe.db.rollback()
			metrics.flush_alerts()
			metrics.metrics_line(
				"schedule_tick",
				"",
				companies=self.visited,
				total=self.total,
				ms=int((monotonic() - self.started) * 1000),
			)

	def _visit(self, company, bench_park_count):
		row = state.get(company)
		if row is None:
			return
		if not state.company_exists(company):
			purge.purge_and_commit(company, blank_sample=True)
			return
		if row.building_version:
			rebuild.check_waiting(row, now=self.now, bench_park_count=bench_park_count)
			if rebuild.is_parked(row):
				rebuild.resume_parked(company, row)
			elif row.last_rebuild_outcome == rebuild.FAILED and row.error_code == "ResumeCap":
				rebuild.retry_failed(company, row)
			else:
				# This also renews the bench lease if the index chain is alive.
				rebuild.resume_if_dead(company, row)
		_renew_duck_slot(row)
		if row.last_opened is None or row.last_opened < self.active_since:
			return
		if row.last_opened >= self.delta_since:
			index_jobs.enqueue_delta(company)
		if row.build_version:
			due = state.reconcile_due(row, self.now)
			if due != "none":
				self.reconciles.append((row.last_reconcile_at or datetime.min, company, due == "full"))
		if row.building_version:
			return
		if state.rebuild_reason(row):
			rebuild.start_if_needed(company)
		elif self.periodic_starts < constants.PERIODIC_STARTS_PER_TICK and _periodic_due(row, self.now):
			if rebuild.start_rebuild(company, "periodic") is not None:
				self.periodic_starts += 1

	def _enqueue_reconciles(self):
		for _, company, full in sorted(self.reconciles)[: constants.RECONCILES_PER_TICK]:
			if monotonic() >= self.deadline:
				break
			frappe.db.rollback()
			_run("schedule_reconcile", lambda: index_jobs.enqueue_reconcile(company, full))


def _periodic_due(row, now):
	if not row.build_version or row.last_rebuild_at is None:
		return False
	span = int(constants.REBUILD_JITTER.total_seconds())
	digest = sha256((frappe.local.site + row.company).encode()).hexdigest()
	jitter = timedelta(seconds=int(digest, 16) % span)
	return now - row.last_rebuild_at > constants.REBUILD_EVERY + jitter


def _renew_duck_slot(row):
	if row.duck_build_status not in ("building", "verifying") or not row.duck_build_id or duck_gate.stopped():
		return
	try:
		pending = duck_jobs.pending_build_job_id(row.company, row.duck_build_id)
		if not pending:
			return
		index_jobs.check_backlog(pending, row.company)
		if index_jobs.chain_job_active(index_jobs.chain_job_status(pending)):
			bench_slots.renew(row.company, "duck")
	except RedisError:
		pass


def _bench_park_count(site_count):
	"""Count recently reported parked builds across the sites on this bench."""
	cache = frappe.cache
	key = cache.make_key(_PARK_KEY, shared=True)
	site = sha256(frappe.local.site.encode()).hexdigest()
	try:
		if not site_count:
			cache.execute_command("HDEL", key, site)
			return None
		now = int(time())
		report = cache.pipeline()
		# Each report expires even while another site keeps the hash alive.
		report.hset(key, site, f"{now + _PARK_REPORT_TTL_S}:{site_count}")
		report.expire(key, _PARK_REPORT_TTL_S)
		report.hvals(key)
		_, _, values = report.execute()
		reports = (value.split(b":", 1) for value in values)
		return sum(int(count) for expires, count in reports if int(expires) > now)
	except RedisError:
		return None


def _run(operation, work, *, flush=False):
	try:
		return work()
	except TIMEOUTS:
		raise
	except Exception as exc:
		frappe.db.rollback()
		failure = exc
	finally:
		if flush:
			frappe.db.rollback()
			metrics.flush_alerts()
	index_jobs.log_scheduled_failure(operation, failure)


def _error_health(now):
	return frappe.db.sql(
		"""SELECT COUNT(*), COUNT(CASE WHEN method = %s THEN 1 END),
			COUNT(CASE WHEN method = %s THEN 1 END)
		FROM `tabError Log` WHERE creation >= %s AND method LIKE %s""",
		(
			metrics.error_title("slot_wait"),
			metrics.error_title("queue_backlog"),
			now - timedelta(hours=1),
			metrics.TITLE_PREFIX + "%",
		),
	)[0]


def _last_execution():
	paths = [f"{__name__}.{name}" for name in _METHODS]
	report = dict.fromkeys(_METHODS)
	for path, stamp in frappe.db.sql(
		"SELECT method, last_execution FROM `tabScheduled Job Type` WHERE method IN %s",
		(tuple(paths),),
	):
		report[path.rsplit(".", 1)[-1]] = stamp
	return report


def _queue_health(name):
	try:
		queue = get_queue(name)
		length = queue.count
		oldest = None
		ids = queue.get_job_ids(offset=0, length=1) if length else []
		if ids:
			[job] = Job.fetch_many(ids, connection=queue.connection)
			if job is not None and job.enqueued_at is not None:
				oldest = job.enqueued_at
				if oldest.tzinfo is None:
					oldest = oldest.replace(tzinfo=timezone.utc)
		return {"length": length, "oldest_age_s": _age_s(oldest, datetime.now(timezone.utc))}
	except RedisError:
		return {"length": None, "oldest_age_s": None}


def _age_s(stamp, now):
	return max(0, int((now - stamp).total_seconds())) if stamp is not None else None
