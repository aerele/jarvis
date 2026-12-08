"""Payment Calendar S4 B5d: bucket mode in the refresh job (flag, mode rule, hint, night only, failures, wiring).

The read is scripted like in `test_payment_calendar_cache_run` (the store, the claim and the swap are real), so
these tests commit and clean up the cache rows. The bucket build itself is tested in `..._buckets_core` and
`..._buckets_engine`; the end-to-end runs through `build_generation` are in `test_payment_calendar_cache_buckets`.

Run ONLY on the test site, never in one process with the e2e or the doctypes cache module:
    bench --site test_jarvis run-tests --module jarvis.tests.test_payment_calendar_cache_buckets_run
"""

import os
import subprocess
import sys
from contextlib import contextmanager
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch

import frappe

from jarvis.payment_calendar import (
	cache,
	cache_alerts,
	cache_refresh,
	cache_shadow,
	cache_spill,
	cache_state,
	cache_status,
	cache_store,
	refresh_reader,
	routing,
	snapshot,
)
from jarvis.payment_calendar.errors import CalendarSourceUnavailable, ReaderFallback
from jarvis.tests.test_payment_calendar_cache_refresh import Clock
from jarvis.tests.test_payment_calendar_cache_run import RunCase, canned
from jarvis.tests.test_payment_calendar_cache_store import GENERATION, HEAD, _row

SMALL_LIMIT = 5
# Ten generic lines (Payment Entry against nothing) and a hundred invoice lines.
BIG_COUNTS = {("Payment Entry", None): 10, ("Sales Invoice", "Sales Invoice"): 100}
SMALL_COUNTS = {("Payment Entry", None): 2, ("Sales Invoice", "Sales Invoice"): 100}
REAL_BUCKETS_ENABLED = cache_state.buckets_enabled


def control_of(counts):
	return lambda company, side: cache_refresh.Control(
		frozenset({"Sales Invoice"}), sum(counts.values()), dict(counts)
	)


class BucketRunCase(RunCase):
	"""A scripted job with the bucket flag as a switch of the test."""

	def setUp(self):
		super().setUp()
		self.flag = False
		self.start(patch.object(cache_state, "buckets_enabled", side_effect=lambda: self.flag))
		self.probe = self.start(patch.object(cache_spill, "probe"))
		self.guard = self.start(patch.object(refresh_reader, "collation_guard"))
		self.start(patch.object(cache_refresh, "SINGLE_PASS_LINE_LIMIT", SMALL_LIMIT))
		self.counted = self.start(patch.object(cache, "count_skip"))
		self.control(BIG_COUNTS)

	def control(self, counts):
		self.start(patch.object(cache_refresh, "_control", control_of(counts)))

	def night(self, **kwargs):
		kwargs.setdefault("opened", False)
		return self.go(night=True, any_time=True, **kwargs)

	def first_generation(self):
		"""A head and a current generation, written with the flag off."""
		flag, self.flag = self.flag, False
		try:
			self.assertEqual(self.go().outcome, "swapped")
		finally:
			self.flag = flag
		self.clock.now += 10_000
		self.script.clear()

	def head_row(self):
		frappe.db.rollback()
		return frappe.db.sql(
			f"select bucket_next, bucket_next_build, failures, last_failure from `tab{HEAD}` where name=%s",
			(cache_store.head_name(self.company, self.side),),
			as_dict=True,
		)[0]

	def generations(self):
		frappe.db.rollback()
		return frappe.db.sql(
			f"select state, outcome, failure_class, build_mode, bucket_count from `tab{GENERATION}` order by name",
			as_dict=True,
		)

	def statements(self):
		"""Record every statement sent through `frappe.db.sql` while the test runs."""
		seen = []
		real = frappe.db.sql

		def spy(query, *args, **kwargs):
			seen.append(str(query))
			return real(query, *args, **kwargs)

		self.start(patch.object(frappe.db, "sql", spy))
		return seen


