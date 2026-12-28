"""One delta run of the open-item index (design 4.2, SC2, SC8, G-1, I-3; plan T10; BN-16, BN-25, BN-31, BN-33).

A run reads the change sources from the watermark less the overlap, re-reads the vouchers they name (T6) and
writes them (T7), all under the writer lock. Each SLICE is one transaction:

    begin_write -> read a page -> drop seen rows -> keys -> reconcile source-3 parties -> build -> apply
    -> Book Month bump -> cursors, watermarks, seen-set -> assert_held -> commit

`writer.apply` and `reconcile_parties` never commit: the slice commits once, so a crash leaves the old
watermark and the old rows together. A deadlock (`writer.WriteConflict`) rolls the slice back and
`writer.retry_slice` runs it again from the committed cursors (BN-35). Past `DELTA_SLICE_S` the run stops after a commit and returns `continue`;
the normal delta then queues its own continuation (more than one continuation alerts `delta_over_budget`).

Target mode (`target` = the building version, the replay of a rebuild): same reads, but every position lives in
`rebuild_checkpoint["replay"]`: `ple` and `invoice` cursors, `reached` (watermark per source), `seen` (its own
seen-set; the delta seen-set is never read or written, A2). The run writes the building build only; no Book
Month, no threshold, no `last_delta_*`, no current watermark; and it never enqueues anything (the caller
decides). With `lock`, the run uses the lock the caller holds: no new grant, no release, no flush of alerts.

A voucher set larger than `VOUCHERS_PER_TXN` goes to `ple_cursor["carry"]` and is built by the next slices
(committed with the cursor, so nothing is lost); the watermark waits until the carry is empty. `window_recompute`
(in `rebuild_checkpoint`) names the sides whose first invoice arrived while a rebuild runs (BN-31): the flip
must choose their window again.
"""

import copy
import json
import time
from dataclasses import dataclass
from datetime import datetime, timedelta

import frappe
from frappe.utils import get_datetime, now_datetime

from jarvis.payment_calendar.errors import TIMEOUTS
from jarvis.payment_calendar.open_index import (
	book_month,
	change_sources,
	jobs,
	ledger_reads,
	metrics,
	rebuild,
	reconcile,
	state,
	voucher_build,
	writer,
)
from jarvis.payment_calendar.open_index.constants import (
	DELTA_SLICE_S,
	INVOICE_DOCTYPE,
	OVERLAP,
	REBUILD_SHARE,
	REBUILD_SHARE_MIN_ROWS,
	REBUILD_VOUCHERS,
	SEEN_SET_MAX_BYTES,
)
from jarvis.payment_calendar.open_index.lock import LockLost, WriterBusy, writer_lock
from jarvis.payment_calendar.v2 import jobs as v2_jobs
from jarvis.payment_calendar.v2 import switches

PAGE_LIMIT = change_sources.PAGE_LIMIT
DONE, CONTINUE, BUSY, NO_INDEX, REBUILD_STARTED = "done", "continue", "busy", "no_index", "rebuild_started"
_MORE = "more"  # inside a run: another slice follows at once
_INVOICE_TYPES = frozenset(INVOICE_DOCTYPE.values())
_SIDE_OF = {doctype: side for side, doctype in INVOICE_DOCTYPE.items()}
_SOURCES = ("ple", "invoice", "unreconcile", "ral")
# PERF-M2: a party of a cancelled voucher with more active ledger rows than this is not reconciled inside the
# slice (one slice is one transaction); the reconcile job takes it (its chunks have their own budget).
SOURCE3_PARTY_ROWS = 20_000


@dataclass
class DeltaOutcome:
	"""`status`: done, continue, busy, no_index, rebuild_started. The counts are for the metrics line and tests.

	`deferred`: parties of cancelled vouchers left to the reconcile job because they are too large for a slice;
	`deferred_parties`: those parties, as sorted (party_type, party) pairs (the shadow build needs them at the flip).
	"""

	status: str
	slices: int = 0
	vouchers: int = 0
	rows: int = 0
	deferred: int = 0
	deferred_parties: tuple = ()


# -- public -----------------------------------------------------------------------------------


