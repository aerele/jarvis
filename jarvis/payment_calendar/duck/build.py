"""Build and publish a DuckDB totals pair while the previous pair can serve."""

import errno
import json
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import date, timedelta
from secrets import token_hex
from time import monotonic, sleep, time

import frappe
from frappe.utils import now_datetime
from redis.exceptions import RedisError

from jarvis.payment_calendar import read_log
from jarvis.payment_calendar.duck import content, files, gate, jobs, source
from jarvis.payment_calendar.duck.constants import (
	AUTO_REASONS,
	AUTO_REBUILDS_PER_DAY,
	BATCH_VOUCHERS,
	BUILD_FAIL_BACKOFF,
	BUILD_RECOVERIES_MAX,
	BUILD_SLICE_S,
	BUILD_STALE,
	FLIP_BACKOFF_S,
	HEARTBEAT_EVERY_S,
	MANUAL_REASON,
	SITE_BUILDS,
	WRITER_RETRY_FOR_S,
)
from jarvis.payment_calendar.duck.lock import duck_lock
from jarvis.payment_calendar.duck.meter import RowMeter
from jarvis.payment_calendar.errors import TIMEOUTS
from jarvis.payment_calendar.open_index import bench_slots, keys, metrics, rebuild_reads, state
from jarvis.payment_calendar.open_index import jobs as index_jobs
from jarvis.payment_calendar.open_index.constants import INVOICE_DOCTYPE, SIDES, STATE_TABLE
from jarvis.payment_calendar.open_index.lock import LockLost, WriterBusy, site_lock, writer_lock
from jarvis.payment_calendar.v2 import switches

_SITE_LOCK = "pcal2_duck_build"
_BENCH_KIND = "duck"
_BUILDING = ("building", "verifying")
_NAMES = ("duck_file_a", "duck_file_b", "duck_build_file", "duck_build_file2")
_IDENTITY_FIELDS = ("format", "token", "settings_fp", "p")
_CANDIDATE = {
	"duck_build_status": "none",
	"duck_build_file": None,
	"duck_build_file2": None,
	"duck_build_id": None,
	"duck_build_nonce": None,
	"duck_build_wm": None,
	"duck_build_heartbeat": None,
	"duck_build_progress": None,
	"duck_build_recoveries": 0,
	"duck_build_format": None,
	"duck_build_token": None,
	"duck_build_settings_fp": None,
	"duck_build_p": 0,
}
_CLAIM_FIELDS = (*_CANDIDATE, "duck_build_failed_at", "duck_auto_day", "duck_auto_count", "cache_token")
_WAIT_BACKOFF = (0, *FLIP_BACKOFF_S)


class PendingWrites(RuntimeError):
	"""A caller must commit its own writes before it starts a build."""


def alive(company: str, row: state.IndexState, now) -> bool:
	"""Check the heartbeat, parity lease and pending build job, including dispatch."""
	if row.duck_build_status not in _BUILDING:
		return False
	stamp = row.duck_build_heartbeat
	if stamp is not None and stamp > now - BUILD_STALE:
		return True
	build_id = row.duck_build_id
	if not build_id:
		return False
	try:
		value = frappe.cache.execute_command("GET", keys.key(company, "duck_parity_alive"))
		if value in (build_id, build_id.encode()):
			return True
		job_id = jobs.pending_build_job_id(company, build_id)
		if not job_id:
			return False
		status = index_jobs.chain_job_status(job_id)
		return status in index_jobs.ACTIVE_CHAIN_STATUSES or (
			status is None and jobs.pending_build_job_in_grace(company, job_id)
		)
	except RedisError:
		return True


