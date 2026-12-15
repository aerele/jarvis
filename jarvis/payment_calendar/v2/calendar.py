"""Build calendar payloads and recompute invoice books in the default queue."""

from collections import defaultdict
from decimal import Decimal
from uuid import uuid4

import frappe
from frappe.utils import now_datetime
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError

from jarvis.payment_calendar import redis_slots
from jarvis.payment_calendar.errors import TIMEOUTS
from jarvis.payment_calendar.open_index import metrics
from jarvis.payment_calendar.open_index.constants import INVOICE_DOCTYPE, SIDES
from jarvis.payment_calendar.v2 import (
	book_cache,
	book_sources,
	constants,
	due_book,
	formats,
	keys,
	leases,
	open_reads,
	payload,
	snapshot,
	states,
	switches,
)
from jarvis.payment_calendar.v2.args import Args
from jarvis.payment_calendar.v2.money import dec
from jarvis.payment_calendar.v2.month_book import BookSums
from jarvis.payment_calendar.v2.overview import note_metrics, read_access, read_candidates, routed_read

_ZERO_BOOK = BookSums(0, Decimal(0), Decimal(0), Decimal(0))


def build_calendar(gate, view, ym):
	book_sources.month_range(ym)
	request = Args(company=gate.company, view=view, ym=ym)
	budget = constants.SYNC_ROWS_MAX

	def read(gate, snap):
		nonlocal budget
		pairs = [(side, view) for side in gate.allowed_sides]
		answers = book_sources.read_months(gate.company, pairs, [ym], snap, budget)
		budget -= book_sources.rows_spent(answer for months in answers.values() for answer in months.values())
		return _calendar_data(gate, view, ym, snap, answers), answers

	result, gate, snap = routed_read(gate, "get_calendar", request, read)
	if snap is None:
		return result
	data, answers = result
	_store_live(gate.company, view, ym, snap, answers)
	note_metrics(snap, rows=constants.SYNC_ROWS_MAX - budget, **book_sources.call_sources(answers))
	if switches.triggers_allowed():
		from jarvis.payment_calendar.v2 import warm

		warm.note_month(gate.company, view, ym)
	return data


def compute_month(company, view, ym, basis):
	"""Run one month job under the same lease used by warm-ahead."""
	lease_key = keys.compute_lease_key(company, view, ym, basis)
	token = uuid4().hex
	claimed = False
	try:
		claimed = redis_slots.claim(lease_key, token, constants.JOB_TIMEOUT_S)
		if not claimed or not leases.hold(lease_key, token, constants.JOB_TIMEOUT_S):
			return
		if _compute_with_statement_cap(company, ym, basis, lease_key, token):
			states.clear_compute_failure(company, view, ym, basis)
	except Exception as exc:
		try:
			states.record_compute_failure(company, view, ym, basis)
		except (RedisConnectionError, RedisTimeoutError):
			pass
		if isinstance(exc, TIMEOUTS):
			raise
		if isinstance(exc, (frappe.QueryDeadlockError, frappe.QueryTimeoutError)):
			raise type(exc) from None
		metrics.queue_alert("compute_failed", company, f"month_compute_failed class={type(exc).__name__}")
	finally:
		try:
			if claimed:
				redis_slots.release(lease_key, token)
		finally:
			metrics.flush_alerts()


def _compute_with_statement_cap(company, ym, basis, lease_key, token):
	previous_timeout = None
	try:
		previous_timeout = frappe.db.sql("SELECT @@SESSION.max_statement_time")[0][0]
		frappe.db.sql("SET SESSION max_statement_time = %s", (constants.STATEMENT_MAX_S,))
		return _compute_books(company, ym, basis, lease_key, token)
	finally:
		try:
			# The job reads MariaDB and writes only to Redis.
			frappe.db.rollback()
		finally:
			if previous_timeout is not None:
				frappe.db.sql("SET SESSION max_statement_time = %s", (previous_timeout,))


