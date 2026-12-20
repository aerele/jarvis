"""Full rebuild of the open-item index, part 2: replay, flip, janitor (design 4.2, E-o, A2, A3; plan T12).

`rebuild.py` fills the building build (phases 1 and 2) and stops at phase `replay`. This module then:

1. REPLAY: `delta.run_delta(company, target=building_version)` brings the building build up to date with the
   changes made since `rebuild_start`. The delta keeps its own cursors, its own seen-set and its own reached
   watermarks in `rebuild_checkpoint["replay"]` (BN-34). It holds the writer lock only inside one run, so the
   current build stays fresh between runs. It never queues a job: on `continue` or `busy` the rebuild slice
   queues the next REBUILD slice (the caller of `replay_slice`).
2. RECOMPUTE: a side that was empty when the window was chosen and got its first invoice during the rebuild
   (`window_recompute`, BN-31) gets its window and outlier terms now.
3. FINAL STEP, in ONE writer-lock tenure: a last catch-up run with the HELD lock, then the flip in a new fenced
   transaction. The lock is not let go between the two, so no delta of the current build can run in between.
4. FLIP: one UPDATE of Index State makes the building build the current one. A reader sees the old pointers or the
   new ones, never a mix.

The JANITOR deletes the rows of the builds that are neither current nor building, in primary-key batches, taking
the writer lock and re-reading the pointers before EACH batch (a rebuild may start between two batches). The orphan
sweep (`sweep_orphans`) does the same for companies whose Index State is gone (a purge whose job was lost): it
deletes only the (company, build_version) pairs it captured when it started (A6).

`rebuild.py` imports this module; this module reads through `rebuild_reads` and imports `delta` only inside a function
(`delta` imports `rebuild`, which imports this module).
"""

import json
import time
from contextlib import nullcontext
from datetime import datetime

import frappe
from frappe.utils import add_months, get_datetime, now_datetime

from jarvis.payment_calendar.open_index import (
	bench_slots,
	build_summary,
	change_sources,
	isolation,
	jobs,
	metrics,
	state,
	writer,
)
from jarvis.payment_calendar.open_index import rebuild_reads as reads
from jarvis.payment_calendar.open_index.constants import (
	CANDIDATE_TABLE,
	DEFERRED_MARK_MAX_S,
	DEFERRED_PARTIES_MAX,
	DOCTYPE_CANDIDATE,
	DOCTYPE_STATE,
	INDEX_DOCTYPES,
	INDEX_TABLES,
	INVOICE_DOCTYPE,
	OVERLAP,
	REBUILD_SLICE_S,
	SIDES,
	STATE_TABLE,
	present,
)
from jarvis.payment_calendar.open_index.lock import LockLost, WriterBusy, writer_lock
from jarvis.payment_calendar.open_index.purge import delete_build_chunk
from jarvis.payment_calendar.open_index.voucher_build import BuildResult
from jarvis.payment_calendar.v2 import switches

# Outcomes of a replay slice. Same values as the names in `rebuild.py`; CONTINUE and BUSY ask for a new slice.
CONTINUE, BUSY, STALE, LOST, FLIPPED = "continue", "busy", "stale", "lost", "flipped"
WAITING = "waiting_slot"
# Two budgets and the retry delay fit within the 300 s janitor job limit (RES-m4).
JANITOR_SLICE_S = 120
CATCH_UP_ROUNDS = 3  # catch-up runs inside one lock tenure before the slice lets go and tries again
_SUMMARY_SAVEPOINT = "pcal_summary"
_FLIP_MARGIN_S = 30  # of the job timeout, kept for the rest of the flip after the Build Summary
_SAVE_TRIES = 3  # saves of a deferral under a busy writer lock (each waits `LOCK_TIMEOUT_S`) before the run is called busy


# -- public API -------------------------------------------------------------------------------


def replay_slice(company: str, build_version: int) -> str:
	"""Run one replay slice. `WAITING` parks a large rebuild until it can take a bench slot again.

	The caller advances the checkpoint after `CONTINUE`. On `BUSY`, it can retry the same checkpoint if
	it cannot take the writer lock. A deadlock (`WriteConflict`) runs the whole slice again from the committed
	checkpoint. Other errors propagate so the caller can report them and keep the build for recovery.
	"""
	try:
		return writer.retry_slice(lambda: _Replay(company, build_version).run())
	except WriterBusy:
		return BUSY
	except LockLost:
		frappe.db.rollback()
		return LOST


