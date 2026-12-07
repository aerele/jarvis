# PLAN-QUESTION: §1.1 leaves the term-row signature open. Use the due_days arguments
# and return the posting-row fields plus term_idx and term_count.
# PLAN-QUESTION: B5 admission does not list a charge for Outlier Term rows.
# Charge these rows too, including term-0 rows that have no Payment Schedule row.
# Count PLE rows before deduplication for the same reason.
# PLAN-QUESTION: C5-R1C-1 also calls for cache and DuckDB parity. B5 tests the
# live due book. The cache and DuckDB paths belong to B8 and R1c.
"""Due Date book tests for MariaDB and ERPNext."""

import ast
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, localcontext
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

import frappe
from frappe.model import naming

from jarvis.tests._frappe_local import patch_local
from jarvis.tests.payment_calendar_fixtures import is_calendar_test_site, require_calendar_test_site


class TestDecimalShareSpike(TestCase):
	def test_sql_python_share_parity_tie_100_01_three_rounding_methods(self):
		self.assertTrue(is_calendar_test_site())
		for method in ("Banker's Rounding (legacy)", "Banker's Rounding", "Commercial Rounding"):
			settings = frappe._dict(rounding_method=method)
			with (
				self.subTest(method=method),
				patch_local("system_settings", settings),
			):
				self.assertEqual(frappe.get_system_settings("rounding_method"), method)
				for total in ("100.01", "-100.01"):
					self._assert_share(total, "1", "2")
				self._assert_share("100.01", "3", "6")
				self._assert_share("0.015", "1", "3")

	def test_sql_python_near_tie(self):
		self.assertTrue(is_calendar_test_site())
		for weight in ("499999999999.999999999999", "500000000000.000000000001"):
			with self.subTest(weight=weight):
				self._assert_share("0.01", weight, "1000000000000")

	def _assert_share(self, total, weight, sum_weight):
		with localcontext() as ctx:
			ctx.prec = 65
			value = Decimal(total) * Decimal(weight) / Decimal(sum_weight)
			expected = value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
		row = frappe.db.sql(
			"""
			SELECT CAST(ROUND(CAST(
				CAST(%s AS DECIMAL(30,12)) * CAST(%s AS DECIMAL(30,12))
				AS DECIMAL(65,30)) / CAST(%s AS DECIMAL(30,12)), 2) AS CHAR) AS share
			""",
			(total, weight, sum_weight),
		)[0]
		self.assertEqual(Decimal(row[0]), expected)


