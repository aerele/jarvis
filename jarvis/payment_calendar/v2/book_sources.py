"""Select calendar book sums and account for work across the request."""

from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta

import frappe
from frappe.utils import now_datetime
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError
from rq.job import JobStatus

from jarvis.payment_calendar.v2 import book_cache, constants, due_book, jobs, keys, month_book, states
from jarvis.payment_calendar.v2.errors import InvalidRequest, TemporarilyUnavailable

CALENDAR_VIEW = "calendar"
_REDIS_ERRORS = (RedisConnectionError, RedisTimeoutError)


@dataclass(frozen=True)
class BookAnswer:
	source: str
	sums: dict[date, month_book.BookSums] | None
	state: str
	job: str | None = None
	rows_spent: int = 0
	duck_miss: str | None = None
	computed_at: datetime | None = None
	generation: int | None = None


@dataclass(frozen=True)
class DuckMiss:
	code: str
	rows_spent: int = 0

	def __post_init__(self):
		if self.code not in constants.DUCK_MISS_CODES:
			raise ValueError("Invalid book source miss code")


def read_months(company, pairs, months, snap, budget):
	answers = {}
	for side, basis in pairs:
		result = month_sums(company, side, basis, months, snap, budget)
		budget -= rows_spent(result.values())
		answers[side, basis] = result
	return answers


def month_sums(company, side, basis, months, snap, budget):
	duck = _duck(company, side, basis, months, snap, budget)
	budget -= rows_spent(duck.values())
	if budget < 0:
		raise ValueError("Book source exceeded its row budget")
	answers = {}
	for ym in sorted(months):
		answer = duck.get(ym)
		if isinstance(answer, BookAnswer):
			answers[ym] = answer
			continue
		for step in MONTH_CHAIN:
			fallback = step(company, side, basis, ym, snap, budget)
			if fallback is not None:
				break
		budget -= fallback.rows_spent
		if isinstance(answer, DuckMiss):
			fallback = replace(
				fallback, duck_miss=answer.code, rows_spent=fallback.rows_spent + answer.rows_spent
			)
		answers[ym] = fallback
	return answers


def call_sources(answers):
	sources = defaultdict(set)
	misses = defaultdict(set)
	for (_, basis), months in answers.items():
		for ym, answer in months.items():
			sources[ym, basis].add(answer.source)
			if answer.duck_miss:
				misses[ym, basis].add(answer.duck_miss)
	distinct = set().union(*sources.values())
	fields = {"source": next(iter(distinct), "index") if len(distinct) <= 1 else "mixed"}
	if len(distinct) > 1:
		fields["month_sources"] = _metrics_words(sources)
	if misses:
		fields["duck_miss"] = _metrics_words(misses)
	return fields


def rows_spent(answers):
	return sum(answer.rows_spent for answer in answers)


def month_range(ym):
	start = date.fromisoformat(f"{ym}-01")
	if start.year == date.max.year and start.month == date.max.month:
		raise InvalidRequest
	return start, (start.replace(day=28) + timedelta(days=4)).replace(day=1)


def compute_days(company, side, basis, start, end, snap, window):
	if window is due_book.Window.EMPTY:
		return {}
	if basis == "posting":
		return month_book.posting_days(company, side, start, end)
	return due_book.due_days(company, side, start, end, window, snap.state)


def store(company, snap, ym, basis, generation, sums, computed_at):
	if not sums:
		return
	value = book_cache.BookValue(sums, computed_at, snap.state.invoice_wm if snap.state else None)
	if snap.build_version:
		book_cache.store(company, snap.state.cache_token, ym, basis, generation, value)
	else:
		book_cache.store_first_fill(company, snap, ym, basis, value)


def _duck(company, side, basis, months, snap, budget):
	from jarvis.payment_calendar.duck import read

	return read.month_sums(company, side, basis, months, snap, budget)


def _cache(company, side, basis, ym, snap, budget):
	if snap.build_version:
		result = book_cache.lookup(company, snap, snap.state.cache_token, ym, basis)
	else:
		result = book_cache.lookup_first_fill(company, snap, ym, basis)
	if isinstance(result, book_cache.Miss) or side not in result.value.sums:
		return None
	value = result.value
	if isinstance(result, book_cache.Stale):
		# A due book with an unknown window must wait for the rebuild.
		if book_window(snap, side, basis) is None:
			return BookAnswer("job", None, "calculating")
		_check_backoff(company, ym, basis)
		job = jobs.enqueue_compute_month(company, CALENDAR_VIEW, ym, basis)
		return BookAnswer("cache", value.sums[side], "refreshing", job, computed_at=value.computed_at)
	return BookAnswer("cache", value.sums[side], "ready", computed_at=value.computed_at)


