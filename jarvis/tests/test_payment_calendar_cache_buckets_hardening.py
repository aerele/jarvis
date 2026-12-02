"""Payment Calendar S4 B5, review cycle 1 (B5-R1): parameterised statements, the old schema, scale, spill limits,
the hint bound, the free night slot and the other fixes of that wave.

Nothing here commits. Run ONLY on the test site:
    bench --site test_jarvis run-tests --module jarvis.tests.test_payment_calendar_cache_buckets_hardening
"""

import dataclasses
import errno
import os
import stat
from datetime import date
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch

import frappe

from jarvis.payment_calendar import (
	cache,
	cache_alerts,
	cache_refresh,
	cache_spill,
	cache_state,
	cache_status,
	cache_store,
	refresh_reader,
)
from jarvis.payment_calendar.builtin_reader import LedgerControl
from jarvis.payment_calendar.errors import ReaderFallback
from jarvis.tests.payment_calendar_bucket_fixtures import bucket_case
from jarvis.tests.payment_calendar_fixtures import require_calendar_test_site
from jarvis.tests.payment_calendar_prepass_fakes import fake_prepass, prepass_of

HOSTILE_COMPANY = "x\\' OR 1=1 -- "
HOSTILE_ACCOUNTS = [
	"a\\",
	"b'",
	"c\\' UNION SELECT name FROM `tabUser` -- ",
	"100%",
	"%s",
	"d%(x)s",
	"tail\\",
]
# names of parties and vouchers that reach the IN lists of the chunked statements
HOSTILE_NAMES = ["O'Brien\\", "100%", "%s", "x%(param1)s", "tail\\", "q'; DROP TABLE `tabUser` -- "]
SCHEMA = refresh_reader.Schema(party_length=140, name_length=140, collation="utf8mb4_unicode_ci")


def hostile_handover():
	return SimpleNamespace(
		company=HOSTILE_COMPANY,
		side="Receivable",
		side_accounts=list(HOSTILE_ACCOUNTS),
		anchor=date(2026, 11, 30),
		invoice_type="Sales Invoice",
		control=LedgerControl(0, {}),
		discovery=SimpleNamespace(invoices=lambda: frozenset(), multi=frozenset(), generic_types=()),
		return_entries={},
	)


def assert_no_name(test, text, values=None):
	for needle in (
		HOSTILE_COMPANY,
		"OR 1=1",
		"UNION SELECT",
		"a\\",
		"b'",
		"100%",
		"d%(x)s",
		"tail\\",
		"DROP TABLE",
	):
		test.assertNotIn(needle, text, text[:200])
	if values is not None:
		flat = {str(value) for value in values.values()}
		test.assertIn(HOSTILE_COMPANY, flat)