def start_build(company, reason, *, restore_nonce=None, rebuild_fp=None) -> str:
	if frappe.db.transaction_writes or frappe.db.after_commit._functions:
		raise PendingWrites("Commit the current transaction before starting a DuckDB build.")
	if reason not in AUTO_REASONS and reason != MANUAL_REASON:
		raise ValueError("Invalid DuckDB build reason.")

	with _job_transaction():
		if not _can_write():
			return "stopped"
		row = _committed(company)
		if row is None:
			return "stopped"
		if row.duck_build_status in _BUILDING:
			if alive(company, row, now_datetime()):
				return "running"
			result = recover_if_stale(company, row)
			if result in ("resumed", "running", "busy"):
				return result
			row = _committed(company)
			if row is None:
				return "stopped"
		if reason in AUTO_REASONS:
			result = _automatic_limit(company, row, now_datetime())
			if result:
				return result

		try:
			with site_lock(_SITE_LOCK):
				row = _committed(company)
				if row is None:
					return "stopped"
				now = now_datetime()
				if row.duck_build_status in _BUILDING:
					return "running" if alive(company, row, now) else "busy"
				if reason in AUTO_REASONS:
					result = _automatic_limit(company, row, now)
					if result:
						return result
				if _site_full(company, now):
					return "busy"
				if gate.stopped():
					return "stopped"
				slot = bench_slots.claim(company, _BENCH_KIND)
				if slot is None:
					return "busy"
				build_id = None
				try:
					if not files.free_ok(row.duck_bytes or 0, row.duck_published_bytes or 0):
						_low_disk(company)
						return "stopped"
					build_id = _claim(company, row, reason, now, restore_nonce, rebuild_fp, slot)
				finally:
					if build_id is None:
						slot.release()
		except (WriterBusy, bench_slots.SlotLost):
			return "busy"
		except TIMEOUTS:
			raise
		except Exception as exc:
			if _no_space(exc):
				_low_disk(company)
				return "stopped"
			if gate.stopped():
				return "stopped"
			raise
		if build_id is None:
			return "stopped" if gate.stopped() else "busy"
		jobs.enqueue_build_slice(company, build_id)
		return "started"


def recover_if_stale(company, row) -> str | None:
	"""Resume a dead candidate under the same site limit as a new build."""
	with _job_transaction():
		if not _can_write():
			return None
		if row is None or row.duck_build_status not in _BUILDING:
			return None
		if alive(company, row, now_datetime()):
			return "running"
		if (row.duck_build_recoveries or 0) >= BUILD_RECOVERIES_MAX and not switches.chain_stopped(
			company, _BENCH_KIND, row.duck_build_id
		):
			return _fail_stale(company, row)

		try:
			with site_lock(_SITE_LOCK):
				current = _committed(company)
				if not _same_target(current, row):
					return None
				now = now_datetime()
				if alive(company, current, now):
					return "running"
				if (
					current.duck_build_recoveries or 0
				) >= BUILD_RECOVERIES_MAX and not switches.chain_stopped(
					company, _BENCH_KIND, current.duck_build_id
				):
					return _fail_stale(company, current)
				if _site_full(company, now):
					return "busy"
				if current.duck_build_status == "building":
					result = _recover_slice(company, current)
				else:
					result = _record_recovery(company, current)
				if result != "resumed":
					return result
		except (WriterBusy, bench_slots.SlotLost):
			return "busy"

		recovery = (current.duck_build_recoveries or 0) + 1
		if current.duck_build_status == "building":
			jobs.enqueue_build_slice(company, current.duck_build_id, recovery=recovery)
		else:
			_enqueue_parity(company, current, current.duck_build_nonce, recovery=recovery)
		return "resumed"


def run_build_slice(company, build_id):
	start = monotonic()
	meter = RowMeter(None)
	outcome = "error"
	with _job_transaction():
		try:
			outcome = _run_slice(company, build_id, start, meter)
		finally:
			# `outcome == "stopped"` also covers `gate.stopped()`; tag the maintenance cause only.
			extra = {"reason": "maintenance"} if outcome == "stopped" and switches.maintenance_on() else {}
			metrics.metrics_line(
				"duck_build_slice",
				company,
				rows=meter.spent,
				ms=int((monotonic() - start) * 1000),
				outcome=outcome,
				**extra,
			)
	return outcome


