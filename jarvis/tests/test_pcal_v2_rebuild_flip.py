"""R1a-AC120: rebuild part 2 of the open-item index: replay, flip, janitor (design 4.2, E-o, A2, A3, A6;
plan T12, BN-31, BN-34, BN-35).

A rebuild is run for real with the T11 slices up to the replay, then the replay slice (`rebuild_flip`) is
driven. The writer lock lives on a connection of its own, so the rows of these tests are committed. They carry
the `_JPC2_` prefix and the classes delete them in `tearDownClass`. No test starts a worker: `frappe.enqueue` is
replaced by a recorder.

Run: bench --site test_jarvis run-tests --module jarvis.tests.test_pcal_v2_rebuild_flip
"""

import dataclasses
import json
import time
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

import frappe
from frappe.utils import add_days, get_datetime, now_datetime

from jarvis.payment_calendar.open_index import (
	bench_slots,
	build_summary,
	change_sources,
	delta,
	open_selector,
	purge,
	rebuild,
	rebuild_flip,
	reconcile,
	state,
	voucher_build,
	writer,
)
from jarvis.payment_calendar.open_index import lock as lock_mod
from jarvis.payment_calendar.open_index.constants import (
	DEFERRED_MARK_MAX_S,
	DOCTYPE_CANDIDATE,
	DOCTYPE_OPEN_DAY,
	DOCTYPE_OPEN_ITEM,
	DOCTYPE_OUTLIER,
	INDEX_FORMAT,
	INDEX_TABLES,
	present,
)
from jarvis.payment_calendar.open_index.lock import writer_lock
from jarvis.payment_calendar.v2 import schedule, switches
from jarvis.tests.pcal_v2_fixtures import V2Fixtures
from jarvis.tests.test_pcal_v2_rebuild import (
	ITEM_TABLE,
	PREFIX,
	SI,
	STATE_TABLE,
	OpenOnlyBase,
	RebuildBase,
	_count,
	_expected_outliers,
	_expected_window,
	_items,
	_outliers,
	_signature,
	_sql_set,
	_state_row,
	_summary,
	_wipe,
)

DAY_TABLE = f"tab{DOCTYPE_OPEN_DAY}"
OUTLIER_TABLE = f"tab{DOCTYPE_OUTLIER}"
CANDIDATE_TABLE = f"tab{DOCTYPE_CANDIDATE}"
OLD_BUILD = 7_300_000_000_000_001
STALE_BUILD = 7_300_000_000_000_002
NEW_BUILD = 7_300_000_000_000_003
SOURCES = change_sources.SOURCES


class FlipBase(RebuildBase):
	"""A rebuild helper layer on top of the T11 base: drive it to the replay, then through the replay."""

	def to_replay(self, company=None, reason="first_fill") -> state.IndexState:
		"""Start a rebuild and run its slices until the replay phase."""
		company = company or self.company
		self.started(company, reason)
		return self.run_full(company)

	def flip(self, company=None, limit: int = 8) -> state.IndexState:
		"""Run slices from the replay until the flip; return the state after it."""
		company = company or self.company
		for _ in range(limit):
			outcome = rebuild.run_rebuild_slice(company, _state_row(company).building_version)
			if outcome == rebuild.FLIPPED:
				return _state_row(company)
			self.assertEqual(outcome, rebuild.CONTINUE)
		self.fail("the rebuild did not flip")

	def flipped_first_fill(self) -> state.IndexState:
		self.to_replay()
		return self.flip()

	def sql_json(self, **columns) -> None:
		_sql_set(self.company, **{key: json.dumps(value, default=str) for key, value in columns.items()})

	def party_invoice(self, **fields):
		"""An invoice of its own party: no other test of the class shares its ledger rows."""
		party = self.fx._make_party("Customer", f"F{uuid4().hex[:8]}")
		invoice = self.fx.invoice(customer=party, **fields)
		frappe.db.commit()  # the slices read what is committed
		return invoice

	def enqueued(self, name: str) -> list:
		return [call for call in self.enqueue.call_args_list if call.args[0].endswith(name)]


