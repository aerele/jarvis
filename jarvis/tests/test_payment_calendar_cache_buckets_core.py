"""Payment Calendar S4 B5a: the bucket pre-pass (P1, classes, unions, routing), the planner and the memory rule.

The fixtures are transactional (nothing commits). Run ONLY on the test site:
    bench --site test_jarvis run-tests --module jarvis.tests.test_payment_calendar_cache_buckets_core
"""

import re
from unittest import TestCase
from unittest.mock import patch

import frappe

from jarvis.payment_calendar import cache, cache_refresh, cache_spill, refresh_reader
from jarvis.payment_calendar.errors import ReaderFallback
from jarvis.tests.payment_calendar_bucket_fixtures import bucket_case
from jarvis.tests.payment_calendar_fixtures import require_calendar_test_site
from jarvis.tests.payment_calendar_prepass_fakes import bins_of, fake_prepass

MIB = 1024 * 1024


WEIGHTS = [7, 5, 5, 4, 3, 3, 2, 1, 1, 1]


def against_rows(handover, schema, names) -> dict:
	"""name key -> [(exact party, line count)] of the lines against these names: the routing statement, streamed."""
	found: dict = {}

	def sink(row):
		nk, party, count = row
		found.setdefault(refresh_reader._short(nk), []).append((party, count))

	query, values = refresh_reader._against_query(handover, schema, list(names))
	refresh_reader._stream_windowed(frappe.db, query, values, sink, lambda: None)
	return found


class TestPlanner(TestCase):
	"""AC-B5: every component in one bin, the weight per bin within capacity, deterministic, no split of a party."""

	def bins(self, weights, capacity):
		pre = fake_prepass(weights)
		return pre, bins_of(pre, refresh_reader.plan_capacity(pre, capacity))

	def test_every_component_is_in_exactly_one_bin_within_capacity(self):
		pre, bins = self.bins(WEIGHTS, 10)
		self.assertEqual(sorted(root for one in bins for root in one), list(range(10)))
		self.assertTrue(all(sum(WEIGHTS[root] for root in one) <= 10 for one in bins))
		self.assertEqual(len(bins), 4)

	def test_first_fit_decreasing_order_and_determinism(self):
		pre, first = self.bins(WEIGHTS, 10)
		self.assertEqual(WEIGHTS[first[0][0]], 7)
		_, again = self.bins(WEIGHTS, 10)
		self.assertEqual(first, again)

	def test_equal_weights_are_ordered_by_the_root(self):
		"""ED-R2-6: the tie is the root id (the smallest class key in binary order), not a string."""
		_, bins = self.bins([5, 5], 5)
		self.assertEqual(bins, [[0], [1]])

	def test_a_component_above_capacity_is_history_too_large(self):
		with self.assertRaises(ReaderFallback) as raised:
			refresh_reader.plan_capacity(fake_prepass([11]), 10)
		self.assertEqual(raised.exception.reason, "too_many_lines")
		self.assertEqual(cache_refresh.failure_class(raised.exception), "history_too_large")

	def test_balanced_bins_have_the_asked_count_and_drop_empty_ones(self):
		pre = fake_prepass(WEIGHTS)
		plan = refresh_reader._bucket_plan(pre, refresh_reader.plan_balanced(pre, 3))
		self.assertEqual(plan.count, 3)
		small = fake_prepass([1])
		self.assertEqual(refresh_reader._bucket_plan(small, refresh_reader.plan_balanced(small, 5)).count, 1)


class TestCapacity(TestCase):
	def test_the_capacity_at_900_mib_is_the_rev_8_figure(self):
		with patch.object(refresh_reader, "BUCKET_BYTES_PER_LINE", 3686):
			lines = refresh_reader.bucket_lines(900 * MIB + 300 * MIB, 300 * MIB)
		expected = (0.95 * 900 - 64) * MIB / 1.21 / 3686
		self.assertAlmostEqual(lines, expected, delta=2)
		self.assertAlmostEqual(lines * 3686 / MIB, 653.7, delta=0.1)

	def test_no_headroom_gives_no_capacity(self):
		self.assertEqual(refresh_reader.bucket_lines(64 * MIB, 64 * MIB), 0)
		self.assertEqual(refresh_reader.bucket_lines(10 * MIB, 20 * MIB), 0)