def publish(company, build_id, checked_nonce, *, delay_s=0, retry_until=None) -> str:
	"""Copy the verified candidate and publish its slots in one state write."""
	if retry_until is None:
		retry_until = time() + WRITER_RETRY_FOR_S
	if delay_s and not gate.stopped():
		sleep(delay_s)
	with _job_transaction():
		# The candidate must record low disk even below the site-wide write threshold.
		if gate.stopped() or not gate.site_ok()[0]:
			return "superseded"
		row = _committed(company)
		if not _verifying(row, build_id, checked_nonce):
			return "superseded"
		if time() >= retry_until:
			return _publish_retry_expired(company)
		slot = bench_slots.claim(company, _BENCH_KIND)
		if slot is None:
			return "busy"
		current = gate.identity(company, row)
		try:
			with slot.keep_alive() as check_slot:
				if _captured_identity(row) == _identity_values(current):
					outcome, changed = _copy_and_publish(company, row, current.company_digest, check_slot)
				else:
					check_slot()
					outcome = _fail_publish(company, row, "identity_changed")
					changed = current if outcome == "failed" else None
		except bench_slots.SlotLost:
			return "busy"
		except WriterBusy:
			if gate.stopped():
				return "superseded"
			if time() >= retry_until:
				return _publish_retry_expired(company)
			jobs.enqueue_publish(
				company,
				build_id,
				checked_nonce,
				delay_s=jobs.WRITER_RETRY_DELAY_S,
				retry_until=retry_until,
			)
			return "retry"
		if changed is not None:
			_restart_after_identity_change(company, changed)
		return outcome


def _publish_retry_expired(company):
	bench_slots.release(company, _BENCH_KIND)
	metrics.queue_alert("duck_publish_retry_expired", company, "publish writer retry expired")
	return "retry_expired"


def _claim(company, row, reason, now, restore_nonce, rebuild_fp, slot):
	identity = gate.identity(company, row)
	wm = source.turn_watermark()
	build_id, name1, name2 = token_hex(16), files.new_name(), files.new_name()
	meta = {
		**dict(zip(_IDENTITY_FIELDS, _identity_values(identity), strict=True)),
		"build_id": build_id,
		"file_id": name1,
		"company_digest": identity.company_digest,
		"wm": wm,
		"build_cursor": None,
	}
	fields = {
		**_CANDIDATE,
		**{f"duck_build_{field}": getattr(identity, field) for field in _IDENTITY_FIELDS},
		"duck_build_file": name1,
		"duck_build_file2": name2,
		"duck_build_id": build_id,
		"duck_build_status": "building",
		"duck_build_wm": wm,
		"duck_reason": reason,
	}
	if reason in AUTO_REASONS:
		fields.update(duck_auto_day=now.date(), duck_auto_count=_daily_count(row, now) + 1)
	if restore_nonce is not None:
		fields["duck_restore_nonce"] = restore_nonce
	if rebuild_fp is not None:
		fields["duck_rebuild_fp"] = rebuild_fp

	def begin(_):
		if not slot.renew():
			raise bench_slots.SlotLost
		return {**fields, "duck_build_heartbeat": now_datetime()}

	with duck_lock(name1):
		try:
			if gate.stopped():
				return None
			files.create(name1, meta)
		except FileExistsError:
			return None
		claimed = False
		try:
			claimed = _save(company, lambda current: _same_fields(current, row, _CLAIM_FIELDS), begin)
			return build_id if claimed else None
		finally:
			if not claimed:
				_delete_if_unreferenced(name1)


def _site_full(company, now):
	rows = frappe.db.sql(
		f"SELECT company, duck_build_status, duck_build_heartbeat, duck_build_id FROM `{STATE_TABLE}` "
		"WHERE company != %s AND duck_build_status IN %s",
		(company, _BUILDING),
		as_dict=True,
	)
	return sum(alive(row.company, row, now) for row in rows) >= SITE_BUILDS