# Keep the spike independent of R1a. Its class can run before the due-book module exists.
class TestDueBook(TestCase):
	@classmethod
	def setUpClass(cls):
		from erpnext.stock.doctype.item import item

		from jarvis.payment_calendar.v2 import due_book
		from jarvis.tests.pcal_v2_due_fixtures import DueFixtures
		from jarvis.tests.pcal_v2_open_fixtures import freeze_site_time

		require_calendar_test_site()
		cls.enterClassContext(freeze_site_time(CLOCK, naming, item))
		cls.addClassCleanup(frappe.set_user, frappe.session.user)
		frappe.set_user("Administrator")
		frappe.db.savepoint("pcal_due_book_class")
		cls.addClassCleanup(frappe.db.rollback, save_point="pcal_due_book_class")
		cls.fx = DueFixtures(f"_JPC2_{uuid4().hex[:12]}")
		cls.book = due_book

	def setUp(self):
		from jarvis.payment_calendar.open_index import metrics, voucher_build
		from jarvis.payment_calendar.v2 import sql_hints

		precision = patch.object(voucher_build, "precisions", return_value=(2, 2))
		precision.start()
		self.addCleanup(precision.stop)
		sql_hints.clear()
		metrics._reset_queue()
		frappe.db.savepoint("pcal_due_book_test")
		self.addCleanup(frappe.db.rollback, save_point="pcal_due_book_test")
		self.addCleanup(metrics._reset_queue)
		self.addCleanup(sql_hints.clear)

	def test_fixture_imports_resolve(self):
		from jarvis.tests.pcal_v2_fixtures import V2Fixtures

		self.assertIsInstance(self.fx, V2Fixtures)

	def test_fully_advanced_and_negative_return(self):
		invoice = self.fx.with_due_dates(DUE, DUE, amount=Decimal("100.01"))
		frappe.db.set_value(invoice.doctype, invoice.name, "total_advance", Decimal("100.01"))
		frappe.db.set_value("Payment Schedule", {"parent": invoice.name}, "base_payment_amount", 0)
		note = self.fx.invoice(amount=Decimal("-20"), posting_date=DUE, terms=0)
		rows = self.rows(names=(invoice.name, note.name))
		self.assertEqual(
			{(row.voucher_no, row.term_idx): Decimal(row.total) for row in rows},
			{
				(invoice.name, 1): Decimal("50.01"),
				(invoice.name, 2): Decimal("50.00"),
				(note.name, 0): Decimal("-20"),
			},
		)

	def test_identities_n_tax_g_t_every_row(self):
		for side in ("Receivable", "Payable"):
			with self.subTest(side=side):
				invoice = self.fx.inclusive_tax_invoice(side=side, posting_date=START)
				rows = self.rows(side=side, names=(invoice.name,))
				self.assertEqual(len(rows), 2)
				net, grand, total = self.header_amounts(invoice)
				self.assertNotEqual(net, grand)
				self.assertNotEqual(grand, total)
				weight = self.schedule_weights(invoice)
				split = tuple(self.python_shares(amount, weight) for amount in (net, grand, total))
				for idx, row in enumerate(sorted(rows, key=lambda row: row.term_idx)):
					n, g, t = self.row_amounts(row)
					self.assertEqual((n, g, t), tuple(shares[idx] for shares in split))
					self.assertEqual(n + (g - n) + (t - g), t)
				self.assertEqual(
					tuple(map(sum, zip(*(self.row_amounts(row) for row in rows), strict=True))),
					(net, grand, total),
				)

	def test_recurring_ratio_multiplies_before_division(self):
		invoice = self.fx.with_due_dates(DUE, END, amount=Decimal("0.03"))
		frappe.db.set_value(invoice.doctype, invoice.name, "base_net_total", Decimal("0.015"))
		for term in invoice.payment_schedule:
			frappe.db.set_value("Payment Schedule", term.name, "base_payment_amount", term.idx)
		[row] = self.rows(names=(invoice.name,))
		self.assertEqual(Decimal(row.net), Decimal("0.01"))

	def test_negative_lag(self):
		posted = END + timedelta(days=3)
		invoice = self.fx.with_due_dates(DUE, posting_date=posted)
		self.fx.set_invoice_change(invoice, OLD)
		rows = self.rows(current=self.current(lmin_receivable=(DUE - posted).days, lmax_receivable=0))
		self.assertEqual([row.voucher_no for row in rows], [invoice.name])

	def test_400_day_term_submitted_1s_before(self):
		invoice = self.late_invoice()
		self.assertEqual([row.voucher_no for row in self.rows()], [invoice.name])

	def test_2k_outliers(self):
		self.fx.seed_outliers(2000, DUE, BUILD)
		self.assertGreater(self.bound(100), 100)
		self.assertEqual(self.days()[DUE], (2000, Decimal(2000), Decimal(2000), Decimal(2000)))

	def test_no_double_count_across_a_b_c(self):
		invoice = self.fx.with_due_dates(DUE, posting_date=START)
		self.fx.outlier(invoice, DUE, BUILD, idx=1)
		self.assertEqual(self.days()[DUE].count, 1)

	def test_chunk_partition_counts_once(self):
		first = self.fx.with_due_dates(DUE, DUE, posting_date=START)
		last = self.fx.with_due_dates(DUE, DUE, posting_date=START + timedelta(days=16))
		old = self.fx.with_due_dates(DUE, posting_date=START - timedelta(days=400))
		self.fx.outlier(first, DUE, BUILD, idx=1)
		self.fx.outlier(old, DUE, BUILD, idx=1)
		with patch.object(frappe.db, "sql", wraps=frappe.db.sql) as sql:
			rows = self.rows()
		self.assertCountEqual(
			[(row.voucher_no, row.term_idx) for row in rows],
			[(first.name, 1), (first.name, 2), (last.name, 1), (last.name, 2), (old.name, 1)],
		)
		self.assertGreater(sum("ROW_NUMBER()" in call.args[0] for call in sql.call_args_list), 1)

	def test_first_fill_reads_building_window(self):
		invoice = self.fx.with_due_dates(DUE, posting_date=DUE - timedelta(days=400))
		self.fx.set_invoice_change(invoice, OLD)
		self.fx.outlier(invoice, DUE, BUILD + 1, idx=1)
		current = self.building()
		window = self.window(current)
		self.assertEqual((window.build_version, window.lmin, window.lmax), (BUILD + 1, 0, 40))
		self.assertEqual([row.voucher_no for row in self.rows(current=current)], [invoice.name])

	def test_long_lag_invoice_after_phase1_before_first_flip(self):
		invoice = self.late_invoice()
		current = self.building(invoice_wm=CLOCK + timedelta(days=1))
		self.assertEqual([row.voucher_no for row in self.rows(current=current)], [invoice.name])

	def test_start_watermark_accessor_is_the_only_rebuild_start_read(self):
		root = Path(self.book.__file__).parent
		for path in sorted(root.glob("*.py")):
			with self.subTest(path=path.name):
				for node in ast.walk(ast.parse(path.read_text())):
					if isinstance(node, ast.Attribute):
						self.assertNotIn(node.attr, {"rebuild_checkpoint", "rebuild_start"})
					elif isinstance(node, ast.Constant) and isinstance(node.value, str):
						self.assertNotIn("rebuild_checkpoint", node.value)
						self.assertNotIn("rebuild_start", node.value)

	def test_first_fill_no_run_calculating(self):
		self.assertIsNone(self.window(self.current(build_version=0)))

	def test_empty_side_window_reads_zero(self):
		current = self.empty()
		self.assertIs(self.window(current), self.book.Window.EMPTY)
		self.assertEqual(self.days(current=current), {})

	def test_window_for_empty_sentinel_checked_first(self):
		current = self.empty()
		self.assertIs(self.window(current), self.book.Window.EMPTY)
		self.assertIsNone(self.window(current, updating=None))

	def test_empty_side_tail_over_cap_calculating(self):
		from jarvis.payment_calendar.v2.updating import TooLarge

		for pending in (None, TooLarge(CLOCK)):
			with self.subTest(pending=pending):
				self.assertIsNone(self.window(self.empty(), updating=pending))

	def test_empty_side_first_invoice_applied_reads_open_item_row(self):
		invoice = self.fx.with_due_dates(DUE)
		self.fx.open_item(invoice, DUE, BUILD, kind="term")
		self.assertIsNone(self.window(self.empty()))

	def test_empty_side_while_other_rebuild_in_flight_calculating(self):
		current = self.empty(building_version=BUILD + 1, rebuild_reason="timezone")
		self.assertIsNone(self.window(current))
		first_fill = self.building(building_lmin_receivable=1, building_lmax_receivable=0)
		self.assertIsNone(self.window(first_fill))

	def test_side_is_empty_one_limit_1_statement(self):
		from jarvis.payment_calendar.open_index import state

		current = self.empty()
		invoice = self.fx.with_due_dates(DUE)
		self.fx.outlier(invoice, DUE, BUILD)
		with (
			patch.object(frappe.db, "sql", wraps=frappe.db.sql) as spy,
			patch.object(state, "rebuild_reason") as reason,
		):
			self.assertIsNone(self.window(current))
		reason.assert_not_called()
		spy.assert_called_once()
		query, params = spy.call_args.args
		self.assertIn("LIMIT 1", query.upper())
		query = query.split(" FOR ", 1)[-1]
		keys = {row.key for row in frappe.db.sql(f"EXPLAIN {query}", params, as_dict=True)}
		self.assertTrue({"company_build_side_kind_open", "company_build_side_due"} <= keys)

	def test_outlier_term_zero_rows_read(self):
		posted = START - timedelta(days=400)
		invoice = self.fx.invoice(terms=0, is_opening="Yes", posting_date=posted, due_date=DUE)
		note = self.fx.invoice(amount=Decimal("-20"), terms=0, posting_date=DUE)
		for voucher in (invoice, note):
			self.fx.set_invoice_change(voucher, OLD)
			self.fx.outlier(voucher, DUE, BUILD)
		rows = self.rows(current=self.current(lmin_receivable=90, lmax_receivable=120))
		self.assertCountEqual(
			[(row.voucher_no, row.term_idx) for row in rows], [(invoice.name, 0), (note.name, 0)]
		)

	def test_names_path_keeps_due_month_filter(self):
		invoice = self.fx.with_due_dates(DUE, END, amount=Decimal("100.01"))
		frappe.db.set_value("Payment Schedule", {"parent": invoice.name}, "base_payment_amount", 1)
		with patch.object(frappe.db, "sql", wraps=frappe.db.sql) as spy:
			rows = self.rows(names=(invoice.name,), current=self.current(window_set=0))
		self.assertEqual([(row.term_idx, Decimal(row.total)) for row in rows], [(1, Decimal("50.01"))])
		query = next(call.args[0] for call in spy.call_args_list if "ROW_NUMBER()" in call.args[0])
		self.assertIn("FORCE INDEX (PRIMARY)", query)
		self.assertNotIn("posting_date >=", query)

	def test_window_unknown_calculating(self):
		self.assertIsNone(self.window(self.current(window_set=0)))
		from jarvis.payment_calendar.open_index import rebuild

		current = self.building()
		with patch.object(rebuild, "start_watermark", return_value=None) as start:
			self.assertIsNone(self.window(current))
		start.assert_called_once_with(current, "invoice")

	def test_read_set_cap_job_path(self):
		from jarvis.payment_calendar.v2 import constants

		self.late_invoice()
		self.late_invoice()
		with patch.object(constants, "UPDATING_READ_CAP", 1):
			self.assertEqual(self.book.read_set_size(self.fx.company, self.current(), "Receivable", 20), 2)
			self.assertGreater(self.bound(20), 20)

	def test_due_admission_many_terms_job_path(self):
		invoice = self.fx.with_due_dates(*([DUE] * 8), posting_date=START)
		self.fx.set_invoice_change(invoice, OLD)
		self.assertGreater(self.bound(4), 4)

	def test_due_admission_busy_second_company_job_path(self):
		self.fx.seed_peer_postings(8, START)
		self.assertGreater(self.bound(4), 4)

	def test_cancel_seen_with_immutable_ledger_on_and_off(self):
		for immutable in (True, False):
			with self.subTest(immutable=immutable), self.fx.immutable_ledger(immutable):
				invoice = self.late_invoice()
				self.assertIn(invoice.name, {row.voucher_no for row in self.rows()})
				invoice.cancel()
				self.assertNotIn(invoice.name, {row.voucher_no for row in self.rows()})
				# A delinked change still belongs to the source before the header rejects it.
				from jarvis.payment_calendar.open_index import change_sources

				frappe.db.set_value(
					change_sources.PLE,
					{"company": self.fx.company, "voucher_no": invoice.name},
					"delinked",
					1,
					update_modified=False,
				)
				# Older majors may remove all PLE on cancel. Submit a live voucher
				# with the same change shape to check that the source keeps it.
				live = self.late_invoice()
				frappe.db.set_value(
					change_sources.PLE,
					{"company": self.fx.company, "voucher_no": live.name},
					"delinked",
					1,
					update_modified=False,
				)
				self.assertIn(live.name, {row.voucher_no for row in self.rows()})

	def test_sigma_zero_share_not_null(self):
		invoice = self.fx.with_due_dates(DUE, DUE, amount=Decimal("100.01"))
		frappe.db.set_value(
			"Payment Schedule", {"parent": invoice.name}, {"base_payment_amount": 0, "invoice_portion": 0}
		)
		rows = sorted(self.rows(names=(invoice.name,)), key=lambda row: row.term_idx)
		self.assertEqual(
			[self.row_amounts(row) for row in rows], [(Decimal(0),) * 3, (Decimal("100.01"),) * 3]
		)

	def test_due_rows_from_index_live(self):
		journal = self.fx.journal_entry()
		self.fx.open_item(journal, DUE, BUILD - 1)
		self.fx.open_item(journal, DUE, BUILD, kind="adjustment")
		self.assertFalse(self.book.index_due_rows(self.fx.company, BUILD, "Receivable", START, END))
		self.fx.open_item(journal, DUE, BUILD)
		[row] = self.book.index_due_rows(self.fx.company, BUILD, "Receivable", START, END)
		self.assertEqual((row.voucher_type, row.due_date), ("Journal Entry", DUE))
		self.assertEqual(self.row_amounts(row), (Decimal(120),) * 3)
		self.assertEqual(Decimal(row.amount_account), Decimal(15))

	def test_paid_term_full_amount_kept(self):
		invoice = self.fx.with_due_dates(DUE, END, posting_date=START)
		self.fx.payment_entry(invoice, amount=Decimal(50), term=invoice.payment_schedule[0].payment_term)
		[row] = self.rows(names=(invoice.name,))
		self.assertEqual((row.term_idx, Decimal(row.total)), (1, Decimal(50)))

	def test_explain_ps_by_parent(self):
		invoice = self.fx.with_due_dates(DUE)
		with patch.object(frappe.db, "sql", wraps=frappe.db.sql) as spy:
			self.rows(names=(invoice.name,))
		query, params = next(call.args for call in spy.call_args_list if "ROW_NUMBER()" in call.args[0])
		explain = frappe.db.sql(f"EXPLAIN {query.split(' FOR ', 1)[-1]}", params, as_dict=True)
		parent_index = frappe.db.get_column_index("tabPayment Schedule", "parent").Key_name
		self.assertIn(parent_index, {row.key for row in explain})

	def test_company_isolation(self):
		[invoice] = self.fx.seed_peer_postings(1, START)
		self.fx.legacy_return_schedule(
			frappe._dict(name=invoice, doctype="Sales Invoice"),
			DUE,
		)
		self.assertFalse(self.rows())
		self.assertFalse(self.rows(names=(invoice,)))

	def test_return_schedule_rows_ignored_in_due_book(self):
		note = self.fx.invoice(amount=Decimal("-20"), posting_date=START, terms=0)
		self.fx.legacy_return_schedule(note, DUE)
		[row] = self.rows()
		self.assertEqual((row.due_date, row.term_idx, row.term_count), (START, 0, 1))
		self.assertEqual(self.days(), {START: (1, Decimal(-20), Decimal(-20), Decimal(-20))})

	def current(self, **fields):
		from jarvis.payment_calendar.open_index.state import IndexState

		return IndexState(
			**{
				"company": self.fx.company,
				"build_version": BUILD,
				"window_set": 1,
				"building_version": 0,
				"invoice_wm": CLOCK,
				"lmin_receivable": 0,
				"lmax_receivable": 40,
				"lmin_payable": 0,
				"lmax_payable": 40,
				**fields,
			}
		)

	def building(self, **fields):
		return self.current(
			**{
				"build_version": 0,
				"building_version": BUILD + 1,
				"building_window_set": 1,
				"building_lmin_receivable": 0,
				"building_lmax_receivable": 40,
				"building_lmin_payable": 1,
				"building_lmax_payable": 0,
				"rebuild_start": {"invoice": str(CLOCK)},
				**fields,
			}
		)

	def empty(self, side="Receivable", **fields):
		return self.current(**{f"lmin_{side.lower()}": 1, f"lmax_{side.lower()}": 0, **fields})

	def updating(self, *keys):
		from jarvis.payment_calendar.v2.updating import UpdatingSet

		return UpdatingSet(frozenset(keys), frozenset(), None, False)

	def window(self, current, side="Receivable", **snapshot):
		from types import SimpleNamespace

		snap = SimpleNamespace(**{"state": current, "updating": self.updating(), **snapshot})
		return self.book.window_for(current, side, snap)

	def days(self, *, current=None, side="Receivable"):
		current = current or self.current()
		return self.book.due_days(self.fx.company, side, START, END, self.window(current, side), current)

	def rows(self, *, current=None, side="Receivable", names=None):
		current = current or self.current()
		return self.book.due_term_rows(
			self.fx.company, side, START, END, self.window(current, side), current, names=names
		)

	def bound(self, limit):
		return self.book.examined_bound(self.fx.company, self.current(), "Receivable", START, END, limit)

	def late_invoice(self):
		invoice = self.fx.with_due_dates(DUE, posting_date=DUE - timedelta(days=400))
		frappe.db.set_value(
			invoice.doctype, invoice.name, "creation", CLOCK - timedelta(days=10), update_modified=False
		)
		self.fx.set_invoice_change(invoice, CLOCK - timedelta(seconds=1))
		return invoice

	@staticmethod
	def row_amounts(row):
		return tuple(Decimal(row[field]) for field in ("net", "grand", "total"))

	@staticmethod
	def header_amounts(invoice):
		row = frappe.db.sql(
			"SELECT CAST(base_net_total AS CHAR), CAST(base_grand_total AS CHAR), CAST(base_rounded_total AS CHAR) "
			"FROM `tab{}` WHERE name = %s".format(invoice.doctype),
			(invoice.name,),
		)[0]
		return tuple(map(Decimal, row))

	@staticmethod
	def schedule_weights(invoice):
		from jarvis.payment_calendar.open_index.open_amounts import TermInput

		rows = frappe.db.sql(
			"SELECT idx, due_date, CAST(base_payment_amount AS CHAR) FROM `tabPayment Schedule` "
			"WHERE parent = %s ORDER BY idx",
			(invoice.name,),
		)
		return tuple(TermInput(idx, day, Decimal(weight)) for idx, day, weight in rows)

	@staticmethod
	def python_shares(amount, terms):
		from jarvis.payment_calendar.open_index.open_amounts import term_shares

		return tuple(term_shares(amount, terms, 2).values())