class TestFlagOff(BucketRunCase):
	"""AC-B8, AC-B15: flag 0 is today's code."""

	def test_a_big_generic_history_builds_single_pass_and_nothing_reads_the_hint(self):
		seen = self.statements()
		self.assertEqual(self.go().outcome, "swapped")
		self.assertTrue(seen)
		self.assertFalse([text for text in seen if "bucket_next" in text], "bucket_next was read at flag 0")
		self.assertFalse(self.pre_bucketed())
		self.assertIn(self.generations()[-1]["build_mode"], (None, "single"))
		self.probe.assert_not_called()
		self.guard.assert_not_called()

	def pre_bucketed(self):
		return cache_refresh.preflight(self.company, self.side, night=True).bucketed

	def test_the_heads_the_tick_and_the_prewarm_make_no_hint_statement(self):
		self.first_generation()
		seen = self.statements()
		cache.heads_of(self.company)
		cache.heads_of()
		with patch.object(cache, "enqueue_job", return_value=True):
			cache.enqueue_side(self.company, self.side)
			cache.enqueue_side(self.company, self.side, night=True)
		self.assertFalse([text for text in seen if "bucket_next" in text])

	def test_the_prewarm_queues_up_to_the_slots_per_tick_as_today(self):
		self.first_generation()
		settings = cache_state.CacheSettings("shadow", (self.company,), True)
		queued = []
		with (
			patch.object(cache_state, "bench_slots", return_value=3),
			patch.object(cache_state, "free_night_slot", return_value=False),
			patch.object(cache, "unit_in_flight", return_value=True),
			patch.object(cache, "night_marker_set", return_value=False),
			patch.object(cache, "in_prewarm_window", return_value=True),
			patch.object(
				cache, "enqueue_side", side_effect=lambda company, side, **kw: queued.append(side) or "queued"
			),
		):
			cache._prewarm(settings, cache._now().replace(hour=1, minute=14))
		# a unit in flight and no free slot change nothing at flag 0: the one-unit rule is flag 1 only
		self.assertEqual(sorted(queued), sorted(cache_store.SIDES))

	def test_the_failure_classes_that_count_today_still_count(self):
		for klass in ("refused:source_changed", "history_too_large", "readback", "reader_fallback:pin_drift"):
			self.assertNotIn(klass, cache_store.UNCOUNTED_FAILURES)

	def test_client_error_2008_counts_as_an_operational_error_without_reconnecting(self):
		self.script.append(frappe.db.OperationalError(2008, "MySQL client ran out of memory"))
		with patch.object(cache_refresh, "_reopen_connection") as reopen:
			result = self.go()
		self.assertEqual(result.outcome, "failed:error:OperationalError")
		self.assertEqual(self.head_row()["failures"], 1)
		self.assertEqual(self.generations()[-1]["failure_class"], "error:OperationalError")
		reopen.assert_not_called()

	def test_a_memory_error_in_the_cause_counts_as_the_outer_error_without_reconnecting(self):
		error = ValueError("outer")
		error.__cause__ = MemoryError()
		self.script.append(error)
		with patch.object(cache_refresh, "_reopen_connection") as reopen:
			result = self.go()
		self.assertEqual(result.outcome, "failed:error:ValueError")
		self.assertEqual(self.head_row()["failures"], 1)
		reopen.assert_not_called()

	def test_a_direct_memory_error_still_reconnects(self):
		self.script.append(MemoryError())
		with patch.object(cache_refresh, "_reopen_connection") as reopen:
			result = self.go()
		self.assertEqual(result.outcome, "failed:history_too_large")
		self.assertEqual(self.head_row()["failures"], 0)
		reopen.assert_called_once()

	def test_a_reader_failure_keeps_the_trace_and_log_format_without_importing_refresh_reader(self):
		error = ReaderFallback("reader_error", ("class_map",))
		self.script.append(error)
		imports = []
		import_module = __import__

		def track_import(name, namespace=None, local_namespace=None, fromlist=(), level=0):
			if name == refresh_reader.__name__ or (
				name == "jarvis.payment_calendar" and "refresh_reader" in (fromlist or ())
			):
				imports.append(name)
			return import_module(name, namespace, local_namespace, fromlist, level)

		logger = MagicMock()
		with patch("builtins.__import__", track_import), patch.object(frappe, "logger", return_value=logger):
			result = self.go()
		self.assertEqual(result.outcome, "failed:reader_fallback:reader_error")
		self.assertEqual(imports, [])
		trace = cache_status.latest_generations()[(self.company, self.side)]["failure_trace"]
		self.assertEqual(trace, cache_store.trace_of(error))
		lines = [
			call.args[0] for call in logger.info.call_args_list if call.args[0].startswith("cache_refresh ")
		]
		self.assertEqual(
			lines,
			[
				f"cache_refresh start digest={self.digest} side={self.side} night=0",
				f"cache_refresh failed digest={self.digest} side={self.side} klass=reader_fallback:reader_error",
			],
		)

	def test_force_buckets_works_at_flag_zero_and_never_sets_the_hint(self):
		self.first_generation()
		self.script.append(
			cache_refresh.Build(
				[_row()],
				canned().payload,
				cache_store.BuildStats(build_mode="buckets", bucket_count=3),
				frozenset({"Sales Invoice", "Customer"}),
			)
		)
		outcome = cache_refresh.rebuild(self.company, self.side, use_night_slot=True, force_buckets=3)
		self.assertIn(outcome["outcome"], ("swapped", "unchanged"))
		self.guard.assert_called()
		self.probe.assert_called()
		self.assertEqual(self.head_row()["bucket_next"] or 0, 0)
		self.assertEqual(self.generations()[-1]["build_mode"], "buckets")

	def test_force_buckets_uses_bucket_failure_handling_at_flag_zero(self):
		self.script.append(frappe.db.OperationalError(2008, "MySQL client ran out of memory"))
		with patch.object(cache_refresh, "_reopen_connection") as reopen:
			result = cache_refresh.rebuild(self.company, self.side, use_night_slot=True, force_buckets=3)
		self.assertEqual(result["outcome"], "failed:history_too_large")
		self.assertEqual(self.head_row()["failures"], 0)
		reopen.assert_called_once()

	def test_force_buckets_skips_before_the_build_when_the_schema_is_missing(self):
		with (
			patch.object(cache_store, "bucket_columns_exist", return_value=False),
			patch.object(cache_refresh, "run") as run,
		):
			result = cache_refresh.rebuild(self.company, self.side, use_night_slot=True, force_buckets=3)
		self.assertEqual(result, {"outcome": "skipped:not_buildable:bucket_schema", "iterations": 0})
		run.assert_not_called()

	def test_force_buckets_outside_one_to_the_limit_is_refused(self):
		for value in (0, -1, cache_refresh.MAX_FORCE_BUCKETS + 1):
			with self.subTest(value):
				answer = cache_refresh.rebuild(
					self.company, self.side, use_night_slot=True, force_buckets=value
				)
				self.assertEqual(answer["outcome"], "skipped:force_buckets_out_of_range")

	def test_force_buckets_refuses_the_bank_and_a_day_build_and_a_bad_value(self):
		self.assertEqual(
			cache_refresh.rebuild(self.company, "Bank", use_night_slot=True, force_buckets=3)["outcome"],
			"skipped:not_bucketable",
		)
		self.assertEqual(
			cache_refresh.rebuild(self.company, self.side, force_buckets=3)["outcome"],
			"skipped:force_buckets_needs_night_slot",
		)
		self.assertEqual(
			cache_refresh.rebuild(self.company, self.side, use_night_slot=True, force_buckets="3")["outcome"],
			"skipped:force_buckets_needs_night_slot",
		)