def janitor() -> int:
	"""Delete the rows of every stale build of every company, then the orphans. Return the rows deleted."""
	frappe.db.rollback()
	companies = [
		row[0]
		for row in frappe.db.sql(  # nosemgrep: frappe-sql-format-injection -- STATE_TABLE is constant
			f"SELECT name FROM `{STATE_TABLE}`",
		)
	]
	return sum(janitor_company(company) for company in companies) + sweep_orphans()


def janitor_company(company: str, *, requeue=jobs.enqueue_janitor_retry) -> int:
	"""Delete the rows of the builds of `company` that are neither current nor building. Return the rows deleted.

	The Open Candidate rows of the CURRENT build go too: their evidence is in the Build Summary row that the flip wrote
	(`_live_versions`).

	Each batch runs under the writer lock after `begin_write` re-read the pointers: a build that became the
	building one since the sweep began is never touched. A lost fence stops this company. A busy lock, or the
	end of `JANITOR_SLICE_S`, queues the janitor job again and stops (RES-m4). Maintenance mode stops this company
	after the batch in hand and queues nothing (`pcal_daily` queues the janitor again). One `MaintenanceCheck`
	for the whole run throttles the config read to once a second, not once a chunk.
	"""
	frappe.db.rollback()
	row = state.get(company)
	if row is None:
		return 0
	deadline = time.monotonic() + JANITOR_SLICE_S
	check = switches.MaintenanceCheck()
	deleted = 0
	for table, version in _versions_of(company, row):
		while True:
			try:
				count = _guarded_batch(company, table, version)
			except WriterBusy:
				frappe.db.rollback()
				if not check.due_and_on():
					requeue(company)
				return deleted
			if not count:
				break
			deleted += count
			if check.due_and_on():
				return deleted
			if time.monotonic() >= deadline:
				requeue(company)
				return deleted
		if count is None:
			return deleted
	return deleted


def sweep_orphans(*, requeue=jobs.enqueue_janitor_retry) -> int:
	"""Delete the index rows of companies with no Index State. Return the rows deleted.

	Only the (company, build_version) pairs captured at the start are deleted (A6): a build written after the
	start has another version and stays. Before each batch the state is read again; if it appeared, the
	company is left alone. At the end of `JANITOR_SLICE_S` the sweep requests a retry and stops (RES-m4).
	Maintenance mode stops it after the batch in hand and requests nothing (`pcal_daily` runs it again). One
	`MaintenanceCheck` for the whole run throttles the config read to once a second, not once a chunk.
	"""
	frappe.db.rollback()
	pairs = _captured_pairs()
	deadline = time.monotonic() + JANITOR_SLICE_S
	check = switches.MaintenanceCheck()
	deleted = 0
	tables = present(INDEX_TABLES)
	for company, version in sorted(pairs):
		for table in tables:
			while state.get(company) is None:
				count = delete_build_chunk(table, company, version)
				frappe.db.commit()  # nosemgrep: frappe-manual-commit -- persist each orphan delete and recheck state in a fresh transaction
				if not count:
					break
				deleted += count
				if check.due_and_on():
					return deleted
				if time.monotonic() >= deadline:
					requeue(company)
					return deleted
	return deleted


# -- replay slice -----------------------------------------------------------------------------