class TestMemoryGuard(TestCase):
	"""AC-B7 (the rule): VmPeak - P0 against min(1.21 x max predicted of past buckets + 64 MiB, 0.95 A)."""

	P0, LIMIT = 300 * MIB, 1200 * MIB  # A = 900 MiB

	def lines(self, mib):
		return int(mib * MIB / refresh_reader.BUCKET_BYTES_PER_LINE)

	def guard(self, grow_mib, past_mib):
		weights = [self.lines(m) for m in past_mib]
		refresh_reader.memory_guard(self.P0 + int(grow_mib * MIB), self.P0, self.LIMIT, weights)

	def test_a_full_bin_is_refused_just_above_the_absolute_bound_and_not_below(self):
		full = (0.95 * 900 - 64) / 1.21
		self.guard(0.95 * 900 - 0.5, [full])
		with self.assertRaises(ReaderFallback):
			self.guard(0.95 * 900 + 0.5, [full])

	def test_a_smaller_bin_gives_a_tighter_threshold(self):
		self.guard(1.21 * 100 + 64 - 0.5, [100])
		with self.assertRaises(ReaderFallback) as raised:
			self.guard(1.21 * 100 + 64 + 0.5, [100])
		self.assertEqual(cache_refresh.failure_class(raised.exception), "history_too_large")

	def test_unequal_ffd_bins_are_never_refused_for_being_larger_than_bucket_1(self):
		# weights 6, 5, 5 at capacity 10 give bins of 6 and 10: bucket 2 is larger than bucket 1
		weights = [0, 6, 5, 5]
		pre = fake_prepass(weights)
		bins = bins_of(pre, refresh_reader.plan_capacity(pre, 10))
		self.assertEqual([sum(weights[root] for root in one) for one in bins], [6, 10])
		# before bucket 2 only bucket 1 is past: a peak that bucket 1 explains is not refused
		self.guard(1.21 * 360 + 64 - 1, [360])

	def test_the_divisor_is_the_largest_past_bucket_not_bucket_1(self):
		# a peak above 1.21 x bucket 1 + 64 MiB but within the rule for the largest past bucket: no refusal
		grow = 1.21 * 300 + 64 - 1
		self.guard(grow, [100, 300])

	def test_a_bin_that_fits_the_static_capacity_is_never_refused_for_vmsize_kept_after_clean_up(self):
		# the guard reads VmPeak only: a VmSize far above the peak (allocator-retained pages) refuses nothing
		with patch.object(refresh_reader, "_vm_size", return_value=10**12):
			self.guard(0.3 * 900, [200, 250])

	def test_the_absolute_bound_caps_the_rule(self):
		with self.assertRaises(ReaderFallback):
			self.guard(0.95 * 900 + 1, [2000])


