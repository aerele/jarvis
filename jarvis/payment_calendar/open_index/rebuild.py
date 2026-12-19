"""Full rebuild of the open-item index, part 1: start, phase 1, phase 2, site slot (design 4.2, 4.4, E-o; plan T11).

A rebuild fills a NEW build (`building_version`) while the current build keeps serving and the delta keeps
it fresh. The steps, kept in `rebuild_checkpoint.phase`:

- `slot`     only a large rebuild: claim the site-wide slot (one large rebuild at a time).
- `hist`     phase 1a: lag histogram of the K-44 terms, per side, by posting month.
- `outliers` phase 1b: the window per side (`choose_window`), then the Outlier Term rows of the building build.
             The window columns and `building_window_set` are written in the LAST unit of this phase, so a
             reader never sees a window without its outlier rows (A3).
- `invoices` phase 2a: every invoice, by primary-key pages, per side.
- `others`   phase 2b: every other voucher, found by its own ledger rows (keyset).
- `replay`   the next step is `rebuild_flip` (replay, flip, janitor): a slice that STARTS in this phase runs it.

One unit of work = one writer-lock tenure = one transaction that holds a chunk and its checkpoint, so a killed
worker resumes from the last commit and never leaves half a chunk (the lock is taken per chunk, so deltas run
between chunks). A slice runs units for `REBUILD_SLICE_S`, then queues the next slice. Chunks hold whole
vouchers: `voucher_build.closure` adds the vouchers a credit note or return folds onto, and what does not fit
goes to `carry` for the next chunk (BN-18).

An empty side (no K-44 term) is ready without a window (BN-15): `building_window_set` = 1 and its two window
columns hold `EMPTY_SIDE` = (1, 0), a pair no real window has (lmin <= lmax). The columns are Int, which Frappe
makes NOT NULL, so NULL cannot say "no window". `choose_window` is never called for an empty side.
"""

import time
from datetime import datetime, timedelta

import frappe
from frappe.utils import add_months, get_datetime, getdate, now_datetime

from jarvis.payment_calendar import guard
from jarvis.payment_calendar.errors import TIMEOUTS
from jarvis.payment_calendar.open_index import (
	bench_slots,
	change_sources,
	jobs,
	metrics,
	state,
	voucher_build,
	writer,
)
from jarvis.payment_calendar.open_index import (
	rebuild_reads as reads,
)
from jarvis.payment_calendar.open_index.constants import (
	BACKLOG_AFTER,
	INDEX_FORMAT,
	INVOICE_DOCTYPE,
	LARGE_REBUILD_ROWS,
	REBUILD_SLICE_S,
	RESUME_RETRY_AFTER,
	SIDES,
	STATE_TABLE,
)
from jarvis.payment_calendar.open_index.lock import LockLost, WriterBusy, site_lock, writer_lock
from jarvis.payment_calendar.open_index.rebuild_flip import (
	FLIPPED,
	janitor,
	janitor_company,
	replay_slice,
	sweep_orphans,
)
from jarvis.payment_calendar.open_index.rebuild_reads import (
	EMPTY_SIDE,
)
from jarvis.payment_calendar.open_index.voucher_build import BuildResult
from jarvis.payment_calendar.v2 import switches

REASONS = ("first_fill", "format", "timezone", "precision", "threshold", "side_first_invoice", "periodic")
CONTINUE, BUSY, WAITING = "continue", "busy", "waiting_slot"
STALE, LOST, REPLAY, FAILED = "stale", "lost", "replay", "failed"
STOPPED = "stopped"  # maintenance mode: the slice ends after its unit; the scheduler resumes it

RESUME_CAP = 3  # automatic resumes of one build before the chain is left to the operator
SLOT_LOCK = "large_rebuild"
SLOT_STALE_S = 2 * REBUILD_SLICE_S
SLOT_RETRY_S = 5  # Legacy oracle fixtures still patch this value.
_BENCH_KIND = "index"
_PENDING_UNCHECKED = object()
_PARKED_SQL = "COALESCE(JSON_VALUE(rebuild_checkpoint, '$.parked_at'), '') <> ''"


# -- public API -------------------------------------------------------------------------------