class _Replay:
	"""One replay slice: replay run, window recompute, then the final catch-up and flip."""

	def __init__(self, company: str, build_version: int):
		self.company = company
		self.build_version = build_version
		self.started = time.monotonic()
		self.slot = None
		self.check_slot = None
		self.timed = False  # a build with a selector keeps the time of its replay for the Build Summary
		self.pending_ms = 0  # replay time that a busy lock kept from being saved: the next save takes it

	def run(self) -> str:
		frappe.db.rollback()  # the reads of the run must see what is committed now
		row = state.get(self.company)
		if row is None:
			return LOST
		if row.building_version != self.build_version:
			return STALE
		self.timed = "select" in (row.rebuild_checkpoint or {})
		try:
			verdict = self._touch_heartbeat()
		except (WriterBusy, LockLost):
			frappe.db.rollback()
			if row.building_large:
				raise
			verdict = None  # The small replay can still try to take the writer lock.
		if verdict in (WAITING, STALE):
			return verdict
		with self.slot.keep_alive() if self.slot else nullcontext() as self.check_slot:
			outcome = self._replay_run(lock=None)
			if self.slot and outcome in ("done", CONTINUE):
				verdict = self._touch_heartbeat()
				if verdict:
					return verdict
			if outcome != "done":
				return outcome
			return self._recompute_windows() or self._final_step()

	def _touch_heartbeat(self) -> str | None:
		"""Renew a large rebuild's slot before updating its heartbeat."""
		with writer_lock(self.company) as lock:
			try:
				row = state.begin_write(lock)
				verdict = self._guard_slot(lock, row)
				if verdict:
					return verdict
				state.save(lock, row, {"building_heartbeat": now_datetime()})
				lock.assert_held()
				frappe.db.commit()
			except BaseException:
				frappe.db.rollback()
				raise

	def _guard_slot(self, lock, row) -> str | None:
		from jarvis.payment_calendar.open_index import rebuild  # rebuild imports this module

		if row.building_version != self.build_version or rebuild.is_parked(row):
			frappe.db.rollback()
			return STALE if row.building_version != self.build_version else WAITING
		if not row.building_large:
			return None
		if rebuild.chain_alive(row) and self._renew_slot(rebuild._BENCH_KIND):
			return None
		now = now_datetime()
		checkpoint = dict(row.rebuild_checkpoint or {})
		checkpoint.update(parked_at=now.isoformat(), slice_seq=rebuild._slice_seq(row) + 1)
		rebuild._save_checkpoint(lock, row, checkpoint, building_large=0, building_heartbeat=now)
		bench_slots.release(self.company, rebuild._BENCH_KIND)
		return WAITING

	def _renew_slot(self, kind) -> bool:
		if self.check_slot is None:
			self.slot = next((slot for slot in bench_slots._slots(self.company, kind) if slot.renew()), None)
			return self.slot is not None
		try:
			self.check_slot()
		except bench_slots.SlotLost:
			return False
		return True

	def _replay_run(self, lock) -> str:
		"""`run_delta` into the building build. Its `done` is returned as "done"; the others as slice outcomes."""
		from jarvis.payment_calendar.open_index import delta  # a cycle at import time: delta imports rebuild

		began = time.monotonic()
		outcome = delta.run_delta(self.company, target=self.build_version, lock=lock)
		if outcome.deferred or self.timed:
			self._remember_deferred(
				lock,
				outcome.deferred,
				outcome.deferred_parties,
				round((time.monotonic() - began) * 1000) if self.timed else 0,
			)
		status = outcome.status
		return {delta.DONE: "done", delta.CONTINUE: CONTINUE, delta.BUSY: BUSY}.get(status, status)

	def _remember_deferred(self, lock, count: int, parties=(), ms: int = 0) -> None:
		"""A party too large for a replay slice is left to a reconcile job; the flip queues it (the replay never
		does). The count is kept in the checkpoint, which the next replay run and the flip read again. A shadow
		build keeps the parties too (the flip tells a missed voucher of such a party from a true miss) and the
		time of its replay runs."""
		ms += self.pending_ms
		urgent = bool(
			count or parties
		)  # a deferral is lost with the run; the time alone can wait for the next save
		for attempt in range(_SAVE_TRIES if urgent else 1):
			try:
				if lock is None:
					with writer_lock(self.company) as own:
						self._save_deferred(own, count, parties, ms)
				else:
					self._save_deferred(lock, count, parties, ms)
			except WriterBusy:
				if urgent and attempt + 1 == _SAVE_TRIES:
					raise
				continue
			self.pending_ms = 0
			return
		self.pending_ms = ms

	def _save_deferred(self, lock, count: int, parties=(), ms: int = 0) -> None:
		row = state.begin_write(lock)
		if row.building_version != self.build_version:
			frappe.db.rollback()
			return
		checkpoint = dict(row.rebuild_checkpoint or {})
		if count:
			checkpoint["deferred"] = checkpoint.get("deferred", 0) + count
		if "select" in checkpoint:
			checkpoint["select"] = _with_parties(checkpoint["select"], parties)
			if ms:
				spent = dict(checkpoint.get("phase_ms") or {})
				spent["replay"] = spent.get("replay", 0) + ms
				checkpoint["phase_ms"] = spent
		state.save(lock, row, {"rebuild_checkpoint": checkpoint})
		lock.assert_held()
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- save the deferred count for later replay and flip

	# -- window recompute (BN-31) -------------------------------------------------------------

	def _recompute_windows(self) -> str | None:
		frappe.db.rollback()
		sides = (state.get(self.company).rebuild_checkpoint or {}).get("window_recompute") or []
		if not sides:
			return
		with writer_lock(self.company) as lock:
			for side in sides:
				_SideWindow(lock, self.company, self.build_version, side).recompute()
				if self.slot:
					verdict = self._guard_slot(lock, state.begin_write(lock))
					if verdict:
						return verdict
					frappe.db.rollback()

	# -- final step ---------------------------------------------------------------------------

	def _final_step(self) -> str:
		"""Catch up and flip in ONE lock tenure; an unfinished catch-up lets go and asks for another slice."""
		reached = None
		with writer_lock(self.company) as lock:
			for _ in range(CATCH_UP_ROUNDS):
				if time.monotonic() - self.started >= REBUILD_SLICE_S:
					break
				frappe.db.rollback()
				outcome = self._replay_run(lock=lock)
				if outcome != "done" and not self.slot:
					return outcome
				row = state.begin_write(lock)
				if self.slot:
					verdict = self._guard_slot(lock, row)
					if verdict:
						return verdict
				if outcome != "done":
					frappe.db.rollback()
					return outcome
				verdict = self._verdict(row, reached)
				if verdict == FLIPPED:
					_Flip(lock, row, elapsed_s=time.monotonic() - self.started).run()  # commits
					return FLIPPED
				if verdict:
					frappe.db.rollback()
					return verdict
				reached = dict(_reached(row))
				frappe.db.rollback()  # ends the row lock; the lock itself stays
		return CONTINUE

	def _verdict(self, row: state.IndexState, previous: dict | None) -> str | None:
		"""FLIPPED: flip now. STALE / CONTINUE: stop. None: not caught up, run again."""
		if row.building_version != self.build_version:
			return STALE
		if (row.rebuild_checkpoint or {}).get("window_recompute"):
			return CONTINUE  # a first invoice arrived during the catch-up: choose that window first
		reached = _reached(row)
		if _ready(row, reached, previous):
			# A source that has not moved since the last run read to the end of its data (a whole `done` run
			# read it and moved nothing), even when it is below the watermark of the current build: waiting
			# for the watermark would never end (an empty read takes the site maximum). The run happened under
			# the lock, so no delta can have added a change since.
			return FLIPPED
		return None


