"""Read verified DuckDB book totals and replace changed invoices from MariaDB."""

from dataclasses import dataclass
from datetime import date, datetime
from socket import gethostname as _host
from threading import Event, Timer
from traceback import extract_tb, format_list
from uuid import uuid4

import frappe
from frappe.utils import now_datetime
from frappe.utils.caching import request_cache
from redis.exceptions import RedisError

from jarvis.payment_calendar import read_log, redis_slots
from jarvis.payment_calendar.duck import changes, files, gate, jobs
from jarvis.payment_calendar.duck.constants import (
	C_SCAN_ROWS_MAX,
	CORRECTION_ROWS_MAX,
	MIN_DUCK_BUDGET,
	READER_LEASE_TTL_S,
	READERS_PER_HOST,
	REPLACE_MAX,
	WEB_HOLD_S,
)
from jarvis.payment_calendar.duck.meter import RowMeter
from jarvis.payment_calendar.errors import TIMEOUTS
from jarvis.payment_calendar.open_index import metrics, rebuild
from jarvis.payment_calendar.open_index.constants import INVOICE_DOCTYPE, OVERLAP, SIDES
from jarvis.payment_calendar.v2 import book_sources, due_book, month_book, sql_hints
from jarvis.payment_calendar.v2.book_sources import BookAnswer, DuckMiss
from jarvis.payment_calendar.v2.money import nadd
from jarvis.payment_calendar.v2.month_book import BookSums

_BASES = ("posting", "due")
_DATE_COLUMNS = {"posting": "posting_date", "due": "due_date"}
_VOUCHER_SEPARATOR = chr(30)
_KEY_SEPARATOR = chr(31)


class Block(dict):
	"""Day sums by (side, basis), with the D-1 precision flags for the same groups."""

	def __init__(self, *args):
		super().__init__(*args)
		self.precision_excess = set()


@dataclass(frozen=True)
class ActiveFile:
	name: str
	nonce: str
	wm: datetime
	identity: gate.Identity

	@classmethod
	def from_state(cls, company, state):
		if state.duck_active not in ("a", "b"):
			return None
		slot = state.duck_active
		name = getattr(state, f"duck_file_{slot}")
		nonce = getattr(state, f"duck_nonce_{slot}")
		wm = getattr(state, f"duck_wm_{slot}")
		if not name or not nonce or not isinstance(wm, datetime):
			return None
		identity = gate.Identity(
			state.duck_format,
			state.duck_token,
			state.duck_settings_fp,
			state.duck_p,
			read_log.company_digest(company),
		)
		return cls(name, nonce, wm, identity)

	def matches(self, meta):
		expected = {
			"file_id": self.name,
			"nonce": self.nonce,
			"wm": self.wm.isoformat(timespec="microseconds"),
			"format": self.identity.format,
			"token": self.identity.token,
			"settings_fp": self.identity.settings_fp,
			"p": str(self.identity.p),
			"company_digest": self.identity.company_digest,
			"state": "clean",
		}
		return all(meta.get(key) == value for key, value in expected.items())


@dataclass
class RequestC:
	company: str
	wm: datetime
	keys: frozenset[tuple[str, str]] | changes.Overflow | None = None

	def get(self, meter):
		if self.keys is None:
			self.keys = changes.changed_set(
				self.company, self.wm - OVERLAP, REPLACE_MAX, meter=meter, scan_cap=C_SCAN_ROWS_MAX
			)
		return self.keys


def month_sums(company, side, basis, months, snap, budget) -> dict[str, BookAnswer | DuckMiss]:
	if not months:
		return {}
	meter = RowMeter(budget)

	def miss(code):
		return {ym: DuckMiss(code, meter.spent if index == 0 else 0) for index, ym in enumerate(months)}

	if gate.stopped():
		return miss("disabled")
	state = snap.state
	if not gate.pair_ready(state):
		return miss("not_built")
	if not state.build_version or side in rebuild.empty_sides(state):
		return {}
	window = book_sources.book_window(snap, side, basis)
	if window is None:
		return {}
	if budget < MIN_DUCK_BUDGET:
		return miss("replace_cap")
	ranges = {ym: book_sources.month_range(ym) for ym in months}
	start, end = ranges[min(ranges)][0], ranges[max(ranges)][1]
	try:
		days = _request_days(company, side, basis, state, window, start, end, meter)
	except (*TIMEOUTS, frappe.QueryDeadlockError):
		raise
	except Exception as exc:
		_log_read_error(company, exc)
		return miss("unreadable")
	if isinstance(days, DuckMiss):
		return miss(days.code)
	return {
		ym: BookAnswer(
			"duck",
			{day: total for day, total in days.items() if low <= day < high},
			"ready",
			rows_spent=meter.spent if index == 0 else 0,
		)
		for index, (ym, (low, high)) in enumerate(ranges.items())
	}


