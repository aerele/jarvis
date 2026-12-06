"""R1a-AC160: the R0a exactness probe is read only, and it tells the truth (design 9 R0a, B5).

The real run is by hand on the playground. Here, on `test_jarvis`:
- each guard stops the probe before any statement runs (wrong site, output in a git tree, enqueue, write);
- the pure comparison helpers are proven on small data (sample, per voucher, per term, divergence classes);
- the whole run is proven on committed `_JPC2_` vouchers, and a wrong build is shown to turn the lines red.
"""

import json
import tempfile
from decimal import Decimal
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

import frappe
from frappe.utils import getdate

from jarvis.payment_calendar.open_index import voucher_build
from jarvis.payment_calendar.open_index.constants import DOCTYPE_OPEN_ITEM, SIDES
from jarvis.tests import pcal_v2_r0a_probe as probe
from jarvis.tests.payment_calendar_acceptance_support import REPO
from jarvis.tests.payment_calendar_fixtures import require_calendar_test_site
from jarvis.tests.pcal_v2_fixtures import V2Fixtures
from jarvis.tests.test_payment_calendar_reader_acceptance import use_test_key

D = Decimal
WRITE_VERBS = (
	"INSERT",
	"UPDATE",
	"DELETE",
	"REPLACE",
	"CREATE",
	"ALTER",
	"DROP",
	"TRUNCATE",
	"ANALYZE TABLE",
)


class SqlSpy:
	"""Records every statement `frappe.db.sql` gets while it is installed."""

	def __init__(self, case):
		self.queries = []
		real = frappe.db.sql

		def spy(query, *args, **kwargs):
			self.queries.append(str(query))
			return real(query, *args, **kwargs)

		patcher = patch.object(frappe.db, "sql", spy)
		patcher.start()
		case.addCleanup(patcher.stop)


# ---- the guards ---------------------------------------------------------------------------------------


class TestExactnessGuards(TestCase):
	def setUp(self):
		use_test_key(self)
		require_calendar_test_site()
		self.out = Path(tempfile.mkdtemp()) / "out.json"

	def run_here(self, out=None, **kwargs):
		"""The probe on this test site: only the name checks of the site and the company are bypassed."""
		with (
			patch.object(probe, "PLAYGROUND_SITE", frappe.local.site),
			patch.object(probe, "_require_company"),
		):
			return probe.exactness("X", str(out or self.out), **kwargs)

	def test_exactness_refuses_test_site(self):
		spy = SqlSpy(self)
		with self.assertRaises(RuntimeError) as raised:
			probe.exactness("X", str(self.out))
		self.assertIn("only", str(raised.exception))
		self.assertEqual(spy.queries, [])
		self.assertFalse(self.out.exists())

	def test_exactness_output_outside_git(self):
		spy = SqlSpy(self)
		inside = REPO / "jarvis" / "out.json"
		with self.assertRaises(RuntimeError):
			self.run_here(out=inside)
		self.assertFalse(inside.exists())
		root = Path(tempfile.mkdtemp())
		(root / ".git").write_text("gitdir: elsewhere\n")  # a linked worktree has a file
		with self.assertRaises(RuntimeError):
			self.run_here(out=root / "out.json")
		self.assertEqual(spy.queries, [])

	def test_exactness_refuses_a_bad_sample_before_any_statement(self):
		spy = SqlSpy(self)
		for bad in (0, -1, "many"):
			with self.subTest(sample=bad), self.assertRaises(RuntimeError):
				self.run_here(sample=bad)
		self.assertEqual(spy.queries, [])

	def test_exactness_refuses_enqueue(self):
		seen = []

		def measure(*args, **kwargs):
			for call in (
				lambda: frappe.enqueue("frappe.ping"),
				lambda: frappe.utils.background_jobs.enqueue("frappe.ping"),
				lambda: frappe.enqueue_doc("User", "Administrator", "save"),
			):
				with self.assertRaises(probe.EnqueueRefused):
					call()
				seen.append(1)
			return {"checks": [], "details": {}}

		real = frappe.enqueue
		with patch.object(probe, "_exact_measure", measure):
			self.run_here()
		self.assertEqual(len(seen), 3)
		self.assertIs(frappe.enqueue, real, "the patch is undone afterwards")

	def test_exactness_session_read_only(self):
		seen = {}

		def measure(*args, **kwargs):
			with self.assertRaises(Exception):
				frappe.db.sql("UPDATE tabSeries SET current = current WHERE name = '_none_'")
			seen["read_only"] = frappe.db.sql("SELECT @@session.tx_read_only")[0][0]
			return {"checks": [], "details": {}}

		with patch.object(probe, "_exact_measure", measure):
			self.run_here()
		self.assertEqual(int(seen["read_only"]), 1)
		frappe.db.sql("UPDATE tabSeries SET current = current WHERE name = '_none_'")  # writable again