def _live(company, side, basis, ym, snap, budget):
	window = book_window(snap, side, basis)
	if window is None:
		return BookAnswer("job", None, "calculating")
	if window is due_book.Window.EMPTY:
		return BookAnswer("index", {}, "ready")
	try:
		_check_backoff(company, ym, basis)
		job_id = jobs.compute_job_id(company, CALENDAR_VIEW, ym, basis)
		if (
			frappe.cache.get(  # nosemgrep: frappe-cache-breaks-multitenancy -- compute_lease_key adds the site prefix, read the worker lease
				keys.compute_lease_key(company, CALENDAR_VIEW, ym, basis),
			)
			or jobs.get_job_status(job_id) in (JobStatus.QUEUED, JobStatus.STARTED)
		):
			return BookAnswer("job", None, "calculating", job_id)
		generation = book_cache.generation_for(company, snap, ym)
		memo = _memo_key(company, ym, basis, snap, generation)
		if frappe.cache.get(  # nosemgrep: frappe-cache-breaks-multitenancy -- over_budget_key is site-prefixed
			memo,
		):
			return None
	except (TemporarilyUnavailable, *_REDIS_ERRORS) as exc:
		# The failure-key reader maps Redis connection errors to the API error.
		if isinstance(exc, TemporarilyUnavailable) and not isinstance(exc.__context__, _REDIS_ERRORS):
			raise
		generation = book_cache.generation_for(company, snap, ym)
		memo = None

	if not budget:
		return None
	return _bounded_book(company, side, basis, ym, snap, budget, window, generation, memo)


def _job(company, side, basis, ym, snap, budget):
	job_id = jobs.enqueue_compute_month(company, CALENDAR_VIEW, ym, basis)
	return BookAnswer("job", None, "calculating", job_id)


MONTH_CHAIN = (_cache, _live, _job)


def _bounded_book(company, side, basis, ym, snap, budget, window, generation, memo):
	start, end = month_range(ym)
	spent = budget
	try:
		limit = budget - 1
		if basis == "due":
			count = due_book.examined_bound(company, snap.state, side, start, end, limit)
		else:
			count = month_book.examined_bound(company, side, start, end, limit)
		spent = count
		if count > limit or count * 2 > budget:
			if count * 2 > constants.SYNC_ROWS_MAX:
				_remember(memo)
			return replace(_job(company, side, basis, ym, snap, budget), rows_spent=spent)
		spent += count
		sums = compute_days(company, side, basis, start, end, snap, window)
	except Exception as exc:
		if not frappe.db.is_statement_timeout(exc) and not (
			isinstance(exc, frappe.QueryTimeoutError)
			and exc.__cause__ is not None
			and frappe.db.is_statement_timeout(exc.__cause__)
		):
			raise
		_remember(memo)
		return replace(_job(company, side, basis, ym, snap, budget), rows_spent=spent)
	return BookAnswer(
		"live", sums, "ready", rows_spent=spent, computed_at=now_datetime(), generation=generation
	)


def book_window(snap, side, basis):
	if basis == "due":
		return due_book.window_for(snap.state, side, snap)
	empty = states.empty_side_state(snap, side)
	if empty == "ready":
		return due_book.Window.EMPTY
	return None if empty == "calculating" else True


def _check_backoff(company, ym, basis):
	if states.compute_failed(company, CALENDAR_VIEW, ym, basis):
		raise TemporarilyUnavailable


def _memo_key(company, ym, basis, snap, generation):
	if generation is None:
		generation = f"fill-{snap.state.building_version if snap.state else 0}"
	return keys.over_budget_key(company, CALENDAR_VIEW, ym, basis, generation)


def _remember(memo):
	if memo is not None:
		try:
			frappe.cache.set(  # nosemgrep: frappe-cache-breaks-multitenancy -- over_budget_key is site-prefixed
				memo,
				"1",
				ex=constants.OVER_BUDGET_TTL_S,
			)
		except _REDIS_ERRORS:
			pass


def _metrics_words(groups):
	return tuple(f"{ym}:{basis}:{'.'.join(sorted(groups[ym, basis]))}" for ym, basis in sorted(groups))