def _automatic_limit(company, row, now):
	if row.duck_build_failed_at is not None and now - row.duck_build_failed_at < BUILD_FAIL_BACKOFF:
		return "refused"
	if _daily_count(row, now) < AUTO_REBUILDS_PER_DAY:
		return None
	if row.duck_reason == "rebuild_cap" and row.duck_pair_status != "ready":
		return "capped"
	fields = {"duck_reason": "rebuild_cap"}
	if row.duck_pair_status == "ready":
		fields["duck_pair_status"] = "unusable"
	columns = (*_CLAIM_FIELDS, "duck_pair_id", "duck_pair_status")
	try:
		if not _save(company, lambda current: _same_fields(current, row, columns), fields):
			return "busy"
	except WriterBusy:
		return "busy"
	metrics.queue_alert("duck_rebuild_cap", company, "automatic build limit reached")
	return "capped"


def _daily_count(row, now):
	return (row.duck_auto_count or 0) if row.duck_auto_day == now.date() else 0


def _fail_stale(company, row):
	try:
		if _save(
			company,
			lambda current: _still_stale(company, current, row)
			and not switches.chain_stopped(company, _BENCH_KIND, row.duck_build_id),
			_failure("build_stale", backoff=True),
		):
			metrics.queue_alert("duck_build_failed", company, "build recovery limit reached")
			return "failed"
	except WriterBusy:
		return "busy"
	return None


def _recover_slice(company, row):
	entered = False
	try:
		with duck_lock(row.duck_build_file):
			entered = True
			current = _committed(company)
			if not _same_target(current, row):
				return None
			if alive(company, current, now_datetime()):
				return "running"
			if gate.stopped():
				return None
			try:
				with files.connect(current.duck_build_file, writer=False) as conn:
					matches = _matches_file(files.read_meta(conn), current, read_log.company_digest(company))
			except TIMEOUTS:
				raise
			except Exception as exc:
				if files.classify(exc) == "lock":
					return "running"
				if not _lost_file(exc):
					raise
				matches = False
			if not matches:
				_save(company, lambda latest: _still_stale(company, latest, current), _failure("build_lost"))
				return None
			return _record_recovery(company, current)
	except WriterBusy:
		return "busy" if entered else "running"


def _record_recovery(company, row):
	stopped = capped = saved = False

	def fields(current):
		nonlocal stopped, capped
		if not bench_slots.claim(company, _BENCH_KIND):
			raise bench_slots.SlotLost
		stopped = switches.consume_chain_stopped(company, _BENCH_KIND, row.duck_build_id)
		recoveries = current.duck_build_recoveries or 0
		capped = recoveries >= BUILD_RECOVERIES_MAX and not stopped
		if capped:
			return _failure("build_stale", backoff=True)
		return {
			"duck_build_recoveries": recoveries + int(not stopped),
			"duck_build_heartbeat": now_datetime(),
		}

	try:
		saved = _save(company, lambda current: _still_stale(company, current, row), fields)
	finally:
		if stopped and not saved:
			switches.mark_chain_stopped(company, _BENCH_KIND, row.duck_build_id)
	if not saved:
		return None
	if capped:
		metrics.queue_alert("duck_build_failed", company, "build recovery limit reached")
		return "failed"
	return "resumed"


def _still_stale(company, current, expected):
	fields = ("duck_build_heartbeat", "duck_build_recoveries")
	return (
		_same_target(current, expected)
		and _same_fields(current, expected, fields)
		and not alive(company, current, now_datetime())
	)


def _run_slice(company, build_id, started, meter):
	if not _can_write():
		return "stopped"
	row = _committed(company)
	if not _building(row, build_id):
		return "superseded"
	name = row.duck_build_file
	deadline = started + BUILD_SLICE_S
	try:
		with duck_lock(name):
			current = _committed(company)
			if not _same_target(current, row):
				return "superseded"
			slot = bench_slots.claim(company, _BENCH_KIND)
			if slot is None:
				return "busy"
			with slot.keep_alive() as check_slot:
				outcome, nonce = _slice_locked(company, current, deadline, meter, check_slot)
	except (WriterBusy, bench_slots.SlotLost):
		return "busy"

	if outcome == "continue":
		jobs.enqueue_build_slice(company, build_id, continuation=True)
	elif outcome == "verifying":
		_enqueue_parity(company, current, nonce)
	return outcome