class _SideWindow:
	"""Choose the window of one side again and write its outlier terms into the building build."""

	def __init__(self, lock, company: str, build_version: int, side: str):
		self.lock = lock
		self.company = company
		self.build_version = build_version
		self.side = side
		self.doctype = INVOICE_DOCTYPE[side]

	def recompute(self) -> None:
		window = self._window()
		if window:
			self._write_outliers(window)
		row = state.begin_write(self.lock)
		checkpoint = dict(row.rebuild_checkpoint or {})
		checkpoint["window_recompute"] = [
			side for side in checkpoint.get("window_recompute", ()) if side != self.side
		]
		state.save(self.lock, row, {"rebuild_checkpoint": checkpoint, **self._columns(row, window)})
		self.lock.assert_held()
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- save the recomputed window and mark its side complete together

	def _window(self) -> list | None:
		counts: dict[int, int] = {}
		low, high = reads.posting_range(self.company, self.doctype)
		start = low.replace(day=1) if low else None
		while start and start <= high:
			end = add_months(start, 1)
			for lag, n in reads.lag_counts(self.company, self.doctype, start, end).items():
				counts[lag] = counts.get(lag, 0) + n
			start = end
		return reads.side_window(counts)

	def _write_outliers(self, window: list) -> None:
		after = ""
		while names := reads.invoice_page(self.company, self.doctype, after):
			after = names[-1]
			rows = reads.outlier_rows(self.company, self.build_version, self.side, names, window)
			keys = tuple((self.doctype, name) for name in names)
			result = BuildResult((), (), keys, tuple(rows), (), ())
			state.begin_write(self.lock)
			writer.apply(self.lock, self.company, self.build_version, result)
			self.lock.assert_held()
			frappe.db.commit()  # nosemgrep: frappe-manual-commit -- save each outlier batch and release its state row lock

	def _columns(self, row: state.IndexState, window: list | None) -> dict:
		current = {
			side: (
				getattr(row, f"building_lmin_{side.lower()}"),
				getattr(row, f"building_lmax_{side.lower()}"),
			)
			for side in SIDES
		}
		windows = {side: None if reads.is_empty(bounds) else list(bounds) for side, bounds in current.items()}
		windows[self.side] = window
		return reads.window_fields(windows)