def run_delta(company: str, *, requeued: bool = False, target: int | None = None, lock=None) -> DeltaOutcome:
	"""Run a delta of `company`: the normal one, or (with `target`) the replay into a building build.

	Call it at the start of a transaction: the reads of the first slice must see what is committed now.
	"""
	if lock is not None:
		return _held_run(company, target, lock)
	try:
		outcome = _with_own_lock(company, requeued, target)
	finally:
		metrics.flush_alerts()
	if target is None:
		if switches.maintenance_on():  # in maintenance nothing is queued
			if outcome.deferred:
				state.mark_reconcile_due(company)  # the reconcile of the large parties is not lost
		else:
			_after_run(company, outcome, requeued)
	return outcome


def _held_run(company: str, target: int | None, lock) -> DeltaOutcome:
	started = time.monotonic()
	try:
		return _Run(company, target, lock).execute()
	except LockLost:
		_emit(company, "lost", started, target)
		raise


def _with_own_lock(company: str, requeued: bool, target: int | None) -> DeltaOutcome:
	started = time.monotonic()
	try:
		with writer_lock(company) as held:
			return _Run(company, target, held).execute()
	except WriterBusy:
		_emit(company, BUSY, started, target)
		if target is None and not requeued and not switches.maintenance_on():
			jobs.enqueue_delta(company, requeued=True)  # once: a second busy lock waits for the schedule
		return DeltaOutcome(BUSY)
	except LockLost:
		frappe.db.rollback()
		_emit(company, "lost", started, target)
		if target is not None:
			raise  # a replay has only done, continue, busy: the caller decides what a lost fence means
		return DeltaOutcome(NO_INDEX if state.get(company) is None else BUSY)


def _after_run(company: str, outcome: DeltaOutcome, requeued: bool) -> None:
	"""What a normal run queues after its lock is gone: its continuation, the reconcile of large parties, a late change."""
	if outcome.deferred:
		jobs.enqueue_reconcile(company, False)
	if outcome.status in (DONE, CONTINUE):
		# A rebuild whose chain died restarts on the next delta. Not inside `_admit`: it takes the writer lock,
		# which the run holds there.
		rebuild.resume_if_dead(company)
	if outcome.status == CONTINUE:
		jobs.enqueue_delta(company)
	elif outcome.status == DONE and not requeued and _late_change(company):
		jobs.enqueue_delta(company, requeued=True)  # once: a change that landed while this job ran (RES-M3)


def _late_change(company: str) -> bool:
	"""True when a source of `company` holds a change newer than its stored watermark (a cheap read of one row each).

	The enqueue of a delta is dropped while a job of the same id is STARTED, so a change that lands during a run
	would wait for the next trigger. The check runs after the lock is released, in a new snapshot.
	"""
	frappe.db.rollback()
	row = state.get(company)
	if row is None or not row.build_version:
		return False
	after = timedelta(microseconds=1)
	try:
		if row.ple_wm and change_sources.read_ple(company, row.ple_wm + after, limit=1).rows:
			return True
		for source, reader in (
			("unreconcile", change_sources.read_unreconcile),
			("ral", change_sources.read_ral),
		):
			wm = getattr(row, f"{source}_wm")
			if wm and reader(company, wm + after).rows:
				return True
	except change_sources.SourceContractUnavailable:
		return False
	return False


def _enqueue_duck_turn(company: str) -> None:
	from jarvis.payment_calendar.duck import gate
	from jarvis.payment_calendar.duck.jobs import enqueue_turn

	if switches.triggers_allowed() and not gate.stopped():
		enqueue_turn(company)


def _emit(company: str, outcome: str, started: float, target: int | None, **fields) -> None:
	"""The metrics line of a run (OPS-M4): one on every way out of a delta."""
	metrics.metrics_line(
		"delta",
		company,
		outcome=outcome,
		replay=target is not None,
		ms=int((time.monotonic() - started) * 1000),
		**fields,
	)


# -- one run ----------------------------------------------------------------------------------