def start_rebuild(company: str, reason: str, *, lock=None) -> int | None:
	"""Start a rebuild of `company`; return the new `building_version`, or None when nothing was started.

	None: a rebuild is already building (no-op), the lock is busy, or there is no state to rebuild (only
	`first_fill` creates one). The start records the start watermark of every source (A4), before any phase
	reads, and queues the first slice. It COMMITS the transaction it runs in.

	`lock` is a writer lock the caller already holds (a delta that decided on a threshold rebuild): no second
	grant is made, and the caller's transaction is committed with the start.
	"""
	if reason not in REASONS:
		raise ValueError(f"unknown rebuild reason {reason!r}")
	if lock is not None:
		return _start(lock, company, reason)
	if reason == "first_fill":
		state.create(company)  # False for a company that is no Company document (SEC-m3)
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- make the new state row visible to the lock connection
	if state.get(company) is None:
		return None  # a company that is gone gets no rebuild, and no alert
	try:
		with writer_lock(company) as held:
			return _start(held, company, reason)
	except (WriterBusy, LockLost):  # LockLost: the state went between the read and the grant
		return None


def start_if_needed(company: str) -> int | None:
	"""Start a rebuild when the state asks for one (format, timezone, first fill); else None."""
	current = state.get(company)
	if current and current.building_version:
		resume_if_dead(company, current)  # a dead chain is queued again; a live one is left alone
		return None
	reason = state.rebuild_reason(current) if current else None
	return start_rebuild(company, reason) if reason else None


def run_rebuild_slice(company: str, build_version: int, *, slice_seq: int | None = None) -> str:
	"""Run units of the rebuild of `build_version` for `REBUILD_SLICE_S`; queue the next slice. Return the outcome.

	`STALE`: the job is for a build that is no longer the building one. `REPLAY`: phases 1 and 2 were done in
	this slice; the next slice (queued) starts in the replay. A slice that starts in the replay runs it
	(`rebuild_flip.replay_slice`) and returns `FLIPPED`, `CONTINUE` or `BUSY`. A failure is alerted and ends the
	chain with the building build kept for recovery.
	"""
	return _Slice(company, build_version, slice_seq).run()


def start_watermark(row: state.IndexState, source: str):
	"""The watermark of `source` taken when the running rebuild started, or None when no rebuild runs (BN-22)."""
	if not row.building_version:
		return None
	value = (row.rebuild_start or {}).get(source)
	return get_datetime(value) if value else None


def empty_sides(row: state.IndexState, *, building: bool = False) -> set[str]:
	"""The sides that are ready with no window: no K-44 invoice was seen when the window was chosen (BN-15)."""
	window = voucher_build.window_of(row, building=building)
	return {side for side, bounds in window.items() if reads.is_empty(bounds)}


def progress(row: state.IndexState) -> dict:
	"""{phase, done, total} of the running rebuild, so a reader never parses the checkpoint (BN-17).

	`done` counts vouchers built (a voucher a closure adds twice counts twice); `total` is the number of
	invoices, known from phase 2 on (None before)."""
	if not row.building_version:
		return {"phase": None, "done": 0, "total": 0}
	checkpoint = row.rebuild_checkpoint or {}
	return {
		"phase": checkpoint.get("phase"),
		"done": checkpoint.get("done", 0),
		"total": checkpoint.get("total"),
	}


def pending_job_id(row: state.IndexState) -> str | None:
	return jobs.pending_rebuild_job_id(row.company, row.building_version, _slice_seq(row))


def is_parked(row: state.IndexState) -> bool:
	return bool(row.building_version and (row.rebuild_checkpoint or {}).get("parked_at"))


def active_or_building_rows(active_since: datetime, delta_since: datetime) -> list:
	"""Visit delta-eligible and building companies first, then the least recently reconciled."""
	return frappe.db.sql(  # nosemgrep: frappe-sql-format-injection -- STATE_TABLE and _PARKED_SQL are constants, dates are bound
		f"""SELECT name, building_version <> 0 AND ({_PARKED_SQL})
		FROM `{STATE_TABLE}` WHERE last_opened >= %s OR building_version <> 0
		ORDER BY (building_version <> 0 OR COALESCE(last_opened >= %s, 0)) DESC,
			last_reconcile_at, last_opened, name""",
		(active_since, delta_since),
	)


