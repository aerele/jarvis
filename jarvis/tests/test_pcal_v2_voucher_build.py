"""R1a-AC50: the voucher closure and the voucher build of the open-item index (4.2 sources 4-5, 4.3, A10).

Every case builds real, submitted ERPNext documents with `V2Fixtures` and reads them back through
`voucher_build`. Nothing is committed: the class transaction rolls back, each test inside its own savepoint.
"""

import hashlib
from contextlib import contextmanager
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days

from jarvis.payment_calendar.open_index import open_amounts, state, voucher_build
from jarvis.payment_calendar.open_index.constants import (
	DOCTYPE_OPEN_ITEM,
	SIDES,
	VOUCHERS_PER_TXN,
)
from jarvis.tests.payment_calendar_fixtures import require_calendar_test_site
from jarvis.tests.pcal_v2_fixtures import V2Fixtures
from jarvis.tests.pcal_v2_majors import current_major

D = Decimal
BUILD = 7_000_000_000_001
OPEN_ITEM_TABLE = f"tab{DOCTYPE_OPEN_ITEM}"
WIDE = {"Receivable": (0, 365), "Payable": (0, 365)}


def _key(doc):
	return (doc.doctype, doc.name)


def _items(result, doc=None, **filters):
	rows = [r for r in result.items if doc is None or (r["voucher_type"], r["voucher_no"]) == _key(doc)]
	return [row for row in rows if all(row[field] == value for field, value in filters.items())]


def _open(result, doc, kind="term"):
	return sum((row["open_company"] for row in _items(result, doc, kind=kind)), D(0))


class VoucherBuildCase(FrappeTestCase):
	@classmethod
	def setUpClass(cls) -> None:
		require_calendar_test_site()
		super().setUpClass()
		frappe.set_user("Administrator")
		cls.fx = V2Fixtures("_JPC2_" + uuid4().hex[:10])
		cls.company = cls.fx.company

	def setUp(self) -> None:
		savepoint = "pcal_v2_voucher_build"
		frappe.db.savepoint(savepoint)
		# Cleanups run last in, first out: the caches are cleared AFTER the rollback, so a test that moved the
		# company to another currency cannot leak it into the next one.
		self.addCleanup(frappe.clear_document_cache, "Company", self.company)
		self.addCleanup(frappe.db.value_cache.clear)
		self.addCleanup(frappe.db.rollback, save_point=savepoint)

	def build(self, *docs, window=WIDE, keys=None, build_version=BUILD):
		keys = keys if keys is not None else [_key(doc) for doc in docs]
		return voucher_build.build(self.company, build_version, keys, window)

	def closure_of(self, *docs):
		return voucher_build.closure(self.company, BUILD, [_key(doc) for doc in docs])

	def ledger_row_against(self, target, amount, voucher_type="Payment Entry"):
		fx = self.fx
		row = frappe.get_doc(
			{
				"doctype": "Payment Ledger Entry",
				"name": frappe.generate_hash(length=12),
				"company": self.company,
				"posting_date": fx.today,
				"account_type": "Receivable",
				"account": fx.receivable,
				"account_currency": "INR",
				"party_type": "Customer",
				"party": fx.customer,
				"voucher_type": voucher_type,
				"voucher_no": fx._next_name("Refund"),
				"against_voucher_type": target.doctype,
				"against_voucher_no": target.name,
				"amount": amount,
				"amount_in_account_currency": amount,
				"due_date": fx.today,
				"delinked": 0,
			}
		)
		row.db_insert()

	def payroll_row(self, voucher_no, amount, payroll_entry, voucher_type="Journal Entry", party=None):
		"""A hand-inserted Payable ledger row against a Payroll Entry (HRMS may be absent on the site).

		The Payroll Entry has no ledger row of its own, as in ERPNext 16 payroll. A journal credit is
		positive (due), the payment that settles it is negative.
		"""
		fx = self.fx
		row = frappe.get_doc(
			{
				"doctype": "Payment Ledger Entry",
				"name": frappe.generate_hash(length=12),
				"company": self.company,
				"posting_date": fx.today,
				"account_type": "Payable",
				"account": fx.payable,
				"account_currency": "INR",
				"party_type": "Supplier" if party else None,
				"party": party,
				"voucher_type": voucher_type,
				"voucher_no": voucher_no,
				"against_voucher_type": "Payroll Entry",
				"against_voucher_no": payroll_entry,
				"amount": amount,
				"amount_in_account_currency": amount,
				"due_date": fx.today,
				"delinked": 0,
			}
		)
		row.db_insert()
		return ("Journal Entry", voucher_no)

	def untyped_row(self, voucher_no, amount, against_type, against_no, voucher_type="Journal Entry"):
		"""A hand-inserted Receivable row of `voucher_no` with an empty against type and a set (or empty) against no."""
		fx = self.fx
		frappe.get_doc(
			{
				"doctype": "Payment Ledger Entry",
				"name": frappe.generate_hash(length=12),
				"company": self.company,
				"posting_date": fx.today,
				"account_type": "Receivable",
				"account": fx.receivable,
				"account_currency": "INR",
				"party_type": "Customer",
				"party": fx.customer,
				"voucher_type": voucher_type,
				"voucher_no": voucher_no,
				"against_voucher_type": against_type,
				"against_voucher_no": against_no,
				"amount": amount,
				"amount_in_account_currency": amount,
				"due_date": fx.today,
				"delinked": 0,
			}
		).db_insert()
		return (voucher_type, voucher_no)

	def insert_open_item(self, voucher_type, voucher_no, return_against, build_version=BUILD):
		"""A bare Open Item row, as the writer would leave it: only the keys the closure reads matter."""
		now = frappe.utils.now()
		frappe.db.sql(
			f"INSERT INTO `{OPEN_ITEM_TABLE}` (name, creation, modified, modified_by, owner, docstatus, idx, "
			"company, build_version, side, voucher_type, voucher_no, account, party_type, party, term_idx, "
			"kind, return_against) VALUES (%s, %s, %s, 'Administrator', 'Administrator', 0, 0, %s, %s, "
			"'Receivable', %s, %s, 'A', 'Customer', 'C', 0, 'adjustment', %s)",
			(
				hashlib.sha1(f"{voucher_type}{voucher_no}{build_version}".encode()).hexdigest(),
				now,
				now,
				self.company,
				build_version,
				voucher_type,
				voucher_no,
				return_against,
			),
		)


