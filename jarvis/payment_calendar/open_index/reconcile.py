"""Reconcile of the open-item index with the ledger (design 4.2, SC9, I-2, S-8, S-8a; plan T9; BN-9, BN-12).

The reconcile is the catch for every path that leaves no source row (BN-9). It walks the parties, compares what the
ledger says is open with what the index says, per (voucher, account, party) and in BOTH directions, and re-reads only
the vouchers that differ (T6 `build`, T7 `apply`). A re-read whose rows are equal to the stored ones writes nothing.

- `reconcile_parties(lock, company, party_keys, build_version)`: one unit of work in the CALLER's transaction. It
  never commits, so the delta (source 3) and the replay of a rebuild call it inside their own slice.
- `run_reconcile(company, full=...)`: the job. Party chunks of at most `RECONCILE_CHUNK_S` seconds, each its own
  writer lock and fenced transaction, committed alone; the `RECONCILE_PAUSE_S` pause is taken with NO lock held, so
  a delta can run between two chunks (RES-M2). The cursor in `reconcile_mark` is read again at every step. A job
  stops after `DELTA_SLICE_S` (or when the lock is busy after some work) and queues its continuation. A deadlock
  (`writer.WriteConflict`) runs the whole chunk again (`writer.retry_slice`, BN-35). A full run also rebuilds Open
  Day from Open Item (I-2), a chunk of keys per step.

Compare. The ledger side is `party_balances` (sums per account, against voucher and party), with the return folding
of the report and the open test of the index (`open_amounts`: rounded sums, both non-zero). A group whose against
voucher owns no ledger row (an order, a revaluation) cannot be placed on a voucher; the vouchers that wrote its rows
are re-read and compared by `row_hash` instead. A breach row has open 0 and is compared the same way. A term whose
due date no longer equals the invoice's (a raw edit of Payment Schedule) is a difference too.

Enumeration (BN-12). Phase `ple`: party names by keyset over the PLE `party` index (no GROUP BY party, party_type).
Phase `index`: (party_type, party) pairs of Open Item (its `company_build_party` index) that have no active ledger
row left, so a renamed or deleted party is found. Phase `open_day` (full runs): Open Day rebuilt from Open Item.

`reconcile_mark` (Index State JSON): `ple`, `unreconcile` = the start of the last finished run; `patch_log` =
[COUNT(*), MAX(creation)] of `tabPatch Log` at that start; `cursor` = {full, phase, after, started, patch_log, stats,
late} of a run in progress (`late` apart from `stats`, so the code before it reads the cursor back). A partial run
is skipped (SC9) when the ledger and Unreconcile Payment have no row newer than the mark less the overlap (a late
commit), and the Patch Log marker is unchanged.
"""

import copy
import time
from bisect import bisect_right
from dataclasses import asdict, dataclass, field, fields
from datetime import date, datetime
from decimal import Decimal

import frappe
from frappe.utils import get_datetime, now_datetime

from jarvis.payment_calendar.errors import TIMEOUTS
from jarvis.payment_calendar.open_index import (
	book_month,
	build_summary,
	change_sources,
	isolation,
	jobs,
	ledger_reads,
	metrics,
	rebuild,
	state,
	voucher_build,
	writer,
)
from jarvis.payment_calendar.open_index.constants import (
	DAY_TABLE,
	DELTA_SLICE_S,
	INSERT_CHUNK,
	INVOICE_DOCTYPE,
	ITEM_TABLE,
	OUTLIER_TABLE,
	OVERLAP,
	PS_PARENT_CHUNK,
	RECONCILE_CHUNK_S,
	RECONCILE_PAUSE_S,
	UNDATED,
)
from jarvis.payment_calendar.open_index.lock import LockLost, WriterBusy, writer_lock
from jarvis.payment_calendar.open_index.open_amounts import (  # the index's own open test
	_EXCHANGE_TYPES,
	is_open,
	round_amount,
)
from jarvis.payment_calendar.open_index.voucher_build import BuildResult
from jarvis.payment_calendar.v2 import switches

# Parties per chunk: the size follows the time of the last chunk, between these bounds.
CHUNK_START = 200
CHUNK_MIN = 10
CHUNK_MAX = 1000
PHASES = ("ple", "index", "open_day", "done")
_INVOICE_TYPES = frozenset(INVOICE_DOCTYPE.values())
_SIDE_OF = {doctype: side for side, doctype in INVOICE_DOCTYPE.items()}
_ZERO = Decimal(0)
_REPROOF_SAVEPOINT = "pcal_reconcile_reproof"
_OWN_ERRORS = (writer.WriteConflict, LockLost, WriterBusy, change_sources.SourceContractUnavailable)


@dataclass
class ReconcileStats:
	"""`differing`: vouchers the compare flagged. `reread`: vouchers rebuilt. `changed`: vouchers whose rows changed.
	`late`: of those, the vouchers with a ledger change after the start of the build that the run re-proves (only counted
	in that run, see `_Repair`).

	`day_missing`, `day_extra`, `day_wrong`: the Open Day rows the full run found absent, left over and different.
	"""

	parties: int = 0
	differing: int = 0
	reread: int = 0
	changed: int = 0
	late: int = 0
	rows: int = 0
	open_days: int = 0
	day_missing: int = 0
	day_extra: int = 0
	day_wrong: int = 0

	def add(self, other: "ReconcileStats") -> None:
		for item in fields(self):
			setattr(self, item.name, getattr(self, item.name) + getattr(other, item.name))


_LATE_KEY = "late"  # a cursor key of its own: the saved `stats` keep the fields the earlier code reads back


def _cursor_totals(cursor: dict) -> ReconcileStats:
	"""The run totals saved in a cursor (`stats` plus the late count kept beside it)."""
	return ReconcileStats(**{**cursor.get("stats", {}), "late": cursor.get(_LATE_KEY, 0)})