def _slice_locked(company, row, deadline, meter, check_slot):
	if gate.stopped():
		return "stopped", None
	name = row.duck_build_file
	try:
		with files.connect(name, writer=True) as conn:
			meta = files.read_meta(conn)
			digest = read_log.company_digest(company)
			if not _matches_file(meta, row, digest):
				raise files.MissingFile("DuckDB build metadata does not match.")
			slice_work = _BuildSlice(company, row, conn, deadline, meter, check_slot)
			outcome, nonce = slice_work.load(meta)
	except (bench_slots.SlotLost, *TIMEOUTS):
		raise
	except Exception as exc:
		if gate.stopped() and not _no_space(exc):
			return "stopped", None
		return _slice_error(company, row, exc), None

	if gate.stopped():
		return "stopped", None
	if outcome == "continue":
		if _heartbeat(company, row, slice_work.progress(), check_slot) is False:
			return "superseded", None
	elif outcome == "done":
		outcome = _mark_verifying(company, row, nonce, slice_work.progress(), deadline, check_slot)
	return outcome, nonce


def _slice_error(company, row, exc):
	if isinstance(exc, source.DuplicateScheduleIndex):
		if _save(company, lambda current: _same_target(current, row), _failure(exc.reason, backoff=True)):
			metrics.queue_alert("duck_build_failed", company, exc.reason)
			return "failed"
		return "superseded"
	if files.classify(exc) == "lock":
		return "busy"
	if _no_space(exc):
		_low_disk(company)
		if _save(company, lambda current: _same_target(current, row), _failure("low_disk", backoff=True)):
			files.delete_family(row.duck_build_file)
			return "failed"
		return "superseded"
	if _lost_file(exc):
		if _save(company, lambda current: _same_target(current, row), _failure("build_lost")):
			metrics.queue_alert("duck_build_failed", company, "build file lost")
			return "failed"
		return "superseded"
	metrics.queue_alert("duck_read_error", company, "build batch failed")
	return "error"


def _mark_verifying(company, row, nonce, progress, deadline, check_slot):
	fields = {**progress, "duck_build_status": "verifying", "duck_build_nonce": nonce}
	for delay in _WAIT_BACKOFF:
		if delay:
			if monotonic() + delay >= deadline:
				break
			sleep(delay)
		if gate.stopped() or switches.stop_for_maintenance(company, _BENCH_KIND, row.duck_build_id):
			return "stopped"
		updated = _heartbeat(company, row, fields, check_slot)
		if updated is not None:
			return "verifying" if updated else "superseded"
	return "busy"


def _heartbeat(company, row, fields, check_slot):
	def heartbeat(_):
		check_slot()
		return {**fields, "duck_build_heartbeat": now_datetime()}

	try:
		return _save(company, lambda current: _same_target(current, row), heartbeat)
	except WriterBusy:
		check_slot()
		return None


def _enqueue_parity(company, row, nonce, *, recovery=0):
	jobs.enqueue_parity(
		company,
		"candidate",
		name=row.duck_build_file,
		nonce=nonce,
		build_id=row.duck_build_id,
		recovery=recovery,
	)


def _replace_batch(conn, side, names, invoices, p, cursor):
	due_rows, posting_rows = [], []
	for header, terms in invoices:
		due, posting = content.invoice_rows(header, terms, p)
		due_rows.extend(due)
		posting_rows.append(posting)
	with _file_transaction(conn):
		if names:
			for table in ("due", "posting"):
				conn.execute(
					f"DELETE FROM {table} WHERE side = ? AND voucher IN (SELECT unnest(?::VARCHAR[]))",
					[side, names],
				)
		_insert_rows(conn, "due", due_rows, _DUE_TYPES)
		_insert_rows(conn, "posting", posting_rows, _POSTING_TYPES)
		files.write_meta(conn, {"build_cursor": cursor})


