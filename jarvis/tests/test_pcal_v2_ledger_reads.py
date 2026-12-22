"""R1a-AC12: the open-item index ledger reads (S-2, S-7, G-7, E-d, rev 6.14 R16, B9, A10)."""

from decimal import Decimal
from itertools import pairwise
from sqlite3 import connect
from unittest import TestCase
from unittest.mock import patch

import frappe

from jarvis.payment_calendar import read_log
from jarvis.payment_calendar.open_index import constants as c
from jarvis.payment_calendar.open_index import ledger_reads, metrics, voucher_build
from jarvis.tests.payment_calendar_fixtures import CalendarFixtures, require_calendar_test_site

PLE_AGAINST_INDEX = "against_voucher_no_against_voucher_type_index"
PLE_VOUCHER_INDEX = "voucher_no_voucher_type_index"
BIG = "123456789012.123456789"  # 21 significant digits: a float cannot hold it


REPORT_LINE_CASES = (
	("Employee", "Receivable", "Employee", False),
	("NullPartyType", "Receivable", None, False),
	("EmptyPartyType", "Receivable", "", True),
	("PayableEmployee", "Payable", "Employee", True),
	("Customer", "Receivable", "Customer", True),
	("NullAccountType", None, "Employee", True),
)


class ReportLinesCase(TestCase):
	def test_report_lines_predicate(self):
		db = connect(":memory:")
		self.addCleanup(db.close)
		db.execute("CREATE TABLE ple (name TEXT, account_type TEXT, party_type TEXT)")
		db.executemany("INSERT INTO ple VALUES (?, ?, ?)", [row[:3] for row in REPORT_LINE_CASES])
		rows = db.execute(f"SELECT name FROM ple WHERE {ledger_reads.REPORT_LINES}")
		self.assertEqual({name for (name,) in rows}, {name for name, _, _, kept in REPORT_LINE_CASES if kept})