class TestStatementsAreParameterised(TestCase):
	"""B1: the company and the accounts are query parameters in every statement of the pre-pass and of Phase G."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		require_calendar_test_site()

	def captured(self, call):
		seen = []
		real = frappe.db.sql

		def spy(query, values=None, *args, **kwargs):
			seen.append((str(query), values))
			return real(query, values, *args, **kwargs)

		with patch.object(frappe.db, "sql", spy):
			call()
		return seen

	def test_p1_text_holds_no_name_and_runs_against_the_database(self):
		text, values = refresh_reader._p1_query(hostile_handover(), SCHEMA)
		assert_no_name(self, text, values)
		self.assertEqual(frappe.db.sql(text, values), ())

	def built(self, handover, names):
		"""The windowed and streamed statements of the pre-pass as `(text, values)`: they are built, never inlined."""
		return [
			refresh_reader._u3_candidates_query(handover, SCHEMA),
			*(
				refresh_reader._u3_classes_query(handover, SCHEMA, column, names)
				for column in ("voucher_no", "against_voucher_no")
			),
			refresh_reader._against_query(handover, SCHEMA, names),
		]

	def test_u3_candidates_and_the_class_reads_hold_no_name(self):
		handover = hostile_handover()
		seen = self.built(handover, ["n1", "n2"])
		seen += self.captured(lambda: refresh_reader._population(handover, SCHEMA, ["n1"], lambda: None))
		seen += self.captured(lambda: refresh_reader._fetch_schedule(handover, ["n1"]))
		self.assertGreaterEqual(len(seen), 7)
		for text, values in seen:
			assert_no_name(self, text)
		ledger = [values for text, values in seen if "tabPayment Ledger Entry" in text]
		self.assertTrue(all(HOSTILE_COMPANY in {str(v) for v in values.values()} for values in ledger))

	def test_percent_signs_and_hostile_names_in_the_chunk_lists_are_values_too(self):
		"""S-6: `%`, `%s`, `%(param1)s`, a trailing backslash and a quote in the party and voucher lists."""
		handover = hostile_handover()
		seen = self.built(handover, HOSTILE_NAMES)
		seen += self.captured(
			lambda: refresh_reader._population(handover, SCHEMA, HOSTILE_NAMES, lambda: None)
		)
		seen += self.captured(lambda: refresh_reader._fetch_name_keys(SCHEMA, HOSTILE_NAMES))
		seen += self.captured(lambda: refresh_reader._fetch_schedule(handover, HOSTILE_NAMES))
		self.assertGreaterEqual(len(seen), 5)
		for text, values in seen:
			assert_no_name(self, text)
			# `%s` and `%(param1)s` are the placeholders themselves: only the other names can be tested in the text
			for name in (n for n in HOSTILE_NAMES if "%s" not in n and "%(" not in n):
				self.assertNotIn(name, text)
		flat = [
			set(map(str, values.values() if isinstance(values, dict) else values))
			for _, values in seen
			if values
		]
		self.assertTrue(any(set(HOSTILE_NAMES) <= each for each in flat))

	def test_hostile_accounts_next_to_real_ones_change_no_row_of_the_statement(self):
		"""S-6: the benign twin. The real accounts plus hostile ones return exactly what the real accounts return."""
		with bucket_case() as case:
			case.basic()
			case.generics()
			case.sync()
			with cache_refresh.refresh_caps(case.clock):
				handover = case.handover()
				schema = refresh_reader.read_schema(case.side)
				twin = SimpleNamespace(
					**{**vars(handover), "side_accounts": [*handover.side_accounts, *HOSTILE_ACCOUNTS]}
				)
				self.assertTrue(frappe.db.sql(*refresh_reader._p1_query(handover, schema)))
				for build in (
					lambda h: sorted(map(repr, frappe.db.sql(*refresh_reader._p1_query(h, schema)))),
					lambda h: sorted(
						map(repr, frappe.db.sql(*refresh_reader._u3_candidates_query(h, schema)))
					),
					lambda h: sorted(
						map(
							repr,
							frappe.db.sql(*refresh_reader._against_query(h, schema, [*HOSTILE_NAMES, "x"])),
						)
					),
				):
					self.assertEqual(build(handover), build(twin))

	def test_phase_g_holds_no_name(self):
		with bucket_case() as case:
			case.basic()
			case.generics()
			case.sync()
			streams = []
			real = refresh_reader.stream

			def spy(db, query, values, sink, expected):
				streams.append((query, values))
				return real(db, query, values, sink, expected)

			with cache_refresh.refresh_caps(case.clock):
				handover = case.handover()
				schema = refresh_reader.read_schema(case.side)
				pre = refresh_reader.prepass(handover, schema)
				files = cache_spill.LineFiles(0)
				self.addCleanup(files.close)
				plan = refresh_reader._bucket_plan(pre, refresh_reader.plan_balanced(pre, 1))
				with patch.object(refresh_reader, "stream", spy):
					refresh_reader.phase_g(handover, pre, plan, files, frappe.db, lambda: None)
			self.assertTrue(streams)
			for text, values in streams:
				self.assertNotIn(handover.company, text)
				self.assertIn(handover.company, {str(v) for v in (values or {}).values()})

	def test_a_company_and_accounts_with_a_backslash_and_a_quote_run_the_whole_prepass_statements(self):
		"""The statements run on the server with the hostile values: no syntax error, no row."""
		handover = hostile_handover()
		for text, values in self.built(handover, ["n1"]):
			self.assertEqual(frappe.db.sql(text, values), ())


class TestOldSchema(TestCase):
	"""M2: with the code ahead of the migrate, flag 0 neither writes nor reads the bucket columns."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		require_calendar_test_site()

	def statements(self, call):
		seen = []
		real = frappe.db.sql

		def spy(query, *args, **kwargs):
			seen.append(str(query))
			return real(query, *args, **kwargs)

		with patch.object(frappe.db, "sql", spy):
			call()
		return seen

	def test_status_reads_none_of_the_bucket_columns_before_the_migrate(self):
		with patch.object(cache_store, "bucket_columns_exist", return_value=False):
			seen = self.statements(cache_status.build_status)
		self.assertTrue(seen)
		self.assertFalse([text for text in seen if "build_mode" in text or "bucket_count" in text])

	def test_status_reads_them_after_the_migrate(self):
		with patch.object(cache_store, "bucket_columns_exist", return_value=True):
			seen = self.statements(cache_status.build_status)
		self.assertTrue([text for text in seen if "build_mode" in text])

	def test_the_alerts_evaluation_reads_none_of_them_before_the_migrate(self):
		settings = cache_state.CacheSettings("shadow", (), True)
		with patch.object(cache_store, "bucket_columns_exist", return_value=False):
			seen = self.statements(lambda: cache_alerts.recent_diffs())
			seen += self.statements(lambda: cache_status.size_gates())
		self.assertFalse([text for text in seen if "build_mode" in text])
		self.assertIsNotNone(settings)

	def test_the_column_check_is_asked_of_the_database_not_remembered_by_the_process(self):
		with patch.object(frappe.db, "has_column", return_value=False) as asked:
			self.assertFalse(cache_store.bucket_columns_exist())
		with patch.object(frappe.db, "has_column", return_value=True):
			self.assertTrue(cache_store.bucket_columns_exist())
		asked.assert_called_once_with(cache_store.GENERATION, "build_mode")