class FlipCase(FlipBase):
	prefix_tag = "flip"

	@classmethod
	def build_data(cls) -> None:
		fx = cls.fx
		cls.si1 = fx.invoice(amount=100, terms=2)
		fx.payment_entry(cls.si1, amount=25, term=f"{fx.prefix}-Term-1")
		fx.invoice(terms=0, due_date=add_days(fx.today, 600))  # an outlier term
		fx.invoice(side="Payable", terms=2)
		fx.journal_entry()

	def test_fixture_imports_resolve(self):
		self.assertTrue(frappe.db.exists(SI, self.si1.name))
		for name in ("replay_slice", "janitor", "janitor_company", "sweep_orphans", "FLIPPED"):
			self.assertTrue(hasattr(rebuild, name), name)  # re-exported from rebuild.py
			self.assertIs(getattr(rebuild, name), getattr(rebuild_flip, name))
		self.assertEqual((rebuild.CONTINUE, rebuild.BUSY, rebuild.STALE, rebuild.LOST), (
			rebuild_flip.CONTINUE, rebuild_flip.BUSY, rebuild_flip.STALE, rebuild_flip.LOST))  # fmt: skip

	def test_first_fill_flips_to_the_building_build(self):
		replay = self.to_replay()
		version = replay.building_version
		self.assertEqual(replay.build_version, 0)
		row = self.flip()
		self.assertEqual((row.build_version, row.building_version), (version, 0))
		self.assertIsNone(row.rebuild_checkpoint)
		self.assertIsNone(row.rebuild_start)
		self.assertIsNone(row.rebuild_reason)
		self.assertEqual(row.building_large, 0)
		self.assertEqual(row.last_rebuild_outcome, "done")
		self.assertIsNotNone(row.last_rebuild_at)
		self.assertGreater(len(_items(self.company, version)), 5)
		self.assertEqual(row.index_rows, _count(ITEM_TABLE, self.company, version))

	def test_flip_settles_deferred_parties_within_the_job_timeout(self):
		"""m10: the time for marking deferred parties is the cap, less what the slice has already spent (and the margin)."""
		row = SimpleNamespace(rebuild_checkpoint=None)
		for elapsed, expected in ((0, DEFERRED_MARK_MAX_S), (250, 20), (269, 1), (400, 0)):
			with self.subTest(elapsed=elapsed):
				self.assertEqual(rebuild_flip._Flip(None, row, elapsed_s=elapsed)._mark_seconds(), expected)
		self.to_replay()
		with patch.object(build_summary, "record", wraps=build_summary.record) as record:
			self.flip()
		self.assertLessEqual(record.call_args.kwargs["mark_s"], DEFERRED_MARK_MAX_S)

	def test_flip_sets_all_watermarks(self):
		row = self.to_replay()
		self.assertTrue(
			all(getattr(row, f"{source}_wm") is None for source in SOURCES)
		)  # a first fill: none yet
		row = self.flip()
		for source in SOURCES:
			self.assertIsNotNone(getattr(row, f"{source}_wm"), source)

	def test_flip_keeps_a_higher_current_watermark_and_takes_the_replay_one(self):
		self.flipped_first_fill()
		early = now_datetime() - timedelta(days=3)
		late = now_datetime() + timedelta(days=1)
		_sql_set(self.company, index_format="pcal-index-0", ple_wm=early, unreconcile_wm=late)
		self.to_replay(reason="format")
		row = self.flip()
		self.assertGreater(row.ple_wm, early)  # the replay reached more than the old build
		self.assertEqual(row.unreconcile_wm, late)  # max(current, reached)

	def test_flip_clears_cursors(self):
		self.to_replay()
		cursor = {"run_from": "2026-01-01T00:00:00", "value": None, "name": None, "done": False}
		self.sql_json(ple_cursor=cursor, invoice_cursor=cursor)
		row = self.flip()
		self.assertIsNone(row.ple_cursor)
		self.assertIsNone(row.invoice_cursor)

	def test_flip_sets_format_and_timezone_of_the_build(self):
		self.flipped_first_fill()
		_sql_set(self.company, index_format="pcal-index-0", system_timezone="Asia/Tokyo")
		self.to_replay(reason="format")
		row = self.flip()
		self.assertEqual(row.index_format, INDEX_FORMAT)
		self.assertEqual(row.system_timezone, state.system_timezone())
		self.assertIsNone(state.rebuild_reason(row))  # no second rebuild for the same reason

	def test_building_window_copied_at_flip(self):
		replay = self.to_replay()
		self.assertEqual(replay.window_set, 0)
		row = self.flip()
		self.assertEqual(row.window_set, 1)
		self.assertEqual(
			(row.lmin_receivable, row.lmax_receivable), _expected_window(self.company, "Receivable")
		)
		self.assertEqual((row.lmin_payable, row.lmax_payable), _expected_window(self.company, "Payable"))
		self.assertEqual(row.building_window_set, 0)
		for column in ("lmin", "lmax"):
			for side in ("receivable", "payable"):
				self.assertEqual(getattr(row, f"building_{column}_{side}"), 0)
		self.assertEqual(voucher_build.window_of(row, building=True), {})

	def test_site_slot_is_freed_at_flip(self):
		with (
			patch.object(rebuild, "LARGE_REBUILD_ROWS", 0),
			patch.object(bench_slots, "_SLOT_PREFIX", f"jarvis:pcal2:bench_build:test:{uuid4().hex}:"),
		):
			self.addCleanup(frappe.cache.execute_command, "DEL", *bench_slots._keys())
			self.to_replay()
			self.assertEqual(_state_row(self.company).building_large, 1)
			self.assertEqual(self.flip().building_large, 0)
			self.assertFalse(bench_slots.renew(self.company, "index"))

	def test_change_during_rebuild_present_after_flip(self):
		version = self.to_replay().building_version
		invoice = self.party_invoice(amount=70, terms=0)
		payment = self.fx.payment_entry(self.si1, amount=10, term=self.si1.payment_schedule[1].payment_term)
		frappe.db.commit()
		self.flip()
		keys = [(SI, invoice.name), (SI, self.si1.name), ("Payment Entry", payment.name)]
		closure = voucher_build.closure(self.company, version, keys)
		window = voucher_build.window_of(_state_row(self.company))
		expected = voucher_build.build(self.company, version, closure.batch, window).items
		frappe.db.rollback()
		got = {
			name: row_hash
			for name, row_hash in frappe.db.sql(
				f"SELECT name, row_hash FROM `{ITEM_TABLE}` WHERE company = %s AND build_version = %s "
				"AND voucher_no IN %s",
				(self.company, version, tuple(key[1] for key in closure.batch)),
			)
		}
		self.assertTrue(expected)
		self.assertEqual(got, {item["name"]: item["row_hash"] for item in expected})

	def test_replay_ignores_seen_set(self):
		"""A row the DELTA has seen is still replayed: the replay has its own seen-set (A2)."""
		self.to_replay()
		invoice = self.party_invoice(amount=45, terms=0)
		frappe.db.rollback()
		seen = state.SeenSet()
		column = change_sources.change_column("Payment Ledger Entry")
		for name, change in frappe.db.sql(
			f"SELECT name, {column} FROM `tabPayment Ledger Entry` WHERE company = %s AND voucher_no = %s",
			(self.company, invoice.name),
		):
			seen.add(name, change)
		seen.add("marker-of-the-delta", now_datetime())
		_sql_set(self.company, seen_set=seen.encode())
		version = _state_row(self.company).building_version
		row = self.flip()
		self.assertTrue(
			frappe.db.sql(
				f"SELECT 1 FROM `{ITEM_TABLE}` WHERE company = %s AND build_version = %s AND voucher_no = %s",
				(self.company, version, invoice.name),
			)
		)
		self.assertNotIn(
			"marker-of-the-delta", state.get_seen(self.company).encode()
		)  # the replay's set was kept
		self.assertIsNotNone(row.ple_wm)

	def test_flip_only_when_caught_up_same_tenure(self):
		"""A change made after the replay run, before the lock is taken, is applied by the final catch-up."""
		version = self.to_replay().building_version
		made = []
		original = rebuild_flip._Replay._recompute_windows

		def change_then_recompute(replay):
			made.append(
				self.party_invoice(amount=33, terms=0)
			)  # lands between the replay run and the final step
			return original(replay)

		with patch.object(rebuild_flip._Replay, "_recompute_windows", change_then_recompute):
			outcome = rebuild.run_rebuild_slice(self.company, version)
		self.assertEqual(outcome, rebuild.FLIPPED)
		self.assertEqual(_state_row(self.company).build_version, version)
		self.assertTrue(
			frappe.db.sql(
				f"SELECT 1 FROM `{ITEM_TABLE}` WHERE company = %s AND build_version = %s AND voucher_no = %s",
				(self.company, version, made[0].name),
			)
		)

	def test_no_flip_while_catch_up_is_unfinished(self):
		version = self.to_replay().building_version
		results = iter([delta.DeltaOutcome("done"), delta.DeltaOutcome("continue")])
		with patch.object(delta, "run_delta", side_effect=lambda *a, **k: next(results)):
			self.enqueue.reset_mock()
			outcome = rebuild.run_rebuild_slice(self.company, version)
		self.assertEqual(outcome, rebuild.CONTINUE)
		row = _state_row(self.company)
		self.assertEqual((row.build_version, row.building_version), (0, version))
		self.assertEqual(len(self.enqueued("job_rebuild_slice")), 1)  # the REBUILD slice is queued again

	def test_final_catchup_reuses_held_lock(self):
		version = self.to_replay().building_version
		events = []
		real_acquire, real_release = lock_mod._acquire, lock_mod.HeldLock.release
		real_run, real_save = delta.run_delta, state.save

		def acquire(name, timeout):
			events.append("acquire")
			return real_acquire(name, timeout)

		def release(held):
			events.append("release")
			return real_release(held)

		def run(company, **kwargs):
			events.append("run-held" if kwargs.get("lock") is not None else "run-own")
			return real_run(company, **kwargs)

		def save(lock, row, fields):
			events.append("flip" if "build_version" in fields else "save")
			return real_save(lock, row, fields)

		with (
			patch.object(lock_mod, "_acquire", acquire),
			patch.object(lock_mod.HeldLock, "release", release),
			patch.object(delta, "run_delta", run),
			patch.object(state, "save", save),
		):
			self.assertEqual(rebuild.run_rebuild_slice(self.company, version), rebuild.FLIPPED)
		tenure = events[events.index("run-held") - 1 :]
		self.assertEqual(tenure[0], "acquire")  # the one grant of the final step
		self.assertEqual(tenure.count("acquire"), 1)
		self.assertLess(tenure.index("flip"), tenure.index("release"))  # nothing is let go before the flip
		self.assertEqual(events.count("flip"), 1)

	def test_flip_is_atomic(self):
		"""One UPDATE moves every pointer: a REPEATABLE READ reader sees all old values, then (new snapshot) all new."""
		version = self.to_replay().building_version
		connection = frappe.db.get_connection()
		query = (
			f"SELECT build_version, building_version, window_set, ple_wm FROM `{STATE_TABLE}` WHERE name = %s"
		)
		try:
			with connection.cursor() as cursor:
				cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
				cursor.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT")
				cursor.execute(query, (self.company,))
				before = cursor.fetchone()
				with patch.object(state, "save", wraps=state.save) as spy:
					self.assertEqual(rebuild.run_rebuild_slice(self.company, version), rebuild.FLIPPED)
				cursor.execute(query, (self.company,))
				seen_by_old_snapshot = cursor.fetchone()
			connection.rollback()
		finally:
			connection.close()
		self.assertEqual(before[:3], (0, version, 0))
		self.assertEqual(seen_by_old_snapshot, before)
		self.assertEqual(len([c for c in spy.call_args_list if "build_version" in c.args[2]]), 1)
		row = _state_row(self.company)
		self.assertEqual((row.build_version, row.building_version, row.window_set), (version, 0, 1))

	def test_old_build_served_until_flip(self):
		old = self.flipped_first_fill()
		old_rows = _signature(self.company, old.build_version)
		_sql_set(self.company, index_format="pcal-index-0")
		replay = self.to_replay(reason="format")
		self.assertEqual(replay.build_version, old.build_version)  # phases 1 and 2 never moved the pointer
		self.assertEqual(_signature(self.company, old.build_version), old_rows)
		row = self.flip()
		self.assertEqual(row.build_version, replay.building_version)
		self.assertNotEqual(row.build_version, old.build_version)
		self.assertEqual(_signature(self.company, row.build_version), old_rows)  # same data, new build
		self.assertEqual(
			_signature(self.company, old.build_version), old_rows
		)  # the old rows wait for the janitor

	def test_threshold_delta_then_flip_no_second_rebuild(self):
		"""A rebuild that a threshold delta started ends with fresh watermarks: the next delta is quiet."""
		self.flipped_first_fill()
		then = now_datetime() - timedelta(hours=10)
		for _ in range(4):
			self.party_invoice(terms=0)
		frappe.db.sql(
			"UPDATE `tabPayment Ledger Entry` SET creation = %s, modified = %s WHERE company = %s",
			(then, then, self.company),
		)
		_sql_set(self.company, ple_wm=now_datetime() - timedelta(hours=30))
		with (
			patch.object(delta, "REBUILD_VOUCHERS", 3),
			patch.object(change_sources, "site_max_change", return_value=now_datetime()),
		):
			self.assertEqual(delta.run_delta(self.company).status, "rebuild_started")
			self.assertEqual(_state_row(self.company).rebuild_reason, "threshold")
			self.run_full()
			row = self.flip()
			self.enqueue.reset_mock()
			outcome = delta.run_delta(self.company)
		self.assertEqual(outcome.status, "done")
		self.assertEqual(_state_row(self.company).building_version, 0)
		self.assertEqual(self.enqueued("job_rebuild_slice"), [])
		self.assertGreater(row.ple_wm, then + timedelta(hours=4))