class TestFlagOn(BucketRunCase):
	"""AC-B8: mode rule (a), night only, the hint."""

	def setUp(self):
		super().setUp()
		self.flag = True

	def test_tick_and_preflight_use_the_columns_only_after_migration(self):
		self.first_generation()
		cache.set_bucket_hint(self.company, self.side)
		seen = self.statements()
		control = control_of(BIG_COUNTS)(self.company, self.side)
		for missing in (
			(cache_store.GENERATION, "build_mode"),
			(cache_store.HEAD, "bucket_next_build"),
			None,
		):
			seen.clear()
			with (
				self.subTest(missing=missing),
				patch.dict(frappe.conf, pcal_cache_buckets=1),
				patch.object(cache_state, "buckets_enabled", REAL_BUCKETS_ENABLED),
				patch.object(frappe.db, "has_column", side_effect=lambda *column: column != missing),
				patch.object(cache, "_stamp_tick"),
				patch.object(cache, "_isolated"),
				patch.object(cache, "_prewarm") as prewarm,
				patch.object(cache, "enqueue_side"),
			):
				cache.tick()
				prewarm.assert_called_once()
				head = cache.heads_of(self.company)[self.side]
				self.assertEqual(cache_status.build_status()["buckets_flag"], missing is None)
				bucketed, reason = cache_refresh._bucket_preflight(
					self.company, self.side, control, True, None
				)
			self.assertIsNone(reason)
			self.assertEqual((head.bucket_hint, bucketed), (missing is None, missing is None))
			self.assertEqual(any("h.bucket_next" in statement for statement in seen), missing is None)

	def test_by_day_a_bucketed_side_skips_before_the_claim_and_sets_the_hint(self):
		self.first_generation()
		before = len(self.generations())
		result = self.go()
		self.assertEqual(result.outcome, "skipped:night_only_bucketed")
		self.assertEqual(len(self.generations()), before)
		head = self.head_row()
		self.assertEqual((head["bucket_next"], head["bucket_next_build"]), (1, routing.cache_build()))
		self.assertEqual(head["failures"], 0)
		self.assertTrue(cache.skip_memo_set(self.digest, self.side))
		self.assertFalse(cache.skip_memo_set(self.digest, self.side, night=True))
		self.assertEqual(cache.SKIP_MEMO_S["night_only_bucketed"], 3600)
		self.counted.assert_any_call("night_only_bucketed")

	def test_no_day_enqueue_for_a_hinted_side_whatever_the_ticks(self):
		self.first_generation()
		self.go()
		cache.reset_lane_memo()
		with (
			patch.object(cache, "enqueue_job", return_value=True) as enqueue,
			patch.object(cache_state, "lane_live", return_value=True),
			patch.object(cache, "skip_memo_set", return_value=False),
		):
			answers = [cache.enqueue_side(self.company, self.side) for _ in range(6)]
		self.assertEqual(set(answers), {"busy"})
		enqueue.assert_not_called()
		head = cache.heads_of(self.company)[self.side]
		self.assertTrue(head.bucket_hint)
		self.assertFalse(cache.stale(head, cache_state.CacheSettings("shadow", (self.company,), True)))

	def test_a_night_unit_runs_bucketed_and_the_hint_stays(self):
		self.first_generation()
		self.go()
		self.script.append(
			cache_refresh.Build(
				[_row(remaining=Decimal("9.00"))],
				canned().payload,
				cache_store.BuildStats(
					build_mode="buckets", bucket_count=4, bucket_merges=1, max_bucket_mb=7
				),
				frozenset({"Sales Invoice", "Customer"}),
			)
		)
		result = self.night()
		self.assertEqual(result.outcome, "swapped")
		last = self.generations()[-1]
		self.assertEqual((last["build_mode"], last["bucket_count"]), ("buckets", 4))
		self.assertEqual(self.head_row()["bucket_next"], 1)

	def test_a_night_whose_estimate_is_small_builds_single_pass_and_clears_the_hint(self):
		self.first_generation()
		self.go()
		self.control(SMALL_COUNTS)
		self.start(patch.object(cache_refresh, "SINGLE_PASS_LINE_LIMIT", 1_000))
		self.assertEqual(self.head_row()["bucket_next"], 1)
		self.script.append(canned(_row(remaining=Decimal("7.00"))))
		result = self.night()
		self.assertEqual(result.outcome, "swapped")
		self.assertIn(self.generations()[-1]["build_mode"], (None, "single"))
		self.assertEqual(self.head_row()["bucket_next"], 0)

	def test_an_operator_build_at_flag_one_leaves_the_hint_as_it_was(self):
		self.first_generation()
		self.assertEqual(self.head_row()["bucket_next"] or 0, 0)
		self.script.append(
			cache_refresh.Build(
				[_row(remaining=Decimal("4.00"))],
				canned().payload,
				cache_store.BuildStats(build_mode="buckets", bucket_count=2),
				frozenset({"Sales Invoice", "Customer"}),
			)
		)
		outcome = cache_refresh.rebuild(self.company, self.side, use_night_slot=True, force_buckets=2)
		self.assertEqual(outcome["outcome"], "swapped")
		self.assertEqual(self.head_row()["bucket_next"] or 0, 0)

	def test_a_stale_hint_on_a_host_without_unnamed_files_does_not_keep_the_side_from_its_night(self):
		"""C-10: a side that only has a hint (its counts are small) is not refused for the probe: the night may clear it."""
		self.first_generation()
		self.go()  # sets the hint (big counts)
		self.control(SMALL_COUNTS)
		self.start(patch.object(cache_refresh, "SINGLE_PASS_LINE_LIMIT", 1_000))
		self.probe.side_effect = cache_spill.SpillUnsupported
		self.probe.reset_mock()
		pre = cache_refresh.preflight(self.company, self.side, night=True)
		self.assertEqual((pre.skip, pre.bucketed), (None, True))
		self.probe.assert_not_called()
		self.script.append(canned(_row(remaining=Decimal("8.00"))))
		self.assertEqual(self.night().outcome, "swapped")
		self.assertEqual(self.head_row()["bucket_next"], 0)

	def test_a_database_error_in_the_hint_write_never_loses_the_published_generation(self):
		self.first_generation()
		self.script.append(
			cache_refresh.Build(
				[_row(remaining=Decimal("6.00"))],
				canned().payload,
				cache_store.BuildStats(build_mode="buckets", bucket_count=2),
				frozenset({"Sales Invoice", "Customer"}),
			)
		)
		# the first call is the admission's (before the claim); the second is the one after the publish
		with patch.object(
			cache, "set_bucket_hint", side_effect=[None, frappe.db.OperationalError(1205, "lock wait")]
		):
			result = self.night()
		self.assertEqual(result.outcome, "swapped")
		self.assertEqual(self.generations()[-1]["state"], "current")

	def test_the_hint_is_not_written_when_the_build_failed(self):
		self.first_generation()
		self.go()
		self.assertEqual(self.head_row()["bucket_next"], 1)
		self.script.append(ValueError("x"))
		with patch.object(cache, "clear_bucket_hint") as cleared:
			self.control(SMALL_COUNTS)
			self.start(patch.object(cache_refresh, "SINGLE_PASS_LINE_LIMIT", 1_000))
			result = self.night()
		self.assertEqual(result.outcome, "failed:error:ValueError")
		cleared.assert_not_called()

	def test_a_hint_change_is_logged_with_the_digest_and_the_side_only(self):
		self.first_generation()
		logger = MagicMock()
		with patch.object(frappe, "logger", return_value=logger):
			cache.set_bucket_hint(self.company, self.side)
			cache.set_bucket_hint(self.company, self.side)
			cache.clear_bucket_hint(self.company, self.side)
		lines = [str(call) for call in logger.info.call_args_list]
		self.assertEqual(len(lines), 2, "a write that changes nothing logs nothing")
		self.assertTrue(all(self.digest in line and self.company not in line for line in lines))

	def test_a_failed_hint_commit_rolls_back_the_write(self):
		self.first_generation()
		with (
			patch.object(frappe.db, "commit", side_effect=RuntimeError),
			patch.object(frappe.db, "rollback", wraps=frappe.db.rollback) as rollback,
			self.assertRaises(RuntimeError),
		):
			cache.set_bucket_hint(self.company, self.side)
		rollback.assert_called_once()
		self.assertEqual(self.head_row()["bucket_next"] or 0, 0)

	def test_a_new_cache_build_makes_the_hint_not_live_without_a_write(self):
		self.first_generation()
		self.go()
		frappe.db.sql(f"update `tab{HEAD}` set bucket_next_build='another-build'")
		frappe.db.commit()
		seen = self.statements()
		head = cache.heads_of(self.company)[self.side]
		self.assertFalse(head.bucket_hint)
		self.assertFalse([text for text in seen if text.lstrip().lower().startswith("update")])

	def test_a_side_under_the_limit_builds_single_pass_by_day_with_no_bucket_statement(self):
		self.control(SMALL_COUNTS)
		self.start(patch.object(cache_refresh, "SINGLE_PASS_LINE_LIMIT", 1_000))
		seen = self.statements()
		self.assertEqual(self.go().outcome, "swapped")
		self.assertFalse([text for text in seen if "WEIGHT_STRING" in text])
		self.probe.assert_not_called()
		self.assertIn(self.generations()[-1]["build_mode"], (None, "single"))

	def test_the_bank_and_a_single_pass_side_never_run_the_probe_or_the_guard(self):
		self.control(SMALL_COUNTS)
		self.start(patch.object(cache_refresh, "SINGLE_PASS_LINE_LIMIT", 1_000))
		self.probe.side_effect = cache_spill.SpillUnsupported
		pre = cache_refresh.preflight(self.company, self.side, night=False)
		self.assertEqual((pre.skip, pre.bucketed), (None, False))
		self.probe.assert_not_called()

	def test_the_bank_is_never_bucketed_whatever_its_counts_and_the_flag(self):
		self.control(BIG_COUNTS)
		self.probe.side_effect = cache_spill.SpillUnsupported
		bank = cache_refresh.preflight(self.company, "Bank", night=True)
		self.assertEqual((bank.skip, bank.bucketed), (None, False))
		self.probe.assert_not_called()
		self.guard.assert_not_called()

	def test_a_failed_guard_skips_before_the_claim_with_its_class_and_a_memo(self):
		self.first_generation()
		self.guard.side_effect = refresh_reader.BucketNotBuildable("bucket_collation")
		before = len(self.generations())
		result = self.night()
		self.assertEqual(result.outcome, "skipped:not_buildable:bucket_collation")
		self.assertEqual(len(self.generations()), before)
		self.counted.assert_any_call("not_buildable:bucket_collation")
		self.assertEqual(cache.SKIP_MEMO_S["not_buildable:bucket_collation"], 3600)

	def test_a_missing_unnamed_file_skips_with_spill_unsupported(self):
		self.first_generation()
		self.probe.side_effect = cache_spill.SpillUnsupported
		result = self.night()
		self.assertEqual(result.outcome, "skipped:not_buildable:spill_unsupported")

	def test_the_night_pre_warm_queues_one_unit_while_none_of_this_site_is_in_flight(self):
		self.first_generation()
		self.go()
		settings = cache_state.CacheSettings("shadow", (self.company,), True)
		queued = []
		for in_flight in (True, False):
			queued.clear()
			with (
				patch.object(cache_state, "bench_slots", return_value=3),
				patch.object(cache_state, "free_night_slot", return_value=True),
				patch.object(cache, "unit_in_flight", return_value=in_flight),
				patch.object(cache, "night_marker_set", return_value=False),
				patch.object(cache, "in_prewarm_window", return_value=True),
				patch.object(
					cache,
					"enqueue_side",
					side_effect=lambda company, side, **kw: queued.append(side) or "queued",
				),
			):
				cache._prewarm(settings, cache._now().replace(hour=1, minute=14))
			with self.subTest(in_flight=in_flight):
				if in_flight:
					self.assertNotIn(self.side, queued)
					self.assertEqual(
						sorted(queued), ["Bank", "Payable"]
					)  # the other sides follow today's rule
				else:
					self.assertIn(self.side, queued)

	def test_two_hinted_sides_with_free_slots_queue_one_unit_in_one_tick(self):
		"""N-M1: the rule holds inside a tick: the queue read at the first hinted side cannot see the unit queued after it."""
		units = cache._TickUnits()
		hinted = {("c", "Receivable"), ("c", "Payable")}
		units._heads = {key: SimpleNamespace(bucket_hint=True, age_s=60) for key in hinted}
		with (
			patch.object(cache_state, "free_night_slot", return_value=True),
			patch.object(cache, "unit_in_flight", return_value=False),
			patch.object(cache, "count_skip") as counted,
		):
			self.assertTrue(units.may_start("c", "Receivable"))
			units.queued("c", "Receivable")
			self.assertFalse(units.may_start("c", "Payable"))
		counted.assert_called_once_with("bucket_unit_deferred")

	def test_a_unit_whose_hint_has_aged_out_is_still_a_unit_for_the_one_unit_rule(self):
		units = cache._TickUnits()
		units._heads = {
			("c", "Receivable"): SimpleNamespace(bucket_hint=True, age_s=cache.HINT_MAX_AGE_S + 5),
			("c", "Payable"): SimpleNamespace(bucket_hint=True, age_s=60),
		}
		with (
			patch.object(cache_state, "free_night_slot", return_value=True),
			patch.object(cache, "unit_in_flight", return_value=False),
		):
			self.assertTrue(units.may_start("c", "Receivable"))
			units.queued("c", "Receivable")
			self.assertFalse(units.may_start("c", "Payable"))

	def test_a_queued_side_without_a_hint_does_not_hold_the_next_hinted_side(self):
		units = cache._TickUnits()
		units._heads = {("c", "Receivable"): SimpleNamespace(bucket_hint=False, age_s=60)}
		units._heads[("c", "Payable")] = SimpleNamespace(bucket_hint=True, age_s=60)
		with (
			patch.object(cache_state, "free_night_slot", return_value=True),
			patch.object(cache, "unit_in_flight", return_value=False),
		):
			units.queued("c", "Receivable")
			self.assertTrue(units.may_start("c", "Payable"))

	def test_the_prewarm_with_three_slots_and_two_hinted_sides_queues_only_one_of_them(self):
		settings = cache_state.CacheSettings("shadow", ("c",), True)
		heads = {
			("c", side): SimpleNamespace(bucket_hint=side in ("Receivable", "Payable"), age_s=60)
			for side in cache.SIDES
		}
		queued = []
		with (
			patch.object(cache_state, "bench_slots", return_value=3),
			patch.object(cache_state, "free_night_slot", return_value=True),
			patch.object(cache_state, "buckets_enabled", return_value=True),
			patch.object(cache, "heads_of", return_value=heads),
			patch.object(cache, "unit_in_flight", return_value=False),
			patch.object(cache, "night_marker_set", return_value=False),
			patch.object(cache, "in_prewarm_window", return_value=True),
			patch.object(cache.read_log, "company_digest_or", return_value="0" * 16),
			patch.object(
				cache, "enqueue_side", side_effect=lambda company, side, **kw: queued.append(side) or "queued"
			),
		):
			cache._prewarm(settings, cache._now().replace(hour=1, minute=14))
		self.assertEqual(len({"Receivable", "Payable"} & set(queued)), 1, queued)

	def test_the_night_slot_must_be_free_for_a_hinted_side(self):
		self.first_generation()
		self.go()
		settings = cache_state.CacheSettings("shadow", (self.company,), True)
		queued = []
		with (
			patch.object(cache_state, "bench_slots", return_value=3),
			patch.object(cache_state, "free_night_slot", return_value=False),
			patch.object(cache, "unit_in_flight", return_value=False),
			patch.object(cache, "night_marker_set", return_value=False),
			patch.object(cache, "in_prewarm_window", return_value=True),
			patch.object(
				cache, "enqueue_side", side_effect=lambda company, side, **kw: queued.append(side) or "queued"
			),
		):
			cache._prewarm(settings, cache._now().replace(hour=1, minute=14))
		self.assertNotIn(self.side, queued)


