"""Full rebuild of the open-item index, part 1: start, phase 1, phase 2, site slot (design 4.2, 4.4, E-o; plan T11).

A rebuild fills a NEW build (`building_version`) while the current build keeps serving and the delta keeps
it fresh. The steps, kept in `rebuild_checkpoint.phase`:

- `slot`     only a large rebuild: claim the site-wide slot (one large rebuild at a time).
- `hist`     phase 1a: lag histogram of the K-44 terms, per side, by posting month.
- `outliers` phase 1b: the window per side (`choose_window`), then the Outlier Term rows of the building build.
             The window columns and `building_window_set` are written in the LAST unit of this phase, so a
             reader never sees a window without its outlier rows (A3).
- `invoices` phase 2a: every invoice, by primary-key pages, per side. While `checkpoint["select"]` is not done,
             its units run first: the open selector reads the ledger and stores the candidate vouchers (Design 6).
             The mode of the selector (and of the set-based phase 1b) is frozen in `select.mode` at the start.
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

import copy
import json
import time
from datetime import datetime, timedelta
from decimal import Decimal

import frappe
from frappe.utils import add_months, get_datetime, getdate, now_datetime

from jarvis.payment_calendar import guard
from jarvis.payment_calendar.errors import TIMEOUTS
from jarvis.payment_calendar.open_index import (
	bench_slots,
	build_summary,
	change_sources,
	isolation,
	jobs,
	metrics,
	open_selector,
	state,
	voucher_build,
	writer,
)
from jarvis.payment_calendar.open_index import (
	rebuild_reads as reads,
)
from jarvis.payment_calendar.open_index.constants import (
	BACKLOG_AFTER,
	C2_DEAD_RESUMES_MAX,
	C2_UNIT_TARGET_MS,
	DOCTYPE_BUILD_SUMMARY,
	DOCTYPE_CANDIDATE,
	DOCTYPE_OUTLIER,
	INDEX_FORMAT,
	INVOICE_DOCTYPE,
	LARGE_REBUILD_ROWS,
	OUTLIER_PAGE_INVOICES,
	OUTLIER_PAGE_START,
	REBUILD_SLICE_S,
	RESUME_RETRY_AFTER,
	SELECT_BUDGET_FACTOR,
	SELECT_BUDGET_LOOKBACK_ROWS,
	SELECT_BUDGET_MIN,
	SELECT_BUDGET_MS,
	SELECT_DEAD_RESUMES_MAX,
	SELECT_FIRST_UNIT_MS,
	SELECT_PAGE_MAX,
	SELECT_PAGE_MIN,
	SELECT_SCAN_MAX,
	SELECT_SCAN_MIN,
	SELECT_UNIT_TARGET_MS,
	SELECTOR_VERSION,
	SIDES,
	SLOW_SHARE,
	STATE_TABLE,
	VOUCHERS_PER_TXN,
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

# Phase 1b, set-based (Design 10), and the selector step (Design 6): the one clock of the unit timings, of `phase_ms`
# and of the c2 sizing (a test moves it), the savepoints of the steps, the margin kept below the RQ timeout, and the
# order of the open selector modes (`off` < `shadow` < `on`).
_clock = time.monotonic
_C2_SAVEPOINT = "pcal_c2"
_SELECT_SAVEPOINT = "pcal_select"
_COMPARE_SAVEPOINT = "pcal_compare"
_MARK_SAVEPOINT = "pcal_mark"
_BUDGET_SAVEPOINT = "pcal_budget"
# Phases whose error text may hold a voucher name (the query is in it): `_failed` logs the class only.
_QUIET_PHASES = ("select", "c2", "compare")
_C2_TIMEOUT_MARGIN_S = 30
_MODE_RANK = {"off": 0, "shadow": 1, "on": 2}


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
				attributed = not stopped and _charge_dead_unit(checkpoint)
				checkpoint["resumes"] = resumes + int(not stopped and not attributed)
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


def _charge_dead_unit(checkpoint: dict) -> bool:
	"""Charge a dead unit of phase 1b to c2 (C2-RES-2) or a dead select unit to the selector (C2-RES-1).

	It changes `checkpoint` in place (`dead_resumes` of the step); the caller saves it. False for a unit of any other kind. A charged unit does not count toward `RESUME_CAP`: the next unit of that
	step sees `dead_resumes` and hands the rest to the old path or the full pass. Each step is charged ONCE: that
	next unit keeps its verdict in memory until it commits, so a second death before then is a normal resume, and
	`RESUME_CAP` can trip.
	"""
	if _frozen_mode(checkpoint) == "off":
		return False
	if checkpoint.get("phase") == "outliers":
		c2 = checkpoint.get("c2", {})
		if c2.get("error") or c2.get("dead_resumes", 0) >= C2_DEAD_RESUMES_MAX:
			return False
		block = checkpoint.setdefault("c2", c2)
	elif checkpoint.get("phase") == "invoices":
		block = checkpoint.get("select", {})
		if block.get("done") or block.get("dead_resumes", 0) >= SELECT_DEAD_RESUMES_MAX:
			return False
	else:
		return False
	block["dead_resumes"] = block.get("dead_resumes", 0) + 1
	return True


def _frozen_mode(checkpoint: dict) -> str:
	"""The mode the build froze at its start, as far as the key has lowered it; `off` when it has no selector."""
	return build_summary.effective_mode(checkpoint.get("select"))


def _unit_mode(checkpoint: dict) -> str:
	"""The mode of this unit: the frozen one, lowered by the key at once and for good (Design 1).

	An unreadable or unknown key keeps the mode; a higher value never applies to a running build.
	"""
	mode = _frozen_mode(checkpoint)
	if mode == "off":  # a build with no selector never reads the key
		return mode
	current = switches.open_selector_mode()
	if current is not None and _MODE_RANK[current] < _MODE_RANK[mode]:
		checkpoint["select"]["effective"] = mode = current
	return mode


def note_replayed(row: state.IndexState, company: str, build_version: int, keys) -> str | None:
	"""The replay or the reconcile of the building build rebuilt `keys`: their `miss` rows become `late` (Design 9).

	Shadow builds only. It has a savepoint of its own: an error that is not a timeout or a lost transaction never fails the
	work of the replay. Such an error is alerted (`open_selector_failed`, class and errno only) and returned as the
	class name; the caller keeps it in the checkpoint as `select.mark_error`, so that the verdict is `failed`: the `miss`
	rows that were not moved are no proof of a miss. None when the marks were written (or the build is no shadow build).

	`keys` is the whole closure batch that the replay rebuilt, partner vouchers included (the credit note a return folds
	onto, the invoice a payment settles): a `miss` that is only the partner of a changed voucher becomes `late` too. That
	is a deliberate relabel, not a defect: the gate bounds it, a `clean` evidence row needs `late` + `deferred` of at most
	`LATE_SHARE_MAX` of the vouchers the build produced (`open_selector._late_ok`).
	"""
	if not shadow_running(row):
		return None
	with isolation.isolated(_MARK_SAVEPOINT) as step:
		open_selector.mark_replayed(company, build_version, keys)
	if step.error is None:
		return None
	name = type(step.error).__name__
	frappe.logger("payment_calendar").warning("pcal2_mark_replayed failed class=%s", name)
	metrics.queue_alert(
		"open_selector_failed",
		company,
		f"mark failed {metrics.error_detail(step.error)} phase=mark",
		build_version,
	)
	return name


def record_mark_error(lock, row: state.IndexState, name: str) -> None:
	"""Keep `select.mark_error` in the checkpoint of the building build, in the open transaction of the caller.

	The replay (`delta`) keeps its own copy of the checkpoint and sets the key there; this one is for the reconcile.
	"""
	checkpoint = copy.deepcopy(row.rebuild_checkpoint or {})
	if "select" in checkpoint:
		checkpoint["select"].setdefault("mark_error", name)
		state.save(lock, row, {"rebuild_checkpoint": checkpoint})


def shadow_running(row: state.IndexState) -> bool:
	"""True while the building build of `row` runs the selector in shadow mode: the replay then marks the late changes."""
	return _frozen_mode(row.rebuild_checkpoint or {}) == "shadow"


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


def _selector_fields(company: str) -> dict:
	"""The checkpoint keys of the selector for a new build: `select` (it freezes the mode, Design 1), or none.

	An unknown or unreadable key is `off`, and the build says so: `mode_unknown` in the checkpoint (the Build Summary
	counter) and one `open_selector_failed` alert. `on` runs as `shadow` in this release (no open-only pass yet). Mode
	`off`, or a candidate table that a pre-migrate site does not have, writes no key: the build runs as before.

	`next_ms` is the prior of the first unit (nothing has been timed yet), so that a unit started late in a slice is
	skipped like any other. After a build whose select unit died on the company path, the first unit takes the walk
	(`open_selector.select_unit`, C3-SWP-d); `_select_unit` keeps its reason as `select.fallback`.
	"""
	log = frappe.logger("payment_calendar")
	mode = switches.open_selector_mode()
	if mode is None:
		log.error("pcal2_open_selector mode_unknown")
		metrics.queue_alert("open_selector_failed", company, "mode_unknown phase=start")
		return {"mode_unknown": 1}
	if mode == "on":
		log.error("pcal2_open_selector on_is_shadow")
		mode = "shadow"
	if mode == "off" or not frappe.db.table_exists(DOCTYPE_CANDIDATE):
		return {}
	return {
		"select": {
			"mode": mode,
			"done": False,
			"cursor": {},
			"dead_resumes": 0,
			"next_ms": SELECT_FIRST_UNIT_MS,
			"budget_ms": _select_budget_ms(company),
		}
	}


_FULL_PASS_MODES = ("off", "shadow")  # the effective modes whose phase 2 builds every invoice


def _select_budget_ms(company: str) -> int:
	"""The time budget of the select units of a new build: `max(SELECT_BUDGET_MS, SLOW_SHARE x last full phase 2 ms)`.

	It agrees with the `slow` rule of the gate (`open_selector._is_slow`): a selector that takes up to `SLOW_SHARE` of
	phase 2 is accepted there, so the fixed floor alone would end every build of a very large company in `Budget`, and
	it could never get a `clean` row. The phase 2 time is that of the company's latest Build Summary row of this
	selector version, whatever its verdict, that has one (a `failed` build may have none) and whose phase 2 was a full
	pass: `mode_effective` is `off` or `shadow`. A build in mode `on` builds only the outliers and the selector's
	candidates, so its phase 2 is small and would shrink the budget to the floor. One read of the
	`company_version` index at the start of the build: the value stays in the checkpoint (`select.budget_ms`) and in
	the Build Summary counter `select_budget_ms`. No such row, or a read that fails (one `budget_read_failed` log line
	with the class): the floor alone.
	"""
	with isolation.isolated(_BUDGET_SAVEPOINT) as step:
		budget = _scaled_budget_ms(company)
	if step.error:  # the read must never stop the start of a build: the floor, and the class only in the log
		frappe.logger("payment_calendar").error(
			"pcal2_open_selector budget_read_failed class=%s", type(step.error).__name__
		)
		return SELECT_BUDGET_MS
	return budget


def _scaled_budget_ms(company: str) -> int:
	"""`_select_budget_ms` without its guard: one read of the newest Build Summary rows, the first with a phase 2."""
	if not frappe.db.table_exists(DOCTYPE_BUILD_SUMMARY):
		return SELECT_BUDGET_MS
	table = frappe.qb.DocType(DOCTYPE_BUILD_SUMMARY)
	rows = (
		frappe.qb.from_(table)
		.select(table.counters)
		.where(table.company == company)
		.where(table.selector_version == SELECTOR_VERSION)
		.where(table.mode_effective.isin(_FULL_PASS_MODES))
		.orderby(table.flipped_at, order=frappe.qb.desc)
		.orderby(table.creation, order=frappe.qb.desc)
		.limit(SELECT_BUDGET_LOOKBACK_ROWS)
		.run()
	)
	for (counters,) in rows:
		phase2_ms = _phase2_ms(counters)
		if phase2_ms > 0:
			return int(max(SELECT_BUDGET_MS, SLOW_SHARE * phase2_ms))
	return SELECT_BUDGET_MS


def _phase2_ms(counters) -> Decimal:
	"""`phase2_ms` of the counters text of a Build Summary row; 0 when the text or the number is not usable."""
	try:
		return Decimal(str(json.loads(counters or "{}").get("phase2_ms") or 0))
	except (ValueError, AttributeError, ArithmeticError):
		return Decimal(0)


def _first_checkpoint(current: state.IndexState) -> dict:
	large = (current.index_rows or 0) >= LARGE_REBUILD_ROWS
	return {
		**_selector_fields(current.company),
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
		began = _clock()
		fields = self.handlers[self.phase](lock, row, checkpoint) or {}
		outcome = self._commit_unit(lock, row, checkpoint, fields, began=began)
		# The label `select` is for an error of the select unit itself, not of a later unit that fails before it starts.
		if self.phase == "select":
			self.phase = checkpoint["phase"]
		return outcome

	def _matches(self, row) -> bool:
		return bool(
			row
			and row.building_version == self.build_version
			and (self.slice_seq is None or self.slice_seq == _slice_seq(row))
		)

	def _commit_unit(
		self, lock, row, checkpoint: dict, fields: dict, *, waiting=False, began=None
	) -> str | None:
		if began is not None:  # the time of the unit, by the step that ran it (`select` is its own label)
			spent = checkpoint.setdefault("phase_ms", {})
			spent[self.phase] = spent.get(self.phase, 0) + round((_clock() - began) * 1000)
			if (
				"select" in checkpoint
			):  # the counters of the Build Summary: only a build that has a selector keeps them
				checkpoint["units"] = checkpoint.get("units", 0) + 1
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
				if "select" in checkpoint:
					checkpoint["stopped"] = checkpoint.get("stopped", 0) + 1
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
		# The select, c2 and compare steps read ledger rows, and a database error text holds the query: the class only.
		frappe.logger("payment_calendar").warning(
			"pcal2_rebuild failed class=%s phase=%s build_version=%s",
			type(exc).__name__,
			self.phase,
			self.build_version,
			exc_info=None if self.phase in _QUIET_PHASES else exc,
		)
		metrics.queue_alert("rebuild_failed", self.company, self._message(_detail(exc)), self.build_version)
		self._persist_failure(type(exc).__name__)
		return FAILED

	def _alert_before_raise(self, name: str) -> None:
		metrics.queue_alert(
			"rebuild_failed", self.company, self._message(f"class={name}"), self.build_version
		)

	def _message(self, detail: str) -> str:
		return f"rebuild_failed {detail} phase={self.phase or 'none'} build_version={self.build_version}"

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
				checkpoint = dict(row.rebuild_checkpoint or {})
				if self.phase == "select" and "select" in checkpoint:  # a retried build skips the selector
					checkpoint["select"] = {**checkpoint["select"], "done": True, "error": name}
					fields["rebuild_checkpoint"] = checkpoint
				if had_slot:
					checkpoint["needs_slot"] = True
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
		if window and self._outlier_page(lock, checkpoint, side, window):
			return None
		later = SIDES[SIDES.index(side) + 1 :]
		if later:
			cursor.update(side=later[0], after="")
			return None
		# The last unit of phase 1: the window and its outliers become visible together (A3).
		checkpoint.update(phase="invoices", cursor={}, hist={}, total=reads.invoice_count(self.company))
		return {"building_window_set": 1, **reads.window_fields(checkpoint["window"])}

	def _outlier_page(self, lock, checkpoint: dict, side: str, window) -> bool:
		"""Write the outlier terms of the next invoices after the cursor and move it; False when none is left.

		The set-based path (c2) goes first; when it is off, failed or spent, the old path reads the same range.
		Both write the same rows, so one phase can use both.
		"""
		cursor = checkpoint["cursor"]
		if self._admit_c2(checkpoint):
			self.phase = "c2"  # the label of an error and of its log; a unit that ends normally gives it back
			done = self._c2_page(lock, checkpoint, side, window)
			self.phase = "outliers"
			if done is not None:
				return done
		names = reads.invoice_page(self.company, INVOICE_DOCTYPE[side], cursor["after"])
		if not names:
			return False
		cursor["after"] = names[-1]
		self._write_outliers(
			lock, side, reads.outlier_rows(self.company, self.build_version, side, names, window)
		)
		return True

	def _admit_c2(self, checkpoint: dict) -> bool:
		"""True while the set-based path serves this unit. Reads the key, and ends c2 after a dead unit.

		It has side effects: it may lower `select.effective` (`_unit_mode`), adds the `c2` block to the checkpoint and
		ends c2 with `DeadResume` (`_c2_failed`: log, alert). The mode is the one the build froze at its start
		(`select.mode`), lowered by the key."""
		if _unit_mode(checkpoint) == "off":
			return False
		c2 = checkpoint.setdefault("c2", {})
		if c2.get("error"):
			return False
		if c2.get("dead_resumes", 0) >= C2_DEAD_RESUMES_MAX:
			self._c2_failed(c2, "DeadResume")
			return False
		return True

	def _c2_page(self, lock, checkpoint: dict, side: str, window) -> bool | None:
		"""One set-based unit: the terms outside the window of the next `n` invoices, in one query per kind.

		True: done (the page is written, or the unit did not start because it cannot finish in this slice).
		False: no invoice is left. None: the unit failed and was rolled back; the old path reads this range.
		"""
		c2, cursor = checkpoint["c2"], checkpoint["cursor"]
		if self._skip_start(c2.get("next_ms", 0)):
			self.deadline = 0.0  # this slice ends after its unit, with nothing written
			return True
		n = c2.get("n", OUTLIER_PAGE_START)
		started = _clock()
		with isolation.isolated(_C2_SAVEPOINT) as step:
			upper = reads.invoice_upper_bound(self.company, INVOICE_DOCTYPE[side], cursor["after"], n)
			if upper is None:
				return False
			rows = reads.outlier_rows_range(
				self.company, self.build_version, side, window, cursor["after"], upper
			)
			self._write_outliers(lock, side, rows)
		if step.error:
			self._c2_failed(c2, step.error)
			return None
		cursor["after"] = upper
		_c2_sized(c2, n, (_clock() - started) * 1000)
		return True

	def _c2_failed(self, c2: dict, error: Exception | str) -> None:
		"""End c2 for this build: class (and errno) only in the log and the alert (a database error text holds a name).

		`error` is the exception, or the word `DeadResume` for a dead unit."""
		name = error if isinstance(error, str) else type(error).__name__
		c2["error"] = name
		frappe.logger("payment_calendar").warning(
			"pcal2_c2 failed class=%s build_version=%s", name, self.build_version
		)
		# A dead unit is no failure of c2's own: no alert (the verdict says `no_evidence`).
		if name != "DeadResume":
			metrics.queue_alert(
				"open_selector_failed",
				self.company,
				f"c2 failed {_detail(error)} phase=outliers",
				self.build_version,
			)

	def _skip_start(self, next_ms: float) -> bool:
		"""A later unit of a slice does not start when its predicted time may not fit the job timeout (C2-PRF-1).

		The first unit of a slice always runs: the rule can never skip every unit.
		"""
		elapsed = time.monotonic() - self.started
		return (
			bool(self.units) and elapsed + 1.5 * next_ms / 1000 > jobs.LONG_TIMEOUT_S - _C2_TIMEOUT_MARGIN_S
		)

	def _write_outliers(self, lock, side: str, rows: list) -> None:
		if not rows:
			return
		doctype = INVOICE_DOCTYPE[side]
		keys = tuple(sorted({(doctype, row["invoice"]) for row in rows}))
		result = BuildResult((), (), keys, tuple(rows), (), ())
		writer.apply(lock, self.company, self.build_version, result)

	# -- phase 2: vouchers ------------------------------------------------------------------------

	def _invoices(self, lock, row, checkpoint: dict) -> None:
		cursor = checkpoint["cursor"]
		if cursor and "side" not in cursor:
			# A cursor this code does not know (the open-only shape of a later release): back to the full pass (C1-DEP-4).
			cursor.clear()
			checkpoint.update(carry=[], done=0, total=reads.invoice_count(self.company))
		if self._select_step(checkpoint):
			return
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

	# -- phase 2 head: the open selector (Design 6) ---------------------------------------------------

	def _select_step(self, checkpoint: dict) -> bool:
		"""Run one select unit while the selector is not done; True when this unit was a select unit.

		False: no selector, it is done, the key went `off`, or a dead unit ended it; the unit builds a page of
		invoices as before. A skipped start ends the slice with nothing written.
		"""
		select = checkpoint.get("select")
		if not select or select.get("done"):
			return False
		if _unit_mode(checkpoint) == "off":
			select["done"] = True  # the selector stops; the build ends as a plain full rebuild
			return False
		if select.get("dead_resumes", 0) >= SELECT_DEAD_RESUMES_MAX:
			self._select_failed(select, "DeadResume")
			return False
		self.phase = "select"
		if self._skip_start(select.get("next_ms", SELECT_FIRST_UNIT_MS)):
			self.deadline = 0.0
			return True
		self._select_unit(select)
		return True

	def _select_unit(self, select: dict) -> None:
		"""One unit of the selector from its cursor: read, store the candidates, size the next unit by this one's time.

		An error that is not the unit's own (timeout, deadlock, lost lock) leaves the unit to its caller. Any other
		error rolls the unit back to its savepoint and ends the selector: the build goes on with the full pass. A
		selector that is not done and has spent its budget (`_over_budget`) ends the same way, with `Budget`.
		"""
		started, counting, entries = _clock(), 0.0, select.get("company_entries")
		with isolation.isolated(_SELECT_SAVEPOINT) as step:
			unit = open_selector.select_unit(self.company, select["cursor"])
			stored = open_selector.store(self.company, self.build_version, unit.candidates)
			if (
				entries is None and unit.cursor.get("path") == "walk"
			):  # the budget is sized by the real row count
				counted = _clock()
				entries = open_selector.company_entries(self.company)
				# a count that was stopped (statement time): the capped path count sizes the budget
				if entries is None:
					entries = unit.cursor.get("company_rows", 0)
				counting = _clock() - counted  # not the time of the unit: it sizes the next page
		if step.error:
			self._select_failed(select, step.error)
		elif not unit.cursor["done"] and _progress(unit.cursor) == _progress(select["cursor"]):
			self._select_failed(
				select, "NoProgress"
			)  # a cursor that stands still would never end: the full pass runs
		else:
			_select_sized(select, unit, stored, (_clock() - started - counting) * 1000)
			if entries is not None:
				select["company_entries"] = entries
			if unit.cursor.get("fallback"):  # why the first unit took the walk (the Build Summary `fallback`)
				select["fallback"] = unit.cursor["fallback"]
			if not select["done"] and _over_budget(select):
				self._select_failed(select, "Budget")

	def _select_failed(self, select: dict, error: Exception | str) -> None:
		"""End the selector for this build: class (and errno) only in the log and the alert (an error text holds a name)."""
		name = error if isinstance(error, str) else type(error).__name__
		select.update(done=True, error=name)
		frappe.logger("payment_calendar").warning(
			"pcal2_select failed class=%s build_version=%s", name, self.build_version
		)
		metrics.queue_alert(  # every class, a dead unit too (Design 6); the c2 step is silent for a dead unit
			"open_selector_failed",
			self.company,
			f"select failed {_detail(error)} phase=select",
			self.build_version,
		)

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

	def _shadow(self, row, checkpoint: dict, result: BuildResult) -> None:
		"""The shadow compare of one chunk, before its write (Design 8): what the selector missed, and the outlier rows.

		It runs only while the selector is done and sound and the mode, read again for this chunk, is `shadow`
		(`select.effective` is lowered only by `_unit_mode`, so a key set to `off` stops the compare here). It has a
		savepoint of its own: an error that is not a timeout or a lost lock ends the compare for the build.
		"""
		select = checkpoint.get("select")
		if not select or not select.get("done") or select.get("error") or select.get("compare_error"):
			return
		if _unit_mode(checkpoint) != "shadow":
			return
		unit_phase, self.phase = self.phase, "compare"  # the label of an error and of its log
		found: dict = {}
		with isolation.isolated(_COMPARE_SAVEPOINT) as step:
			_shadow_missing(self.company, self.build_version, found, result, select.get("miss_rows", 0))
			_shadow_outliers(self.company, self.build_version, _compare_since(row), found, result)
		if step.error:
			select["compare_error"] = type(step.error).__name__
			frappe.logger("payment_calendar").warning(
				"pcal2_compare failed class=%s build_version=%s", select["compare_error"], self.build_version
			)
			metrics.queue_alert(
				"open_selector_failed",
				self.company,
				f"compare failed {_detail(step.error)} phase=compare",
				self.build_version,
			)
		else:
			for name, value in found.items():
				select[name] = select.get(name, 0) + value
		self.phase = unit_phase

	def _build_chunk(self, lock, row, checkpoint: dict, keys) -> None:
		keys = [tuple(key) for key in keys]
		closure = voucher_build.closure(self.company, self.build_version, keys)
		result = voucher_build.build(self.company, self.build_version, closure.batch, _window(row))
		self._shadow(row, checkpoint, result)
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


def _c2_sized(c2: dict, n: int, unit_ms: float) -> None:
	"""Count a finished c2 unit and size the next one by its time (Design 6): grow at most 2x, shrink at once.

	The next page is the number of invoices that fit `C2_UNIT_TARGET_MS` at the time one invoice took, between
	the start page and `OUTLIER_PAGE_INVOICES`. `next_ms` is the predicted time of the next unit.
	"""
	per_invoice = max(unit_ms, 0.0) / n
	c2["units"] = c2.get("units", 0) + 1
	c2["unit_max_ms"] = max(c2.get("unit_max_ms", 0), round(unit_ms))
	c2["n"] = _fit(n, per_invoice, OUTLIER_PAGE_START, OUTLIER_PAGE_INVOICES, C2_UNIT_TARGET_MS)
	c2["next_ms"] = round(c2["n"] * per_invoice)


def _select_sized(select: dict, unit, stored: int, unit_ms: float) -> None:
	"""Count a finished select unit and size the next one by its time (Design 6, C3-PRF-1).

	Two rates: ms per page row sizes the page (`limit`), ms per examined index entry sizes the scan bound
	(`scan`, never below `limit`). Each grows at most 2x per unit; a shrink applies at once. `next_ms` is the
	predicted time of the next unit: the larger of the two predictions.
	"""
	was_null_walk = unit.cursor["path"] == "walk" and not (select["cursor"].get("nulls") or {}).get("done")
	cursor = dict(unit.cursor)
	ms_row, ms_exam = unit_ms / max(unit.rows, 1), unit_ms / max(unit.examined, 1)
	cursor["limit"] = _fit(cursor["limit"], ms_row, SELECT_PAGE_MIN, SELECT_PAGE_MAX, SELECT_UNIT_TARGET_MS)
	cursor["scan"] = max(
		_fit(cursor["scan"], ms_exam, SELECT_SCAN_MIN, SELECT_SCAN_MAX, SELECT_UNIT_TARGET_MS),
		cursor["limit"],
	)
	select.update(
		cursor=cursor,
		done=bool(cursor["done"]),
		next_ms=round(max(cursor["limit"] * ms_row, cursor["scan"] * ms_exam)),
	)
	for name, value in (
		("units", 1),
		("ms", round(unit_ms)),
		("rows", unit.rows),
		("examined", unit.examined),
		("candidates", stored),
		("candidate_rows", unit.candidate_rows),
		("doubled", int(unit.doubled)),
		("aggregated", unit.aggregated),
		("null_rows", unit.rows if was_null_walk else 0),
	):
		select[name] = select.get(name, 0) + value
	select["unit_max_ms"] = max(select.get("unit_max_ms", 0), round(unit_ms))


def _progress(cursor: dict) -> tuple:
	"""The part of a select cursor that moves when a unit reads something: sizes and counters are left out."""
	return cursor.get("path"), cursor.get("no"), json.dumps(cursor.get("nulls"), sort_keys=True)


def _bump(found: dict, **counts) -> None:
	for name, value in counts.items():
		found[name] = found.get(name, 0) + value


def _shadow_missing(
	company: str, build_version: int, found: dict, result: BuildResult, held: int | None = None
) -> None:
	"""Count the vouchers of `result` that have rows and are no candidate, and store them as `miss` rows.

	`miss_overflow` counts only the keys that the cap left out: a key that the table holds already is neither stored nor
	overflow (`record_missing` returns `(stored, overflow)`). `held` is the checkpoint's running count of the build's
	miss rows (`select.miss_rows`, the sum of what each chunk stored): with it `record_missing` counts no row of the table
	for each chunk (up to `MISS_KEYS_MAX`).
	"""
	produced = {(item["voucher_type"], item["voucher_no"]) for item in result.items}
	missing = produced - open_selector.is_candidate(company, build_version, produced) if produced else set()
	stored, overflow = (
		open_selector.record_missing(company, build_version, sorted(missing), held) if missing else (0, 0)
	)
	_bump(
		found,
		built=len(result.voucher_keys),
		produced=len(produced),
		missing=len(missing),
		miss_overflow=overflow,
		miss_rows=stored,
	)


def _compare_since(row: state.IndexState) -> datetime | None:
	"""Invoices modified from here on may differ between phase 1b and the build for a good reason (Design 8).

	The bound is the invoice watermark of the build's start: the site maximum of the ledger's change column
	(`change_sources.site_max_change`), not the time of the start. On a quiet site it is far older than the start, so
	more invoices are left out of the compare: weaker coverage, never a false positive. A later bound would let in an
	invoice that was edited before the start and committed after phase 1b read it: one false `outlier_diff` for the
	build, so the old one is kept.
	"""
	return start_watermark(row, "invoice") or (
		get_datetime(row.building_started) if row.building_started else None
	)


def _shadow_outliers(
	company: str, build_version: int, since: datetime | None, found: dict, result: BuildResult
) -> None:
	"""Count the Outlier Term rows of `result` that differ from the rows phase 1b wrote (Design 8).

	On (side, invoice, term_idx, due_date, posting_date), for the invoices of `outlier_keys` that were not modified since
	the build started: those are changed by the replay, not by a defect of phase 1b.
	"""
	keys = set(result.outlier_keys) - _modified_since(result.outlier_keys, since)
	if not keys:
		return
	expected = {
		_outlier_key(row) for row in result.outliers if (INVOICE_DOCTYPE[row["side"]], row["invoice"]) in keys
	}
	table = frappe.qb.DocType(DOCTYPE_OUTLIER)
	stored = set()
	ordered = sorted(keys)
	for start in range(0, len(ordered), VOUCHERS_PER_TXN):
		names = sorted({name for _, name in ordered[start : start + VOUCHERS_PER_TXN]})
		for row in (
			frappe.qb.from_(table)
			.select(table.side, table.invoice, table.term_idx, table.due_date, table.posting_date)
			.where(table.company == company)
			.where(table.build_version == build_version)
			.where(table.invoice.isin(names))
			.run(as_dict=True)
		):
			if (INVOICE_DOCTYPE[row["side"]], row["invoice"]) in keys:
				stored.add(_outlier_key(row))
	_bump(found, outlier_diff=len(expected ^ stored))


def _outlier_key(row) -> tuple:
	return (
		row["side"],
		row["invoice"],
		int(row["term_idx"]),
		getdate(row["due_date"]),
		getdate(row["posting_date"]),
	)


def _modified_since(keys, since: datetime | None) -> set:
	"""The invoices of `keys` whose header was modified at or after `since`."""
	if since is None:
		return set()
	found = set()
	for doctype in {doctype for doctype, _ in keys}:
		invoice = frappe.qb.DocType(doctype)
		names = sorted(name for kind, name in keys if kind == doctype)
		for start in range(0, len(names), VOUCHERS_PER_TXN):
			rows = (
				frappe.qb.from_(invoice)
				.select(invoice.name)
				.where(invoice.name.isin(names[start : start + VOUCHERS_PER_TXN]))
				.where(invoice.modified >= since)
				.run()
			)
			found |= {(doctype, name) for (name,) in rows}
	return found


def _fit(current: int, ms_per_row: float, low: int, high: int, target_ms: float) -> int:
	"""The size for the next unit: twice the current at most, as many rows as fit `target_ms`, clamped."""
	fits = target_ms / ms_per_row if ms_per_row > 0 else float("inf")
	return int(max(low, min(high, 2 * current, fits)))


def _over_budget(select: dict) -> bool:
	"""True when the select units of the build have used up the budget of the selector (M7).

	The walk reads the against index of the whole site, so the work does not follow the company: more examined index
	entries than `SELECT_BUDGET_FACTOR` per company row plus `SELECT_BUDGET_MIN`, or more than `select.budget_ms` in the units, ends the selector (`Budget`): the build goes on with the full pass.
	`budget_ms` is `SELECT_BUDGET_MS` or, when more, `SLOW_SHARE` of the company's last phase 2 (`_select_budget_ms`,
	read once at the start of the build; a checkpoint without it uses `SELECT_BUDGET_MS`). The rows are the company's real count
	(`select.company_entries`, one index count in the first walk unit, up to `ENTRIES_COUNT_MAX`), so a company of
	millions of rows gets a budget in proportion. A small company on a very large site stops early, on purpose: the walk
	would read the whole site for it. Without that count (a build that began before it existed) the capped count of the
	path choice is the measure.
	"""
	rows = select.get("company_entries")
	if rows is None:
		rows = (select.get("cursor") or {}).get("company_rows", 0)
	return select.get("examined", 0) > SELECT_BUDGET_FACTOR * rows + SELECT_BUDGET_MIN or select.get(
		"ms", 0
	) > select.get("budget_ms", SELECT_BUDGET_MS)


def _detail(error: Exception | str) -> str:
	"""The failure part of an alert: `class=<Name>` (and `errno=<n>` of a database error); a word is the class."""
	return f"class={error}" if isinstance(error, str) else metrics.error_detail(error)


def _window(row: state.IndexState) -> dict:
	"""{side: (lmin, lmax)} of the building build; an empty side has none."""
	window = voucher_build.window_of(row, building=True)
	return {side: bounds for side, bounds in window.items() if not reads.is_empty(bounds)}
