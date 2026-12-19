"""Enqueue Payment Calendar v2 jobs and support their workers."""

import frappe
from frappe.utils.background_jobs import get_job_status
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import RedisError
from redis.exceptions import TimeoutError as RedisTimeoutError
from rq.exceptions import InvalidJobOperation

from jarvis.payment_calendar import redis_slots
from jarvis.payment_calendar.errors import TIMEOUTS
from jarvis.payment_calendar.open_index import jobs as index_jobs
from jarvis.payment_calendar.open_index import metrics
from jarvis.payment_calendar.open_index.jobs import company_hash
from jarvis.payment_calendar.open_index.keys import key as company_key
from jarvis.payment_calendar.v2 import constants, switches
from jarvis.payment_calendar.v2.errors import TemporarilyUnavailable

UPDATING_METHOD = "jarvis.payment_calendar.v2.updating.resolve"
COMPUTE_METHOD = "jarvis.payment_calendar.v2.calendar.compute_month"
WARM_METHOD = "jarvis.payment_calendar.v2.warm.dispatch"
FIRST_FILL_METHOD = "jarvis.payment_calendar.v2.triggers.first_fill"
NOTE_OPENED_METHOD = "jarvis.payment_calendar.v2.triggers.note_opened"
RECOVER_METHOD = "jarvis.payment_calendar.v2.schedule.recover"

_BACKOFF = """
local count = redis.call('INCR', KEYS[1])
redis.call('EXPIRE', KEYS[1], ARGV[1])
local delay = tonumber(ARGV[math.min(count + 1, #ARGV)])
redis.call('SET', KEYS[2], '1', 'EX', delay)
return delay
"""


def set_backoff(counter, failure, delays):
	return frappe.cache.eval(_BACKOFF, 2, counter, failure, constants.COMPUTE_FAIL_COUNT_TTL_S, *delays)


def from_job_value(cls, value):
	# FU-1 (one-release compat, OD-1): remove this branch next release.
	if isinstance(value, cls):
		return value
	return cls.from_job_dict(value)


def read_job_failure_key(company, op, variant):
	return company_key(company, "read-job-fail", op, variant)


def require_read_job_available(failure):
	try:
		marker = frappe.cache.get(  # nosemgrep: frappe-cache-breaks-multitenancy -- site key from read_job_failure_key
			failure,
		)
		if marker is not None:
			raise TemporarilyUnavailable
	except RedisError:
		raise TemporarilyUnavailable from None


def read_job_failed(company, op, failure, exc):
	metrics.queue_alert("compute_failed", company, f"{op}_failed class={type(exc).__name__}")
	try:
		set_backoff(failure + ":count", failure, constants.READ_JOB_BACKOFF_S)
	except RedisError:
		pass


def clear_read_job_failure(failure):
	try:
		frappe.cache.delete(failure, failure + ":count")
	except RedisError:
		pass


def compute_job_id(company, view, ym, basis):
	return f"pcal2:compute:{company_hash(company)}:{view}:{ym}:{basis}"


def enqueue_compute_month(company, view, ym, basis):
	job_id = compute_job_id(company, view, ym, basis)
	_enqueue_fixed_job(COMPUTE_METHOD, job_id=job_id, company=company, view=view, ym=ym, basis=basis)
	return job_id


def enqueue_updating(company, build_version):
	require_read_job_available(read_job_failure_key(company, "updating", build_version))
	job_id = updating_job_id(company, build_version)
	_enqueue_fixed_job(UPDATING_METHOD, job_id=job_id, company=company, build_version=build_version)
	return job_id


def updating_job_id(company, build_version):
	return f"pcal2:updating:{company_hash(company)}:{build_version}"


def enqueue_first_fill(company):
	_enqueue_fixed_job(
		FIRST_FILL_METHOD,
		job_id=f"pcal2:first_fill:{company_hash(company)}",
		enqueue_after_commit=True,
		company=company,
	)