def index_health(active_since: datetime) -> tuple[dict, datetime | None]:
	"""Return counts by index status and the oldest delta timestamp among active companies."""
	rows = frappe.db.sql(  # nosemgrep: frappe-sql-format-injection -- STATE_TABLE and _PARKED_SQL, active date bound
		f"""SELECT
			COUNT(CASE WHEN status = 'ready' THEN 1 END),
			COUNT(CASE WHEN status = 'building' THEN 1 END),
			COUNT(CASE WHEN status = 'parked' THEN 1 END),
			COUNT(CASE WHEN status = 'failed' THEN 1 END),
			MIN(CASE WHEN last_opened >= %s THEN last_delta_at END)
		FROM (
			SELECT CASE
				WHEN last_rebuild_outcome = 'failed' AND COALESCE(error_code, '') <> '' THEN 'failed'
				WHEN building_version <> 0 AND ({_PARKED_SQL}) THEN 'parked'
				WHEN building_version <> 0 THEN 'building'
				WHEN build_version <> 0 THEN 'ready'
			END AS status, last_opened, last_delta_at
			FROM `{STATE_TABLE}`
		) AS classified""",
		(active_since,),
	)
	[(ready, building, parked, failed, oldest)] = rows
	return {"ready": ready, "building": building, "parked": parked, "failed": failed}, oldest


def chain_alive(row: state.IndexState, *, now=None, pending_status=_PENDING_UNCHECKED) -> bool:
	if not row.building_version:
		return False
	if is_parked(row):
		return True
	beat = row.building_heartbeat or row.building_started
	cutoff = (now if now is not None else now_datetime()) - timedelta(seconds=SLOT_STALE_S)
	if beat and get_datetime(beat) >= cutoff:
		return True
	if pending_status is _PENDING_UNCHECKED:
		pending_status = jobs.chain_job_status(pending_job_id(row))
	return jobs.chain_job_active(pending_status)


def is_dead(row: state.IndexState) -> bool:
	return bool(row.building_version and not chain_alive(row))


def check_waiting(row: state.IndexState, *, now=None, bench_park_count: int | None = None) -> None:
	"""Queue the waiting alert for the scheduler to flush."""
	if not row.building_version:
		return
	job_id = pending_job_id(row)
	if job_id is not None:
		jobs.check_backlog(job_id, row.company)
	if is_parked(row):
		now = now if now is not None else now_datetime()
		if now - get_datetime(row.rebuild_checkpoint["parked_at"]) > BACKLOG_AFTER:
			message = "rebuild waits for a slot"
			if bench_park_count is not None:
				message += f" bench_park_count={bench_park_count}"
			metrics.queue_alert("slot_wait", row.company, message)


def resume_if_dead(company: str, row: state.IndexState | None = None) -> bool:
	"""Resume a dead chain or renew a live large build's slot.

	Continuation slices use job IDs of the form `pcal2:rebuild:<hash>:<ver>:<seq>`.
	A queued continuation counts as alive, so resume makes no duplicate enqueue.
	A stopped job grants one free recovery.
	"""
	row = row or state.get(company)
	if row is None or not row.building_version:
		return False
	if chain_alive(row):
		if row.building_large and not is_parked(row):
			bench_slots.renew(company, _BENCH_KIND)
		return False
	if _resume_capped(row) and not switches.chain_stopped(company, _BENCH_KIND):
		return _capped(company, row.building_version)
	stopped = committed = False
	try:
		with writer_lock(company) as lock:
			fresh = state.begin_write(lock)
			if fresh.building_version != row.building_version or not is_dead(fresh):
				frappe.db.rollback()
				return False
			checkpoint = dict(fresh.rebuild_checkpoint or {})
			resumes = checkpoint.get("resumes", 0)
			stopped = switches.consume_chain_stopped(company, _BENCH_KIND)
			capped = resumes >= RESUME_CAP and not stopped
			now = now_datetime()
			if capped:
				_mark_resume_capped(lock, fresh, checkpoint, now)
			else:
				checkpoint["resumes"] = resumes + int(not stopped)
				_save_checkpoint(lock, fresh, checkpoint, **_recovery_heartbeat(fresh, checkpoint, now))
			committed = True
	except (WriterBusy, LockLost):
		frappe.db.rollback()
		return False
	finally:
		if stopped and not committed:
			switches.mark_chain_stopped(company, _BENCH_KIND)
	if capped:
		return _capped(company, fresh.building_version)
	queued = jobs.enqueue_rebuild_slice(company, fresh.building_version, slice_seq=_slice_seq(fresh))
	frappe.logger("payment_calendar").info(
		"pcal2_rebuild resumed build_version=%s queued=%s", row.building_version, bool(queued)
	)
	return queued


