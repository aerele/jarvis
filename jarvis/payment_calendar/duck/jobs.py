"""Queue DuckDB build, parity, publish, refresh, and restore jobs."""

from hashlib import sha256
from time import monotonic, sleep
from traceback import extract_tb, format_list
from uuid import uuid4

import frappe
from frappe.utils import now_datetime
from redis.exceptions import RedisError

from jarvis.payment_calendar import redis_slots
from jarvis.payment_calendar.duck import gate
from jarvis.payment_calendar.duck.constants import (
	ACTIVE_FOR,
	BUILD_DISPATCH_GRACE_S,
	BUILD_FAIL_BACKOFF,
	BUILD_PENDING_TTL_S,
	ENQUEUE_MEMO_S,
	HOST_SPLIT_TTL_S,
)
from jarvis.payment_calendar.errors import TIMEOUTS
from jarvis.payment_calendar.open_index import jobs as index_jobs
from jarvis.payment_calendar.open_index import keys, metrics, state
from jarvis.payment_calendar.open_index.constants import STATE_TABLE
from jarvis.payment_calendar.v2 import bench_slots

METHODS = {
	"build_slice": "jarvis.payment_calendar.duck.job_entries.job_build_slice",
	"parity": "jarvis.payment_calendar.duck.job_entries.job_parity",
	"publish": "jarvis.payment_calendar.duck.job_entries.job_publish",
	"turn": "jarvis.payment_calendar.duck.job_entries.job_turn",
	"restore": "jarvis.payment_calendar.duck.job_entries.job_restore",
	"identity_rebuild": "jarvis.payment_calendar.duck.job_entries.job_identity_rebuild",
}
_LONG_TIMEOUT_S = 1500
_DEFAULT_TIMEOUT_S = 300
WRITER_RETRY_DELAY_S = 15
PARITY_RETRY_DELAY_S = 15


def enqueue_build_slice(company, build_id, *, recovery=0, continuation=False):
	return _enqueue(
		"build_slice", company, (build_id, recovery), continuation=continuation, build_id=build_id
	)


def enqueue_parity(
	company,
	target,
	*,
	name,
	nonce,
	build_id=None,
	attempt=0,
	recovery=0,
	delay_s=0,
	retry_until=None,
	identity_changed=False,
):
	return _enqueue(
		"parity",
		company,
		(target, name, nonce, build_id, attempt, recovery),
		continuation=retry_until is not None,
		target=target,
		name=name,
		nonce=nonce,
		build_id=build_id,
		attempt=attempt,
		**({"delay_s": delay_s} if delay_s else {}),
		**({"retry_until": retry_until} if retry_until is not None else {}),
		**({"identity_changed": True} if identity_changed else {}),
	)


def enqueue_publish(company, build_id, checked_nonce, *, delay_s=0, retry_until=None):
	return _enqueue(
		"publish",
		company,
		(build_id, checked_nonce),
		continuation=bool(delay_s),
		build_id=build_id,
		checked_nonce=checked_nonce,
		**({"delay_s": delay_s} if delay_s else {}),
		**({"retry_until": retry_until} if retry_until is not None else {}),
	)


def pending_build_job_id(company, build_id):
	value = frappe.cache.execute_command("GET", keys.key(company, "duck_pending", build_id))
	return value.decode() if isinstance(value, bytes) else value


def pending_build_job_in_grace(company, job_id):
	return bool(frappe.cache.execute_command("GET", _dispatch_key(company, job_id)))


def enqueue_turn(company, *, turn_id=None):
	if turn_id is None:
		return _enqueue("turn", company, ())
	return _enqueue("turn", company, (), continuation=True, turn_id=turn_id)


def enqueue_restore(company, seen_nonce, reader_host):
	return _enqueue_read_recovery(
		"restore", company, seen_nonce, seen_nonce=seen_nonce, reader_host=reader_host
	)


def enqueue_identity_rebuild(company, identity_fp):
	return _enqueue_read_recovery("identity_rebuild", company, identity_fp, identity_fp=identity_fp)