class TestSpillFiles(TestCase):
	"""AC-B6 (the parts the bucket engine needs): no directory entry, a stream back, ENOSPC and no O_TMPFILE."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		require_calendar_test_site()

	def test_a_line_file_has_no_directory_entry_and_reads_back_in_order(self):
		import os

		directory = frappe.get_site_path("private")
		before = sorted(os.listdir(directory))
		files = cache_spill.LineFiles(0)
		for number in range(50):
			files.add((1, "x"), (number, f"v{number}", None, 1.5))
		files.add((2, "y"), (9,))
		self.assertEqual(sorted(os.listdir(directory)), before)
		self.assertEqual([row[0] for row in files.read((1, "x"))], list(range(50)))
		self.assertEqual(list(files.read((3, "z"))), [])
		files.close()
		self.assertEqual(sorted(os.listdir(directory)), before)

	def test_a_site_without_o_tmpfile_is_unsupported_never_a_named_file(self):
		with patch.object(cache_spill.os, "open", side_effect=OSError(95, "unsupported")):
			with self.assertRaises(cache_spill.SpillUnsupported):
				cache_spill.probe()

	def test_a_reserve_breach_at_a_chunk_boundary_is_no_disk(self):
		files = cache_spill.LineFiles(10**15)
		self.addCleanup(files.close)
		with patch.object(cache_spill, "CHUNK_BYTES", 10):
			with self.assertRaises(cache_spill.SpillNoDisk):
				for number in range(100):
					files.add((1, "x"), (number, "payload" * 5))

	def test_enospc_is_no_disk(self):
		file = cache_spill._File(0)
		self.addCleanup(file.close)

		class Full:
			def write(self, data):
				raise OSError(28, "no space")

			def close(self):
				pass

		file.handle = Full()
		with self.assertRaises(cache_spill.SpillNoDisk):
			file.write(b"x")


CLASS_VARIANTS = [
	"Acme",
	"ACME",
	"Acme ",
	"Acme ",
	"Acme　",
	"Acme​",
	"",
	" ",
	"Acme\t",
	"Acmé",
	"Acme B",
]


class PrepassCase(TestCase):
	"""A base: one savepoint per test, the in-view hand-over and the pre-pass of a case."""

	SIDE = "Receivable"

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		require_calendar_test_site()
		frappe.set_user("Administrator")

	def setUp(self):
		frappe.db.savepoint("buckets_core")
		self.addCleanup(frappe.db.rollback, save_point="buckets_core")

	def prepass(self, case):
		with cache_refresh.refresh_caps(case.clock):
			handover = case.handover()
			schema = refresh_reader.read_schema(case.side)
			return handover, schema, refresh_reader.prepass(handover, schema)

	def reference_ranks(self, handover, schema) -> dict:
		"""T-R2-1: an independent reference. The rank of every party's class key among the sorted distinct class keys.

		The test's own statement (`SELECT DISTINCT party, WEIGHT_STRING(...)`), not `_p1_query`: the same predicate
		(company, side accounts, not delinked, up to the anchor) written by hand.
		"""
		rows = frappe.db.sql(
			f"SELECT DISTINCT CAST(party AS BINARY), WEIGHT_STRING(party AS CHAR({schema.party_length})) "
			"FROM `tabPayment Ledger Entry` WHERE company = %s AND account IN %s AND delinked = 0 "
			"AND posting_date <= %s AND party IS NOT NULL",
			(handover.company, tuple(handover.side_accounts), handover.anchor),
		)
		order = {key: rank for rank, key in enumerate(sorted({bytes(key) for _, key in rows}))}
		return {bytes(party).decode(): order[bytes(key)] for party, key in rows}

	def same_component(self, pre, *parties):
		return len({pre.component_of(pre.class_of(party)) for party in parties}) == 1


class TestClasses(PrepassCase):
	"""AC-B4: the class key is the database's own equality."""

	def test_class_equality_is_sql_equality_for_every_pair_of_variants(self):
		with bucket_case() as case:
			for index, party in enumerate(CLASS_VARIANTS):
				case.generic(f"V{index}", party, -1 - index)
			case.sync()
			handover, schema, pre = self.prepass(case)
			reference = self.reference_ranks(handover, schema)
			for a in CLASS_VARIANTS:
				# T-R2-1: the class id is exactly the rank of the class key (no patch, no digest seam)
				self.assertEqual(pre.class_of(a), reference[a], repr(a))
				for b in CLASS_VARIANTS:
					equal = frappe.db.sql(
						f"SELECT CONVERT(%s USING utf8mb4) COLLATE {schema.collation} "
						f"= CONVERT(%s USING utf8mb4) COLLATE {schema.collation}",
						(a, b),
					)[0][0]
					with self.subTest(a=repr(a), b=repr(b)):
						self.assertEqual(pre.class_of(a) == pre.class_of(b), bool(equal))

	def test_the_spellings_of_one_name_are_one_class_and_a_tab_is_another(self):
		with bucket_case() as case:
			for index, party in enumerate(CLASS_VARIANTS):
				case.generic(f"V{index}", party, -1 - index)
			case.sync()
			_, _, pre = self.prepass(case)
			one = {pre.class_of(party) for party in ("Acme", "ACME", "Acme ", "Acme ", "Acme　", "Acme​")}
			self.assertEqual(len(one), 1)
			self.assertEqual(pre.class_of(""), pre.class_of(" "))
			self.assertNotEqual(pre.class_of("Acme\t"), pre.class_of("Acme"))

	def test_a_trailing_space_pair_is_one_class_with_and_without_rtrim(self):
		"""m15: RTRIM adds nothing to the class key on a PAD SPACE collation, so the mutant is equivalent."""
		for text in ("Acme", "Acme  ", "Acme" + " " * 40, "", " "):
			for other in ("Acme", "Acme  ", "Acme" + " " * 40, "", " "):
				if text.rstrip(" ") != other.rstrip(" "):
					continue
				plain, trimmed = frappe.db.sql(
					"SELECT WEIGHT_STRING(CONVERT(%s USING utf8mb4) COLLATE utf8mb4_unicode_ci AS CHAR(140)) "
					"= WEIGHT_STRING(CONVERT(%s USING utf8mb4) COLLATE utf8mb4_unicode_ci AS CHAR(140)), "
					"WEIGHT_STRING(RTRIM(CONVERT(%s USING utf8mb4) COLLATE utf8mb4_unicode_ci) AS CHAR(140)) "
					"= WEIGHT_STRING(RTRIM(CONVERT(%s USING utf8mb4) COLLATE utf8mb4_unicode_ci) AS CHAR(140))",
					(text, other, text, other),
				)[0]
				self.assertEqual((plain, trimmed), (1, 1), (len(text), len(other)))

	def test_the_exact_strings_of_a_class_are_all_in_the_map_and_a_stranger_is_not(self):
		with bucket_case() as case:
			for index, party in enumerate(("Acme", "ACME", "Acme ")):
				case.generic(f"V{index}", party)
			case.sync()
			_, _, pre = self.prepass(case)
			self.assertEqual({pre.class_of(party) for party in ("Acme", "ACME", "Acme ")}, {0})
			self.assertEqual((pre.class_count, pre.party_count), (1, 3))
			with self.assertRaises(ReaderFallback) as raised:
				pre.class_of("Acme B")
			self.assertEqual(raised.exception.detail, ("class_map",))

	def test_a_party_the_database_would_not_have_in_the_map_is_a_reader_error_never_a_key_error(self):
		with bucket_case() as case:
			case.basic()
			case.sync()
			_, _, pre = self.prepass(case)
			for stranger in ("nobody", None, 5, b"bytes"):
				with self.assertRaises(ReaderFallback) as raised:
					pre.class_of(stranger)
				self.assertEqual(
					(raised.exception.reason, raised.exception.detail), ("reader_error", ("class_map",))
				)
				self.assertIsNone(raised.exception.__cause__)

	def test_a_mismatched_collation_is_not_buildable_in_buckets(self):
		real = frappe.db.sql

		def sql(query, values=None, *args, **kwargs):
			rows = real(query, values, *args, **kwargs)
			if "information_schema.COLUMNS" in str(query):
				table = values[0]
				rows = [
					(c, n, "utf8mb4_bin" if (table, c) == ("tabSales Invoice", "name") else k)
					for c, n, k in rows
				]
			return rows

		with (
			patch.dict(refresh_reader._SCHEMAS, clear=True),
			patch.object(frappe.db, "sql", sql),
			self.assertRaises(refresh_reader.BucketNotBuildable) as raised,
		):
			refresh_reader.read_schema("Receivable")
		self.assertEqual(raised.exception.reason, "bucket_collation")

	def test_a_collation_that_is_not_utf8mb4_is_not_buildable_in_buckets(self):
		real = frappe.db.sql

		def sql(query, values=None, *args, **kwargs):
			rows = real(query, values, *args, **kwargs)
			if "information_schema.COLUMNS" in str(query):
				rows = [(c, n, "utf8mb3_general_ci") for c, n, k in rows]
			return rows

		with (
			patch.dict(refresh_reader._SCHEMAS, clear=True),
			patch.object(frappe.db, "sql", sql),
			self.assertRaises(refresh_reader.BucketNotBuildable) as raised,
		):
			refresh_reader.read_schema("Receivable")
		self.assertEqual(raised.exception.reason, "bucket_collation")

	def test_the_guard_labels_a_catalog_that_cannot_answer_by_its_own_reason(self):
		"""N-6: a missing column or a server that is not MariaDB is not a collation problem."""
		for detail, reason in ((("schema",), "bucket_schema"), (("not_mariadb",), "bucket_not_mariadb")):
			with (
				self.subTest(reason),
				patch.object(
					refresh_reader, "read_schema", side_effect=ReaderFallback("reader_error", detail)
				),
				self.assertRaises(refresh_reader.BucketNotBuildable) as raised,
			):
				refresh_reader.collation_guard("Receivable")
			self.assertEqual(raised.exception.reason, reason)
			self.assertIn(f"not_buildable:{reason}", cache_refresh._BUCKET_SKIPS)
			self.assertEqual(cache.SKIP_MEMO_S[f"not_buildable:{reason}"], 3600)

	def test_the_schema_is_asked_once_per_process_and_side(self):
		with patch.dict(refresh_reader._SCHEMAS, clear=True):
			refresh_reader.read_schema("Receivable")
			with patch.object(frappe.db, "sql", side_effect=AssertionError("asked again")):
				refresh_reader.read_schema("Receivable")

	def test_one_length_serves_every_name_key(self):
		real = frappe.db.sql

		def with_lengths(query, values=None, *args, **kwargs):
			rows = real(query, values, *args, **kwargs)
			if "information_schema.COLUMNS" in str(query):
				longer = {("tabPayment Ledger Entry", "voucher_no"): 140, ("tabJournal Entry", "name"): 180}
				rows = [(c, longer.get((values[0], c), n), k) for c, n, k in rows]
			return rows

		with patch.dict(refresh_reader._SCHEMAS, clear=True), patch.object(frappe.db, "sql", with_lengths):
			schema = refresh_reader.read_schema("Receivable")
		self.assertEqual(schema.name_length, 180)