class ReadyRuleCase(FlipBase):
	"""COR-m1: the flip rule is decided per source, not on the whole `reached` dict."""

	prefix_tag = "rule"

	@classmethod
	def build_data(cls) -> None:
		cls.fx.invoice(terms=0)

	def row(self, **marks) -> state.IndexState:
		return state.IndexState(**{f"{source}_wm": mark for source, mark in marks.items()})

	def test_one_source_stuck_below_another_moving_flips(self):
		high, low = now_datetime(), now_datetime() - timedelta(hours=2)
		row = self.row(ple=high, invoice=high, unreconcile=high, ral=high)
		previous = {
			"ple": low.isoformat(),
			"invoice": high.isoformat(),
			"unreconcile": high.isoformat(),
			"ral": high.isoformat(),
		}
		# ple has not moved since the last run and is below the watermark; invoice moved but is above it
		reached = {**previous, "invoice": (high + timedelta(minutes=5)).isoformat()}
		self.assertTrue(rebuild_flip._ready(row, reached, previous))

	def test_a_source_below_that_still_moves_does_not_flip(self):
		high, low = now_datetime(), now_datetime() - timedelta(hours=2)
		row = self.row(ple=high, invoice=high, unreconcile=high, ral=high)
		previous = {source: high.isoformat() for source in SOURCES}
		previous["ple"] = (low - timedelta(minutes=5)).isoformat()
		reached = {**previous, "ple": low.isoformat()}  # moved, and still below
		self.assertFalse(rebuild_flip._ready(row, reached, previous))

	def test_first_round_needs_every_source_reached(self):
		high, low = now_datetime(), now_datetime() - timedelta(hours=2)
		row = self.row(ple=high, invoice=high, unreconcile=high, ral=high)
		reached = {source: high.isoformat() for source in SOURCES}
		self.assertTrue(rebuild_flip._ready(row, reached, None))
		reached["ral"] = low.isoformat()
		self.assertFalse(rebuild_flip._ready(row, reached, None))  # no previous run: nothing "did not move"

	def test_null_watermark_has_nothing_to_reach(self):
		self.assertTrue(rebuild_flip._ready(self.row(), {}, None))


class TimezoneFlipCase(FlipBase):
	"""CDX-2: the watermarks of the old clock must not outlive a timezone rebuild."""

	prefix_tag = "tzfl"

	@classmethod
	def build_data(cls) -> None:
		cls.fx.invoice(terms=0)

	def test_timezone_flip_takes_the_replay_watermarks_only(self):
		self.flipped_first_fill()
		late = now_datetime() + timedelta(
			days=1
		)  # a clock hours ahead: later than anything the replay reaches
		_sql_set(
			self.company,
			system_timezone="Asia/Tokyo",
			**{f"{source}_wm": late for source in SOURCES},
		)
		self.to_replay(reason="timezone")
		row = self.flip()
		for source in SOURCES:
			self.assertLess(getattr(row, f"{source}_wm"), late, source)

	def test_precision_flip_stores_the_precisions_of_the_build(self):
		self.flipped_first_fill()
		_sql_set(self.company, precisions="9,9")
		self.assertEqual(state.rebuild_reason(_state_row(self.company)), "precision")
		self.to_replay(reason="precision")
		row = self.flip()
		self.assertEqual(row.precisions, state.precisions(self.company))
		self.assertIsNone(state.rebuild_reason(row))  # no second rebuild for the same reason

	def test_same_timezone_flip_still_keeps_the_higher_watermark(self):
		self.flipped_first_fill()
		late = now_datetime() + timedelta(days=1)
		_sql_set(self.company, index_format="pcal-index-0", unreconcile_wm=late)
		self.to_replay(reason="format")
		self.assertEqual(self.flip().unreconcile_wm, late)


class ReplayDeferredCase(FlipBase):
	"""A party the replay deferred (too large for a slice) is reconciled after the flip."""

	prefix_tag = "defr"

	@classmethod
	def build_data(cls) -> None:
		cls.fx.invoice(terms=0)

	def flip_with_deferred(self, deferred: int) -> None:
		self.to_replay()
		real = delta.run_delta

		def run(*args, **kwargs):
			return dataclasses.replace(real(*args, **kwargs), deferred=deferred)

		self.enqueue.reset_mock()
		with patch.object(delta, "run_delta", side_effect=run):
			self.flip()

	def test_deferred_party_queues_a_partial_reconcile_after_the_flip(self):
		self.flip_with_deferred(2)
		calls = self.enqueued("job_reconcile")
		self.assertEqual(len(calls), 1)
		self.assertIs(calls[0].kwargs["full"], False)
		self.assertEqual(_state_row(self.company).building_version, 0)

	def remember(self, count: int, parties) -> dict:
		"""What the replay keeps of a deferral: `_remember_deferred` under the writer lock; the checkpoint after."""
		self.to_replay()
		replay = rebuild_flip._Replay(self.company, _state_row(self.company).building_version)
		with writer_lock(self.company) as lock:
			replay._remember_deferred(lock, count, parties)
		return _state_row(self.company).rebuild_checkpoint

	def test_deferred_parties_kept_sorted_in_the_select_block(self):
		checkpoint = self.remember(2, (("Customer", "B"), ("Customer", "A"), ("Customer", "B")))
		self.assertEqual(checkpoint["deferred"], 2)
		self.assertEqual(checkpoint["select"]["deferred_parties"], [["Customer", "A"], ["Customer", "B"]])
		self.assertNotIn("deferred_overflow", checkpoint["select"])
		replay = rebuild_flip._Replay(self.company, _state_row(self.company).building_version)
		with writer_lock(self.company) as lock:
			replay._remember_deferred(lock, 1, (("Customer", "C"), ("Customer", "A")))
		checkpoint = _state_row(self.company).rebuild_checkpoint
		self.assertEqual(checkpoint["deferred"], 3)
		self.assertEqual(
			checkpoint["select"]["deferred_parties"],
			[["Customer", "A"], ["Customer", "B"], ["Customer", "C"]],
		)

	def test_deferred_overflow_is_incomplete(self):
		with patch.object(rebuild_flip, "DEFERRED_PARTIES_MAX", 2):
			checkpoint = self.remember(3, (("Customer", "C"), ("Customer", "A"), ("Customer", "B")))
		select = checkpoint["select"]
		self.assertEqual(select["deferred_parties"], [["Customer", "A"], ["Customer", "B"]])
		self.assertIs(select["deferred_overflow"], True)
		self.assertEqual(checkpoint["deferred"], 3)  # the count (and the reconcile after the flip) stay whole
		self.assertEqual(build_summary.verdict(checkpoint, 0), "incomplete")

	def test_busy_lock_on_a_time_only_save_keeps_the_run(self):
		"""The time of a replay run alone is not worth a busy retry: it waits for the next save, the parties stay."""
		self.to_replay()
		replay = rebuild_flip._Replay(self.company, _state_row(self.company).building_version)
		with patch.object(rebuild_flip, "writer_lock", side_effect=lock_mod.WriterBusy("held")):
			replay._remember_deferred(None, 0, (), 5)  # no raise
		self.assertEqual(replay.pending_ms, 5)
		replay._remember_deferred(None, 1, (("Customer", "A"),), 7)
		checkpoint = _state_row(self.company).rebuild_checkpoint
		self.assertEqual(replay.pending_ms, 0)
		self.assertEqual(checkpoint["phase_ms"]["replay"], 12)
		self.assertEqual(checkpoint["select"]["deferred_parties"], [["Customer", "A"]])

	def test_busy_lock_on_a_deferral_is_retried_then_raised(self):
		self.to_replay()
		replay = rebuild_flip._Replay(self.company, _state_row(self.company).building_version)
		real, calls = rebuild_flip.writer_lock, []

		def flaky(company):
			calls.append(1)
			if len(calls) < rebuild_flip._SAVE_TRIES:
				raise lock_mod.WriterBusy("held")
			return real(company)

		with patch.object(rebuild_flip, "writer_lock", flaky):
			replay._remember_deferred(None, 1, (("Customer", "B"),))
		self.assertEqual(len(calls), rebuild_flip._SAVE_TRIES)
		select = _state_row(self.company).rebuild_checkpoint["select"]
		self.assertEqual(select["deferred_parties"], [["Customer", "B"]])
		with (
			patch.object(rebuild_flip, "writer_lock", side_effect=lock_mod.WriterBusy("held")),
			self.assertRaises(lock_mod.WriterBusy),
		):
			replay._remember_deferred(None, 1, (("Customer", "C"),))

	def test_deferred_without_a_select_block_keeps_the_count_only(self):
		with patch.object(switches, "open_selector_mode", return_value="off"):
			checkpoint = self.remember(1, (("Customer", "A"),))
		self.assertEqual(checkpoint["deferred"], 1)
		self.assertNotIn("select", checkpoint)

	def test_replay_time_is_kept_for_a_shadow_build(self):
		self.to_replay()
		self.assertNotIn("replay", _state_row(self.company).rebuild_checkpoint.get("phase_ms", {}))
		spy = MagicMock()
		real = build_summary.record

		def record(row, checkpoint, *args, **kwargs):
			spy(dict(checkpoint.get("phase_ms", {})))
			return real(row, checkpoint, *args, **kwargs)

		with patch.object(build_summary, "record", record):
			self.flip()
		self.assertGreater(spy.call_args.args[0]["replay"], 0)

	def test_nothing_deferred_queues_no_reconcile(self):
		self.flip_with_deferred(0)
		self.assertEqual(self.enqueued("job_reconcile"), [])

	def test_maintenance_on_flip_skips_reconcile_enqueue_too(self):
		self.to_replay()
		real = delta.run_delta

		def run(*args, **kwargs):
			return dataclasses.replace(real(*args, **kwargs), deferred=2)

		self.enqueue.reset_mock()
		with (
			patch.object(delta, "run_delta", side_effect=run),
			patch.object(switches, "maintenance_on", return_value=True),
		):
			row = self.flip()
		self.assertEqual(row.building_version, 0)
		self.assertEqual(self.enqueued("janitor_job"), [])
		self.assertEqual(self.enqueued("job_reconcile"), [])