def restore(company, seen_nonce, reader_host):
	from jarvis.payment_calendar.duck import build

	started = monotonic()
	with build._job_transaction():
		outcome = _restore(company, seen_nonce, reader_host, build)
		metrics.metrics_line(
			"duck_restore", company, rows=0, ms=int((monotonic() - started) * 1000), outcome=outcome
		)
	return outcome


def identity_rebuild(company, identity_fp):
	from jarvis.payment_calendar.duck import build

	with build._job_transaction():
		if not build._can_write():
			return "stopped"
		row = build._committed(company)
		if not gate.pair_ready(row):
			return "superseded"
		current = gate.identity(company, row)
		pair = row.duck_format, row.duck_token, row.duck_settings_fp, row.duck_p
		if current.fp != identity_fp or pair == (
			current.format,
			current.token,
			current.settings_fp,
			current.p,
		):
			return "superseded"
		return build.start_build(company, "identity", rebuild_fp=current.fp)


def scheduled_turns():
	"""Schedule refreshes, recover dead builds and start first builds for active companies."""
	from jarvis.payment_calendar.duck import build

	if gate.stopped():
		return
	with build._job_transaction():
		frappe.db.rollback()
		companies = _active_companies(now_datetime())
		if not companies or not gate.site_ok(write=True)[0]:
			return
		for company in companies:
			try:
				_schedule_company(company, build)
			except TIMEOUTS:
				raise
			except Exception as exc:
				# The exception text or its locals can contain accounting data.
				trace = "".join(format_list(extract_tb(exc.__traceback__)))
				try:
					frappe.log_error(
						title=metrics.error_title("duck_scheduled_turns"),
						message=f"{trace}{type(exc).__name__}",
						defer_insert=True,
					)
				except TIMEOUTS:
					raise
				except Exception as log_error:
					frappe.logger("payment_calendar").warning(
						"pcal2 duck scheduled_turns error log class=%s", type(log_error).__name__
					)
				finally:
					frappe.db.rollback()


def run_parity(
	company,
	target,
	*,
	name,
	nonce,
	build_id=None,
	attempt=0,
	delay_s=0,
	retry_until=None,
	identity_changed=False,
):
	from jarvis.payment_calendar.duck import parity

	# Frappe workers run without the RQ scheduler. Wait before taking any lock.
	if delay_s and not gate.stopped():
		sleep(delay_s)
	return parity.check(
		company,
		target,
		name=name,
		nonce=nonce,
		build_id=build_id,
		attempt=attempt,
		retry_until=retry_until,
		identity_changed=identity_changed,
	)


def _enqueue(kind, company, variant, *, continuation=False, queue="long", timeout=_LONG_TIMEOUT_S, **kwargs):
	op = f"duck_{kind}"
	job_id = None
	build_id = kwargs.get("build_id")
	track_build = bool(build_id)
	if not continuation or track_build:
		digest = index_jobs.company_hash(company)
		suffix = uuid4().hex if continuation else sha256(repr(variant).encode()).hexdigest()[:16]
		job_id = f"pcal2:{op}:{digest}:{suffix}"
		index_jobs.check_backlog(job_id, company)
	if track_build:
		if kwargs.get("retry_until") is not None:
			redis_slots.remember(_dispatch_key(company, job_id), BUILD_DISPATCH_GRACE_S)
		# Publish the id before dispatch so a fast worker cannot overwrite its successor's id.
		redis_slots.remember(keys.key(company, "duck_pending", build_id), BUILD_PENDING_TTL_S, job_id)
	queued = index_jobs._dispatch(
		op,
		METHODS[kind],
		company,
		queue,
		timeout,
		job_id=job_id,
		kwargs={"company": company, **kwargs},
	)
	if queued and track_build:
		bench_slots.renew(company, "duck")
	return queued


def _dispatch_key(company, job_id):
	digest = sha256(job_id.encode()).hexdigest()
	return keys.key(company, "duck_dispatching", digest)