class TestFixtureImports(VoucherBuildCase):
	def test_fixture_imports_resolve(self) -> None:
		"""The shared fixtures and every module under test import and the fixture company exists."""
		self.assertTrue(frappe.db.exists("Company", self.company))
		for name in ("closure", "build", "window_of", "BuildResult", "Closure"):
			self.assertTrue(hasattr(voucher_build, name), name)
		self.assertTrue(callable(open_amounts.invoice_open_items))
		self.assertTrue(callable(state.get))


class TestWritesLedger(FrappeTestCase):
	"""K-44 as a public name: the delta and the rebuild call `voucher_build.writes_ledger`."""

	def header(self, **over):
		values = {
			"rounding_adjustment": 0,
			"rounded_total": 0,
			"grand_total": 100,
			"is_internal": 0,
			"represents_company": None,
		}
		return frappe._dict(values | over)

	def test_plain_invoice_writes(self) -> None:
		self.assertTrue(voucher_build.writes_ledger(self.header(), "C"))

	def test_zero_total_does_not_write(self) -> None:
		self.assertFalse(voucher_build.writes_ledger(self.header(grand_total=0), "C"))

	def test_rounded_total_decides_when_rounded(self) -> None:
		rounded = self.header(grand_total=0, rounded_total=1, rounding_adjustment=1)
		self.assertTrue(voucher_build.writes_ledger(rounded, "C"))
		unrounded = self.header(grand_total=0, rounded_total=1, rounding_adjustment=0)
		self.assertFalse(voucher_build.writes_ledger(unrounded, "C"))

	def test_internal_within_company_does_not_write(self) -> None:
		internal = self.header(is_internal=1, represents_company="C")
		self.assertFalse(voucher_build.writes_ledger(internal, "C"))
		self.assertTrue(voucher_build.writes_ledger(internal, "Other"))


class TestClosure(VoucherBuildCase):
	def test_credit_note_pulls_original(self) -> None:
		"""Source 4: a credit note re-reads the invoice it returns against, on both sides."""
		for side in SIDES:
			with self.subTest(side=side):
				invoice = self.fx.invoice(side=side)
				note = self.fx.credit_note(invoice, side=side)
				self.assertEqual(sorted(self.closure_of(note).batch), sorted([_key(note), _key(invoice)]))
				# a repost leaves the note without ledger rows: the header still names its original
				frappe.db.delete("Payment Ledger Entry", {"voucher_no": note.name})
				self.assertEqual(sorted(self.closure_of(note).batch), sorted([_key(note), _key(invoice)]))

	def test_payment_pulls_invoices(self) -> None:
		"""A changed payment re-reads every invoice it settled."""
		first = self.fx.invoice(terms=0)
		second = self.fx.invoice(terms=0)
		payment = self.fx.payment_entry(first, amount=D(10))
		# a second allocation on the same payment is a second payment here: closure follows the ledger rows
		other = self.fx.payment_entry(second, amount=D(10))
		self.assertEqual(sorted(self.closure_of(payment).batch), sorted([_key(payment), _key(first)]))
		both = sorted(map(_key, (payment, first, other, second)))
		self.assertEqual(sorted(self.closure_of(payment, other).batch), both)

	def test_closure_reads_delinked_rows_for_keys(self) -> None:
		"""A10: a cancelled payment has no active row left; its `delinked = 1` rows still name the invoice."""
		invoice = self.fx.invoice(terms=0)
		payment = self.fx.payment_entry(invoice, amount=D(20))
		with self.fx.immutable_ledger(False):
			payment.cancel()
		where = {"voucher_no": payment.name, "against_voucher_no": invoice.name}
		self.assertEqual(frappe.db.count("Payment Ledger Entry", {**where, "delinked": 0}), 0)
		self.assertGreater(frappe.db.count("Payment Ledger Entry", {**where, "delinked": 1}), 0)
		self.assertEqual(sorted(self.closure_of(payment).batch), sorted([_key(payment), _key(invoice)]))

	def test_index_pointer_pulls_old_target(self) -> None:
		"""Source 5: an index row names the invoice a voucher once returned against; no ledger row does."""
		invoice = self.fx.invoice(terms=0)
		gone = ("Sales Invoice", self.fx._next_name("GONE"))
		self.insert_open_item(*gone, return_against=invoice.name)
		self.assertEqual(
			sorted(voucher_build.closure(self.company, BUILD, [gone]).batch), sorted([gone, _key(invoice)])
		)
		# another build version's row is not a pointer of this build
		self.assertEqual(voucher_build.closure(self.company, BUILD + 1, [gone]).batch, [gone])

	def test_closure_bounded(self) -> None:
		"""The batch stops at the cap; the rest, found or given, goes to the overflow and is never lost."""
		invoices = [self.fx.invoice(terms=0) for _ in range(5)]
		payment = self.fx.payment_entry(invoices[0], amount=D(10))
		keys = [_key(doc) for doc in (*invoices[1:], payment)]
		with patch.object(voucher_build, "VOUCHERS_PER_TXN", 3):
			result = voucher_build.closure(self.company, BUILD, keys)
		self.assertEqual(len(result.batch), 3)
		self.assertFalse(set(result.batch) & set(result.overflow))
		self.assertEqual(set(result.batch) | set(result.overflow), set(keys) | {_key(invoices[0])})
		self.assertEqual(VOUCHERS_PER_TXN, 500)

	def test_order_keys_dropped(self) -> None:
		"""An order has no ledger rows of its own: the advance payment's order is not a voucher to build."""
		order, payment = self.fx.advance()
		self.assertEqual(self.closure_of(payment).batch, [_key(payment)])
		self.assertEqual(self.closure_of(order).batch, [])