class TestUnitInFlight(TestCase):
	"""AC-B11: the one-unit rule matches the real RQ ids of this site, on `long` and in the started registry."""

	def fake(self, queued, started):
		queue = MagicMock()
		queue.get_job_ids.return_value = queued
		registry = MagicMock()
		registry.return_value.get_job_ids.return_value = started
		return (
			patch("frappe.utils.background_jobs.get_queue", return_value=queue),
			patch("rq.registry.StartedJobRegistry", registry),
		)

	def ids(self, site=None):
		from frappe.utils.background_jobs import create_job_id

		own = create_job_id(cache.job_id("d" * 16, "Receivable", 0))
		return own, own.replace(frappe.local.site, site) if site else own

	def test_the_real_id_has_the_site_prefix_the_rule_matches(self):
		from frappe.utils.background_jobs import create_job_id

		own, _ = self.ids()
		self.assertTrue(own.startswith(create_job_id(cache.JOB_ID_PREFIX + ":")), own)

	def test_a_queued_unit_of_this_site_counts(self):
		own, _ = self.ids()
		first, second = self.fake([own], [])
		with first, second:
			self.assertTrue(cache.unit_in_flight())

	def test_a_started_unit_of_this_site_counts(self):
		own, _ = self.ids()
		first, second = self.fake([], [own])
		with first, second:
			self.assertTrue(cache.unit_in_flight())

	def test_a_job_of_another_site_does_not_count(self):
		_, other = self.ids("another.site")
		first, second = self.fake([other], [other, "x||frappe.something"])
		with first, second:
			self.assertFalse(cache.unit_in_flight())

	def test_a_queue_that_cannot_be_read_counts_as_a_unit_in_flight(self):
		with patch("frappe.utils.background_jobs.get_queue", side_effect=ConnectionError):
			self.assertTrue(cache.unit_in_flight())