# -- flip -------------------------------------------------------------------------------------


class _Flip:
	"""The atomic swap: ONE fenced UPDATE of Index State, then the commit."""

	def __init__(self, lock, row: state.IndexState, *, elapsed_s: float = 0.0):
		self.lock = lock
		self.row = row
		self.checkpoint = row.rebuild_checkpoint or {}
		self.reached = _reached(row)
		self.elapsed_s = (
			elapsed_s  # of the slice that flips: the settling of deferred parties must fit what is left
		)

	def run(self) -> None:
		self._summarize()  # before the save: it reads the building build, which the save clears
		state.save(self.lock, self.row, self._fields())
		self.lock.assert_held()  # a lost lock stops here, before the commit
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- publish the new active build before queueing cleanup and reconcile
		# A build with deferred parties owes the partial run for them, and no full run at once: a repair of a deferred
		# party says nothing about the selector, so the daily full run is the re-proof of such a build.
		deferred, reproof = bool(self.checkpoint.get("deferred")), self._open_pass_built()
		if switches.maintenance_on():
			# The flip itself is not blocked; `pcal_daily` and the tick restart both chains later. A reconcile job does
			# nothing in maintenance: what it owes is marked as due, for the tick to queue after maintenance.
			if deferred:
				state.mark_reconcile_due(self.row.company)
			elif reproof:
				state.mark_full_reconcile_due(self.row.company)
			return
		jobs.enqueue_janitor(self.row.company)  # the old build's rows go in the janitor job (BN-37)
		if deferred:
			jobs.enqueue_reconcile(self.row.company, False)  # the large parties the replay left out (BN-41)
		elif reproof:
			jobs.enqueue_reconcile(self.row.company, True)  # the full run that re-proves the build, at once

	def _open_pass_built(self) -> bool:
		"""True when the flipped build ran in mode `on` and its open pass built the calendar (no fallback of any kind).

		The index of such a build holds only what the selector chose: a full reconcile reads the ledger again and tells
		whether a voucher was left out. The reconcile side decides what a repair means: a hold of the company."""
		return build_summary.open_pass_ran(self.checkpoint.get("select"))

	def _marks_after_flip(self) -> dict:
		"""The `reconcile_mark` after the flip: without the cursor of a full run when the open pass built this build.

		A full run that started before the flip read the old build. Its cursor would serve the run that the flip queues:
		that run would go on from the old position and end as a run that started before the flip, so the build would
		never be re-proved. With no cursor the next full run starts fresh. The other marks of the last finished run stay.
		A running job finds the cursor gone at its next step and ends."""
		mark = self.row.reconcile_mark or {}
		cursor = mark.get("cursor")
		if not isinstance(cursor, dict) or not cursor.get("full") or not self._open_pass_built():
			return {}
		return {"reconcile_mark": {key: value for key, value in mark.items() if key != "cursor"}}

	def _summarize(self) -> None:
		"""Write the Build Summary row of the build, in a savepoint: a failure never stops the flip.

		It is alerted by class and errno (`open_selector_summary_failed`): the build has no row, so the hold
		read cannot see it and nothing else says so.
		"""
		with isolation.isolated(_SUMMARY_SAVEPOINT) as step:
			build_summary.record(self.row, self.checkpoint, mark_s=self._mark_seconds())
		if step.error:
			frappe.logger("payment_calendar").warning(
				"pcal2_summary failed class=%s", type(step.error).__name__
			)
			metrics.queue_alert(
				"open_selector_summary_failed",
				self.row.company,
				f"summary failed {metrics.error_detail(step.error)} phase=summary",
				self.row.building_version,
			)

	def _mark_seconds(self) -> float:
		"""The time for settling the `miss` rows of deferred parties: the cap, and what the job timeout leaves."""
		return max(min(DEFERRED_MARK_MAX_S, jobs.LONG_TIMEOUT_S - _FLIP_MARGIN_S - self.elapsed_s), 0.0)

	def _fields(self) -> dict:
		row, now = self.row, now_datetime()
		marks = self._watermarks()
		fields = {
			"build_version": row.building_version,
			"building_version": 0,
			"building_large": 0,  # the site slot is free again
			"building_started": None,
			"building_heartbeat": None,
			"building_window_set": 0,
			"rebuild_start": None,
			"rebuild_checkpoint": None,
			"rebuild_reason": None,
			# The format and the timezone of the build: the next delta must not see the old ones and start again.
			"index_format": self.checkpoint.get("format") or row.index_format,
			"system_timezone": self.checkpoint.get("timezone") or row.system_timezone,
			"precisions": self.checkpoint.get("precisions") or row.precisions,
			"window_set": row.building_window_set,
			**self._windows(),
			**marks,
			**self._marks_after_flip(),
			"ple_cursor": None,
			"invoice_cursor": None,
			"seen_set": self._seen(marks["ple_wm"]),
			"index_rows": self._index_rows(),
			"last_rebuild_at": now,
			"last_rebuild_outcome": "done",
			"error_code": None,
		}
		return fields  # `cache_token` stays (S-3a)

	def _watermarks(self) -> dict:
		"""max(current, reached) per source; the current ones are NULL after a first fill.

		After a timezone change the current watermarks are in the OLD clock: a later one would win over the
		replay's and a delta would then start up to the shift (minus the overlap) too late and skip changes. The
		replay's own are kept alone (they were taken in the new clock)."""
		same_clock = (self.checkpoint.get("timezone") or self.row.system_timezone) == self.row.system_timezone
		marks = {}
		for source in change_sources.SOURCES:
			values = [_parse(self.reached.get(source))]
			if same_clock:
				values.append(getattr(self.row, f"{source}_wm"))
			marks[f"{source}_wm"] = max((value for value in values if value), default=None)
		return marks

	def _windows(self) -> dict:
		fields = {}
		for side in (side.lower() for side in SIDES):
			for edge in ("lmin", "lmax"):
				fields[f"{edge}_{side}"] = getattr(self.row, f"building_{edge}_{side}")
				fields[f"building_{edge}_{side}"] = 0
		return fields

	def _seen(self, ple_wm: datetime | None) -> state.SeenSet:
		"""The replay's own seen-set, cut at the new floor. None or too big (stored as None): re-read the overlap."""
		stored = (self.checkpoint.get("replay") or {}).get("seen")
		if stored is None:
			return state.SeenSet.dropped_set()
		seen = state.SeenSet.decode(json.dumps(stored))
		seen.prune(ple_wm - OVERLAP)
		return seen

	def _index_rows(self) -> int:
		"""Counted, not summed: a count cannot drift from the rows that really are in the build."""
		return frappe.db.sql(  # nosemgrep: frappe-sql-format-injection -- writer.ITEM_TABLE is constant, company and version are bound
			f"SELECT COUNT(*) FROM `{writer.ITEM_TABLE}` WHERE company = %s AND build_version = %s",
			(self.row.company, self.row.building_version),
		)[0][0]