def _request_days(company, side, basis, state, window, start, end, meter):
	ok, code = gate.site_ok()
	if not ok:
		return DuckMiss(code)

	usable = gate.usable(company, state, now_datetime(), _host(), meter)
	if not usable.ok:
		_act_on_unusable(company, usable)
		return DuckMiss(usable.code)

	target = ActiveFile.from_state(company, state)
	if target is None:
		return DuckMiss("unreadable")

	stored = _blocks().get((company, target.nonce, start, end))
	if isinstance(stored, DuckMiss):
		return stored

	c_keys = _request_c(company, target.nonce, target.wm).get(meter)
	if isinstance(c_keys, changes.Overflow) or any(
		_VOUCHER_SEPARATOR in voucher or _KEY_SEPARATOR in voucher for _, voucher in c_keys
	):
		return _replace_cap(company)

	names = sorted(voucher for changed_side, voucher in c_keys if changed_side == side)
	count = _correction_count(company, side, basis, names, meter)
	if count is None:
		return _replace_cap(company)
	_targets()[company, target.nonce] = target
	block = file_block(company, target.nonce, start, end)
	if isinstance(block, DuckMiss):
		return block

	if (side, basis) in block.precision_excess:
		metrics.queue_alert("precision_excess", company, f"basis={basis}")
	days = dict(block.get((side, basis), {}))
	if names:
		if not meter.try_charge(count):
			return _replace_cap(company)
		try:
			live = _correction(company, side, basis, start, end, names, window, state)
		except TIMEOUTS:
			raise
		except Exception as exc:
			if _statement_timeout(exc):
				return _replace_cap(company)
			raise
		_merge_days(days, live)
	return days


def file_sums(conn, start, end, c_keys, p, *, sides, bases) -> Block:
	"""Run one aggregate across the requested sides and bases for a half-open date range."""
	sides, bases = tuple(sides), tuple(bases)
	block = Block({(side, basis): {} for side in sides for basis in bases})
	if not sides or not bases:
		return block
	encoded = _KEY_SEPARATOR.join(f"{side}{_VOUCHER_SEPARATOR}{voucher}" for side, voucher in c_keys)
	query = """
		WITH c AS (
			SELECT split_part(k, chr(30), 1) AS side, split_part(k, chr(30), 2) AS voucher
			FROM (SELECT unnest(string_split(?, chr(31))) AS k)
		)
	"""
	query += " UNION ALL ".join(_file_part(basis) for basis in bases)
	params = [encoded]
	for basis in bases:
		params.extend((basis, p, p, p, list(sides), start, end))
	for side, basis, day, count, net, grand, total, excess in conn.execute(query, params).fetchall():
		block[side, basis][day] = BookSums(count, net, grand, total)
		if excess:
			block.precision_excess.add((side, basis))
	return block


def file_block(company, nonce, start: date, end: date) -> Block | DuckMiss:
	"""Read the request's file once for this range. Its change set is already in memory."""
	key = company, nonce, start, end
	blocks = _blocks()
	if key not in blocks:
		target = _targets()[company, nonce]
		c_keys = _request_c(company, nonce, target.wm).keys
		blocks[key] = _leased_block(company, target, start, end, c_keys)
	return blocks[key]


def reader_keys(host) -> list[str]:
	return [
		frappe.cache.make_key(f"jpcal2:duck_reader:{host}:{index}", shared=True)
		for index in range(READERS_PER_HOST)
	]


@request_cache
def _request_c(company, nonce, wm) -> RequestC:
	return RequestC(company, wm)


@request_cache
def _blocks() -> dict:
	return {}


@request_cache
def _targets() -> dict:
	return {}


def _leased_block(company, target, start, end, c_keys):
	host = _host()
	token = uuid4().hex
	try:
		lease = redis_slots.take_slot(token, reader_keys(host), READER_LEASE_TTL_S)
	except RedisError:
		lease = None
	if lease is None:
		metrics.queue_alert("duck_lease_full", "", "no DuckDB reader lease")
		return DuckMiss("lease_full")
	opened = False
	try:
		try:
			if gate.stopped():
				return DuckMiss("disabled")
			with files.connect(target.name, writer=False) as conn:
				opened = True
				result = _timed_block(conn, target, start, end, c_keys)
		finally:
			redis_slots.release(lease, token)
	except TIMEOUTS:
		raise
	except Exception as exc:
		return _file_error(company, target, host, exc, opened)
	return result if result is not None else _unreadable(company, target, host)


def _timed_block(conn, target, start, end, c_keys):
	expired = Event()

	def interrupt():
		expired.set()
		conn.interrupt()

	timer = Timer(WEB_HOLD_S, interrupt)
	timer.start()
	try:
		meta = files.read_meta(conn)
		if expired.is_set():
			return DuckMiss("hold_timeout")
		if not target.matches(meta):
			return None
		block = file_sums(conn, start, end, c_keys, target.identity.p, sides=SIDES, bases=_BASES)
		return DuckMiss("hold_timeout") if expired.is_set() else block
	finally:
		timer.cancel()
		timer.join()