class TestBucketFailures(BucketRunCase):
	"""AC-B8, AC-B11, AC-B7: the failure classes of bucket mode in the job."""

	def setUp(self):
		super().setUp()
		self.flag = True
		self.first_generation()

	def fail_with(self, error, *, bucket_view=False, night=True):
		def raising(chain):
			if bucket_view:
				cache_refresh.mark_bucket_view(error)
			raise error

		with patch.object(cache_refresh._Chain, "_build", raising):
			return self.night() if night else self.go()

	def test_a_day_build_that_meets_the_threshold_in_its_view_ends_uncounted_and_waits_for_the_night(self):
		self.control(SMALL_COUNTS)
		self.start(patch.object(cache_refresh, "SINGLE_PASS_LINE_LIMIT", 1_000))
		result = self.fail_with(refresh_reader.NightOnly(), night=False)
		self.assertEqual(result.outcome, "failed:night_only_bucketed")
		head = self.head_row()
		self.assertEqual((head["failures"], head["bucket_next"]), (0, 1))
		self.assertEqual(self.generations()[-1]["failure_class"], "night_only_bucketed")
		self.assertTrue(cache.skip_memo_set(self.digest, self.side))

	def test_a_foreign_line_fails_with_bucket_coupling_counts_and_is_the_last_failure(self):
		logger = MagicMock()
		with patch.object(frappe, "logger", return_value=logger):
			result = self.fail_with(refresh_reader.BucketCoupling(2, 17), bucket_view=True)
		self.assertEqual(result.outcome, "failed:bucket_coupling")
		self.assertEqual(self.head_row()["last_failure"], "bucket_coupling")
		detail = "detail=bucket=2 foreign_lines=17"
		trace = cache_status.latest_generations()[(self.company, self.side)]["failure_trace"]
		self.assertEqual(trace.splitlines()[0], detail)
		self.assertTrue(any(detail in str(call) for call in logger.info.call_args_list))

	def test_a_table_that_changed_in_a_bucket_view_is_uncounted(self):
		error = frappe.db.OperationalError(1412, "Table definition has changed")
		result = self.fail_with(error, bucket_view=True)
		self.assertEqual(result.outcome, "failed:refused:table_changed")
		self.assertEqual(self.head_row()["failures"], 0)

	def test_the_same_error_outside_a_bucket_view_is_an_ordinary_error(self):
		error = frappe.db.OperationalError(1412, "Table definition has changed")
		self.assertEqual(cache_refresh.failure_class(error), "error:OperationalError")

	def test_the_source_changed_refusal_still_counts(self):
		result = self.fail_with(CalendarSourceUnavailable("source_changed"), bucket_view=True)
		self.assertEqual(result.outcome, "failed:refused:source_changed")
		self.assertEqual(self.head_row()["failures"], 1)

	def test_a_full_spill_disk_is_uncounted_and_counted_for_the_site_alert(self):
		result = self.fail_with(cache_spill.SpillNoDisk(), bucket_view=True)
		self.assertEqual(result.outcome, "failed:spill_no_disk")
		self.assertEqual(self.head_row()["failures"], 0)
		self.counted.assert_any_call("spill_no_disk")

	def assert_history_too_large_and_reopened(self, error):
		with patch.object(cache_refresh, "_reopen_connection") as reopen:
			result = self.fail_with(error)
		self.assertEqual(result.outcome, "failed:history_too_large")
		self.assertEqual(self.head_row()["failures"], 0)
		reopen.assert_called_once()

	def test_a_memory_error_is_history_too_large_and_reopens_the_connection(self):
		self.assert_history_too_large_and_reopened(MemoryError())

	def test_client_error_2008_is_history_too_large_and_reopens_the_connection(self):
		self.assert_history_too_large_and_reopened(
			frappe.db.OperationalError(2008, "MySQL client ran out of memory")
		)

	def test_a_memory_error_in_the_cause_is_history_too_large_and_reopens_the_connection(self):
		error = ValueError("outer")
		error.__cause__ = MemoryError()
		self.assert_history_too_large_and_reopened(error)

	def test_failure_class_follows_the_cause_and_the_context(self):
		try:
			try:
				raise MemoryError
			except MemoryError as inner:
				raise ValueError("outer") from inner
		except ValueError as outer:
			self.assertEqual(cache_refresh.failure_class(outer), "history_too_large")
		try:
			try:
				raise frappe.db.OperationalError(2008, "x")
			except frappe.db.OperationalError:
				raise KeyError("later")
		except KeyError as later:
			self.assertEqual(cache_refresh.failure_class(later), "history_too_large")

	def test_the_not_buildable_reasons_have_their_own_class(self):
		for reason in ("bucket_collation", "peak_unmeasured"):
			klass = cache_refresh.failure_class(refresh_reader.BucketNotBuildable(reason))
			self.assertEqual(klass, f"not_buildable:{reason}")
		self.assertEqual(
			cache_refresh.failure_class(cache_spill.SpillUnsupported()), "not_buildable:spill_unsupported"
		)

	def test_a_size_refusal_keeps_its_class_and_puts_the_detail_in_the_trace_and_the_log(self):
		logger = MagicMock()
		with patch.object(cache_refresh.frappe, "logger", return_value=logger):
			result = self.fail_with(
				ReaderFallback("too_many_lines", ("component_too_large",)), bucket_view=True
			)
		self.assertEqual(result.outcome, "failed:history_too_large")
		frappe.db.rollback()
		trace = frappe.db.sql(f"select failure_trace from `tab{GENERATION}` order by name desc limit 1")[0][0]
		self.assertTrue(trace.startswith("detail=component_too_large"), trace)
		self.assertTrue(any("detail=component_too_large" in str(call) for call in logger.info.call_args_list))

	def test_a_view_deadline_and_a_statement_cap_keep_distinct_details(self):
		for error, word in (
			(ReaderFallback("deadline"), "deadline"),
			(frappe.db.OperationalError(1969, "test statement"), "statement_time"),
		):
			with self.subTest(word=word):
				self.assertEqual(cache_refresh.failure_detail(error), "")
				cache_refresh.mark_bucket_view(error)
				self.assertEqual(cache_refresh.failure_class(error), "history_too_large")
				self.assertEqual(cache_refresh._trace(error).splitlines()[0], f"detail={word}")

	def test_a_full_disk_stop_inside_the_publish_is_recorded_once_and_uncounted(self):
		build = TestSpillPublish.build_with_spill(self)
		self.script.append(build)
		with patch.object(cache_spill.RowSpill, "stored_rows", side_effect=cache_spill.SpillNoDisk):
			result = self.night()
		self.assertEqual(result.outcome, "failed:spill_no_disk")
		self.assertEqual(self.head_row()["failures"], 0)
		self.assertEqual(self.generations()[-1]["failure_class"], "spill_no_disk")

	def test_the_uncounted_classes_are_in_the_store_list(self):
		for klass in ("night_only_bucketed", "spill_no_disk", "refused:table_changed"):
			self.assertIn(klass, cache_store.UNCOUNTED_FAILURES)
		self.assertNotIn("refused:source_changed", cache_store.UNCOUNTED_FAILURES)