@dataclass
class ReconcileOutcome:
	"""`status`: done, continue (cursor saved, a continuation is queued), stopped (cursor saved, maintenance mode:
	nothing is queued), skipped, busy, no_index, aborted."""

	status: str
	stats: ReconcileStats = field(default_factory=ReconcileStats)


class RunFailed(RuntimeError):
	"""An unexpected error of a delta or reconcile job. The class is logged; the raw text (SQL, names) is dropped."""


# -- public -----------------------------------------------------------------------------------


def run_reconcile(company: str, *, full: bool = False) -> ReconcileOutcome:
	"""The reconcile of the CURRENT build of `company` (a job; one writer lock and one commit per chunk)."""
	run = _Run(company, full)
	try:
		return run.execute()
	except WriterBusy:
		return run.busy()
	except LockLost:
		frappe.db.rollback()
		return run.ended(ReconcileOutcome("aborted" if run.entered else "no_index", run.stats))
	except TIMEOUTS:
		frappe.db.rollback()
		run.emit("failed", error="Timeout")
		raise
	except Exception as exc:
		frappe.db.rollback()
		run.emit("failed", error=type(exc).__name__)
		raise report_failure("reconcile", company, exc) from None
	finally:
		metrics.flush_alerts()


def report_failure(op: str, company: str, exc: Exception, *, alert: bool = True) -> Exception:
	"""Log the class of an unexpected error of job `op`, queue an alert, and return what the job raises.

	An error of the open-item index itself carries fixed text and is returned as it is. Any other error may hold
	SQL or a name: it is replaced by `RunFailed` with the class only. Call it after the rollback. `alert=False` when the caller alerts on its own.
	"""
	name = type(exc).__name__
	frappe.logger("payment_calendar").warning("pcal2_%s failed class=%s", op, name)
	if alert:
		metrics.queue_alert("rebuild_failed", company, f"rebuild_failed class={name} where={op}")
	if isinstance(exc, _OWN_ERRORS):
		return exc
	return RunFailed(f"pcal2 {op} failed: {name}")


def reconcile_parties(
	lock, company: str, party_keys, build_version: int, late_after: datetime | None = None
) -> ReconcileStats:
	"""Compare and repair the open items of `party_keys` ((party_type, party)) in build `build_version`.

	Runs in the caller's transaction and never commits. `build_version` is the current build, or the building one
	for a replay: only that build is read and written, and Book Month is raised only for the current build.
	`late_after` (the re-proof of an `on` build only): the repaired vouchers with a ledger change after it are counted
	in `stats.late`.
	"""
	pairs = sorted({(party_type, party) for party_type, party in party_keys if party})
	stats = ReconcileStats(parties=len(pairs))
	if not pairs:
		return stats
	row = state.begin_write(lock)
	if not build_version or build_version not in (row.build_version, row.building_version):
		raise LockLost(f"Build {build_version} is neither the current nor the building build of the state.")
	differing, recheck = _Differ(company, build_version, pairs).vouchers()
	stats.differing = len(differing)
	stats.add(_Repair(lock, company, build_version, row, late_after).run(differing | recheck))
	return stats


def compare_to_index(company: str, build_version: int, result: BuildResult) -> tuple[set, dict]:
	"""(changed voucher keys, old rows) of a build `result` against the rows now stored: what a write would change."""
	old_items = _old_items(company, build_version, result.voucher_keys)
	old_outliers = _old_outliers(company, build_version, result.outlier_keys)
	return _changed(result, old_items, old_outliers), old_items


def book_months(company: str, changed: set, old_items: dict) -> set:
	"""G-1: the months the changed invoices leave (their old rows) and come to (their headers)."""
	invoices = [key for key in changed if key[0] in _INVOICE_TYPES]
	if not invoices:
		return set()
	months = set(book_month.months_of(company, invoices))
	for key in invoices:
		for old in old_items.get(key, {}).values():
			months.update(_month(day) for day in (old["due_date"], old["posting_date"]) if day)
	return months


def live_window(row, *, building: bool) -> dict:
	"""The window of a build without its empty sides (no window yet): a side with the (1, 0) sentinel has no bounds."""
	window = voucher_build.window_of(row, building=building)
	empty = rebuild.empty_sides(row, building=building)
	return {side: bounds for side, bounds in window.items() if side not in empty}


# -- the job ----------------------------------------------------------------------------------

_MORE = "more"  # a chunk is committed: another step follows
_DONE = "done"
_ELSEWHERE = "elsewhere"  # the cursor is gone: another run finished it