_MONEY_TYPES = ("DECIMAL(38,9)",) * 3
_POSTING_TYPES = ("VARCHAR", "VARCHAR", "DATE", *_MONEY_TYPES, "BOOLEAN", "BOOLEAN")
_DUE_TYPES = (*_POSTING_TYPES[:3], "DATE", "INTEGER", *_POSTING_TYPES[3:])


def _insert_rows(conn, table, rows, types):
	if not rows:
		return
	select = ", ".join(f"unnest(?::{sql_type}[])" for sql_type in types)
	# Bind text for money vectors to avoid DuckDB inferring a narrower Decimal type from the input.
	values = [
		[str(value) for value in column] if sql_type in _MONEY_TYPES else list(column)
		for column, sql_type in zip(zip(*rows, strict=True), types, strict=True)
	]
	conn.execute(f"INSERT INTO {table} SELECT {select}", values)


@dataclass
class _Cursor:
	month: date | None
	first: date | None
	side: int = 0
	after: tuple[date, str] | None = None
	months_done: int = 0

	@classmethod
	def load(cls, cursor, company, meter):
		if cursor is not None:
			data = json.loads(cursor)
			for key in ("month", "first"):
				if data[key] is not None:
					data[key] = date.fromisoformat(data[key])
			if data["after"] is not None:
				day, name = data["after"]
				data["after"] = (date.fromisoformat(day), name)
			return cls(**data)
		ranges = [rebuild_reads.posting_range(company, doctype) for doctype in INVOICE_DOCTYPE.values()]
		meter.try_charge(len(ranges))
		first = min((low for low, _ in ranges if low is not None), default=None)
		last = max((high for _, high in ranges if high is not None), default=None)
		return cls(last.replace(day=1) if last else None, first.replace(day=1) if first else None)

	def advance(self):
		self.after = None
		self.side += 1
		if self.side == len(SIDES):
			self.side = 0
			self.months_done += 1
			self.month = (self.month - timedelta(days=1)).replace(day=1) if self.month > self.first else None

	def dump(self):
		return json.dumps(vars(self), default=str)


class _BuildSlice:
	def __init__(self, company, row, conn, deadline, meter, check_slot):
		self.company = company
		self.row = row
		self.conn = conn
		self.deadline = deadline
		self.meter = meter
		self.check_slot = check_slot
		self.progressed = False
		self.heartbeat_at = monotonic()
		self.recovered = bool(row.duck_build_recoveries)

	def load(self, meta):
		self.cursor = _Cursor.load(meta.get("build_cursor"), self.company, self.meter)
		while self.cursor.month is not None:
			if gate.stopped():
				return "stopped", None
			self._batch()
			self.check_slot(renew=False)
			self.progressed = True
			# Record the first progress after recovery before a stop can end the slice.
			if self.recovered or monotonic() >= self.heartbeat_at + HEARTBEAT_EVERY_S:
				if _heartbeat(self.company, self.row, self.progress(), self.check_slot) is False:
					return "superseded", None
				self.heartbeat_at = monotonic()
				self.recovered = False
			if switches.stop_for_maintenance(self.company, _BENCH_KIND, self.row.duck_build_id):
				return "stopped", None
			if monotonic() >= self.deadline and self.cursor.month is not None:
				return "continue", None
		if gate.stopped():
			return "stopped", None
		if meta.get("state") == "clean" and meta.get("nonce"):
			return "done", meta["nonce"]
		nonce = token_hex(16)
		with _file_transaction(self.conn):
			files.write_meta(
				self.conn,
				{
					"state": "clean",
					"nonce": nonce,
					"wm": self.row.duck_build_wm,
					"build_cursor": self.cursor.dump(),
				},
			)
		return "done", nonce

	def progress(self):
		if not self.progressed:
			return {}
		return {
			"duck_build_progress": {"phase": "load", "months_done": self.cursor.months_done},
			"duck_build_recoveries": 0,
		}

	def _batch(self):
		side = SIDES[self.cursor.side]
		month = self.cursor.month
		end = (month.replace(day=28) + timedelta(days=4)).replace(day=1)
		names = source.names_in_range(self.company, side, month, end, self.cursor.after, BATCH_VOUCHERS)
		self.meter.try_charge(len(names))
		invoices = source.invoices(self.company, side, names, meter=self.meter)
		if len(names) == BATCH_VOUCHERS:
			day = source.last_posting_date(self.company, side, names[-1], self.meter)
			self.cursor.after = day, names[-1]
		else:
			self.cursor.advance()
		frappe.db.rollback()
		_replace_batch(self.conn, side, names, invoices, self.row.duck_build_p, self.cursor.dump())


