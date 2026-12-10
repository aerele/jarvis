"""Smoke tests for the real vouchers used by Payment Calendar v2 tests."""

from decimal import Decimal
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

import frappe
from frappe.model.document import Document
from frappe.tests.utils import FrappeTestCase

from jarvis.payment_calendar.open_index.constants import SIDES
from jarvis.tests.payment_calendar_fixtures import require_calendar_test_site
from jarvis.tests.pcal_v2_fixtures import V2Fixtures


class TestV2FixtureSiteGuard(TestCase):
	def test_refuses_other_site(self) -> None:
		"""Even a correctly prefixed fixture must refuse the read-only site."""
		with (
			patch.object(frappe, "local", SimpleNamespace(site="jarvis_playground.localhost")),
			patch.object(frappe, "get_installed_apps") as installed_apps,
			self.assertRaisesRegex(AssertionError, "disposable"),
		):
			V2Fixtures("_JPC2_123abc")
		installed_apps.assert_not_called()


class TestV2Fixtures(FrappeTestCase):
	@classmethod
	def setUpClass(cls) -> None:
		"""Keep one company and its masters for the whole test class."""
		require_calendar_test_site()
		super().setUpClass()
		frappe.set_user("Administrator")
		cls.fx = V2Fixtures("_JPC2_" + uuid4().hex[:10])

	def setUp(self) -> None:
		"""Roll back each test's vouchers while keeping the class masters."""
		savepoint = "pcal_v2_fixture_smoke"
		frappe.db.savepoint(savepoint)
		self.addCleanup(frappe.db.rollback, save_point=savepoint)

	def test_company_and_masters(self) -> None:
		"""Check that the party and bank accounts belong to the INR company."""
		self.assertEqual(frappe.db.get_value("Company", self.fx.company, "default_currency"), "INR")
		self.assertTrue(frappe.db.exists("Customer", self.fx.customer))
		self.assertTrue(frappe.db.exists("Supplier", self.fx.supplier))
		for account, account_type in (
			(self.fx.receivable, "Receivable"),
			(self.fx.payable, "Payable"),
			(self.fx.bank, "Bank"),
		):
			self.assertEqual(
				frappe.db.get_value("Account", account, ["company", "account_type"]),
				(self.fx.company, account_type),
			)

	def test_sales_invoice_with_discounted_terms(self) -> None:
		"""Check the Sales Invoice schedule and receivable ledger."""
		invoice = self.fx.invoice(side="Receivable", terms=3)
		self._assert_discounted_terms(invoice, "Sales Invoice")

	def test_purchase_invoice_with_discounted_terms(self) -> None:
		"""Check the Purchase Invoice schedule and payable ledger."""
		invoice = self.fx.invoice(side="Payable", terms=3)
		self._assert_discounted_terms(invoice, "Purchase Invoice")

	def test_payment_with_term(self) -> None:
		"""Check the payment reference, term settlement and ledger on both sides."""
		for side in SIDES:
			with self.subTest(side=side):
				invoice = self.fx.invoice(side=side)
				term = invoice.payment_schedule[0].payment_term
				payment = self.fx.payment_entry(invoice, amount=Decimal("10"), term=term)
				self._assert_submitted(payment, "Payment Entry")
				self.assertEqual(payment.references[0].payment_term, term)
				self.assertEqual(payment.references[0].reference_name, invoice.name)
				self.assertEqual(_money(invoice.reload().payment_schedule[0].paid_amount), Decimal("10"))
				self.assertEqual(self._ledger_total(payment, against=invoice), Decimal("-10"))

	def test_payment_without_term(self) -> None:
		"""Check the linked ledger row for an allocation without a term."""
		invoice = self.fx.invoice(terms=0)
		payment = self.fx.payment_entry(invoice, amount=Decimal("10"))
		self._assert_submitted(payment, "Payment Entry")
		self.assertFalse(payment.references[0].payment_term)
		self.assertEqual(self._ledger_total(payment, against=invoice), Decimal("-10"))

	def test_unallocated_payment(self) -> None:
		"""Check that the ledger points back to the payment."""
		payment = self.fx.payment_entry(amount=Decimal("17"))
		self._assert_submitted(payment, "Payment Entry")
		self.assertFalse(payment.references)
		self.assertEqual(_money(payment.unallocated_amount), Decimal("17"))
		self.assertEqual(self._ledger_total(payment, against=payment), Decimal("-17"))

	def test_journal_entry_two_parties(self) -> None:
		"""Check the receivable and payable rows from one journal."""
		journal = self.fx.journal_entry()
		self._assert_submitted(journal, "Journal Entry")
		self.assertEqual(
			{(row.party_type, row.party, _money(row.amount)) for row in self._ledger(journal)},
			{("Customer", self.fx.customer, Decimal("100")), ("Supplier", self.fx.supplier, Decimal("100"))},
		)

	def test_credit_note_linked_and_unlinked(self) -> None:
		"""Check that linked and standalone returns use the correct ledger keys."""
		for side in SIDES:
			with self.subTest(side=side):
				invoice = self.fx.invoice(side=side)
				linked = self.fx.credit_note(invoice, side=side)
				unlinked = self.fx.credit_note(side=side)
				for note in (linked, unlinked):
					self._assert_submitted(note, invoice.doctype)
					self.assertEqual(note.is_return, 1)
				self.assertEqual(linked.return_against, invoice.name)
				self.assertEqual(self._ledger_total(linked, against=invoice), Decimal("-20"))
				self.assertFalse(unlinked.return_against)
				self.assertEqual(self._ledger_total(unlinked, against=unlinked), Decimal("-20"))

	def test_credit_note_updates_outstanding_for_self(self) -> None:
		"""Check that the return leaves the original invoice outstanding."""
		invoice = self.fx.invoice()
		note = self.fx.credit_note(invoice, update_outstanding_for_self=True)
		self._assert_submitted(note, "Sales Invoice")
		self.assertEqual(note.return_against, invoice.name)
		self.assertEqual(note.update_outstanding_for_self, 1)
		self.assertEqual(self._ledger_total(note, against=note), Decimal("-20"))
		self.assertEqual(_money(invoice.reload().outstanding_amount), Decimal("100"))

	def test_write_off(self) -> None:
		"""Check that the write-off reduces the payable amount."""
		invoice = self.fx.write_off_invoice()
		self._assert_submitted(invoice, "Purchase Invoice")
		self.assertEqual(_money(invoice.write_off_amount), Decimal("5"))
		self.assertEqual(_money(invoice.outstanding_amount), Decimal("95"))
		self.assertEqual(self._ledger_total(invoice, against=invoice), Decimal("95"))

	def test_order_advance(self) -> None:
		"""Check that only the advance ledger points to the order."""
		order, payment = self.fx.advance()
		self._assert_submitted(order, "Sales Order")
		self._assert_submitted(payment, "Payment Entry")
		self.assertEqual(payment.references[0].reference_name, order.name)
		self.assertEqual(_money(order.reload().advance_paid), Decimal("25"))
		self.assertEqual(self._ledger_total(payment, against=payment), Decimal("-25"))
		self.assertTrue(
			frappe.db.exists(
				"Advance Payment Ledger Entry",
				{
					"voucher_type": payment.doctype,
					"voucher_no": payment.name,
					"against_voucher_type": order.doctype,
					"against_voucher_no": order.name,
					"delinked": 0,
				},
			)
		)

	def test_revalued_fx_invoice(self) -> None:
		"""Check that revaluation adds company currency without changing USD."""
		invoice, revaluation, journal = self.fx.fx_revaluation()
		self._assert_submitted(invoice, "Sales Invoice")
		self._assert_submitted(revaluation, "Exchange Rate Revaluation")
		self._assert_submitted(journal, "Journal Entry")
		self.assertEqual(invoice.currency, "USD")
		self.assertEqual(invoice.party_account_currency, "USD")
		self.assertEqual(_money(invoice.base_grand_total), Decimal("8000"))
		self.assertEqual(journal.voucher_type, "Exchange Rate Revaluation")
		self.assertIn(revaluation.name, {row.reference_name for row in journal.accounts})
		lines = self._ledger(journal)
		self.assertTrue(lines)
		self.assertEqual(sum(_money(row.amount) for row in lines), Decimal("500"))
		self.assertEqual(sum(_money(row.amount_in_account_currency) for row in lines), Decimal("0"))

	def test_pos_consolidation(self) -> None:
		"""Check that consolidation creates a settled Sales Invoice."""
		pos_invoice, invoice = self.fx.pos_consolidation()
		self._assert_submitted(pos_invoice, "POS Invoice")
		self._assert_submitted(invoice, "Sales Invoice")
		self.assertEqual(pos_invoice.consolidated_invoice, invoice.name)
		self.assertEqual(invoice.is_consolidated, 1)
		self.assertEqual(_money(invoice.grand_total), Decimal("100"))
		self.assertEqual(_money(invoice.outstanding_amount), Decimal("0"))

	def test_opening_invoice(self) -> None:
		"""Check that opening invoices post their party balances on both sides."""
		for side in SIDES:
			with self.subTest(side=side):
				invoice = self.fx.opening_invoice(side=side)
				self._assert_submitted(invoice, invoice.doctype)
				self.assertEqual(invoice.is_opening, "Yes")
				self.assertEqual(self._ledger_total(invoice, against=invoice), Decimal("100"))

	def test_paid_purchase_invoice(self) -> None:
		"""Check that the invoice posts the bank amount on submit."""
		invoice = self.fx.paid_purchase_invoice()
		self._assert_submitted(invoice, "Purchase Invoice")
		self.assertEqual(invoice.is_paid, 1)
		self.assertEqual(_money(invoice.paid_amount), Decimal("100"))
		self.assertEqual(_money(invoice.outstanding_amount), Decimal("0"))
		self.assertTrue(
			frappe.db.exists(
				"GL Entry",
				{
					"voucher_type": invoice.doctype,
					"voucher_no": invoice.name,
					"account": self.fx.bank,
				},
			)
		)

	def test_on_hold_purchase_invoice(self) -> None:
		"""Check that the hold keeps the outstanding amount."""
		invoice = self.fx.on_hold_purchase_invoice()
		self._assert_submitted(invoice, "Purchase Invoice")
		self.assertEqual(invoice.on_hold, 1)
		self.assertTrue(invoice.invoice_is_blocked())
		self.assertEqual(_money(invoice.outstanding_amount), Decimal("100"))

	def test_employee_expense_claim(self) -> None:
		"""Check the employee payable when the site has HRMS."""
		result = self.fx.expense_claim()
		if "hrms" not in frappe.get_installed_apps():
			self.assertIsNone(result)
			return
		employee, claim = result
		self.assertTrue(frappe.db.exists("Employee", employee.name))
		self._assert_submitted(claim, "Expense Claim")
		self.assertEqual(claim.employee, employee.name)
		self.assertEqual(self._ledger_total(claim, against=claim), Decimal("100"))

	def test_unreconcile_payment(self) -> None:
		"""Check that unreconciliation restores invoice and payment balances."""
		invoice = self.fx.invoice(terms=0)
		payment = self.fx.payment_entry(invoice, amount=Decimal("20"))
		self.assertEqual(_money(invoice.reload().outstanding_amount), Decimal("80"))
		unreconcile = self.fx.unreconcile_payment(payment)
		self._assert_submitted(unreconcile, "Unreconcile Payment")
		self.assertEqual(unreconcile.allocations[0].reference_name, invoice.name)
		self.assertEqual(
			frappe.db.get_value("Unreconcile Payment Entries", unreconcile.allocations[0].name, "unlinked"), 1
		)
		self.assertEqual(self._ledger_total(payment, against=payment), Decimal("-20"))
		self.assertEqual(_money(invoice.reload().outstanding_amount), Decimal("100"))

	def test_cancel_with_payment_unlink(self) -> None:
		"""Check that cancellation leaves the unlinked payment submitted."""
		invoice = self.fx.invoice(terms=0)
		payment = self.fx.payment_entry(invoice, amount=Decimal("20"))
		field = "unlink_payment_on_cancellation_of_invoice"
		before = frappe.db.get_single_value("Accounts Settings", field)
		self.fx.cancel_with_payment_unlink(invoice)
		self.assertEqual(invoice.reload().docstatus, 2)
		self._assert_submitted(payment.reload(), "Payment Entry")
		self.assertFalse(payment.references)
		self.assertEqual(self._ledger_total(payment, against=payment), Decimal("-20"))
		self.assertEqual(frappe.db.get_single_value("Accounts Settings", field), before)

	def test_k48_invoices(self) -> None:
		"""Check the exact stored values for all six K-48 cases."""
		for side in SIDES:
			with self.subTest(side=side):
				cases = self.fx.k48_invoices(side=side)
				internal_flag = "is_internal_customer" if side == "Receivable" else "is_internal_supplier"
				for key in ("same_company", "other_company", "null", "empty"):
					invoice = cases[key]
					self._assert_submitted(invoice, invoice.doctype)
					self.assertEqual(invoice.get(internal_flag), 1)
					self.assertEqual(_money(invoice.grand_total), Decimal("100"))
				self.assertEqual(cases["same_company"].represents_company, self.fx.company)
				other = cases["other_company"].represents_company
				self.assertNotEqual(other, self.fx.company)
				self.assertTrue(frappe.db.exists("Company", other))
				self.assertIsNone(cases["null"].represents_company)
				self.assertEqual(cases["empty"].represents_company, "")
				for key, is_return in (("zero", 0), ("zero_return", 1)):
					invoice = cases[key]
					self._assert_submitted(invoice, invoice.doctype)
					self.assertEqual(_money(invoice.grand_total), Decimal("0"))
					self.assertEqual(invoice.is_return, is_return)

	def test_immutable_ledger_cancel_reversal_rows(self) -> None:
		"""Check active reversal rows and restoration of nested ledger settings."""
		from erpnext.accounts.utils import is_immutable_ledger_enabled

		before = is_immutable_ledger_enabled()
		with self.fx.immutable_ledger(True):
			self.assertTrue(is_immutable_ledger_enabled())
			invoice = self.fx.invoice(terms=0)
			original = self._ledger(invoice)
			self.assertEqual([_money(row.amount) for row in original], [Decimal("100")])
			invoice.cancel()
			self.assertEqual(invoice.reload().docstatus, 2)
			self.assertEqual(
				sorted(_money(row.amount) for row in self._ledger(invoice)),
				[
					Decimal("-100"),
					Decimal("100"),
				],
			)
			self.assertIn(original[0].name, {row.name for row in self._ledger(invoice)})
			with self.fx.immutable_ledger(False):
				self.assertFalse(is_immutable_ledger_enabled())
				mutable_invoice = self.fx.invoice(terms=0)
				mutable_invoice.cancel()
				self.assertFalse(self._ledger(mutable_invoice))
			self.assertTrue(is_immutable_ledger_enabled())
		self.assertEqual(is_immutable_ledger_enabled(), before)

	def test_cleanup_by_prefix(self) -> None:
		"""Check that cleanup removes the owned documents, children and ledgers."""
		owned = V2Fixtures("_JPC2_" + uuid4().hex[:10])
		invoice = owned.invoice()
		payment = owned.payment_entry(
			invoice, amount=Decimal("10"), term=invoice.payment_schedule[0].payment_term
		)
		untouched = self.fx.invoice()
		owned.cleanup()
		owned.cleanup()
		for doctype, name in (
			("Company", owned.company),
			("Customer", owned.customer),
			("Supplier", owned.supplier),
			("Account", owned.bank),
			("Sales Invoice", invoice.name),
			("Payment Entry", payment.name),
		):
			self.assertFalse(frappe.db.exists(doctype, name))
		self.assertFalse(frappe.db.exists("Payment Schedule", {"parent": invoice.name}))
		self.assertFalse(frappe.db.exists("Payment Entry Reference", {"parent": payment.name}))
		self.assertFalse(frappe.db.exists("Payment Ledger Entry", {"company": owned.company}))
		self.assertFalse(frappe.db.exists("GL Entry", {"company": owned.company}))
		self.assertTrue(frappe.db.exists("Company", self.fx.company))
		self._assert_submitted(untouched, "Sales Invoice")
		self.assertEqual(self._ledger_total(untouched, against=untouched), Decimal("100"))

	def _assert_discounted_terms(self, invoice: Document, doctype: str) -> None:
		"""Check the allocation total and configured discount."""
		self._assert_submitted(invoice, doctype)
		self.assertEqual(len(invoice.payment_schedule), 3)
		self.assertEqual(
			sum(_money(term.payment_amount) for term in invoice.payment_schedule), Decimal("100")
		)
		self.assertEqual(_money(invoice.payment_schedule[0].discount), Decimal("10"))
		self.assertTrue(invoice.payment_schedule[0].discount_date)
		self.assertEqual(self._ledger_total(invoice, against=invoice), Decimal("100"))

	def _assert_submitted(self, doc: Document, doctype: str) -> None:
		"""Check the persisted status and fixture prefix."""
		self.assertEqual(doc.doctype, doctype)
		self.assertTrue(doc.name.startswith("_JPC2_"), doc.name)
		self.assertEqual(frappe.db.get_value(doctype, doc.name, "docstatus"), 1)

	def _ledger(self, doc: Document) -> list:
		"""Read the active ledger for this voucher in its company."""
		return frappe.get_all(
			"Payment Ledger Entry",
			filters={
				"company": doc.company,
				"voucher_type": doc.doctype,
				"voucher_no": doc.name,
				"delinked": 0,
			},
			fields=[
				"name",
				"party_type",
				"party",
				"against_voucher_type",
				"against_voucher_no",
				"amount",
				"amount_in_account_currency",
			],
		)

	def _ledger_total(self, doc: Document, *, against: Document) -> Decimal:
		"""Sum the account currency amounts for one target voucher."""
		return sum(
			(
				_money(row.amount_in_account_currency)
				for row in self._ledger(doc)
				if (row.against_voucher_type, row.against_voucher_no) == (against.doctype, against.name)
			),
			Decimal("0"),
		)


def _money(value: object) -> Decimal:
	"""Read an ERPNext currency field as a Decimal."""
	return Decimal(str(value))