def resume_parked(company: str, row: state.IndexState) -> bool:
	"""Queue a parked build when slots look free. The slice takes the slots."""
	if not is_parked(row):
		return False
	try:
		with writer_lock(company) as lock:
			try:
				fresh = state.begin_write(lock)
				if fresh.building_version != row.building_version or not is_parked(fresh):
					return False
				if jobs.chain_job_status(pending_job_id(fresh)) in jobs.ACTIVE_CHAIN_STATUSES:
					return False
				if _slot_holders(company) or not _bench_slot_available():
					return False
			finally:
				frappe.db.rollback()
			# Serialize the status check and dispatch while the row stays parked.
			return jobs.enqueue_rebuild_slice(company, fresh.building_version, slice_seq=_slice_seq(fresh))
	except (WriterBusy, LockLost):
		return False


def retry_failed(company: str, row: state.IndexState) -> bool:
	"""Retry a ResumeCap failure after its backoff, at most once in 24 hours."""
	now = now_datetime()
	if not _retry_due(row, now):
		return False
	try:
		with writer_lock(company) as lock:
			fresh = state.begin_write(lock)
			if row.building_version != fresh.building_version or not _retry_due(fresh, now):
				frappe.db.rollback()
				return False
			checkpoint = dict(fresh.rebuild_checkpoint or {})
			if not checkpoint.get("resume_failed_at"):
				# Older builds have no failure timestamp. Start their backoff on first observation.
				_mark_resume_capped(lock, fresh, checkpoint, now)
				return False
			checkpoint.pop("resume_failed_at")
			checkpoint.update(resumes=0, auto_retry_at=now.isoformat())
			_save_checkpoint(
				lock, fresh, checkpoint, error_code=None, **_recovery_heartbeat(fresh, checkpoint, now)
			)
	except (WriterBusy, LockLost):
		frappe.db.rollback()
		return False
	queued = jobs.enqueue_rebuild_slice(company, fresh.building_version, slice_seq=_slice_seq(fresh))
	metrics.queue_alert(
		"rebuild_failed", company, f"rebuild_failed reason=auto_retry build_version={fresh.building_version}"
	)
	return queued


def _retry_due(row: state.IndexState, now: datetime) -> bool:
	if not row.building_version or not _resume_capped(row):
		return False
	checkpoint = row.rebuild_checkpoint or {}
	failed_at, last_retry = checkpoint.get("resume_failed_at"), checkpoint.get("auto_retry_at")
	if failed_at and now - get_datetime(failed_at) < RESUME_RETRY_AFTER:
		return False
	if last_retry and now - get_datetime(last_retry) < timedelta(days=1):
		return False
	return is_dead(row)


def _resume_capped(row: state.IndexState) -> bool:
	return row.last_rebuild_outcome == FAILED and row.error_code == "ResumeCap"


def _mark_resume_capped(lock, row, checkpoint, now) -> None:
	if not checkpoint.get("resume_failed_at"):
		checkpoint["resume_failed_at"] = now.isoformat()
	_save_checkpoint(lock, row, checkpoint, last_rebuild_outcome=FAILED, error_code="ResumeCap")
	if row.building_large:
		bench_slots.release(row.company, _BENCH_KIND)


def _recovery_heartbeat(row, checkpoint, now) -> dict:
	fields = {"building_heartbeat": now}
	if row.building_large and not bench_slots.renew(row.company, _BENCH_KIND):
		checkpoint.setdefault("parked_at", now.isoformat())
		fields["building_large"] = 0
	return fields


def _save_checkpoint(lock, row, checkpoint: dict, **fields) -> None:
	try:
		state.save(lock, row, {**fields, "rebuild_checkpoint": checkpoint})
		lock.assert_held()
		frappe.db.commit()
	except BaseException:
		frappe.db.rollback()
		raise


def _slice_seq(row: state.IndexState) -> int:
	return (row.rebuild_checkpoint or {}).get("slice_seq", 0)


def _capped(company: str, build_version: int) -> bool:
	metrics.queue_alert(
		"rebuild_failed",
		company,
		f"rebuild_failed class=ResumeCap reason=resume_cap build_version={build_version}",
		build_version,
	)
	metrics.flush_alerts()
	return False


def _enqueue_refused(company: str, build_version: int, where: str) -> None:
	"""The queue did not take the next slice: the chain is stopped until `resume_if_dead`. Log and alert it."""
	frappe.logger("payment_calendar").warning(
		"pcal2_rebuild enqueue refused where=%s build_version=%s", where, build_version
	)
	metrics.queue_alert(
		"rebuild_failed",
		company,
		f"rebuild_failed class=EnqueueRefused where={where} build_version={build_version}",
		build_version,
	)
	metrics.flush_alerts()


