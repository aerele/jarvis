"""Payment Calendar S4 B5b: the bucket engine, the stream helper and the equality of buckets with one pass.

The fixtures are transactional (nothing commits) and the view is a plain context. Run ONLY on the test site:
    bench --site test_jarvis run-tests --module jarvis.tests.test_payment_calendar_cache_buckets_engine
"""

import time
from collections import Counter
from datetime import timedelta
from decimal import Decimal
from unittest import TestCase
from unittest.mock import patch

import frappe

from jarvis.payment_calendar import cache_refresh, cache_state, cache_store, refresh_reader, snapshot, sources
from jarvis.payment_calendar.errors import CalendarSourceUnavailable, ReaderFallback
from jarvis.tests.payment_calendar_bucket_fixtures import BucketCase, bucket_case, explain_difference
from jarvis.tests.payment_calendar_fixtures import require_calendar_test_site
from jarvis.tests.payment_calendar_prepass_fakes import bins_of

SWEEP_BUDGET = 150
MIB = 1024 * 1024
REAL_REQUIRE_DEFAULTS = snapshot.require_defaults_cache_hit


class EngineCase(TestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		require_calendar_test_site()
		frappe.set_user("Administrator")

	def setUp(self):
		frappe.db.savepoint("buckets_engine")
		self.addCleanup(frappe.db.rollback, save_point="buckets_engine")

	def combined(self, case):
		"""One company with every named case of section 5 that raw ledger lines can build."""
		case.plan_named_cases()

	def assert_equal_everywhere(self, case, options_list, reference):
		total = 0
		for options in options_list:
			checksum, merged = case.bucketed(options, production=True)
			total += merged.stats["bucket_count"]
			if checksum != reference.checksum:
				self.fail(f"K={merged.stats['bucket_count']}: {explain_difference(reference, merged)}")
			self.assertEqual(merged.spill.rows, reference.digest.count)
			self.assertEqual(merged.doctypes, reference.build.doctypes)
		return total


class TestEquality(EngineCase):
	"""AC-B1: buckets give the identity checksum of one pass."""

	def test_k1_and_k2_give_the_one_pass_checksum(self):
		with bucket_case() as case:
			case.basic()
			case.generics()
			case.sync()
			reference = case.reference()
			self.assert_equal_everywhere(
				case, [refresh_reader.Options(force_count=k, check_memory=False) for k in (1, 2)], reference
			)

	def test_every_partition_of_the_combined_company_gives_the_one_pass_checksum(self):
		"""K in {1, 2, 7}, every component alone, 20 seeded random partitions: under the budget and the 360 s limit."""
		with bucket_case() as case:
			self.combined(case)
			reference = case.reference()
			started = time.monotonic()
			total = self.assert_equal_everywhere(case, case.all_partitions(), reference)
			self.assertLessEqual(total, SWEEP_BUDGET)
			self.assertLess(time.monotonic() - started, 360)

	def test_the_payable_side_gives_the_one_pass_checksum_too(self):
		with bucket_case("Payable") as case:
			case.plan_named_cases()
			reference = case.reference()
			self.assertGreater(reference.digest.count, 20)
			total = self.assert_equal_everywhere(case, case.all_partitions(), reference)
			self.assertLessEqual(total, SWEEP_BUDGET)

	def test_the_merged_scope_reasons_keep_the_one_pass_order(self):
		with bucket_case() as case:
			for tag in ("ScopeA", "ScopeB"):
				case.invoice(party=case.party(tag))
			case.sync()
			reasons = ["restricted_obligations", "owner_only_obligations"]
			options = refresh_reader.Options(force_count=2, check_memory=False)
			with patch.object(sources, "incomplete_scope_reasons", return_value=reasons):
				reference = case.reference()
				self.assertEqual(reference.digest.count, 2)
				self.assertEqual(reference.build.payload["scope_reasons"], reasons)
				checksum, merged = case.bucketed(options, production=True)
			self.assertEqual(merged.stats["bucket_count"], 2)
			self.assertEqual(merged.payload["scope_reasons"], reasons)
			self.assertEqual(checksum, reference.checksum)

	def test_a_billed_journal_entry_with_a_named_and_null_party_keeps_its_due_date(self):
		with bucket_case() as case:
			party = case.party("NamedJournal")
			due_date = case.today + timedelta(days=15)
			name = case.generic(
				"SharedJournal",
				party,
				60,
				voucher_type="Journal Entry",
				header={"bill_no": "B-NULL", "due_date": due_date},
			)
			case.line("NullJournal", "Journal Entry", name, name, 40, None, against_type="Journal Entry")
			case.generic("OtherPayment", case.party("OtherParty"))
			reference = case.reference()
			voucher_at = cache_store.ROW_FIELDS.index("voucher_no")
			due_at = cache_store.ROW_FIELDS.index("due_date")
			self.assertEqual(
				[row[due_at] for row in reference.build.rows if row[voucher_at] == name],
				[due_date.isoformat()],
			)

			def partition(pre):
				self.assertEqual(pre.root[pre.class_of(party)], pre.root[pre.class_of(None)])
				return bins_of(pre, refresh_reader.plan_balanced(pre, 2))

			options = refresh_reader.Options(partition=partition, check_memory=False)
			self.assertEqual(self.assert_equal_everywhere(case, [options], reference), 2)

	def test_missing_party_fixtures_match_one_pass_with_current_headers(self):
		for side in ("Receivable", "Payable"):
			for kind in ("payment", "journal", "payroll", "settled", "empty", "against_named"):
				with self.subTest(side=side, kind=kind), bucket_case(side) as case:
					case.fx.missing_party_case(side, kind)
					case.sync()
					reference = case.reference()
					self.assert_equal_everywhere(case, case.all_partitions(seeds=(), counts=(1,)), reference)

	def test_the_plan_named_cases_give_rows_of_every_kind_the_sweep_is_meant_to_cover(self):
		with bucket_case() as case:
			case.plan_named_cases()
			reference = case.reference()
			columns = cache_store.ROW_FIELDS
			kinds = {row[columns.index("kind")] for row in reference.build.rows}
			self.assertIn("settled_fx", kinds, "an excluded foreign-currency row")
			residue = [row for row in reference.build.rows if row[columns.index("residue")]]
			self.assertTrue(residue, "residue rows")
			self.assertTrue(
				[row for row in residue if row[columns.index("window_refusal")]],
				"a window-refusal marker row",
			)
			self.assertGreater(reference.build.payload["window_refusals"], 0)
			_, merged = case.bucketed(refresh_reader.Options(force_count=7, check_memory=False))
			self.assertGreaterEqual(merged.stats["bucket_count"], 5)

	def test_the_plan_named_cases_that_build_raw_lines_each_give_their_rows(self):
		"""T-11: each named case is built AND shows in the reference rows, so the sweep compares it."""
		with bucket_case() as case:
			case.plan_named_cases()
			reference = case.reference()
			at = cache_store.ROW_FIELDS.index("party")
			count = Counter(row[at] for row in reference.build.rows)
			tags = ["BIG", "XB", "PRB", "MK", "RS"] + (["EMP"] if case.side == "Payable" else [])
			for tag in tags:
				with self.subTest(tag=tag):
					self.assertGreater(count[case.parties[tag]], 0, tag)
			self.assertGreaterEqual(count[case.parties["BIG"]], 30)

	def test_two_tie_seeds_of_the_planner_give_one_checksum(self):
		with bucket_case() as case:
			self.combined(case)
			reference = case.reference()
			options = [
				refresh_reader.Options(
					partition=lambda pre, seed=seed: bins_of(
						pre,
						refresh_reader.plan_capacity(
							pre, max(1, max(comp.weight for comp in pre.components())), seed
						),
					),
					check_memory=False,
				)
				for seed in (1, 2, 3)
			]
			self.assert_equal_everywhere(case, options, reference)

	def test_the_spill_holds_every_row_once_and_closes_without_a_trace(self):
		import os

		directory = frappe.get_site_path("private")
		with bucket_case() as case:
			self.combined(case)
			before = sorted(os.listdir(directory))
			reference = case.reference()
			_, merged = case.bucketed(refresh_reader.Options(force_count=3, check_memory=False))
			self.assertEqual(sorted(os.listdir(directory)), before)
			self.assertEqual(merged.spill.rows, reference.digest.count)
			self.assertGreaterEqual(merged.stats["bucket_count"], 2)


class TestMerge(TestCase):
	"""D-B7: the payload merge."""

	def payload(self, reasons, total="1.00"):
		return {
			"voucher_doctypes": ["Sales Invoice"],
			"party_doctypes": ["Customer"],
			"permission_columns": [],
			"canonical_total": total,
			"currency": "INR",
			"precision": 2,
			"complete_for_company": not reasons,
			"scope_reasons": reasons,
			"notes": {},
			"residue_rows": 0,
			"window_refusals": 0,
		}

	def test_the_base_reasons_keep_their_order_when_no_bucket_added_one(self):
		base = ["zeta", "alpha"]
		merged = refresh_reader.merge_payloads([self.payload(list(base)), self.payload(list(base))], base)
		self.assertEqual(merged["scope_reasons"], base)

	def test_a_reason_added_by_one_bucket_gives_the_sorted_union(self):
		base = ["b"]
		merged = refresh_reader.merge_payloads([self.payload(["b"]), self.payload(["a", "b"])], base)
		self.assertEqual(merged["scope_reasons"], ["a", "b"])
		self.assertFalse(merged["complete_for_company"])

	def test_totals_add_as_decimals_not_floats(self):
		merged = refresh_reader.merge_payloads(
			[self.payload([], "0.10"), self.payload([], "0.20"), self.payload([], "1e-20")], []
		)
		self.assertEqual(merged["canonical_total"], str(Decimal("0.10") + Decimal("0.20") + Decimal("1e-20")))


class TestComparand(EngineCase):
	"""P1 is compared with the control of the VIEW (hand-over), never with the preflight's aggregate."""

	def test_a_preflight_control_that_differs_does_not_stop_the_build(self):
		with bucket_case() as case:
			case.plan_named_cases()
			reference = case.reference()
			wrong = cache_refresh.Control(frozenset(), 99, {("Nothing", None): 99})
			with patch.object(cache_refresh, "_control", return_value=wrong):
				checksum, _ = case.bucketed(refresh_reader.Options(force_count=3, check_memory=False))
			self.assertEqual(checksum, reference.checksum)


class TestRefusals(EngineCase):
	"""AC-B2: a data refusal of the one pass is a refusal of the buckets in every partition (no row stored)."""

	def refused_the_same(self, case, code):
		with self.assertRaises(CalendarSourceUnavailable) as reference:
			case.reference()
		self.assertEqual(reference.exception.code, code)
		for options in case.all_partitions(seeds=(1, 2, 3)):
			with self.subTest(options=options), self.assertRaises(CalendarSourceUnavailable) as raised:
				case.bucketed(options, production=True)
			self.assertEqual(raised.exception.code, code)

	def test_an_invoice_with_own_lines_of_two_parties_is_refused_whatever_the_partition(self):
		with bucket_case() as case:
			a, b = case.party("RA"), case.party("RB")
			inv = case.invoice((100,), party=a)
			case.line("RB1", "Sales Invoice", inv, inv, 40, b)
			case.sync()
			self.refused_the_same(case, "multiple_invoice_accounts")

	def test_a_purchase_invoice_with_own_lines_of_two_parties_on_a_receivable_account_is_refused(self):
		with bucket_case() as case:
			a, b = case.party("PA"), case.party("PB")
			pi = case.fx.prefix + "PIX"
			case.line("PIX1", "Purchase Invoice", pi, pi, 60, a, against_type="Purchase Invoice")
			case.line("PIX2", "Purchase Invoice", pi, pi, 40, b, against_type="Purchase Invoice")
			case.basic()
			case.sync()
			self.refused_the_same(case, "multiple_invoice_accounts")

	def test_a_named_and_null_party_on_one_invoice_keep_the_one_pass_refusal(self):
		with bucket_case() as case:
			party = case.invoice_name_shared_with_null()
			case.basic()
			case.sync()
			with self.assertRaises(CalendarSourceUnavailable) as reference:
				case.reference()
			self.assertEqual(reference.exception.code, "multiple_invoice_accounts")

			def partition(pre):
				# Removing MAX(party IS NULL) lets these keys land in separate buckets.
				self.assertEqual(pre.root[pre.class_of(party)], pre.root[pre.class_of(None)])
				return bins_of(pre, refresh_reader.plan_balanced(pre, 2))

			options = refresh_reader.Options(partition=partition, check_memory=False)
			with self.assertRaises(CalendarSourceUnavailable) as bucketed:
				case.bucketed(options, production=True)
			self.assertEqual(bucketed.exception.code, reference.exception.code)

	def test_a_settled_term_without_a_party_fails_both_builds_when_the_header_is_stale(self):
		for side in ("Receivable", "Payable"):
			for alone in (False, True):
				with self.subTest(side=side, alone=alone), bucket_case(side) as case:
					fixture = case.fx.missing_party_case(side, "settled", alone=alone)
					case.sync()
					for invoice in filter(None, (fixture.named, fixture.missing)):
						frappe.db.set_value(case.invoice_type, invoice, "outstanding_amount", 100)
					with self.assertRaises(ReaderFallback) as reference:
						case.reference()
					expected = ("reader_error", ("window_filtered",))
					self.assertEqual((reference.exception.reason, reference.exception.detail), expected)
					for options in case.all_partitions(seeds=(), counts=(1,)):
						with self.assertRaises(ReaderFallback) as bucketed:
							case.bucketed(options, production=True)
						self.assertEqual((bucketed.exception.reason, bucketed.exception.detail), expected)

	def test_a_settled_schedule_that_misses_the_ledger_is_a_marker_row_not_a_refusal_in_every_partition(self):
		"""`settlement_schedule_mismatch` of a settled invoice is a window-refusal MARKER in the open-set build (the
		refusal belongs to a window): the buckets store the same marker rows as the one pass."""
		for side in ("Receivable", "Payable"):
			with self.subTest(side), bucket_case(side) as case:
				case.basic()
				invoice = case.invoice((80, 70), gross_total=100, paid=100, party=case.party("SS"))
				case.sync()
				frappe.db.set_value(case.invoice_type, invoice, "outstanding_amount", 50)
				reference = case.reference()
				self.assertEqual(reference.build.payload["window_refusals"], 1)
				self.assert_equal_everywhere(case, case.all_partitions(seeds=(1, 2)), reference)

	def test_an_open_schedule_that_misses_the_total_is_a_reconciliation_mismatch_in_every_partition(self):
		for side in ("Receivable", "Payable"):
			with self.subTest(side), bucket_case(side) as case:
				case.basic()
				case.invoice((80, 70), gross_total=100, party=case.party("RM"))
				case.sync()
				self.refused_the_same(case, "reconciliation_mismatch")

	def test_a_foreign_account_residual_with_a_zero_company_residual_is_refused_in_every_partition(self):
		for side in ("Receivable", "Payable"):
			with self.subTest(side), bucket_case(side) as case:
				case.basic()
				case.generics()
				case.foreign_unreconciled()
				case.sync()
				case.pin_header_to_zero()
				self.refused_the_same(case, "currency_reconciliation_unavailable")

	def test_a_refusal_that_only_the_second_bucket_meets_stores_no_row(self):
		with bucket_case() as case:
			case.basic()
			case.generics()
			case.sync()
			real = refresh_reader.sources._assemble
			calls = []

			def assemble(*args, **kwargs):
				calls.append(1)
				if len(calls) == 2:
					raise CalendarSourceUnavailable("currency_reconciliation_unavailable")
				return real(*args, **kwargs)

			spills = []
			real_spill = refresh_reader.cache_spill.RowSpill

			def spill(*args, **kwargs):
				spills.append(real_spill(*args, **kwargs))
				return spills[-1]

			with (
				patch.object(refresh_reader.sources, "_assemble", assemble),
				patch.object(refresh_reader.cache_spill, "RowSpill", spill),
				self.assertRaises(CalendarSourceUnavailable) as raised,
			):
				case.bucketed(refresh_reader.Options(force_count=3, check_memory=False))
			self.assertEqual(raised.exception.code, "currency_reconciliation_unavailable")
			self.assertEqual(len(calls) >= 2, True)
			self.assertTrue(
				spills[0].file.handle.closed, "the spill is closed: nothing can be published from it"
			)

	def test_a_resource_limit_of_the_one_pass_is_no_refusal_of_the_buckets(self):
		"""L-B4: `too_many_lines` and `assemble_budget` limit work, not truth: a bucket may finish where the one pass stops."""
		with bucket_case() as case:
			case.plan_named_cases()
			with patch.object(cache_refresh, "REFRESH_MAX_ROWS", 80):
				with self.assertRaises(ReaderFallback) as single:
					case.reference()
				self.assertEqual(single.exception.reason, "assemble_budget")
				checksum, merged = case.bucketed(
					refresh_reader.Options(
						partition=lambda pre: [[comp.root] for comp in pre.components()], check_memory=False
					)
				)
			self.assertGreater(merged.spill.digest.count, 40)
			self.assertEqual(checksum, case.reference().checksum)

	def test_the_control_total_is_checked_once_over_all_buckets(self):
		def run(balances, lines, precision=2):
			return refresh_reader.BucketRun(
				0, 0, balances=Decimal(balances), lines_total=Decimal(lines), precision=precision
			)

		control = refresh_reader.LedgerControl(Decimal("10.00"), {})
		# each bucket alone is off by 5 in a direction; together they match the ledger
		refresh_reader.check_control_total([run("15", "15"), run("-5", "-5")], control)
		with self.assertRaises(ReaderFallback) as raised:
			refresh_reader.check_control_total([run("15", "15"), run("-4", "-5")], control)
		self.assertEqual(raised.exception.reason, "control_total")
		with self.assertRaises(ReaderFallback):
			refresh_reader.check_control_total([run("10", "10.01")], control)

	def test_the_one_pass_check_runs_once_per_build_and_never_inside_a_bucket(self):
		with bucket_case() as case:
			case.basic()
			case.generics()
			case.sync()
			with (
				patch.object(
					refresh_reader, "check_control_total", wraps=refresh_reader.check_control_total
				) as deferred,
				patch.object(
					refresh_reader.builtin_reader,
					"control_total_matches",
					wraps=refresh_reader.builtin_reader.control_total_matches,
				) as match,
			):
				case.bucketed(refresh_reader.Options(force_count=3, check_memory=False))
			self.assertEqual(deferred.call_count, 1)
			# two comparisons (balances, lines) in that one check, none in a bucket
			self.assertEqual(match.call_count, 2)


class TestStatementShape(EngineCase):
	"""AC-B12: what the build sends to the database."""

	def statements(self, case, count=3):
		sql, streams = [], []
		self.stream_values = []
		real_sql, real_stream = frappe.db.sql, refresh_reader.stream

		def spy_sql(query, *args, **kwargs):
			sql.append(str(query))
			return real_sql(query, *args, **kwargs)

		def spy_stream(db, query, values, *args, **kwargs):
			streams.append(query)
			self.stream_values.append(values)
			return real_stream(db, query, values, *args, **kwargs)

		with (
			patch.object(frappe.db, "sql", spy_sql),
			patch.object(refresh_reader, "stream", spy_stream),
		):
			case.bucketed(refresh_reader.Options(force_count=count, check_memory=False))
		return sql, streams

	def prepared(self):
		case = BucketCase()
		self.addCleanup(case.close)
		self.combined(case)
		return case

	def test_no_ledger_statement_carries_a_party_filter(self):
		import re

		sql, streams = self.statements(self.prepared())
		ledger = [text for text in [*sql, *streams] if "tabPayment Ledger Entry" in text]
		self.assertGreater(len(ledger), 10)
		for text in ledger:
			# no condition at all on the party column in the WHERE (not a list, not a NULL test): the classes decide
			where = re.split(r" (?:GROUP BY|ORDER BY|HAVING|LIMIT) ", text.split(" WHERE ", 1)[-1])[0]
			self.assertIsNone(re.search(r"`party`\s*(IN|=|<>|LIKE|IS)\b", where), text[:120])

	def test_one_p1_one_control_and_one_discovery_per_view(self):
		sql, streams = self.statements(self.prepared())
		p1 = [text for text in streams if "WEIGHT_STRING(`party`" in text]
		control = [
			text
			for text in sql
			if "SUM(`amount`)" in text and "GROUP BY `voucher_type`,`against_voucher_type`" in text
		]
		discovery = [text for text in sql if "`outstanding_amount`<>0" in text]
		self.assertEqual((len(p1), len(control), len(discovery)), (1, 1, 1))

	def test_only_p1_and_the_generic_types_are_streamed_each_once(self):
		sql, streams = self.statements(self.prepared())
		generic = [
			(text, tuple(sorted((values or {}).items())))
			for text, values in zip(streams, self.stream_values, strict=True)
			if "WEIGHT_STRING(" not in text
		]
		# each generic type is one stream, with its own value as a parameter, and a bucket never reads it again
		self.assertEqual(len(generic), len(set(generic)))
		self.assertGreaterEqual(len(generic), 2)
		for text, _ in generic:
			self.assertRegex(text, r"`against_voucher_type`( IS NULL|=%\(param)")
			self.assertNotIn("`against_voucher_no` IN", text)

	def test_p1_ends_with_its_order_by_and_u3_and_routing_with_order_by_null(self):
		"""AC-B12 (amended): P1 is ordered by the class key; the other pre-pass statements end with ORDER BY NULL."""
		sql, streams = self.statements(self.prepared())
		pre = [t for t in [*sql, *streams] if "tabPayment Ledger Entry" in t and "WEIGHT_STRING(" in t]
		self.assertTrue(pre)
		for text in pre:
			if " AS cls," in text:
				self.assertTrue(
					text.rstrip().endswith("ORDER BY cls, MIN(CAST(party AS BINARY))"), text[-60:]
				)
			else:
				self.assertTrue(text.rstrip().endswith("ORDER BY NULL"), text[-60:])
		self.assertFalse(any(t.startswith("SELECT MIN(party) FROM") for t in [*sql, *streams]))

	def test_u3_and_routing_rows_are_streamed_with_a_window_count_and_the_small_ones_stay_buffered(self):
		"""AC-B12 (amended): the statements that can fan out are streamed; the rest return at most one row per name."""
		sql, streams = self.statements(self.prepared())
		windowed = [t for t in streams if "COUNT(*) OVER ()" in t]
		self.assertTrue(any("HAVING COUNT(DISTINCT party)" in t for t in windowed), "U3' step 1")
		self.assertTrue(any("COUNT(*), COUNT(*) OVER ()" in t for t in windowed), "the routing rows")
		self.assertTrue(
			any("MIN(party), COUNT(*) OVER ()" in t and "COUNT(*), COUNT(*)" not in t for t in windowed)
		)
		for text in sql:
			self.assertNotIn("OVER ()", text)
		for text in streams:
			self.assertNotIn("GROUP BY WEIGHT_STRING", text)
		# the buffered statements: the name keys (one row per name), the headers (name is unique), the schedule
		self.assertTrue(any("UNION ALL" in text and "WEIGHT_STRING(CONVERT(" in text for text in sql))


class TestGuards(EngineCase):
	"""AC-B3 (coupling), AC-B7 (memory, caps), AC-B11 (the absolute deadline), AC-B13 (the contract), AC-B14."""

	def prepared(self):
		case = BucketCase()
		self.addCleanup(case.close)
		self.combined(case)
		return case

	def test_a_foreign_class_line_on_an_against_read_is_bucket_coupling_and_stores_nothing(self):
		with bucket_case() as case:
			case.basic()
			case.sync()

			def split_every_class(self, party):
				# violates the routing: classes of one component go to different buckets
				return self.pre.class_of(party) % 2

			with (
				patch.object(refresh_reader.BucketPlan, "bucket_of_party", split_every_class),
				self.assertRaises(refresh_reader.BucketCoupling),
			):
				case.bucketed(refresh_reader.Options(force_count=2, check_memory=False))

	def test_a_component_above_the_capacity_is_history_too_large_before_any_bucket_runs(self):
		with bucket_case() as case:
			case.basic()
			case.sync()
			with (
				patch.object(refresh_reader, "_run_buckets") as run,
				self.assertRaises(ReaderFallback) as raised,
			):
				case.bucketed(refresh_reader.Options(capacity_lines=1, check_memory=False))
			self.assertEqual(raised.exception.detail, ("component_too_large",))
			run.assert_not_called()

	def test_the_capacity_plan_gives_the_one_pass_checksum_when_the_headroom_allows_one_bucket(self):
		with bucket_case() as case:
			self.combined(case)
			reference = case.reference()
			limit = refresh_reader._vm_size() + 2000 * 1024 * 1024
			checksum, merged = case.bucketed(refresh_reader.Options(limit_bytes=limit, check_memory=True))
			self.assertEqual(checksum, reference.checksum)
			self.assertGreaterEqual(merged.stats["bucket_count"], 1)

	def test_the_memory_guard_refuses_before_any_statement_of_the_next_bucket(self):
		case = self.prepared()
		statements = []
		real = frappe.db.sql
		starts = []

		def sql(query, *args, **kwargs):
			statements.append(str(query))
			return real(query, *args, **kwargs)

		peaks = iter([0, 10**12])

		def fake_peak():
			return next(peaks, 10**12)

		real_run = refresh_reader._run_bucket

		def run_bucket(*args, **kwargs):
			starts.append(len(statements))
			return real_run(*args, **kwargs)

		options = refresh_reader.Options(force_count=3, limit_bytes=refresh_reader._vm_size() + 2000 * MIB)
		with (
			patch.object(frappe.db, "sql", sql),
			patch.object(refresh_reader, "_vm_peak", fake_peak),
			patch.object(refresh_reader, "_run_bucket", run_bucket),
			self.assertRaises(ReaderFallback) as raised,
		):
			case.bucketed(options)
		self.assertEqual(raised.exception.detail, ("bucket_memory",))
		self.assertEqual(len(starts), 1)
		self.assertEqual(cache_refresh.failure_class(raised.exception), "history_too_large")

	def test_a_peak_older_than_this_build_is_not_buildable_in_buckets(self):
		case = self.prepared()
		options = refresh_reader.Options(
			force_count=2, check_memory=False, peak_gap=refresh_reader.PEAK_GAP_BYTES + 1
		)
		with self.assertRaises(refresh_reader.BucketNotBuildable) as raised:
			case.bucketed(options)
		self.assertEqual(raised.exception.reason, "peak_unmeasured")

	def test_a_p1_above_the_names_cap_is_refused_while_it_is_read(self):
		case = self.prepared()
		with (
			patch.object(refresh_reader, "DRIVER_MAX_NAMES", 3),
			self.assertRaises(ReaderFallback) as raised,
		):
			case.bucketed(refresh_reader.Options(force_count=2, check_memory=False))
		self.assertEqual(raised.exception.detail, ("driver_names",))

	def test_the_budget_refuses_before_the_limit_and_the_old_buffered_cap_is_gone(self):
		"""G-2: the real-size budget replaces the buffered `_capped` helper (no buffered fetch above 500 rows remains)."""
		self.assertFalse(hasattr(refresh_reader, "_capped"))
		case = self.prepared()
		with (
			patch.object(refresh_reader, "DRIVER_MAX_BYTES", 1),
			self.assertRaises(ReaderFallback) as raised,
		):
			case.bucketed(refresh_reader.Options(force_count=2, check_memory=False))
		self.assertEqual(raised.exception.detail[0], "driver_bytes")
		self.assertEqual(cache_refresh.failure_class(raised.exception), "history_too_large")

	def test_a_memory_error_in_a_stream_or_a_bucket_ends_the_build_as_history_too_large(self):
		case = self.prepared()
		for target in ("phase_g", "_run_bucket"):
			with (
				patch.object(refresh_reader, target, side_effect=MemoryError),
				self.assertRaises(MemoryError) as raised,
			):
				case.bucketed(refresh_reader.Options(force_count=2, check_memory=False))
			self.assertEqual(cache_refresh.failure_class(raised.exception), "history_too_large")

	def test_client_error_2008_inside_a_bucket_is_a_memory_error(self):
		case = self.prepared()
		error = frappe.db.OperationalError(2008, "MySQL client ran out of memory")
		with cache_refresh.refresh_caps(case.clock):
			handover = case.handover()
			with (
				patch.object(refresh_reader.sources, "_run_engine", side_effect=error),
				self.assertRaises(MemoryError),
			):
				refresh_reader.build_buckets(
					handover, case.clock, refresh_reader.Options(force_count=2, check_memory=False)
				)

	def test_every_bucket_gets_the_one_absolute_deadline_of_the_view(self):
		case = self.prepared()
		deadlines = []
		real = refresh_reader.sources._run_engine

		def spy(factory, *args, **kwargs):
			def wrapped(*a):
				engine = factory(*a)
				deadlines.append(engine.deadline)
				return engine

			return real(wrapped, *args, **kwargs)

		with patch.object(refresh_reader.sources, "_run_engine", spy):
			case.bucketed(refresh_reader.Options(force_count=3, check_memory=False))
		buckets = deadlines[1:]  # the first engine is the probe of the hand-over
		self.assertGreaterEqual(len(buckets), 2)
		self.assertEqual(set(buckets), {case.clock.started + case.clock.cap_s})

	def test_the_clock_is_checked_between_buckets_and_a_slow_view_ends_as_deadline(self):
		case = self.prepared()
		now = [1000.0]
		case.clock = cache_refresh.ViewClock(cache_state.STATEMENT_CAP_S + 30, None, "t", False)
		case.clock.started = 1000.0

		def advance():
			now[0] += 100

		with (
			patch.object(cache_refresh, "_clock", lambda: now[0]),
			patch.object(refresh_reader, "_release_memory", advance),
			self.assertRaises(ReaderFallback) as raised,
		):
			case.bucketed(refresh_reader.Options(force_count=3, check_memory=False))
		self.assertEqual(raised.exception.reason, "deadline")

	def test_the_source_contract_is_checked_once_on_the_merged_side(self):
		case = self.prepared()
		with (
			patch.object(refresh_reader.cache_refresh.snapshot, "require_defaults_cache_hit") as defaults,
			patch.object(refresh_reader.cache_refresh.snapshot, "check_source_contract") as contract,
		):
			with cache_refresh.refresh_caps(case.clock):
				handover = case.handover()
				merged = refresh_reader.build_buckets(
					handover,
					case.clock,
					refresh_reader.Options(force_count=3, check_memory=False),
					hits={"hit"},
				)
			merged.spill.close()
		self.assertEqual((defaults.call_count, contract.call_count), (1, 1))
		self.assertEqual(defaults.call_args.args[0], {"hit"})
		self.assertEqual(
			contract.call_args.args[3:5], (merged.payload["currency"], merged.payload["precision"])
		)

	def test_a_missing_defaults_hit_refuses_the_swap(self):
		case = self.prepared()
		real = REAL_REQUIRE_DEFAULTS
		with patch.object(refresh_reader.cache_refresh.snapshot, "require_defaults_cache_hit", real):
			with cache_refresh.refresh_caps(case.clock):
				handover = case.handover()
				with self.assertRaises(CalendarSourceUnavailable) as raised:
					refresh_reader.build_buckets(
						handover,
						case.clock,
						refresh_reader.Options(force_count=2, check_memory=False),
						hits=set(),
					)
		self.assertEqual(raised.exception.code, "source_contract_unavailable")

	def test_pins_and_eligibility_run_once_per_view(self):
		case = self.prepared()
		pins, eligibility = [], []
		real_pins = refresh_reader.builtin_reader.require_supported_source
		real_eligibility = refresh_reader.builtin_reader.reader_ineligibility

		def pins_spy():
			pins.append(1)
			return real_pins()

		def eligibility_spy(*args, **kwargs):
			eligibility.append(1)
			return real_eligibility(*args, **kwargs)

		with (
			patch.object(refresh_reader.builtin_reader, "require_supported_source", pins_spy),
			patch.object(refresh_reader.builtin_reader, "reader_ineligibility", eligibility_spy),
		):
			case.bucketed(refresh_reader.Options(force_count=3, check_memory=False))
		self.assertEqual((len(pins), len(eligibility)), (1, 1))

	def test_the_numbers_the_build_leaves_are_integers_and_no_name(self):
		case = self.prepared()
		_, merged = case.bucketed(refresh_reader.Options(force_count=3, check_memory=False))
		words = {"", "p1", "u3", "routing", "planning", "sample", "ok", "empty", "components_dropped"}
		self.assertTrue(
			all(isinstance(value, int) or value in words for value in merged.stats.values()), merged.stats
		)
		text = repr(merged.stats) + repr(merged.payload["scope_reasons"])
		self.assertNotIn(case.fx.prefix, text)


def database_for(driver: str):
	"""A second connection of the named driver: `mysqlclient` (frappe's default) or `pymysql`."""
	if driver == "mysqlclient":
		from frappe.database.mariadb.mysqlclient import MariaDBDatabase
	else:
		from frappe.database.mariadb.database import MariaDBDatabase
	conf = frappe.conf
	db = MariaDBDatabase(
		socket=conf.db_socket,
		host=conf.db_host,
		port=conf.db_port,
		user=conf.db_user or conf.db_name,
		password=conf.db_password,
		cur_db_name=conf.db_name,
	)
	db.connect()
	return db


SEQUENCE = "SELECT seq FROM seq_1_to_2500"


class TestStream(TestCase):
	"""AC-B12: the stream helper on both drivers."""

	DRIVERS = ("mysqlclient", "pymysql")

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		require_calendar_test_site()

	def each_driver(self):
		for driver in self.DRIVERS:
			db = database_for(driver)
			self.addCleanup(db.close)
			yield driver, db

	def test_every_row_arrives_once_and_in_order_with_its_count(self):
		for _, db in self.each_driver():
			rows = []
			count = refresh_reader.stream(db, SEQUENCE, None, rows.append, 2500)
			self.assertEqual(count, 2500)
			self.assertEqual([row[0] for row in rows], list(range(1, 2501)))

	WINDOWED = "SELECT seq, COUNT(*) OVER () FROM seq_1_to_2500 ORDER BY NULL"

	def test_a_windowed_stream_checks_the_in_statement_count_on_both_drivers(self):
		for driver, db in self.each_driver():
			rows = []
			count = refresh_reader._stream_windowed(db, self.WINDOWED, None, rows.append, lambda: None)
			self.assertEqual((driver, count, len(rows)), (driver, 2500, 2500))

	def test_a_statement_during_a_windowed_stream_is_a_reader_error_on_both_drivers(self):
		"""T-R2-6: the windowed form has no `expected`; the cut is caught by the window count and the cursor checks."""
		for driver, db in self.each_driver():
			seen = []

			def sink(row, db=db, seen=seen):
				seen.append(row)
				if len(seen) == 1000:
					db._cursor.execute("SELECT 1")

			with self.assertRaises(ReaderFallback) as raised:
				refresh_reader._stream_windowed(db, self.WINDOWED, None, sink, lambda: None)
			self.assertIn(
				raised.exception.detail, (("stream_warning",), ("stream_cursor",), ("stream_count",)), driver
			)

	def test_a_statement_time_error_ends_the_stream_cleanly_and_the_view_goes_on_on_both_drivers(self):
		"""T-R2-10: error 1969 in a stream; the same connection streams again and its transaction is still open."""
		for driver, db in self.each_driver():
			db.sql("START TRANSACTION WITH CONSISTENT SNAPSHOT")
			db.sql("SET SESSION max_statement_time = 0.05")
			with self.assertRaises(db.OperationalError) as raised:
				refresh_reader.stream(
					db, "SELECT seq FROM seq_1_to_2500 WHERE SLEEP(0.01) = 0", None, lambda row: None, None
				)
			self.assertEqual(raised.exception.args[0], 1969, driver)
			db.sql("SET SESSION max_statement_time = 0")
			rows = []
			self.assertEqual(refresh_reader.stream(db, SEQUENCE, None, rows.append, 2500), 2500)
			self.assertEqual(db.sql("SELECT @@in_transaction")[0][0], 1, driver)
			db.sql("ROLLBACK")

	def test_a_cut_stream_without_an_expected_count_is_still_an_error_on_both_drivers(self):
		"""T-2: P1 passes no expected count; the cursor-state and warning checks must catch the cut by themselves."""
		for driver, db in self.each_driver():
			seen = []

			def sink(row, db=db, seen=seen):
				seen.append(row)
				if len(seen) == 1000:
					other = db._conn.cursor()
					other.execute("SELECT 1")

			with self.assertRaises((ReaderFallback, db.OperationalError, db.ProgrammingError)) as raised:
				refresh_reader.stream(db, SEQUENCE, None, sink, None)
			if driver == "pymysql":
				self.assertEqual(raised.exception.detail, ("stream_warning",))

	def test_a_statement_on_the_streams_own_cursor_is_caught_by_the_cursor_state_check(self):
		"""The result the cursor holds at EOF must be the one it executed (P1 has no expected count to lean on)."""
		for driver, db in self.each_driver():
			seen = []

			def sink(row, db=db, seen=seen):
				seen.append(row)
				if len(seen) == 1000:
					db._cursor.execute("SELECT 1")

			with self.assertRaises(ReaderFallback) as raised:
				refresh_reader.stream(db, SEQUENCE, None, sink, None)
			# pymysql warns first (a statement starts while a result is unread); mysqlclient is silent, so only
			# the cursor-state check can see it
			expected = ("stream_warning",) if driver == "pymysql" else ("stream_cursor",)
			self.assertEqual(raised.exception.detail, expected, driver)

	def test_a_row_count_below_the_expected_is_a_reader_error(self):
		for _, db in self.each_driver():
			with self.assertRaises(ReaderFallback) as raised:
				refresh_reader.stream(db, SEQUENCE, None, lambda row: None, 2501)
			self.assertEqual(
				(raised.exception.reason, raised.exception.detail), ("reader_error", ("stream_count",))
			)

	def test_a_statement_on_the_connection_after_the_first_batch_is_a_cut_and_never_a_short_result(self):
		for _, db in self.each_driver():
			seen = []

			def sink(row, db=db, seen=seen):
				seen.append(row)
				if len(seen) == 1000:
					other = db._conn.cursor()
					other.execute("SELECT 1")

			# pymysql warns (an error here) and the count check fails; mysqlclient refuses the statement (2014): never a
			# short result. The connection is out of sync afterwards: the build ends and the job reopens it.
			with self.assertRaises((ReaderFallback, db.OperationalError, db.ProgrammingError)):
				refresh_reader.stream(db, SEQUENCE, None, sink, 2500)

	def test_a_sink_that_raises_stops_the_stream_closes_the_cursor_and_the_next_statement_works(self):
		for _, db in self.each_driver():
			seen = []

			def sink(row, seen=seen):
				seen.append(row)
				if len(seen) == 1000:
					raise ValueError("stop")

			original = db._cursor
			with self.assertRaises(ValueError):
				refresh_reader.stream(db, SEQUENCE, None, sink, 2500)
			self.assertIs(db._cursor, original)
			self.assertEqual(db.sql("SELECT 7")[0][0], 7)

	def test_only_the_incomplete_result_warning_is_an_error(self):
		import warnings

		for _, db in self.each_driver():

			def sink(row):
				warnings.warn("an unrelated warning", UserWarning, stacklevel=1)

			with warnings.catch_warnings(record=True) as caught:
				warnings.simplefilter("always")
				self.assertEqual(refresh_reader.stream(db, "SELECT seq FROM seq_1_to_3", None, sink, 3), 3)
			self.assertEqual(len(caught), 3)

	def test_a_statement_that_is_not_a_select_is_refused(self):
		for _, db in self.each_driver():
			with self.assertRaises(ReaderFallback):
				refresh_reader.stream(
					db, "UPDATE tabDefaultValue SET defvalue = defvalue WHERE 0", None, print, 0
				)

	def test_client_error_2008_is_a_memory_error(self):
		for _, db in self.each_driver():
			error = db.OperationalError(2008, "MySQL client ran out of memory")
			with self.assertRaises(MemoryError):
				refresh_reader._raise_mapped(error)


def ast_hash(obj) -> str:
	"""sha256 of the shape of the AST of `obj` (docstrings and attributes left out, empty fields skipped).

	Not `ast.dump`: its text changes between Python versions; this walks node types and fields only.
	"""
	import ast
	import hashlib
	import inspect
	import textwrap

	def shape(node):
		if isinstance(node, ast.AST):
			body = getattr(node, "body", None)
			skip = (
				isinstance(body, list)
				and body
				and isinstance(body[0], ast.Expr)
				and isinstance(body[0].value, ast.Constant)
				and isinstance(body[0].value.value, str)
			)
			fields = []
			for name, value in ast.iter_fields(node):
				if name == "kind" or (name == "body" and skip):
					value = value[1:] if name == "body" else value
				if value in (None, [], ()):
					continue
				fields.append((name, shape(value)))
			return (type(node).__name__, fields)
		if isinstance(node, list):
			return [shape(item) for item in node]
		return repr(node)

	tree = ast.parse(textwrap.dedent(inspect.getsource(obj)))
	return hashlib.sha256(repr(shape(tree)).encode()).hexdigest()


def proof_dependencies() -> dict:
	import hashlib
	import json

	from jarvis.payment_calendar import builtin_reader, sources

	engine, report = builtin_reader._builtin_class(), sources._report_class()
	items = {f"engine.{name}": getattr(engine, name) for name in ENGINE_METHODS}
	items.update({f"builtin_reader.{name}": getattr(builtin_reader, name) for name in READER_FUNCTIONS})
	items["Discovery.invoices"] = builtin_reader.Discovery.invoices
	items.update({f"report.{name}": getattr(report, name) for name in REPORT_METHODS})
	items["sources._assemble"] = sources._assemble
	digests = {name: ast_hash(obj) for name, obj in items.items()}
	# The method source hash does not cover the field map that _narrow_invoice_details reads.
	fields = json.dumps(builtin_reader._INVOICE_DETAIL_FIELDS, sort_keys=True, separators=(",", ":"))
	digests["builtin_reader._INVOICE_DETAIL_FIELDS"] = hashlib.sha256(fields.encode()).hexdigest()
	return digests


ENGINE_METHODS = (
	"_read_data _narrow_lines _discover _read _read_keyed _other_lines_of_read_vouchers _unresolved_targets "
	"_target_key _creates_row _narrow_invoice_details _check_control_total _check_line_caps _multi_account "
	"_close_returns _unordered_query"
).split()
READER_FUNCTIONS = "read_obligations _engine_factory sort_like_the_report collation_ranks plain_ranks".split()
REPORT_METHODS = "prepare_ple_query build_data _seed_party_details _fetch_schedule_rows".split()
PINS: dict = {
	"engine._read_data": "86805d861fd97b4652a3f177d3ed4b45e975d7c2f2c4931c750a79ed727e4a24",
	"engine._narrow_lines": "5341e8454f9a926ad4b9a044bf16db7adc1738d0c82de846084dede26d32a752",
	"engine._discover": "7b84bae10df873a26ee27de8b3dd997a5e38ed172b7f31bad15869715a6c31da",
	"engine._read": "da8eb7579d0e630c8b3a7a185280b4598aeedac29bfc7720c6022a7a1dd4586a",
	"engine._read_keyed": "f091e189e5e46f2db31e4aea1e96d986382015fbc1c6db3211d67b407fcb68c7",
	"engine._other_lines_of_read_vouchers": "40254f91d13e92c55f2b4074b9a65989c502998049ff5927d4e926bdf880d5fd",
	"engine._unresolved_targets": "8df9cf56449db59ef78e740c1cd096df7b248786b8e4b765df8fbde27ec79a76",
	"engine._target_key": "88e5060eea9851ef0f33e18bcb852d938c3216c6f42e3c9c110abb2d44ceb095",
	"engine._creates_row": "70b037baa4bee91401d0007457678b1e8a16282f4c2847a5988452ea6ce3b9f4",
	"engine._narrow_invoice_details": "e4b113700a0b824739af0ffb98bc912b1db243a56661a04289246b0564fbfe9d",
	"engine._check_control_total": "502c6df9a1852b3cec1b41de592ecd7e524e7468a6239f70622314d9cc49d164",
	"engine._check_line_caps": "f834e830fa16e47da24f4ac4fa318ada5887e285dbee8fee028b0ce04b9666ec",
	"engine._multi_account": "3355cbd09161253a31f276ae2ed56e8999dd100e1746c12faeaaef3d216d60fe",
	"engine._close_returns": "f96f344fc907ad6900e7b0014cfe6d320c17050e235bb2d46712890a806cf67b",
	"engine._unordered_query": "e019583ce85670069a9a0a4c039a8c4f6da97807e0e603b379bdb3a5a5d4e41b",
	"builtin_reader.read_obligations": "311e9f864623ceff5b84725b6f0f2c35849fc3b09cc3610a95bbd99de5fa601e",
	"builtin_reader._engine_factory": "8bd1b065d9f97313b55f2f70490770c396066cecfbd34f0b95235852aebe0405",
	"builtin_reader.sort_like_the_report": "a90ce5696dc2c89c17b73c67d0e926ead88907d49310c4517831678aa5c9a249",
	"builtin_reader.collation_ranks": "fedbfb8ed1892097d03efd6c7c2098bff5cf16b37bf31a9c9a9645f012ca7c5c",
	"builtin_reader.plain_ranks": "087a67f2dcdb8ee2e56c3cd373ed8e8454f4a8f966e148b39815fd7a12b92726",
	"builtin_reader._INVOICE_DETAIL_FIELDS": "5a852948aa682f0a5a8a111e4c84914168a8b75775169ee4afc58aefbc4f4ada",
	"Discovery.invoices": "6df42ce5d33a57633f21be55d80b56e6cf2dbc625a9b572444ba2a4215b577c7",
	"report.prepare_ple_query": "bc00c2e1f05bb7bb659a1e8ea4f6d26f92c50904755ce2d98c14b1e20dba0a77",
	"report.build_data": "b48113bcec2543bb75cdefed9f57ed2d9facddaa6f60693f5be3045a72b9d73d",
	"report._seed_party_details": "68f1488d079a171004807e1c0ca46b6309a65e3c5036a5701542a142113c101e",
	"report._fetch_schedule_rows": "344d9a8a41d83d05aa61026ed6a24a820c68af6df2d67d3f9d382cee70d62e9b",
	"sources._assemble": "90a0500ed0e431f804b3fe89940e9f7b1a4c193d8bd7beb46f6cb03912e23a0f",
}


class TestSeams(EngineCase):
	"""AC-B13: the proof dependencies are pinned; a change says to re-verify the overrides and the proof."""

	def test_every_proof_dependency_has_its_pinned_hash(self):
		found = proof_dependencies()
		self.assertEqual(set(found), set(PINS))
		for name, digest in found.items():
			with self.subTest(name=name):
				self.assertEqual(
					digest, PINS[name], f"{name} changed: re-verify the BucketEngine overrides and section 5"
				)

	def test_the_created_key_arms_stay_off_under_the_fixed_filters(self):
		from jarvis.payment_calendar import sources

		filters = sources._engine_filters("c", None)
		self.assertEqual(filters["for_revaluation_journals"], 0)
		self.assertNotIn("handle_employee_advances", filters)
		self.assertEqual(
			refresh_reader._NAME_TYPES,
			("Sales Invoice", "Purchase Invoice", "Journal Entry", "Payroll Entry"),
		)