def _file_error(company, target, host, exc, opened):
	if not opened and isinstance(exc, (files.UnsafePath, OSError)):
		gate.log_site_failure("path_error")
		metrics.queue_alert("duck_read_error", company, "DuckDB path check failed")
		return DuckMiss("site_not_ok")
	kind = files.classify(exc)
	if kind == "interrupt":
		return DuckMiss("hold_timeout")
	if not opened and kind == "lock":
		metrics.queue_alert("duck_lock_error", company, "DuckDB file busy")
		return DuckMiss("lock_error")
	if not opened and kind == "unreadable":
		return _unreadable(company, target, host)
	# Log the stack without exception text or local values from the query.
	_log_read_error(company, exc)
	return DuckMiss("unreadable")


def _unreadable(company, target, host):
	gate.mark_unreadable(company, target.nonce, host)
	jobs.enqueue_restore(company, target.nonce, host)
	return DuckMiss("unreadable")


def _act_on_unusable(company, result):
	if result.code != "replace_cap":
		metrics.queue_alert("duck_unusable", company, f"code={result.code}")
	if result.action is None:
		return
	if result.action.kind == "identity_rebuild":
		jobs.enqueue_identity_rebuild(company, result.action.arg)
	elif result.action.kind == "alert":
		alert_company = "" if result.action.arg == "duck_lease_full" else company
		metrics.queue_alert(result.action.arg, alert_company, f"code={result.code}")


def _log_read_error(company, exc):
	metrics.queue_alert("duck_read_error", company, "DuckDB read failed")
	try:
		trace = "".join(format_list(extract_tb(exc.__traceback__)))
		frappe.logger("payment_calendar").warning(
			"DuckDB read failed class=%s\n%s", type(exc).__name__, trace
		)
	except OSError:
		# The alert still records the failure if the log file cannot be opened.
		pass


def _replace_cap(company):
	metrics.queue_alert("duck_replace_cap", company, "DuckDB correction reached its bound")
	return DuckMiss("replace_cap")


def _correction_count(company, side, basis, names, meter):
	if not names:
		return 0
	doctype = INVOICE_DOCTYPE[side]
	ranges = (f"FROM `tab{doctype}` FORCE INDEX (PRIMARY) WHERE name IN %(names)s",)
	if basis == "due":
		hint = sql_hints.index_for(company, "Payment Schedule", "parent")
		if not hint.strip():
			return None
		ranges += (f"FROM `tabPayment Schedule`{hint}WHERE parent IN %(names)s",)

	# Count the index ranges before the live filters, including schedules with another parenttype.
	total = 0
	for chunk in month_book._name_chunks(names):
		for index_range in ranges:
			# Earlier count passes also need room for their later correction reads.
			limit = min(meter.count_limit(CORRECTION_ROWS_MAX), (meter.left - total) // 2)
			if not limit:
				return None
			try:
				[(count,)] = month_book._select(
					f"SELECT COUNT(*) FROM (SELECT 1 {index_range} LIMIT %(limit)s) AS examined",
					{"names": tuple(chunk), "limit": limit},
				)
			except TIMEOUTS:
				raise
			except Exception as exc:
				if _statement_timeout(exc):
					meter.try_charge(limit)
					return None
				raise
			if not meter.try_charge(count) or count == limit:
				return None
			total += count
	return total


def _correction(company, side, basis, start, end, names, window, state):
	if basis == "posting":
		return month_book.posting_days(company, side, start, end, names=names)
	return due_book.due_days(company, side, start, end, window, state, names=names)


def _merge_days(days, live):
	for day, value in live.items():
		if day in days:
			old = days[day]
			value = BookSums(
				old.count + value.count,
				nadd(old.net, value.net),
				nadd(old.grand, value.grand),
				nadd(old.total, value.total),
			)
		days[day] = value


def _statement_timeout(exc):
	return isinstance(exc, frappe.QueryTimeoutError) or frappe.db.is_statement_timeout(exc)


def _file_part(basis):
	column = _DATE_COLUMNS[basis]
	opening = "AND NOT book.is_opening" if basis == "posting" else ""
	return f"""
		SELECT book.side, ? AS basis, book.{column} AS book_day, COUNT(*),
			COALESCE(SUM(n), 0), COALESCE(SUM(g), 0), COALESCE(SUM(t), 0),
			COALESCE(SUM(CAST(n != ROUND(n, ?) AS INTEGER)), 0)
			+ COALESCE(SUM(CAST(g != ROUND(g, ?) AS INTEGER)), 0)
			+ COALESCE(SUM(CAST(t != ROUND(t, ?) AS INTEGER)), 0)
		FROM main.{basis} book
		ANTI JOIN c ON book.side = c.side AND book.voucher = c.voucher
		WHERE book.side IN (SELECT unnest(?::VARCHAR[]))
			AND book.{column} >= ? AND book.{column} < ? {opening}
		GROUP BY book.side, book.{column}
	"""