def _start(lock, company: str, reason: str) -> int | None:
	current = state.begin_write(lock)
	if current.building_version:
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- release the state row lock when a build already exists
		return None
	version = state.new_build_version()
	now = now_datetime()
	state.save(
		lock,
		current,
		{
			"building_version": version,
			"building_large": 0,
			"building_started": now,
			"building_heartbeat": now,
			"rebuild_reason": reason,
			"rebuild_start": _start_watermarks(now),
			"rebuild_checkpoint": _first_checkpoint(current),
			"building_window_set": 0,
			**reads.window_fields(None),
			"error_code": None,
		},
	)
	lock.assert_held()
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- publish the new build version before enqueueing its first slice
	if not jobs.enqueue_rebuild_slice(company, version):
		_enqueue_refused(
			company, version, "start"
		)  # the heartbeat is fresh: `resume_if_dead` queues it later
	return version


def _start_watermarks(now) -> dict:
	"""min(site maximum, now) per source (A4); an empty table reads as now. Taken before any phase reads."""
	marks = {}
	for source in change_sources.SOURCES:
		marks[source] = min(change_sources.site_max_change(source) or now, now)
	return marks


def _first_checkpoint(current: state.IndexState) -> dict:
	large = (current.index_rows or 0) >= LARGE_REBUILD_ROWS
	return {
		"phase": "slot" if large else "hist",
		"format": INDEX_FORMAT,
		"timezone": state.system_timezone(),
		"precisions": state.precisions(current.company),
		"cursor": {},
		"hist": {},
		"window": {},
		"carry": [],
		"done": 0,
		"rows": 0,
	}


# -- one slice --------------------------------------------------------------------------------