class TestBuildInvoices(VoucherBuildCase):
	def test_open_terms_match_the_invoice(self) -> None:
		"""Each side: two terms, a part payment on the first; the open total is ERPNext's outstanding."""
		for side in SIDES:
			with self.subTest(side=side):
				invoice = self.fx.invoice(side=side, terms=2)
				self.fx.payment_entry(invoice, amount=D(25), term=invoice.payment_schedule[0].payment_term)
				invoice.reload()
				result = self.build(invoice)
				rows = _items(result, invoice)
				self.assertEqual(_open(result, invoice), D(str(invoice.outstanding_amount)))
				self.assertEqual({row["kind"] for row in rows}, {"term"})
				self.assertEqual({row["side"] for row in rows}, {side})
				self.assertEqual([row["term_idx"] for row in rows], [1, 2])
				self.assertEqual(
					[row["due_date"] for row in rows], [term.due_date for term in invoice.payment_schedule]
				)
				self.assertEqual(sum(row["amount_company"] for row in rows), D(100))
				self.assertEqual(rows[0]["company"], self.company)
				self.assertEqual(rows[0]["build_version"], BUILD)
				self.assertEqual(rows[0]["posting_date"], invoice.posting_date)
				self.assertEqual(result.voucher_keys, (_key(invoice),))
				self.assertIsNone(rows[0]["adjustment_kind"])

	def test_credit_note_folds_into_original(self) -> None:
		"""The credit note's ledger rows count on the original; the note alone has no rows."""
		invoice = self.fx.invoice(terms=0)
		note = self.fx.credit_note(invoice, amount=D(20))
		result = self.build(invoice, note)
		self.assertEqual(_open(result, invoice), D(80))
		self.assertEqual(_items(result, note), [])
		self.assertEqual(self.build(note).items, ())
		self.assertEqual(set(result.voucher_keys), {_key(invoice), _key(note)})

	def test_rows_against_a_credit_note_fold_into_original(self) -> None:
		"""A ledger row against the credit note (a refund) counts on the original, as the report folds it."""
		invoice = self.fx.invoice(terms=0)
		note = self.fx.credit_note(invoice, amount=D(20))
		self.assertEqual(_open(self.build(invoice), invoice), D(80))
		self.ledger_row_against(note, D(20))  # ERPNext no longer allows this one; legacy data holds it
		self.assertEqual(_open(self.build(invoice), invoice), D(100))  # the note is not a key here
		self.assertEqual(self.build(note).items, ())

	def test_self_outstanding_return_is_an_adjustment(self) -> None:
		"""A return that leaves the original open is its own return adjustment."""
		invoice = self.fx.invoice(terms=0)
		note = self.fx.credit_note(invoice, amount=D(20), update_outstanding_for_self=True)
		result = self.build(invoice, note)
		self.assertEqual(_open(result, invoice), D(100))
		(row,) = _items(result, note)
		self.assertEqual(
			(row["kind"], row["adjustment_kind"], row["open_company"]), ("adjustment", "return", D(-20))
		)
		self.assertEqual(row["return_against"], invoice.name)

	def test_unreconciled_payment_leaves_full_open(self) -> None:
		"""After an unreconcile the invoice is open again and the payment holds its own unallocated part."""
		invoice = self.fx.invoice(terms=0)
		payment = self.fx.payment_entry(invoice, amount=D(20))
		result = self.build(invoice, payment)
		self.assertEqual(_open(result, invoice), D(80))
		self.assertEqual(_items(result, payment), [])
		self.fx.unreconcile_payment(payment)
		result = self.build(invoice, payment)
		self.assertEqual(_open(result, invoice), D(100))
		(row,) = _items(result, payment)
		self.assertEqual((row["adjustment_kind"], row["open_company"]), ("unallocated_payment", D(-20)))

	def test_cancelled_payment_leaves_full_open(self) -> None:
		"""Delinked ledger rows never count: the invoice is open again, the payment has no rows."""
		invoice = self.fx.invoice(terms=0)
		payment = self.fx.payment_entry(invoice, amount=D(20))
		with self.fx.immutable_ledger(False):
			payment.cancel()
		result = self.build(invoice, payment)
		self.assertEqual(_open(result, invoice), D(100))
		self.assertEqual(_items(result, payment), [])

	def test_invoice_not_double_counted_as_other(self) -> None:
		"""Invoices go through the invoice build only; the other build never sees an invoice key."""
		invoice = self.fx.invoice(terms=0)
		payment = self.fx.payment_entry(amount=D(30), side="Receivable")
		seen = []
		real = open_amounts.other_open_items

		def spy(voucher, precision):
			seen.append(voucher.voucher_type)
			return real(voucher, precision)

		with patch.object(voucher_build, "other_open_items", spy):
			result = self.build(invoice, payment)
		self.assertEqual(set(seen), {"Payment Entry"})
		self.assertEqual({row["voucher_type"] for row in result.items}, {"Sales Invoice", "Payment Entry"})
		self.assertEqual(len(_items(result, invoice)), 1)

	def test_cancelled_invoice_is_rebuilt_empty(self) -> None:
		"""A cancelled invoice stays in the replaced keys with no rows: the writer deletes the old ones."""
		invoice = self.fx.invoice(terms=2)
		invoice.cancel()
		result = self.build(invoice, window={"Receivable": (0, 5)})
		self.assertEqual((result.items, result.outliers), ((), ()))
		self.assertEqual(result.voucher_keys, (_key(invoice),))
		self.assertEqual(result.outlier_keys, (_key(invoice),))

	def test_revaluation_journal_is_an_exchange_adjustment(self) -> None:
		"""The revaluation journal's rows point at the revaluation document, which has none: they stay on it.

		The USD invoice keeps its own open amounts; the journal alone carries +500 company and 0 USD.
		"""
		invoice, _revaluation, journal = self.fx.fx_revaluation()
		result = self.build(invoice, journal)
		(row,) = _items(result, invoice)
		self.assertEqual(
			(row["open_company"], row["open_account"], row["account_currency"]), (D(8000), D(100), "USD")
		)
		(exchange,) = _items(result, journal)
		self.assertEqual(
			tuple(exchange[f] for f in ("kind", "adjustment_kind", "open_company", "open_account")),
			("adjustment", "exchange_adjustment", D(500), D(0)),
		)