# ---- the comparison helpers -----------------------------------------------------------------------------


def key(no, account="A", party="P", voucher_type="Sales Invoice"):
	return (voucher_type, no, account, party)


class TestSample(TestCase):
	def universe(self, count):
		return {"Receivable": [("Sales Invoice", f"SI-{n:04d}") for n in range(count)], "Payable": []}

	def test_the_sample_is_bounded_deterministic_and_seeded(self):
		universe = self.universe(500)
		opened = {
			"Receivable": {("Sales Invoice", f"SI-{n:04d}") for n in range(0, 500, 5)},
			"Payable": set(),
		}
		first = probe._sample_keys(universe, opened, 40, "seed-a")
		again = probe._sample_keys(universe, opened, 40, "seed-a")
		other = probe._sample_keys(universe, opened, 40, "seed-b")
		self.assertEqual(first, again)
		self.assertNotEqual(first, other)
		self.assertEqual(len(first["Receivable"]), 40)
		self.assertEqual(first["Payable"], [])
		self.assertEqual(len(set(first["Receivable"])), 40)

	def test_the_sample_holds_both_open_and_closed_vouchers(self):
		universe = self.universe(500)
		opened = {
			"Receivable": {("Sales Invoice", f"SI-{n:04d}") for n in range(0, 500, 5)},
			"Payable": set(),
		}
		picked = set(probe._sample_keys(universe, opened, 40, "s")["Receivable"])
		self.assertEqual(len(picked & opened["Receivable"]), 20)
		self.assertEqual(len(picked - opened["Receivable"]), 20)

	def test_a_short_stratum_gives_its_places_to_the_other(self):
		universe = self.universe(100)
		opened = {"Receivable": {("Sales Invoice", f"SI-{n:04d}") for n in range(3)}, "Payable": set()}
		picked = probe._sample_keys(universe, opened, 40, "s")["Receivable"]
		self.assertEqual(len(picked), 40)
		self.assertEqual(len(set(picked) & opened["Receivable"]), 3)

	def test_a_small_universe_is_taken_whole(self):
		universe = self.universe(7)
		picked = probe._sample_keys(universe, {"Receivable": set(), "Payable": set()}, 2000, "s")
		self.assertEqual(sorted(picked["Receivable"]), sorted(universe["Receivable"]))