class TestPlannerConstants(TestCase):
	"""M1: the planner has its own figure; the flag-0 limits are the ones of develop."""

	def test_the_one_pass_limits_are_as_on_develop(self):
		self.assertEqual(cache_refresh.BYTES_PER_LINE, 3072)
		self.assertEqual(cache_refresh.REFRESH_GENERIC_LINE_CAP, 349_525)
		self.assertEqual(cache_refresh.SINGLE_PASS_LINE_LIMIT, 349_525)

	def test_the_planner_figure_is_pinned_apart(self):
		self.assertEqual(refresh_reader.BUCKET_BYTES_PER_LINE, 3686)
		self.assertNotEqual(refresh_reader.BUCKET_BYTES_PER_LINE, cache_refresh.BYTES_PER_LINE)

	def test_a_side_between_the_new_and_the_old_figure_still_builds_in_one_pass(self):
		# 300,000 generic lines: above 291,302 (what 3686 would give), below 349,525: the estimate does not refuse
		self.assertLessEqual(cache_refresh.estimate_bytes(300_000, 0), cache_refresh.RSS_CAP_MB * 1024 * 1024)
		self.assertGreater(cache_refresh.estimate_bytes(349_526, 0), cache_refresh.RSS_CAP_MB * 1024 * 1024)


class TestRoutedNamesScale(TestCase):
	"""M3: a bucket's routed names are read from its own indices, never by a scan of every name (D-R2-8)."""

	def test_five_thousand_components_and_a_hundred_thousand_names_read_only_the_buckets_own_indices(self):
		"""Counted, not timed: a bucket reads its own names, whatever the number of names of the other buckets."""
		routed = [(f"N{root}-{n}", root) for root in range(5_000) for n in range(20)]
		pre = fake_prepass([1] * 5_000, routed=routed)

		class Counted(list):
			reads = 0

			def __getitem__(self, at):
				type(self).reads += 1
				return super().__getitem__(at)

		pre = dataclasses.replace(pre, names=Counted(pre.names))
		bucket_of_root = refresh_reader.plan_balanced(pre, 5)
		plan = refresh_reader._bucket_plan(pre, bucket_of_root)

		class Scan(list):
			reads = 0

			def __getitem__(self, at):
				type(self).reads += 1
				return super().__getitem__(at)

		scanned = dataclasses.replace(plan, pre=dataclasses.replace(pre, routed_class=Scan(pre.routed_class)))
		names = scanned.routed_names(0)
		self.assertEqual(len(names), 20_000)
		self.assertEqual(Counted.reads, 20_000)  # not 100_000: the other buckets' names are not touched
		self.assertEqual(
			Scan.reads, 0
		)  # and no per-name class is looked up: the bucket's own indices are enough
		self.assertIn("N0-0", names)
		self.assertNotIn("N1-0", names)

	def test_a_bucket_without_routed_names_has_none(self):
		pre = fake_prepass([1, 1], routed=[("only", 0)])
		plan = refresh_reader._bucket_plan(pre, refresh_reader.plan_balanced(pre, 2))
		self.assertEqual(plan.routed_names(plan.bucket_of_class[1]), frozenset())
		self.assertEqual(plan.routed_names(plan.bucket_of_class[0]), frozenset({"only"}))