class _Slice:
	"""Units of work under the writer lock, one transaction each, until the budget is spent."""

	def __init__(self, company: str, build_version: int, slice_seq: int | None):
		self.company = company
		self.build_version = build_version
		self.slice_seq = slice_seq
		self.next_seq = None
		self.started = time.monotonic()
		self.deadline = self.started + REBUILD_SLICE_S
		self.phase = None
		self.units = 0
		self.large = False
		self.handlers = {
			"hist": self._hist,
			"outliers": self._outliers,
			"invoices": self._invoices,
			"others": self._others,
		}

	def run(self) -> str:
		try:
			outcome = self._loop()
			if outcome == FLIPPED and self.large:
				_release_after_flip(self.company)
			elif outcome in (CONTINUE, REPLAY):
				# The one funnel for every replay exit (`_replay_run`, `_final_step`, the unit that sets `replay`):
				# nothing is advanced or queued in maintenance.
				if switches.stop_for_maintenance(self.company, _BENCH_KIND):
					outcome, self.next_seq = STOPPED, None
				elif self.next_seq is None:
					outcome = self._finish_replay() or outcome
		except TIMEOUTS:
			self._alert_before_raise("timeout")
			raise
		except WriterBusy:
			outcome = BUSY
		except LockLost:
			outcome = LOST
		except Exception as exc:
			if guard.propagates(exc):
				self._alert_before_raise(type(exc).__name__)  # the chain stops here: say so (OPS-M2)
				raise
			outcome = self._failed(exc)
		finally:
			metrics.flush_alerts()
		busy_retry = False
		if outcome == BUSY and self.next_seq is None:
			frappe.db.rollback()
			if switches.stop_for_maintenance(self.company, _BENCH_KIND):
				outcome = STOPPED  # before the retry read: no busy-retry enqueue in maintenance
			else:
				row = state.get(self.company)
				if self._matches(row) and not is_parked(row):
					self.next_seq = _slice_seq(row)
					self.large = bool(row.building_large)
					busy_retry = jobs.get_current_job() is not None
		if self.next_seq is not None:
			if not jobs.enqueue_rebuild_slice(
				self.company, self.build_version, slice_seq=self.next_seq, busy_retry=busy_retry
			):
				_enqueue_refused(self.company, self.build_version, "slice")
			elif self.large:
				bench_slots.renew(self.company, _BENCH_KIND)
		extra = {"reason": "maintenance"} if outcome == STOPPED else {}
		metrics.metrics_line(
			"rebuild",
			self.company,
			outcome=outcome,
			phase=self.phase or "none",
			units=self.units,
			ms=int((time.monotonic() - self.started) * 1000),
			**extra,
		)
		return outcome

	def _loop(self) -> str:
		while True:  # at least one unit, whatever the budget
			outcome = self._unit()
			if outcome == REPLAY and not self.units:
				return replay_slice(self.company, self.build_version)  # the lock of the unit is released
			if outcome:
				return outcome

	def _unit(self) -> str | None:
		with writer_lock(self.company) as lock:
			try:
				# A deadlock rolls the unit back: run it again from the committed checkpoint, which
				# `_locked_unit` reads again on every attempt (COR-M1).
				return writer.retry_slice(lambda: self._locked_unit(lock))
			except BaseException:
				frappe.db.rollback()  # before the lock goes: the next writer starts clean
				raise

	def _locked_unit(self, lock) -> str | None:
		row = state.begin_write(lock)
		if not self._matches(row):
			frappe.db.rollback()
			return STALE
		self.slice_seq = _slice_seq(row)
		checkpoint = row.rebuild_checkpoint or _first_checkpoint(row)
		self.phase = checkpoint["phase"]
		self.large = bool(row.building_large)
		if is_parked(row) or self.phase == "slot" or checkpoint.get("needs_slot"):
			return self._slot(lock, row, checkpoint)
		if self.large and not self.units and not bench_slots.renew(self.company, _BENCH_KIND):
			return self._wait(lock, row, checkpoint)
		if self.phase == "replay":
			frappe.db.rollback()
			return REPLAY
		fields = self.handlers[self.phase](lock, row, checkpoint) or {}
		return self._commit_unit(lock, row, checkpoint, fields)

	def _matches(self, row) -> bool:
		return bool(
			row
			and row.building_version == self.build_version
			and (self.slice_seq is None or self.slice_seq == _slice_seq(row))
		)

	def _commit_unit(self, lock, row, checkpoint: dict, fields: dict, *, waiting=False) -> str | None:
		had_slot = row.building_large
		waiting = waiting or (had_slot and not bench_slots.renew(self.company, _BENCH_KIND))
		if waiting:
			checkpoint.setdefault("parked_at", now_datetime().isoformat())
			fields = {**fields, "building_large": 0}
		# WAITING skips the maintenance check: a parked build is resumed only by `pcal_tick`
		# (`resume_parked`), which is itself gated by `switches.jobs_allowed()`.
		outcome = WAITING if waiting else None
		if not outcome:
			if switches.stop_for_maintenance(self.company, _BENCH_KIND):
				outcome = STOPPED  # before the deadline test: CONTINUE or REPLAY would queue a slice
			elif time.monotonic() >= self.deadline:
				outcome = CONTINUE
			elif checkpoint["phase"] == "replay":
				outcome = REPLAY
		if outcome in (CONTINUE, REPLAY, WAITING):
			checkpoint["slice_seq"] = self.slice_seq + 1
		_save_checkpoint(lock, row, checkpoint, building_heartbeat=now_datetime(), **fields)
		if waiting and had_slot:
			bench_slots.release(self.company, _BENCH_KIND)
		self.units += 1
		if outcome in (CONTINUE, REPLAY):
			self.next_seq = checkpoint["slice_seq"]
			self.large = bool(fields.get("building_large", row.building_large))
		return outcome

	def _finish_replay(self) -> str | None:
		# The replay commits its own units. Advance its sequence under the fence before dispatch.
		with writer_lock(self.company) as lock:
			try:
				row = state.begin_write(lock)
				if not self._matches(row):
					frappe.db.rollback()
					return
				checkpoint = dict(row.rebuild_checkpoint or {})
				if row.building_large and not bench_slots.renew(self.company, _BENCH_KIND):
					return self._wait(lock, row, checkpoint)
				checkpoint["slice_seq"] = _slice_seq(row) + 1
				_save_checkpoint(lock, row, checkpoint, building_heartbeat=now_datetime())
				self.next_seq = checkpoint["slice_seq"]
			except BaseException:
				frappe.db.rollback()
				raise

	def _failed(self, exc: Exception) -> str:
		frappe.db.rollback()
		# The class only in the alert: the text of a database error holds queries, and a query holds a company
		# name. The file log is not forwarded, so the traceback goes there.
		frappe.logger("payment_calendar").warning(
			"pcal2_rebuild failed class=%s phase=%s build_version=%s",
			type(exc).__name__,
			self.phase,
			self.build_version,
			exc_info=exc,
		)
		metrics.queue_alert(
			"rebuild_failed", self.company, self._message(type(exc).__name__), self.build_version
		)
		self._persist_failure(type(exc).__name__)
		return FAILED

	def _alert_before_raise(self, name: str) -> None:
		metrics.queue_alert("rebuild_failed", self.company, self._message(name), self.build_version)

	def _message(self, name: str) -> str:
		return f"rebuild_failed class={name} phase={self.phase or 'none'} build_version={self.build_version}"

	def _persist_failure(self, name: str) -> None:
		"""Write `error_code` and `last_rebuild_outcome` under the fence; the failure shows in the state (OPS-M1).

		Best effort: a busy lock or a lost fence leaves the log and the alert as the record."""
		code = f"{name}@{self.phase or 'none'}"[:64]
		try:
			with writer_lock(self.company) as lock:
				row = state.begin_write(lock)
				if not self._matches(row):
					frappe.db.rollback()
					return
				fields = {"error_code": code, "last_rebuild_outcome": FAILED}
				had_slot = row.building_large
				if had_slot:
					checkpoint = dict(row.rebuild_checkpoint or {}, needs_slot=True)
					fields.update(building_large=0, rebuild_checkpoint=checkpoint)
				state.save(lock, row, fields)
				lock.assert_held()
				frappe.db.commit()
				if had_slot:
					bench_slots.release(self.company, _BENCH_KIND)
		except (WriterBusy, LockLost):
			frappe.db.rollback()
		except Exception as exc:
			if guard.propagates(exc):
				raise
			frappe.db.rollback()
			frappe.logger("payment_calendar").warning(
				"pcal2_rebuild persist failed class=%s", type(exc).__name__
			)

	# -- site slot --------------------------------------------------------------------------------

	def _slot(self, lock, row, checkpoint: dict) -> str | None:
		"""Claim the site slot: check and set the flag under the site lock, commit before it is let go."""
		try:
			with site_lock(SLOT_LOCK):
				if _slot_holders(self.company):
					return self._wait(lock, row, checkpoint)
				if not bench_slots.claim(self.company, _BENCH_KIND):
					return self._wait(lock, row, checkpoint)
				if checkpoint["phase"] == "slot":
					checkpoint["phase"] = "hist"
				checkpoint.pop("parked_at", None)
				checkpoint.pop("needs_slot", None)
				try:
					return self._commit_unit(lock, row, checkpoint, {"building_large": 1})
				except BaseException:
					bench_slots.release(self.company, _BENCH_KIND)
					raise
		except WriterBusy:  # another process is claiming right now
			return self._wait(lock, row, checkpoint)

	def _wait(self, lock, row, checkpoint: dict) -> str:
		return self._commit_unit(lock, row, checkpoint, {}, waiting=True)

	# -- phase 1a: lag histogram ------------------------------------------------------------------

	def _hist(self, lock, row, checkpoint: dict) -> None:
		cursor = checkpoint["cursor"]
		if not cursor:
			cursor.update(side=SIDES[0], next=None)
		side = cursor["side"]
		if cursor["next"] is None:  # the range of the side is not known yet
			low, high = reads.posting_range(self.company, INVOICE_DOCTYPE[side])
			if low is None:
				return self._next_hist_side(checkpoint)
			cursor.update(next=low.replace(day=1).isoformat(), high=high.isoformat())
			return
		start = getdate(cursor["next"])
		end = add_months(start, 1)
		counts = reads.lag_counts(self.company, INVOICE_DOCTYPE[side], start, end)
		merged = checkpoint["hist"].setdefault(side, {})
		for lag, n in counts.items():
			merged[str(lag)] = merged.get(str(lag), 0) + n
		if end > getdate(cursor["high"]):
			return self._next_hist_side(checkpoint)
		cursor["next"] = end.isoformat()

	def _next_hist_side(self, checkpoint: dict) -> None:
		cursor = checkpoint["cursor"]
		later = SIDES[SIDES.index(cursor["side"]) + 1 :]
		if later:
			cursor.clear()
			cursor.update(side=later[0], next=None)
			return
		# Phase 1a is over: a window per side. An empty histogram is an empty side: no window, never a call.
		checkpoint["window"] = {side: reads.side_window(checkpoint["hist"].get(side)) for side in SIDES}
		checkpoint.update(phase="outliers", cursor={})

	# -- phase 1b: window and outlier terms -------------------------------------------------------

	def _outliers(self, lock, row, checkpoint: dict) -> dict | None:
		cursor = checkpoint["cursor"]
		if not cursor:
			cursor.update(side=SIDES[0], after="")
		side = cursor["side"]
		window = checkpoint["window"].get(side)
		names = reads.invoice_page(self.company, INVOICE_DOCTYPE[side], cursor["after"]) if window else []
		if names:
			cursor["after"] = names[-1]
			self._write_outliers(lock, side, names, window)
			return None
		later = SIDES[SIDES.index(side) + 1 :]
		if later:
			cursor.update(side=later[0], after="")
			return None
		# The last unit of phase 1: the window and its outliers become visible together (A3).
		checkpoint.update(phase="invoices", cursor={}, hist={}, total=reads.invoice_count(self.company))
		return {"building_window_set": 1, **reads.window_fields(checkpoint["window"])}

	def _write_outliers(self, lock, side: str, names: list, window) -> None:
		rows = reads.outlier_rows(self.company, self.build_version, side, names, window)
		if not rows:
			return
		doctype = INVOICE_DOCTYPE[side]
		keys = tuple(sorted({(doctype, row["invoice"]) for row in rows}))
		result = BuildResult((), (), keys, tuple(rows), (), ())
		writer.apply(lock, self.company, self.build_version, result)

	# -- phase 2: vouchers ------------------------------------------------------------------------

	def _invoices(self, lock, row, checkpoint: dict) -> None:
		cursor = checkpoint["cursor"]
		if not cursor:
			cursor.update(side=SIDES[0], after="")
		side = cursor["side"]
		doctype = INVOICE_DOCTYPE[side]
		if checkpoint["carry"]:
			keys = checkpoint["carry"]
		else:
			names = reads.invoice_page(self.company, doctype, cursor["after"])
			if not names:
				later = SIDES[SIDES.index(side) + 1 :]
				cursor.clear()
				if later:
					cursor.update(side=later[0], after="")
				else:
					checkpoint["phase"] = "others"
				return
			cursor["after"] = names[-1]
			keys = [(doctype, name) for name in names]
		self._build_chunk(lock, row, checkpoint, keys)

	def _others(self, lock, row, checkpoint: dict) -> None:
		cursor = checkpoint["cursor"]
		if not cursor:
			cursor.update(no="", type="")
		if checkpoint["carry"]:
			keys = checkpoint["carry"]
		else:
			keys = reads.other_vouchers(self.company, cursor["no"], cursor["type"])
			if not keys:
				checkpoint.update(phase="replay", cursor={})
				return
			cursor["type"], cursor["no"] = keys[-1]
		self._build_chunk(lock, row, checkpoint, keys)

	def _build_chunk(self, lock, row, checkpoint: dict, keys) -> None:
		keys = [tuple(key) for key in keys]
		closure = voucher_build.closure(self.company, self.build_version, keys)
		result = voucher_build.build(self.company, self.build_version, closure.batch, _window(row))
		stats = writer.apply(lock, self.company, self.build_version, result)  # BN-29: the first write
		checkpoint["carry"] = [list(key) for key in closure.overflow]
		checkpoint["rows"] += stats.rows_delta
		checkpoint["done"] += len(closure.batch)