class TestVoucherDiff(TestCase):
	members = {("Sales Invoice", "SI-1"), ("Sales Invoice", "SI-2"), ("Payment Entry", "PE-1")}

	def diff(self, ar, index, position=0):
		return probe._diff_totals(ar, index, self.members, position)

	def test_equal_totals_have_no_difference(self):
		self.assertEqual(
			self.diff({key("SI-1"): (D("80.00"), D("80.00"))}, {key("SI-1"): (D("80.00"), D("80.00"))}), []
		)

	def test_a_different_amount_is_reported_with_both_sides(self):
		(found,) = self.diff({key("SI-1"): (D("80.00"), D("80.00"))}, {key("SI-1"): (D("79.99"), D("80.00"))})
		self.assertEqual((found["kind"], found["ar"], found["index"]), ("amount", D("80.00"), D("79.99")))

	def test_a_row_only_the_report_has(self):
		(found,) = self.diff({key("SI-2"): (D("5.00"), D("5.00"))}, {})
		self.assertEqual((found["kind"], found["index"]), ("only_ar", D("0")))

	def test_a_row_only_the_index_has(self):
		(found,) = self.diff({}, {key("SI-2"): (D("5.00"), D("5.00"))})
		self.assertEqual((found["kind"], found["ar"]), ("only_index", D("0")))

	def test_a_zero_index_row_equals_no_report_row(self):
		self.assertEqual(self.diff({}, {key("SI-1"): (D("0.00"), D("0.00"))}), [])

	def test_a_voucher_the_build_did_not_read_is_not_compared(self):
		self.assertEqual(self.diff({key("SI-9"): (D("5.00"), D("5.00"))}, {}), [])

	def test_the_account_currency_amount_is_the_second_position(self):
		ar, index = {key("SI-1"): (D("80.00"), D("1.00"))}, {key("SI-1"): (D("80.00"), D("2.00"))}
		self.assertEqual(self.diff(ar, index, 0), [])
		self.assertEqual(len(self.diff(ar, index, 1)), 1)

	def test_the_report_money_is_read_at_the_site_precision(self):
		self.assertEqual(probe._money(0.30000000000000004, 2), D("0.30"))
		self.assertEqual(probe._money(80, 2), D("80.00"))
		self.assertEqual(probe._money(None, 2), D("0.00"))
		self.assertEqual(probe._money(D("1.005"), 2), D("1.01"))


class TestTermDiff(TestCase):
	members = {("Sales Invoice", "SI-1")}

	def ar(self, *rows):
		return probe._term_totals_ar(
			[
				dict(
					zip(
						("voucher_type", "voucher_no", "party_account", "party", "due_date", "outstanding"),
						r,
						strict=False,
					)
				)
				for r in rows
			],
			2,
		)

	def index(self, *rows):
		return probe._term_totals_index(
			[
				{
					"voucher_type": r[0],
					"voucher_no": r[1],
					"account": r[2],
					"party": r[3],
					"due_date": r[4],
					"open_company": r[5],
					"kind": r[6],
				}
				for r in rows
			],
			2,
		)

	def test_only_positive_term_rows_count_on_both_sides(self):
		day = getdate("2026-01-10")
		ar = self.ar(
			("Sales Invoice", "SI-1", "A", "P", day, 60.0), ("Sales Invoice", "SI-1", "A", "P", day, -5.0)
		)
		index = self.index(
			("Sales Invoice", "SI-1", "A", "P", day, D("60"), "term"),
			("Sales Invoice", "SI-1", "A", "P", None, D("-5"), "adjustment"),
		)
		self.assertEqual(probe._diff_terms(ar, index, self.members), [])

	def test_two_terms_on_one_day_are_summed(self):
		day = getdate("2026-01-10")
		ar = self.ar(
			("Sales Invoice", "SI-1", "A", "P", day, 30.0), ("Sales Invoice", "SI-1", "A", "P", day, 30.0)
		)
		index = self.index(("Sales Invoice", "SI-1", "A", "P", day, D("60"), "term"))
		self.assertEqual(probe._diff_terms(ar, index, self.members), [])

	def test_a_term_on_another_day_differs_twice(self):
		ar = self.ar(("Sales Invoice", "SI-1", "A", "P", getdate("2026-01-10"), 60.0))
		index = self.index(("Sales Invoice", "SI-1", "A", "P", getdate("2026-01-11"), D("60"), "term"))
		found = probe._diff_terms(ar, index, self.members)
		self.assertEqual(sorted(item["kind"] for item in found), ["only_ar", "only_index"])

	def test_a_non_invoice_voucher_is_compared_without_a_day(self):
		"""The report gives a journal no due date; the index dates it by its posting date."""
		ar = self.ar(("Journal Entry", "JV-1", "A", "P", None, 100.0))
		index = self.index(("Journal Entry", "JV-1", "A", "P", getdate("2026-01-10"), D("100"), "due"))
		self.assertEqual(probe._diff_terms(ar, index, {("Journal Entry", "JV-1")}), [])
		other = self.index(("Journal Entry", "JV-1", "A", "P", getdate("2026-01-10"), D("90"), "due"))
		self.assertEqual(len(probe._diff_terms(ar, other, {("Journal Entry", "JV-1")})), 1)

	def test_a_positive_adjustment_counts_for_a_journal_but_not_for_an_invoice(self):
		day = getdate("2026-01-10")
		journal = self.index(("Journal Entry", "JV-1", "A", "P", day, D("40"), "adjustment"))
		self.assertEqual(len(probe._diff_terms({}, journal, {("Journal Entry", "JV-1")})), 1)
		invoice = self.index(("Sales Invoice", "SI-1", "A", "P", day, D("40"), "adjustment"))
		self.assertEqual(probe._diff_terms({}, invoice, self.members), [])

	def test_a_breach_row_never_counts(self):
		day = getdate("2026-01-10")
		index = self.index(("Sales Invoice", "SI-1", "A", "P", None, D("0"), "breach"))
		self.assertEqual(probe._diff_terms({}, index, self.members), [])
		self.assertEqual(
			probe._diff_terms(
				self.ar(), self.index(("Sales Invoice", "SI-1", "A", "P", day, D("0"), "term")), self.members
			),
			[],
		)