def _copy_and_publish(company, row, digest, check_slot):
	name1, name2 = row.duck_build_file, row.duck_build_file2
	try:
		size = files.size(name1)
	except files.MissingFile:
		return _fail_publish(company, row, "build_lost"), None
	if not files.free_ok(row.duck_bytes or 0, size):
		_low_disk(company)
		return _fail_publish(company, row, "low_disk", backoff=True), None
	with duck_lock(name2):
		current = _committed(company)
		if not _same_target(current, row) or gate.stopped():
			return "superseded", None
		try:
			files.copy(name1, name2)
			check_slot()
			if gate.stopped():
				return "superseded", None
			with files.connect(name2, writer=True) as conn:
				meta = files.read_meta(conn)
				if not _matches_file(meta, row, digest) or meta.get("nonce") != row.duck_build_nonce:
					raise files.MissingFile("The copied DuckDB candidate does not match.")
				if meta.get("state") != "clean":
					raise files.MissingFile("The copied DuckDB candidate is not clean.")
				with _file_transaction(conn):
					files.write_meta(conn, {"file_id": name2})
		except (bench_slots.SlotLost, *TIMEOUTS):
			raise
		except Exception as exc:
			if _no_space(exc):
				_low_disk(company)
				outcome = _fail_publish(company, row, "low_disk", backoff=True)
			elif _lost_file(exc):
				outcome = _fail_publish(company, row, "build_lost")
			else:
				raise
			_delete_if_unreferenced(name2)
			return outcome, None

		outcome, changed = _publish_pair(company, row, size + files.size(name2), check_slot)
		if outcome == "published":
			with suppress(RedisError):
				frappe.cache.execute_command("DEL", keys.key(company, "duck_flip_misses"))
		else:
			_delete_if_unreferenced(name2)
		return outcome, changed


def _publish_pair(company, row, size, check_slot):
	changed = None

	def fields(current):
		nonlocal changed
		check_slot()
		identity = gate.identity(company, current)
		if _captured_identity(row) != _identity_values(identity):
			changed = identity
			return _failure("identity_changed")
		return {
			**_CANDIDATE,
			**{f"duck_{key}": getattr(row, f"duck_build_{key}") for key in _IDENTITY_FIELDS},
			"duck_file_a": row.duck_build_file,
			"duck_file_b": row.duck_build_file2,
			"duck_wm_a": row.duck_build_wm,
			"duck_wm_b": row.duck_build_wm,
			"duck_nonce_a": row.duck_build_nonce,
			"duck_nonce_b": row.duck_build_nonce,
			"duck_active": "a",
			"duck_pair_status": "ready",
			"duck_pair_id": row.duck_build_id,
			"duck_caught_up_at": now_datetime(),
			"duck_bytes": size,
			"duck_published_bytes": size,
			"duck_build_failed_at": None,
			"duck_reason": None,
		}

	if not _retry_writer(
		lambda: not gate.stopped() and _save(company, lambda current: _same_target(current, row), fields)
	):
		return "superseded", None
	return ("failed", changed) if changed is not None else ("published", None)


def _fail_publish(company, row, reason, *, backoff=False):
	def save_failure():
		return not gate.stopped() and _save(
			company, lambda current: _same_target(current, row), lambda _: _failure(reason, backoff=backoff)
		)

	if _retry_writer(save_failure):
		return "failed"
	return "superseded"


def _restart_after_identity_change(company, identity):
	metrics.flush_alerts()
	start_build(company, "identity_changed", rebuild_fp=identity.fp)