# -- site slot reads --------------------------------------------------------------------------


def _slot_holders(company: str) -> list:
	"""Other companies with a live large rebuild."""
	rows = frappe.db.sql(
		f"SELECT company, building_version, building_started, building_heartbeat, rebuild_checkpoint "  # nosemgrep: frappe-sql-format-injection -- constant table name
		f"FROM `{STATE_TABLE}` WHERE building_large = 1 AND name != %s",
		(company,),
		as_dict=True,
	)
	holders = (state.IndexState.from_row(row) for row in rows)
	return [row.company for row in holders if chain_alive(row)]


def _bench_slot_available() -> bool:
	return bench_slots.available()


def _release_after_flip(company: str) -> None:
	# A newer rebuild can claim the same token after replay lets go of its writer lock.
	try:
		with site_lock(SLOT_LOCK):
			frappe.db.rollback()
			try:
				row = state.get(company)
				if row is None or not row.building_large:
					bench_slots.release(company, _BENCH_KIND)
			finally:
				frappe.db.rollback()
	except WriterBusy:
		pass  # The lease expires if another rebuild holds the site lock.


# -- small helpers ----------------------------------------------------------------------------


def _window(row: state.IndexState) -> dict:
	"""{side: (lmin, lmax)} of the building build; an empty side has none."""
	window = voucher_build.window_of(row, building=True)
	return {side: bounds for side, bounds in window.items() if not reads.is_empty(bounds)}