class TestSpillPublish(BucketRunCase):
	"""AC-B6, AC-B11: a bucket build publishes from its spill; the lease and the disk are checked first."""

	def build_with_spill(self):
		spill = cache_spill.RowSpill(self.side, 0)
		spill.add_rows([_row(voucher_no="SI-1"), _row(voucher_no="SI-2", remaining=Decimal("3.00"))])
		stats = cache_store.BuildStats(build_mode="buckets", bucket_count=2, spill_bytes=spill.bytes)
		return cache_refresh.Build(
			[], canned().payload, stats, frozenset({"Sales Invoice", "Customer"}), spill=spill
		)

	def test_a_bucket_build_is_written_from_its_spill_and_the_spill_is_closed(self):
		self.first_generation()
		build = self.build_with_spill()
		self.script.append(build)
		self.assertEqual(self.night().outcome, "swapped")
		self.assertTrue(build.spill.file.handle.closed)
		last = self.generations()[-1]
		self.assertEqual((last["state"], last["build_mode"], last["bucket_count"]), ("current", "buckets", 2))
		frappe.db.rollback()
		current = frappe.db.sql(f"select current_generation from `tab{HEAD}`")[0][0]
		rows = frappe.db.sql(f"select count(*) from `tab{cache_store.ROW}` where generation=%s", (current,))
		self.assertEqual(rows[0][0], 2)

	def test_a_claim_that_has_aged_past_its_life_minus_the_write_deadline_is_lease_lost(self):
		self.first_generation()
		build = self.build_with_spill()
		self.script.append(build)
		self.step = cache_state.claim_ttl_s(night=True)
		result = self.night()
		self.assertEqual(result.outcome, "failed:lease_lost")
		self.assertTrue(build.spill.file.handle.closed)
		self.assertEqual(self.head_row()["failures"], 0)
		self.assertEqual(self.generations()[-1]["state"], "failed")

	def test_a_disk_below_the_floor_before_the_write_is_spill_no_disk_and_writes_nothing(self):
		self.first_generation()
		build = self.build_with_spill()
		self.script.append(build)
		build.spill.file.floor = 10**18
		result = self.night()
		self.assertEqual(result.outcome, "failed:spill_no_disk")
		self.counted.assert_any_call("spill_no_disk")
		frappe.db.rollback()
		self.assertEqual(
			frappe.db.sql(f"select count(*) from `tab{cache_store.ROW}`")[0][0], 1
		)  # the first generation only

	def test_the_oracle_record_of_an_unchanged_build_is_not_written_on_a_generation_of_the_other_mode(self):
		self.first_generation()
		first = self.build_with_spill()
		self.script.append(first)
		self.assertEqual(self.night().outcome, "swapped")
		again = self.build_with_spill()
		again.oracle = {"outcome": "compared"}
		self.script.append(again)
		single = canned(_row(voucher_no="SI-1"), _row(voucher_no="SI-2", remaining=Decimal("3.00")))
		single.oracle = {"outcome": "compared"}
		self.script.clear()
		self.script.append(single)
		with patch.object(cache_shadow, "persist") as persist:
			outcome = self.night().outcome
		self.assertEqual(outcome, "unchanged")
		persist.assert_not_called()

	def test_an_unchanged_build_of_the_other_mode_keeps_the_diff_alert(self):
		self.first_generation()
		self.script.append(self.build_with_spill())
		self.assertEqual(self.night().outcome, "swapped")
		current = cache.heads_of(self.company)[self.side].current_generation

		single = canned(_row(voucher_no="SI-1"), _row(voucher_no="SI-2", remaining=Decimal("3.00")))
		single.oracle = {"outcome": "diff", "counts": {"different": 1}}
		self.script.append(single)
		with patch.object(cache, "in_prewarm_window", return_value=True):
			self.assertEqual(self.go(night=True, opened=False).outcome, "unchanged")

		diffs = cache_alerts.recent_diffs()
		self.assertTrue(any(diff["generation"] == current and not diff["operator"] for diff in diffs))
		alerts = cache_alerts.evaluate(
			{},
			{},
			full_cadence=False,
			diffs=diffs,
			lane_live=None,
			lane_configured=False,
			tdr_stuck=0,
			pin_drift=0,
			skips={},
		)
		self.assertIn(("diff", self.digest, (self.side,)), [(a.klass, a.digest, a.sides) for a in alerts])

	def test_the_oracle_record_of_an_unchanged_build_of_the_same_mode_is_written(self):
		self.first_generation()
		build = canned()
		build.oracle = {"outcome": "compared"}
		self.script.append(build)
		with patch.object(cache_shadow, "persist", return_value=True) as persist:
			self.assertEqual(self.night().outcome, "unchanged")
		persist.assert_called_once()

	def test_a_single_pass_build_still_goes_through_publish(self):
		self.first_generation()
		with patch.object(cache_store, "publish_spilled") as spilled:
			self.script.append(canned(remaining=Decimal("1.00")))
			self.night()
		spilled.assert_not_called()