class _Run:
	"""Slices under one held lock, until the work is done, the budget is spent or a rebuild starts."""

	def __init__(self, company: str, target: int | None, lock):
		self.company = company
		self.target = target
		self.lock = lock
		self.started = time.monotonic()
		self.outcome = DeltaOutcome(DONE)
		self.parties_done: set = set()  # source 3: once per party per run (one process)
		self.deferred: set = set()  # source 3: parties too large for a slice, left to the reconcile job

	def execute(self) -> DeltaOutcome:
		try:
			while True:
				step = self._slice()
				self.outcome.slices += 1
				if step != _MORE:
					self.outcome.status = step
					break
		except LockLost:
			frappe.db.rollback()
			raise  # the caller reports a lost lock
		except TIMEOUTS:
			frappe.db.rollback()
			self._emit("failed", error="Timeout")
			raise
		except Exception as exc:
			frappe.db.rollback()  # before the lock goes: the next writer starts clean
			self._emit("failed", error=type(exc).__name__)
			# A replay belongs to a rebuild, which alerts on its own; the class of both is logged.
			raise reconcile.report_failure("delta", self.company, exc, alert=self.target is None) from None
		self.outcome.deferred = len(self.deferred)
		self.outcome.deferred_parties = tuple(sorted(self.deferred, key=change_sources.party_sort_key))
		self._emit(self.outcome.status, deferred=self.outcome.deferred)
		return self.outcome

	def _emit(self, outcome: str, **fields) -> None:
		if outcome == CONTINUE and switches.maintenance_on():
			fields.setdefault(
				"reason", "maintenance"
			)  # the stop was the maintenance check, not the time budget
		_emit(
			self.company,
			outcome,
			self.started,
			self.target,
			slices=self.outcome.slices,
			vouchers=self.outcome.vouchers,
			rows=self.outcome.rows,
			**fields,
		)

	def _slice(self) -> str:
		"""One slice; a deadlock (`WriteConflict`, BN-35) runs it again from the last committed cursor."""
		parties, deferred = set(self.parties_done), set(self.deferred)

		def forget_the_attempt():
			self.parties_done = set(parties)  # the retry must reconcile the same parties again
			self.deferred = set(deferred)

		return writer.retry_slice(lambda: _Slice(self).go(), reset=forget_the_attempt)

	def over_budget(self) -> bool:
		"""The slice budget is spent, or maintenance mode is on (the run then ends after its commit)."""
		return time.monotonic() - self.started >= DELTA_SLICE_S or switches.maintenance_on()