class TestSpillLimits(TestCase):
	"""M4, S-3, S-5, C-4: open files, buffers, error classes, one disk counter, mode and link count."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		require_calendar_test_site()

	def test_a_line_file_has_a_small_buffer_and_the_row_spill_a_large_one(self):
		sizes = []
		real = os.fdopen

		def spy(descriptor, mode, buffering=-1, **kw):
			sizes.append(buffering)
			return real(descriptor, mode, buffering=buffering, **kw)

		with patch.object(cache_spill.os, "fdopen", spy):
			files = cache_spill.LineFiles(0)
			files.add((0, "x"), (1,))
			spill = cache_spill.RowSpill("Receivable", 0)
		self.addCleanup(files.close)
		self.addCleanup(spill.close)
		self.assertEqual(sizes, [cache_spill.LINE_BUFFER_BYTES, 1024 * 1024])
		self.assertLessEqual(cache_spill.LINE_BUFFER_BYTES * cache_spill.MAX_LINE_FILES, 32 * 1024 * 1024)

	def test_more_open_line_files_than_the_limit_is_history_too_large(self):
		files = cache_spill.LineFiles(0)
		self.addCleanup(files.close)
		with patch.object(cache_spill, "MAX_LINE_FILES", 2):
			files.add((0, "a"), (1,))
			files.add((1, "a"), (1,))
			with self.assertRaises(ReaderFallback) as raised:
				files.add((2, "a"), (1,))
		self.assertEqual(raised.exception.detail, ("bucket_files",))

	def test_the_driver_refuses_before_phase_g_when_buckets_times_types_pass_the_limit(self):
		with bucket_case() as case:
			case.basic()
			case.generics()
			case.sync()
			with (
				patch.object(cache_spill, "MAX_LINE_FILES", 1),
				patch.object(refresh_reader, "phase_g") as phase,
				self.assertRaises(ReaderFallback) as raised,
			):
				case.bucketed(refresh_reader.Options(force_count=4, check_memory=False))
			phase.assert_not_called()
			self.assertEqual(raised.exception.detail, ("bucket_files",))

	def test_open_errors_get_the_right_class(self):
		cases = (
			(errno.EOPNOTSUPP, cache_spill.SpillUnsupported, "not_buildable:spill_unsupported"),
			(errno.EINVAL, cache_spill.SpillUnsupported, "not_buildable:spill_unsupported"),
			(errno.ENOSPC, cache_spill.SpillNoDisk, "spill_no_disk"),
			(errno.EDQUOT, cache_spill.SpillNoDisk, "spill_no_disk"),
			(errno.EMFILE, cache_spill.SpillTooManyFiles, "history_too_large"),
			(errno.ENFILE, cache_spill.SpillTooManyFiles, "history_too_large"),
		)
		for code, klass, expected in cases:
			with (
				self.subTest(errno.errorcode[code]),
				patch.object(cache_spill.os, "open", side_effect=OSError(code, "x")),
				self.assertRaises(klass) as raised,
			):
				cache_spill.open_unnamed()
			self.assertEqual(cache_refresh.failure_class(raised.exception), expected)

	def test_another_open_error_is_not_called_unsupported(self):
		with (
			patch.object(cache_spill.os, "open", side_effect=PermissionError(errno.EACCES, "x")),
			self.assertRaises(PermissionError),
		):
			cache_spill.open_unnamed()

	def test_one_disk_counter_serves_every_file_of_a_build(self):
		files = cache_spill.LineFiles(10**18)
		self.addCleanup(files.close)
		with patch.object(cache_spill, "CHUNK_BYTES", 400):
			files.add((0, "a"), ("x" * 100,))
			files.add((1, "a"), ("y" * 100,))
			with self.assertRaises(cache_spill.SpillNoDisk):
				files.add((2, "a"), ("z" * 300,))

	def test_a_file_is_mode_0600_and_has_no_link(self):
		spill = cache_spill.RowSpill("Receivable", 0)
		self.addCleanup(spill.close)
		info = os.fstat(spill.file.handle.fileno())
		self.assertEqual(stat.S_IMODE(info.st_mode), 0o600)
		self.assertEqual(info.st_nlink, 0)

	def test_a_truncated_line_file_is_an_error_not_a_short_read(self):
		files = cache_spill.LineFiles(0)
		self.addCleanup(files.close)
		for number in range(5):
			files.add((0, "x"), (number,))
		files.counts[(0, "x")] = 6
		with self.assertRaises(ReaderFallback) as raised:
			list(files.read((0, "x")))
		self.assertEqual(raised.exception.detail, ("line_file_count",))
		files.counts[(0, "x")] = 5
		self.assertEqual(len(list(files.read((0, "x")))), 5)

	def test_the_stop_classes_are_store_stops(self):
		for klass in (cache_spill.SpillNoDisk, cache_spill.SpillUnsupported, cache_spill.SpillTooManyFiles):
			self.assertTrue(issubclass(klass, cache_store.StoreStop))


class TestHintBound(TestCase):
	"""M6: the hint mutes the day refresh and `stale_risk` only while the generation is young enough."""

	def head(self, **fields):
		from jarvis.tests.test_payment_calendar_cache_tick import head

		return head(**fields)

	SETTINGS = cache_state.CacheSettings("shadow", ("Acme",), True)

	def test_a_young_hinted_generation_is_held_and_never_stale(self):
		held = self.head(bucket_hint=True, age_s=cache.HINT_MAX_AGE_S - 1)
		self.assertTrue(cache.hint_holds(held))
		self.assertFalse(cache.stale(held, self.SETTINGS))

	def test_an_old_hinted_generation_is_stale_again(self):
		old = self.head(bucket_hint=True, age_s=cache.HINT_MAX_AGE_S + 1)
		self.assertFalse(cache.hint_holds(old))
		self.assertTrue(cache.stale(old, self.SETTINGS))

	def test_a_hinted_side_with_no_generation_has_no_age_to_bound_the_hint_so_it_is_not_held(self):
		"""N-5: with no age the hint could hold for ever and `stale_risk` (it needs an age) could never fire."""
		bare = self.head(bucket_hint=True, current_generation=None, age_s=None)
		self.assertFalse(cache.hint_holds(bare))
		self.assertTrue(cache.stale(bare, self.SETTINGS))

	def test_stale_risk_comes_back_beyond_the_bound(self):
		def alerts(age):
			return [
				alert.klass
				for alert in cache_alerts.evaluate(
					{("Acme", "Receivable"): self.head(bucket_hint=True, age_s=age)},
					{},
					full_cadence=True,
					diffs=[],
					lane_live=None,
					lane_configured=True,
					tdr_stuck=0,
					pin_drift=0,
					skips={},
				)
			]

		self.assertEqual(alerts(cache.HINT_MAX_AGE_S - 1), [])
		self.assertEqual(alerts(cache.HINT_MAX_AGE_S + 1), ["stale_risk"])

	def test_the_status_calls_a_held_hinted_side_night_pending(self):
		held = self.head(bucket_hint=True, age_s=600, opened_age_s=10)
		self.assertEqual(cache_status._state(held, self.SETTINGS), "night_pending")
		old = self.head(bucket_hint=True, age_s=cache.HINT_MAX_AGE_S + 5, opened_age_s=10)
		self.assertEqual(cache_status._state(old, self.SETTINGS), "due")


class TestDeferralIsVisible(TestCase):
	"""M6: a hinted unit that waits is counted, and a queue that cannot be read is logged by class."""

	SETTINGS = cache_state.CacheSettings("shadow", ("Acme",), True)

	def units(self, busy_slot, in_flight):
		head = SimpleNamespace(bucket_hint=True, age_s=60)
		units = cache._TickUnits()
		units._heads = {("Acme", "Receivable"): head}
		with (
			patch.object(cache_state, "free_night_slot", return_value=not busy_slot),
			patch.object(cache, "unit_in_flight", return_value=in_flight),
			patch.object(cache, "count_skip") as counted,
		):
			return units.may_start("Acme", "Receivable"), counted

	def test_a_busy_slot_or_a_unit_in_flight_is_counted_as_a_deferral(self):
		for busy, flight in ((True, False), (False, True), (True, True)):
			answer, counted = self.units(busy, flight)
			with self.subTest(busy=busy, flight=flight):
				self.assertFalse(answer)
				counted.assert_called_once_with("bucket_unit_deferred")

	def test_a_free_slot_and_an_empty_queue_start_the_unit_without_a_count(self):
		answer, counted = self.units(False, False)
		self.assertTrue(answer)
		counted.assert_not_called()

	def test_an_unreadable_queue_is_logged_by_class_and_defers(self):
		logger = MagicMock()
		with (
			patch("frappe.utils.background_jobs.get_queue", side_effect=ConnectionError("secret")),
			patch.object(frappe, "logger", return_value=logger),
		):
			self.assertTrue(cache.unit_in_flight())
		message = str(logger.warning.call_args)
		self.assertIn("ConnectionError", message)
		self.assertNotIn("secret", message)


class FakeRedis:
	"""`frappe.cache.execute_command` for EXISTS on a set of keys."""

	def __init__(self, held=()):
		self.held = set(held)

	def __call__(self, command, key, *args):
		assert command == "EXISTS"
		return 1 if key in self.held else 0


class TestFreeNightSlot(TestCase):
	"""M15: the real `free_night_slot`: a held slot, a free slot, no slot at all, a broken Redis."""

	def test_a_free_slot_is_true_and_a_held_one_is_not(self):
		with patch.object(cache_state, "bench_slots", return_value=2):
			keys = [cache_state.slot_key(number) for number in range(2)]
			with patch.object(frappe.cache, "execute_command", FakeRedis()):
				self.assertTrue(cache_state.free_night_slot())
			with patch.object(frappe.cache, "execute_command", FakeRedis({keys[0]})):
				self.assertTrue(cache_state.free_night_slot())
			with patch.object(frappe.cache, "execute_command", FakeRedis(set(keys))):
				self.assertFalse(cache_state.free_night_slot())

	def test_no_night_slot_at_all_is_false(self):
		with patch.object(cache_state, "bench_slots", return_value=0):
			self.assertFalse(cache_state.free_night_slot())

	def test_a_broken_redis_is_false_and_logged_by_class(self):
		logger = MagicMock()
		with (
			patch.object(cache_state, "bench_slots", return_value=1),
			patch.object(frappe.cache, "execute_command", side_effect=ConnectionError("secret")),
			patch.object(frappe, "logger", return_value=logger),
		):
			self.assertFalse(cache_state.free_night_slot())
		self.assertIn("ConnectionError", str(logger.warning.call_args))
		self.assertNotIn("secret", str(logger.warning.call_args))


class TestFailureDetail(TestCase):
	"""M8: the class stays the reader's, the detail word goes to the log and the head of the trace."""

	def test_the_detail_is_the_first_word_of_the_first_fallback_in_the_chain(self):
		inner = ReaderFallback("too_many_lines", ("component_too_large", "x"))
		try:
			try:
				raise inner
			except ReaderFallback as exc:
				raise ValueError("outer") from exc
		except ValueError as outer:
			self.assertEqual(cache_refresh.failure_detail(outer), "component_too_large")
		self.assertEqual(cache_refresh.failure_detail(ValueError()), "")
		self.assertEqual(cache_refresh.failure_detail(ReaderFallback("deadline")), "")

	def test_the_class_is_unchanged_by_the_detail(self):
		for detail in (
			"component_too_large",
			"bucket_memory",
			"generation_rows",
			"driver_names",
			"driver_invoices",
			"driver_pairs",
			"driver_weight",
			"bucket_count",
		):
			error = ReaderFallback("too_many_lines", (detail,))
			self.assertEqual(cache_refresh.failure_class(error), "history_too_large")
		budget = ReaderFallback("too_many_lines", ("driver_bytes", "routing"))
		self.assertEqual(cache_refresh.failure_class(budget), "history_too_large")
		self.assertEqual(cache_refresh.failure_detail(budget), "driver_bytes:routing")
		for detail in ("p1_order", "p1_sort_length", "bucket_plan", "stream_count"):
			error = ReaderFallback("reader_error", (detail,))
			self.assertEqual(cache_refresh.failure_class(error), "reader_fallback:reader_error")
		self.assertEqual(
			cache_refresh.failure_class(ReaderFallback("reader_error", ("class_map",))),
			"reader_fallback:reader_error",
		)

	def test_a_deep_stack_still_starts_the_stored_trace_with_the_detail_and_fits(self):
		"""N-2: a long stack of distinct frames would push the detail out of the last 2000 characters."""
		names = [f"a_function_with_a_rather_long_name_for_the_trace_test_number_{n:03d}" for n in range(40)]
		scope = {"ReaderFallback": ReaderFallback}
		for n, name in enumerate(names):
			body = (
				'raise ReaderFallback("too_many_lines", ("component_too_large",))'
				if n == len(names) - 1
				else f"return {names[n + 1]}()"
			)
			exec(f"def {name}():\n\t{body}\n", scope)
		try:
			scope[names[0]]()
		except ReaderFallback as exc:
			text = cache_refresh._trace(exc)
			long_trace = cache_store.trace_of(exc)
		self.assertGreaterEqual(
			len(long_trace), cache_store.TRACE_CHARS - 1
		)  # the frames alone fill the limit
		self.assertTrue(text.startswith("detail=component_too_large\n"), text[:80])
		self.assertLessEqual(len(text), cache_store.TRACE_CHARS)
		self.assertIn(names[-1], text)

	def test_the_trace_starts_with_the_detail(self):
		try:
			raise ReaderFallback("too_many_lines", ("bucket_memory",))
		except ReaderFallback as exc:
			text = cache_refresh._trace(exc)
		self.assertTrue(text.startswith("detail=bucket_memory\n"))
		self.assertLessEqual(len(text), cache_store.TRACE_CHARS)
		try:
			raise ValueError("x")
		except ValueError as exc:
			self.assertFalse(cache_refresh._trace(exc).startswith("detail="))

	def test_bucket_coupling_carries_counts_and_no_name(self):
		error = refresh_reader.BucketCoupling(3, 7)
		self.assertEqual((error.bucket_index, error.foreign_lines), (3, 7))
		self.assertEqual(str(error), "bucket=3 foreign_lines=7")


