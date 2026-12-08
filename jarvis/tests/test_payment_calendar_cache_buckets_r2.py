"""Payment Calendar S4 B5-R2: the compact pre-pass (party map, ordered P1, array union-find, budget, windowed streams).

Unit tests on fakes at the statement seam, and a few on the test site (checksums). Run ONLY on the test site.
"""

import dataclasses
import gc
import sys
import tracemalloc
from array import array
from decimal import Decimal
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import frappe

from jarvis.payment_calendar import cache_refresh, cache_spill, refresh_reader
from jarvis.payment_calendar.builtin_reader import LedgerControl
from jarvis.payment_calendar.errors import ReaderFallback
from jarvis.tests.payment_calendar_bucket_fixtures import bucket_case
from jarvis.tests.payment_calendar_fixtures import require_calendar_test_site
from jarvis.tests.payment_calendar_prepass_fakes import (
	FakeDB,
	Synthetic,
	fake_prepass,
	handover_for,
	p1_control,
	p1_rows,
	prepass_of,
)

MIB = 1024 * 1024
SCHEMA = refresh_reader.Schema(
	party_length=140, name_length=140, collation="utf8mb4_unicode_ci", max_sort_length=1024
)


def feed(rows):
	"""A replacement for `stream` that gives P1's sink these rows (no cursor, no database)."""

	def stream(db, query, values, sink, expected):
		count = 0
		for row in rows():
			sink(row)
			count += 1
		return count

	return stream


def run_p1(rows, control, *, schema=SCHEMA, budget=None, check=None):
	budget = budget or refresh_reader.DriverBudget()
	with patch.object(refresh_reader, "stream", feed(rows)):
		return refresh_reader._read_p1(
			handover_for(control), schema, None, check or (lambda: None), budget, b"s" * 16
		), budget


class TestP1Order(TestCase):
	"""T-R2-4: the class id is a counter; the order is checked, NULL rows come first, the statement is ordered."""

	CONTROL = LedgerControl(Decimal("25.00"), {("Sales Invoice", "Sales Invoice"): 2})

	def rows(self, *items):
		return lambda: iter(items)

	def row(self, party, cls, count=1, amount="12.50"):
		return (party, cls, "Sales Invoice", "Sales Invoice", amount, count)

	def test_ordered_rows_give_counter_class_ids_and_flat_arrays(self):
		rows = self.rows(self.row("A", b"1"), self.row("a", b"1"), self.row("b", b"2"))
		control = LedgerControl(Decimal("37.50"), {("Sales Invoice", "Sales Invoice"): 3})
		p1, _ = run_p1(rows, control)
		self.assertEqual((p1.class_count, p1.party_count), (2, 3))
		self.assertEqual(list(p1.pm_cid), [0, 0, 1])
		# one pair row per (class, pair): the two spellings of a class add up
		self.assertEqual((list(p1.pair_cid), list(p1.pair_count)), ([0, 1], [2, 1]))

	def test_a_decreasing_class_key_is_a_p1_order_error(self):
		with self.assertRaises(ReaderFallback) as raised:
			run_p1(self.rows(self.row("b", b"2"), self.row("a", b"1")), self.CONTROL)
		self.assertEqual(raised.exception.detail, ("p1_order",))

	def test_a_decreasing_party_inside_one_class_is_a_p1_order_error(self):
		with self.assertRaises(ReaderFallback) as raised:
			run_p1(self.rows(self.row("b", b"1"), self.row("a", b"1")), self.CONTROL)
		self.assertEqual(raised.exception.detail, ("p1_order",))

	def test_null_rows_first_are_one_class_zero_with_all_their_type_pairs_and_the_parties_follow(self):
		"""R2-NP: party-less lines (open and settled ones: other pairs) are ONE class, the null class, id 0."""
		rows = self.rows(
			(None, None, "Sales Invoice", "Sales Invoice", "5.00", 2),
			(None, None, "Payment Entry", "Sales Invoice", "-5.00", 1),
			(None, None, "Payment Entry", None, "-1.00", 1),
			self.row("a", b"1"),
			self.row("b", b"2"),
		)
		control = LedgerControl(
			Decimal("24.00"),
			{
				("Sales Invoice", "Sales Invoice"): 4,
				("Payment Entry", "Sales Invoice"): 1,
				("Payment Entry", None): 1,
			},
		)
		p1, _ = run_p1(rows, control)
		self.assertTrue(p1.has_null)
		self.assertEqual((p1.class_count, p1.party_count), (3, 2))
		self.assertEqual(list(p1.pm_cid), [1, 2])  # the parties follow the null class
		by_class: dict = {}
		for at in range(len(p1.pair_cid)):
			by_class.setdefault(p1.pair_cid[at], []).append(p1.pair_count[at])
		self.assertEqual(
			sorted(by_class[0]), [1, 1, 2]
		)  # all three pair rows of the party-less lines sit in class 0
		self.assertEqual(
			refresh_reader.PartyMap.build(b"s" * 16, p1, refresh_reader.UnionFind(3)).null_cid, 0
		)

	def test_a_side_without_party_less_lines_has_no_null_class(self):
		p1, _ = run_p1(
			self.rows(self.row("a", b"1")),
			LedgerControl(Decimal("12.50"), {("Sales Invoice", "Sales Invoice"): 1}),
		)
		self.assertFalse(p1.has_null)
		party_map = refresh_reader.PartyMap.build(b"s" * 16, p1, refresh_reader.UnionFind(1))
		with self.assertRaises(ReaderFallback) as raised:
			party_map.class_of(None)
		self.assertEqual(raised.exception.detail, ("class_map",))

	def test_a_null_row_after_a_party_is_a_p1_order_error(self):
		with self.assertRaises(ReaderFallback) as raised:
			run_p1(self.rows(self.row("a", b"1"), self.row(None, None)), self.CONTROL)
		self.assertEqual(raised.exception.detail, ("p1_order",))

	def test_a_party_that_is_not_a_string_is_a_class_map_error(self):
		with self.assertRaises(ReaderFallback) as raised:
			run_p1(self.rows(self.row(b"bytes", b"1")), self.CONTROL)
		self.assertEqual(raised.exception.detail, ("class_map",))

	def test_p1_that_differs_from_the_control_is_refused_after_the_stream(self):
		control = LedgerControl(Decimal("1.00"), {("Sales Invoice", "Sales Invoice"): 2})
		with self.assertRaises(ReaderFallback) as raised:
			run_p1(self.rows(self.row("a", b"1"), self.row("b", b"2")), control)
		self.assertEqual(raised.exception.detail, ("p1_control",))

	def test_a_sort_length_below_four_party_lengths_refuses_before_any_statement(self):
		short = refresh_reader.Schema(
			party_length=140, name_length=140, collation="utf8mb4_unicode_ci", max_sort_length=100
		)
		with patch.object(refresh_reader, "stream", side_effect=AssertionError("a statement ran")):
			with self.assertRaises(ReaderFallback) as raised:
				refresh_reader._read_p1(
					handover_for(self.CONTROL),
					short,
					None,
					lambda: None,
					refresh_reader.DriverBudget(),
					b"s" * 16,
				)
		self.assertEqual(raised.exception.detail, ("p1_sort_length",))

	def test_more_than_65535_pair_types_is_driver_pairs(self):
		def rows():
			for n in range(refresh_reader.MAX_PAIR_TYPES + 1):
				yield ("p", b"1", "Journal Entry", f"T{n}", "1.00", 1)

		with self.assertRaises(ReaderFallback) as raised:
			run_p1(rows, LedgerControl(Decimal(0), {}))
		self.assertEqual(raised.exception.detail, ("driver_pairs",))

	def test_the_clock_is_checked_before_the_statement_and_inside_the_loop(self):
		calls = []
		rows = [self.row(f"p{n:06d}", b"1") for n in range(refresh_reader.CLOCK_EVERY_ROWS + 5)]
		control = LedgerControl(Decimal("12.50") * len(rows), {("Sales Invoice", "Sales Invoice"): len(rows)})
		run_p1(lambda: iter(rows), control, check=lambda: calls.append(1))
		self.assertGreaterEqual(len(calls), 2)


