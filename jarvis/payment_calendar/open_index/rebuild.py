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

import frappe
from frappe.utils import add_months, get_datetime, getdate, now_datetime

from jarvis.payment_calendar import guard
from jarvis.payment_calendar.errors import TIMEOUTS
from jarvis.payment_calendar.open_index import (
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
	INDEX_FORMAT,
	INVOICE_DOCTYPE,
	LARGE_REBUILD_ROWS,
	REBUILD_SLICE_S,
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

REASONS = ("first_fill", "format", "timezone", "precision", "threshold", "side_first_invoice")
# Outcomes of a slice. CONTINUE, BUSY and WAITING queue the next slice; the others end the chain.
CONTINUE, BUSY, WAITING = "continue", "busy", "waiting_slot"
STALE, LOST, REPLAY, FAILED = "stale", "lost", "replay", "failed"

RESUME_CAP = 3  # automatic resumes of one build before the chain is left to the operator
SLOT_LOCK = "large_rebuild"
SLOT_STALE_S = 2 * REBUILD_SLICE_S  # a holder whose heartbeat is older than two slices is dead
SLOT_RETRY_S = 5  # a waiting slice sleeps this long before it queues itself again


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
		frappe.db.commit()  # the lock's own connection must see the row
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


def run_rebuild_slice(company: str, build_version: int) -> str:
	"""Run units of the rebuild of `build_version` for `REBUILD_SLICE_S`; queue the next slice. Return the outcome.

	`STALE`: the job is for a build that is no longer the building one. `REPLAY`: phases 1 and 2 were done in
	this slice; the next slice (queued) starts in the replay. A slice that starts in the replay runs it
	(`rebuild_flip.replay_slice`) and returns `FLIPPED`, `CONTINUE` or `BUSY`. A failure is alerted and ends the
	chain with the building build kept; the chain restarts by queuing a slice by hand.
	"""
	return _Slice(company, build_version).run()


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


def resume_if_dead(company: str, row: state.IndexState | None = None) -> bool:
	"""Queue the next slice of a rebuild whose chain is dead; True when a job was queued (RES-M1).

	Dead: `building_version` is set and `building_heartbeat` is older than two slices (every unit, a waiting
	slice and a replay slice touch it). A first or resumed slice has an ID for deduplication. A running
	slice queues its next slice without an ID because Frappe rejects reuse of its running job's ID.
	A resume can duplicate an id-less slice that is still queued. The writer lock serializes the work,
	and each slice checks the build and its committed checkpoint. After `RESUME_CAP` resumes for one build
	(counted in `rebuild_checkpoint["resumes"]`), the state keeps `last_rebuild_outcome = "failed"` and the
	job queues one `rebuild_failed ... reason=resume_cap` alert.
	`row` is the state when the caller has it.
	"""
	row = row or state.get(company)
	if row is None or not row.building_version or not _is_dead(row):
		return False
	if (row.rebuild_checkpoint or {}).get("resumes", 0) >= RESUME_CAP and row.last_rebuild_outcome == FAILED:
		return _capped(company, row.building_version)  # already marked: no write, only the daily alert
	try:
		with writer_lock(company) as lock:
			fresh = state.begin_write(lock)
			checkpoint = dict(fresh.rebuild_checkpoint or {})
			if fresh.building_version != row.building_version or not _is_dead(fresh):
				frappe.db.rollback()
				return False
			if checkpoint.get("resumes", 0) >= RESUME_CAP:
				state.save(
					lock,
					fresh,
					{"last_rebuild_outcome": FAILED, "error_code": fresh.error_code or "ResumeCap"},
				)
				lock.assert_held()
				frappe.db.commit()
				return _capped(company, fresh.building_version)
			checkpoint["resumes"] = checkpoint.get("resumes", 0) + 1
			# The heartbeat moves too: the next resume is two slices away, not the next call.
			state.save(lock, fresh, {"rebuild_checkpoint": checkpoint, "building_heartbeat": now_datetime()})
			lock.assert_held()
			frappe.db.commit()
	except (WriterBusy, LockLost):
		frappe.db.rollback()  # a delta or a unit runs: the chain is alive
		return False
	queued = jobs.enqueue_rebuild_slice(company, row.building_version)
	frappe.logger("payment_calendar").info(
		"pcal2_rebuild resumed build_version=%s queued=%s", row.building_version, bool(queued)
	)
	return bool(queued)


def _is_dead(row: state.IndexState) -> bool:
	beat = row.building_heartbeat or row.building_started
	return not beat or get_datetime(beat) < frappe.utils.add_to_date(now_datetime(), seconds=-SLOT_STALE_S)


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
		frappe.db.commit()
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
	frappe.db.commit()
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

	def __init__(self, company: str, build_version: int):
		self.company = company
		self.build_version = build_version
		self.started = time.monotonic()
		self.deadline = self.started + REBUILD_SLICE_S
		self.phase = None
		self.units = 0
		self.stop = None  # set by a phase that wants the slice to end after its commit
		self.handlers = {
			"hist": self._hist,
			"outliers": self._outliers,
			"invoices": self._invoices,
			"others": self._others,
		}

	def run(self) -> str:
		try:
			outcome = self._loop()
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
		if outcome == WAITING:
			time.sleep(SLOT_RETRY_S)
		if outcome in (CONTINUE, BUSY, WAITING, REPLAY) and not jobs.enqueue_rebuild_slice(
			self.company, self.build_version
		):
			_enqueue_refused(self.company, self.build_version, "slice")
		metrics.metrics_line(
			"rebuild",
			self.company,
			outcome=outcome,
			phase=self.phase or "none",
			units=self.units,
			ms=int((time.monotonic() - self.started) * 1000),
		)
		return outcome

	def _loop(self) -> str:
		while True:  # at least one unit, whatever the budget
			outcome = self._unit()
			if outcome == REPLAY and not self.units:
				return replay_slice(self.company, self.build_version)  # the lock of the unit is released
			if outcome:
				return outcome
			if time.monotonic() >= self.deadline:
				return CONTINUE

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
		if row.building_version != self.build_version:
			frappe.db.rollback()
			return STALE
		checkpoint = row.rebuild_checkpoint or _first_checkpoint(row)
		self.phase = checkpoint["phase"]
		if self.phase == "replay":
			frappe.db.rollback()
			return REPLAY
		if self.phase == "slot":
			return self._slot(lock, row, checkpoint)
		fields = self.handlers[self.phase](lock, row, checkpoint) or {}
		self._commit(lock, row, checkpoint, fields)
		self.units += 1
		return self.stop

	def _commit(self, lock, row, checkpoint: dict, fields: dict) -> None:
		fields = {**fields, "rebuild_checkpoint": checkpoint, "building_heartbeat": now_datetime()}
		state.save(lock, row, fields)
		lock.assert_held()  # a lost lock stops here, before the commit
		frappe.db.commit()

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
				if row.building_version != self.build_version:
					frappe.db.rollback()
					return
				state.save(lock, row, {"error_code": code, "last_rebuild_outcome": FAILED})
				lock.assert_held()
				frappe.db.commit()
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
				checkpoint["phase"] = "hist"
				self._commit(lock, row, checkpoint, {"building_large": 1})
				return None
		except WriterBusy:  # another process is claiming right now
			return self._wait(lock, row, checkpoint)

	def _wait(self, lock, row, checkpoint: dict) -> str:
		self._commit(lock, row, checkpoint, {})  # the heartbeat says: alive, waiting
		return WAITING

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
	"""Other companies with a large rebuild that is alive: a heartbeat less than two slices old."""
	cutoff = frappe.utils.add_to_date(now_datetime(), seconds=-SLOT_STALE_S)
	return frappe.db.sql(
		f"SELECT name FROM `{STATE_TABLE}` WHERE building_large = 1 AND name != %s "  # nosemgrep: frappe-sql-format-injection -- constant table name
		"AND building_heartbeat >= %s LIMIT 1",
		(company, cutoff),
	)


# -- small helpers ----------------------------------------------------------------------------


def _window(row: state.IndexState) -> dict:
	"""{side: (lmin, lmax)} of the building build; an empty side has none."""
	window = voucher_build.window_of(row, building=True)
	return {side: bounds for side, bounds in window.items() if not reads.is_empty(bounds)}