class TestBuildEdges(TestCase):
	"""C-1, C-2, C-7, M12, R-2, T-4: the edges of the bucket driver."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		require_calendar_test_site()
		frappe.set_user("Administrator")

	def setUp(self):
		frappe.db.savepoint("buckets_hardening")
		self.addCleanup(frappe.db.rollback, save_point="buckets_hardening")

	def test_a_side_with_no_ledger_line_builds_one_empty_bucket_like_the_one_pass(self):
		with bucket_case() as case:
			case.sync()
			reference = case.reference()
			self.assertEqual(reference.digest.count, 0)
			for options in (
				refresh_reader.Options(force_count=3, check_memory=False),
				refresh_reader.Options(partition=lambda pre: [], check_memory=False),
			):
				checksum, merged = case.bucketed(options)
				self.assertEqual(checksum, reference.checksum)
				self.assertEqual(merged.stats["bucket_count"], 1)
				self.assertEqual(merged.spill.rows, 0)

	def test_a_key_error_of_the_reader_in_a_bucket_is_the_refusal_of_the_one_pass(self):
		with bucket_case() as case:
			case.basic()
			case.sync()
			with (
				patch.object(refresh_reader.sources, "_assemble", side_effect=KeyError("secret")),
				self.assertRaises(refresh_reader.CalendarSourceUnavailable) as raised,
			):
				case.bucketed(refresh_reader.Options(force_count=2, check_memory=False))
			self.assertEqual(
				cache_refresh.failure_class(raised.exception), "refused:source_contract_unavailable"
			)

	def test_the_pre_pass_statements_run_under_only_full_group_by(self):
		with bucket_case() as case:
			case.plan_named_cases()
			reference = case.reference()
			mode = frappe.db.sql("SELECT @@SESSION.sql_mode")[0][0]
			frappe.db.sql("SET SESSION sql_mode = CONCAT_WS(',', @@SESSION.sql_mode, 'ONLY_FULL_GROUP_BY')")
			self.addCleanup(frappe.db.sql, "SET SESSION sql_mode = %s", (mode,))
			self.assertIn("ONLY_FULL_GROUP_BY", frappe.db.sql("SELECT @@SESSION.sql_mode")[0][0])
			checksum, _ = case.bucketed(refresh_reader.Options(force_count=4, check_memory=False))
			self.assertEqual(checksum, reference.checksum)

	def test_more_rows_than_a_generation_may_hold_stop_the_build_after_the_bucket_that_passes_it(self):
		with bucket_case() as case:
			case.plan_named_cases()
			calls = []
			real = refresh_reader._run_bucket

			def counting(*args, **kwargs):
				calls.append(1)
				return real(*args, **kwargs)

			with (
				patch.object(refresh_reader, "MAX_GENERATION_ROWS", 1),
				patch.object(refresh_reader, "_run_bucket", counting),
				self.assertRaises(ReaderFallback) as raised,
			):
				case.bucketed(refresh_reader.Options(force_count=6, check_memory=False))
			self.assertEqual(
				(raised.exception.reason, raised.exception.detail), ("too_many_lines", ("generation_rows",))
			)
			self.assertEqual(cache_refresh.failure_class(raised.exception), "history_too_large")
			self.assertEqual(len(calls), 1, "the other buckets did not run")

	def test_a_row_count_at_the_limit_is_allowed(self):
		with bucket_case() as case:
			case.basic()
			case.sync()
			rows = case.reference().digest.count
			with patch.object(refresh_reader, "MAX_GENERATION_ROWS", rows):
				checksum, _ = case.bucketed(refresh_reader.Options(force_count=2, check_memory=False))
			self.assertTrue(checksum)

	def test_a_job_deadline_is_not_swallowed_by_the_memory_release(self):
		from rq.timeouts import JobTimeoutException

		with (
			patch.object(refresh_reader.ctypes, "CDLL", side_effect=JobTimeoutException),
			self.assertRaises(JobTimeoutException),
		):
			refresh_reader._release_memory()
		with patch.object(refresh_reader.ctypes, "CDLL", side_effect=OSError):
			refresh_reader._release_memory()

	def test_every_prepass_statement_builds_its_criteria_with_the_readers_own_predicate(self):
		with bucket_case() as case:
			case.basic()
			case.generics()
			case.sync()
			with cache_refresh.refresh_caps(case.clock):
				handover = case.handover()
				schema = refresh_reader.read_schema(case.side)
				for call in (
					lambda: refresh_reader._p1_query(handover, schema),
					lambda: refresh_reader._u3_candidates_query(handover, schema),
					lambda: refresh_reader._u3_classes_query(handover, schema, "voucher_no", ["n"]),
					lambda: refresh_reader._against_query(handover, schema, ["n"]),
				):
					with patch.object(
						refresh_reader.builtin_reader,
						"_ledger_predicate",
						wraps=refresh_reader.builtin_reader._ledger_predicate,
					) as predicate:
						call()
					self.assertGreaterEqual(predicate.call_count, 1)

	def test_phase_g_reads_through_the_engines_own_unordered_query(self):
		with bucket_case() as case:
			case.basic()
			case.sync()
			engine = refresh_reader.builtin_reader._builtin_class()
			with (
				cache_refresh.refresh_caps(case.clock),
				patch.object(
					engine, "_unordered_query", autospec=True, side_effect=engine._unordered_query
				) as unordered,
			):
				handover = case.handover()
			self.assertGreaterEqual(unordered.call_count, 1)
			self.assertIn(
				"against_voucher_type",
				str(
					handover.query.where(
						refresh_reader._generic_criterion(frappe.qb.DocType("Payment Ledger Entry"), None)
					).get_sql()
				),
			)


class TestSamplePlanEdges(TestCase):
	"""C-8: empty party strings count in P1 but are excluded from the oracle sample."""

	def test_the_empty_party_is_left_out_and_a_component_with_nothing_else_is_skipped(self):
		files = cache_spill.LineFiles(0)
		self.addCleanup(files.close)
		handover, pre, _ = prepass_of(
			[[""], ["Real Party"]], weights={"": 5, "Real Party": 4}, party_files=files
		)
		plan = refresh_reader._bucket_plan(pre, refresh_reader.plan_balanced(pre, 2))
		sample, stats = refresh_reader.sample_plan(handover, pre, plan, files)
		self.assertEqual([component.parties for component in sample.components], [("Real Party",)])
		self.assertEqual(sample.components_total, 2)
		self.assertEqual(sample.parties_total, 2)
		self.assertEqual(stats["sample_outcome"], "ok")


class TestStatusBucketFields(TestCase):
	"""O-1, O-2: the status keeps the newest bucket build and shows the flag."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		require_calendar_test_site()

	def test_the_top_level_shows_the_flag_as_the_code_reads_it(self):
		for value in (False, True):
			with patch.object(cache_state, "buckets_enabled", return_value=value):
				self.assertIs(cache_status.build_status()["buckets_flag"], value)

	def test_a_side_without_columns_or_bucket_builds_shows_none(self):
		with patch.object(cache_store, "bucket_columns_exist", return_value=False):
			self.assertEqual(
				{
					entry["bucket_build"]
					for entry in map(lambda v: v, cache_status.latest_generations().values())
				},
				{None} if cache_status.latest_generations() else set(),
			)