class TestBuildGeneration(TestCase):
	"""AC-B11: the view of a bucket build runs to its exit; the oracle of a bucket build reads the spill."""

	@contextmanager
	def view(self, build, clock):
		@contextmanager
		def consistent():
			yield set()

		def read(*args):
			clock.now += 10
			return build

		with (
			patch.object(cache_refresh, "_clock", clock),
			patch.object(snapshot, "consistent_read", consistent),
			patch.object(cache_refresh, "_read_side", side_effect=read),
		):
			yield

	def built(self, **kwargs):
		return cache_refresh.build_generation(
			"Acme", "Receivable", date(2026, 11, 24), night=True, slot=None, token="t", **kwargs
		)

	def test_a_missing_proc_status_does_not_stop_a_build(self):
		build = canned()
		with (
			self.view(build, Clock()),
			patch.object(refresh_reader, "peak_gap", side_effect=FileNotFoundError) as gap,
		):
			result = self.built(force_buckets=2)
		gap.assert_called_once()
		self.assertIs(result, build)

	def test_in_bucket_mode_read_view_ms_covers_the_oracle_and_in_single_pass_it_does_not(self):
		spill = cache_spill.RowSpill("Receivable", 0)
		self.addCleanup(spill.close)
		clock = Clock()

		def oracle_seconds(*args):
			clock.now += 7
			return {"outcome": "compared"}

		bucket = cache_refresh.Build(
			[], canned().payload, cache_store.BuildStats(build_mode="buckets"), frozenset(), spill=spill
		)
		for build, expected in ((bucket, 17_000), (canned(), 10_000)):
			clock.now = 0
			with (
				self.view(build, clock),
				patch.object(cache_refresh.cache_shadow, "night_oracle_spilled", oracle_seconds, create=True),
			):
				result = self.built(oracle=oracle_seconds)
			with self.subTest(spill=build.spill is not None):
				self.assertEqual(result.stats.read_view_ms, expected)

	def test_a_failed_bucket_view_closes_the_spill(self):
		spill = cache_spill.RowSpill("Receivable", 0)
		built = cache_refresh.Build([], canned().payload, cache_store.BuildStats(), frozenset(), spill=spill)

		def boom(*args, **kwargs):
			raise RuntimeError

		with (
			self.view(built, Clock()),
			patch.object(cache_refresh.cache_shadow, "night_oracle_spilled", boom, create=True),
			self.assertRaises(RuntimeError),
		):
			self.built(oracle=boom)
		self.assertTrue(spill.file.handle.closed)


class TestWiring(TestCase):
	"""AC-B15."""

	def test_the_two_new_modules_are_cache_modules_and_not_figure_modules(self):
		for name in ("refresh_reader", "cache_spill"):
			self.assertIn(name, routing.CACHE_MODULES)
			self.assertNotIn(name, routing.FIGURE_MODULES)
			self.assertNotIn(name, routing.OTHER_MODULES)

	def test_a_change_of_either_module_changes_cache_build_and_leaves_reader_build_the_same(self):
		import tempfile
		from pathlib import Path

		source = Path(routing.__file__).parent
		with tempfile.TemporaryDirectory() as folder:
			for name in (*routing.FIGURE_MODULES, *routing.CACHE_MODULES):
				(Path(folder) / f"{name}.py").write_bytes((source / f"{name}.py").read_bytes())
			args = ("16.0", "16.0")

			def builds():
				return (
					routing.build_identity(Path(folder), routing.CACHE_MODULES, *args),
					routing.build_identity(Path(folder), routing.FIGURE_MODULES, *args),
				)

			base_cache, base_reader = builds()
			for name in ("refresh_reader", "cache_spill"):
				path = Path(folder) / f"{name}.py"
				original = path.read_text()
				path.write_text(original + "\n# changed\n")
				changed_cache, changed_reader = builds()
				path.write_text(original)
				with self.subTest(name):
					self.assertNotEqual(changed_cache, base_cache)
					self.assertEqual(changed_reader, base_reader)

	def test_the_flag_is_off_when_the_site_config_has_none_or_zero(self):
		with patch.object(frappe, "conf", frappe._dict()):
			self.assertFalse(cache_state.buckets_enabled(), "an absent key is 0")
		for value in (None, 0, "0", ""):
			with patch.object(frappe, "conf", frappe._dict(pcal_cache_buckets=value)):
				self.assertFalse(cache_state.buckets_enabled(), value)
		with patch.object(frappe, "conf", frappe._dict(pcal_cache_buckets=1)):
			self.assertTrue(cache_state.buckets_enabled())

	def test_the_bucket_threshold_pins_the_original_single_pass_limit(self):
		self.assertEqual(cache_refresh.SINGLE_PASS_LINE_LIMIT, 349_525)

	def test_the_generation_and_the_head_have_the_new_fields(self):
		generation = frappe.get_meta(GENERATION)
		for name in ("build_mode", "bucket_count", "bucket_merges", "max_bucket_mb", "spill_bytes"):
			self.assertTrue(generation.has_field(name), name)
		self.assertEqual(generation.get_field("build_mode").options.split("\n"), ["", "single", "buckets"])
		head = frappe.get_meta(HEAD)
		self.assertEqual(head.get_field("bucket_next").fieldtype, "Check")
		self.assertEqual(head.get_field("bucket_next_build").fieldtype, "Data")
		columns = {row[0] for row in frappe.db.sql(f"show columns from `tab{GENERATION}`")}
		self.assertLessEqual(
			{"build_mode", "bucket_count", "bucket_merges", "max_bucket_mb", "spill_bytes"}, columns
		)


