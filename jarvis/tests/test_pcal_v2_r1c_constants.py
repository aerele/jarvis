# PLAN-QUESTION: D0 limits the sum of count-pass rows. With one charge method for both passes,
# the first charge after count_limit records count rows. A child reserves room for both passes.

from datetime import timedelta
from unittest import TestCase
from unittest.mock import Mock, patch

from jarvis.payment_calendar.duck import constants
from jarvis.payment_calendar.duck.meter import RowMeter
from jarvis.payment_calendar.open_index import constants as index_constants
from jarvis.payment_calendar.open_index import metrics
from jarvis.payment_calendar.v2 import book_sources
from jarvis.payment_calendar.v2 import constants as book_constants


class TestR1cConstants(TestCase):
	def test_values_match_design(self):
		expected = {
			"DUCK_FORMAT_BASE": "pcal-duck-2",
			"DIR_NAME": "jarvis_pcal",
			"TMP_DIR": "tmp",
			"DISABLE_KEY": "pcal_duckdb_disabled",
			"NAME_RE": r"^[0-9a-f]{32}\.duckdb$",
			"TMP_RE": r"^[0-9]{1,10}-[0-9a-f]{16}$",
			"SIDECARS": (".wal", ".tmp"),
			"MIN_FRAPPE": {"15": (15, 115, 0), "16": (16, 27, 0)},
			"GATE_CACHE_S": 60,
			"UNREADABLE_CACHE_S": 60,
			"HOST_SPLIT_TTL_S": 86_400,
			"ENQUEUE_MEMO_S": 600,
			"MIN_FREE_BYTES": 5 * 2**30,
			"WEB_MAX_TEMP": "256MiB",
			"JOB_MAX_TEMP": "1GiB",
			"SPILL_RESERVE_BYTES": 4 * 2**28 + 2 * 2**30,
			"WEB": {"memory_limit": "256MB", "threads": 2},
			"JOB": {"memory_limit": "384MB", "threads": 2},
			"REPLACE_MAX": 5_000,
			"C_SCAN_ROWS_MAX": 20_000,
			"CORRECTION_ROWS_MAX": 20_000,
			"BATCH_VOUCHERS": 5_000,
			"TURN_CHANGED_MAX": 50_000,
			"READERS_PER_HOST": 4,
			"READER_LEASE_TTL_S": 30,
			"WEB_HOLD_S": 3,
			"MIN_DUCK_BUDGET": 1_000,
			"UNCOUNTED_READS_MAX": 50,
			"BUILD_SLICE_S": 240,
			"TURN_SLICE_S": 120,
			"HEARTBEAT_EVERY_S": 60,
			"BUILD_STALE": timedelta(minutes=20),
			"BUILD_PENDING_TTL_S": 6 * 3600,
			"BUILD_DISPATCH_GRACE_S": 30,
			"PARITY_TRIES_MAX": 3,
			"WRITER_RETRY_FOR_S": 1800,
			"SITE_BUILDS": 1,
			"BUILD_FAIL_BACKOFF": timedelta(hours=24),
			"BUILD_RECOVERIES_MAX": 2,
			"AUTO_REBUILDS_PER_DAY": 3,
			"TURN_OWNER_TTL_S": 240,
			"ACTIVE_FOR": timedelta(days=7),
			"JANITOR_MIN_AGE": timedelta(hours=1),
			"PARITY_DUE_AFTER": timedelta(days=6),
			"PARITY_CATCHUP_AFTER": timedelta(days=8),
			"PARITY_RANDOM_DUE_MONTHS": 2,
			"PARITY_ROTATING_MONTHS": 12,
			"FLIP_STALL_TURNS": 2,
			"FLIP_MISS_TTL_S": 1200,
			"FLIP_BACKOFF_S": (1, 2, 4),
			"REPOST_WINDOW": timedelta(hours=2),
			"COMPACT_FACTOR": 2,
			"NETWORK_FS_PREFIXES": ("nfs", "cifs", "smb", "fuse", "9p", "virtiofs", "ceph", "glusterfs"),
			"REPOST_JOB_PREFIX": "repost_accounting_ledger::",
			"AUTO_REASONS": (
				"initial",
				"restore",
				"identity",
				"parity",
				"compact",
				"turn_size",
				"inactive_unreadable",
				"identity_changed",
			),
			"MANUAL_REASON": "manual",
		}
		for name, value in expected.items():
			with self.subTest(name=name):
				self.assertEqual(getattr(constants, name), value)

	def test_build_stale_covers_queue_wait(self):
		queue_wait = max(index_constants.STALE_AFTER.values())
		two_slices = timedelta(seconds=2 * constants.BUILD_SLICE_S)
		self.assertGreaterEqual(constants.BUILD_STALE, queue_wait + two_slices)

	def test_min_duck_budget_covers_uncounted_reads(self):
		self.assertGreaterEqual(constants.MIN_DUCK_BUDGET, constants.UNCOUNTED_READS_MAX)

	def test_summed_worst_case_within_sync_rows_max(self):
		sync_budget = book_constants.SYNC_ROWS_MAX
		change_rows = 2 * constants.C_SCAN_ROWS_MAX
		correction_rows = 2 * constants.CORRECTION_ROWS_MAX
		duck_spend = change_rows + 4 * correction_rows
		self.assertLessEqual(duck_spend, sync_budget)

		pairs = [(side, basis) for side in index_constants.SIDES for basis in index_constants.DATE_BASES]
		ym = "2026-12"
		for unused_duck_rows in (0, 2):
			with self.subTest(unused_duck_rows=unused_duck_rows):
				last_spend = correction_rows - unused_duck_rows
				live_budget = sync_budget - duck_spend + unused_duck_rows
				duck_answers = [
					{
						ym: book_sources.BookAnswer(
							"duck", {}, "ready", rows_spent=change_rows + correction_rows
						)
					},
					{ym: book_sources.BookAnswer("duck", {}, "ready", rows_spent=correction_rows)},
					{ym: book_sources.BookAnswer("duck", {}, "ready", rows_spent=correction_rows)},
					{ym: book_sources.DuckMiss("replace_cap", rows_spent=last_spend)},
				]
				live = Mock(return_value=book_sources.BookAnswer("live", {}, "ready", rows_spent=live_budget))
				with (
					patch.object(book_sources, "_duck", side_effect=duck_answers),
					patch.object(book_sources, "MONTH_CHAIN", (live,)),
				):
					answers = book_sources.read_months("", pairs, [ym], None, sync_budget)
				live.assert_called_once_with("", *pairs[-1], ym, None, live_budget)
				self.assertEqual(
					sum(book_sources.rows_spent(months.values()) for months in answers.values()), sync_budget
				)

	def test_duck_alert_kinds_registered(self):
		expected = {
			"duck_unusable",
			"duck_flip_stalled",
			"duck_low_disk",
			"duck_parity",
			"duck_restore_rebuild",
			"duck_replace_cap",
			"duck_stale",
			"duck_build_failed",
			"duck_host_split",
			"duck_rebuild_cap",
			"duck_lease_full",
			"duck_lock_error",
			"duck_read_error",
			"duck_parity_retry_expired",
			"duck_publish_retry_expired",
		}
		self.assertSetEqual({kind for kind in metrics.ALERT_KINDS if kind.startswith("duck_")}, expected)

	def test_miss_codes_subset_of_r1b(self):
		# Distinct codes from the reason table in §1.1.
		planned_codes = {
			"disabled",
			"not_built",
			"replace_cap",
			"site_not_ok",
			"stale",
			"unreadable",
			"lease_full",
			"lock_error",
			"hold_timeout",
		}
		self.assertSetEqual(planned_codes - set(book_constants.DUCK_MISS_CODES), set())

	def test_auto_reasons_hold_initial_manual_outside(self):
		self.assertIn("initial", constants.AUTO_REASONS)
		self.assertNotIn(constants.MANUAL_REASON, constants.AUTO_REASONS)