class TestP1Statement(TestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		require_calendar_test_site()

	def test_the_statement_orders_by_the_class_key_and_runs_under_only_full_group_by(self):
		with bucket_case() as case:
			case.basic()
			case.generics()
			case.sync()
			with cache_refresh.refresh_caps(case.clock):
				handover = case.handover()
				schema = refresh_reader.read_schema(case.side)
				text, values = refresh_reader._p1_query(handover, schema)
				self.assertTrue(
					text.rstrip().endswith("ORDER BY cls, MIN(CAST(party AS BINARY))"), text[-80:]
				)
				previous = frappe.db.sql("SELECT @@SESSION.sql_mode")[0][0]
				self.addCleanup(frappe.db.sql, "SET SESSION sql_mode = %s", (previous,))
				frappe.db.sql(
					"SET SESSION sql_mode = CONCAT_WS(',', @@SESSION.sql_mode, 'ONLY_FULL_GROUP_BY')"
				)
				rows = frappe.db.sql(text, values)
				self.assertTrue(rows)
				keys = [(bytes(cls), party.encode()) for party, cls, *_ in rows]
				self.assertEqual(keys, sorted(keys))


class TestBudgetP1(TestCase):
	"""T-R2-9 (a, b): the budget's figure covers the traced peak of the P1 step, and refuses before the sort."""

	def traced_step(self, parties, classes, length):
		rows = lambda: p1_rows(parties, classes, length)  # noqa: E731
		control = p1_control(parties, classes, length)
		gc.collect()
		tracemalloc.start()
		base = tracemalloc.get_traced_memory()[0]
		tracemalloc.reset_peak()
		budget = refresh_reader.DriverBudget()
		p1, _ = run_p1(rows, control, budget=budget)
		uf = refresh_reader.UnionFind(p1.class_count)
		refresh_reader.PartyMap.build(b"s" * 16, p1, uf)
		refresh_reader._union_casefold(p1.fold, uf)
		peak = (
			tracemalloc.get_traced_peak()
			if hasattr(tracemalloc, "get_traced_peak")
			else tracemalloc.get_traced_memory()[1]
		)
		tracemalloc.stop()
		return peak - base, budget

	def test_the_checked_figure_covers_the_traced_peak_and_is_not_far_above_it(self):
		for parties in (50_000, 100_000):
			with self.subTest(parties=parties):
				traced, budget = self.traced_step(parties, parties, 140)
				figure = budget.by_phase["p1"]
				self.assertGreaterEqual(figure, traced)
				self.assertLessEqual(figure, 1.25 * traced + refresh_reader.STREAM_ALLOWANCE)

	def test_a_small_cap_refuses_before_the_sort_and_the_traced_peak_stays_under_it(self):
		cap = 6 * MIB
		gc.collect()
		tracemalloc.start()
		base = tracemalloc.get_traced_memory()[0]
		tracemalloc.reset_peak()
		with patch.object(refresh_reader, "DRIVER_MAX_BYTES", cap):
			with self.assertRaises(ReaderFallback) as raised:
				run_p1(lambda: p1_rows(100_000, 100_000, 140), p1_control(100_000, 100_000, 140))
		peak = tracemalloc.get_traced_memory()[1] - base
		tracemalloc.stop()
		self.assertEqual(raised.exception.detail, ("driver_bytes", "p1"))
		self.assertEqual(cache_refresh.failure_class(raised.exception), "history_too_large")
		self.assertLessEqual(peak, cap)

	def test_the_sort_term_is_part_of_the_p1_projection(self):
		budget = refresh_reader.DriverBudget()
		run_p1(lambda: p1_rows(20_000, 20_000, 40), p1_control(20_000, 20_000, 40), budget=budget)
		held = budget.held()
		self.assertGreaterEqual(budget.by_phase["p1"], held + refresh_reader.SORT_BUILD_BYTES * 20_000)


class DbCase(TestCase):
	"""A savepoint per test on the test site, and the in-view hand-over of a bucket case."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		require_calendar_test_site()
		frappe.set_user("Administrator")

	def setUp(self):
		frappe.db.savepoint("buckets_r2")
		self.addCleanup(frappe.db.rollback, save_point="buckets_r2")

	def prepass(self, case):
		with cache_refresh.refresh_caps(case.clock):
			handover = case.handover()
			schema = refresh_reader.read_schema(case.side)
			return handover, schema, refresh_reader.prepass(handover, schema)

	def three_parties(self, case):
		parties = [case.party(tag) for tag in ("T1", "T2", "T3")]
		for party in parties:
			case.invoice((100,), party=party)
		case.sync()
		return parties

	def alone(self):
		return refresh_reader.Options(
			partition=lambda pre: [[comp.root] for comp in pre.components()], check_memory=False
		)


def digest_table(table):
	"""`_party_digest` with a fixed `(hi, chk)` for the parties of `table` (text -> pair), the real one for the rest."""
	real = refresh_reader._party_digest

	def digest(salt, text):
		return table[text] if text in table else real(salt, text)

	return patch.object(refresh_reader, "_party_digest", digest)


class TestPartyMapCollisions(DbCase):
	"""T-R2-2: equal `hi` and equal `chk` of different classes are unioned; a different `chk` is not."""

	def test_interleaved_checks_union_exactly_the_equal_pair_and_keep_the_checksum(self):
		with bucket_case() as case:
			one, two, three = self.three_parties(case)
			reference = case.reference().checksum
			with digest_table({one: (5, 111), two: (5, 222), three: (5, 111)}):
				_, _, pre = self.prepass(case)
				self.assertEqual((pre.stats["digest_unions"], pre.stats["fold_unions"]), (1, 0))
				self.assertEqual(pre.component_of(pre.class_of(one)), pre.component_of(pre.class_of(three)))
				self.assertNotEqual(pre.component_of(pre.class_of(one)), pre.component_of(pre.class_of(two)))
				# (iii) every component alone, under the same patch (Phase G and `_read` look the parties up)
				checksum, _ = case.bucketed(self.alone())
			self.assertEqual(checksum, reference)

	def test_two_parties_with_one_hi_and_two_checks_keep_their_own_classes(self):
		with bucket_case() as case:
			one, two, _ = self.three_parties(case)
			with digest_table({one: (9, 1), two: (9, 2)}):
				_, _, pre = self.prepass(case)
				self.assertNotEqual(pre.class_of(one), pre.class_of(two))
				self.assertEqual(pre.stats["digest_unions"], 0)

	def test_a_fold_digest_collision_only_merges_components(self):
		with bucket_case() as case:
			self.three_parties(case)
			reference = case.reference().checksum
			with patch.object(refresh_reader, "_fold_digest", lambda salt, text: 3):
				_, _, pre = self.prepass(case)
				self.assertEqual(pre.stats["fold_unions"], pre.class_count - 1)
				self.assertEqual(pre.stats["components"], 1)
				checksum, _ = case.bucketed(self.alone())
			self.assertEqual(checksum, reference)


class TestSalt(DbCase):
	"""T-R2-12 (the keyed part): two salts give different arrays and the same checksum; nothing prints the salt."""

	def test_two_salts_give_different_party_maps_and_equal_checksums(self):
		with bucket_case() as case:
			self.three_parties(case)
			reference = case.reference().checksum
			maps = []
			for salt in (b"a" * 16, b"b" * 16):
				with patch.object(refresh_reader, "_salt", lambda salt=salt: salt):
					_, _, pre = self.prepass(case)
					maps.append(list(pre.party_map.key_cid))
					checksum, _ = case.bucketed(self.alone())
				self.assertEqual(checksum, reference)
			self.assertNotEqual(maps[0], maps[1])

	def test_no_repr_holds_a_name_or_the_salt(self):
		with bucket_case() as case:
			parties = self.three_parties(case)
			with patch.object(refresh_reader, "_salt", lambda: b"SECRETSALT-16by!"):
				handover, _, pre = self.prepass(case)
			plan = refresh_reader._bucket_plan(pre, refresh_reader.plan_balanced(pre, 2))
			text = " ".join(
				(
					repr(pre),
					repr(pre.party_map),
					repr(plan),
					repr(refresh_reader.DriverBudget()),
					repr(pre.stats),
				)
			)
			for needle in (*parties, "SECRETSALT", handover.company):
				self.assertNotIn(needle, text)
			self.assertTrue(all(isinstance(value, int | str) for value in pre.stats.values()))


# ------------------------------------------------------------------------------------------------ U3' (R2-b)


def partition_of(pre, parties) -> frozenset:
	"""The parties grouped by component (a comparable form of the unions)."""
	groups: dict = {}
	for party in parties:
		groups.setdefault(pre.component_of(pre.class_of(party)), set()).add(party)
	return frozenset(frozenset(group) for group in groups.values())


class TestU3Batches(DbCase):
	"""T-R2-6: U3' in batches through a private disk file; the unions do not depend on the chunk size."""

	FIXTURES = (
		"basic",
		"name_collision_1",
		"name_collision_2",
		"case_variant_names",
		"je_variant",
		"ghost_invoice",
		"return_group",
		"variant_name_only",
	)

	def build(self, case):
		for name in self.FIXTURES:
			getattr(case, name)()
		case.sync()

	def test_the_unions_equal_the_unpatched_run_for_every_chunk_size_and_the_patch_takes_effect(self):
		with bucket_case() as case:
			self.build(case)
			parties = [party for party in case.parties.values()]
			seen: dict = {}
			real = refresh_reader.stream
			for size in (500, 1, 2, 3):
				step3 = []

				def spy(db, query, values, sink, expected, step3=step3):
					if "MIN(party), COUNT(*) OVER ()" in query and "COUNT(*), COUNT(*)" not in query:
						step3.append(1)
					return real(db, query, values, sink, expected)

				with (
					patch.object(refresh_reader, "NAME_CHUNK", size),
					patch.object(refresh_reader, "stream", spy),
				):
					_, _, pre = self.prepass(case)
				seen[size] = (
					partition_of(pre, parties),
					len(step3),
					pre.stats["u3_candidates"],
					pre.stats["u3_kept"],
				)
			self.assertGreater(seen[500][2], 3)
			self.assertEqual(len({value[0] for value in seen.values()}), 1)
			self.assertEqual(len({value[3] for value in seen.values()}), 1)
			# the batches are real: the statement counts grow as the chunk shrinks
			self.assertLess(seen[500][1], seen[3][1])
			self.assertLess(seen[3][1], seen[1][1])

	def test_the_last_partial_kept_flush_is_run(self):
		"""R2-n08: a candidate count that is not a multiple of the chunk size still flushes the rest."""
		with bucket_case() as case:
			case.name_collision_1()
			case.name_collision_2()
			case.sync()
			parties = [case.parties[tag] for tag in ("NA", "NB", "MA", "MB")]
			with patch.object(refresh_reader, "NAME_CHUNK", 5):
				_, _, pre = self.prepass(case)
			self.assertEqual(len(partition_of(pre, parties)), 2)

	def test_two_columns_of_one_flush_share_one_by_key(self):
		"""BL-2 case (2): a key seen in `voucher_no` for one party and in `against_voucher_no` for another joins them."""
		with bucket_case() as case:
			case.name_collision_2()
			case.sync()
			_, _, pre = self.prepass(case)
			self.assertEqual(
				pre.component_of(pre.class_of(case.parties["MA"])),
				pre.component_of(pre.class_of(case.parties["MB"])),
			)


class TestWindowed(TestCase):
	"""T-R2-6: the window count is compared with the rows streamed; the statement and the clock rules."""

	def rows_db(self, rows):
		return FakeDB(lambda query, values: rows)

	def test_equal_counts_pass_and_the_sink_gets_the_row_without_the_window_column(self):
		got = []
		count = refresh_reader._stream_windowed(
			self.rows_db([("a", 1, 2), ("b", 2, 2)]), "SELECT 1", None, got.append, lambda: None
		)
		self.assertEqual((count, got), (2, [("a", 1), ("b", 2)]))
		self.assertEqual(
			refresh_reader._stream_windowed(self.rows_db([]), "SELECT 1", None, got.append, lambda: None), 0
		)

	def test_a_window_count_unequal_to_the_rows_is_stream_count(self):
		for rows in ([("a", 1, 3), ("b", 2, 3)], [("a", 1, 1), ("b", 2, 1)]):
			with self.assertRaises(ReaderFallback) as raised:
				refresh_reader._stream_windowed(
					self.rows_db(rows), "SELECT 1", None, lambda row: None, lambda: None
				)
			self.assertEqual(raised.exception.detail, ("stream_count",))

	def test_the_clock_is_checked_before_the_statement_and_every_clock_rows(self):
		calls = []
		rows = [
			("a", index, len(range(refresh_reader.CLOCK_EVERY_ROWS + 3)))
			for index in range(refresh_reader.CLOCK_EVERY_ROWS + 3)
		]
		refresh_reader._stream_windowed(
			self.rows_db(rows), "SELECT 1", None, lambda row: None, lambda: calls.append(1)
		)
		self.assertEqual(len(calls), 2)

	def test_a_clock_that_has_run_out_stops_before_the_statement(self):
		def late():
			raise ReaderFallback("deadline")

		with patch.object(refresh_reader, "stream", side_effect=AssertionError("a statement ran")):
			with self.assertRaises(ReaderFallback) as raised:
				refresh_reader._stream_windowed(None, "SELECT 1", None, lambda row: None, late)
		self.assertEqual(raised.exception.reason, "deadline")


class Recording(cache_spill.LineFiles):
	"""A `LineFiles` that remembers every instance and its keys after close."""

	made: list = []

	def __init__(self, floor_bytes):
		super().__init__(floor_bytes)
		type(self).made.append(self)


def synthetic_prepass(parties=300, share=0.5):
	shape = Synthetic(parties, parties, parties, 40, share, 20)
	handover = handover_for(
		p1_control(parties, parties, 40), discovery=shape.discovery(), return_entries=shape.return_entries()
	)
	schema = refresh_reader.Schema(
		party_length=40, name_length=40, collation="utf8mb4_unicode_ci", max_sort_length=1024
	)
	return shape, handover, schema


class TestCandidateFile(DbCase):
	"""T-R2-6: the candidate file is private to the pre-pass: closed on every exit, never in the build's files."""

	def run_prepass(self, add=None):
		from contextlib import ExitStack

		shape, handover, schema = synthetic_prepass()
		Recording.made = []
		with ExitStack() as stack:
			stack.enter_context(patch.object(cache_spill, "LineFiles", Recording))
			if add is not None:
				stack.enter_context(patch.object(Recording, "add", add))
			for each in shape.patches():
				stack.enter_context(each)
			return refresh_reader.prepass(
				handover, schema, db=FakeDB(shape.source), check=lambda: None, floor=0
			)

	def test_it_is_written_read_and_closed_after_success(self):
		pre = self.run_prepass()
		(private,) = Recording.made
		self.assertEqual(private.counts, {"u3": pre.stats["u3_candidates"]})
		self.assertEqual(private.files, {})
		self.assertGreater(pre.stats["u3_candidates"], 0)

	def test_it_is_closed_after_a_sink_error_and_after_no_disk(self):
		for error in (RuntimeError("sink"), cache_spill.SpillNoDisk()):
			with self.subTest(type(error).__name__):

				def add(self, key, row, remaining=0, error=error):
					raise error

				with self.assertRaises(type(error)):
					self.run_prepass(add=add)
				(private,) = Recording.made
				self.assertEqual(private.files, {})

	def test_the_builds_own_line_files_never_hold_it(self):
		with bucket_case() as case:
			case.name_collision_1()
			case.name_collision_2()
			case.sync()
			Recording.made = []
			with patch.object(cache_spill, "LineFiles", Recording):
				case.bucketed(refresh_reader.Options(force_count=2, check_memory=False))
			generic, parties, candidates = Recording.made
			self.assertNotIn("u3", generic.counts)
			self.assertEqual(set(parties.counts), {"parties"})
			self.assertEqual(set(candidates.counts), {"u3"})
			self.assertTrue(all(not files.files for files in Recording.made))


# --------------------------------------------------------------------------------- routing (R2-c)

NAME_KEYS = {}


def key_of(text: str) -> bytes:
	return text.lower().encode().ljust(80, b"\0")


def route(
	classes,
	open_names,
	rows_by_name,
	*,
	return_entries=None,
	chunk=500,
	multi=(),
	bitmap_hits=None,
	weights=None,
):
	"""`_routing` over fake statements: `rows_by_name` is {name: [(party, count)]}; equal keys come from `key_of`.

	A statement returns the rows of every KEY of the names in its chunk (IN matches by collation), as the database does.
	"""
	handover, pre, _ = prepass_of(classes, weights=weights)
	empty = frozenset()
	handover.discovery = SimpleNamespace(
		open=frozenset(open_names),
		due_in_window=empty,
		fx=empty,
		multi=frozenset(multi),
		orphans=empty,
		returns=empty,
		generic_types=(),
	)
	handover.return_entries = return_entries or {}
	by_key: dict = {}
	for name, rows in rows_by_name.items():
		by_key.setdefault(key_of(name), []).extend(rows)
	wanted = (
		set(open_names)
		| set(multi)
		| set(rows_by_name)
		| set(handover.return_entries)
		| set(handover.return_entries.values())
	)

	def source(query, values):
		names = [value for value in (values or {}).values() if value in wanted]
		keys = list(dict.fromkeys(key_of(name) for name in names))
		rows = [(key, party, count) for key in keys for party, count in by_key.get(key, ())]
		return [(*row, len(rows)) for row in rows]

	uf = refresh_reader.UnionFind(pre.class_count)
	budget = refresh_reader.DriverBudget()
	schema = SCHEMA
	with (
		patch.object(refresh_reader, "NAME_CHUNK", chunk),
		patch.object(
			refresh_reader, "_fetch_name_keys", lambda schema, names: [(n, key_of(n)) for n in names]
		),
		patch.object(refresh_reader, "_fetch_schedule", lambda handover, names: []),
		patch.object(refresh_reader, "_bit_of", bitmap_hits)
		if bitmap_hits
		else patch.object(refresh_reader, "_salt", refresh_reader._salt),
	):
		routing = refresh_reader._routing(
			handover,
			schema,
			pre.party_map,
			uf,
			pre.class_count,
			FakeDB(source),
			lambda: None,
			budget,
			b"s" * 16,
		)
	return pre, uf, routing, budget


class TestRoutingBatches(TestCase):
	"""T-R2-7: routing in batches gives rev 8's unions and exact weights, whatever the batch and the bitmap."""

	def weights(self, routing):
		return list(routing.route_weight)

	def test_one_key_with_two_in_d_spellings_counts_once_in_every_chunk_size(self):
		classes = [["P"]]
		results = []
		for chunk in (500, 1):
			_, _, routing, _ = route(classes, ["INV-1", "inv-1"], {"INV-1": [("P", 3)]}, chunk=chunk)
			results.append(
				(self.weights(routing), routing.stats["routing_keys"], routing.stats["routing_keys_repeated"])
			)
		self.assertEqual(results[0][0], [3])
		self.assertEqual(results[0], results[1])
		self.assertEqual(results[0][2], 1)

	def test_a_bitmap_of_one_bit_puts_every_key_in_the_repeat_set_and_the_weights_stay_exact(self):
		classes = [["P"], ["Q"], ["R"]]
		rows = {"A-1": [("P", 2)], "B-1": [("Q", 5)], "C-1": [("R", 7)]}
		_, _, plain, _ = route(classes, list(rows), rows)
		_, _, hit, _ = route(classes, list(rows), rows, bitmap_hits=lambda salt, key: 0, chunk=1)
		self.assertEqual(self.weights(plain), [2, 5, 7])
		self.assertEqual(self.weights(hit), [2, 5, 7])

	def test_a_chain_of_returns_joins_all_three_parties_in_any_chunk_size(self):
		"""N-3: Y returns X and X returns A: X is in two groups; a name in two groups joins both."""
		classes = [["p1"], ["p2"], ["p3"]]
		rows = {"A": [("p1", 1)], "X": [("p2", 1)], "Y": [("p3", 1)]}
		for chunk in (500, 1, 2):
			_, uf, _, _ = route(classes, ["A"], rows, return_entries={"X": "A", "Y": "X"}, chunk=chunk)
			with self.subTest(chunk=chunk):
				self.assertEqual({uf.find(0), uf.find(1), uf.find(2)}, {0})

	def test_a_group_only_spelling_in_batch_one_and_the_in_d_spelling_in_batch_two_weigh_like_one_batch(self):
		classes = [["P"], ["Q"]]
		rows = {"A-1": [("P", 4)]}
		entries = {"A-1": "orig"}
		_, _, one, _ = route(classes, ["a-1", "orig"], rows, return_entries=entries, chunk=500)
		_, _, two, _ = route(classes, ["a-1", "orig"], rows, return_entries=entries, chunk=1)
		self.assertEqual(self.weights(one), [4, 0])
		self.assertEqual(self.weights(two), self.weights(one))

	def test_one_name_paid_by_five_thousand_parties_keeps_chunk_memory_small_and_unions_them_all(self):
		parties = [f"party-{n:05d}" for n in range(5_000)]
		classes = [[party] for party in parties]
		rows = {"BIG-1": [(party, 1) for party in parties]}
		gc.collect()
		tracemalloc.start()
		base = tracemalloc.get_traced_memory()[0]
		tracemalloc.reset_peak()
		pre, uf, routing, budget = route(classes, ["BIG-1"], rows)
		peak = tracemalloc.get_traced_memory()[1] - base
		tracemalloc.stop()
		self.assertEqual(len({uf.find(cid) for cid in range(5_000)}), 1)
		self.assertEqual(routing.route_weight[0], 5_000)
		self.assertLess(peak, refresh_reader.CHUNK_ALLOWANCE + 2 * MIB + 5_000 * 120)
		self.assertLess(budget.peak, refresh_reader.DRIVER_MAX_BYTES)

	def test_u1_and_the_routing_union_join_every_class_of_a_multi_account_name(self):
		classes = [["p1"], ["p2"]]
		rows = {"M-1": [("p1", 1), ("p2", 1)]}
		_, uf, _, _ = route(classes, ["M-1"], rows, multi=["M-1"])
		self.assertEqual(uf.find(0), uf.find(1))


# ------------------------------------------------------------------------------ the budget (R2-c)


def synthetic_run(parties, *, cap=None):
	shape = Synthetic(parties, parties, parties, 140, 0.5, 40)
	handover = handover_for(
		p1_control(parties, parties, 140), discovery=shape.discovery(), return_entries=shape.return_entries()
	)
	schema = refresh_reader.Schema(
		party_length=140, name_length=40, collation="utf8mb4_unicode_ci", max_sort_length=1024
	)
	budget = refresh_reader.DriverBudget()
	from contextlib import ExitStack

	with ExitStack() as stack:
		for each in shape.patches():
			stack.enter_context(each)
		pre = refresh_reader.prepass(
			handover, schema, db=FakeDB(shape.source), check=lambda: None, floor=0, budget=budget
		)
		total = sum(comp.weight for comp in pre.components())
		refresh_reader._plan(
			pre, refresh_reader.Options(capacity_lines=max(1, total // 3)), 0, 1 << 40, budget
		)
	return pre, budget


class TestBudgetSteps(TestCase):
	"""T-R2-9 (c-f): routing before the list, the computed refusal point, planning, `names` by `getsizeof`."""

	def test_routing_refuses_before_the_name_list_is_built(self):
		shape = Synthetic(2_000, 20_000, 2_000, 40, 0.1, 20)
		handover = handover_for(p1_control(2_000, 2_000, 40), discovery=shape.discovery())
		schema = refresh_reader.Schema(
			party_length=40, name_length=40, collation="utf8mb4_unicode_ci", max_sort_length=1024
		)
		pre = prepass_of([["x"]])[1]
		with (
			patch.object(refresh_reader, "DRIVER_MAX_BYTES", 100_000),
			patch.object(refresh_reader.itertools, "chain", side_effect=AssertionError("the list was built")),
			self.assertRaises(ReaderFallback) as raised,
		):
			refresh_reader._routing(
				handover,
				schema,
				pre.party_map,
				refresh_reader.UnionFind(1),
				1,
				FakeDB(lambda q, v: []),
				lambda: None,
				refresh_reader.DriverBudget(),
				b"s" * 16,
			)
		self.assertEqual(raised.exception.detail, ("driver_bytes", "routing"))

	def test_names_are_charged_by_getsizeof_at_one_point_nine_sets_per_name(self):
		n = 20_000
		shape = Synthetic(n, n, n, 40, 0.1, 40)
		first = frozenset(shape.invoice(i) for i in range(n))
		second = frozenset(shape.invoice(i) for i in range(int(0.9 * n)))
		sets = SimpleNamespace(
			open=first,
			due_in_window=second,
			fx=frozenset(),
			multi=frozenset(),
			orphans=frozenset(),
			returns=frozenset(),
			generic_types=(),
		)
		total = len(first) + len(second)
		self.assertAlmostEqual(total / n, 1.9, places=2)
		gc.collect()
		tracemalloc.start()
		base = tracemalloc.get_traced_memory()[0]
		tracemalloc.reset_peak()
		names = [*refresh_reader.itertools.chain(first, second)]
		names.sort()
		kept = 0
		for name in names:
			if kept == 0 or name != names[kept - 1]:
				names[kept] = name
				kept += 1
		del names[kept:]
		peak = tracemalloc.get_traced_memory()[1] - base
		tracemalloc.stop()
		self.assertLessEqual(peak, total * refresh_reader.ROUTING_LIST_BYTES)
		# and the charge the routing step keeps is the real size of the list
		handover = handover_for(p1_control(n, n, 40), discovery=sets)
		budget = refresh_reader.DriverBudget()
		pre = prepass_of([["x"]])[1]
		with (
			patch.object(
				refresh_reader,
				"_fetch_name_keys",
				lambda schema, chunk: [(c, shape.key(shape.number(c))) for c in chunk],
			),
			patch.object(refresh_reader, "_fetch_schedule", lambda h, chunk: []),
		):
			routing = refresh_reader._routing(
				handover,
				SCHEMA,
				pre.party_map,
				refresh_reader.UnionFind(1),
				1,
				FakeDB(lambda q, v: []),
				lambda: None,
				budget,
				b"s" * 16,
			)
		self.assertEqual(budget._charged["names"], sys.getsizeof(routing.names))
		self.assertEqual(len(routing.names), n)

	def test_every_steps_checked_figure_covers_its_traced_peak_and_is_not_far_above_it(self):
		"""T-R2-9 (a): P1, U3', routing, planning and sampling, at two sizes (the harness gates the big ones)."""
		from contextlib import ExitStack

		for parties in (30_000, 60_000):
			shape = Synthetic(parties, parties, parties, 140, 0.5, 40)
			handover = handover_for(
				p1_control(parties, parties, 140),
				discovery=shape.discovery(),
				return_entries=shape.return_entries(),
			)
			schema = refresh_reader.Schema(
				party_length=140, name_length=40, collation="utf8mb4_unicode_ci", max_sort_length=1024
			)
			db = FakeDB(shape.source)
			budget = refresh_reader.DriverBudget()
			peaks: dict = {}
			marks: dict = {}

			def begin(step, marks=marks):
				# every step is measured from the state before the pre-pass: the budget holds all retained state too
				tracemalloc.reset_peak()
				marks[step] = marks["base"]

			def end(step, marks=marks, peaks=peaks):
				peaks[step] = tracemalloc.get_traced_memory()[1] - marks[step]

			real = {
				name: getattr(refresh_reader, name)
				for name in ("_read_p1", "_union_casefold", "_union_name_strings", "_routing")
			}

			def p1(*args, real=real, begin=begin):
				begin("p1")
				return real["_read_p1"](*args)

			def fold(*args, real=real, end=end):
				result = real["_union_casefold"](*args)
				end("p1")
				return result

			def wrap(name, step, real=real, begin=begin, end=end):
				def inner(*args):
					begin(step)
					try:
						return real[name](*args)
					finally:
						end(step)

				return inner

			gc.collect()
			with ExitStack() as stack:
				for each in shape.patches():
					stack.enter_context(each)
				stack.enter_context(patch.object(refresh_reader, "_read_p1", p1))
				stack.enter_context(patch.object(refresh_reader, "_union_casefold", fold))
				stack.enter_context(
					patch.object(refresh_reader, "_union_name_strings", wrap("_union_name_strings", "u3"))
				)
				stack.enter_context(patch.object(refresh_reader, "_routing", wrap("_routing", "routing")))
				party_files = cache_spill.LineFiles(0)
				stack.callback(party_files.close)
				tracemalloc.start()
				marks["base"] = tracemalloc.get_traced_memory()[0]
				try:
					pre = refresh_reader.prepass(
						handover, schema, db=db, floor=0, budget=budget, party_files=party_files
					)
					total = sum(comp.weight for comp in pre.components())
					begin("planning")
					plan = refresh_reader._plan(
						pre, refresh_reader.Options(capacity_lines=max(1, total // 3)), 0, 1 << 40, budget
					)
					end("planning")
					begin("sample")
					refresh_reader.sample_plan(handover, pre, plan, party_files, budget=budget)
					end("sample")
				finally:
					tracemalloc.stop()
			allowances = {
				"p1": refresh_reader.STREAM_ALLOWANCE,
				"u3": refresh_reader.STREAM_ALLOWANCE + refresh_reader.CHUNK_ALLOWANCE,
				"routing": refresh_reader.CHUNK_ALLOWANCE + refresh_reader.STREAM_ALLOWANCE,
				"planning": refresh_reader.SAMPLE_MAX_BYTES,
				"sample": refresh_reader.STREAM_ALLOWANCE,
			}
			for step, traced in peaks.items():
				figure = budget.by_phase[step]
				with self.subTest(parties=parties, step=step):
					self.assertGreaterEqual(figure, traced)
					self.assertLessEqual(figure, 1.25 * traced + allowances[step])

	def test_the_refusal_point_of_the_s_a_shape_is_beyond_550k_names_and_has_a_binding_phase(self):
		"""T-R2-9 (d): the checked figures are linear in the names; the cap is reached beyond 550k."""
		small, big = 10_000, 20_000
		figures = {}
		for size in (small, big):
			_, budget = synthetic_run(size)
			figures[size] = budget.by_phase
		points = {}
		for phase in figures[small]:
			slope = (figures[big][phase] - figures[small][phase]) / (big - small)
			base = figures[small][phase] - slope * small
			points[phase] = (refresh_reader.DRIVER_MAX_BYTES - base) / slope
		binding = min(points, key=points.get)
		self.assertGreaterEqual(points[binding], 550_000, (binding, points))
		self.assertIn(binding, ("p1", "routing", "planning"))
		print(
			f"\nT-R2-9(d) computed refusal points (names): { {k: int(v) for k, v in points.items()} }, binding {binding}"
		)

	def test_the_planning_figure_covers_the_ffd_pass_and_the_bucket_plan_build_at_100k_components(self):
		pre = fake_prepass([1 + n % 7 for n in range(100_000)])
		gc.collect()
		budget = refresh_reader.DriverBudget()
		tracemalloc.start()
		base = tracemalloc.get_traced_memory()[0]
		tracemalloc.reset_peak()
		bucket_of_root = refresh_reader.plan_capacity(pre, 2_000, budget=budget)
		ffd_peak = tracemalloc.get_traced_memory()[1] - base
		ffd_figure = budget.by_phase["planning"]
		tracemalloc.reset_peak()
		base = tracemalloc.get_traced_memory()[0]
		refresh_reader._bucket_plan(pre, bucket_of_root)
		plan_peak = tracemalloc.get_traced_memory()[1] - base
		tracemalloc.stop()
		self.assertGreaterEqual(ffd_figure, ffd_peak)
		buckets = max(bucket_of_root) + 1
		self.assertGreaterEqual(refresh_reader._plan_array_bytes(pre, buckets), plan_peak)


class TestPartySample(TestCase):
	"""The oracle samples named parties from P1's private file, without another query."""

	def case(self, classes, buckets=1):
		party_files = cache_spill.LineFiles(0)
		self.addCleanup(party_files.close)
		handover, pre, _ = prepass_of(classes, party_files=party_files)
		plan = refresh_reader._bucket_plan(pre, refresh_reader.plan_balanced(pre, buckets))
		return handover, pre, plan, party_files

	def test_p1_writes_each_exact_nonempty_string_once_and_sampling_needs_no_query_or_lookup(self):
		handover, pre, plan, files = self.case(
			[[None], [""], ["Acme", "ACME", "Acme "], ["Other"]], buckets=2
		)
		self.assertCountEqual(
			[party for _, party in files.read("parties")], ["Acme", "ACME", "Acme ", "Other"]
		)
		with (
			patch.object(refresh_reader, "stream", side_effect=AssertionError("a statement ran")),
			patch.object(refresh_reader.PartyMap, "class_of", side_effect=AssertionError("a lookup ran")),
		):
			sample, stats = refresh_reader.sample_plan(handover, pre, plan, files)
		self.assertEqual(stats["sample_outcome"], "ok")
		self.assertEqual(sample.parties_total, 5)
		self.assertEqual(
			{component.parties for component in sample.components}, {("ACME", "Acme", "Acme "), ("Other",)}
		)

	def test_a_small_byte_cap_drops_the_components_above_their_share_and_keeps_the_others(self):
		case = self.case([["a" * 5], ["b" * 3_000], ["c" * 5]], buckets=3)
		with patch.object(refresh_reader, "SAMPLE_MAX_BYTES", 3 * 500):
			sample, stats = refresh_reader.sample_plan(*case)
		self.assertEqual(stats["sample_outcome"], "components_dropped")
		self.assertEqual(stats["components_dropped"], 1)
		self.assertEqual(sorted(party for c in sample.components for party in c.parties), ["a" * 5, "c" * 5])

	def test_every_component_dropped_gives_no_sample_and_the_empty_outcome(self):
		case = self.case([["a" * 200], ["b" * 200]], buckets=2)
		with patch.object(refresh_reader, "SAMPLE_MAX_BYTES", 10):
			sample, stats = refresh_reader.sample_plan(*case)
		self.assertIsNone(sample)
		self.assertEqual(stats["sample_outcome"], "empty")

	def test_an_empty_side_has_no_sample(self):
		sample, stats = refresh_reader.sample_plan(*self.case([]))
		self.assertIsNone(sample)
		self.assertEqual(stats["sample_outcome"], "empty")

	def test_the_sample_is_the_same_for_the_same_data_whatever_the_file_order(self):
		handover, pre, plan, files = self.case([[f"party-{n:02d}"] for n in range(40)], buckets=4)
		first, _ = refresh_reader.sample_plan(handover, pre, plan, files)
		reverse = cache_spill.LineFiles(0)
		self.addCleanup(reverse.close)
		for row in reversed(list(files.read("parties"))):
			reverse.add("parties", row)
		again, _ = refresh_reader.sample_plan(handover, pre, plan, reverse)
		self.assertEqual(first, again)

	def test_a_deadline_before_or_during_the_file_read_propagates(self):
		case = self.case([["a"], ["b"]])
		for before_read in (False, True):
			with self.subTest(before_read=before_read):
				check = Mock(
					side_effect=[ReaderFallback("deadline")]
					if before_read
					else [None, ReaderFallback("deadline")]
				)
				with (
					patch.object(refresh_reader, "CLOCK_EVERY_ROWS", 1),
					self.assertRaises(ReaderFallback) as raised,
				):
					refresh_reader.sample_plan(*case, check=check)
				self.assertEqual(raised.exception.reason, "deadline")
				self.assertEqual(check.call_count, 1 if before_read else 2)


# --------------------------------------------------------------------------------------- the plan (R2-c)


class TestBucketPlanInvariants(TestCase):
	"""T-R2-11: every root in one bin, every class a bucket, the pair sums equal P1's, the early refusals."""

	def test_a_partition_that_leaves_a_root_out_is_a_bucket_plan_error(self):
		pre = fake_prepass([3, 2, 1])
		with self.assertRaises(ReaderFallback) as raised:
			refresh_reader._bucket_plan(pre, refresh_reader._roots_to_array(pre, [[0, 1]]))
		self.assertEqual(raised.exception.detail, ("bucket_plan",))

	def test_a_root_in_two_bins_is_a_bucket_plan_error(self):
		pre = fake_prepass([3, 2, 1])
		with self.assertRaises(ReaderFallback) as raised:
			refresh_reader._roots_to_array(pre, [[0, 1], [1, 2]])
		self.assertEqual(raised.exception.detail, ("bucket_plan",))

	def test_balanced_with_more_buckets_than_roots_gives_contiguous_indices(self):
		pre = fake_prepass([3, 2])
		plan = refresh_reader._bucket_plan(pre, refresh_reader.plan_balanced(pre, 9))
		self.assertEqual(plan.count, 2)
		self.assertEqual(sorted(set(plan.bucket_of_class)), [0, 1])
		self.assertEqual(len(plan.weights), 2)

	def test_an_empty_side_is_one_empty_bucket(self):
		pre = fake_prepass([])
		plan = refresh_reader._bucket_plan(pre, refresh_reader.plan_balanced(pre, 3))
		self.assertEqual((plan.count, list(plan.weights)), (1, [0]))

	def test_the_pair_sums_of_the_buckets_equal_p1s_and_a_missing_pair_row_is_refused(self):
		pre = fake_prepass([3, 2, 1])
		plan = refresh_reader._bucket_plan(pre, refresh_reader.plan_balanced(pre, 2))
		self.assertEqual(sum(plan.control(b).pairs[("Payment Entry", None)] for b in range(plan.count)), 6)
		# tamper: the pair rows of one class are gone (R2-n15)
		for cut in range(pre.pair_cid.buffer_info()[1]):
			keep = [at for at in range(len(pre.pair_cid)) if at != cut]
			tampered = dataclasses.replace(
				pre,
				pair_cid=array("I", (pre.pair_cid[at] for at in keep)),
				pair_id=array("H", (pre.pair_id[at] for at in keep)),
				pair_count=array("I", (pre.pair_count[at] for at in keep)),
			)
			with self.subTest(cut=cut), self.assertRaises(ReaderFallback) as raised:
				refresh_reader._bucket_plan(tampered, refresh_reader.plan_balanced(tampered, 2))
			self.assertEqual(raised.exception.detail, ("bucket_plan",))

	def test_a_class_whose_final_flush_never_ran_leaves_the_sums_short(self):
		"""R2-n19: P1's last class flush missing is caught by the sum, not by the P1 control (that one counts globally)."""
		rows = [
			("a", b"1", "Sales Invoice", "Sales Invoice", "1.00", 2),
			("b", b"2", "Sales Invoice", "Sales Invoice", "1.00", 3),
		]
		control = LedgerControl(Decimal("2.00"), {("Sales Invoice", "Sales Invoice"): 5})
		p1, _ = run_p1(lambda: iter(rows), control)
		self.assertEqual(list(p1.pair_cid), [0, 1])
		self.assertEqual(sum(p1.pair_count), 5)

	def test_the_plan_arrays_are_charged_to_the_budget_while_they_live(self):
		"""R2-n20: the arrays of the plan stay alive through sampling and the buckets: the budget holds them."""
		_, pre, _ = prepass_of([[f"party-{n:03d}"] for n in range(300)])
		budget = refresh_reader.DriverBudget()
		before = budget.held()
		plan = refresh_reader._plan(pre, refresh_reader.Options(force_count=3), 0, 1 << 40, budget)
		self.assertGreaterEqual(
			budget.held() - before, plan.bucket_of_class.itemsize * len(plan.bucket_of_class)
		)

	def test_a_capacity_of_zero_with_weight_is_component_too_large_never_a_division_error(self):
		with self.assertRaises(ReaderFallback) as raised:
			refresh_reader.plan_capacity(fake_prepass([4, 1]), 0)
		self.assertEqual(raised.exception.detail, ("component_too_large",))
		self.assertEqual(refresh_reader.plan_capacity(fake_prepass([0, 0]), 0)[0], 0)

	def test_too_many_buckets_is_refused_before_the_ffd_loop(self):
		pre = fake_prepass([1] * 70_000)
		with (
			patch.object(refresh_reader, "MAX_BUCKETS", 1_000),
			patch.object(refresh_reader, "_order", side_effect=AssertionError("the FFD ran")),
			self.assertRaises(ReaderFallback) as raised,
		):
			refresh_reader.plan_capacity(pre, 1)
		self.assertEqual(raised.exception.detail, ("bucket_count",))

	def test_a_weight_above_the_sort_key_range_is_driver_weight(self):
		pre = fake_prepass([1])
		pre.weight[0] = refresh_reader.W_MAX + 1
		with self.assertRaises(ReaderFallback) as raised:
			refresh_reader.plan_capacity(pre, 1 << 50)
		self.assertEqual(raised.exception.detail, ("driver_weight",))


class TestBucketTotalNotRead(DbCase):
	"""T-R2-8: no bucket-mode path reads a bucket's ledger-control total (the global control keeps its own check)."""

	def test_a_total_that_raises_on_read_changes_nothing(self):
		class Unreadable:
			def __init__(self, pairs):
				self.pairs = pairs

			@property
			def total(self):
				raise AssertionError("the bucket total was read")

		with bucket_case() as case:
			case.plan_named_cases()
			reference = case.reference().checksum
			real = refresh_reader.BucketPlan.control
			with patch.object(
				refresh_reader.BucketPlan,
				"control",
				lambda self, bucket: Unreadable(real(self, bucket).pairs),
			):
				checksum, _ = case.bucketed(refresh_reader.Options(force_count=3, check_memory=False))
			self.assertEqual(checksum, reference)


class TestRefusalsAndMisses(DbCase):
	"""T-R2-3 (Phase G and the bucket read), D-R2-12 (the refusal log line)."""

	def test_a_party_the_map_does_not_know_stops_a_bucket_read_with_the_class_map_refusal(self):
		with bucket_case() as case:
			case.basic()
			case.generics()
			case.sync()
			refusal = ReaderFallback("reader_error", ("class_map",))
			with (
				patch.object(refresh_reader, "phase_g"),
				patch.object(refresh_reader.BucketPlan, "bucket_of_party", side_effect=refusal),
				self.assertRaises(ReaderFallback) as raised,
			):
				case.bucketed(refresh_reader.Options(force_count=2, check_memory=False))
			self.assertEqual(raised.exception.detail, ("class_map",))

	def test_a_budget_refusal_logs_one_line_with_integers_and_fixed_words_only(self):
		handover, schema = SimpleNamespace(), None
		with bucket_case() as case:
			case.basic()
			case.sync()
			with cache_refresh.refresh_caps(case.clock):
				handover = case.handover()
				schema = refresh_reader.read_schema(case.side)
				with (
					patch.object(refresh_reader, "DRIVER_MAX_BYTES", 1),
					patch.object(refresh_reader.frappe, "logger") as logger,
					self.assertRaises(ReaderFallback) as raised,
				):
					refresh_reader.prepass(handover, schema)
			self.assertEqual(raised.exception.detail[0], "driver_bytes")
			lines = [call.args for call in logger.return_value.info.call_args_list]
			(line,) = [args for args in lines if args[0].startswith("cache_refresh driver_refused")]
			self.assertEqual(
				line[0], "cache_refresh driver_refused digest=%s side=%s phase=%s checked_mib=%s"
			)
			self.assertEqual(line[3], "p1")
			self.assertIsInstance(line[4], int)
			for needle in (handover.company, *case.parties.values()):
				self.assertNotIn(needle, repr(line))


class TestNullClass(DbCase):
	"""R2-NP: the party-less lines are one class in the party map and the plan; one bucket holds them all."""

	def test_the_null_class_is_class_zero_a_class_of_its_own_and_none_finds_it(self):
		_, pre, _ = prepass_of([[None], ["a"], ["b"]])
		self.assertEqual((pre.null_class, pre.class_of(None), pre.stats["null_class"]), (0, 0, 1))
		self.assertNotEqual(pre.class_of("a"), pre.class_of(None))
		self.assertEqual(pre.class_count, 3)
		self.assertEqual(pre.party_count, 2)

	def test_every_party_less_lookup_gives_one_bucket_whatever_the_number_of_buckets(self):
		_, pre, _ = prepass_of([[None], ["a"], ["b"], ["c"]])
		for count in (1, 2, 3, 4):
			plan = refresh_reader._bucket_plan(pre, refresh_reader.plan_balanced(pre, count))
			self.assertEqual(len({plan.bucket_of_party(None) for _ in range(50)}), 1, count)

	def test_the_generic_lines_without_a_party_go_to_one_bucket_file(self):
		with bucket_case() as case:
			case.basic()
			for index in range(20):
				case.generic(f"Null{index}", None, -1 - index)
			case.sync()
			_, schema, pre = self.prepass(case)
			self.assertEqual(pre.null_class, 0)
			with cache_refresh.refresh_caps(case.clock):
				handover = case.handover()
				plan = refresh_reader._bucket_plan(pre, refresh_reader.plan_balanced(pre, 2))
				files = cache_spill.LineFiles(0)
				self.addCleanup(files.close)
				refresh_reader.phase_g(handover, pre, plan, files, frappe.db, lambda: None)
			party_at = tuple(term.alias or term.name for term in handover.query._selects).index("party")
			holders = set()
			for key in list(files.files):
				for row in files.read(key):
					if row[party_at] is None:
						holders.add(key[0])
			self.assertTrue(holders)
			self.assertEqual(len(holders), 1, holders)

	def test_a_side_with_party_less_lines_builds_its_pre_pass_and_its_plan(self):
		"""The planner assigns the null class to a bucket and preserves its type-pair counts."""
		with bucket_case() as case:
			case.basic()
			case.generic("NullP", None, -4)
			case.generic("NullQ", None, 3)
			case.sync()
			handover, schema, pre = self.prepass(case)
			self.assertEqual(pre.null_class, 0)
			plan = refresh_reader._bucket_plan(pre, refresh_reader.plan_balanced(pre, 2))
			self.assertEqual(plan.bucket_of_party(None), plan.bucket_of_class[0])
			self.assertEqual(pre.p1_pairs, handover.control.pairs)

	def test_a_side_with_party_less_lines_builds_in_buckets_with_the_null_class_in_one_bucket(self):
		"""An open row with no party marks both passes incomplete, even with a settled row in the same class."""
		with bucket_case() as case:
			case.basic()
			case.generic("NullP", None, -4)
			case.generic("NullQ", None, 3)
			settled = case.fx.missing_party_case(case.side, "settled", alone=True)
			case.sync()
			frappe.db.set_value(case.invoice_type, settled.missing, "outstanding_amount", 100)
			reference = case.reference()
			self.assertIn("filtered_obligations", reference.build.payload["scope_reasons"])
			options = refresh_reader.Options(
				partition=lambda pre: [
					[comp.root for comp in pre.components() if comp.root == pre.null_class],
					[comp.root for comp in pre.components() if comp.root != pre.null_class],
				],
				check_memory=False,
			)
			checksum, merged = case.bucketed(options, production=True)
			self.assertEqual(checksum, reference.checksum)
			self.assertEqual(merged.stats["bucket_count"], 2)
			self.assertEqual(merged.stats["null_class"], 1)