class TestPrivacy(TestCase):
	"""AC-B14: bucket numbers are integers, and a missing class-map key names nothing."""

	def assert_names_nothing(self, error, *needles):
		self.assertIsNone(error.__cause__)
		# A missing context does not prove that the exception used `from None`.
		self.assertTrue(error.__context__ is None or error.__suppress_context__)
		text = repr(error) + str(error.args) + repr(error.detail)
		for needle in needles:
			self.assertNotIn(needle, text)

	def test_a_missing_party_raises_a_fixed_fallback_also_in_developer_mode(self):
		"""The party map's miss, the Phase G sink's and the bucket read filter's all go through `class_of`."""
		from jarvis.tests.payment_calendar_prepass_fakes import prepass_of

		_, pre, _ = prepass_of([["Acme B"]])
		plan = refresh_reader._bucket_plan(pre, refresh_reader.plan_balanced(pre, 1))
		for developer_mode in (0, 1):
			with patch.object(frappe, "conf", frappe._dict(developer_mode=developer_mode)):
				for call in (pre.class_of, plan.bucket_of_party):
					with self.assertRaises(ReaderFallback) as raised:
						call("Acme Ltd")
					error = raised.exception
					self.assertEqual((error.reason, error.detail), ("reader_error", ("class_map",)))
					self.assert_names_nothing(error, "Acme")

	def test_the_other_new_refusals_name_nothing_either(self):
		from jarvis.tests.test_payment_calendar_cache_buckets_r2 import run_p1

		bad = [
			("Acme Ltd", b"2", "Sales Invoice", "Sales Invoice", "1.00", 1),
			("Acme A", b"1", "Sales Invoice", "Sales Invoice", "1.00", 1),
		]
		control = refresh_reader.LedgerControl(Decimal("2.00"), {("Sales Invoice", "Sales Invoice"): 2})
		for developer_mode in (0, 1):
			with patch.object(frappe, "conf", frappe._dict(developer_mode=developer_mode)):
				with self.assertRaises(ReaderFallback) as order:
					run_p1(lambda: iter(bad), control)
				self.assertEqual(order.exception.detail, ("p1_order",))
				self.assert_names_nothing(order.exception, "Acme")
				with (
					patch.object(refresh_reader, "DRIVER_MAX_BYTES", 1),
					self.assertRaises(ReaderFallback) as budget,
				):
					run_p1(lambda: iter(bad[::-1]), control)
				self.assertEqual(budget.exception.detail[0], "driver_bytes")
				self.assert_names_nothing(budget.exception, "Acme")

				def stream(db, query, values, sink, expected):
					sink(("Acme Ltd", 5))
					return 1

				with (
					patch.object(refresh_reader, "stream", stream),
					self.assertRaises(ReaderFallback) as count,
				):
					refresh_reader._stream_windowed(None, "SELECT 1", None, lambda row: None, lambda: None)
				self.assertEqual(count.exception.detail, ("stream_count",))
				self.assert_names_nothing(count.exception, "Acme")

	def test_the_build_stats_are_integers_only(self):
		stats = cache_store.BuildStats(build_mode="buckets", bucket_count=3, spill_bytes=10)
		for name in ("bucket_count", "bucket_merges", "max_bucket_mb", "spill_bytes"):
			self.assertIsInstance(getattr(stats, name), int)


CHILD = """
import resource, sys
import frappe
site, sites_path, driver, kind = sys.argv[1:5]
frappe.init(site=site, sites_path=sites_path)
frappe.local.conf["use_mysqlclient"] = 1 if driver == "mysqlclient" else 0
frappe.connect()
from jarvis.payment_calendar import cache_refresh, refresh_reader, snapshot
with open("/proc/self/statm") as statm:
	size = int(statm.read().split()[0]) * 4096
soft, hard = resource.getrlimit(resource.RLIMIT_AS)
error = None
resource.setrlimit(resource.RLIMIT_AS, (size + 120 * 1024 * 1024, hard))
try:
	with snapshot.consistent_read():
		if kind == "fetch":
			held = frappe.db.sql("SELECT seq, REPEAT('x', 300) FROM seq_1_to_500000")
		else:
			held = []
			refresh_reader.stream(
				frappe.db, "SELECT seq, REPEAT('x', 300) FROM seq_1_to_500000", None, held.append, 500000
			)
except BaseException as exc:
	error = exc
	held = None
finally:
	resource.setrlimit(resource.RLIMIT_AS, (soft, hard))
print("VERDICT", "no error" if error is None else cache_refresh.failure_class(error, bucket_view=True))
"""


class TestRealOutOfMemory(TestCase):
	"""AC-B7: a real out-of-memory error under a low RLIMIT_AS, inside a consistent_read view, is `history_too_large`.

	Each case runs in its own process with its own connection, for a buffered fetch and for a stream, on both
	drivers (mysqlclient is frappe's default; pymysql is `use_mysqlclient = 0`). The parent's limit is untouched.
	"""

	def verdict(self, driver, kind):
		done = subprocess.run(
			[
				sys.executable,
				"-W",
				"ignore",
				"-c",
				CHILD,
				frappe.local.site,
				frappe.local.sites_path,
				driver,
				kind,
			],
			cwd=frappe.local.sites_path,
			env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
			capture_output=True,
			text=True,
			timeout=120,
			check=False,
		)
		lines = [line for line in done.stdout.splitlines() if line.startswith("VERDICT ")]
		return lines[-1][len("VERDICT ") :] if lines else f"no verdict: {done.stderr[-300:]}"

	def test_a_buffered_fetch_ends_as_history_too_large_on_mysqlclient(self):
		self.assertEqual(self.verdict("mysqlclient", "fetch"), "history_too_large")

	def test_a_stream_ends_as_history_too_large_on_mysqlclient(self):
		self.assertEqual(self.verdict("mysqlclient", "stream"), "history_too_large")

	def test_a_buffered_fetch_ends_as_history_too_large_on_pymysql(self):
		self.assertEqual(self.verdict("pymysql", "fetch"), "history_too_large")

	def test_a_stream_ends_as_history_too_large_on_pymysql(self):
		self.assertEqual(self.verdict("pymysql", "stream"), "history_too_large")