def _with_parties(select: dict, parties) -> dict:
	"""`select` with `parties` added to its deferred ones: sorted, without duplicates, at most `DEFERRED_PARTIES_MAX`.

	More than that sets `deferred_overflow`: the flip then cannot tell every missed voucher of a deferred party, and its
	verdict is `incomplete`.
	"""
	merged = {tuple(party) for party in (*select.get("deferred_parties", ()), *parties)}
	if not merged:
		return select
	ordered = sorted(merged, key=change_sources.party_sort_key)
	kept = {"deferred_parties": [list(party) for party in ordered[:DEFERRED_PARTIES_MAX]]}
	if len(ordered) > DEFERRED_PARTIES_MAX:
		kept["deferred_overflow"] = True
	return {**select, **kept}


def _reached(row: state.IndexState) -> dict:
	return ((row.rebuild_checkpoint or {}).get("replay") or {}).get("reached") or {}


def _ready(row: state.IndexState, reached: dict, previous: dict | None) -> bool:
	"""True when, for EVERY source, the replay reached the watermark of the current build (a NULL watermark:
	nothing to reach) OR did not move since the previous run (`previous` None: no previous run)."""
	for source in change_sources.SOURCES:
		current = getattr(row, f"{source}_wm")
		got = _parse(reached.get(source))
		if current is None or (got or datetime.min) >= current:
			continue
		if previous is not None and got == _parse(previous.get(source)):
			continue
		return False
	return True