def _enqueue_read_recovery(kind, company, variant, **kwargs):
	if gate.stopped():
		return False
	try:
		memo = keys.key(company, f"duck_{kind}_memo")
		if not redis_slots.claim(memo, uuid4().hex, ENQUEUE_MEMO_S):
			return False
	except RedisError:
		return False
	return _enqueue(kind, company, (variant,), queue="default", timeout=_DEFAULT_TIMEOUT_S, **kwargs)


def _restore(company, seen_nonce, reader_host, build):
	from jarvis.payment_calendar.duck import files
	from jarvis.payment_calendar.duck.read import ActiveFile

	if not build._can_write():
		return "stopped"
	row = build._committed(company)
	if not gate.pair_ready(row) or build.alive(company, row, now_datetime()):
		return "superseded"
	target = ActiveFile.from_state(company, row)
	if target is None or target.nonce != seen_nonce:
		return "superseded"
	if gate.stopped():
		return "stopped"
	try:
		with files.connect(target.name, writer=False) as conn:
			matches = target.matches(files.read_meta(conn))
	except TIMEOUTS:
		raise
	except (files.UnsafePath, OSError):
		metrics.queue_alert("duck_read_error", company, "DuckDB restore path check failed")
		return "retry"
	except Exception as exc:
		if files.classify(exc) == "lock":
			return "retry"
		matches = False

	current = build._committed(company)
	if (
		not gate.pair_ready(current)
		or ActiveFile.from_state(company, current) != target
		or build.alive(company, current, now_datetime())
	):
		return "superseded"
	if matches:
		return _record_host_split(company, reader_host)

	outcome = build.start_build(company, "restore", restore_nonce=seen_nonce)
	if outcome == "started":
		metrics.queue_alert("duck_restore_rebuild", company, "restore build started")
	return outcome


def _record_host_split(company, reader_host):
	flag = gate.host_split_key(reader_host)
	host_digest = sha256(reader_host.encode()).hexdigest()
	pending = keys.key(company, "duck_host_split_seen", host_digest)
	try:
		if frappe.cache.execute_command("GET", flag) is not None:
			return "host_split"
		# The restore enqueue memo allows the next observation after ENQUEUE_MEMO_S.
		if redis_slots.claim(pending, "1", 2 * ENQUEUE_MEMO_S):
			return "unreadable_once"
		if redis_slots.claim(flag, "1", HOST_SPLIT_TTL_S):
			redis_slots.release(pending, "1")
			metrics.queue_alert("duck_host_split", company, "reader host cannot use the active file")
	except RedisError:
		return "retry"
	return "host_split"


def _active_companies(now, *, parity_due=None):
	filters = {"unfilled": 0, "cutoff": now - ACTIVE_FOR}
	query = (
		f"SELECT company FROM `{STATE_TABLE}` WHERE build_version != %(unfilled)s "
		"AND last_opened >= %(cutoff)s"
	)
	if parity_due is not None:
		filters["due"] = parity_due
		query += " AND (duck_parity_at IS NULL OR duck_parity_at <= %(due)s) ORDER BY duck_parity_at, company"
	else:
		query += " ORDER BY company"
	return [company for (company,) in frappe.db.sql(query, filters)]


def _schedule_company(company, build):
	row = build._committed(company)
	if row is None:
		return
	now = now_datetime()
	if row.duck_build_status in ("building", "verifying") and row.duck_build_id:
		try:
			pending_id = pending_build_job_id(company, row.duck_build_id)
		except RedisError:
			pending_id = None
		if pending_id:
			index_jobs.check_backlog(pending_id, company)
	live = build.alive(company, row, now)
	if row.duck_build_status in ("building", "verifying") and not live:
		recovered = build.recover_if_stale(company, row)
		row = build._committed(company)
		if row is None:
			return
		live = recovered == "busy" or build.alive(company, row, now)
	if gate.pair_ready(row):
		enqueue_turn(company)
	elif not live and (
		row.duck_build_failed_at is None or now - row.duck_build_failed_at >= BUILD_FAIL_BACKOFF
	):
		build.start_build(company, "initial")
