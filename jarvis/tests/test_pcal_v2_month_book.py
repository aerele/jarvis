# PLAN-QUESTION: §1.1 leaves BookSums and the posting cursor fields open.
# Use count/net/grand/total and an after pair of (posting_date, voucher_no).
"""Posting Date book checks on a disposable Frappe test site."""

from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4

import frappe
from erpnext.accounts.report.purchase_register import purchase_register
from erpnext.accounts.report.sales_register import sales_register
from erpnext.stock.doctype.item import item
from frappe.model import naming

from jarvis.payment_calendar.open_index import metrics
from jarvis.payment_calendar.open_index.constants import INVOICE_DOCTYPE
from jarvis.payment_calendar.v2 import constants, month_book, sql_hints
from jarvis.tests.payment_calendar_fixtures import require_calendar_test_site
from jarvis.tests.pcal_v2_book_fixtures import BookFixtures
from jarvis.tests.pcal_v2_fixtures import V2Fixtures
from jarvis.tests.pcal_v2_open_fixtures import freeze_site_time

START = date(2037, 3, 1)
END = date(2037, 4, 1)
POSTED = date(2037, 3, 12)

# Indexed columns from the standard DocTypes and the Payment Ledger Entry controller.
# Frappe can use either field or field_index for a single search_index column.
CORE_INDEX_COLUMNS = {
	"Sales Invoice": "customer debit_to inter_company_invoice_reference posting_date project return_against",
	"Purchase Invoice": "bill_no credit_to posting_date release_date return_against supplier",
	"Payment Schedule": "parent",
	"Payment Ledger Entry": (
		"account against_voucher_no against_voucher_type company party party_type "
		"posting_date voucher_detail_no voucher_no voucher_type"
	),
}


class TestMonthBookQueries(TestCase):
	def setUp(self):
		sql_hints.clear()
		self.addCleanup(sql_hints.clear)

	def test_fixture_imports_resolve(self):
		self.assertTrue(issubclass(BookFixtures, V2Fixtures))

	def test_index_resolved_by_column_name_or_suffix(self):
		for index in ("posting_date", "posting_date_index", None):
			with self.subTest(index=index):
				sql_hints.clear()
				db = Mock()
				db.get_column_index.return_value = {"Key_name": index} if index else None
				with (
					patch.object(frappe, "db", db),
					patch.object(frappe, "local", SimpleNamespace(site="test_jarvis")),
					patch.object(frappe, "logger") as logger,
					patch.object(metrics, "queue_alert") as alert,
				):
					expected = f" FORCE INDEX (`{index}`) " if index else " "
					for _ in range(2):
						self.assertEqual(
							sql_hints.index_for("_JPC2_index", "Sales Invoice", "posting_date"), expected
						)
					db.get_column_index.assert_called_once_with("tabSales Invoice", "posting_date")
					if index is None:
						alert.assert_called_once_with(
							"index_missing", "_JPC2_index", "doctype=Sales Invoice column=posting_date"
						)
						logger.return_value.warning.assert_called_once()
						self.assertNotIn("_JPC2_index", str(logger.return_value.warning.call_args))
					else:
						alert.assert_not_called()

	def test_request_path_select_has_statement_cap(self):
		db = Mock(db_type="mariadb")
		with (
			patch.object(frappe, "db", db),
			patch.object(frappe, "local", SimpleNamespace(site="test_jarvis")),
			patch.object(month_book.voucher_build, "precisions", return_value=(2, 2)),
			patch.object(sql_hints, "index_for", return_value=" "),
		):
			db.sql.return_value = [(0,)]
			month_book.examined_bound("_JPC2_bound", "Receivable", START, END, 1)
			db.sql.return_value = []
			month_book.posting_days("_JPC2_bound", "Payable", START, END)
			month_book.posting_rows("_JPC2_bound", "Payable", START, END, "asc", 1, None)
			prefix = f"SET STATEMENT max_statement_time = {constants.SYNC_STATEMENT_S} FOR SELECT"
			self.assertEqual(len(db.sql.call_args_list), 3)
			for call in db.sql.call_args_list:
				self.assertTrue(call.args[0].startswith(prefix))
			frappe.local.job = {"job_name": "compute_month"}
			month_book.posting_days("_JPC2_bound", "Payable", START, END)
			self.assertTrue(db.sql.call_args.args[0].startswith("SELECT"))