class DeferredReconcileDueCase(FlipBase):
	"""The deferred reconcile is not lost when maintenance mode keeps the flip from queueing it."""

	prefix_tag = "dfdue"

	@classmethod
	def build_data(cls) -> None:
		cls.fx.invoice(terms=0)

	def flip_marked_fresh(self, deferred: int, *, maintenance: bool) -> state.IndexState:
		self.to_replay()
		stamp = now_datetime().replace(microsecond=0)
		_sql_set(self.company, last_reconcile_at=stamp, last_full_reconcile_at=stamp)
		self.assertEqual(state.reconcile_due(_state_row(self.company), now_datetime()), "none")
		real = delta.run_delta

		def run(*args, **kwargs):
			return dataclasses.replace(real(*args, **kwargs), deferred=deferred)

		self.enqueue.reset_mock()
		with (
			patch.object(delta, "run_delta", side_effect=run),
			patch.object(switches, "maintenance_on", return_value=maintenance),
		):
			return self.flip()

	def test_maintenance_flip_with_deferred_parties_leaves_the_reconcile_due(self):
		row = self.flip_marked_fresh(2, maintenance=True)
		self.assertEqual(self.enqueued("job_reconcile"), [])  # `job_reconcile` would no-op in maintenance
		self.assertIsNone(row.last_reconcile_at)
		self.assertEqual(state.reconcile_due(row, now_datetime()), "partial")

	def test_flip_with_deferred_parties_keeps_last_reconcile_at_when_maintenance_is_off(self):
		"""Outside maintenance the reconcile is queued: a NULL mark would blank the overview ("preparing")."""
		row = self.flip_marked_fresh(2, maintenance=False)
		self.assertEqual(len(self.enqueued("job_reconcile")), 1)
		self.assertIsNotNone(row.last_reconcile_at)
		self.assertEqual(state.reconcile_due(row, now_datetime()), "none")

	def test_flip_without_deferred_parties_keeps_last_reconcile_at(self):
		row = self.flip_marked_fresh(0, maintenance=True)
		self.assertIsNotNone(row.last_reconcile_at)  # untouched: the stamp the test set before the flip
		self.assertEqual(state.reconcile_due(row, now_datetime()), "none")


class OnFlipReconcileCase(FlipBase, OpenOnlyBase):
	"""After the flip of an `on` build whose open pass ran, one full reconcile re-proves it, and no older run serves."""

	prefix_tag = "onrec"

	@classmethod
	def build_data(cls) -> None:
		cls.fx.invoice(terms=2)
		cls.fx.payment_entry(cls.fx.invoice(terms=0), amount=100)

	def flip_build(self, *, maintenance: bool = False) -> state.IndexState:
		"""Run the started build to the replay, clear the queue record, flip."""
		self.run_full()
		self.enqueue.reset_mock()
		with patch.object(switches, "maintenance_on", return_value=maintenance):
			return self.flip()

	def stopped_full_reconcile(self) -> dict:
		"""A full reconcile of the current build that stopped part way: its cursor, as the state holds it."""
		with (
			patch.object(reconcile, "CHUNK_START", 1),
			patch.object(reconcile, "CHUNK_MAX", 1),
			patch.object(reconcile, "DELTA_SLICE_S", -1),
			patch.object(reconcile.jobs, "enqueue_reconcile"),
		):
			outcome = reconcile.run_reconcile(self.company, full=True)
		self.assertEqual(outcome.status, "continue")
		cursor = _state_row(self.company).reconcile_mark["cursor"]
		self.assertTrue(cursor["full"])
		return cursor

	def second_build_with_stopped_reconcile(self) -> tuple[dict, state.IndexState]:
		"""A first build flipped, a full reconcile of it stopped, a second build flipped: (the old cursor, the state)."""
		self.started_on()
		self.run_full()
		self.flip()
		cursor = self.stopped_full_reconcile()
		self.started(reason="periodic")
		return cursor, self.flip_build()

	def test_on_flip_queues_one_full_reconcile(self):
		self.started_on()
		self.flip_build()
		calls = self.enqueued("job_reconcile")
		self.assertEqual(len(calls), 1)
		self.assertIs(calls[0].kwargs["full"], True)
		self.assertEqual(len(self.enqueued("janitor_job")), 1)

	def test_on_flip_with_deferred_parties_queues_the_partial_alone(self):
		"""The daily full reconcile is the re-proof then: a deferred party's repair would be no miss of the selector."""
		self.started_on()
		self.run_full()
		real = delta.run_delta

		def run(*args, **kwargs):
			return dataclasses.replace(real(*args, **kwargs), deferred=2)

		self.enqueue.reset_mock()
		with patch.object(delta, "run_delta", side_effect=run):
			self.flip()
		self.assertEqual([call.kwargs["full"] for call in self.enqueued("job_reconcile")], [False])

	def test_shadow_and_off_flips_queue_no_full_reconcile(self):
		for key in ("shadow", "off"):
			with self.subTest(key=key):
				_wipe(self.company)
				self.key = key
				self.started()
				self.flip_build()
				self.assertEqual(self.enqueued("job_reconcile"), [])

	def test_on_build_that_ended_as_a_shadow_build_queues_none(self):
		"""The key lowered the mode during the build: the full pass ran, the open pass did not."""
		self.started_on()
		self.key = "shadow"
		self.flip_build()
		self.assertEqual(self.enqueued("job_reconcile"), [])

	def test_on_build_that_fell_back_after_an_error_queues_none(self):
		self.started_on()
		with patch.object(open_selector, "select_unit", side_effect=ValueError("x")):
			self.flip_build()
		self.assertEqual(self.enqueued("job_reconcile"), [])

	def test_on_build_that_fell_back_during_the_open_pass_queues_none(self):
		"""The open pass ran for a while and then lost its candidates: the full pass built the calendar."""
		version = self.started_on()
		with patch.object(rebuild, "VOUCHERS_PER_TXN", 2):
			self.run_open_units(1)
			self.drop_candidate(version, last=True)
			self.flip_build()
		self.assertEqual(self.enqueued("job_reconcile"), [])

	def test_summary_keeps_the_ledger_watermark_the_build_started_at(self):
		"""The re-proof reads `ple_start` of the flipped build: the flip must write it before it clears `rebuild_start`."""
		version = self.started_on()
		start = _state_row(self.company).rebuild_start["ple"]
		self.flip_build()
		self.assertEqual(
			get_datetime(_summary(self.company, version)["counters"]["ple_start"]), get_datetime(start)
		)

	def test_version_bump_during_open_pass_queues_no_reconcile(self):
		"""The constant moved while the open pass ran: the full pass built the calendar, so nothing is re-proved."""
		self.started_on()
		with patch.object(rebuild, "VOUCHERS_PER_TXN", 2):
			self.run_open_units(1)
			self.bump_version()
			self.flip_build()
		self.assertEqual(self.enqueued("job_reconcile"), [])

	def test_key_lowered_during_open_pass_queues_no_reconcile(self):
		version = self.started_on()
		with patch.object(rebuild, "VOUCHERS_PER_TXN", 2):
			self.run_open_units(1)
			self.key = "shadow"
			self.flip_build()
		self.assertEqual(self.enqueued("job_reconcile"), [])
		self.assertEqual(_summary(self.company, version)["counters"]["open_fallback"], "config")

	def test_key_off_during_the_replay_does_not_stop_the_build(self):
		"""The key is read by the units of phase 2 only: a build that is in its replay flips as `on` and is re-proved."""
		version = self.started_on()
		self.run_full()
		self.key = "off"
		self.enqueue.reset_mock()
		row = self.flip()
		self.assertEqual(row.build_version, version)
		self.assertEqual(_summary(self.company, version)["mode_effective"], "on")
		self.assertEqual([call.kwargs["full"] for call in self.enqueued("job_reconcile")], [True])

	def test_on_flip_in_maintenance_marks_the_full_reconcile_due(self):
		"""A reconcile job does nothing in maintenance: the full run is marked due, for the tick to queue after it.

		Only the full mark moves: a NULL `last_reconcile_at` would blank the overview ("preparing")."""
		self.started_on()
		self.run_full()
		stamp = now_datetime().replace(microsecond=0)
		_sql_set(self.company, last_reconcile_at=stamp, last_full_reconcile_at=stamp)
		self.enqueue.reset_mock()
		with patch.object(switches, "maintenance_on", return_value=True):
			row = self.flip()
		self.assertEqual(self.enqueued("job_reconcile"), [])
		self.assertIsNone(row.last_full_reconcile_at)
		self.assertIsNotNone(row.last_reconcile_at)
		self.assertEqual(state.reconcile_due(row, now_datetime()), "full")

	def test_on_flip_in_maintenance_with_deferred_parties_leaves_the_partial_due_only(self):
		self.started_on()
		self.run_full()
		stamp = now_datetime().replace(microsecond=0)
		_sql_set(self.company, last_reconcile_at=stamp, last_full_reconcile_at=stamp)
		real = delta.run_delta

		def run(*args, **kwargs):
			return dataclasses.replace(real(*args, **kwargs), deferred=2)

		with (
			patch.object(delta, "run_delta", side_effect=run),
			patch.object(switches, "maintenance_on", return_value=True),
		):
			row = self.flip()
		self.assertIsNone(row.last_reconcile_at)
		self.assertIsNotNone(row.last_full_reconcile_at)

	def test_shadow_flip_in_maintenance_marks_nothing_due(self):
		self.key = "shadow"
		self.started()
		self.run_full()
		stamp = now_datetime().replace(microsecond=0)
		_sql_set(self.company, last_reconcile_at=stamp, last_full_reconcile_at=stamp)
		with patch.object(switches, "maintenance_on", return_value=True):
			row = self.flip()
		self.assertEqual(state.reconcile_due(row, now_datetime()), "none")

	def test_on_flip_drops_the_full_cursor_of_an_older_run(self):
		"""A full run that started before the flip read the old build: it must not serve as the re-proof."""
		_, row = self.second_build_with_stopped_reconcile()
		self.assertNotIn("cursor", row.reconcile_mark)
		self.assertEqual(len(self.enqueued("job_reconcile")), 1)

	def test_the_full_run_after_the_flip_starts_after_it(self):
		"""The cursor that spanned the flip is gone: the queued full run starts fresh, so it is the re-proof."""
		cursor, row = self.second_build_with_stopped_reconcile()
		flipped = row.last_rebuild_at
		with patch.object(reconcile.jobs, "enqueue_reconcile"):
			outcome = reconcile.run_reconcile(self.company, full=True)
		self.assertEqual(outcome.status, "done")
		started = get_datetime(_state_row(self.company).reconcile_mark["ple"])
		self.assertGreater(started, get_datetime(cursor["started"]))
		self.assertGreaterEqual(started, flipped)

	def test_shadow_flip_keeps_the_full_cursor(self):
		"""Only a build that the open pass built drops it: another flip leaves a run that is under way alone."""
		self.key = "shadow"
		self.started()
		self.run_full()
		self.flip()
		cursor = self.stopped_full_reconcile()
		self.started(reason="periodic")
		row = self.flip_build()
		self.assertEqual(row.reconcile_mark["cursor"]["started"], cursor["started"])

	def test_on_flip_keeps_a_partial_cursor(self):
		"""Only the full cursor spans the flip wrongly: a partial run that is under way is left alone."""
		self.started_on()
		self.run_full()
		self.flip()
		with (
			patch.object(reconcile, "CHUNK_START", 1),
			patch.object(reconcile, "CHUNK_MAX", 1),
			patch.object(reconcile, "DELTA_SLICE_S", -1),
			patch.object(reconcile.jobs, "enqueue_reconcile"),
		):
			outcome = reconcile.run_reconcile(self.company, full=False)
		self.assertEqual(outcome.status, "continue")
		cursor = _state_row(self.company).reconcile_mark["cursor"]
		self.assertFalse(cursor["full"])
		self.started(reason="periodic")
		row = self.flip_build()
		self.assertEqual(row.reconcile_mark["cursor"]["started"], cursor["started"])

	def test_on_flip_keeps_the_other_marks_of_the_last_run(self):
		"""Only the cursor goes: the marks of the last finished run (`ple`, `patch_log`, `tz`) stay."""
		self.started_on()
		self.run_full()
		self.flip()
		with patch.object(reconcile.jobs, "enqueue_reconcile"):
			reconcile.run_reconcile(self.company, full=True)
		before = _state_row(self.company).reconcile_mark
		self.assertIn("ple", before)
		self.stopped_full_reconcile()
		self.started(reason="periodic")
		row = self.flip_build()
		self.assertNotIn("cursor", row.reconcile_mark)
		self.assertEqual(
			{key: row.reconcile_mark.get(key) for key in ("unreconcile", "patch_log", "tz")},
			{key: before.get(key) for key in ("unreconcile", "patch_log", "tz")},
		)