def _parse(value) -> datetime | None:
	return get_datetime(value) if value else None


# -- janitor ----------------------------------------------------------------------------------


def companies_with_orphaned_builds() -> list[str]:
	"""Companies WITH an Index State that have index rows in a build that is neither current nor building.

	Four queries in all, not three per company: the live pointers of every Index State, then one
	`DISTINCT company, build_version` per index table (the rows lead with those two columns). A company
	without an Index State is not listed: `sweep_orphans` takes it.
	"""
	frappe.db.rollback()
	index_state = frappe.qb.DocType(DOCTYPE_STATE)
	live = {
		company: (build_version, building_version)
		for company, build_version, building_version in (
			frappe.qb.from_(index_state)
			.select(index_state.name, index_state.build_version, index_state.building_version)
			.run()
		)
	}
	stale = set()
	for doctype in present(INDEX_DOCTYPES):  # a table of a DocType that a migrate has not made yet is skipped
		table = frappe.qb.DocType(doctype)
		pairs = frappe.qb.from_(table).select(table.company, table.build_version).distinct().run()
		stale |= {
			company
			for company, version in pairs
			if company in live and version not in _live_versions(doctype == DOCTYPE_CANDIDATE, *live[company])
		}
	frappe.db.rollback()
	return sorted(stale)


def _guarded_batch(company: str, table: str, version: int) -> int | None:
	"""One batch under the writer lock. 0: nothing left (or the version went live). None: stop this company.

	The caller handles a busy lock and queues a retry."""
	try:
		with writer_lock(company) as lock:
			row = state.begin_write(lock)
			if version in _live_versions(table == CANDIDATE_TABLE, row.build_version, row.building_version):
				frappe.db.rollback()
				return 0
			count = delete_build_chunk(table, company, version)
			lock.assert_held()
			frappe.db.commit()
			return count
	except LockLost:
		frappe.db.rollback()
		return None


def _live_versions(candidates: bool, build_version: int, building_version: int) -> set:
	"""The builds whose rows the janitor leaves: the current and the building one.

	For the Open Candidate rows (`candidates`) only the building one: the rows of the current build served the compare
	of that build, and the Build Summary row that the flip wrote holds what it found.
	"""
	return {building_version} if candidates else {build_version, building_version}


def _versions_of(company: str, row: state.IndexState) -> list[tuple[str, int]]:
	"""(table, build_version) pairs of the company that the janitor may delete (`_live_versions`), read now."""
	pairs = []
	for table in present(INDEX_TABLES):
		rows = frappe.db.sql(  # nosemgrep: frappe-sql-format-injection -- table comes from INDEX_TABLES, company is bound
			f"SELECT DISTINCT build_version FROM `{table}` WHERE company = %s", (company,)
		)
		live = _live_versions(table == CANDIDATE_TABLE, row.build_version, row.building_version)
		pairs += [(table, found[0]) for found in rows if found[0] not in live]
	return pairs


def _captured_pairs() -> set[tuple[str, int]]:
	"""(company, build_version) of every index row of a company that has no Index State, read now."""
	pairs = set()
	for table in present(INDEX_TABLES):
		pairs |= {
			tuple(row)
			for row in frappe.db.sql(  # nosemgrep: frappe-sql-format-injection -- table comes from INDEX_TABLES
				f"SELECT DISTINCT company, build_version FROM `{table}`",
			)
		}
	frappe.db.rollback()
	return {pair for pair in pairs if state.get(pair[0]) is None}