class TestMonthBookSite(TestCase):
	@classmethod
	def setUpClass(cls):
		require_calendar_test_site()
		cls.enterClassContext(freeze_site_time(datetime(2037, 3, 20, 12), naming, item))
		user = frappe.session.user
		frappe.set_user("Administrator")
		cls.addClassCleanup(frappe.set_user, user)
		frappe.db.savepoint("pcal_month_book_class")
		cls.addClassCleanup(frappe.db.rollback, save_point="pcal_month_book_class")
		prefix = "_JPC2_" + uuid4().hex[:12]
		cls.fx = BookFixtures(prefix)

	def setUp(self):
		sql_hints.clear()
		metrics._reset_queue()
		frappe.db.savepoint("pcal_month_book_test")
		self.addCleanup(frappe.db.rollback, save_point="pcal_month_book_test")
		self.addCleanup(metrics._reset_queue)
		self.addCleanup(sql_hints.clear)

	def test_register_parity_per_column(self):
		for side, report, amount_field in (
			("Receivable", sales_register, "debit"),
			("Payable", purchase_register, "credit"),
		):
			with self.subTest(side=side):
				invoice = self.fx.inclusive_tax_invoice(side=side, posting_date=POSTED)
				excluded = self.fx.invoice(side=side, posting_date=POSTED, terms=0)
				flag = "is_internal_customer" if side == "Receivable" else "is_internal_supplier"
				frappe.db.set_value(
					excluded.doctype, excluded.name, {flag: 1, "represents_company": self.fx.company}
				)
				_, register, *_ = report.execute(
					frappe._dict(company=self.fx.company, from_date=START, to_date=POSTED)
				)
				rows = {row["voucher_no"]: row for row in register}
				self.assertEqual(set(rows), {invoice.name, excluded.name})
				kept = rows[invoice.name]
				totals = self._days(side)[POSTED]
				self.assertEqual(totals.count, 1)
				self.assertEqual(totals.net, Decimal(str(kept["net_total"])))
				self.assertEqual(totals.grand, Decimal(str(kept["grand_total"])))
				self.assertEqual(totals.total, Decimal(str(kept[amount_field])))
				self.assertEqual(
					totals.grand - totals.net,
					Decimal(str(kept["tax_total" if side == "Receivable" else "total_tax"])),
				)
				self.assertNotEqual(totals.total, totals.grand)

	def test_k48_each_case(self):
		for side in INVOICE_DOCTYPE:
			cases = self.fx.k48_invoices(side=side)
			for key, invoice in cases.items():
				with self.subTest(side=side, case=key):
					days = self._days(side, names=[invoice.name])
					if key in {"other_company", "null", "empty"}:
						self.assertEqual(days[self.fx.today].count, 1)
					else:
						self.assertEqual(days, {})

	def test_opening_out(self):
		for side in INVOICE_DOCTYPE:
			with self.subTest(side=side):
				invoice = self.fx.opening_invoice(side=side)
				self.assertEqual(invoice.is_opening, "Yes")
				self.assertEqual(self._days(side), {})
				self.assertEqual(self._rows(side), [])

	def test_return_negative_on_posting_date(self):
		for side in INVOICE_DOCTYPE:
			with self.subTest(side=side):
				self.fx.invoice(side=side, posting_date=POSTED)
				note = self.fx.credit_note(side=side)
				frappe.db.set_value(note.doctype, note.name, "due_date", END)
				days = self._days(side)
				self.assertEqual(days[POSTED].net, Decimal("100"))
				self.assertEqual(
					days[self.fx.today], month_book.BookSums(1, Decimal(-20), Decimal(-20), Decimal(-20))
				)

	def test_explain_uses_resolved_posting_date_index(self):
		self.fx.invoice(posting_date=POSTED)
		resolved = frappe.db.get_column_index("tabSales Invoice", "posting_date").Key_name
		with patch.object(frappe.db, "sql", wraps=frappe.db.sql) as sql:
			self._days()
		query, params = sql.call_args.args
		select = query.split(" FOR ", 1)[-1]
		plan = frappe.db.sql("EXPLAIN " + select, params, as_dict=True)
		self.assertEqual(plan[0]["key"], resolved)
		self.assertEqual(plan[0]["type"], "range")

	def test_decimal_from_char_every_money_column(self):
		first = self.fx.invoice(posting_date=POSTED)
		second = self.fx.invoice(posting_date=POSTED)
		self.fx.invoice(posting_date=date(2037, 3, 13))
		row, _, latest = self._rows()
		names = sorted([first.name, second.name])
		self.assertEqual(row.voucher_no, names[0])
		with patch.object(frappe.db, "sql", wraps=frappe.db.sql) as sql:
			totals = self._days()[POSTED]
			new_rows = month_book.posting_rows(
				self.fx.company, "Receivable", START, END, "asc", 1, (row.posting_date, row.voucher_no)
			)
		for field in ("net", "grand", "total"):
			self.assertIsInstance(getattr(totals, field), Decimal)
		for field in ("net", "grand", "total", "party_net", "party_grand", "party_total"):
			self.assertIsInstance(row[field], str)
		self.assertEqual([result.voucher_no for result in new_rows], names[1:])
		self.assertEqual(latest.posting_date, date(2037, 3, 13))
		query = sql.call_args.args[0]
		self.assertIn(" OR ", query)
		self.assertIn("ORDER BY", query)
		self.assertIn("LIMIT", query)
		self.assertNotIn("OFFSET", query)
		descending = month_book.posting_rows(self.fx.company, "Receivable", START, END, "desc", 1, None)
		self.assertEqual(descending[0].voucher_no, latest.voucher_no)
		next_page = month_book.posting_rows(
			self.fx.company, "Receivable", START, END, "desc", 2, (latest.posting_date, latest.voucher_no)
		)
		self.assertEqual([result.voucher_no for result in next_page], names)

	def test_no_core_index_added(self):
		is_v15 = frappe.__version__.split(".", 1)[0] == "15"
		has_lending = "lending" in frappe.get_installed_apps()
		for doctype, single_columns in CORE_INDEX_COLUMNS.items():
			with self.subTest(doctype=doctype):
				expected = {("PRIMARY", True, ("name",))}
				for column in single_columns.split():
					expected.add((column, False, (column,)))
				if doctype != "Payment Schedule":
					stamp = "modified" if is_v15 else "creation"
					expected.add((stamp, False, (stamp,)))
				if doctype == "Sales Invoice" and has_lending:
					# Lending installs value_date with search_index enabled.
					expected.add(("value_date", False, ("value_date",)))
				if doctype == "Purchase Invoice":
					# ERPNext indexes it from frappe/erpnext#71529 (Dec 2026); older ERPNext does not.
					reference = frappe.get_meta(doctype).get_field("inter_company_invoice_reference")
					if reference and reference.search_index:
						expected.add((reference.fieldname, False, (reference.fieldname,)))
				if doctype == "Payment Ledger Entry":
					for column in ("voucher_no", "against_voucher_no"):
						type_column = column.removesuffix("_no") + "_type"
						expected.add((f"{column}_{type_column}_index", False, (column, type_column)))
				rows = frappe.db.sql(f"SHOW INDEX FROM `tab{doctype}`", as_dict=True)
				indexes = {}
				for row in sorted(rows, key=lambda row: row.Seq_in_index):
					indexes.setdefault((row.Key_name, not row.Non_unique), []).append(row.Column_name)
				actual = {
					(name.removesuffix("_index") if len(columns) == 1 else name, unique, tuple(columns))
					for (name, unique), columns in indexes.items()
				}
				self.assertEqual(len(actual), len(indexes))
				self.assertEqual(actual, expected)

	def test_examined_bound_counts_other_company_rows(self):
		self.fx.seed_peer_postings(8, POSTED)
		self.assertEqual(month_book.examined_bound(self.fx.company, "Receivable", START, END, 3), 4)
		self.assertEqual(self._days(), {})

	def test_names_path_by_primary_key_no_range(self):
		first = self.fx.invoice(posting_date=POSTED)
		second = self.fx.invoice(posting_date=POSTED)
		with (
			patch.object(month_book, "PS_PARENT_CHUNK", 1),
			patch.object(sql_hints, "index_for") as resolve,
			patch.object(frappe.db, "sql", wraps=frappe.db.sql) as sql,
		):
			days = self._days(names=[first.name, second.name, first.name])
		self.assertEqual(days[POSTED], month_book.BookSums(2, Decimal(200), Decimal(200), Decimal(200)))
		resolve.assert_not_called()
		queries = [call.args[0] for call in sql.call_args_list if "`tabSales Invoice`" in call.args[0]]
		self.assertEqual(len(queries), 2)
		for query in queries:
			self.assertIn("FORCE INDEX (PRIMARY)", query)
			self.assertIn("name IN", query)

	def test_names_path_keeps_posting_date_filter(self):
		first = self.fx.invoice(posting_date=POSTED)
		outside = self.fx.invoice(posting_date=END)
		self.assertEqual(self._days(names=[first.name, outside.name])[POSTED].count, 1)
		self.assertEqual(set(self._days(names=[first.name, outside.name])), {POSTED})
		self.assertEqual(self._days(names=[]), {})

	def test_precision_excess_alert_once(self):
		for _ in range(2):
			invoice = self.fx.invoice(posting_date=POSTED)
			frappe.db.set_value(invoice.doctype, invoice.name, "base_net_total", Decimal("99.994"))
		# Use the actual alert queue and flush, with an in-memory copy of the one-day window.
		with (
			patch.object(month_book.voucher_build, "precisions", return_value=(2, 2)),
			patch.object(metrics.read_log, "window_open", side_effect=[True, False]),
			patch.object(metrics.read_log, "close_window") as close,
			patch.object(frappe, "log_error") as log_error,
			patch.object(frappe.db, "commit"),
		):
			for _ in range(2):
				self.assertEqual(self._days()[POSTED].net, Decimal("199.988"))
				metrics.flush_alerts()
		close.assert_called_once()
		self.assertEqual(close.call_args.args[2], metrics.ALERT_WINDOW_S)
		log_error.assert_called_once()
		self.assertEqual(log_error.call_args.kwargs["title"], "jarvis.payment_calendar.precision_excess")
		self.assertNotIn(self.fx.company, log_error.call_args.kwargs["message"])

	def test_company_isolation(self):
		own = self.fx.invoice(posting_date=POSTED)
		peer_names = self.fx.seed_peer_postings(2, POSTED)
		self.assertEqual(self._days()[POSTED].count, 1)
		self.assertEqual(self._days(names=peer_names), {})
		self.assertEqual([row.voucher_no for row in self._rows()], [own.name])

	def _days(self, side="Receivable", **kwargs):
		return month_book.posting_days(self.fx.company, side, START, END, **kwargs)

	def _rows(self, side="Receivable"):
		return month_book.posting_rows(self.fx.company, side, START, END, "asc", 3, None)
