"""Warm invoice books in round-robin order across active companies."""

from time import monotonic, time_ns
from types import SimpleNamespace
from uuid import uuid4

import frappe
from frappe.utils import get_first_day, now_datetime
from redis.exceptions import RedisError

from jarvis.payment_calendar import redis_slots
from jarvis.payment_calendar.open_index import keys as index_keys
from jarvis.payment_calendar.open_index import metrics, state
from jarvis.payment_calendar.open_index.constants import SIDES
from jarvis.payment_calendar.v2 import book_cache, calendar, constants, jobs, keys, leases, states, switches
from jarvis.payment_calendar.v2.book_sources import CALENDAR_VIEW
from jarvis.payment_calendar.v2.errors import TemporarilyUnavailable
from jarvis.payment_calendar.v2.triggers import ACTIVE_FOR

_BASES = ("due", "posting")
_CONTINUATION_HEADROOM_S = 5


def dispatch(*, lease_token=None, work=None) -> None:
	"""Process one slice. Pass the same lease and the remaining work to the next slice."""
	if not switches.jobs_allowed():
		return
	deadline = monotonic() + constants.WARM_SLICE_S - _CONTINUATION_HEADROOM_S
	key = keys.warm_lease_key()
	token = lease_token or uuid4().hex
	ttl = constants.LEASE_TTL_S
	owned = lease_token is not None
	continued = False
	try:
		if lease_token is None:
			owned = redis_slots.claim(key, token, ttl)
		if not owned or not leases.hold(key, token, ttl):
			return
		if work is None:
			work = _work()
		for position, item in enumerate(work):
			if monotonic() >= deadline:
				if leases.hold(key, token, ttl):
					continued = jobs.enqueue_warm(lease_token=token, work=work[position:])
				return
			if not leases.hold(key, token, ttl):
				return
			_warm_basis(*item)
	except (RedisError, TemporarilyUnavailable) as exc:
		frappe.logger("payment_calendar").warning("pcal2_warm failed class=%s", type(exc).__name__)
	finally:
		try:
			if owned and not continued:
				redis_slots.release(key, token)
		finally:
			frappe.db.rollback()
			metrics.flush_alerts()


def note_month(company, view, ym) -> None:
	"""Record a month view. Both bases are warmed when the dispatcher takes that month."""
	if not switches.triggers_allowed():
		return
	key = _viewed_months_key(company)
	stamp = time_ns() // 1_000
	seconds = int(ACTIVE_FOR.total_seconds())
	try:
		with frappe.cache.pipeline() as pipe:
			pipe.zadd(key, {ym: stamp})
			pipe.zremrangebyscore(key, "-inf", stamp - seconds * 1_000_000)
			pipe.expire(key, seconds)
			pipe.execute()
	except RedisError as exc:
		frappe.logger("payment_calendar").warning("pcal2_warm note failed class=%s", type(exc).__name__)


def _work():
	now = now_datetime()
	months = {company: _months(company, now) for company in _active_companies(now - ACTIVE_FOR)}
	return [
		(company, ordered[turn], basis)
		for turn in range(max((len(ordered) for ordered in months.values()), default=0))
		for company, ordered in months.items()
		if turn < len(ordered)
		for basis in _BASES
	]


def _active_companies(since):
	rows = frappe.db.sql(  # nosemgrep: frappe-sql-format-injection -- state.TABLE, date bound
		f"SELECT name FROM `{state.TABLE}` WHERE last_opened >= %s ORDER BY last_opened, name",
		(since,),
	)
	return [name for (name,) in rows]


def _months(company, now):
	key = _viewed_months_key(company)
	last = frappe.cache.zrevrange(key, 0, 0)
	months = {get_first_day(now, d_months=offset).strftime("%Y-%m") for offset in (-1, 0, 1)}
	if last:
		months.add(last[0].decode())
	with frappe.cache.pipeline() as pipe:
		by_date = sorted(months)
		for ym in by_date:
			pipe.zscore(key, ym)
		viewed = dict(zip(by_date, pipe.execute(), strict=True))
	return sorted(by_date, key=lambda ym: viewed[ym] or 0)


def _warm_basis(company, ym, basis):
	try:
		if frappe.cache.get(  # nosemgrep: frappe-cache-breaks-multitenancy -- compute_lease_key adds the site prefix, read the worker lease
			keys.compute_lease_key(company, CALENDAR_VIEW, ym, basis),
		):
			return
		current = state.get(company)
		if (
			not current
			or not current.build_version
			or states.compute_failed(company, CALENDAR_VIEW, ym, basis)
		):
			return
		snap = SimpleNamespace(build_version=current.build_version, conn=None)
		result = book_cache.lookup(company, snap, current.cache_token, ym, basis)
		if isinstance(result, book_cache.Hit) and all(side in result.value.sums for side in SIDES):
			return
	finally:
		frappe.db.rollback()
	calendar.compute_month(company, CALENDAR_VIEW, ym, basis)


def _viewed_months_key(company):
	return index_keys.key(company, "warm-viewed-months")