class TestDivergenceClass(TestCase):
	def test_a_named_class_needs_one_of_the_three_hints(self):
		for hint in ("write_off", "advance", "own_settlement", "basis_residual"):
			with self.subTest(hint=hint):
				self.assertEqual(probe._divergence_class([hint, "no_schedule"]), "named")
		self.assertEqual(probe._divergence_class([]), "unexplained")
		self.assertEqual(probe._divergence_class(["no_schedule", "return"]), "unexplained")

	def test_the_hints_of_an_invoice(self):
		header = frappe._dict(
			base_write_off_amount=D("5"),
			total_advance=D("0"),
			base_grand_total=D("100"),
			base_rounded_total=D("0"),
			base_rounding_adjustment=D("0"),
			is_return=0,
		)

		def terms(*amounts):
			return [frappe._dict(base_payment_amount=D(amount)) for amount in amounts]

		# The schedule sums to total - write-off - advance, so these two are no residual.
		self.assertEqual(probe._hints(header, terms("50", "45"), 2), ["write_off"])
		header.base_write_off_amount, header.total_advance = D("0"), D("10")
		self.assertEqual(probe._hints(header, terms("45", "45"), 2), ["advance"])
		header.total_advance = D("0")
		self.assertEqual(probe._hints(header, terms("50", "49.50"), 2), ["basis_residual"])
		self.assertEqual(probe._hints(header, terms("50", "50"), 2), [])
		self.assertEqual(probe._hints(header, [], 2), ["no_schedule"])
		self.assertEqual(probe._hints(header, terms("50", "50"), 2, own_settlement=True), ["own_settlement"])
		header.is_return = 1
		self.assertEqual(probe._hints(header, [], 2), ["no_schedule", "return"])
		self.assertEqual(probe._hints(None, [], 2), ["not_an_invoice"])