class TestPrepass(PrepassCase):
	def test_p1_equals_the_in_view_control_pair_by_pair_and_in_total(self):
		with bucket_case() as case:
			case.basic()
			case.generics()
			case.sync()
			handover, _, pre = self.prepass(case)
			self.assertEqual(pre.p1_pairs, handover.control.pairs)
			self.assertEqual(pre.p1_total, handover.control.total)
			# the pair rows per class add up to the same counts
			rows: dict = {}
			for at in range(len(pre.pair_cid)):
				pair = pre.pair_types[pre.pair_id[at]]
				rows[pair] = rows.get(pair, 0) + pre.pair_count[at]
			self.assertEqual(rows, handover.control.pairs)

	def test_a_p1_that_differs_from_the_control_is_a_reader_error(self):
		with bucket_case() as case:
			case.basic()
			case.sync()
			with cache_refresh.refresh_caps(case.clock):
				handover = case.handover()
				schema = refresh_reader.read_schema(case.side)
				for pairs, total in (
					(
						{**handover.control.pairs, ("Payment Entry", "Sales Invoice"): 999},
						handover.control.total,
					),
					(handover.control.pairs, handover.control.total + 1),
				):
					handover.control = refresh_reader.LedgerControl(total, pairs)
					with self.assertRaises(ReaderFallback) as raised:
						refresh_reader.prepass(handover, schema)
					self.assertEqual(raised.exception.detail, ("p1_control",))

	def test_party_less_lines_are_one_null_class_and_do_not_refuse_the_side(self):
		"""R2-NP: lines with `party IS NULL` form class 0 in the pre-pass."""
		with bucket_case() as case:
			case.basic()
			case.generic("NullP", None, -4)
			case.sync()
			_, _, pre = self.prepass(case)
			self.assertEqual((pre.null_class, pre.class_of(None)), (0, 0))
			self.assertNotIn(pre.class_of(None), {pre.class_of(party) for party in case.parties.values()})

	def test_a_party_paying_another_partys_invoice_joins_its_component(self):
		with bucket_case() as case:
			a, b, c, d = case.basic()
			case.sync()
			_, _, pre = self.prepass(case)
			self.assertTrue(self.same_component(pre, c, d))
			self.assertFalse(self.same_component(pre, a, b))
			self.assertFalse(self.same_component(pre, a, c))

	def test_a_payment_entry_and_a_journal_entry_with_one_name_string_merge_their_parties(self):
		with bucket_case() as case:
			case.name_collision_1()
			case.sync()
			_, _, pre = self.prepass(case)
			parties = [case.parties["NA"], case.parties["NB"]]
			self.assertTrue(self.same_component(pre, *parties))

	def test_a_payment_against_a_name_a_journal_entry_of_another_party_owns_merges_them(self):
		with bucket_case() as case:
			case.name_collision_2()
			case.sync()
			_, _, pre = self.prepass(case)
			self.assertTrue(self.same_component(pre, case.parties["MA"], case.parties["MB"]))

	def test_a_name_in_one_column_for_one_party_and_in_the_other_for_another_merges_them(self):
		"""R2-n13: one `by_key` spans both columns of a flush (voucher_no for A only, against_voucher_no for B only)."""
		with bucket_case() as case:
			a, b = case.name_collision_cross()
			case.sync()
			_, _, pre = self.prepass(case)
			self.assertTrue(self.same_component(pre, a, b))

	def test_a_journal_entry_with_no_bill_number_is_not_a_name_string_coupling(self):
		with bucket_case() as case:
			case.je_two_parties()
			case.sync()
			_, _, pre = self.prepass(case)
			self.assertFalse(self.same_component(pre, case.parties["JA"], case.parties["JB"]))

	def test_a_payment_against_a_return_merges_with_the_party_of_its_original(self):
		with bucket_case() as case:
			e, g = case.return_group()
			case.sync()
			_, _, pre = self.prepass(case)
			self.assertTrue(self.same_component(pre, e, g))

	def test_two_parties_paying_one_invoice_name_merge_without_any_header_or_own_line(self):
		with bucket_case() as case:
			p, q = case.ghost_invoice()
			case.sync()
			_, _, pre = self.prepass(case)
			self.assertTrue(self.same_component(pre, p, q))

	def test_a_variant_spelling_of_a_journal_entry_name_merges_the_two_parties(self):
		with bucket_case() as case:
			a, b = case.je_variant()
			case.sync()
			_, _, pre = self.prepass(case)
			self.assertTrue(self.same_component(pre, a, b))

	def test_a_variant_spelling_of_an_invoice_name_merges_the_two_parties(self):
		with bucket_case() as case:
			a, b = case.case_variant_names()
			case.sync()
			_, _, pre = self.prepass(case)
			self.assertTrue(self.same_component(pre, a, b))

	def test_a_party_with_no_line_before_the_anchor_is_no_class_map_error(self):
		with bucket_case() as case:
			case.future_payer()
			case.orphan_after_anchor()
			case.sync()
			self.prepass(case)

	def test_a_closed_invoice_found_by_the_probe_with_a_return_paid_by_another_party_merges_both(self):
		"""AC-B3 (g): neither the invoice nor its return is discovered; only U2 couples the two parties."""
		with bucket_case() as case:
			a, c, y, returned = case.probe_return_group()
			case.sync()
			handover, _, pre = self.prepass(case)
			self.assertNotIn(y, handover.discovery.invoices())
			self.assertNotIn(returned, handover.discovery.invoices())
			self.assertTrue(self.same_component(pre, a, c))

	def test_a_variant_name_in_the_discovery_with_exact_lines_that_net_to_zero_merges_the_two_parties(self):
		"""AC-B3 (d)."""
		with bucket_case() as case:
			a, b, _ = case.variant_name_only()
			case.sync()
			_, _, pre = self.prepass(case)
			self.assertTrue(self.same_component(pre, a, b))

	def test_a_line_against_the_other_invoice_type_adds_no_routing_row(self):
		"""AC-B3 (e): on Receivable a Purchase Invoice of the same name is not a routing row (and the other way)."""
		with bucket_case() as case:
			a, b, inv = case.other_invoice_type_same_name()
			case.sync()
			with cache_refresh.refresh_caps(case.clock):
				handover = case.handover()
				schema = refresh_reader.read_schema(case.side)
				pre = refresh_reader.prepass(handover, schema)
				rows = against_rows(handover, schema, [inv])
			(entries,) = rows.values()
			self.assertEqual(
				[(pre.class_of(party), count) for party, count in entries], [(pre.class_of(a), 1)]
			)
			self.assertNotIn(pre.class_of(b), [pre.class_of(party) for party, _ in entries])

	def test_a_return_group_outside_the_discovery_still_merges_its_classes(self):
		"""U2 over EVERY group of return entries, not only those that meet the discovery (isolated: no discovered name)."""
		import dataclasses

		with bucket_case() as case:
			e, g = case.return_group(own_line=False)
			case.sync()
			with cache_refresh.refresh_caps(case.clock):
				handover = case.handover()
				empty = frozenset()
				handover.discovery = dataclasses.replace(
					handover.discovery,
					open=empty,
					due_in_window=empty,
					fx=empty,
					multi=empty,
					orphans=empty,
					returns=empty,
				)
				self.assertTrue(handover.return_entries)
				schema = refresh_reader.read_schema(case.side)
				pre = refresh_reader.prepass(handover, schema)
			self.assertTrue(self.same_component(pre, e, g))

	def test_casefold_equal_strings_of_two_classes_merge(self):
		with bucket_case() as case:
			# U+023A and U+2C65 are one casefold and two classes under the column collation
			upper, lower = "\u023a", "\u2c65"
			self.assertEqual(upper.casefold(), lower.casefold())
			case.generic("Cf1", upper)
			case.generic("Cf2", lower)
			case.sync()
			_, _, pre = self.prepass(case)
			self.assertNotEqual(pre.class_of(upper), pre.class_of(lower))
			self.assertTrue(self.same_component(pre, upper, lower))

	def test_the_weights_count_routing_lines_generic_lines_and_schedule_rows(self):
		with bucket_case() as case:
			a = case.party("WA")
			case.invoice((40, 60), paid=30, party=a)  # 3 ledger lines against it, 2 schedule rows
			case.generic("WG", a, -5)
			case.sync()
			_, _, pre = self.prepass(case)
			(component,) = [
				part for part in pre.components() if part.root == pre.component_of(pre.class_of(a))
			]
			schedule = -(-2 * refresh_reader.SCHEDULE_ROW_BYTES // refresh_reader.BUCKET_BYTES_PER_LINE)
			self.assertEqual(component.weight, 2 + 1 + schedule)

	def test_routing_and_u3_statements_carry_the_posting_date_filter_and_the_reader_predicate(self):
		with bucket_case() as case:
			case.basic()
			case.name_collision_1()
			case.sync()
			seen = []
			real_sql, real_stream = frappe.db.sql, refresh_reader.stream

			def sql(query, *args, **kwargs):
				seen.append(str(query))
				return real_sql(query, *args, **kwargs)

			def stream(db, query, *args, **kwargs):
				seen.append(query)
				return real_stream(db, query, *args, **kwargs)

			with (
				patch.object(frappe.db, "sql", sql),
				patch.object(refresh_reader, "stream", stream),
				patch.object(
					refresh_reader.builtin_reader,
					"_ledger_predicate",
					wraps=refresh_reader.builtin_reader._ledger_predicate,
				) as predicate,
			):
				self.prepass(case)
			ledger = [text for text in seen if "tabPayment Ledger Entry" in text and "WEIGHT_STRING" in text]
			self.assertTrue(ledger)
			for text in ledger:
				self.assertIn("`posting_date`<=", text, text[:80])
				self.assertIn("`delinked`=", text)
				self.assertNotIn("`party` IN", text)
				self.assertNotIn("`party`=", text)
			self.assertGreaterEqual(predicate.call_count, 4)


class TestPhaseG(PrepassCase):
	"""AC-B4: the line file of a bucket is the single-pass generic read of its classes, in the same order."""

	def test_a_bucket_with_over_a_thousand_exact_strings_has_its_classes_generic_lines_in_order(self):
		with bucket_case() as case:
			for index in range(1010):
				case.generic(f"M{index}", f"Party {index:04d}", -1 - index % 7)
			case.generic("MV1", "Party 0001".upper(), -3)
			case.generic("MV2", "Party 0002 ", -4)
			case.sync()
			with cache_refresh.refresh_caps(case.clock):
				handover = case.handover()
				schema = refresh_reader.read_schema(case.side)
				pre = refresh_reader.prepass(handover, schema)
				plan = refresh_reader._bucket_plan(pre, refresh_reader.plan_balanced(pre, 2))
				files = cache_spill.LineFiles(0)
				self.addCleanup(files.close)
				refresh_reader.phase_g(handover, pre, plan, files, frappe.db, case.clock.check)
				ple = frappe.qb.DocType("Payment Ledger Entry")
				fields_at = None
				for against in handover.discovery.generic_types:
					criterion = (
						ple.against_voucher_type.isnull()
						if against is None
						else ple.against_voucher_type == against
					)
					query = handover.query.where(criterion)
					fields = tuple(term.alias or term.name for term in query._selects)
					fields_at = fields.index("party")
					whole = query.run()
					for index in range(plan.count):
						expected = [row for row in whole if plan.bucket_of_party(row[fields_at]) == index]
						self.assertEqual(list(files.read((index, against))), expected)
				self.assertIsNotNone(fields_at)
			self.assertGreater(pre.party_count, 1001)
			self.assertEqual(pre.class_of("Party 0001"), pre.class_of("PARTY 0001"))


class TestPhaseGCounts(PrepassCase):
	def test_every_generic_stream_is_checked_against_the_p1_count(self):
		with bucket_case() as case:
			case.generics()
			case.basic()
			case.sync()
			calls = []
			real = refresh_reader.stream

			def spy(db, query, values, sink, expected):
				calls.append((query, values, expected))
				return real(db, query, values, sink, expected)

			with cache_refresh.refresh_caps(case.clock):
				handover = case.handover()
				schema = refresh_reader.read_schema(case.side)
				pre = refresh_reader.prepass(handover, schema)
				files = cache_spill.LineFiles(0)
				self.addCleanup(files.close)
				plan = refresh_reader._bucket_plan(pre, refresh_reader.plan_balanced(pre, 1))
				calls.clear()
				with patch.object(refresh_reader, "stream", spy):
					refresh_reader.phase_g(handover, pre, plan, files, frappe.db, case.clock.check)
			self.assertEqual(len(calls), len(handover.discovery.generic_types))
			for query, values, expected in calls:
				self.assertIsInstance(expected, int)
				self.assertEqual(expected, len(frappe.db.sql(query, values)))


class TestNameKeys(PrepassCase):
	def test_name_key_equality_is_sql_equality_for_every_pair_including_a_long_expanding_name(self):
		with bucket_case() as case:
			names = [
				"SINV-0001",
				"sinv-0001",
				"SINV-0001 ",
				"SINV-0002",
				"ß" * 70,
				"ss" * 70,
				"Straße-" + "x" * 130,
				"strasse-" + "x" * 130,
			]
			with cache_refresh.refresh_caps(case.clock):
				schema = refresh_reader.read_schema(case.side)
				keys = {
					name: refresh_reader._short(key)
					for name, key in refresh_reader._fetch_name_keys(schema, names)
				}
			for a in names:
				for b in names:
					equal = frappe.db.sql(
						f"SELECT CONVERT(%s USING utf8mb4) COLLATE {schema.collation} "
						f"= CONVERT(%s USING utf8mb4) COLLATE {schema.collation}",
						(a, b),
					)[0][0]
					self.assertEqual(keys[a] == keys[b], bool(equal), (len(a), len(b)))

	def test_the_column_form_and_the_literal_form_of_a_name_key_agree(self):
		with bucket_case() as case:
			a, b = case.party("KA"), case.party("KB")
			inv = case.invoice((100,), party=a)
			case.line("KeyB", "Payment Entry", case.fx.prefix + "KPE", inv.lower(), -10, b)
			case.sync()
			with cache_refresh.refresh_caps(case.clock):
				handover = case.handover()
				schema = refresh_reader.read_schema(case.side)
				pre = refresh_reader.prepass(handover, schema)
				literal = {
					name: refresh_reader._short(key)
					for name, key in refresh_reader._fetch_name_keys(schema, [inv, inv.lower()])
				}
				column = against_rows(handover, schema, [inv])
			self.assertEqual(literal[inv], literal[inv.lower()])
			self.assertEqual(set(column), {literal[inv]})
			self.assertEqual(
				sorted(pre.class_of(party) for rows in column.values() for party, _ in rows),
				sorted({pre.class_of(a), pre.class_of(b)}),
			)

	def test_one_length_is_used_in_every_name_key_expression(self):
		with bucket_case() as case:
			case.basic()
			case.name_collision_1()
			case.name_collision_2()
			case.return_group()
			case.sync()
			seen = []
			real = frappe.db.sql

			def sql(query, *args, **kwargs):
				seen.append(str(query))
				return real(query, *args, **kwargs)

			with cache_refresh.refresh_caps(case.clock):
				handover = case.handover()
				schema = refresh_reader.Schema(
					party_length=140,
					name_length=180,
					collation=refresh_reader.read_schema(case.side).collation,
				)
				real_stream = refresh_reader.stream

				def stream(db, query, *args, **kwargs):
					seen.append(query)
					return real_stream(db, query, *args, **kwargs)

				with patch.object(frappe.db, "sql", sql), patch.object(refresh_reader, "stream", stream):
					refresh_reader.prepass(handover, schema)
			# P1 (the statement with the `cls` alias) is the party key (140); every other key is a name key
			lengths = set()
			for text in seen:
				if " AS cls," not in text:
					lengths |= set(re.findall(r"AS CHAR\((\d+)\)", text))
			self.assertEqual(lengths, {"180"})


class TestOracleGroupsAtStress(TestCase):
	"""AC-M7: on a stress party-line map every oracle group is within the budget; ERPNext report memory is NOT proven."""

	def plan(self, weights):
		parts = tuple(refresh_reader.SampleComponent(w, 0, 1, (f"P{n}",)) for n, w in enumerate(weights))
		return refresh_reader.SamplePlan(parts, len(parts), len(parts))

	def test_one_250k_line_party_fits_only_a_budget_that_holds_it(self):
		from jarvis.payment_calendar import cache_shadow

		plan = self.plan([250_000, 3_000, 2_000, 1_000])
		budget = 1024 * MIB // cache_shadow.ORACLE_BYTES_PER_LINE
		groups, skipped = cache_shadow._sample_groups(plan, budget=budget)
		self.assertGreater(budget, 250_000)
		self.assertTrue(all(sum(c.weight for c in group) <= budget for group in groups))
		self.assertEqual(sum(len(g) for g in groups) + skipped, 4)
		self.assertIsNone(cache_shadow._sample_groups(plan, budget=249_999)[0])

	def test_twenty_one_components_are_never_more_than_two_groups_each_within_the_budget(self):
		from jarvis.payment_calendar import cache_shadow

		plan = self.plan([40_000] * 21)
		groups, skipped = cache_shadow._sample_groups(plan, budget=100_000)
		self.assertLessEqual(len(groups), 2)
		self.assertTrue(all(sum(c.weight for c in group) <= 100_000 for group in groups))
		self.assertEqual(skipped, 21 - sum(len(g) for g in groups))

	def test_the_spill_is_read_as_a_stream_and_only_the_group_rows_are_held(self):
		from jarvis.payment_calendar import cache_shadow, cache_spill

		spill = cache_spill.RowSpill("Receivable", 0)
		self.addCleanup(spill.close)
		spill.add_rows([cache_store_row(n, "BIG" if n % 100 == 0 else f"OTHER{n % 7}") for n in range(2_000)])
		chosen = frozenset({"BIG"})
		at = cache_shadow._PARTY_AT
		held = [values for _, values in spill.stored_rows() if values[at] in chosen]
		self.assertEqual(len(held), 20)


def cache_store_row(n, party):
	from jarvis.payment_calendar import cache_store

	return cache_store.row_tuple(
		{"kind": "obligation", "voucher_type": "Sales Invoice", "voucher_no": f"SI-{n}", "party": party}
	)