class ReplayHeartbeatCase(FlipBase):
	"""RES-m5: a replay slice touches the heartbeat, so the site slot and `resume_if_dead` see it alive."""

	prefix_tag = "beat"

	def setUp(self):
		super().setUp()
		prefix = f"jarvis:pcal2:bench_build:test:{uuid4().hex}:"
		self.enterContext(patch.object(bench_slots, "_SLOT_PREFIX", prefix))
		self.enterContext(patch.object(bench_slots.constants, "BENCH_BUILD_SLOTS", 1))
		self.addCleanup(frappe.cache.execute_command, "DEL", frappe.cache.make_key(prefix + "0", shared=True))

	@classmethod
	def build_data(cls) -> None:
		cls.fx.invoice(terms=0)

	def test_replay_slice_touches_heartbeat(self):
		version = self.to_replay().building_version
		old = now_datetime() - timedelta(hours=1)
		_sql_set(self.company, building_heartbeat=old)
		with patch.object(delta, "run_delta", return_value=delta.DeltaOutcome("continue")):
			self.assertEqual(rebuild.run_rebuild_slice(self.company, version), rebuild.CONTINUE)
		self.assertGreater(_state_row(self.company).building_heartbeat, old + timedelta(minutes=30))

	def test_replay_heartbeat_checks_chain_alive_and_renews_slot(self):
		with patch.object(rebuild, "LARGE_REBUILD_ROWS", 0):
			row = self.to_replay()
		self.assertEqual(row.building_large, 1)
		slot = bench_slots.claim(self.company, "index")
		self.assertIsNotNone(slot)
		frappe.cache.execute_command("EXPIRE", slot.key, 10)
		_sql_set(self.company, building_heartbeat=now_datetime() - timedelta(hours=1))

		def replay(*args, **kwargs):
			self.assertGreater(frappe.cache.execute_command("TTL", slot.key), 10)
			return delta.DeltaOutcome("continue")

		with (
			patch.object(rebuild, "chain_alive", wraps=rebuild.chain_alive) as alive,
			patch.object(rebuild.jobs, "chain_job_status", return_value="queued"),
			patch.object(
				bench_slots.Slot, "keep_alive", autospec=True, side_effect=bench_slots.Slot.keep_alive
			) as keep_alive,
			patch.object(delta, "run_delta", side_effect=replay),
		):
			self.assertEqual(rebuild_flip.replay_slice(self.company, row.building_version), rebuild.CONTINUE)
		alive.assert_called()
		keep_alive.assert_called_once_with(slot)

	def test_failed_renewal_during_final_replay_parks_index_build(self):
		with patch.object(rebuild, "LARGE_REBUILD_ROWS", 0):
			row = self.to_replay()
		self.assertEqual(row.building_large, 1)
		self.enqueue.reset_mock()
		peer = f"{PREFIX}slot_holder"

		def replay(*args, lock, **kwargs):
			if lock is not None:
				bench_slots.release(self.company, "index")
				self.assertIsNotNone(bench_slots.claim(peer, "duck"))
			return delta.DeltaOutcome("done")

		with patch.object(delta, "run_delta", side_effect=replay):
			self.assertEqual(rebuild.run_rebuild_slice(self.company, row.building_version), rebuild.WAITING)
		parked = _state_row(self.company)
		self.assertEqual(parked.building_version, row.building_version)
		self.assertEqual(parked.build_version, row.build_version)
		self.assertEqual(parked.building_large, 0)
		self.assertTrue(rebuild.is_parked(parked))
		self.assertEqual(parked.rebuild_checkpoint["slice_seq"], row.rebuild_checkpoint["slice_seq"] + 1)
		self.assertTrue(bench_slots.renew(peer, "duck"))
		self.enqueue.assert_not_called()