class TestIndexPointer(TestCase):
	def setUp(self):
		require_calendar_test_site()

	def test_a_missing_index_table_makes_source_five_empty_and_it_is_restored(self):
		original = voucher_build._index_targets

		def boom(*args):
			raise AssertionError("the closure read the missing table")

		with (
			patch.object(voucher_build, "_index_targets", boom),
			patch.object(frappe.db, "table_exists", return_value=False),
		):
			with probe._index_pointer_guard() as present:
				self.assertFalse(present)
				self.assertEqual(voucher_build._index_targets("C", 1, [("Sales Invoice", "X")]), set())
			self.assertIs(voucher_build._index_targets, boom)
		self.assertIs(voucher_build._index_targets, original)

	def test_a_present_table_is_left_alone(self):
		with patch.object(frappe.db, "table_exists", return_value=True):
			before = voucher_build._index_targets
			with probe._index_pointer_guard() as present:
				self.assertTrue(present)
				self.assertIs(voucher_build._index_targets, before)


# ---- the whole run on committed `_JPC2_` vouchers ----------------------------------------------------------


class TestExactnessRun(TestCase):
	"""Real submitted documents, committed (the read-only session rolls back first), removed by prefix afterwards."""

	@classmethod
	def setUpClass(cls):
		require_calendar_test_site()
		frappe.set_user("Administrator")
		cls.fx = V2Fixtures("_JPC2_" + uuid4().hex[:10])
		fx = cls.fx
		for side in SIDES:
			invoice = fx.invoice(side=side, terms=2)
			fx.payment_entry(invoice, amount=D(25), term=invoice.payment_schedule[0].payment_term)
			plain = fx.invoice(side=side, terms=0)
			if side == "Receivable":
				fx.credit_note(plain, amount=D(20))
			fx.invoice(side=side, terms=3, amount=D(300))
			fx.payment_entry(side=side, amount=D(10))  # an unallocated payment
		fx.write_off_invoice()  # the report takes a write-off off its term a second time
		fx.advance()
		fx.journal_entry()
		frappe.db.commit()

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		frappe.db.rollback()
		cls.fx.cleanup()
		frappe.db.commit()
		frappe.clear_cache()

	def setUp(self):
		use_test_key(self)
		self.out = Path(tempfile.mkdtemp()) / "out.json"

	def run_here(self, **kwargs):
		with patch.object(probe, "PLAYGROUND_SITE", frappe.local.site):
			return probe.exactness(self.fx.company, str(self.out), **kwargs)

	def results(self, summary):
		return {check["id"]: check["result"] for check in summary["checks"]}

	def details(self):
		return json.loads(self.out.read_text())["details"]

	def counts(self):
		tables = (
			"Payment Ledger Entry",
			"GL Entry",
			"Sales Invoice",
			"Purchase Invoice",
			"Error Log",
			"Payment Schedule",
			DOCTYPE_OPEN_ITEM,
		)
		return {t: frappe.db.sql(f"SELECT COUNT(*) FROM `tab{t}`")[0][0] for t in tables}

	def test_real_vouchers_match_the_report_per_voucher_and_per_term(self):
		summary = self.run_here()
		results = self.results(summary)
		for side in SIDES:
			for suffix in ("company", "account"):
				check_id = f"exact_voucher_{suffix}_{side.lower()}"
				self.assertEqual(results[check_id], "PASS", (check_id, summary["lines"]))
		# Per term: the write-off invoice differs in a named class (AR takes the write-off off the term again).
		self.assertEqual(results["exact_term_receivable"], "PASS", summary["lines"])
		self.assertEqual(results["exact_term_payable"], "INFO", summary["lines"])
		(found,) = self.details()["exact_term_payable"]["mismatches"]
		self.assertEqual((found["class"], found["voucher_type"]), ("named", "Purchase Invoice"))
		self.assertIn("write_off", found["hints"])
		# The fixtures are read for real: vouchers of both sides were built and compared.
		details = self.details()
		for side in SIDES:
			self.assertGreater(details[f"exact_sample_{side.lower()}"]["compared_vouchers"], 3)
			self.assertGreater(details[f"exact_sample_{side.lower()}"]["ar_rows_off"], 0)

	def test_the_explain_lines_exist_and_are_labelled(self):
		summary = self.run_here()
		results = self.results(summary)
		for side in SIDES:
			self.assertIn(f"exact_phase1_{side.lower()}", results)
		self.assertIn("exact_reconcile_chunk", results)
		self.assertIn("exact_build_shape", results)
		text = " ".join(summary["lines"])
		self.assertIn("not proven at scale", text)

	def test_nothing_is_written(self):
		before = self.counts()
		spy = SqlSpy(self)
		self.run_here()
		self.assertEqual(self.counts(), before)
		for query in spy.queries:
			self.assertFalse(query.strip().upper().startswith(WRITE_VERBS), query)

	def test_the_output_has_digests_and_counts_but_no_names_and_the_lines_have_no_counts(self):
		summary = self.run_here()
		text = self.out.read_text()
		self.assertNotIn(self.fx.company, text)
		self.assertNotIn(self.fx.customer, text)
		self.assertNotIn(self.fx.company, json.dumps(summary))
		self.assertEqual(self.out.stat().st_mode & 0o777, 0o600)
		for line in summary["lines"]:
			self.assertRegex(line, r"^(PASS|FAIL|EXEMPT|INFO|SKIPPED) ")
			self.assertNotRegex(line, r"\d{3,}", line)

	def test_a_build_that_is_off_by_one_cent_turns_the_voucher_lines_red(self):
		real = voucher_build.build

		def off_by_a_cent(*args, **kwargs):
			result = real(*args, **kwargs)
			items = list(result.items)
			for index, item in enumerate(items):
				if item["side"] == "Receivable" and item["kind"] == "term":
					items[index] = {**item, "open_company": item["open_company"] + D("0.01")}
					break
			return _replace(result, items=tuple(items))

		with patch.object(voucher_build, "build", off_by_a_cent):
			summary = self.run_here()
		results = self.results(summary)
		self.assertEqual(results["exact_voucher_company_receivable"], "FAIL")
		self.assertEqual(results["exact_voucher_company_payable"], "PASS")
		self.assertGreater(summary["failed"], 0)
		listed = self.details()["exact_voucher_company_receivable"]["mismatches"]
		self.assertEqual(listed[0]["kind"], "amount")
		self.assertNotIn(self.fx.company, self.out.read_text())

	def test_a_term_moved_to_another_day_is_an_unexplained_term_difference(self):
		real = voucher_build.build

		def moved(*args, **kwargs):
			result = real(*args, **kwargs)
			items = list(result.items)
			for index, item in enumerate(items):
				if item["side"] == "Payable" and item["kind"] == "term" and item["due_date"]:
					items[index] = {
						**item,
						"due_date": item["due_date"].replace(year=item["due_date"].year + 1),
					}
					break
			return _replace(result, items=tuple(items))

		with patch.object(voucher_build, "build", moved):
			summary = self.run_here()
		results = self.results(summary)
		self.assertEqual(results["exact_term_payable"], "FAIL")
		self.assertEqual(results["exact_voucher_company_payable"], "PASS", "the totals did not change")
		self.assertIn(results["exact_term_receivable"], ("PASS", "INFO"))

	def test_a_sample_of_one_is_still_compared_without_a_difference(self):
		summary = self.run_here(sample=1)
		results = self.results(summary)
		for side in SIDES:
			self.assertEqual(results[f"exact_voucher_company_{side.lower()}"], "PASS", summary["lines"])
			self.assertIn(results[f"exact_term_{side.lower()}"], ("PASS", "INFO"), summary["lines"])

	def test_the_build_takes_the_closure_of_the_sample(self):
		"""A credit note alone in the sample brings its original: the original's open amount needs both."""
		note, original = frappe.db.get_value(
			"Sales Invoice", {"company": self.fx.company, "is_return": 1}, ["name", "return_against"]
		)
		built = probe._build_all(self.fx.company, [("Sales Invoice", note)], {})
		self.assertIn(("Sales Invoice", original), built["keys"])
		self.assertFalse(built["truncated"])


def _replace(result, **changes):
	from dataclasses import replace

	return replace(result, **changes)