class LedgerReadsCase(TestCase):
	def setUp(self):
		require_calendar_test_site()
		frappe.set_user("Administrator")
		self.a = CalendarFixtures()
		self.b = CalendarFixtures()
		self.inv_a = self.a.invoice((40, 60), side="Payable", paid=30, credit=10)
		self.inv_b = self.b.invoice((70, 30), side="Payable", paid=20)
		self.statements = []
		ledger_reads._INDEX_PRESENT.clear()
		self.addCleanup(ledger_reads._INDEX_PRESENT.clear)
		self.addCleanup(patch.stopall)
		metrics._reset_queue()
		self.addCleanup(metrics._reset_queue)
		real = ledger_reads._select

		def record(sql, values):
			self.statements.append((sql, values))
			return real(sql, values)

		patch.object(ledger_reads, "_select", record).start()

	def tearDown(self):
		frappe.db.rollback()

	def test_report_lines_apply_to_each_ledger_read(self):
		fx = self.a
		target = fx.prefix + "Target"
		names = set()
		expected = set()
		parties = []
		for suffix, side, party_type, kept in REPORT_LINE_CASES:
			name = fx.prefix + suffix
			names.add(name)
			if kept:
				expected.add(name)
			parties.append((party_type, name))
			fx.voucher_lines(
				"Journal Entry",
				name,
				[
					{
						"suffix": suffix,
						"amount": 10,
						"account_type": side,
						"party_type": party_type,
						"party": name,
						"against_voucher_type": "Sales Invoice",
						"against_voucher_no": target,
					}
				],
			)

		company = fx.company
		invoice_key = ("Sales Invoice", target)
		keys = [("Journal Entry", name) for name in names]
		with self.subTest(read="invoice"):
			rows = ledger_reads.ple_for_invoices(company, "Receivable", [target]).get(target, [])
			self.assertEqual({row.name for row in rows}, expected)
		with self.subTest(read="voucher"):
			self.assertEqual({name for _, name in ledger_reads.ple_for_vouchers(company, keys)}, expected)
		with self.subTest(read="against"):
			rows = ledger_reads.ple_for_vouchers(company, [invoice_key], by="against").get(invoice_key, [])
			self.assertEqual({row.name for row in rows}, expected)
		with self.subTest(read="presence"):
			self.assertEqual({row[1] for row in ledger_reads.ple_keys_any_state(company, keys)}, expected)
		with self.subTest(read="balances"):
			self.assertEqual({row.party for row in ledger_reads.party_balances(company, parties)}, expected)

		employee_key = ("Journal Entry", fx.prefix + "Employee")
		writer = frappe._dict(
			voucher_type="Payment Entry",
			voucher_no=fx.prefix + "Writer",
			against_voucher_type=employee_key[0],
			against_voucher_no=employee_key[1],
		)
		self.assertEqual(
			voucher_build._targets_without_rows(company, {("Payment Entry", writer.voucher_no): [writer]}),
			{employee_key},
		)

	def plant_foreign_ple(self, suffix="Foreign", **extra):
		"""A ledger row of company B that points at company A's invoice and party."""
		return self.b.ple(
			suffix,
			"Payment Entry",
			self.inv_a,
			-5,
			"Payable",
			party=self.a.supplier,
			account=self.b.payable,
			**extra,
		)

	# -- B9: company isolation ------------------------------------------------------------------

	def test_company_isolation_each_read(self):
		self.plant_foreign_ple()
		foreign_voucher = self.b.prefix + "Foreign"
		sch = self.a.prefix + "Term1_0"
		self.assertTrue(frappe.db.exists("Payment Schedule", sch))

		rows_a = ledger_reads.ple_for_invoices(self.a.company, "Payable", [self.inv_a])[self.inv_a]
		rows_b = ledger_reads.ple_for_invoices(self.b.company, "Payable", [self.inv_a])[self.inv_a]
		self.assertTrue(rows_a)
		self.assertEqual({r.voucher_no for r in rows_b}, {foreign_voucher})
		self.assertNotIn(foreign_voucher, {r.voucher_no for r in rows_a})

		key_a = ("Purchase Invoice", self.inv_a)
		self.assertTrue(ledger_reads.ple_for_vouchers(self.a.company, [key_a]))
		self.assertEqual(ledger_reads.ple_for_vouchers(self.b.company, [key_a]), {})
		key_foreign = ("Payment Entry", foreign_voucher)
		self.assertEqual(ledger_reads.ple_for_vouchers(self.a.company, [key_foreign]), {})
		self.assertTrue(ledger_reads.ple_for_vouchers(self.b.company, [key_foreign]))

		self.assertTrue(ledger_reads.ple_keys_any_state(self.a.company, [key_a]))
		self.assertEqual(ledger_reads.ple_keys_any_state(self.b.company, [key_a]), set())

		for names, owner, other in (([self.inv_a], self.a.company, self.b.company),):
			self.assertEqual(set(ledger_reads.invoice_headers(owner, "Purchase Invoice", names)), set(names))
			self.assertEqual(ledger_reads.invoice_headers(other, "Purchase Invoice", names), {})
			self.assertEqual(set(ledger_reads.schedules(owner, "Purchase Invoice", names)), set(names))
			self.assertEqual(ledger_reads.schedules(other, "Purchase Invoice", names), {})

		returned = self.a.prefix + "Return1"
		self.assertEqual(
			ledger_reads.returns_against(self.a.company, "Purchase Invoice", [returned]),
			{returned: self.inv_a},
		)
		self.assertEqual(ledger_reads.returns_against(self.b.company, "Purchase Invoice", [returned]), {})

		party_key = ("Supplier", self.a.supplier)
		sums_a = ledger_reads.party_balances(self.a.company, [party_key])
		sums_b = ledger_reads.party_balances(self.b.company, [party_key])
		self.assertEqual({r.against_voucher_no for r in sums_a}, {self.inv_a})
		self.assertEqual(sum(r.amount for r in sums_a), Decimal(100 - 30 - 10))
		self.assertEqual(sum(r.amount for r in sums_b), Decimal(-5))

	# -- S-2, S-7: bounded keys, existing indexes ----------------------------------------------

	def test_explain_uses_index_each_read(self):
		key = ("Purchase Invoice", self.inv_a)
		reads = (
			(
				lambda: ledger_reads.ple_for_invoices(self.a.company, "Payable", [self.inv_a]),
				PLE_AGAINST_INDEX,
			),
			(lambda: ledger_reads.ple_for_vouchers(self.a.company, [key]), PLE_VOUCHER_INDEX),
			(lambda: ledger_reads.ple_for_vouchers(self.a.company, [key], by="against"), PLE_AGAINST_INDEX),
			(lambda: ledger_reads.ple_keys_any_state(self.a.company, [key]), PLE_VOUCHER_INDEX),
			(
				lambda: ledger_reads.invoice_headers(self.a.company, "Purchase Invoice", [self.inv_a]),
				"PRIMARY",
			),
			(lambda: ledger_reads.schedules(self.a.company, "Purchase Invoice", [self.inv_a]), "parent"),
			(
				lambda: ledger_reads.returns_against(
					self.a.company, "Purchase Invoice", [self.a.prefix + "Return1", self.inv_a]
				),
				"PRIMARY",
			),
			(lambda: ledger_reads.party_balances(self.a.company, [("Supplier", self.a.supplier)]), "party"),
		)
		for read, expected_key in reads:
			self.statements.clear()
			read()
			self.assertEqual(len(self.statements), 1, expected_key)
			sql, values = self.statements[0]
			plan = frappe.db.sql("EXPLAIN " + sql, values, as_dict=True)
			keys = {row["key"] for row in plan}
			self.assertIn(expected_key, keys, (expected_key, plan))
			self.assertNotIn(None, keys, (expected_key, plan))

	def test_parent_chunk_1000(self):
		names = [f"NOPE-{i}" for i in range(c.PS_PARENT_CHUNK + 1)]
		key_names = [("Purchase Invoice", n) for n in names]
		calls = (
			lambda: ledger_reads.ple_for_invoices(self.a.company, "Payable", names),
			lambda: ledger_reads.ple_for_vouchers(self.a.company, key_names),
			lambda: ledger_reads.ple_keys_any_state(self.a.company, key_names),
			lambda: ledger_reads.invoice_headers(self.a.company, "Purchase Invoice", names),
			lambda: ledger_reads.schedules(self.a.company, "Purchase Invoice", names),
			lambda: ledger_reads.returns_against(self.a.company, "Purchase Invoice", names),
			lambda: ledger_reads.party_balances(self.a.company, [("Supplier", n) for n in names]),
		)
		for call in calls:
			self.statements.clear()
			call()
			self.assertEqual(len(self.statements), 2)
			for _sql, values in self.statements:
				lists = [v for v in values.values() if isinstance(v, tuple)]
				self.assertTrue(lists)
				self.assertTrue(all(len(v) <= c.PS_PARENT_CHUNK for v in lists))
		self.assertEqual(ledger_reads.ple_for_invoices(self.a.company, "Payable", []), {})
		self.assertEqual(ledger_reads.schedules(self.a.company, "Purchase Invoice", []), {})

	def test_unknown_doctype_refused(self):
		with self.assertRaises(ValueError):
			ledger_reads.invoice_headers(self.a.company, "Payment Entry", [self.inv_a])
		with self.assertRaises(ValueError):
			ledger_reads.ple_for_invoices(self.a.company, "Both", [self.inv_a])

	# -- G-7: Decimal, never float ----------------------------------------------------------------

	def test_decimal_not_float(self):
		self.b.ple(
			"Big", "Payment Entry", self.inv_b, 1, "Payable", party=self.b.supplier, account=self.b.payable
		)
		# db_insert rounds to the field precision; write the 9 decimals straight into the column
		frappe.db.sql(
			"UPDATE `tabPayment Ledger Entry` SET amount = %s, amount_in_account_currency = %s WHERE name = %s",
			(BIG, BIG, self.b.prefix + "Big"),
		)
		rows = ledger_reads.ple_for_invoices(self.b.company, "Payable", [self.inv_b])[self.inv_b]
		big = [r for r in rows if r.voucher_no == self.b.prefix + "Big"][0]
		self.assertEqual(big.amount, Decimal(BIG))
		self.assertEqual(big.amount_in_account_currency, Decimal(BIG))
		for row in rows:
			self.assertIsInstance(row.amount, Decimal)
		balance = ledger_reads.party_balances(self.b.company, [("Supplier", self.b.supplier)])
		self.assertTrue(all(isinstance(r.amount, Decimal) for r in balance))
		self.assertEqual(sum(r.amount for r in balance), Decimal(BIG) + 100 - 20)
		header = ledger_reads.invoice_headers(self.b.company, "Purchase Invoice", [self.inv_b])[self.inv_b]
		self.assertEqual(header.base_grand_total, Decimal(100))
		self.assertIsInstance(header.base_grand_total, Decimal)
		term = ledger_reads.schedules(self.b.company, "Purchase Invoice", [self.inv_b])[self.inv_b][0]
		self.assertIsInstance(term.base_payment_amount, Decimal)
		self.assertIsInstance(term.paid_amount, Decimal)

	# -- E-d, A10: delinked rows --------------------------------------------------------------------

	def test_delinked_excluded_from_amounts(self):
		self.b.ple(
			"Gone",
			"Payment Entry",
			self.inv_b,
			-50,
			"Payable",
			party=self.b.supplier,
			account=self.b.payable,
		)
		frappe.db.set_value("Payment Ledger Entry", self.b.prefix + "Gone", "delinked", 1)
		gone = self.b.prefix + "Gone"
		rows = ledger_reads.ple_for_invoices(self.b.company, "Payable", [self.inv_b])[self.inv_b]
		self.assertNotIn(gone, {r.voucher_no for r in rows})
		self.assertEqual(ledger_reads.ple_for_vouchers(self.b.company, [("Payment Entry", gone)]), {})
		sums = ledger_reads.party_balances(self.b.company, [("Supplier", self.b.supplier)])
		self.assertEqual(sum(r.amount for r in sums), Decimal(100 - 20))

	def test_keys_any_state_includes_delinked(self):
		gone = self.b.prefix + "Gone"
		self.b.ple(
			"Gone",
			"Payment Entry",
			self.inv_b,
			-50,
			"Payable",
			party=self.b.supplier,
			account=self.b.payable,
		)
		frappe.db.set_value("Payment Ledger Entry", gone, "delinked", 1)
		keys = ledger_reads.ple_keys_any_state(self.b.company, [("Payment Entry", gone)])
		self.assertEqual(keys, {("Payment Entry", gone, "Purchase Invoice", self.inv_b)})
		self.statements.clear()
		ledger_reads.ple_keys_any_state(self.b.company, [("Payment Entry", gone)])
		sql = self.statements[0][0].lower()
		self.assertNotIn("amount", sql)
		self.assertNotIn("delinked", sql)

	# -- R16: no finance-book filter ----------------------------------------------------------------

	def test_no_finance_book_filter(self):
		self.b.ple(
			"FB",
			"Payment Entry",
			self.inv_b,
			-7,
			"Payable",
			party=self.b.supplier,
			account=self.b.payable,
			finance_book="Some Book",
		)
		fb = self.b.prefix + "FB"
		rows = ledger_reads.ple_for_invoices(self.b.company, "Payable", [self.inv_b])[self.inv_b]
		self.assertIn(fb, {r.voucher_no for r in rows})
		sums = ledger_reads.party_balances(self.b.company, [("Supplier", self.b.supplier)])
		self.assertEqual(sum(r.amount for r in sums), Decimal(100 - 20 - 7))
		for sql, _values in self.statements:
			self.assertNotIn("finance_book", sql.lower())

	# -- header, schedule and return shapes -----------------------------------------------------------

	def test_headers_only_submitted(self):
		frappe.db.set_value("Purchase Invoice", self.inv_b, "docstatus", 2)
		self.assertEqual(ledger_reads.invoice_headers(self.b.company, "Purchase Invoice", [self.inv_b]), {})
		self.assertEqual(ledger_reads.schedules(self.b.company, "Purchase Invoice", [self.inv_b]), {})

	def test_header_fields(self):
		header = ledger_reads.invoice_headers(self.a.company, "Purchase Invoice", [self.inv_a])[self.inv_a]
		self.assertEqual(header.party_type, "Supplier")
		self.assertEqual(header.party, self.a.supplier)
		self.assertEqual(header.account, self.a.payable)
		self.assertEqual(header.company, self.a.company)
		self.assertEqual(header.is_return, 0)
		self.assertEqual(header.on_hold, 0)

	def test_returns_only_folding_returns(self):
		returned = self.a.prefix + "Return1"
		own = self.a.insert(
			"Purchase Invoice",
			"SelfReturn",
			company=self.a.company,
			supplier=self.a.supplier,
			posting_date=self.a.today,
			docstatus=1,
			is_return=1,
			return_against=self.inv_a,
			update_outstanding_for_self=1,
		)
		result = ledger_reads.returns_against(self.a.company, "Purchase Invoice", [returned, own, self.inv_a])
		self.assertEqual(result, {returned: self.inv_a})

	def test_schedule_rows_in_report_order(self):
		frappe.db.set_value("Payment Schedule", self.a.prefix + "Term1_1", "paid_amount", 5)
		terms = ledger_reads.schedules(self.a.company, "Purchase Invoice", [self.inv_a])[self.inv_a]
		self.assertEqual([t.idx for t in terms], [2, 1])  # paid_amount desc, due_date, idx

	def test_returns_have_no_schedule_rows(self):
		returned = self.a.prefix + "Return1"
		self.a.insert(
			"Payment Schedule",
			"ReturnTerm",
			parent=returned,
			parenttype="Purchase Invoice",
			parentfield="payment_schedule",
			due_date=self.a.today,
			payment_amount=-10,
			base_payment_amount=-10,
			idx=1,
		)
		self.assertEqual(ledger_reads.schedules(self.a.company, "Purchase Invoice", [returned]), {})

	# -- the "against" mode: rows that settle a voucher ----------------------------------------------

	def settled_payment(self, fx, suffix="Pe"):
		"""A Payment Entry with its own row, and a Journal Entry row settling it."""
		pe, je = fx.prefix + suffix, fx.prefix + suffix + "Je"
		own = {"suffix": suffix + "Own", "amount": -100, "against_voucher_type": "Payment Entry"}
		fx.voucher_lines("Payment Entry", pe, [{**own, "against_voucher_no": pe}])
		fx.voucher_lines(
			"Journal Entry",
			je,
			[
				{
					"suffix": suffix + "JeRow",
					"amount": 40,
					"against_voucher_type": "Payment Entry",
					"against_voucher_no": pe,
				}
			],
		)
		return pe, je

	def test_against_mode_returns_settling_rows(self):
		pe, je = self.settled_payment(self.a)
		key = ("Payment Entry", pe)
		settling = ledger_reads.ple_for_vouchers(self.a.company, [key], by="against")[key]
		self.assertEqual({r.voucher_no for r in settling}, {pe, je})
		self.assertEqual(sum(r.amount for r in settling), Decimal(-60))
		self.assertTrue(all(isinstance(r.amount, Decimal) for r in settling))
		written = ledger_reads.ple_for_vouchers(self.a.company, [key])[key]
		self.assertEqual({r.voucher_no for r in written}, {pe})
		self.assertEqual(ledger_reads.ple_for_vouchers(self.a.company, [key], by="voucher"), {key: written})

	def test_against_mode_company_isolation(self):
		pe, je = self.settled_payment(self.a)
		self.b.voucher_lines(
			"Journal Entry",
			self.b.prefix + "ForeignJe",
			[
				{
					"suffix": "ForeignJeRow",
					"amount": 9,
					"against_voucher_type": "Payment Entry",
					"against_voucher_no": pe,
				}
			],
		)
		key = ("Payment Entry", pe)
		rows_a = ledger_reads.ple_for_vouchers(self.a.company, [key], by="against")[key]
		rows_b = ledger_reads.ple_for_vouchers(self.b.company, [key], by="against")[key]
		self.assertEqual({r.voucher_no for r in rows_a}, {pe, je})
		self.assertEqual({r.voucher_no for r in rows_b}, {self.b.prefix + "ForeignJe"})

	def test_against_mode_skips_delinked(self):
		pe, je = self.settled_payment(self.a)
		frappe.db.set_value("Payment Ledger Entry", self.a.prefix + "PeJeRow", "delinked", 1)
		key = ("Payment Entry", pe)
		rows = ledger_reads.ple_for_vouchers(self.a.company, [key], by="against")[key]
		self.assertEqual({r.voucher_no for r in rows}, {pe})

	def test_unknown_mode_refused(self):
		with self.assertRaises(ValueError):
			ledger_reads.ple_for_vouchers(self.a.company, [("Payment Entry", "X")], by="both")

	# -- FORCE INDEX safety --------------------------------------------------------------------------

	def test_forced_indexes_exist_on_site(self):
		for index in (PLE_AGAINST_INDEX, PLE_VOUCHER_INDEX, "party"):
			self.assertTrue(frappe.db.has_index("tabPayment Ledger Entry", index), index)

	def test_force_index_present_is_forced_once(self):
		with patch.object(frappe.db, "has_index", wraps=frappe.db.has_index) as probe:
			ledger_reads.ple_for_invoices(self.a.company, "Payable", [self.inv_a])
			ledger_reads.ple_for_invoices(self.a.company, "Payable", [self.inv_a])
		self.assertEqual(probe.call_count, 1)
		for sql, _values in self.statements:
			self.assertIn(f"FORCE INDEX ({PLE_AGAINST_INDEX})", sql)

	def test_force_index_absent_falls_back(self):
		real = frappe.db.has_index
		missing = {PLE_AGAINST_INDEX, PLE_VOUCHER_INDEX, "party"}
		with patch.object(
			frappe.db, "has_index", lambda table, index: () if index in missing else real(table, index)
		):
			by_invoice = ledger_reads.ple_for_invoices(self.a.company, "Payable", [self.inv_a])
			by_voucher = ledger_reads.ple_for_vouchers(self.a.company, [("Purchase Invoice", self.inv_a)])
			by_against = ledger_reads.ple_for_vouchers(
				self.a.company, [("Purchase Invoice", self.inv_a)], by="against"
			)
			keys = ledger_reads.ple_keys_any_state(self.a.company, [("Purchase Invoice", self.inv_a)])
			sums = ledger_reads.party_balances(self.a.company, [("Supplier", self.a.supplier)])
		self.assertTrue(by_invoice and by_voucher and by_against and keys and sums)
		self.assertEqual(len(self.statements), 5)
		for sql, _values in self.statements:
			self.assertNotIn("FORCE INDEX", sql)

	def test_missing_index_queues_alert_once(self):
		real = frappe.db.has_index
		with patch.object(
			frappe.db,
			"has_index",
			lambda table, index: () if index == PLE_AGAINST_INDEX else real(table, index),
		):
			ledger_reads.ple_for_invoices(self.a.company, "Payable", [self.inv_a])
			ledger_reads.ple_for_invoices(self.a.company, "Payable", [self.inv_a])
		queued = getattr(frappe.local, metrics.LOCAL_QUEUE)
		digest = read_log.company_digest_or(self.a.company, read_log.SITE_DIGEST)
		self.assertEqual(list(queued), [("index_missing", digest)])
		message = queued[("index_missing", digest)]
		self.assertIn(PLE_AGAINST_INDEX, message)
		self.assertIn("Payment Ledger Entry", message)
		self.assertNotEqual(message, metrics.WITHHELD)
		self.assertNotIn(self.a.company, message)

	def test_party_index_hint_is_the_public_form_of_the_hint(self):
		hint = ledger_reads.party_index_hint(self.a.company)
		self.assertEqual(hint, " FORCE INDEX (party) ")
		with patch.object(frappe.db, "has_index", return_value=False):
			ledger_reads._INDEX_PRESENT.clear()
			self.assertEqual(ledger_reads.party_index_hint(self.a.company), " ")

	def test_present_index_queues_nothing(self):
		ledger_reads.ple_for_invoices(self.a.company, "Payable", [self.inv_a])
		self.assertEqual(getattr(frappe.local, metrics.LOCAL_QUEUE, {}), {})

	# -- returns_against, original -> credit notes (T0a: needs the return_against index) -----------------

	def test_returns_original_mode_finds_credit_notes(self):
		returned = self.a.prefix + "Return1"
		self.a.insert(
			"Purchase Invoice",
			"SelfReturn",
			company=self.a.company,
			supplier=self.a.supplier,
			posting_date=self.a.today,
			docstatus=1,
			is_return=1,
			return_against=self.inv_a,
			update_outstanding_for_self=1,
		)
		found = ledger_reads.returns_against(self.a.company, "Purchase Invoice", [self.inv_a], by="original")
		self.assertEqual(found, {returned: self.inv_a})
		self.assertEqual(
			ledger_reads.returns_against(self.b.company, "Purchase Invoice", [self.inv_a], by="original"), {}
		)
		with self.assertRaises(ValueError):
			ledger_reads.returns_against(self.a.company, "Purchase Invoice", [self.inv_a], by="both")

	def test_returns_original_mode_forces_return_against_index(self):
		for doctype in ("Sales Invoice", "Purchase Invoice"):
			self.assertTrue(frappe.db.has_index(f"tab{doctype}", "return_against"), doctype)
		self.statements.clear()
		ledger_reads.returns_against(self.a.company, "Purchase Invoice", [self.inv_a], by="original")
		sql, values = self.statements[0]
		self.assertIn("FORCE INDEX (return_against)", sql)
		plan = frappe.db.sql("EXPLAIN " + sql, values, as_dict=True)
		self.assertEqual({row["key"] for row in plan}, {"return_against"}, plan)

	def test_returns_original_mode_falls_back_and_alerts(self):
		real = frappe.db.has_index
		with patch.object(
			frappe.db,
			"has_index",
			lambda table, index: (
				() if (table, index) == ("tabPurchase Invoice", "return_against") else real(table, index)
			),
		):
			found = ledger_reads.returns_against(
				self.a.company, "Purchase Invoice", [self.inv_a], by="original"
			)
		self.assertEqual(len(found), 1)
		self.assertNotIn("FORCE INDEX", self.statements[0][0])
		digest = read_log.company_digest_or(self.a.company, read_log.SITE_DIGEST)
		message = getattr(frappe.local, metrics.LOCAL_QUEUE)[("index_missing", digest)]
		self.assertIn("doctype=Purchase Invoice", message)
		self.assertIn("index=return_against", message)

	def test_party_balances_forces_party_index(self):
		self.statements.clear()
		ledger_reads.party_balances(self.a.company, [("Supplier", self.a.supplier)])
		self.assertIn("FORCE INDEX (party)", self.statements[0][0])

	# -- PERF-M2: bounded per-party work ----------------------------------------------------------

	def group_rows(self, count=3):
		"""`count` against vouchers, each with two groups (two accounts), for the party of company B."""
		for number in range(count):
			for index, account in enumerate((self.b.payable, self.b.receivable)):
				self.b.ple(
					f"G{number}{index}",
					"Payment Entry",
					f"ZZ-AGAINST-{number}",
					10 + number,
					party=self.b.supplier,
					account=account,
				)

	def balances(self):
		rows = ledger_reads.party_balances(self.b.company, [("Supplier", self.b.supplier)])
		return sorted((r.against_voucher_no, r.account, r.amount) for r in rows)

	def test_party_balances_drop_a_zero_sum_group(self):
		whole = self.balances()
		self.b.ple("Zero", "Payment Entry", self.inv_b, -80, party=self.b.supplier, account=self.b.payable)
		self.assertTrue(whole)
		self.assertEqual([row for row in self.balances() if row[0] == self.inv_b], [])
		self.assertEqual(self.statements[-1][0].count("HAVING"), 1)

	def test_party_balances_keep_a_group_zero_in_one_currency_only(self):
		self.b.ple("Odd", "Payment Entry", "ZZ-ODD", 5, party=self.b.supplier, account=self.b.payable)
		name = self.b.prefix + "Odd"
		frappe.db.set_value("Payment Ledger Entry", name, "amount_in_account_currency", 0)
		self.assertIn("ZZ-ODD", {row[0] for row in self.balances()})

	def test_party_balances_pages_agree_with_one_read(self):
		self.group_rows()
		whole = self.balances()
		for page in (3, 1):
			with patch.object(ledger_reads, "BALANCE_PAGE", page):
				self.statements.clear()
				self.assertEqual(self.balances(), whole, f"page of {page}")
				self.assertGreater(len(self.statements), 1)

	def test_party_balance_pages_never_cut_a_voucher(self):
		self.group_rows()
		with patch.object(ledger_reads, "BALANCE_PAGE", 3):
			pages = list(ledger_reads.party_balance_pages(self.b.company, [("Supplier", self.b.supplier)]))
		seen = [{row.against_voucher_no for row in page} for page in pages]
		for earlier, later in pairwise(seen):
			self.assertFalse(earlier & later)

	def test_ledger_pairs_are_one_limited_probe_each(self):
		pairs = [("Supplier", self.b.supplier), ("Supplier", "NOBODY-HERE")]
		self.statements.clear()
		found = ledger_reads.ledger_pairs(self.b.company, pairs)
		self.assertEqual(found, {("Supplier", self.b.supplier)})
		sql = self.statements[0][0]
		self.assertEqual(sql.count("LIMIT 1"), 2)
		self.assertNotIn("DISTINCT", sql)
		self.assertNotIn("GROUP BY", sql)

	def test_ledger_pairs_skip_delinked_rows(self):
		other = self.b.prefix + "Dl"
		self.b.ple("Dl", "Payment Entry", "ZZ-DL", 5, party=other, account=self.b.payable)
		frappe.db.set_value("Payment Ledger Entry", other, "delinked", 1)
		self.assertEqual(ledger_reads.ledger_pairs(self.b.company, [("Supplier", other)]), set())

	def test_party_pairs_of_finds_the_type_without_reading_the_party(self):
		self.statements.clear()
		found = ledger_reads.party_pairs_of(self.b.company, [self.b.supplier])
		self.assertEqual(found, {("Supplier", self.b.supplier)})
		first = self.statements[0][0]
		self.assertIn("LIMIT 1", first)
		self.assertNotIn("DISTINCT", first)

	def test_party_pairs_of_finds_a_second_type_through_its_master(self):
		"""A customer and a supplier may share a name: the master of the other type names the second probe."""
		name = self.b.customer
		self.b.ple("Aa", "Payment Entry", "ZZ-T1", 5, side="Payable", party=name, account=self.b.payable)
		self.b.ple(
			"Bb", "Payment Entry", "ZZ-T2", 5, side="Receivable", party=name, account=self.b.receivable
		)
		frappe.db.set_value("Payment Ledger Entry", self.b.prefix + "Aa", "party_type", "Supplier")
		found = ledger_reads.party_pairs_of(self.b.company, [name])
		self.assertEqual(found, {("Supplier", name), ("Customer", name)})

	def test_party_row_counts_stop_at_the_cap(self):
		pair = ("Supplier", self.b.supplier)
		self.assertEqual(ledger_reads.party_row_counts(self.b.company, [pair], 50), {pair: 2})
		self.statements.clear()
		self.assertEqual(ledger_reads.party_row_counts(self.b.company, [pair], 1), {pair: 2})
		self.assertIn("LIMIT", self.statements[0][0])
		self.assertEqual(self.statements[0][1]["cap"], 2)

	def test_journal_voucher_types_by_company(self):
		self.b.ple("J1", "Journal Entry", "ZZ-J", 5, party=self.b.supplier, account=self.b.payable)
		journal = self.b.prefix + "J1"
		frappe.db.set_value("Journal Entry", journal, "voucher_type", "Exchange Gain Or Loss")
		kinds = ledger_reads.journal_voucher_types(self.b.company, [journal])
		self.assertEqual(kinds, {journal: "Exchange Gain Or Loss"})
		self.assertEqual(ledger_reads.journal_voucher_types(self.a.company, [journal]), {})