class ReplayOutcomeCase(FlipBase):
	prefix_tag = "outc"

	@classmethod
	def build_data(cls) -> None:
		cls.fx.invoice(terms=0)

	def test_replay_continue_requeues_rebuild_slice(self):
		version = self.to_replay().building_version
		self.enqueue.reset_mock()
		with patch.object(delta, "run_delta", return_value=delta.DeltaOutcome("continue")) as run:
			self.assertEqual(rebuild.run_rebuild_slice(self.company, version), rebuild.CONTINUE)
		self.assertEqual(run.call_args.kwargs["target"], version)
		self.assertEqual(len(self.enqueued("job_rebuild_slice")), 1)
		self.assertEqual(self.enqueue.call_args.kwargs["build_version"], version)
		self.assertEqual(self.enqueued("job_delta"), [])  # a replay never queues a delta
		self.assertEqual(_state_row(self.company).building_version, version)

	def test_replay_busy_requeues_rebuild_slice(self):
		version = self.to_replay().building_version
		self.enqueue.reset_mock()
		with writer_lock(self.company):
			self.assertEqual(rebuild.run_rebuild_slice(self.company, version), rebuild.BUSY)
		self.assertEqual(len(self.enqueued("job_rebuild_slice")), 1)
		self.assertEqual(self.enqueued("job_delta"), [])
		self.assertEqual(_state_row(self.company).building_version, version)

	def test_busy_during_the_final_step_requeues(self):
		version = self.to_replay().building_version
		self.enqueue.reset_mock()

		def busy(company):
			raise lock_mod.WriterBusy("held")

		with patch.object(rebuild_flip, "writer_lock", busy):
			self.assertEqual(rebuild.run_rebuild_slice(self.company, version), rebuild.BUSY)
		self.assertEqual(len(self.enqueued("job_rebuild_slice")), 1)

	def test_deadlock_runs_the_slice_again(self):
		version = self.to_replay().building_version
		real = delta.run_delta
		calls = []

		def conflict_once(company, **kwargs):
			calls.append(kwargs)
			if len(calls) == 1:
				raise writer.WriteConflict("deadlock")
			return real(company, **kwargs)

		with patch.object(delta, "run_delta", conflict_once), patch("time.sleep"):
			self.assertEqual(rebuild.run_rebuild_slice(self.company, version), rebuild.FLIPPED)
		self.assertGreaterEqual(len(calls), 2)

	def test_stale_and_lost(self):
		version = self.to_replay().building_version
		self.assertEqual(rebuild_flip.replay_slice(self.company, version + 1), rebuild_flip.STALE)
		self.assertEqual(rebuild_flip.replay_slice(f"{PREFIX}nobody", version), rebuild_flip.LOST)
		self.assertEqual(_state_row(self.company).building_version, version)

	def test_failed_rebuild_alerts_and_keeps_old(self):
		old = self.flipped_first_fill()
		old_rows = _signature(self.company, old.build_version)
		_sql_set(self.company, index_format="pcal-index-0")
		version = self.to_replay(reason="format").building_version
		self.enqueue.reset_mock()
		with (
			patch.object(delta, "run_delta", side_effect=RuntimeError("boom")),
			patch.object(rebuild.metrics, "queue_alert") as alert,
		):
			self.assertEqual(rebuild.run_rebuild_slice(self.company, version), rebuild.FAILED)
		alert.assert_called_once()
		self.assertEqual(alert.call_args.args[0], "rebuild_failed")
		self.assertNotIn(self.company, alert.call_args.args[2])
		row = _state_row(self.company)
		self.assertEqual(
			(row.build_version, row.building_version), (old.build_version, version)
		)  # kept for resume
		self.assertEqual(_signature(self.company, old.build_version), old_rows)  # the old build still serves
		self.assertEqual(self.enqueued("job_rebuild_slice"), [])  # a failure must not loop

	def test_slice_that_reaches_the_replay_queues_the_next_one(self):
		version = self.started().building_version
		self.enqueue.reset_mock()
		self.assertEqual(rebuild.run_rebuild_slice(self.company, version), rebuild.REPLAY)
		self.assertEqual(len(self.enqueued("job_rebuild_slice")), 1)
		self.assertEqual(_state_row(self.company).build_version, 0)  # the flip is the next slice's


class WindowRecomputeCase(FlipBase):
	"""BN-31: the first invoice of an empty side arrives while the rebuild runs."""

	prefix_tag = "wind"

	@classmethod
	def build_data(cls) -> None:
		cls.fx.invoice(terms=0)  # receivable only: the payable side is empty

	def test_first_payable_invoices_get_their_window_at_the_flip(self):
		replay = self.to_replay()
		self.assertEqual(rebuild.empty_sides(replay, building=True), {"Payable"})
		for due in (None, None, add_days(self.fx.today, 600)):
			extra = {"due_date": due} if due else {}
			self.fx.invoice(side="Payable", terms=0, **extra)
		frappe.db.commit()
		version = replay.building_version
		row = self.flip()
		self.assertEqual(rebuild.empty_sides(row), set())
		self.assertEqual((row.lmin_payable, row.lmax_payable), _expected_window(self.company, "Payable"))
		expected = _expected_outliers(self.company, "Payable")
		self.assertEqual(len(expected), 1)
		self.assertEqual({o for o in _outliers(self.company, version) if o[0] == "Payable"}, expected)
		self.assertEqual(row.window_set, 1)


class EmptySideRecomputeCase(FlipBase):
	prefix_tag = "wnd2"

	@classmethod
	def build_data(cls) -> None:
		cls.fx.invoice(terms=0)

	def test_side_without_k44_invoice_stays_empty(self):
		"""The recompute is asked for, but the side has no K-44 invoice any more: still ready, no window."""
		replay = self.to_replay()
		checkpoint = {**replay.rebuild_checkpoint, "window_recompute": ["Payable"]}
		_sql_set(self.company, rebuild_checkpoint=json.dumps(checkpoint))
		row = self.flip()
		self.assertEqual(rebuild.empty_sides(row), {"Payable"})
		self.assertEqual({o for o in _outliers(self.company, row.build_version) if o[0] == "Payable"}, set())


class JanitorBase(FlipBase):
	"""Rows are seeded by hand: the janitor only looks at (company, build_version) and the names."""

	prefix_tag = "jani"

	@classmethod
	def build_data(cls) -> None:
		cls.fx.invoice(terms=0)

	def seed(self, company: str, version: int, rows: int = 3) -> None:
		"""`rows` Open Day, Open Item and Outlier Term rows of the build."""
		stamp = now_datetime()
		stamps = (stamp, stamp, "Administrator", "Administrator")
		day = [
			(
				f"{company}-{version}-{n}",
				company,
				version,
				"Receivable",
				"due",
				add_days(stamp, n),
				"term",
				*stamps,
			)
			for n in range(rows)
		]
		frappe.db.bulk_insert(
			DOCTYPE_OPEN_DAY,
			["name", "company", "build_version", "side", "date_basis", "day", "kind", "creation", "modified", "modified_by", "owner"],
			day,
		)  # fmt: skip
		item = [(f"{n[0]}-i", *n[1:4], *stamps) for n in day]
		frappe.db.bulk_insert(
			DOCTYPE_OPEN_ITEM, ["name", "company", "build_version", "side", "creation", "modified", "modified_by", "owner"], item
		)  # fmt: skip
		outlier = [(f"{n[0]}-o", *n[1:4], *stamps) for n in day]
		frappe.db.bulk_insert(
			DOCTYPE_OUTLIER, ["name", "company", "build_version", "side", "creation", "modified", "modified_by", "owner"], outlier
		)  # fmt: skip
		frappe.db.commit()

	def rows(self, company: str, version: int) -> int:
		return sum(_count(table, company, version) for table in (ITEM_TABLE, DAY_TABLE, OUTLIER_TABLE))

	def seed_candidates(self, company: str, version: int, rows: int = 3) -> None:
		"""`rows` Open Candidate rows of the build (the janitor only looks at company, build_version and name)."""
		stamp = now_datetime()
		frappe.db.bulk_insert(
			DOCTYPE_CANDIDATE,
			["name", "company", "build_version", "voucher_type", "voucher_no", "reason", "creation", "modified", "modified_by", "owner"],
			[
				(f"{company}-{version}-c{n}", company, version, "Sales Invoice", f"SINV-{n}", "open", stamp, stamp, "Administrator", "Administrator")
				for n in range(rows)
			],
		)  # fmt: skip
		frappe.db.commit()

	def candidates(self, company: str, version: int) -> int:
		return _count(CANDIDATE_TABLE, company, version)

	def state_with(self, company: str, **columns) -> None:
		with patch.object(state, "company_exists", return_value=True):  # a phantom company has no document
			state.create(company)
		frappe.db.commit()
		_sql_set(company, **columns)

	def orphan_company(self) -> str:
		company = f"{PREFIX}orph{uuid4().hex[:10]}"
		self.extra_companies.add(company)
		return company