def _retry_writer(write):
	for delay in FLIP_BACKOFF_S:
		try:
			return write()
		except WriterBusy:
			sleep(delay)
	return write()


def _delete_if_unreferenced(name):
	frappe.db.rollback()
	columns = " OR ".join(f"`{column}` = %s" for column in _NAMES)
	try:
		if not frappe.db.sql(  # nosemgrep: frappe-sql-format-injection -- STATE_TABLE and _NAMES are constants, file name is bound
			f"SELECT name FROM `{STATE_TABLE}` WHERE {columns} LIMIT 1", (name,) * len(_NAMES)
		):
			files.delete_family(name)
	finally:
		frappe.db.rollback()


def _matches_file(meta, row, digest):
	return (
		meta.get("build_id") == row.duck_build_id
		and meta.get("file_id") == row.duck_build_file
		and meta.get("company_digest") == digest
		and tuple(meta.get(key) for key in _IDENTITY_FIELDS)
		== tuple(str(value) for value in _captured_identity(row))
		and row.duck_build_wm is not None
		and meta.get("wm") == row.duck_build_wm.isoformat(timespec="microseconds")
	)


def _captured_identity(row):
	return tuple(getattr(row, f"duck_build_{field}") for field in _IDENTITY_FIELDS)


def _identity_values(identity):
	return tuple(getattr(identity, field) for field in _IDENTITY_FIELDS)


def _same_fields(current, expected, columns):
	return current is not None and all(getattr(current, col) == getattr(expected, col) for col in columns)


def _same_target(current, expected):
	return _same_fields(
		current,
		expected,
		("duck_build_id", "duck_build_status", "duck_build_nonce", "duck_build_file", "duck_build_file2"),
	)


def _building(row, build_id):
	return row is not None and row.duck_build_status == "building" and row.duck_build_id == build_id


def _verifying(row, build_id, nonce):
	return (
		row is not None
		and row.duck_build_status == "verifying"
		and row.duck_build_id == build_id
		and bool(nonce)
		and row.duck_build_nonce == nonce
	)


def _failure(reason, *, backoff=False):
	fields = {**_CANDIDATE, "duck_build_status": "failed", "duck_reason": reason}
	if backoff:
		fields["duck_build_failed_at"] = now_datetime()
	return fields


def _save(company, matches, fields):
	try:
		with writer_lock(company) as grant:
			frappe.db.rollback()
			row = state.begin_write(grant)
			if not matches(row):
				return False
			values = fields(row) if callable(fields) else fields
			finished = (
				row.duck_build_status in _BUILDING
				and values.get("duck_build_status", row.duck_build_status) not in _BUILDING
			)
			state.save(grant, row, values)
			frappe.db.commit()  # nosemgrep: frappe-manual-commit -- save DuckDB build state before releasing the bench slot
			if finished:
				bench_slots.release(company, _BENCH_KIND)
			return True
	except LockLost:
		return False
	finally:
		frappe.db.rollback()


def _committed(company):
	frappe.db.rollback()
	return state.get(company)


def _can_write():
	return not gate.stopped() and gate.site_ok(write=True)[0]


def _low_disk(company):
	metrics.queue_alert("duck_low_disk", company, "insufficient space for DuckDB build")


def _no_space(exc):
	return (isinstance(exc, OSError) and exc.errno == errno.ENOSPC) or (
		type(exc).__name__ == "IOException"
		and ("no space" in str(exc).lower() or "disk full" in str(exc).lower())
	)


def _lost_file(exc):
	return isinstance(exc, (files.UnsafePath, FileNotFoundError)) or files.classify(exc) == "unreadable"


@contextmanager
def _job_transaction():
	try:
		yield
	finally:
		frappe.db.rollback()
		metrics.flush_alerts()


@contextmanager
def _file_transaction(conn):
	conn.execute("BEGIN TRANSACTION")
	try:
		yield
		conn.execute("COMMIT")
	except BaseException:
		with suppress(Exception):
			conn.execute("ROLLBACK")
		raise