class TestBuildOthers(VoucherBuildCase):
	def test_row_without_an_against_type_counts_on_its_writer(self) -> None:
		"""F4: a row with a NULL or '' against type and a set no has no target; the build keeps it on its writer.

		It gives the rows of a row with no against no at all, and no key `(None, no)` reaches a `sorted`.
		"""
		for against_type in (None, ""):
			with self.subTest(against_type=against_type):
				plain = self.untyped_row(self.fx._next_name("PLAIN"), D(40), None, None)
				odd = self.untyped_row(
					self.fx._next_name("ODD"), D(40), against_type, self.fx._next_name("NOWHERE")
				)
				result = self.build(keys=[plain, odd])
				self.assertEqual(sorted(result.voucher_keys), sorted([plain, odd]))
				opens = {
					key: sum(
						r["open_company"] for r in result.items if (r["voucher_type"], r["voucher_no"]) == key
					)
					for key in (plain, odd)
				}
				self.assertEqual(opens, {plain: D(40), odd: D(40)})

	def test_keys_without_a_type_do_not_break_the_build(self) -> None:
		"""F4: `build` and `closure` drop a key with no type or no no, and do not sort it against a `(str, str)` key."""
		journal = self.untyped_row(self.fx._next_name("KEEP"), D(10), None, None)
		keys = [(None, "X-1"), ("", "X-2"), ("Journal Entry", ""), ("Journal Entry", None), journal]
		self.assertEqual(voucher_build.closure(self.company, BUILD, keys).batch, [journal])
		self.assertEqual(self.build(keys=keys).voucher_keys, (journal,))

	def test_unallocated_payment_adjustment(self) -> None:
		"""BN-1: an unallocated payment is one negative adjustment on the side."""
		payment = self.fx.payment_entry(amount=D(30), side="Payable")
		(row,) = _items(self.build(payment), payment)
		self.assertEqual(
			(row["kind"], row["adjustment_kind"], row["side"], row["open_company"], row["due_date"]),
			("adjustment", "unallocated_payment", "Payable", D(-30), None),
		)

	def test_partly_allocated_payment_uses_against_rows(self) -> None:
		"""BN-1: the open part counts the rows AGAINST the payment (75), not every row it wrote (100)."""
		invoice = self.fx.invoice(terms=0)
		payment = self._payment(paid=100, allocated=25, invoice=invoice)
		self.assertEqual(D(str(payment.unallocated_amount)), D(75))
		result = self.build(invoice, payment)
		self.assertEqual(_open(result, invoice), D(75))
		(row,) = _items(result, payment)
		self.assertEqual((row["adjustment_kind"], row["open_company"]), ("unallocated_payment", D(-75)))

	def test_rows_settling_a_payment_count_on_it(self) -> None:
		"""BN-1: a row of another voucher against the payment (a journal offset) reduces its open part."""
		payment = self.fx.payment_entry(amount=D(100), side="Receivable")
		self.assertEqual(_items(self.build(payment), payment)[0]["open_company"], D(-100))
		self.ledger_row_against(payment, D(40), voucher_type="Journal Entry")
		(row,) = _items(self.build(payment), payment)
		self.assertEqual((row["adjustment_kind"], row["open_company"]), ("unallocated_payment", D(-60)))

	def test_order_advance_kind(self) -> None:
		"""A payment taken against an order is an advance, though the ledger row points at the payment."""
		_order, payment = self.fx.advance(D(25))
		(row,) = _items(self.build(payment), payment)
		self.assertEqual((row["adjustment_kind"], row["open_company"]), ("advance", D(-25)))

	def test_journal_advance_flag(self) -> None:
		"""A journal row flagged `is_advance` is an advance; the same journal unflagged is a journal entry."""
		for flag, kind in (("Yes", "advance"), ("No", "journal_entry")):
			with self.subTest(flag=flag):
				journal = self._receipt_journal(flag)
				(row,) = _items(self.build(journal), journal)
				self.assertEqual((row["adjustment_kind"], row["open_company"]), (kind, D(-40)))

	def test_journal_two_parties_two_sides(self) -> None:
		"""One journal with a customer and a supplier row gives a due row on each side."""
		journal = self.fx.journal_entry(D(100))
		result = self.build(journal)
		rows = {row["side"]: row for row in _items(result, journal)}
		self.assertEqual(set(rows), set(SIDES))
		for row in rows.values():
			self.assertEqual((row["kind"], row["open_company"]), ("due", D(100)))
		self.assertEqual(rows["Receivable"]["party"], self.fx.customer)
		self.assertEqual(rows["Payable"]["party"], self.fx.supplier)
		self.assertEqual(rows["Receivable"]["due_date"], journal.posting_date)

	def _payment(self, *, paid, allocated, invoice):
		fx = self.fx
		payment = frappe.new_doc(
			"Payment Entry",
			company=self.company,
			cost_center=fx.cost_center,
			payment_type="Receive",
			party_type="Customer",
			party=invoice.customer,
			paid_from=fx.receivable,
			paid_to=fx.bank,
			paid_amount=paid,
			received_amount=paid,
			source_exchange_rate=1,
			target_exchange_rate=1,
			posting_date=fx.today,
			reference_date=fx.today,
			reference_no=fx._next_name("BankRef"),
		)
		payment.append(
			"references",
			{
				"reference_doctype": invoice.doctype,
				"reference_name": invoice.name,
				"allocated_amount": allocated,
			},
		)
		return fx._submit(payment)

	def _receipt_journal(self, is_advance):
		fx = self.fx
		return fx._submit(
			frappe.new_doc(
				"Journal Entry",
				company=self.company,
				posting_date=fx.today,
				voucher_type="Journal Entry",
				accounts=[
					{"account": fx.bank, "debit_in_account_currency": 40},
					{
						"account": fx.receivable,
						"party_type": "Customer",
						"party": fx.customer,
						"credit_in_account_currency": 40,
						"is_advance": is_advance,
					},
				],
			)
		)