class TestRowMeter(TestCase):
	def test_meter_try_charge_overrun_false_never_raises(self):
		meter = RowMeter(5)
		self.assertTrue(meter.try_charge(5))
		self.assertEqual(meter.left, 0)
		self.assertFalse(meter.try_charge(2))
		self.assertEqual(meter.spent, 7)
		self.assertEqual(meter.count_limit(10), 0)

		job = RowMeter(None)
		self.assertTrue(job.try_charge(100_000))
		self.assertEqual(job.spent, 100_000)
		self.assertEqual(job.count_limit(10), 10)

	def test_meter_count_limit_half_of_left_and_full_count(self):
		meter = RowMeter(11)
		self.assertEqual(meter.count_limit(20), 5)
		self.assertTrue(meter.try_charge(5))
		# A count equal to its limit is full. Only its own rows are charged.
		self.assertEqual(meter.spent, 5)
		self.assertEqual(meter.left, 6)

		meter = RowMeter(30)
		self.assertTrue(meter.try_charge(1))
		self.assertEqual(meter.count_limit(8), 8)
		self.assertTrue(meter.try_charge(6))
		self.assertTrue(meter.try_charge(4))
		self.assertEqual(meter.spent, 11)
		self.assertEqual(meter.count_limit(8), 2)

	def test_meter_sub_charges_parent(self):
		parent = RowMeter(13)
		child = parent.sub(3)
		self.assertEqual(child.count_limit(3), 3)
		self.assertTrue(parent.try_charge(8))
		self.assertEqual(child.count_limit(3), 2)
		self.assertTrue(child.try_charge(1))
		self.assertTrue(child.try_charge(1))
		self.assertEqual(child.spent, 2)
		self.assertEqual(parent.spent, 10)
		self.assertEqual(parent.left, 3)

		sibling = parent.sub(10)
		self.assertFalse(sibling.try_charge(4))
		self.assertEqual(sibling.spent, 4)
		self.assertEqual(parent.spent, 14)

		job = RowMeter(None)
		child = job.sub(3)
		self.assertFalse(child.try_charge(7))
		self.assertEqual(job.spent, 7)