class _Slice:
	"""One transaction of a run."""

	def __init__(self, run: _Run):
		self.run = run
		self.company = run.company
		self.lock = run.lock
		self.target = run.target
		self.row = None
		self.pos = None
		self.build = 0
		self.carry: list = []
		self.rows: list = []  # unseen ledger rows of both reads
		self.invoice_rows: list = []
		self.small_keys: set = set()
		self.ral_keys: set = set()
		self.fresh = False  # first slice of a run
		self.from_carry = False
		self.months: set = set()
		self.first_sides: set = set()
		self.batch: list = []

	# -- steps ----------------------------------------------------------------------------------

	def go(self) -> str:
		self.row = state.begin_write(self.lock)  # the fence, before any other statement
		verdict = self._admit()
		if verdict:
			return verdict
		self.pos = _Position(self.row, self.target)
		self.build = self.target or self.row.build_version
		self.fresh = self.pos.ple is None
		self.ple = self.pos.ple or _new_cursor(self.pos.run_from("ple"))
		self.invoice = self.pos.invoice or _new_cursor(self.pos.run_from("invoice"))
		if self.fresh and self._over_threshold():
			return self._start_rebuild("threshold")
		keys = self._keys()
		self._reconcile_parties()
		self._build_and_apply(keys)
		return self._finish()

	def _admit(self) -> str | None:
		row = self.row
		if self.target is not None:
			if row.building_version != self.target:
				raise LockLost(f"Build {self.target} is not the building build of the state.")
			return None
		if not row.build_version:
			frappe.db.rollback()
			return (
				DONE if row.building_version else NO_INDEX
			)  # a first fill is filled by its own replay (BN-16)
		if row.building_version:
			return None
		reason = state.rebuild_reason(row)
		if reason is None and any(getattr(row, f"{source}_wm") is None for source in _SOURCES):
			reason = "format"  # no watermark: the index cannot be caught up, build it again
		return self._start_rebuild(reason) if reason else None

	def _start_rebuild(self, reason: str) -> str:
		"""`start_rebuild` with the held lock commits this transaction: that commit is the slice's commit."""
		if rebuild.start_rebuild(self.company, reason, lock=self.lock):
			return REBUILD_STARTED
		frappe.db.rollback()
		return BUSY

	def _over_threshold(self) -> bool:
		if self.target is not None or self.row.building_version:
			return False
		limit = REBUILD_VOUCHERS
		index_rows = self.row.index_rows or 0
		if index_rows >= REBUILD_SHARE_MIN_ROWS:
			limit = min(limit, int(REBUILD_SHARE * index_rows))
		# BN-38: count only rows newer than the committed watermark. The overlap rows are read and applied, but a
		# rebuild that just flipped would count them again and start itself again. `count_vouchers_bounded` reads
		# `>= since`, so one microsecond later makes the bound "strictly greater than ple_wm". No watermark: keep
		# the overlap start (the admit step rebuilds for a missing watermark before this runs).
		ple_wm = self.row.ple_wm
		since = ple_wm + timedelta(microseconds=1) if ple_wm else get_datetime(self.ple["run_from"])
		return change_sources.count_vouchers_bounded(self.company, since, limit) > limit

	def _keys(self) -> set:
		"""The vouchers of this slice: the carry, or what the sources name now."""
		carry = [tuple(key) for key in self.ple.get("carry") or ()]
		if carry:
			self.from_carry = True
			return set(carry)
		self.rows = self._read(self.ple, change_sources.read_ple)
		self.invoice_rows = self._read(self.invoice, change_sources.read_invoice_ple)
		self._read_small()
		keys = set(self.small_keys)
		for row in self.rows:
			keys |= _row_keys(row)
		for row in self.invoice_rows:
			keys |= {key for key in _row_keys(row) if key[0] in _INVOICE_TYPES}
		return keys

	def _read(self, cursor: dict, reader) -> list:
		"""A page after the cursor; the cursor moves. Returns the rows the seen-set does not know."""
		if cursor["done"]:
			return []
		after = (get_datetime(cursor["value"]), cursor["name"]) if cursor["value"] else None
		page = reader(self.company, get_datetime(cursor["run_from"]), after=after, limit=PAGE_LIMIT)
		if page.rows:
			cursor["value"], cursor["name"] = page.last[0].isoformat(), page.last[1]
			cursor["max"] = _iso(_later(_parse(cursor["max"]), page.max_change))
		cursor["done"] = not page.more
		return [row for row in page.rows if not self.pos.seen.contains(row["name"], row["change"])]

	def _read_small(self) -> None:
		"""Sources 2 and 6: small tables, read whole in the first slice of a run; their marks wait for the end."""
		if self.ple["small"] is not None:
			return
		marks = {}
		for source, reader in (
			("unreconcile", change_sources.read_unreconcile),
			("ral", change_sources.read_ral),
		):
			page = reader(self.company, change_sources.run_from(self.pos.wm(source)))
			self.small_keys |= page.keys
			if source == "ral":
				self.ral_keys = set(page.keys)
			marks[source] = _iso(change_sources.next_watermark(page.max_change, source))
		self.ple["small"] = marks

	def _reconcile_parties(self) -> None:
		"""Source 3: the parties of cancelled vouchers, reconciled at once (BN-33: no commit inside)."""
		rows = [*self.rows, *self.invoice_rows]
		parties = (
			change_sources.cancelled_parties(self.company, rows, self.run.parties_done) if rows else set()
		)
		if not parties:
			return
		self.run.parties_done |= parties
		counts = ledger_reads.party_row_counts(self.company, parties, SOURCE3_PARTY_ROWS)
		large = {party for party, total in counts.items() if total > SOURCE3_PARTY_ROWS}
		self.run.deferred |= large  # never a poison pill: the reconcile job reads it in chunks of its own
		if parties - large:
			reconcile.reconcile_parties(self.lock, self.company, parties - large, self.build)

	def _build_and_apply(self, keys: set) -> None:
		closure = voucher_build.closure(self.company, self.build, keys)
		self.carry = [list(key) for key in closure.overflow]
		self.batch = closure.batch
		if not closure.batch:
			return
		if self.target is not None:
			if failed := rebuild.note_replayed(
				self.row, self.company, self.target, closure.batch
			):  # built: late, no miss
				self.pos.mark_failed(failed)
		result = voucher_build.build(self.company, self.build, closure.batch, self._window())
		self.months = self._months(result)
		self.first_sides = self._first_invoice_sides()
		stats = writer.apply(self.lock, self.company, self.build, result)
		self.run.outcome.vouchers += len(result.voucher_keys)
		self.run.outcome.rows += stats.rows_delta

	def _window(self) -> dict:
		return reconcile.live_window(self.row, building=self.target is not None)

	# -- Book Month (G-1) -----------------------------------------------------------------------

	def _months(self, result) -> set:
		"""Months an invoice leaves or comes to. Only the current build has books (BN-16).

		A candidate is an invoice a changed ledger row names (a payment alone does not move an invoice between
		months). It raises its months only when this write changes its rows: a re-read that finds the stored rows
		(a Repost Accounting Ledger stays inside its overlap for hours) raises nothing (CDX-8). Read before
		`apply`, which deletes the old rows.
		"""
		if self.target is not None:
			return set()
		invoices = {key for key in self.batch if key[0] in _INVOICE_TYPES}
		if not self.from_carry:  # a carry slice cannot tell what changed: all its invoices count
			changed = {
				(row["voucher_type"], row["voucher_no"]) for row in (*self.rows, *self.invoice_rows)
			} | self.ral_keys
			invoices &= changed | _originals(self.company, changed & invoices)
		if not invoices:
			return set()
		rewritten, old_items = reconcile.compare_to_index(self.company, self.build, result)
		return reconcile.book_months(self.company, invoices & rewritten, old_items)

	# -- first invoice of an empty side (BN-25, BN-31) ------------------------------------------

	def _first_invoice_sides(self) -> set:
		"""Empty sides (no window) that get a K-44 invoice in this batch."""
		sides = set()
		for side in rebuild.empty_sides(self.row, building=self.target is not None):
			doctype = INVOICE_DOCTYPE[side]
			names = [name for voucher_type, name in self.batch if voucher_type == doctype]
			headers = ledger_reads.invoice_headers(self.company, doctype, names) if names else {}
			if any(voucher_build.writes_ledger(header, self.company) for header in headers.values()):
				sides.add(side)
		return sides

	def _recompute_sides(self) -> set:
		"""The sides a running rebuild must choose a window for again; the rebuild's own window may have it."""
		if not self.row.building_version:
			return set()
		if self.target is not None:
			return self.first_sides
		if not self.row.building_window_set:
			return self.first_sides  # its phase 1 may have chosen the window already: choose again
		return self.first_sides & rebuild.empty_sides(self.row, building=True)

	# -- end of the slice -----------------------------------------------------------------------

	def _finish(self) -> str:
		more = bool(self.carry) or not (self.ple["done"] and self.invoice["done"])
		over = more and self.run.over_budget()
		marks = self._marks(finished=not more)
		if self.months:
			wm = marks.get("invoice") or self.row.invoice_wm
			book_month.bump(self.company, self.months, wm, self.row.cache_token)
		start = bool(self.first_sides) and self.target is None and not self.row.building_version
		recompute = self._recompute_sides()
		if recompute:
			self.pos.mark_recompute(recompute)
		self._cursors(more, over)
		self.pos.save(self.lock, self.row, self.ple, self.invoice, marks, self._seen(marks), more)
		self.lock.assert_held()  # a lost lock stops here, before the commit
		if switches.triggers_allowed():
			if self.months:
				frappe.db.after_commit.add(v2_jobs.enqueue_warm)
			if self.target is None:
				frappe.db.after_commit.add(lambda: _enqueue_duck_turn(self.company))
		if start and rebuild.start_rebuild(self.company, "side_first_invoice", lock=self.lock):
			return REBUILD_STARTED  # the start committed this slice
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- save the delta slice before its after-commit jobs run
		if not more:
			return DONE
		return CONTINUE if over else _MORE

	def _cursors(self, more: bool, over: bool) -> None:
		if not more:
			self.ple = self.invoice = None
			return
		self.ple["carry"] = self.carry
		if over and not switches.maintenance_on():  # a maintenance stop is no spent budget: no alert
			self.ple["conts"] += 1
			if self.target is None and self.ple["conts"] > 1:
				metrics.queue_alert("delta_over_budget", self.company, "delta_over_budget continuations=2")

	def _marks(self, *, finished: bool) -> dict:
		"""The new watermark per source. Held while a carry is waiting, never moved back (4.2)."""
		if self.carry:
			return {}
		marks = {}
		for source, cursor in (("ple", self.ple), ("invoice", self.invoice)):
			latest = _parse(cursor["max"])
			if finished:
				value = change_sources.next_watermark(latest, source)
			else:
				value = None if latest is None else min(latest, now_datetime())
			marks[source] = _later(self.pos.wm(source), value)
		if finished:
			for source, text in self.ple["small"].items():
				marks[source] = _later(self.pos.wm(source), _parse(text))
		return marks

	def _seen(self, marks: dict):
		"""The seen-set after this slice, or None when it did not change. Normal mode and replay differ in storage."""
		seen = self.pos.seen
		fresh = [*self.rows, *self.invoice_rows]
		if not fresh and not marks:
			return None
		for row in fresh:
			seen.add(row["name"], row["change"])
		floor = marks.get("ple") or self.pos.wm("ple")
		seen.prune(floor - OVERLAP)
		return seen