class TestPayrollEntryTarget(VoucherBuildCase):
	"""K2 (BN-30): ERPNext 16 AR/AP nets the rows against a Payroll Entry on a row of the entry itself.

	Rule, from `get_voucher_balance` (v16 accounts_receivable.py:254-294): a row whose against target has no
	row of its own is, for a Payroll Entry (v16 only), added to a row built for the target; every other such
	target (Exchange Rate Revaluation, Employee Advance) stays on the voucher that wrote it, under the fixed
	filters of the engine (`for_revaluation_journals` 0, `handle_employee_advances` unset).
	"""

	def _payroll(self, accrual=1000, payment=1000):
		entry = self.fx._next_name("HR-PRUN")
		accrued = self.payroll_row(self.fx._next_name("JV-ACCR"), D(accrual), entry)
		paid = self.payroll_row(self.fx._next_name("JV-BANK"), D(-payment), entry)
		return ("Payroll Entry", entry), accrued, paid

	def test_settled_payroll_entry_leaves_nothing(self) -> None:
		"""The accrual journal and its bank payment net to zero on the Payroll Entry: no row on any of them."""
		target, accrued, paid = self._payroll()
		result = voucher_build.build(self.company, BUILD, [accrued, paid, target], WIDE)
		# v15 AR keeps each balance on the journal that posted it.
		if current_major() == "15":
			self._assert_journal_balances(result, (accrued, D(1000)), (paid, D(-1000)))
		else:
			self.assertEqual(result.items, ())
		self.assertEqual(set(result.voucher_keys), {accrued, paid, target})

	def test_part_paid_payroll_entry_is_one_row_of_the_entry(self) -> None:
		"""The open 600 is a due row of the Payroll Entry; the journals carry none."""
		target, accrued, paid = self._payroll(accrual=1000, payment=400)
		result = voucher_build.build(self.company, BUILD, [accrued, paid, target], WIDE)
		# v15 AR keeps the accrual and payment on their own journals.
		if current_major() == "15":
			self._assert_journal_balances(result, (accrued, D(1000)), (paid, D(-400)))
			return
		(row,) = result.items
		self.assertEqual(
			(row["voucher_type"], row["voucher_no"], row["side"], row["kind"], row["open_company"]),
			("Payroll Entry", target[1], "Payable", "due", D(600)),
		)

	def test_unpaid_payroll_entry_counts_once_whatever_the_keys(self) -> None:
		"""The target alone, or with its journals, gives the same single row: the journals add nothing."""
		target, accrued, _paid = self._payroll(accrual=1000, payment=1)
		alone = voucher_build.build(self.company, BUILD, [target], WIDE)
		with_journal = voucher_build.build(self.company, BUILD, [accrued, target], WIDE)
		journal = voucher_build.build(self.company, BUILD, [accrued], WIDE)
		# v15 AR gives the balance to the journal even when the Payroll Entry is requested.
		if current_major() == "15":
			self.assertEqual(alone.items, ())
			self._assert_journal_balances(with_journal, (accrued, D(1000)))
			self.assertEqual(journal.items, with_journal.items)
			return
		self.assertEqual([row["open_company"] for row in alone.items], [D(999)])
		self.assertEqual(alone.items, with_journal.items)
		# a journal built without its entry in the batch has no row (the closure always adds the entry)
		self.assertEqual(journal.items, ())

	def test_entry_with_ledger_rows_of_its_own_is_not_rebuilt(self) -> None:
		"""AR uses an existing row of the target first: an entry that wrote ledger rows keeps the normal rule.

		The entry's own +1000 and the journal's -400 against it give 600 on the entry; the journal has no row.
		"""
		entry = self.fx._next_name("HR-PRUN")
		self.payroll_row(entry, D(1000), entry, voucher_type="Payroll Entry")
		journal = self.payroll_row(self.fx._next_name("JV-BANK"), D(-400), entry)
		target = ("Payroll Entry", entry)
		result = voucher_build.build(self.company, BUILD, [journal, target], WIDE)
		(row,) = result.items
		self.assertEqual((row["voucher_no"], row["open_company"]), (entry, D(600)))

	def test_overpaid_payroll_entry_is_a_negative_adjustment(self) -> None:
		target, accrued, paid = self._payroll(accrual=100, payment=130)
		result = voucher_build.build(self.company, BUILD, [accrued, paid, target], WIDE)
		# v15 AR leaves the full payment on the bank journal.
		if current_major() == "15":
			self._assert_journal_balances(result, (accrued, D(100)), (paid, D(-130)))
			return
		(row,) = result.items
		self.assertEqual(
			(row["voucher_no"], row["kind"], row["adjustment_kind"], row["open_company"]),
			(target[1], "adjustment", "other", D(-30)),
		)

	def test_closure_of_a_payroll_journal_pulls_the_entry(self) -> None:
		target, accrued, paid = self._payroll()
		self.assertEqual(
			sorted(voucher_build.closure(self.company, BUILD, [accrued]).batch), sorted([accrued, target])
		)

	def test_erpnext_15_keeps_the_journals_stand_alone(self) -> None:
		"""v15 AR has no Payroll Entry arm: each journal keeps its own row and the entry has none."""
		target, accrued, paid = self._payroll(accrual=1000, payment=400)
		with patch.object(voucher_build, "source_profile", return_value=SimpleNamespace(major="15")):
			result = voucher_build.build(self.company, BUILD, [accrued, paid, target], WIDE)
		self._assert_journal_balances(result, (accrued, D(1000)), (paid, D(-400)))

	def _assert_journal_balances(self, result, *expected):
		self.assertCountEqual(
			[((row["voucher_type"], row["voucher_no"]), row["open_company"]) for row in result.items],
			expected,
		)

	def test_revaluation_target_still_stays_on_the_journal(self) -> None:
		"""Not a Payroll Entry: the rule of BN-20 holds on v16 too (the journal keeps the exchange row)."""
		invoice, revaluation, journal = self.fx.fx_revaluation()
		result = self.build(invoice, journal, revaluation)
		(exchange,) = _items(result, journal)
		self.assertEqual(exchange["adjustment_kind"], "exchange_adjustment")
		self.assertEqual(_items(result, revaluation), [])