class _Run:
	"""A `run_reconcile`: steps of one writer lock each; the pause between two steps is taken outside the lock."""

	def __init__(self, company: str, full: bool):
		self.company = company
		self.full = full
		self.size = CHUNK_START
		self.stats = ReconcileStats()
		self.began = time.monotonic()
		self.entered = False  # a lock was granted
		self.started = False  # a step committed: the cursor in the state is ours (or a later run's)
		self.mode = "full" if full else "partial"
		self.lock = None
		self.build_version = 0
		self.day_keys: list | None = None  # Open Day keys of this run, in order, once planned
		self.phase = "ple"
		self.mark: dict = {}
		self.owes_reproof = (
			False  # a build was flipped while this full run was going: it is not that build's re-proof
		)
		self._late: datetime | None = None
		self._late_read = False

	def execute(self) -> ReconcileOutcome:
		while True:
			kind = self._step()
			if kind == _ELSEWHERE:
				return self.ended(ReconcileOutcome("done", self.stats))
			if isinstance(kind, ReconcileOutcome):
				return self.ended(kind)
			if kind == _DONE:
				self._queue_owed_reproof()  # no lock is held now
				return self.ended(ReconcileOutcome("done", self.stats))
			if kind != _MORE:
				return self._pause()
			time.sleep(RECONCILE_PAUSE_S)  # no lock is held: a delta may take it now

	def _step(self):
		"""One lock, one transaction, one commit. Returns `_MORE`, `_DONE`, an outcome, or `"pause"` (over budget)."""
		with writer_lock(self.company) as lock:
			self.entered = True
			self.lock = lock
			began = time.monotonic()
			result = writer.retry_slice(self._step_once)
		if isinstance(result, ReconcileOutcome) or result == _ELSEWHERE:
			return result
		kind, stats = result
		self.started = True
		self.stats.add(stats)
		if kind == _DONE:
			return _DONE
		self._resize(time.monotonic() - began)
		if self.phase != "done" and (
			switches.maintenance_on() or time.monotonic() - self.began > DELTA_SLICE_S
		):
			return "pause"
		return _MORE

	def _step_once(self):
		"""The work of one step from the committed state. A deadlock runs it again: it keeps nothing in memory."""
		row = state.begin_write(self.lock)
		if not row.build_version:
			frappe.db.rollback()
			return ReconcileOutcome("no_index")
		self.build_version = row.build_version
		mark = self.mark = self._mark_of(row)
		cursor = self._resumed(mark)
		if cursor is None:
			if self.started:
				frappe.db.rollback()
				return _ELSEWHERE
			if not self.full and self._skippable(mark):
				return self._skip(row)
			cursor = self._fresh_cursor()
		cursor = copy.deepcopy(cursor)
		if cursor["phase"] == "done":
			return self._finish(row, cursor)
		if cursor["phase"] == "open_day":
			stats = self._open_day_chunk(cursor)
		else:
			stats = self._party_chunk(cursor)
		self._save_step(row, cursor, stats)
		self.phase = cursor["phase"]
		return _MORE, stats

	def _mark_of(self, row) -> dict:
		"""The stored `reconcile_mark`, or {} when it was written on another clock.

		A mark and a cursor carry the system timezone of the clock that wrote them (`tz`; none = the timezone of
		the state row). After a timezone change the old times mean another instant: they would skip a run that
		is due, or set a watermark in the future. The run starts again and writes marks on the new clock.
		"""
		mark = row.reconcile_mark or {}
		if (mark.get("tz") or row.system_timezone) != state.system_timezone():
			return {}
		return mark

	def _resumed(self, mark: dict) -> dict | None:
		"""The saved cursor, when it can serve this run: a full cursor serves a partial run, not the reverse."""
		cursor = mark.get("cursor")
		if not isinstance(cursor, dict) or cursor.get("phase") not in PHASES:
			return None
		if not cursor.get("full") and self.full:
			return None
		self.full = bool(cursor["full"])
		return cursor

	def _fresh_cursor(self) -> dict:
		return {
			"full": self.full,
			"phase": "ple",
			"after": "",
			"started": now_datetime().isoformat(),
			"patch_log": _patch_marker(),
		}

	def _skippable(self, mark: dict) -> bool:
		"""SC9: nothing newer in sources 1-3 than the last run's start less the overlap, and no patch since."""
		if not mark.get("ple") or not mark.get("unreconcile") or mark.get("patch_log") is None:
			return False
		if mark["patch_log"] != _patch_marker():
			return False
		if change_sources.read_ple(self.company, get_datetime(mark["ple"]) - OVERLAP, limit=1).rows:
			return False
		return not change_sources.read_unreconcile(
			self.company, get_datetime(mark["unreconcile"]) - OVERLAP
		).rows

	def _skip(self, row) -> ReconcileOutcome:
		state.save(self.lock, row, {"last_reconcile_at": now_datetime(), "last_reconcile_outcome": "skipped"})
		self._commit()
		self.mode = "skipped"
		return ReconcileOutcome("skipped")

	def _party_chunk(self, cursor: dict) -> ReconcileStats:
		"""Read and repair the next chunk of parties."""
		pairs = self._advance(cursor)
		return reconcile_parties(self.lock, self.company, pairs, self.build_version, self._late_after(cursor))

	def _late_after(self, cursor: dict) -> datetime | None:
		"""The start watermark of the `on` build that this full run re-proves, or None (no re-proof, or no watermark).

		Read once per job. A read error is logged by class and means None: every repaired voucher then counts."""
		if not self.full:
			return None
		if not self._late_read:
			self._late_read = True
			with isolation.isolated(_REPROOF_SAVEPOINT) as step:
				self._late = build_summary.late_after(self.company, get_datetime(cursor["started"]))
			if step.error is not None:
				frappe.logger("payment_calendar").error(
					"pcal2_reconcile late_read_failed class=%s", type(step.error).__name__
				)
		return self._late

	def _save_step(self, row, cursor: dict, stats: ReconcileStats) -> None:
		"""Commit the cursor and run totals with the repairs from this step."""
		totals = _cursor_totals(cursor)
		totals.add(stats)
		saved = asdict(totals)
		# `late` is not saved in `stats`: the code before it fails on an unknown key there
		cursor[_LATE_KEY] = saved.pop("late")
		cursor["stats"] = saved
		state.save(
			self.lock, row, {"reconcile_mark": {**self.mark, "cursor": cursor, "tz": state.system_timezone()}}
		)
		self._commit()

	def _advance(self, cursor: dict) -> list:
		"""The next pairs of the phase; moves `cursor` past them (and to the next phase at the end)."""
		if cursor["phase"] == "ple":
			parties = _ple_parties(self.company, cursor["after"], self.size)
			if len(parties) < self.size:
				cursor.update(phase="index", after=["", ""])
			else:
				cursor["after"] = parties[-1]
			return _ple_pairs(self.company, parties)
		pairs = _index_pairs(self.company, self.build_version, tuple(cursor["after"]), self.size)
		if len(pairs) < self.size:
			cursor.update(phase="open_day" if self.full else "done", after=None)
		else:
			cursor["after"] = list(pairs[-1])
		return _without_ledger(self.company, pairs)

	def _resize(self, seconds: float) -> None:
		if seconds > RECONCILE_CHUNK_S:
			self.size = max(CHUNK_MIN, self.size // 2)
		elif seconds < RECONCILE_CHUNK_S / 2:
			self.size = min(CHUNK_MAX, self.size * 2)

	def _open_day_chunk(self, cursor: dict) -> ReconcileStats:
		"""I-2: Open Day rebuilt from Open Item, `INSERT_CHUNK` keys per step; the differences are counted."""
		days = _OpenDay(self.company, self.build_version)
		if cursor.get("day_build") != self.build_version:
			cursor.update(day_build=self.build_version, after=None)
			self.day_keys = None
		if self.day_keys is None:
			self.day_keys = days.plan()
		position = 0
		if after := cursor.get("after"):
			# Repairs can remove older keys. Resume by key even if the new plan is shorter.
			side, basis, day, kind = after
			position = bisect_right(self.day_keys, (side, basis, date.fromisoformat(day), kind))
		chunk = self.day_keys[position : position + INSERT_CHUNK]
		if position + len(chunk) == len(self.day_keys):
			cursor["phase"] = "done"
		if not chunk:
			return ReconcileStats()
		side, basis, day, kind = chunk[-1]
		cursor["after"] = [side, basis, day.isoformat(), kind]
		counts = days.repair(chunk)
		return ReconcileStats(
			open_days=sum(counts.values()),
			day_missing=counts["missing"],
			day_extra=counts["extra"],
			day_wrong=counts["wrong"],
		)

	def _pause(self) -> ReconcileOutcome:
		"""Over the slice budget, or the lock is busy after some work: the cursor is saved; queue the continuation.

		In maintenance mode nothing is queued: the cursor stays, the reconcile is marked as due, and the tick resumes it.
		"""
		if switches.maintenance_on():
			state.mark_reconcile_due(self.company)  # the cursor stays, and the tick resumes it
			return self.ended(ReconcileOutcome("stopped", self.stats))
		jobs.enqueue_reconcile(self.company, self.full)
		return self.ended(ReconcileOutcome("continue", self.stats))

	def busy(self) -> ReconcileOutcome:
		"""The lock is held elsewhere. After a committed chunk the run goes on in a new job."""
		frappe.db.rollback()
		if self.started:
			return self._pause()
		return self.ended(ReconcileOutcome("busy", self.stats))

	def _finish(self, row, cursor: dict):
		"""The last step: the marks of the finished run, and the one alert with the totals of the whole run."""
		now = now_datetime()
		started = get_datetime(cursor["started"])
		totals = _cursor_totals(cursor)
		saved = {
			"reconcile_mark": {
				"ple": cursor["started"],
				"unreconcile": cursor["started"],
				"patch_log": cursor["patch_log"],
				"tz": state.system_timezone(),
			},
			"last_reconcile_at": now,
			"last_reconcile_outcome": "repaired" if totals.changed or totals.open_days else "ok",
		}
		self.full = bool(cursor["full"])
		self.mode = "full" if self.full else "partial"
		if self.full:
			# The PLE watermark never moves back; the invoice watermark is never touched (4.2).
			saved["last_full_reconcile_at"] = now
			saved["ple_wm"] = max(row.ple_wm, started - OVERLAP) if row.ple_wm else started - OVERLAP
		reproof = self._record_reproof(started, totals) if self.full else None
		state.save(self.lock, row, saved)
		self._commit()
		self._queue_mismatch(totals)
		if reproof in ("miss", "unwritten"):
			self._queue_reproof_miss(totals, reproof)
		return _DONE, ReconcileStats()

	def _record_reproof(self, started: datetime, totals: ReconcileStats) -> str | None:
		"""The first full run that started after the flip of an `on` build is its re-proof.

		It writes one Build Summary row, `miss` when it repaired a voucher that no later ledger change explains, else
		`clean` (`build_summary.record_reproof`; `reproof_target` decides whether this run is that first run). The row
		is written in the transaction of the last step, so it commits with the marks. A failure never fails the
		reconcile and logs the class only. The alert says `unwritten` only when a run that WAS the re-proof repaired a
		voucher and could not write the row; a failed read of the target is a log line alone. A run that is no
		re-proof owes one when a build was flipped after it started (`_queue_owed_reproof`).
		Returns `miss`, `clean`, `unwritten`, or None (nothing to record).
		"""
		with isolation.isolated(_REPROOF_SAVEPOINT) as read:
			target = build_summary.reproof_target(self.company, started)
			self.owes_reproof = target is None and build_summary.reproof_owed(self.company, started)
		if read.error is not None:
			self.owes_reproof = False
			self._log_reproof_failure("reproof_read_failed", read.error)
			return None
		if target is None:
			return None
		with isolation.isolated(_REPROOF_SAVEPOINT) as step:
			verdict = build_summary.record_reproof(
				self.company, started, totals.changed, totals.late, totals.rows, totals.differing
			)
		if step.error is not None:
			self._log_reproof_failure("reproof_failed", step.error)
			return "unwritten" if _missed(totals) else None
		self._log_reproof(verdict, totals)
		return verdict

	def _log_reproof_failure(self, what: str, error: Exception) -> None:
		frappe.logger("payment_calendar").error("pcal2_reconcile %s class=%s", what, type(error).__name__)

	def _log_reproof(self, verdict: str | None, totals: ReconcileStats) -> None:
		"""One line for the result of a re-proof: ERROR for a miss (production keeps it), INFO for a clean one."""
		metrics.metrics_line(
			"reproof",
			self.company,
			level="error" if verdict == "miss" else "info",
			verdict=verdict or "none",
			vouchers=totals.changed,
			late=totals.late,
			missed=_missed(totals),
		)

	def _queue_owed_reproof(self) -> None:
		"""One more full run when a build was flipped while this one was going (its re-proof is still owed).

		The new run starts after the flip, so it is that build's re-proof; the cursor of this run is gone (it finished),
		so the next run starts fresh. In maintenance mode the full run is marked as due for the tick instead. No lock
		is held. A failure to queue is logged by class: the daily full run is the bound.
		"""
		if not self.owes_reproof:
			return
		try:
			if switches.maintenance_on():
				state.mark_full_reconcile_due(self.company)
			else:
				jobs.enqueue_reconcile(self.company, True)
		except TIMEOUTS:
			raise
		except Exception as exc:
			self._log_reproof_failure("reproof_requeue_failed", exc)

	def _queue_reproof_miss(self, totals: ReconcileStats, how: str) -> None:
		"""The alert of a re-proof that repaired a voucher: counts only, once a day (`metrics.queue_alert`)."""
		text = (
			f"reconcile_miss missed={_missed(totals)} late={totals.late} rows={totals.rows} "
			f"differing={totals.differing}"
		)
		metrics.queue_alert(
			"open_selector_reconcile_miss",
			self.company,
			text + (" evidence=unwritten" if how == "unwritten" else ""),
		)

	def _queue_mismatch(self, stats: ReconcileStats) -> None:
		"""OPS-m5: one alert for the run, with the totals and the count of each class."""
		if not (stats.changed or stats.open_days):
			return
		metrics.queue_alert(
			"reconcile_mismatch",
			self.company,
			f"reconcile_mismatch vouchers={stats.changed} rows={stats.rows} differing={stats.differing} "
			f"reread={stats.reread} open_day missing={stats.day_missing} extra={stats.day_extra} "
			f"wrong={stats.day_wrong}",
		)

	def ended(self, outcome: ReconcileOutcome) -> ReconcileOutcome:
		status = "lost" if outcome.status == "aborted" else outcome.status
		self.emit(status)
		return outcome

	def emit(self, outcome: str, **extra) -> None:
		"""The metrics line of the run: one on every way out (busy, no_index, lost, done, continue, failed)."""
		metrics.metrics_line(
			"reconcile",
			self.company,
			outcome=outcome,
			mode=self.mode,
			ms=int((time.monotonic() - self.began) * 1000),
			rows=self.stats.rows,
			vouchers=self.stats.changed,
			parties=self.stats.parties,
			**extra,
		)

	def _commit(self) -> None:
		self.lock.assert_held()
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- one chunk is one fenced transaction (SC9)


# -- compare ----------------------------------------------------------------------------------


class _Differ:
	"""Which vouchers of some parties the ledger and the index disagree on."""

	def __init__(self, company: str, build_version: int, pairs: list):
		self.company = company
		self.build_version = build_version
		self.pairs = pairs
		self.precision = voucher_build.precisions(company)[0]

	def vouchers(self) -> tuple[set, set]:
		"""(differing, recheck). `recheck` vouchers are re-read and compared by hash: no count says they differ."""
		expected, unplaced, foreign_groups = self._ledger()
		indexed, breaches = self._index()
		differing = set()
		for key in expected.keys() | indexed.keys():
			voucher = key[:2]
			if voucher in unplaced or key in foreign_groups:
				continue
			if voucher in breaches and key in expected:
				continue  # a breach row has open 0 by design; the re-read below decides
			if expected.get(key) != indexed.get(key):
				differing.add(voucher)
		differing |= self._moved_dates()
		return differing, unplaced | breaches | {key[:2] for key in foreign_groups}

	def _ledger(self) -> tuple[dict, set, set]:
		"""Amounts by account and party, owner-less targets and their writers, and groups with foreign rows only.

		The second set holds the writers of rows against an owner-less target AND the targets themselves: an order,
		a revaluation, or a Payroll Entry (v16 nets its rows onto the entry's own Open Item row, BN-30). They are
		re-read and compared by hash, whatever their type.

		The third set holds non-invoice groups without an active row written against the target by the target.
		Re-read those vouchers too. The builder decides whether a row can be placed, for example when it
		folds a stand-alone adjustment into the voucher's own rows.
		"""
		sums = ledger_reads.party_balances(self.company, self.pairs)
		targets = {target for row in sums if (target := _target_of(row))}
		owners = {(row[0], row[1]) for row in ledger_reads.ple_keys_any_state(self.company, list(targets))}
		orphans = targets - owners
		folded = self._returns(targets - orphans)
		totals: dict = {}
		owned_groups = set()
		for row in sums:
			target = _target_of(row)
			if target is None or target in orphans:
				continue
			target = (target[0], folded.get(target, target[1]))
			key = (*target, row.account, row.party_type, row.party)
			if row.has_own_row or target[0] in _INVOICE_TYPES:
				owned_groups.add(key)
			pair = totals.setdefault(key, [_ZERO, _ZERO])
			pair[0] += row.amount
			pair[1] += row.amount_in_account_currency
		return self._open(totals), self._writers(orphans) | orphans, totals.keys() - owned_groups

	def _open(self, totals: dict) -> dict:
		expected = {}
		exchange = self._exchange_journals(totals)
		for key, (company_sum, account_sum) in totals.items():
			company_open = round_amount(company_sum, self.precision)
			account_open = round_amount(account_sum, self.precision)
			if is_open(company_open, account_open, exchange=key[:2] in exchange):
				expected[key] = (company_open, account_open)
		return expected

	def _exchange_journals(self, totals: dict) -> set:
		"""{("Journal Entry", name)} of the entries whose voucher type is an exchange type, as `open_amounts` tests it."""
		names = sorted({key[1] for key in totals if key[0] == "Journal Entry"})
		kinds = ledger_reads.journal_voucher_types(self.company, names) if names else {}
		return {("Journal Entry", name) for name, kind in kinds.items() if kind in _EXCHANGE_TYPES}

	def _returns(self, targets: set) -> dict:
		"""{(doctype, credit note): original} of the invoices among `targets` that fold onto an original."""
		folded = {}
		for doctype in _INVOICE_TYPES:
			names = [name for target_type, name in targets if target_type == doctype]
			for note, original in ledger_reads.returns_against(self.company, doctype, names).items():
				folded[(doctype, note)] = original
		return folded

	def _writers(self, orphans: set) -> set:
		"""The vouchers of these parties that wrote rows against an owner-less target (an order, a revaluation)."""
		if not orphans:
			return set()
		wanted = set(self.pairs)
		rows = ledger_reads.ple_for_vouchers(self.company, list(orphans), by="against")
		return {
			(row.voucher_type, row.voucher_no)
			for group in rows.values()
			for row in group
			if (row.party_type, row.party) in wanted
		}

	def _index(self) -> tuple[dict, set]:
		wanted = set(self.pairs)
		indexed: dict = {}
		breaches: set = set()
		for chunk in _chunks(self.pairs, PS_PARENT_CHUNK):
			rows = frappe.db.sql(
				"SELECT voucher_type, voucher_no, account, party_type, party, "
				"CAST(SUM(open_company) AS CHAR) AS open_company, CAST(SUM(open_account) AS CHAR) AS open_account, "
				"MAX(kind = 'breach') AS breach "
				f"FROM `{ITEM_TABLE}` "  # nosemgrep: frappe-sql-format-injection -- constant table name
				"WHERE company = %(company)s AND build_version = %(build_version)s "
				"AND party_type IN %(types)s AND party IN %(parties)s "
				"GROUP BY voucher_type, voucher_no, account, party_type, party",
				{
					"company": self.company,
					"build_version": self.build_version,
					"types": _column(chunk, 0),
					"parties": _column(chunk, 1),
				},
				as_dict=True,
			)
			for row in rows:
				if (row.party_type, row.party) not in wanted:
					continue
				key = (row.voucher_type, row.voucher_no, row.account, row.party_type, row.party)
				indexed[key] = (Decimal(row.open_company), Decimal(row.open_account))
				if row.breach:
					breaches.add(key[:2])
		return indexed, breaches

	def _moved_dates(self) -> set:
		"""Vouchers with a term row whose due date is no longer the schedule's (or whose invoice is not submitted)."""
		moved = set()
		for doctype, rows in self._term_rows().items():
			names = sorted({row.voucher_no for row in rows})
			headers = ledger_reads.invoice_headers(self.company, doctype, names)
			schedules = {
				name: {term.idx: term.due_date for term in terms}
				for name, terms in ledger_reads.schedules(self.company, doctype, names).items()
			}
			for row in rows:
				header = headers.get(row.voucher_no)
				if header is None:
					moved.add((doctype, row.voucher_no))
				elif row.term_idx:
					if schedules.get(row.voucher_no, {}).get(row.term_idx) != row.due_date:
						moved.add((doctype, row.voucher_no))
				elif header.due_date != row.due_date:
					moved.add((doctype, row.voucher_no))
		return moved

	def _term_rows(self) -> dict:
		wanted = set(self.pairs)
		grouped: dict = {}
		for chunk in _chunks(self.pairs, PS_PARENT_CHUNK):
			rows = frappe.db.sql(
				"SELECT voucher_type, voucher_no, term_idx, due_date, party_type, party "
				f"FROM `{ITEM_TABLE}` "  # nosemgrep: frappe-sql-format-injection -- constant table name
				"WHERE company = %(company)s AND build_version = %(build_version)s AND kind = 'term' "
				"AND voucher_type IN %(invoices)s AND party_type IN %(types)s AND party IN %(parties)s",
				{
					"company": self.company,
					"build_version": self.build_version,
					"invoices": tuple(_INVOICE_TYPES),
					"types": _column(chunk, 0),
					"parties": _column(chunk, 1),
				},
				as_dict=True,
			)
			for row in rows:
				if (row.party_type, row.party) in wanted:
					grouped.setdefault(row.voucher_type, []).append(row)
		return grouped


# -- repair -----------------------------------------------------------------------------------


class _Repair:
	"""Re-read vouchers and write only the ones whose rows changed."""

	def __init__(self, lock, company: str, build_version: int, row, late_after: datetime | None = None):
		self.lock = lock
		self.company = company
		self.build_version = build_version
		self.row = row
		self.late_after = late_after
		self.current = build_version == row.build_version
		self.window = live_window(row, building=not self.current)

	def run(self, keys: set) -> ReconcileStats:
		stats = ReconcileStats()
		pending = sorted(keys)
		while pending:
			closure = voucher_build.closure(self.company, self.build_version, pending)
			if closure.batch:
				stats.add(self._batch(closure.batch))
			pending = closure.overflow
		return stats

	def _batch(self, batch: list) -> ReconcileStats:
		if not self.current:  # before the no-change exit (C2-COR-4)
			if failed := rebuild.note_replayed(self.row, self.company, self.build_version, batch):
				rebuild.record_mark_error(self.lock, self.row, failed)
		result = voucher_build.build(self.company, self.build_version, batch, self.window)
		changed, old_items = compare_to_index(self.company, self.build_version, result)
		stats = ReconcileStats(reread=len(result.voucher_keys), changed=len(changed))
		if not changed:
			return stats
		if self.late_after:
			stats.late = self._late_count(changed)
		applied = writer.apply(self.lock, self.company, self.build_version, _only(result, changed))
		stats.rows = applied.items_inserted + applied.items_deleted
		if self.current:
			self._raise_books(changed, old_items)
		return stats

	def _late_count(self, changed: set) -> int:
		"""How many of the repaired vouchers had a ledger change after `late_after` (the start of the re-proved build).

		The replay and the delta of that build read such a voucher again whatever the selector chose, so its repair is
		no selector miss. A read error is logged by class and counts none as late: the repair then reads as a miss.
		"""
		with isolation.isolated(_REPROOF_SAVEPOINT) as step:
			late = ledger_changed_after(self.company, changed, self.late_after)
		if step.error is not None:
			frappe.logger("payment_calendar").error(
				"pcal2_reconcile late_count_failed class=%s", type(step.error).__name__
			)
			return 0
		return len(late)

	def _raise_books(self, changed: set, old_items: dict) -> None:
		"""G-1: only the current build has books."""
		months = book_months(self.company, changed, old_items)
		if months:
			book_month.bump(self.company, months, self.row.invoice_wm, self.row.cache_token)


def _target_of(row) -> tuple[str, str] | None:
	"""The target of a party balance row; None when it lacks an against type or no (one rule, `ledger_reads.against_target`)."""
	return ledger_reads.against_target(row.against_voucher_type, row.against_voucher_no)


def _missed(totals: ReconcileStats) -> int:
	"""The repaired vouchers of a run that no later ledger change explains: the selector misses of a re-proof."""
	return max(totals.changed - totals.late, 0)


def ledger_changed_after(company: str, keys, after: datetime) -> set:
	"""The voucher `keys` ((voucher_type, voucher_no)) that have a ledger row of `company` written or changed after `after`.

	A voucher counts as the writer of a row and as the target of a row (against type and no); a row counts when its
	`creation` or its `modified` is later (a v16 unreconcile changes `modified` only). Delinked rows count too.
	"""
	table = frappe.qb.DocType(change_sources.PLE)
	moved = (table.creation > after) | (table.modified > after)
	by_type: dict = {}
	for voucher_type, voucher_no in keys:
		by_type.setdefault(voucher_type, []).append(voucher_no)
	found: set = set()
	for voucher_type, names in sorted(by_type.items()):
		for chunk in _chunks(names, PS_PARENT_CHUNK):
			base = frappe.qb.from_(table).where(table.company == company).where(moved)
			written = base.select(table.voucher_no).where(
				(table.voucher_type == voucher_type) & table.voucher_no.isin(chunk)
			)
			targeted = base.select(table.against_voucher_no).where(
				(table.against_voucher_type == voucher_type) & table.against_voucher_no.isin(chunk)
			)
			found |= {(voucher_type, no) for (no,) in written.run()}
			found |= {(voucher_type, no) for (no,) in targeted.run()}
	return found & set(keys)


def _old_items(company: str, build_version: int, voucher_keys) -> dict:
	"""{voucher key: {name: {hash, dates}}} of the rows now in the index for these vouchers."""
	by_type: dict = {}
	for voucher_type, voucher_no in voucher_keys:
		by_type.setdefault(voucher_type, []).append(voucher_no)
	found: dict = {}
	for voucher_type, names in sorted(by_type.items()):
		for chunk in _chunks(names, PS_PARENT_CHUNK):
			rows = frappe.db.sql(
				"SELECT name, voucher_no, row_hash, due_date, posting_date "
				f"FROM `{ITEM_TABLE}` "  # nosemgrep: frappe-sql-format-injection -- constant table name
				"WHERE company = %(company)s AND build_version = %(build_version)s "
				"AND voucher_type = %(voucher_type)s AND voucher_no IN %(names)s",
				{
					"company": company,
					"build_version": build_version,
					"voucher_type": voucher_type,
					"names": tuple(chunk),
				},
				as_dict=True,
			)
			for row in rows:
				found.setdefault((voucher_type, row.voucher_no), {})[row.name] = row
	return found


def _old_outliers(company: str, build_version: int, outlier_keys) -> dict:
	by_side: dict = {}
	for doctype, invoice in outlier_keys:
		by_side.setdefault(_SIDE_OF[doctype], []).append(invoice)
	found: dict = {}
	for side, invoices in sorted(by_side.items()):
		for chunk in _chunks(invoices, PS_PARENT_CHUNK):
			rows = frappe.db.sql(
				f"SELECT name, invoice FROM `{OUTLIER_TABLE}` "  # nosemgrep: frappe-sql-format-injection -- constant table name
				"WHERE company = %(company)s AND build_version = %(build_version)s "
				"AND side = %(side)s AND invoice IN %(invoices)s",
				{
					"company": company,
					"build_version": build_version,
					"side": side,
					"invoices": tuple(chunk),
				},
				as_dict=True,
			)
			for row in rows:
				found.setdefault((INVOICE_DOCTYPE[side], row.invoice), set()).add(row.name)
	return found


def _changed(result: BuildResult, old_items: dict, old_outliers: dict) -> set:
	"""The voucher keys whose Open Item rows (name and hash) or Outlier Term rows differ from the stored ones."""
	new_items: dict = {}
	for item in result.items:
		new_items.setdefault((item["voucher_type"], item["voucher_no"]), {})[item["name"]] = item["row_hash"]
	new_outliers: dict = {}
	for outlier in result.outliers:
		key = (INVOICE_DOCTYPE[outlier["side"]], outlier["invoice"])
		new_outliers.setdefault(key, set()).add(outlier["name"])
	changed = set()
	for key in result.voucher_keys:
		old = {name: row.row_hash for name, row in old_items.get(key, {}).items()}
		if old != new_items.get(key, {}):
			changed.add(key)
	for key in result.outlier_keys:
		if old_outliers.get(key, set()) != new_outliers.get(key, set()):
			changed.add(key)
	return changed


def _only(result: BuildResult, changed: set) -> BuildResult:
	"""The part of `result` that belongs to the changed vouchers: the writer replaces nothing else."""
	return BuildResult(
		voucher_keys=tuple(key for key in result.voucher_keys if key in changed),
		items=tuple(item for item in result.items if (item["voucher_type"], item["voucher_no"]) in changed),
		outlier_keys=tuple(key for key in result.outlier_keys if key in changed),
		outliers=tuple(
			row for row in result.outliers if (INVOICE_DOCTYPE[row["side"]], row["invoice"]) in changed
		),
		breaches=tuple(item for item in result.breaches if item[0] in changed),
		window_unknown=result.window_unknown,
	)


# -- Open Day (I-2) ---------------------------------------------------------------------------


class _OpenDay:
	"""Rebuild the Open Day rows of one build from Open Item, in chunks of keys, and count what was wrong."""

	def __init__(self, company: str, build_version: int):
		self.company = company
		self.build_version = build_version

	def plan(self) -> list:
		"""Every key Open Item implies and every key stored, in one order (read only)."""
		keys = self._wanted() | set(self._stored())
		return sorted(keys)

	def repair(self, chunk: list) -> dict:
		"""Recompute `chunk` (no commit) and count: absent, left over, different. Needs `state.begin_write`."""
		before = self._stored(chunk)
		writer.recompute_open_day(self.company, self.build_version, chunk)
		after = self._stored(chunk)
		return {
			"missing": len(after.keys() - before.keys()),
			"extra": len(before.keys() - after.keys()),
			"wrong": sum(1 for key in before.keys() & after.keys() if before[key] != after[key]),
		}

	def _stored(self, keys: list | None = None) -> dict:
		"""The stored rows; with `keys`, the rows of those keys (a read of their sides, bases and day range)."""
		where, values = "", {"company": self.company, "build_version": self.build_version}
		if keys:
			days = [key[2] for key in keys]
			where = " AND side IN %(sides)s AND date_basis IN %(bases)s AND day BETWEEN %(low)s AND %(high)s"
			values.update(
				sides=tuple({key[0] for key in keys}),
				bases=tuple({key[1] for key in keys}),
				low=min(days),
				high=max(days),
			)
		rows = frappe.db.sql(
			"SELECT side, date_basis, day, kind, CAST(open_company AS CHAR) AS open_company, item_count, voucher_count "
			f"FROM `{DAY_TABLE}` "  # nosemgrep: frappe-sql-format-injection -- constant table name
			f"WHERE company = %(company)s AND build_version = %(build_version)s{where}",  # nosemgrep: frappe-sql-format-injection -- fixed text
			values,
			as_dict=True,
		)
		stored = {
			(row.side, row.date_basis, row.day, row.kind): (
				Decimal(row.open_company),
				row.item_count,
				row.voucher_count,
			)
			for row in rows
		}
		if keys:
			wanted = set(keys)
			stored = {key: value for key, value in stored.items() if key in wanted}
		return stored

	def _wanted(self) -> set:
		"""The Open Day keys Open Item implies: dated terms and dues, adjustments on the undated day, posting terms."""
		scope = {"company": self.company, "build_version": self.build_version, "undated": UNDATED}
		base = f"FROM `{ITEM_TABLE}` WHERE company = %(company)s AND build_version = %(build_version)s "  # nosemgrep: frappe-sql-format-injection -- constant table name
		keys = {
			(row.side, "due", row.day, row.kind)
			for row in frappe.db.sql(
				"SELECT DISTINCT side, kind, CAST(IFNULL(due_date, %(undated)s) AS DATE) AS day "
				f"{base} AND kind IN ('term', 'due')",  # nosemgrep: frappe-sql-format-injection -- fixed text
				scope,
				as_dict=True,
			)
		}
		keys |= {
			(row.side, "due", UNDATED, "adjustment")
			for row in frappe.db.sql(  # nosemgrep: frappe-sql-format-injection -- fixed filter on ITEM_TABLE, all values bound
				f"SELECT DISTINCT side {base} AND kind = 'adjustment'",
				scope,
				as_dict=True,
			)
		}
		keys |= {
			(row.side, "posting", row.posting_date, "term")
			for row in frappe.db.sql(
				f"SELECT DISTINCT side, posting_date {base} AND kind = 'term' AND is_opening = 0 "  # nosemgrep: frappe-sql-format-injection -- fixed text
				"AND voucher_type IN %(invoices)s AND posting_date IS NOT NULL",
				{**scope, "invoices": tuple(_INVOICE_TYPES)},
				as_dict=True,
			)
		}
		return keys


# -- enumeration (BN-12) and small reads ------------------------------------------------------


def _ple_parties(company: str, after: str, limit: int) -> list[str]:
	"""The next `limit` party names after `after` that have an active ledger row (keyset over the `party` index)."""
	hint = ledger_reads.party_index_hint(company)  # same hint rule as the T17 reads
	rows = frappe.db.sql(
		f"SELECT party FROM `tabPayment Ledger Entry`{hint}"  # nosemgrep: frappe-sql-format-injection -- constant index name
		"WHERE company = %(company)s AND delinked = 0 AND party > %(after)s "
		"GROUP BY party ORDER BY party LIMIT %(limit)s",
		{"company": company, "after": after, "limit": limit},
	)
	return [row[0] for row in rows]


def _ple_pairs(company: str, parties: list[str]) -> list[tuple[str, str]]:
	"""The (party_type, party) pairs of these party names (the type is resolved here, never in the keyset)."""
	return sorted(ledger_reads.party_pairs_of(company, parties))


def _index_pairs(company: str, build_version: int, after: tuple, limit: int) -> list[tuple[str, str]]:
	"""The next `limit` (party_type, party) pairs of Open Item after `after`, in index order."""
	rows = frappe.db.sql(
		f"SELECT party_type, party FROM `{ITEM_TABLE}` "  # nosemgrep: frappe-sql-format-injection -- constant table name
		"WHERE company = %(company)s AND build_version = %(build_version)s "
		"AND (party_type > %(type)s OR (party_type = %(type)s AND party > %(party)s)) "
		"GROUP BY party_type, party ORDER BY party_type, party LIMIT %(limit)s",
		{
			"company": company,
			"build_version": build_version,
			"type": after[0],
			"party": after[1],
			"limit": limit,
		},
	)
	return [(row[0], row[1]) for row in rows]


def _without_ledger(company: str, pairs: list) -> list:
	"""The pairs with no active ledger row: phase `ple` never saw them (a rename, a delete, a delink)."""
	have = ledger_reads.ledger_pairs(company, pairs)
	return [pair for pair in pairs if pair not in have]


def _patch_marker() -> list:
	"""[COUNT(*), MAX(creation)] of the Patch Log: any patch run since changes it (ruling #7)."""
	count, newest = frappe.db.sql("SELECT COUNT(*), MAX(creation) FROM `tabPatch Log`")[0]
	return [int(count), newest.isoformat() if newest else None]


def _month(day: date) -> date:
	return date(day.year, day.month, 1)


def _column(chunk, index: int) -> tuple:
	return tuple(dict.fromkeys(item[index] for item in chunk))


def _chunks(items: list, size: int):
	for start in range(0, len(items), size):
		yield items[start : start + size]