# -- positions --------------------------------------------------------------------------------


class _Position:
	"""Where a run stands, and where it keeps that: Index State columns, or the replay of a rebuild."""

	def __init__(self, row: state.IndexState, target: int | None):
		self.row = row
		self.target = target
		self.checkpoint = copy.deepcopy(row.rebuild_checkpoint or {})
		self.checkpoint_dirty = target is not None
		if target is None:
			self.ple, self.invoice = row.ple_cursor, row.invoice_cursor
			self.seen = state.get_seen(row.company)
			return
		replay = self.checkpoint.setdefault("replay", {})
		self.reached = replay.setdefault("reached", {})
		self.ple, self.invoice = replay.get("ple"), replay.get("invoice")
		stored = replay.get("seen")
		self.seen = state.SeenSet.decode(json.dumps(stored)) if stored is not None else state.SeenSet()

	def wm(self, source: str) -> datetime:
		if self.target is None:
			return getattr(self.row, f"{source}_wm")
		return _parse(self.reached.get(source)) or rebuild.start_watermark(self.row, source) or now_datetime()

	def run_from(self, source: str) -> datetime:
		return change_sources.run_from(self.wm(source))

	def mark_failed(self, name: str) -> None:
		"""The marks of a replayed voucher could not be written: `select.mark_error` makes the verdict `failed`."""
		if "select" in self.checkpoint:
			self.checkpoint["select"].setdefault("mark_error", name)
			self.checkpoint_dirty = True

	def mark_recompute(self, sides: set) -> None:
		self.checkpoint["window_recompute"] = sorted(set(self.checkpoint.get("window_recompute", ())) | sides)
		self.checkpoint_dirty = True

	def save(self, lock, row, ple, invoice, marks: dict, seen, more: bool) -> None:
		if self.target is None:
			fields = self._normal_fields(ple, invoice, marks, seen, more)
		else:
			fields = self._replay_fields(ple, invoice, marks, seen)
		if self.checkpoint_dirty:
			fields["rebuild_checkpoint"] = self.checkpoint
		state.save(lock, row, fields)

	def _normal_fields(self, ple, invoice, marks, seen, more) -> dict:
		fields = {f"{source}_wm": value for source, value in marks.items()}
		fields.update(
			ple_cursor=ple,
			invoice_cursor=invoice,
			last_delta_at=now_datetime(),
			last_delta_outcome=CONTINUE if more else DONE,
		)
		if seen is not None:
			fields["seen_set"] = seen
		return fields

	def _replay_fields(self, ple, invoice, marks, seen) -> dict:
		replay = self.checkpoint["replay"]
		replay.update(ple=ple, invoice=invoice)
		replay["reached"].update({source: _iso(value) for source, value in marks.items()})
		if seen is not None:
			text = seen.encode()
			too_big = len(text.encode()) > SEEN_SET_MAX_BYTES
			replay["seen"] = None if too_big else json.loads(text)  # too big: re-read, idempotent
			if too_big:
				metrics.queue_alert("seen_set_dropped", self.row.company, "seen_set_dropped scope=replay")
		self.checkpoint_dirty = True
		return {}


# -- helpers ----------------------------------------------------------------------------------


def _new_cursor(run_from: datetime) -> dict:
	return {
		"run_from": _iso(run_from),
		"value": None,
		"name": None,
		"max": None,
		"done": False,
		"carry": [],
		"small": None,
		"conts": 0,
	}


def _row_keys(row) -> set:
	keys = {(row["voucher_type"], row["voucher_no"])}
	if target := ledger_reads.against_target(row["against_voucher_type"], row["against_voucher_no"]):
		keys.add(target)
	return keys


def _originals(company: str, invoices: set) -> set:
	"""Source 4: the invoice a credit note returns against has its book months changed too."""
	originals = set()
	for doctype in _INVOICE_TYPES:
		names = [name for voucher_type, name in invoices if voucher_type == doctype]
		if names:
			originals |= {
				(doctype, original)
				for original in ledger_reads.returns_against(company, doctype, names).values()
			}
	return originals


def _later(first, second):
	if first is None or second is None:
		return second if first is None else first
	return max(first, second)


def _iso(value) -> str | None:
	return None if value is None else get_datetime(value).isoformat()


def _parse(value) -> datetime | None:
	return None if not value else get_datetime(value)
