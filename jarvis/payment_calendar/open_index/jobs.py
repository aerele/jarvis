"""The only module of the open-item index that puts a job on a queue (design 7, S-7, B7; R1a-AC140).

A job method is a dotted-path string, so this module imports none of `delta`, `rebuild`, `reconcile` and
`purge` (no import cycle). Delta and reconcile run on `default` with a 150 s limit; a rebuild slice and a purge
job run on `long` with a 300 s limit.

The job id is `pcal2:<op>:<company hash>` with `deduplicate=True`. The hash is a plain sha256 of the company name
(the way `keys.company_prefix` hashes it): it needs no encryption key, so a site without one keeps its
deduplication, and the company name is never put in an id (BN-17, BN-41). RQ deduplication is a hint only: the
single writer lock of `open_index.lock` keeps two jobs apart. A rebuild slice id also holds its build version, so a
slice of a purged build cannot hide the first slice of the build that replaces it.

A rebuild continuation adds its checkpoint sequence to the id, so it differs from the running slice.
A rebuild retry after lock contention adds a unique suffix for the same checkpoint.
A delta continuation is sent without an id because Frappe refuses to reuse a running job's id.
Janitor jobs alternate two IDs per company so a running job can queue one retry.

An enqueue never passes a user. `frappe.enqueue` stores the session user of the caller, so a job runs as the user
whose action queued it: index code does not depend on that user (S-7), and every row it writes is stamped
`Administrator` (`state.STAMP_USER`). An enqueue that fails is logged by class and queues an `enqueue_failed`
alert (the caller flushes it), then returns False.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from hashlib import sha256
from uuid import uuid4

import frappe
from frappe.utils.background_jobs import create_job_id, get_job, get_redis_conn
from redis.exceptions import RedisError
from rq import get_current_job
from rq.exceptions import InvalidJobOperation, NoSuchJobError

from jarvis.payment_calendar import read_log, redis_slots
from jarvis.payment_calendar.errors import TIMEOUTS
from jarvis.payment_calendar.open_index import constants, keys, metrics
from jarvis.payment_calendar.open_index.constants import BACKLOG_AFTER

PACKAGE = "jarvis.payment_calendar.open_index"
METHODS = {
	"delta": f"{PACKAGE}.job_entries.job_delta",
	"rebuild": f"{PACKAGE}.job_entries.job_rebuild_slice",
	"reconcile": f"{PACKAGE}.job_entries.job_reconcile",
	"purge_rows": f"{PACKAGE}.purge.purge_rows_job",
	"purge_sitewide": f"{PACKAGE}.purge.purge_sitewide_job",
	"janitor": f"{PACKAGE}.purge.janitor_job",
}
DEFAULT_QUEUE = "default"
LONG_QUEUE = "long"
# Seconds. Both are shorter than the queue defaults (1,500 s on long) and longer than the job's own budget.
DEFAULT_TIMEOUT_S = 150
LONG_TIMEOUT_S = 300
JANITOR_RETRY_S = 30
JOB_ID_PREFIX = "pcal2:"
# A queued job counts as waiting only in this state of the RQ job.
QUEUED = "queued"
UNKNOWN = "unknown"
ACTIVE_CHAIN_STATUSES = frozenset({QUEUED, "started", UNKNOWN})
_VERSIONS_HASH_CHARS = 12
_BUSY_PENDING_TTL_S = 7 * 24 * 60 * 60


def chain_job_active(status: str | None) -> bool:
	return status in ACTIVE_CHAIN_STATUSES


def enqueue_delta(company: str, *, requeued: bool = False) -> bool:
	"""Queue one delta of `company`. `requeued` is True for the single retry after a busy lock (T10).

	True when a job was queued; False when deduplication or the queue refused it.
	"""
	return _enqueue("delta", "delta", company, DEFAULT_QUEUE, DEFAULT_TIMEOUT_S, requeued=bool(requeued))


def enqueue_rebuild_slice(
	company: str, build_version: int, *, slice_seq: int = 0, busy_retry: bool = False
) -> bool:
	"""Queue the slice named by the committed checkpoint."""
	build_version, slice_seq = int(build_version), int(slice_seq)
	base_id = rebuild_job_id(company, build_version, slice_seq)
	if busy_retry:
		job_id = f"{base_id}:b{uuid4().hex}"
		# Save the id before dispatch so a fast retry can publish its own successor.
		redis_slots.remember(
			keys.key(company, "rebuild_busy", build_version, slice_seq), _BUSY_PENDING_TTL_S, job_id
		)
	else:
		job_id = pending_rebuild_job_id(company, build_version, slice_seq) or base_id
	_check_backlog(job_id, company)
	return _dispatch(
		"rebuild",
		METHODS["rebuild"],
		company,
		LONG_QUEUE,
		LONG_TIMEOUT_S,
		job_id=job_id,
		kwargs={"company": company, "build_version": build_version, "slice_seq": slice_seq},
	)


def rebuild_job_id(company: str, build_version: int, slice_seq: int) -> str:
	job_id = f"{JOB_ID_PREFIX}rebuild:{company_hash(company)}:{build_version}"
	return f"{job_id}:{slice_seq}" if slice_seq else job_id


def pending_rebuild_job_id(company: str, build_version: int, slice_seq: int) -> str | None:
	"""Return the retry id when the checkpoint has one. None means Redis is unavailable."""
	try:
		job_id = frappe.cache.execute_command(
			"GET", keys.key(company, "rebuild_busy", build_version, slice_seq)
		)
	except RedisError:
		return None
	if isinstance(job_id, bytes):
		return job_id.decode()
	if isinstance(job_id, str):
		return job_id
	return rebuild_job_id(company, build_version, slice_seq)


def chain_job_status(job_id: str | None) -> str | None:
	"""Treat an unavailable Redis queue as an unknown status during recovery."""
	if job_id is None:
		return UNKNOWN
	try:
		job = get_job(job_id)
		return _status(job) if job is not None else None
	except RedisError:
		return UNKNOWN


def enqueue_reconcile(company: str, full: bool) -> bool:
	"""Queue a reconcile of `company`: the full pass or the partial one. They have separate job ids."""
	op = "reconcile_full" if full else "reconcile"
	return _enqueue(op, "reconcile", company, DEFAULT_QUEUE, DEFAULT_TIMEOUT_S, full=bool(full))


def enqueue_purge_rows(company: str, versions) -> bool:
	"""Queue the deletion of the index rows of `company` in the build versions captured at purge time (A6).

	The id holds a short hash of the version set: a second purge of a re-created company, with other versions,
	is not dropped as a duplicate of the first.
	"""
	ordered = sorted({int(version) for version in versions})
	suffix = sha256(",".join(str(version) for version in ordered).encode()).hexdigest()[:_VERSIONS_HASH_CHARS]
	return _enqueue(
		"purge_rows",
		"purge_rows",
		company,
		LONG_QUEUE,
		LONG_TIMEOUT_S,
		id_suffix=suffix,
		versions=ordered,
	)


def enqueue_janitor(company: str, *, retry: bool = False) -> bool:
	"""Queue the janitor: the stale builds of `company`, then the orphan sweep (after a flip, T12/T13)."""
	job_id = f"{JOB_ID_PREFIX}janitor:{company_hash(company)}"
	next_id = f"{job_id}:next"
	try:
		current = get_current_job()
		current_id = current.id if current else None
		rq_id = create_job_id(job_id)
		# Frappe's dedupe checks status and writes the queue in separate calls.
		with get_redis_conn().lock(f"{rq_id}:enqueue", timeout=30, blocking_timeout=5):
			if current_id == rq_id:
				job_id = next_id
			elif current_id != create_job_id(next_id):
				other = get_job(next_id)
				if other is not None and _status(other) in (QUEUED, "started"):
					_check_backlog(next_id, company)
					return False
			_check_backlog(job_id, company)
			kwargs = {"company": company}
			if retry:
				kwargs["retry"] = True
			return _dispatch(
				"janitor",
				METHODS["janitor"],
				company,
				LONG_QUEUE,
				LONG_TIMEOUT_S,
				job_id=job_id,
				kwargs=kwargs,
			)
	except TIMEOUTS:
		raise
	except Exception as exc:
		_report_enqueue_failure("janitor", company, exc)
		return False


def enqueue_janitor_retry(company: str) -> bool:
	"""Queue a janitor retry that pauses before it looks for work."""
	return enqueue_janitor(company, retry=True)


def enqueue_sitewide_purge() -> bool:
	"""Queue the site-wide purge: every company that has an Index State row (a site-wide Transaction Deletion Record).

	One id for the site (Frappe adds the site name), so a burst of events queues one job. True when queued; False
	when deduplication dropped it or the queue refused it (a refusal also queues an `enqueue_failed` alert)."""
	return _dispatch(
		"purge_sitewide",
		METHODS["purge_sitewide"],
		"",
		LONG_QUEUE,
		LONG_TIMEOUT_S,
		job_id=f"{JOB_ID_PREFIX}purge_sitewide:{read_log.SITE_DIGEST}",
		kwargs={},
	)


def major() -> str:
	"""The installed Frappe major as a string, for example "16"."""
	return str(frappe.__version__).split(".", 1)[0]


def stale_after() -> timedelta:
	"""How long a queued job may wait before it counts as a backlog (G-4a). An unknown major uses the longer limit."""
	return constants.STALE_AFTER.get(major()) or max(constants.STALE_AFTER.values())


def _enqueue(
	op: str, module: str, company: str, queue: str, timeout: int, *, id_suffix: str = "", **kwargs
) -> bool:
	method = METHODS[module]
	job_id = None
	if not _is_own_continuation(method, company):
		job_id = f"{JOB_ID_PREFIX}{op}:{company_hash(company)}" + (f":{id_suffix}" if id_suffix else "")
		_check_backlog(job_id, company)
	return _dispatch(
		op, method, company, queue, timeout, job_id=job_id, kwargs={"company": company, **kwargs}
	)


def company_hash(company: str) -> str:
	"""A plain sha256 prefix of the company name, for a job id: no key needed, no name in the id."""
	return sha256(company.encode()).hexdigest()[: keys.DIGEST_LENGTH]


def _dispatch(op: str, method: str, company: str, queue: str, timeout: int, *, job_id, kwargs: dict) -> bool:
	identity = {"job_id": job_id, "deduplicate": True} if job_id else {}

	def enqueue_once():
		return frappe.enqueue(
			method,
			queue=queue,
			timeout=timeout,
			# The caller's own transaction decides what is committed; no job row waits for a commit here.
			enqueue_after_commit=False,
			**identity,
			**kwargs,
		)

	try:
		try:
			queued = enqueue_once()
		except (InvalidJobOperation, NoSuchJobError):
			# Two requests can deduplicate the same finished job and race to delete it.
			queued = enqueue_once()
	except TIMEOUTS:
		raise
	except Exception as exc:
		_report_enqueue_failure(op, company, exc)
		return False
	return queued is not None


def _report_enqueue_failure(op: str, company: str, exc: Exception) -> None:
	# The class only: the text of a queue error may hold a company name.
	frappe.logger("payment_calendar").error("pcal2_enqueue failed op=%s class=%s", op, type(exc).__name__)
	_alert_enqueue_failed(op, company)


def log_scheduled_failure(operation: str, exc: Exception) -> None:
	"""Log the class locally and claim one traceback and Error Log row per day."""
	exception_class = type(exc).__name__
	logger = frappe.logger("payment_calendar")
	title = metrics.error_title(operation)
	try:
		key = frappe.cache.make_key(f"{title}:scheduled_error:{exception_class}")
		claimed = redis_slots.claim(key, "1", metrics.ALERT_WINDOW_S)
	except RedisError:
		claimed = False
	if not claimed:
		logger.warning("pcal2 %s failed class=%s", operation, exception_class)
		return
	# Keep the original frames and replace the exception, which can carry private values and causes.
	logger.warning(
		"pcal2 %s failed class=%s",
		operation,
		exception_class,
		exc_info=(Exception, Exception(), exc.__traceback__),
	)
	# Call outside the original except block because Frappe can forward the current exception.
	try:
		frappe.log_error(title=title, message=f"Scheduled step failed: {exception_class}", defer_insert=True)
	except TIMEOUTS:
		redis_slots.release(key, "1")
		raise
	except Exception:
		redis_slots.release(key, "1")
		logger.warning("pcal2 %s error log failed", operation)


def _alert_enqueue_failed(op: str, company: str) -> None:
	try:
		metrics.queue_alert("enqueue_failed", company, f"enqueue_failed op={op}")
	except Exception:
		pass  # the log line above is the record; an alert must never turn a failed enqueue into an error


def _is_own_continuation(method: str, company: str) -> bool:
	"""True when the code runs inside a job of the same method for the same company."""
	job = getattr(frappe.local, "job", None)
	if not job:
		return False
	return job.get("method") == method and (job.get("kwargs") or {}).get("company") == company


def check_backlog(job_id: str, company: str) -> None:
	"""Check for an overdue job even when no caller re-enqueues its id."""
	_check_backlog(job_id, company)


def _check_backlog(job_id: str, company: str) -> None:
	"""Queue a `queue_backlog` alert when a job with this id has waited too long.

	The alert is only stored (`metrics.queue_alert`); the caller's job flushes it after its own commit. A lookup
	failure never stops the enqueue.
	"""
	try:
		job = get_job(job_id)
		if job is None or _status(job) != QUEUED or job.enqueued_at is None:
			return
		if _age(job.enqueued_at) > BACKLOG_AFTER:
			metrics.queue_alert("queue_backlog", company, "job waits past backlog threshold")
	except TIMEOUTS:
		raise
	except Exception:
		return


def _status(job) -> str:
	status = job.get_status(refresh=False)
	return str(getattr(status, "value", status))


def _age(enqueued_at: datetime) -> timedelta:
	"""Age of an RQ timestamp. RQ 1.x stores naive UTC, RQ 2.x an aware datetime."""
	if enqueued_at.tzinfo is None:
		enqueued_at = enqueued_at.replace(tzinfo=timezone.utc)
	return datetime.now(timezone.utc) - enqueued_at