def _calendar_data(gate, basis, ym, snap, answers):
	now = now_datetime()
	access = read_access(gate, snap.build_version)
	info = _calendar_state(gate, basis, ym, snap, answers, now)
	at = min(
		(answer.computed_at for months in answers.values() if (answer := months[ym]).computed_at),
		default=None,
	)
	overdue = states.refresh_overdue(gate.company, (ym, basis), info.state == "refreshing", now=now)
	head = payload.header(
		gate.company,
		info.state,
		access=access,
		today=snap.today,
		as_of=states.as_of(snap.state, now, computed_at=at)["at"],
		job=info.job,
		refresh_overdue=overdue,
	)
	sides = {}
	candidates = {}
	if info.state != "calculating":
		sides = {
			side.lower(): _read_side(gate.company, snap, side, basis, ym, answers[side, basis][ym].sums)
			for side in gate.allowed_sides
		}
		candidates = read_candidates(gate, snap, access, (basis, "open", "el_placement"))
	return payload.calendar_payload(
		head,
		view=basis,
		ym=ym,
		currency=frappe.db.get_value("Company", gate.company, "default_currency"),
		p=formats.share_precision(gate.company),
		open_state=snap.open_state,
		sides=sides,
		candidates=candidates,
	)


def _calendar_state(gate, basis, ym, snap, answers, now):
	result = states.StateInfo("ready")
	for side in gate.allowed_sides:
		answer = answers[side, basis][ym]
		if answer.source == "index" and answer.state == "ready":
			continue
		if answer.state == "calculating" and answer.job is None:
			info = states.calendar_state(snap, side, ym, now, window_known=False)
		else:
			window_known = basis != "due" or due_book.window_for(snap.state, side, snap) is not None
			info = states.calendar_state(
				snap,
				side,
				ym,
				now,
				stale=answer.state == "refreshing",
				calculating=answer.state == "calculating",
				job_id=answer.job,
				window_known=window_known,
			)
		if info.state == "calculating":
			return info
		if info.state == "refreshing":
			result = info
	return result


def _read_side(company, snap, side, basis, ym, invoice_days):
	start, end = book_sources.month_range(ym)
	book_days = dict(invoice_days)
	open_days = open_reads.open_by_day(snap, side, basis, start, end)
	types = defaultdict(set)
	if basis == "due":
		for day, value in book_days.items():
			if value.count:
				types[day].add(INVOICE_DOCTYPE[side])
		for row in due_book.index_due_rows(company, snap.build_version, side, start, end):
			day = row.due_date
			types[day].add(row.voucher_type)
			amount = dec(row.amount_company)
			old = book_days.get(day, _ZERO_BOOK)
			book_days[day] = BookSums(old.count + 1, old.net + amount, old.grand + amount, old.total + amount)
	return payload.CalendarSide(book_days, open_days, types)


def _store_live(company, basis, ym, snap, answers):
	month = {side: months[ym] for (side, _), months in answers.items()}
	live = [answer for answer in month.values() if answer.source == "live" and answer.sums is not None]
	if not live:
		return
	# A fresh cache hit can fill the other side of a partial entry at the same generation.
	available = {
		side: answer.sums
		for side, answer in month.items()
		if answer.source in ("cache", "live") and answer.state == "ready" and answer.sums is not None
	}
	stamps = [
		answer.computed_at for side, answer in month.items() if side in available and answer.computed_at
	]
	book_sources.store(
		company, snap, ym, basis, live[0].generation, available, min(stamps, default=now_datetime())
	)


def _compute_books(company, ym, basis, lease_key, token):
	start, end = book_sources.month_range(ym)

	def read():
		snap = open_reads.snapshot(company)
		generation = book_cache.generation_for(company, snap, ym)
		sums = {}
		for side in SIDES:
			window = book_sources.book_window(snap, side, basis)
			if window is None:
				continue
			if not leases.hold(lease_key, token, constants.JOB_TIMEOUT_S):
				return snap, generation, {}
			sums[side] = book_sources.compute_days(company, side, basis, start, end, snap, window)
		return snap, generation, sums

	snap, generation, sums = snapshot.consistent(company, read)
	if not leases.hold(lease_key, token, constants.JOB_TIMEOUT_S):
		return False
	book_sources.store(company, snap, ym, basis, generation, sums, now_datetime())
	return bool(sums)