CLOCK = datetime(2037, 3, 20, 12)
START = date(2037, 3, 1)
END = date(2037, 4, 1)
DUE = date(2037, 3, 19)
OLD = CLOCK - timedelta(days=2)
BUILD = 71


class TestDueBookTransitions(TestCase):
	def setUp(self):
		from jarvis.payment_calendar.open_index import metrics
		from jarvis.payment_calendar.v2 import snapshot, sql_hints
		from jarvis.tests.pcal_v2_due_fixtures import DueFixtures

		require_calendar_test_site()
		self.enterContext(self._clock(CLOCK))
		self.addCleanup(frappe.set_user, frappe.session.user)
		frappe.set_user("Administrator")
		for clear in (metrics._reset_queue, snapshot.clear, sql_hints.clear):
			clear()
			self.addCleanup(clear)
		queue = patch.object(frappe, "enqueue", return_value=object())
		queue.start()
		self.addCleanup(queue.stop)
		self.fx = DueFixtures(f"_JPC2_{uuid4().hex[:12]}")
		self.addCleanup(self.clean)

	def test_fixture_imports_resolve(self):
		from jarvis.tests.pcal_v2_fixtures import V2Fixtures

		self.assertIsInstance(self.fx, V2Fixtures)

	def test_empty_side_first_invoice_calculating_until_flip(self):
		self.check_first_invoice(
			"Payable", lambda: self.fx.with_due_dates(DUE, side="Payable", posting_date=START)
		)

	def test_empty_side_paid_at_submit_first_invoice_calculating(self):
		self.check_first_invoice("Receivable", lambda: self.fx.pos_consolidation()[1], paid=True)

	def check_first_invoice(self, side, submit, *, paid=False):
		from jarvis.payment_calendar.open_index import delta, rebuild
		from jarvis.payment_calendar.open_index.constants import DOCTYPE_OPEN_ITEM
		from jarvis.payment_calendar.v2 import due_book, open_reads

		company = self.fx.company
		other_side = "Payable" if side == "Receivable" else "Receivable"
		self.fx.invoice(side=other_side)
		frappe.db.commit()
		self.assertTrue(rebuild.start_rebuild(company, "first_fill"))
		current = self.finish_rebuild()
		snap = open_reads.snapshot(company)
		self.assertIs(due_book.window_for(current, side, snap), due_book.Window.EMPTY)

		with self._clock(CLOCK + timedelta(seconds=1)):
			invoice = submit()
			frappe.db.commit()
			snap = open_reads.snapshot(company)
			self.assertIn((invoice.doctype, invoice.name), snap.updating.vouchers)
			self.assertIsNone(due_book.window_for(snap.state, side, snap))
			frappe.db.rollback()

			self.assertEqual(delta.run_delta(company).status, delta.REBUILD_STARTED)
			snap = open_reads.snapshot(company)
			self.assertNotIn((invoice.doctype, invoice.name), snap.updating.vouchers)
			self.assertTrue(snap.state.building_version)
			item = frappe.db.exists(
				DOCTYPE_OPEN_ITEM,
				{
					"company": company,
					"build_version": current.build_version,
					"side": side,
					"voucher_no": invoice.name,
				},
			)
			self.assertEqual(bool(item), not paid)
			self.assertIsNone(due_book.window_for(snap.state, side, snap))

			current = self.finish_rebuild()
			snap = open_reads.snapshot(company)
			window = due_book.window_for(current, side, snap)
			self.assertIsInstance(window, due_book.Window)
			self.assertIsNot(window, due_book.Window.EMPTY)
			days = due_book.due_days(company, side, START, END + timedelta(days=31), window, current)
			self.assertEqual(sum(row.total for row in days.values()), Decimal(100))

	@staticmethod
	def _clock(moment):
		from erpnext.stock.doctype.item import item

		from jarvis.payment_calendar.open_index import (
			book_month,
			change_sources,
			delta,
			rebuild,
			rebuild_flip,
			state,
			writer,
		)
		from jarvis.tests import pcal_v2_fixtures
		from jarvis.tests.pcal_v2_open_fixtures import freeze_site_time

		# POS closing and its fixture both read now_datetime directly.
		return freeze_site_time(
			moment,
			frappe.utils,
			naming,
			pcal_v2_fixtures,
			book_month,
			change_sources,
			delta,
			rebuild,
			rebuild_flip,
			state,
			writer,
			item,
		)

	def finish_rebuild(self):
		from jarvis.payment_calendar.open_index import rebuild, state

		for _ in range(8):
			frappe.db.rollback()
			current = state.get(self.fx.company)
			outcome = rebuild.run_rebuild_slice(self.fx.company, current.building_version)
			if outcome == rebuild.FLIPPED:
				return state.get(self.fx.company)
			self.assertIn(outcome, (rebuild.REPLAY, rebuild.CONTINUE))
		self.fail("The rebuild did not flip")

	def clean(self):
		from jarvis.payment_calendar.open_index.keys import company_prefix
		from jarvis.tests.test_pcal_v2_rebuild import _wipe

		_wipe(self.fx.company)
		self.fx.cleanup()
		frappe.db.commit()
		for key in frappe.cache.scan_iter(match=f"{company_prefix(self.fx.company)}:*"):
			frappe.cache.delete(key)
