"""Payment Calendar S4 B5g: bucket builds end to end, through `rebuild` -> the job -> `build_generation` -> publish.

The ledger fixtures are COMMITTED (the real view starts with a rollback and the job commits), so these tests
commit and then delete everything they made. They run one real job with the real reader, the real
`consistent_read` view, the real store and the real spill; only the switch, the slots and the scheduler check are
patched. Equality is the identity checksum of the stored generation against the one-pass build of the same data.

Run ONLY on the test site, alone (the tests clear the three cache tables), never with the e2e or doctypes module:
    bench --site test_jarvis run-tests --module jarvis.tests.test_payment_calendar_cache_buckets
"""

import json
from datetime import datetime
from unittest import TestCase
from unittest.mock import MagicMock, patch

import frappe

from jarvis.payment_calendar import (
	cache,
	cache_refresh,
	cache_state,
	cache_store,
	read_log,
	refresh_reader,
	routing,
)
from jarvis.tests.payment_calendar_bucket_fixtures import BucketCase
from jarvis.tests.payment_calendar_fixtures import require_calendar_test_site
from jarvis.tests.test_payment_calendar_cache_store import GENERATION, HEAD, ROW

SIDE = "Receivable"
CAPACITY = 14


class TestEndToEnd(TestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		require_calendar_test_site()
		for doctype in (HEAD, GENERATION, ROW):
			frappe.reload_doc("jarvis", "doctype", frappe.scrub(doctype))

	def setUp(self):
		frappe.set_user("Administrator")
		self.case = BucketCase(SIDE)
		self.created = self.case.fx.created
		self.addCleanup(self.remove_everything)
		self.case.basic()
		self.case.generics()
		self.case.future_payer()
		self.case.sync()
		self.case.close()  # the contract checks of the real view stay real here
		frappe.db.commit()
		self.company = self.case.fx.company
		patcher = patch.dict(frappe.conf, {"encryption_key": frappe.conf.get("encryption_key") or "k" * 44})
		patcher.start()
		self.addCleanup(patcher.stop)
		self.digest = read_log.company_digest(self.company)
		self.flag = False
		self.settings = cache_state.CacheSettings("shadow", (self.company,), False)
		for patcher in (
			patch.object(cache_state, "cache_settings", side_effect=lambda **_: self.settings),
			patch.object(cache_state, "buckets_enabled", side_effect=lambda: self.flag),
			patch.object(cache_state, "take_slot", side_effect=lambda token, night: "slot"),
			patch.object(cache_state, "release_slot"),
			patch.object(cache_state, "renew_slot", return_value=True),
			patch.object(cache_refresh, "_scheduler_inactive", return_value=False),
			patch.object(cache_refresh, "_tdr_running", return_value=False),
			patch.object(refresh_reader, "peak_gap", return_value=0),
		):
			patcher.start()
			self.addCleanup(patcher.stop)
		self.purge_cache()
		self.addCleanup(self.purge_cache)

	def purge_cache(self):
		frappe.db.rollback()
		for doctype in (ROW, GENERATION, HEAD):
			frappe.db.sql(f"delete from `tab{doctype}`")
		frappe.db.commit()
		frappe.cache.execute_command(
			"DEL", frappe.cache.make_key(f"jarvis:pcal:cache:night:{self.digest}:{SIDE}:{routing.today()}")
		)
		frappe.cache.execute_command("DEL", cache._skip_key(self.digest, SIDE))

	def remove_everything(self):
		frappe.db.rollback()
		for doctype, name in reversed(self.created):
			frappe.db.delete(doctype, {"name": name})
		frappe.db.commit()
		frappe.clear_cache()

	# --------------------------------------------------------------------------------------- helpers

	def reference_checksum(self, generation) -> str:
		"""The identity checksum of the one-pass build of the same data, under the stored generation's identity."""
		build = cache_refresh.build_generation(
			self.company, SIDE, generation["anchor"], night=True, slot=None, token="reference"
		)
		digest = cache_store.RowDigest()
		for encoded in cache_store.encode_rows(SIDE, build.rows):
			digest.add(encoded)
		return cache_store.identity_checksum(
			digest,
			payload=build.payload,
			anchor=generation["anchor"],
			cache_build=generation["cache_build"],
			company_creation=generation["company_creation"],
			side=SIDE,
		)

	def latest_generation(self) -> dict:
		frappe.db.rollback()
		return frappe.db.sql(
			f"select * from `tab{GENERATION}` where side=%s and company=%s order by name desc limit 1",
			(SIDE, self.company),
			as_dict=True,
		)[0]

	def head(self) -> dict:
		frappe.db.rollback()
		return frappe.db.sql(f"select * from `tab{HEAD}` where company=%s", (self.company,), as_dict=True)[0]

	def assert_bucketed_like_one_pass(self, outcome, *, buckets_at_least=2):
		self.assertEqual(outcome["outcome"], "swapped", outcome)
		generation = self.latest_generation()
		self.assertEqual(generation["build_mode"], "buckets")
		self.assertGreaterEqual(generation["bucket_count"], buckets_at_least)
		self.assertGreater(generation["spill_bytes"], 0)
		self.assertEqual(generation["state"], "current")
		self.assertEqual(generation["checksum"], self.reference_checksum(generation))
		return generation

	# ------------------------------------------------------------------------------------ the runs

	def test_a_forced_build_at_flag_zero_gives_the_one_pass_checksum_in_three_buckets(self):
		self.assertFalse(cache_state.buckets_enabled())
		outcome = cache_refresh.rebuild(self.company, SIDE, use_night_slot=True, force_buckets=3)
		generation = self.assert_bucketed_like_one_pass(outcome, buckets_at_least=3)
		self.assertEqual(generation["bucket_count"], 3)
		head = self.head()
		self.assertFalse(head["bucket_next"])  # an operator build never sets the hint

	def test_without_bucket_mode_the_generic_cap_ends_the_build_as_history_too_large(self):
		with patch.object(cache_refresh, "REFRESH_GENERIC_LINE_CAP", 2):
			outcome = cache_refresh.rebuild(self.company, SIDE, use_night_slot=True)
		self.assertEqual(outcome["outcome"], "failed:history_too_large")

	def test_bucket_mode_lifts_the_generic_cap_of_the_single_pass_and_applies_it_per_bucket(self):
		# four generic lines in all, a cap of three: the single pass refuses, a bucket of one class (two lines) fits
		with patch.object(cache_refresh, "REFRESH_GENERIC_LINE_CAP", 3):
			forced = cache_refresh.rebuild(self.company, SIDE, use_night_slot=True, force_buckets=50)
		self.assertEqual(forced["outcome"], "swapped", forced)
		self.assertEqual(self.latest_generation()["build_mode"], "buckets")
		self.purge_cache()
		with patch.object(cache_refresh, "REFRESH_GENERIC_LINE_CAP", 1):
			too_big = cache_refresh.rebuild(self.company, SIDE, use_night_slot=True, force_buckets=50)
		self.assertEqual(too_big["outcome"], "failed:history_too_large", "a bucket above the cap still ends")

	def test_a_scheduled_night_unit_at_flag_one_builds_buckets_through_the_mode_rule(self):
		self.flag = True
		with (
			patch.object(cache_refresh, "SINGLE_PASS_LINE_LIMIT", 0),
			patch.object(refresh_reader, "bucket_lines", return_value=CAPACITY),
		):
			outcome = cache_refresh.rebuild(self.company, SIDE, use_night_slot=True)
		generation = self.assert_bucketed_like_one_pass(outcome)
		head = self.head()
		self.assertEqual((head["bucket_next"], head["bucket_next_build"]), (1, routing.cache_build()))
		self.assertEqual(generation["bucket_merges"] >= 0, True)

	def test_a_day_build_at_flag_one_waits_for_the_night_before_it_claims_anything(self):
		self.flag = True
		with patch.object(cache_refresh, "SINGLE_PASS_LINE_LIMIT", 0):
			first = cache_refresh.run(self.digest, SIDE, opened=False)
		self.assertEqual(first.outcome, "skipped:night_only_bucketed")
		frappe.db.rollback()
		self.assertEqual(frappe.db.sql(f"select count(*) from `tab{GENERATION}`")[0][0], 0)

	def test_a_bucket_generation_is_above_the_measured_size_and_the_flag_off_build_is_single(self):
		outcome = cache_refresh.rebuild(self.company, SIDE, use_night_slot=True, force_buckets=2)
		generation = self.assert_bucketed_like_one_pass(outcome)
		self.assertFalse(
			cache_state.within_measured_size(SIDE, 1, 1, generation["build_mode"]),
			"a bucket generation earns no night evidence",
		)
		self.purge_cache()
		single = cache_refresh.rebuild(self.company, SIDE, use_night_slot=True)
		self.assertEqual(single["outcome"], "swapped")
		again = self.latest_generation()
		self.assertIn(again["build_mode"], (None, "single"))
		self.assertEqual(again["checksum"], generation["checksum"])

	def test_the_second_equal_bucket_build_writes_no_row(self):
		first = cache_refresh.rebuild(self.company, SIDE, use_night_slot=True, force_buckets=3)
		self.assertEqual(first["outcome"], "swapped")
		with patch.object(cache_store, "_insert_rows") as insert:
			second = cache_refresh.rebuild(self.company, SIDE, use_night_slot=True, force_buckets=3)
		self.assertEqual(second["outcome"], "unchanged")
		insert.assert_not_called()
		latest = self.latest_generation()
		self.assertEqual(
			(latest["outcome"], latest["build_mode"], latest["bucket_count"]), ("unchanged", "buckets", 3)
		)
		frappe.db.rollback()
		owned = frappe.db.sql(f"select count(*) from `tab{ROW}` where generation=%s", (latest["name"],))[0][0]
		self.assertEqual(owned, 0)

	def test_no_name_reaches_a_log_a_generation_field_or_the_head(self):
		lines = []
		logger = MagicMock()
		logger.info.side_effect = lambda *args, **kw: lines.append(args)
		logger.warning.side_effect = lambda *args, **kw: lines.append(args)
		with patch.object(frappe, "logger", return_value=logger):
			cache_refresh.rebuild(self.company, SIDE, use_night_slot=True, force_buckets=3)
		self.assertTrue(any("buckets" in str(line) for line in lines), lines)
		secrets = (self.case.fx.prefix, self.company)
		self.assertFalse([line for line in lines if any(word in str(line) for word in secrets)], lines)
		generation = self.latest_generation()
		for column, value in generation.items():
			if column in ("company", "payload", "checksum", "name"):
				continue
			self.assertNotIn(self.case.fx.prefix, json.dumps(value, default=str), column)
		head = self.head()
		for column, value in head.items():
			if column in ("company", "name"):
				continue
			self.assertNotIn(self.case.fx.prefix, json.dumps(value, default=str), column)
		self.assertIsInstance(generation["bucket_count"], int)

	def test_a_build_on_a_host_without_unnamed_files_is_not_buildable_and_the_single_pass_is_unharmed(self):
		from jarvis.payment_calendar import cache_spill

		with patch.object(cache_spill, "probe", side_effect=cache_spill.SpillUnsupported):
			result = cache_refresh.rebuild(self.company, SIDE, use_night_slot=True, force_buckets=2)
			single = cache_refresh.rebuild(self.company, SIDE, use_night_slot=True)
		self.assertEqual(result["outcome"], "skipped:not_buildable:spill_unsupported")
		self.assertEqual(single["outcome"], "swapped")

	def test_a_bucket_build_reports_its_stats_on_the_generation(self):
		outcome = cache_refresh.rebuild(self.company, SIDE, use_night_slot=True, force_buckets=3)
		self.assertEqual(outcome["outcome"], "swapped", outcome)
		generation = self.latest_generation()
		self.assertEqual((generation["build_mode"], generation["bucket_count"]), ("buckets", 3))
		self.assertGreater(generation["spill_bytes"], 0)
		for column in ("read_view_ms", "max_bucket_mb"):
			self.assertIsInstance(generation[column], int, column)
			self.assertGreaterEqual(generation[column], 0, column)
		self.assertIsInstance(generation["as_of"], datetime)

	def test_the_night_oracle_compares_a_bucket_generation_from_its_spill_and_the_record_is_an_operator_record(
		self,
	):
		outcome = cache_refresh.rebuild(self.company, SIDE, use_night_slot=True, force_buckets=3)
		self.assertEqual(outcome["outcome"], "swapped")
		generation = self.latest_generation()
		record = json.loads(generation["shadow"])
		self.assertEqual(record["outcome"], "compared", record)
		self.assertEqual(record["build"], "buckets")
		self.assertEqual(record["source"], cache_store.OPERATOR_SOURCE)
		self.assertNotIn(self.case.fx.prefix, generation["shadow"])

	def test_a_generation_of_buckets_is_never_counted_as_a_night_by_the_status(self):
		from jarvis.payment_calendar import cache_status

		cache_refresh.rebuild(self.company, SIDE, use_night_slot=True, force_buckets=3)
		self.assertEqual(cache_status.size_gates()[(self.company, SIDE)], cache_status.ABOVE_MEASURED)
		records = [r for r in cache_status.oracle_records(days=1) if r["company"] == self.company]
		self.assertTrue(records)
		self.assertTrue(all(not r["within_size"] for r in records))

	def test_the_estimate_arm_alone_hands_over_to_buckets_with_one_control_and_one_discovery_in_the_view(
		self,
	):
		"""Generic lines (4) at the limit, the estimate (generic + invoices x 10) above it: the in-view rule (b) decides."""
		self.flag = True
		seen = []
		real = frappe.db.sql

		def spy(query, *args, **kwargs):
			seen.append(str(query))
			return real(query, *args, **kwargs)

		with (
			patch.object(cache_refresh, "SINGLE_PASS_LINE_LIMIT", 4),
			patch.object(refresh_reader, "bucket_lines", return_value=CAPACITY),
			patch.object(frappe.db, "sql", spy),
		):
			outcome = cache_refresh.rebuild(self.company, SIDE, use_night_slot=True)
		self.assertEqual(outcome["outcome"], "swapped", outcome)
		self.assertEqual(self.latest_generation()["build_mode"], "buckets")
		control = [
			t for t in seen if "SUM(`amount`)" in t and "GROUP BY `voucher_type`,`against_voucher_type`" in t
		]
		discovery = [t for t in seen if "`outstanding_amount`<>0" in t]
		# one aggregate before the view (the preflight) and one in it; one discovery for the whole build
		self.assertEqual((len(control), len(discovery)), (2, 1))

	def test_a_side_whose_generic_lines_and_estimate_are_both_under_the_limit_stays_single_pass_at_flag_one(
		self,
	):
		self.flag = True
		with patch.object(cache_refresh, "SINGLE_PASS_LINE_LIMIT", 10_000):
			outcome = cache_refresh.rebuild(self.company, SIDE, use_night_slot=True)
		self.assertEqual(outcome["outcome"], "swapped", outcome)
		self.assertIn(self.latest_generation()["build_mode"], (None, "single"))

	def test_the_oracle_record_of_a_single_pass_night_does_not_land_on_an_unchanged_bucket_generation(self):
		forced = cache_refresh.rebuild(self.company, SIDE, use_night_slot=True, force_buckets=3)
		self.assertEqual(forced["outcome"], "swapped")
		before = self.latest_generation()["shadow"]
		single = cache_refresh.rebuild(self.company, SIDE, use_night_slot=True)
		self.assertEqual(single["outcome"], "unchanged")
		frappe.db.rollback()
		current = frappe.db.sql(
			f"select shadow from `tab{GENERATION}` where company=%s and side=%s and state='current'",
			(self.company, SIDE),
		)[0][0]
		self.assertEqual(json.loads(current)["build"], "buckets")
		self.assertEqual(current, before)

	def test_an_empty_ledger_builds_one_empty_generation_in_buckets_as_in_one_pass(self):
		# no ledger line at all: remove the lines this test class made
		frappe.db.sql("delete from `tabPayment Ledger Entry` where company=%s", (self.company,))
		frappe.db.commit()
		forced = cache_refresh.rebuild(self.company, SIDE, use_night_slot=True, force_buckets=2)
		self.assertEqual(forced["outcome"], "swapped", forced)
		generation = self.latest_generation()
		self.assertEqual(
			(generation["build_mode"], generation["bucket_count"], generation["row_count"]), ("buckets", 1, 0)
		)