class JanitorCase(JanitorBase):
	def test_janitor_deletes_old_build_in_chunks(self):
		self.state_with(self.company, build_version=NEW_BUILD)
		self.seed(self.company, OLD_BUILD, rows=5)
		self.seed(self.company, NEW_BUILD, rows=2)
		real = rebuild_flip.delete_build_chunk
		sizes = []

		def spy(table, company, version):
			sizes.append(real(table, company, version))
			return sizes[-1]

		with patch.object(purge, "DELETE_CHUNK", 2), patch.object(rebuild_flip, "delete_build_chunk", spy):
			deleted = rebuild_flip.janitor_company(self.company)
		self.assertEqual(deleted, 15)
		self.assertEqual(max(sizes), 2)  # never more than a chunk
		self.assertEqual(len([s for s in sizes if s]), 9)  # 5 rows of each table: 3 chunks of 2, 2, 1
		self.assertEqual(self.rows(self.company, OLD_BUILD), 0)
		self.assertEqual(self.rows(self.company, NEW_BUILD), 6)

	def test_janitor_deletes_old_build_candidates(self):
		self.state_with(self.company, build_version=NEW_BUILD, building_version=STALE_BUILD)
		self.seed_candidates(self.company, OLD_BUILD, rows=5)
		self.seed_candidates(self.company, STALE_BUILD, rows=2)
		with patch.object(purge, "DELETE_CHUNK", 2):
			self.assertEqual(rebuild_flip.janitor_company(self.company), 5)
		self.assertEqual(self.candidates(self.company, OLD_BUILD), 0)
		self.assertEqual(self.candidates(self.company, STALE_BUILD), 2)  # the building build keeps its rows

	def test_janitor_deletes_the_candidates_of_the_flipped_build(self):
		"""m4: after the flip the candidate rows of the current build have served; the Build Summary holds the evidence."""
		self.state_with(self.company, build_version=NEW_BUILD)
		self.seed_candidates(self.company, NEW_BUILD, rows=5)
		self.seed(self.company, NEW_BUILD, rows=2)  # the index rows of the current build are never touched
		with patch.object(purge, "DELETE_CHUNK", 2):
			self.assertEqual(rebuild_flip.janitor_company(self.company), 5)
		self.assertEqual(self.candidates(self.company, NEW_BUILD), 0)
		self.assertEqual(self.rows(self.company, NEW_BUILD), 6)

	def test_janitor_sparing_a_version_is_per_table(self):
		self.assertEqual(rebuild_flip._live_versions(False, 5, 7), {5, 7})
		self.assertEqual(rebuild_flip._live_versions(True, 5, 7), {7})

	def test_orphan_sweep_deletes_candidates_of_a_company_without_state(self):
		orphan = self.orphan_company()
		self.seed_candidates(orphan, OLD_BUILD, rows=3)
		self.assertGreaterEqual(rebuild_flip.sweep_orphans(), 3)
		self.assertEqual(self.candidates(orphan, OLD_BUILD), 0)

	def test_daily_requeue_sees_candidate_rows(self):
		"""A company whose only rows of a dead build, or of the flipped build, are candidates still gets its janitor."""
		stale, clean, flipped = (self.orphan_company() for _ in range(3))
		self.state_with(stale, build_version=NEW_BUILD)
		self.seed_candidates(stale, OLD_BUILD, rows=1)  # in no live build, and no other table holds a row
		self.state_with(clean, build_version=NEW_BUILD, building_version=STALE_BUILD)
		self.seed_candidates(clean, STALE_BUILD, rows=1)  # the building build keeps its candidates
		self.state_with(flipped, build_version=NEW_BUILD)
		self.seed_candidates(
			flipped, NEW_BUILD, rows=1
		)  # m4: the janitor of the flip did not run (maintenance)
		listed = set(rebuild_flip.companies_with_orphaned_builds())
		self.assertEqual({stale, clean, flipped} & listed, {stale, flipped})
		self.enqueue.reset_mock()
		schedule._requeue_janitors()
		queued = {call.kwargs["company"] for call in self.enqueued("janitor_job")}
		self.assertEqual({stale, clean, flipped} & queued, {stale, flipped})

	def test_present_skips_missing_table(self):
		"""Pre-migrate code on a site without the candidate table: no query touches it, so no 1146 (C1-DEP-1)."""
		stale, orphan = self.orphan_company(), self.orphan_company()
		self.state_with(stale, build_version=NEW_BUILD)
		self.seed_candidates(stale, OLD_BUILD, rows=2)
		self.seed_candidates(orphan, OLD_BUILD, rows=2)
		self.seed(orphan, OLD_BUILD, rows=1)  # an Open Item row too: the sweep reaches its table loop
		real = frappe.db.table_exists

		def table_exists(doctype, *args, **kwargs):
			return doctype != DOCTYPE_CANDIDATE and real(doctype, *args, **kwargs)

		with (
			patch.object(frappe.db, "table_exists", side_effect=table_exists),
			patch.object(frappe.db, "sql", wraps=frappe.db.sql) as sql,
		):
			self.assertNotIn(CANDIDATE_TABLE, present(INDEX_TABLES))
			self.assertEqual(present(INDEX_TABLES), tuple(t for t in INDEX_TABLES if t != CANDIDATE_TABLE))
			rebuild_flip.companies_with_orphaned_builds()
			rebuild_flip.janitor_company(stale)
			rebuild_flip.sweep_orphans()
			purge.purge_rows_job(orphan, [OLD_BUILD])
			purge.purge_in_transaction(stale)
			frappe.db.rollback()
		touched = [str(call.args[0]) for call in sql.call_args_list if CANDIDATE_TABLE in str(call.args[0])]
		self.assertEqual(touched, [])
		self.assertEqual(
			self.candidates(stale, OLD_BUILD) + self.candidates(orphan, OLD_BUILD), 4
		)  # left alone

	def test_janitor_never_touches_current_or_building(self):
		self.state_with(self.company, build_version=NEW_BUILD, building_version=OLD_BUILD)
		for version in (NEW_BUILD, OLD_BUILD, STALE_BUILD):
			self.seed(self.company, version)
		self.assertEqual(rebuild_flip.janitor_company(self.company), 9)
		self.assertEqual(self.rows(self.company, STALE_BUILD), 0)
		self.assertEqual(self.rows(self.company, NEW_BUILD), 9)
		self.assertEqual(self.rows(self.company, OLD_BUILD), 9)

	def test_janitor_spares_build_started_mid_sweep(self):
		"""Between two batches a rebuild claims the version: the pointer is read again and the rows stay."""
		self.state_with(self.company, build_version=NEW_BUILD)
		self.seed(self.company, STALE_BUILD, rows=4)
		real = rebuild_flip._guarded_batch
		calls = []

		def claim_then_batch(company, table, version):
			calls.append(table)
			if len(calls) == 2:
				_sql_set(company, building_version=version)
			return real(company, table, version)

		with (
			patch.object(purge, "DELETE_CHUNK", 1),
			patch.object(rebuild_flip, "_guarded_batch", claim_then_batch),
		):
			self.assertEqual(rebuild_flip.janitor_company(self.company), 1)  # one row, before the claim
		self.assertEqual(self.rows(self.company, STALE_BUILD), 11)

	def test_janitor_busy_lock_stops_the_company(self):
		self.state_with(self.company, build_version=NEW_BUILD)
		self.seed(self.company, OLD_BUILD)
		with writer_lock(self.company):
			self.assertEqual(rebuild_flip.janitor_company(self.company), 0)
		self.assertEqual(self.rows(self.company, OLD_BUILD), 9)
		calls = self.enqueued("janitor_job")  # RES-m4: a busy lock queues the janitor again
		self.assertEqual([call.kwargs["company"] for call in calls], [self.company])

	def test_janitor_past_its_budget_queues_itself_again(self):
		self.state_with(self.company, build_version=NEW_BUILD)
		self.seed(self.company, OLD_BUILD, rows=5)
		with patch.object(purge, "DELETE_CHUNK", 2), patch.object(rebuild_flip, "JANITOR_SLICE_S", 0):
			deleted = rebuild_flip.janitor_company(self.company)
		self.assertEqual(deleted, 2)  # one batch, then the budget is spent
		self.assertEqual(self.rows(self.company, OLD_BUILD), 13)
		self.assertEqual(len(self.enqueued("janitor_job")), 1)

	def test_orphan_sweep_past_its_budget_queues_the_janitor_again(self):
		orphan = self.orphan_company()
		self.seed(orphan, OLD_BUILD, rows=5)
		with patch.object(purge, "DELETE_CHUNK", 2), patch.object(rebuild_flip, "JANITOR_SLICE_S", 0):
			self.assertEqual(rebuild_flip.sweep_orphans(), 2)
		self.assertEqual(self.rows(orphan, OLD_BUILD), 13)
		self.assertEqual([call.kwargs["company"] for call in self.enqueued("janitor_job")], [orphan])

	def test_requeue_janitors_queues_only_companies_with_rows_in_a_dead_build(self):
		"""The daily pass on real Index State rows and real index rows (no query mock)."""
		stale, clean, building, no_state = (self.orphan_company() for _ in range(4))
		self.state_with(stale, build_version=NEW_BUILD)
		self.seed(stale, NEW_BUILD, rows=1)
		self.seed(stale, OLD_BUILD, rows=1)  # in no live build
		self.state_with(clean, build_version=NEW_BUILD)
		self.seed(clean, NEW_BUILD, rows=1)
		self.state_with(building, build_version=NEW_BUILD, building_version=OLD_BUILD)
		self.seed(building, NEW_BUILD, rows=1)
		self.seed(building, OLD_BUILD, rows=1)  # the building build is live too
		self.seed(no_state, OLD_BUILD, rows=1)  # no Index State: `sweep_orphans` takes it, not this pass
		ours = {stale, clean, building, no_state}
		with patch.object(frappe.db, "sql", wraps=frappe.db.sql) as sql:
			self.assertEqual(ours & set(rebuild_flip.companies_with_orphaned_builds()), {stale})
		selects = [str(call.args[0]) for call in sql.call_args_list if str(call.args[0]).startswith("SELECT")]
		self.assertEqual(len(selects), 5)  # the Index State rows, then one query per index table, no loop
		self.enqueue.reset_mock()
		schedule._requeue_janitors()
		self.assertEqual(ours & {call.kwargs["company"] for call in self.enqueued("janitor_job")}, {stale})
		self.enqueue.reset_mock()
		with patch.object(switches, "maintenance_on", return_value=True):
			schedule._requeue_janitors()
		self.assertEqual(self.enqueued("janitor_job"), [])

	def test_janitor_deletes_orphans_after_purge(self):
		orphan = self.orphan_company()
		self.seed(orphan, OLD_BUILD)
		self.seed(orphan, STALE_BUILD)
		self.state_with(self.company, build_version=NEW_BUILD)
		self.seed(self.company, NEW_BUILD, rows=1)
		self.assertGreaterEqual(rebuild_flip.janitor(), 18)
		self.assertEqual(self.rows(orphan, OLD_BUILD) + self.rows(orphan, STALE_BUILD), 0)
		self.assertEqual(self.rows(self.company, NEW_BUILD), 3)  # a company with state is not an orphan

	def test_orphan_sweep_only_captured_versions(self):
		orphan = self.orphan_company()
		self.seed(orphan, OLD_BUILD, rows=3)
		real = rebuild_flip.delete_build_chunk
		written = []

		def write_new_version_then_delete(table, company, version):
			if not written:
				written.append(True)
				self.seed(company, NEW_BUILD)  # written after the sweep began
			return real(table, company, version)

		with patch.object(rebuild_flip, "delete_build_chunk", write_new_version_then_delete):
			self.assertGreaterEqual(rebuild_flip.sweep_orphans(), 9)
		self.assertEqual(self.rows(orphan, OLD_BUILD), 0)
		self.assertEqual(self.rows(orphan, NEW_BUILD), 9)

	def test_orphan_sweep_stops_when_the_state_appears(self):
		orphan = self.orphan_company()
		self.seed(orphan, OLD_BUILD, rows=3)
		real = rebuild_flip.delete_build_chunk
		calls = []

		def create_state_then_delete(table, company, version):
			calls.append(table)
			count = real(table, company, version)
			if len(calls) == 1:
				state.create(company)  # the company is back: its rows are not orphans any more
				frappe.db.commit()
			return count

		with (
			patch.object(rebuild_flip, "delete_build_chunk", create_state_then_delete),
			patch.object(
				state,
				"company_exists",
				return_value=True,  # the orphan has no Company document (SEC-m3)
			),
		):
			rebuild_flip.sweep_orphans()
		self.assertEqual(self.rows(orphan, OLD_BUILD), 6)  # one table was cleared before the state came back
		self.assertEqual(len(calls), 1)