class TestOutliers(VoucherBuildCase):
	def test_outliers_refreshed(self) -> None:
		"""Terms outside the side's window become Outlier Term rows; a wider window clears them."""
		invoice = self.fx.invoice(terms=3)  # terms due 10, 20 and 30 days after posting
		result = self.build(invoice, window={"Receivable": (0, 15)})
		self.assertEqual(
			sorted((row["term_idx"], row["due_date"]) for row in result.outliers),
			[(term.idx, term.due_date) for term in invoice.payment_schedule[1:]],
		)
		row = result.outliers[0]
		self.assertEqual(
			(row["company"], row["build_version"], row["side"], row["invoice"], row["posting_date"]),
			(self.company, BUILD, "Receivable", invoice.name, invoice.posting_date),
		)
		self.assertEqual(result.outlier_keys, (_key(invoice),))
		self.assertEqual(self.build(invoice, window=WIDE).outliers, ())
		self.assertEqual(self.build(invoice, window={"Receivable": (10, 30)}).outliers, ())
		narrow = self.build(invoice, window={"Receivable": (11, 30)})  # lag 10 < lmin
		self.assertEqual(len(narrow.outliers), 1)

	def test_no_schedule_term_and_return_term(self) -> None:
		"""A template-less invoice has one schedule row; a return has none: term 0, on its posting date."""
		invoice = self.fx.invoice(terms=0, due_date=add_days(self.fx.today, 3))  # lag 3
		note = self.fx.credit_note(side="Receivable", amount=D(10))  # lag 0
		result = self.build(invoice, note, window={"Receivable": (0, 5)})
		self.assertEqual(result.outliers, ())
		result = self.build(invoice, note, window={"Receivable": (4, 9)})
		self.assertEqual(
			sorted((row["invoice"], row["term_idx"], row["due_date"]) for row in result.outliers),
			sorted([(invoice.name, 1, invoice.due_date), (note.name, 0, note.posting_date)]),
		)
		result = self.build(invoice, note, window={"Receivable": (1, 5)})
		self.assertEqual({row["invoice"] for row in result.outliers}, {note.name})

	def test_k44_invoice_no_outlier(self) -> None:
		"""Invoices that write no ledger row (zero total; internal within the company) get no outlier."""
		for side in SIDES:
			with self.subTest(side=side):
				cases = self.fx.k48_invoices(side=side)
				result = self.build(*cases.values(), window={side: (-100, -50)})
				outlier_of = {row["invoice"] for row in result.outliers}
				kept = {cases[name].name for name in ("other_company", "null", "empty")}
				left_out = {cases[name].name for name in ("same_company", "zero", "zero_return")}
				self.assertEqual(outlier_of, kept)
				self.assertFalse(outlier_of & left_out)
				self.assertEqual(set(result.outlier_keys), {_key(doc) for doc in cases.values()})

	def test_window_unknown_no_outliers(self) -> None:
		"""No window for a side: no outlier rows, nothing replaced, and the side is reported."""
		receivable = self.fx.invoice(side="Receivable", terms=3)
		payable = self.fx.invoice(side="Payable", terms=3)
		for window in (None, {}, {"Receivable": None}):
			with self.subTest(window=window):
				result = self.build(receivable, window=window)
				self.assertEqual((result.outliers, result.outlier_keys), ((), ()))
				self.assertEqual(result.window_unknown, ("Receivable",))
				self.assertEqual(len(_items(result, receivable)), 3)  # amounts do not wait for the window
		result = self.build(receivable, payable, window={"Payable": (0, 15)})
		self.assertEqual(result.window_unknown, ("Receivable",))
		self.assertEqual(result.outlier_keys, (_key(payable),))
		self.assertEqual({row["invoice"] for row in result.outliers}, {payable.name})

	def test_window_of_state(self) -> None:
		"""The window of a state row: both sides, or nothing while `window_set` is off (never L = 0)."""
		values = {
			"lmin_receivable": -5,
			"lmax_receivable": 90,
			"lmin_payable": 0,
			"lmax_payable": 30,
			"building_lmin_receivable": 1,
			"building_lmax_receivable": 2,
			"building_lmin_payable": 3,
			"building_lmax_payable": 4,
		}
		on = state.IndexState(window_set=1, building_window_set=0, **values)
		self.assertEqual(voucher_build.window_of(on), {"Receivable": (-5, 90), "Payable": (0, 30)})
		self.assertEqual(voucher_build.window_of(on, building=True), {})
		building = state.IndexState(window_set=0, building_window_set=1, **values)
		self.assertEqual(voucher_build.window_of(building), {})
		self.assertEqual(
			voucher_build.window_of(building, building=True), {"Receivable": (1, 2), "Payable": (3, 4)}
		)