def enqueue_note_opened(company, now):
	# A first open may have inserted the row in this request.
	frappe.enqueue(
		NOTE_OPENED_METHOD,
		queue=constants.JOB_QUEUE,
		timeout=constants.JOB_TIMEOUT_S,
		enqueue_after_commit=True,
		company=company,
		opened_at=now,
	)


def enqueue_recover(company):
	try:
		if not redis_slots.claim(company_key(company, "recover"), "1", constants.RECOVER_MEMO_S):
			return
	except RedisError:
		return
	index_jobs._dispatch(
		"recover",
		RECOVER_METHOD,
		company,
		constants.JOB_QUEUE,
		constants.JOB_TIMEOUT_S,
		job_id=f"pcal2:recover:{company_hash(company)}",
		kwargs={"company": company},
	)


def enqueue_warm(*, lease_token=None, work=None):
	if not switches.triggers_allowed():
		return False
	identity = (
		{"job_id": "pcal2:warm", "deduplicate": True}
		if lease_token is None
		else {"lease_token": lease_token, "work": work}
	)
	try:
		return (
			frappe.enqueue(
				WARM_METHOD,
				queue=constants.JOB_QUEUE,
				timeout=constants.WARM_SLICE_S,
				enqueue_after_commit=False,
				**identity,
			)
			is not None
		)
	except TIMEOUTS:
		raise
	except Exception as exc:
		frappe.logger("payment_calendar").warning("pcal2_enqueue failed op=warm class=%s", type(exc).__name__)
		metrics.queue_alert("enqueue_failed", "", "enqueue_failed op=warm")
		return False


KEY_LIST_METHOD = "jarvis.payment_calendar.v2.key_lists.build"


def enqueue_key_list(company, binding, sort, *, lease_token=None):
	identity = (
		{"job_id": f"pcal2:key-list:{company_hash(company)}:{binding.digest}", "deduplicate": True}
		if lease_token is None
		else {"lease_token": lease_token}
	)
	try:
		return (
			frappe.enqueue(
				KEY_LIST_METHOD,
				queue=constants.JOB_QUEUE,
				timeout=constants.JOB_TIMEOUT_S,
				enqueue_after_commit=False,
				company=company,
				binding=binding.job_payload(),
				sort=sort,
				**identity,
			)
			is not None
		)
	except (RedisConnectionError, RedisTimeoutError):
		raise TemporarilyUnavailable from None


RESTRICTED_METHOD = "jarvis.payment_calendar.v2.restricted.run"


def enqueue_restricted(user, company, op, args, key, job_id):
	_enqueue_fixed_job(
		RESTRICTED_METHOD, job_id=job_id, user=user, company=company, op=op, args=args.job_payload(), key=key
	)


EXPORT_METHOD = "jarvis.payment_calendar.v2.export_job.run_export"
EXPORT_REVOCATION_METHOD = "jarvis.payment_calendar.v2.export_job.revoke_scoped"


def enqueue_export(user, export_id, args, attempt):
	return (
		frappe.enqueue(
			EXPORT_METHOD,
			queue="long",
			timeout=constants.EXPORT_TIMEOUT_S,
			job_id=f"{export_id}:{attempt}",
			deduplicate=True,
			enqueue_after_commit=False,
			user=user,
			export_id=export_id,
			args=args,
			attempt=attempt,
		)
		is not None
	)


def enqueue_export_revocation(user, token):
	frappe.enqueue(
		EXPORT_REVOCATION_METHOD,
		job_id=f"pcal2-export-revoke:{token}",
		user=user,
		queue_token=token,
	)


def _enqueue_fixed_job(method, *, job_id, enqueue_after_commit=False, **kwargs):
	for _ in range(2):
		try:
			frappe.enqueue(
				method,
				queue=constants.JOB_QUEUE,
				timeout=constants.JOB_TIMEOUT_S,
				job_id=job_id,
				deduplicate=True,
				enqueue_after_commit=enqueue_after_commit,
				**kwargs,
			)
			return
		except InvalidJobOperation:
			# The old job can disappear between the deduplication lookup and delete.
			continue
		except (RedisConnectionError, RedisTimeoutError):
			raise TemporarilyUnavailable from None
	raise TemporarilyUnavailable from None