class MaintenanceStopCase(JanitorBase):
	"""D1: janitor and purge stop in place in maintenance mode and queue nothing."""

	prefix_tag = "mnt"

	def on(self):
		return patch.object(switches, "maintenance_on", return_value=True)

	def after_first_chunk(self, module):
		"""Maintenance turns on once the first chunk delete ran. Return (patcher, calls)."""
		real = module.delete_build_chunk
		calls = []

		def spy(table, company, version):
			calls.append(table)
			return real(table, company, version)

		return (
			calls,
			patch.object(module, "delete_build_chunk", spy),
			patch.object(switches, "maintenance_on", side_effect=lambda: bool(calls)),
		)

	def test_janitor_company_stops_after_one_chunk_without_requeue(self):
		self.state_with(self.company, build_version=NEW_BUILD)
		self.seed(self.company, OLD_BUILD, rows=5)
		with patch.object(purge, "DELETE_CHUNK", 2), self.on():
			self.assertEqual(rebuild_flip.janitor_company(self.company), 2)
		self.assertEqual(self.rows(self.company, OLD_BUILD), 13)
		self.assertEqual(self.enqueued("janitor_job"), [])

	def test_janitor_company_busy_lock_in_maintenance_queues_nothing(self):
		self.state_with(self.company, build_version=NEW_BUILD)
		self.seed(self.company, OLD_BUILD)
		with writer_lock(self.company), self.on():
			self.assertEqual(rebuild_flip.janitor_company(self.company), 0)
		self.assertEqual(self.enqueued("janitor_job"), [])

	def test_sweep_orphans_stops_after_one_chunk_without_requeue(self):
		orphan = self.orphan_company()
		self.seed(orphan, OLD_BUILD, rows=5)
		with patch.object(purge, "DELETE_CHUNK", 2), self.on():
			self.assertEqual(rebuild_flip.sweep_orphans(), 2)
		self.assertEqual(self.rows(orphan, OLD_BUILD), 13)
		self.assertEqual(self.enqueued("janitor_job"), [])

	def test_janitor_job_in_maintenance_returns_before_the_retry_sleep(self):
		self.state_with(self.company, build_version=NEW_BUILD)
		self.seed(self.company, OLD_BUILD)
		with patch.object(purge.time, "sleep") as sleep, self.on():
			self.assertEqual(purge.janitor_job(self.company, retry=True), 0)
		sleep.assert_not_called()
		self.assertEqual(self.rows(self.company, OLD_BUILD), 9)
		self.assertEqual(self.enqueued("janitor_job"), [])

	def test_janitor_job_stopped_mid_chunk_skips_the_sweep_and_the_retry(self):
		orphan = self.orphan_company()
		self.seed(orphan, OLD_BUILD, rows=2)
		self.state_with(self.company, build_version=NEW_BUILD)
		self.seed(self.company, OLD_BUILD, rows=5)
		calls, spy, switch = self.after_first_chunk(rebuild_flip)
		with (
			patch.object(purge, "DELETE_CHUNK", 2),
			patch.object(rebuild_flip, "JANITOR_SLICE_S", 0),
			spy,
			switch,
		):
			self.assertEqual(purge.janitor_job(self.company), 2)
		self.assertEqual(self.rows(orphan, OLD_BUILD), 6)  # the sweep did not run
		self.assertEqual(self.enqueued("janitor_job"), [])  # no retry, although the budget was spent

	def test_janitor_job_skips_the_retry_when_maintenance_starts_before_the_check(self):
		"""The budget path still calls `requeue`; if maintenance turns on by then, the retry must not go out."""
		self.state_with(self.company, build_version=NEW_BUILD)

		def budget_spent(company, requeue):
			requeue(company)
			return 0

		with (
			patch.object(rebuild, "janitor_company", side_effect=budget_spent),
			patch.object(rebuild, "sweep_orphans", return_value=0),
			patch.object(switches, "maintenance_on", side_effect=[False, False, True]),
			patch.object(purge.jobs, "enqueue_janitor_retry") as retry,
		):
			self.assertEqual(purge.janitor_job(self.company), 0)
		retry.assert_not_called()  # `more` was set by the budget path, but maintenance turned on by the retry check

	def purge_job(self, company, **patches):
		return (
			patch.object(purge, "purge_redis", return_value=0),
			patch.object(purge.jobs, "enqueue_purge_rows"),
			patch.object(purge.metrics, "metrics_line"),
		)

	def test_maintenance_is_checked_once_per_run_not_once_per_chunk(self):
		"""One `MaintenanceCheck` per run: 15 chunk deletes, one `maintenance_on` call.

		The clock of `switches` is frozen: the 1 s throttle never lapses, however slow the runner is."""
		cases = {
			"janitor_company": (lambda: self.stale_company(), rebuild_flip.janitor_company),
			"sweep_orphans": (lambda: self.orphan_with_rows(), lambda company: rebuild_flip.sweep_orphans()),
			"purge._delete_rows": (
				lambda: self.orphan_with_rows(),
				lambda company: purge._delete_rows(company, [OLD_BUILD], time.monotonic())[0],
			),
		}
		for name, (make_company, run) in cases.items():
			with self.subTest(name):
				company = make_company()
				with (
					patch.object(purge, "DELETE_CHUNK", 2),
					patch.object(switches, "monotonic", return_value=100.0),
					patch.object(switches, "maintenance_on", return_value=False) as on,
				):
					self.assertEqual(run(company), 30)  # 10 rows x 3 tables
				self.assertEqual(on.call_count, 1)
				self.assertEqual(self.enqueued("janitor_job"), [])

	def stale_company(self) -> str:
		self.state_with(self.company, build_version=NEW_BUILD)
		self.seed(self.company, OLD_BUILD, rows=10)
		return self.company

	def orphan_with_rows(self) -> str:
		company = self.orphan_company()
		self.seed(company, OLD_BUILD, rows=10)
		return company

	def test_purge_rows_job_entry_in_maintenance_logs_a_metrics_line(self):
		company = self.orphan_company()
		self.seed(company, OLD_BUILD, rows=3)
		redis, again, _ = self.purge_job(company)
		line = MagicMock()
		with self.on(), redis as redis, again as again, patch.object(purge.metrics, "metrics_line", line):
			self.assertEqual(purge.purge_rows_job(company, [OLD_BUILD]), 0)
		redis.assert_not_called()
		again.assert_not_called()
		fields = next(call.kwargs for call in line.call_args_list if call.args[0] == "purge")
		self.assertEqual((fields["rows"], fields["requeued"], fields["reason"]), (0, False, "maintenance"))
		self.assertEqual(self.rows(company, OLD_BUILD), 9)

	def test_purge_rows_job_mid_loop_maintenance_stop_logs_reason(self):
		company = self.orphan_company()
		self.seed(company, OLD_BUILD, rows=5)
		calls, spy, switch = self.after_first_chunk(purge)
		redis, again, _ = self.purge_job(company)
		line = MagicMock()
		with (
			patch.object(purge, "DELETE_CHUNK", 2),
			spy,
			switch,
			redis,
			again as again,
			patch.object(purge.metrics, "metrics_line", line),
		):
			self.assertEqual(purge.purge_rows_job(company, [OLD_BUILD]), 2)
		again.assert_not_called()
		fields = next(call.kwargs for call in line.call_args_list if call.args[0] == "purge")
		self.assertEqual((fields["requeued"], fields["reason"]), (False, "maintenance"))

	def test_purge_rows_job_finished_normally_has_no_maintenance_reason(self):
		company = self.orphan_company()
		self.seed(company, OLD_BUILD, rows=2)
		redis, again, _ = self.purge_job(company)
		line = MagicMock()
		with (
			patch.object(switches, "maintenance_on", return_value=False),
			redis,
			again as again,
			patch.object(purge.metrics, "metrics_line", line),
		):
			self.assertEqual(purge.purge_rows_job(company, [OLD_BUILD]), 6)
		again.assert_not_called()
		fields = next(call.kwargs for call in line.call_args_list if call.args[0] == "purge")
		self.assertNotIn("reason", fields)