class TestRowIdentity(VoucherBuildCase):
	def test_row_names_deterministic(self) -> None:
		"""Row names are sha1 hex of the key: the same read gives the same names; a version changes them."""
		invoice = self.fx.invoice(terms=2)
		payment = self.fx.payment_entry(amount=D(30))
		first = self.build(invoice, payment)
		again = self.build(payment, invoice)
		self.assertEqual(
			sorted((row["name"], row["row_hash"]) for row in first.items),
			sorted((row["name"], row["row_hash"]) for row in again.items),
		)
		names = [row["name"] for row in first.items]
		self.assertEqual(len(names), len(set(names)))
		self.assertTrue(all(len(name) == 40 and int(name, 16) >= 0 for name in names))
		other = self.build(invoice, payment, build_version=BUILD + 1)
		self.assertFalse({row["name"] for row in other.items} & set(names))
		row = first.items[0]
		key = "\0".join(
			str(part)
			for part in (
				row["company"],
				row["build_version"],
				row["voucher_type"],
				row["voucher_no"],
				row["account"],
				row["party_type"],
				row["party"],
				row["term_idx"],
				row["kind"],
				row["adjustment_kind"] or "",
			)
		)
		self.assertEqual(row["name"], hashlib.sha1(key.encode()).hexdigest())

	def test_row_hash_follows_the_values(self) -> None:
		"""The hash changes with an amount and not with the build version."""
		invoice = self.fx.invoice(terms=0)
		before = self.build(invoice).items[0]
		self.fx.payment_entry(invoice, amount=D(10))
		after = self.build(invoice).items[0]
		self.assertEqual(before["name"], after["name"])
		self.assertNotEqual(before["row_hash"], after["row_hash"])
		self.assertEqual(after["row_hash"], self.build(invoice, build_version=BUILD + 5).items[0]["row_hash"])

	def test_item_columns_match_the_doctype(self) -> None:
		"""A row holds exactly the DocType's fields plus its name."""
		invoice = self.fx.invoice(terms=2)
		outlier = self.build(invoice, window={"Receivable": (0, 5)}).outliers[0]
		item = self.build(invoice).items[0]
		for doctype, row in (
			("Jarvis Payment Calendar Open Item", item),
			("Jarvis Payment Calendar Outlier Term", outlier),
		):
			fields = {field.fieldname for field in frappe.get_meta(doctype).fields}
			self.assertEqual(set(row), fields | {"name"}, doctype)

	def test_precisions(self) -> None:
		"""Site rule: `currency_precision` or the site format; open precision is AR's `or 2`."""
		with self.site_settings(number_format="#,###", currency_precision=None):
			self.assertEqual(voucher_build.precisions(), (2, 0))
		with self.site_settings(number_format="#,###.###", currency_precision=None):
			self.assertEqual(voucher_build.precisions(), (3, 3))

	def site_settings(self, **defaults):
		"""Patch the site-level defaults `precisions()` reads (rule D-1). A None value is an unset default."""
		real = frappe.db.get_default

		def get_default(key, parent="__default"):
			return defaults[key] if key in defaults else real(key, parent)

		return patch.object(frappe.db, "get_default", side_effect=get_default)

	def kwd_company(self) -> str:
		"""The fixture company on a 3-decimal currency; the site stays on a 2-decimal number format."""
		frappe.db.set_value("Company", self.company, "default_currency", "KWD")
		frappe.db.set_value("Currency", "KWD", "number_format", "#,###.###")
		frappe.db.value_cache.clear()
		self.addCleanup(frappe.db.value_cache.clear)
		return self.company

	def test_share_precision_follows_the_company_currency(self) -> None:
		"""D-1 (BN-26): a KWD company on a 2-decimal site gets share precision 3; the site alone gets 2."""
		company = self.kwd_company()
		with self.site_settings(number_format="#,###.##", currency_precision=None):
			self.assertEqual(voucher_build.precisions(company), (2, 3))
			self.assertEqual(voucher_build.precisions(), (2, 2))
		with self.site_settings(number_format="#,###.###", currency_precision=None):
			self.assertEqual(voucher_build.precisions(self.fx.company), (3, 3))

	def test_open_precision_ignores_the_company_currency(self) -> None:
		"""COR-m6: AR's open test never reads the company currency, so a KWD company on a 2-decimal site opens at 2."""
		company = self.kwd_company()
		with self.site_settings(number_format="#,###.##", currency_precision=None):
			self.assertEqual(voucher_build.precisions(company), (2, 3))

	def test_zero_currency_precision_opens_at_two(self) -> None:
		"""COR-m6: `currency_precision` "0" is 0 for AR's `get_currency_precision() or 2`, so 2 and not the format's 3."""
		with self.site_settings(number_format="#,###.###", currency_precision="0"):
			open_precision, _ = voucher_build.precisions()
		self.assertEqual(open_precision, 2)

	def test_zero_currency_precision_share_rule_per_major(self) -> None:
		"""v15 reads "0" as unset for the share rule (format wins); v16 reads it as 0. The open rule stays AR's."""
		with self.site_settings(number_format="#,###.###", currency_precision="0"):
			share_precision = 3 if current_major() == "15" else 0
			self.assertEqual(voucher_build.precisions(), (2, share_precision))
			with self.without_frappe_get_currency_precision():
				self.assertEqual(voucher_build.precisions(), (2, 3))  # v15 get_field_precision rule

	@contextmanager
	def without_frappe_get_currency_precision(self):
		"""Make `frappe.utils.data.get_currency_precision` unimportable, as on v15."""
		from frappe.utils import data

		saved = data.__dict__.pop("get_currency_precision", None)
		try:
			yield
		finally:
			if saved is not None:
				data.get_currency_precision = saved

	def test_open_precision_matches_ar_on_every_setting(self) -> None:
		"""COR-m6 parity: the open precision is what AR's own helper gives, for each format and setting."""
		from erpnext.accounts.utils import get_currency_precision

		for number_format in ("#,###", "#,###.##", "#,###.###", "#,###.####", None):
			for configured in (None, "", "0", "1", "2", "4"):
				with self.site_settings(number_format=number_format, currency_precision=configured):
					expected = get_currency_precision() or 2
					self.assertEqual(
						voucher_build.precisions(self.fx.company)[0], expected, (number_format, configured)
					)

	def test_site_currency_precision_wins(self) -> None:
		"""D-1: a set `currency_precision` beats both number formats, even when it is lower."""
		company = self.kwd_company()
		with self.site_settings(number_format="#,###.###", currency_precision="2"):
			self.assertEqual(voucher_build.precisions(company), (2, 2))
		with self.site_settings(number_format="#,###.##", currency_precision="4"):
			self.assertEqual(voucher_build.precisions(company), (4, 4))

	def test_unpaid_term_outstanding_equals_its_total(self) -> None:
		"""BN-26: on a 3-decimal company an unpaid term is open for exactly its total (3-decimal site: AR agrees)."""
		invoice = self.fx.invoice(terms=2)  # posted while the company is still on INR
		company = self.kwd_company()
		total = Decimal("100.125")
		frappe.db.set_value(
			"Sales Invoice",
			invoice.name,
			{"base_grand_total": total, "grand_total": total},
			update_modified=False,
		)
		frappe.db.set_value(
			"Payment Ledger Entry",
			{"voucher_type": "Sales Invoice", "voucher_no": invoice.name},
			{"amount": total, "amount_in_account_currency": total},
			update_modified=False,
		)
		for term, amount in zip(invoice.payment_schedule, ("50.063", "50.062"), strict=True):
			frappe.db.set_value(
				"Payment Schedule", term.name, "base_payment_amount", amount, update_modified=False
			)
		with self.site_settings(number_format="#,###.###", currency_precision=None):
			rows = _items(voucher_build.build(company, BUILD, [_key(invoice)], WIDE), invoice)
		self.assertEqual(len(rows), 2)
		for row in rows:
			self.assertEqual(row["open_company"], row["amount_company"], row["term_idx"])
		self.assertEqual(sum(row["open_company"] for row in rows), total)

	def test_residual_below_the_ar_precision_is_not_open(self) -> None:
		"""CDX-4: a 2-decimal site, a KWD company and a residual of 0.004: AR rounds it to 0, so no row is open."""
		invoice = self.fx.invoice(terms=2)
		company = self.kwd_company()
		residual = Decimal("0.004")
		frappe.db.set_value(
			"Sales Invoice",
			invoice.name,
			{"base_grand_total": residual, "grand_total": residual},
			update_modified=False,
		)
		frappe.db.set_value(
			"Payment Ledger Entry",
			{"voucher_type": "Sales Invoice", "voucher_no": invoice.name},
			{"amount": residual, "amount_in_account_currency": residual},
			update_modified=False,
		)
		for term, amount in zip(invoice.payment_schedule, ("0.002", "0.002"), strict=True):
			frappe.db.set_value(
				"Payment Schedule", term.name, "base_payment_amount", amount, update_modified=False
			)
		with self.site_settings(number_format="#,###.##", currency_precision=None):
			result = voucher_build.build(company, BUILD, [_key(invoice)], WIDE)
		self.assertEqual([row for row in _items(result, invoice) if row["open_company"]], [])
