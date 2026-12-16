"""R1a-AC11: Decimal ledger balances, open rows and full amount shares."""

from dataclasses import replace
from datetime import date
from decimal import ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal, localcontext
from importlib import import_module
from sys import modules
from types import ModuleType
from unittest import TestCase
from unittest.mock import patch

from jarvis.payment_calendar.open_index.open_amounts import (
	InvoiceInput,
	TermInput,
	VoucherInput,
	VoucherResult,
	invoice_open_items,
	is_open,
	other_open_items,
	round_amount,
	term_shares,
)

D = Decimal
POSTING = date(2026, 12, 1)
DUE = date(2026, 12, 15)
LATER = date(2026, 12, 31)
SI = "Sales Invoice"
PI = "Purchase Invoice"
PE = "Payment Entry"
JE = "Journal Entry"


class OpenAmountsCase(TestCase):
	def test_public_round_amount_is_half_up_at_the_precision(self) -> None:
		self.assertEqual(round_amount(D("0.125"), 2), D("0.13"))
		self.assertEqual(round_amount(D("-0.125"), 2), D("-0.13"))
		self.assertEqual(round_amount(D("1.5"), 0), D("2"))

	def test_public_is_open_needs_both_currencies_unless_exchange(self) -> None:
		self.assertTrue(is_open(D("1"), D("1")))
		self.assertFalse(is_open(D("1"), D("0")))
		self.assertFalse(is_open(D("0"), D("1")))
		self.assertTrue(is_open(D("1"), D("0"), exchange=True))
		self.assertFalse(is_open(D("0"), D("0"), exchange=True))

	def test_multi_term_discount(self) -> None:
		"""Use the base paid amount and convert the discount before allocating credit."""
		terms = (
			_term(1, "55", paid="10", base_paid="20", discount="5"),
			_term(2, "65", due=LATER),
		)
		inv = _invoice(
			"120",
			terms,
			_entry("120", "60"),
			_payment("-40", "-20"),
			_entry("-12", "-6", voucher_no="CN"),
			conversion_rate=D(2),
		)
		result = invoice_open_items(inv, 2)
		self.assertEqual(
			_open_rows(result),
			[(1, "term", DUE, D("13"), D("6.50")), (2, "term", LATER, D("55"), D("27.50"))],
		)
		self.assertIsNone(result.breach)

	def test_stale_schedule_paid_amount(self) -> None:
		"""Take only what the term and live payment pool can cover, in AR order."""
		terms = (
			_term(1, "50"),
			_term(2, "30", paid="100", due=LATER),
			_term(3, "20", paid="90", due=DUE),
		)
		for paid, expected in (("-40", {1: D(50), 3: D(10)}), ("-60", {1: D(40)})):
			with self.subTest(paid=paid):
				result = invoice_open_items(_invoice("100", terms, _entry("100"), _payment(paid)), 2)
				self.assertEqual({row.term_idx: row.open_company for row in result.rows}, expected)
				self.assertIsNone(result.breach)
		tied = (_term(1, "25", due=LATER), _term(3, "25"), _term(2, "25"))
		result = invoice_open_items(_invoice("75", tied, _entry("75"), _payment("-35")), 2)
		self.assertEqual({row.term_idx: row.open_company for row in result.rows}, {3: D(15), 1: D(25)})

	def test_write_off(self) -> None:
		"""Remove the POS write-off from the payment pool once."""
		terms = (_term(1, "45"), _term(2, "50", due=LATER))
		inv = _invoice("100", terms, _entry("100"), _entry("-5"), _payment("-30"), base_write_off_amount=D(5))
		result = invoice_open_items(inv, 2)
		self.assertEqual([row.open_company for row in result.rows], [D(15), D(50)])
		self.assertIsNone(result.breach)

	def test_advance_writeoff_multiterm_expected_diff(self) -> None:
		"""Keep the ledger's 57 open when AR's extra write-off would leave 52."""
		terms = (_term(1, "35"), _term(2, "40", due=LATER))
		inv = _invoice(
			"100",
			terms,
			_entry("100"),
			_entry("-5"),
			_payment("-20"),
			_payment("-18", voucher_no="PE-2"),
			base_write_off_amount=D(5),
			total_advance=D(20),
		)
		result = invoice_open_items(inv, 2)
		self.assertEqual([row.open_company for row in result.rows], [D(17), D(40)])
		self.assertEqual(sum(row.open_company for row in result.rows), D(57))
		ar_terms = (D(12), D(40))
		self.assertEqual(
			[row.open_company - ar_open for row, ar_open in zip(result.rows, ar_terms, strict=True)],
			[D(5), D(0)],
		)

	def test_credit_note_folding(self) -> None:
		"""Fold both the credit and a refund posted against the linked return."""
		credit = _entry("-25", voucher_no="CN", against_voucher_no="CN")
		refund = _payment("5", against_voucher_no="CN")
		terms = (_term(1, "40"), _term(2, "60", due=LATER))
		inv = _invoice(
			"100", terms, _entry("100"), credit, refund, _payment("-10"), return_entries={"CN": "INV"}
		)
		result = invoice_open_items(inv, 2)
		self.assertEqual([row.open_company for row in result.rows], [D(10), D(60)])
		linked_return = _invoice(
			"-25", (), credit, refund, voucher_no="CN", is_return=True, return_against="INV"
		)
		self.assertEqual(invoice_open_items(linked_return, 2).rows, ())

	def test_self_outstanding_return_adjustment(self) -> None:
		"""Keep a self-outstanding return separate even when it has return_against."""
		inv = _invoice(
			"-30",
			(),
			_entry("-30", voucher_no="CN", against_voucher_no="CN"),
			voucher_no="CN",
			is_return=True,
			return_against="INV",
			update_outstanding_for_self=True,
		)
		[row] = invoice_open_items(inv, 2).rows
		self.assertEqual((row.kind, row.adjustment_kind, row.posting_date), ("adjustment", "return", POSTING))
		self.assertEqual((row.open_company, row.open_account), (D(-30), D(-30)))
		self.assertEqual(row.amount_account, D(-30))
		self.assertIsNone(row.due_date)

	def test_surplus_row(self) -> None:
		"""Put unused paid and credit pools into a single negative surplus row."""
		inv = _invoice(
			"100", (_term(1, "100"),), _entry("100"), _payment("-105"), _entry("-8", voucher_no="CN")
		)
		[row] = invoice_open_items(inv, 2).rows
		self.assertEqual((row.kind, row.adjustment_kind), ("adjustment", "surplus"))
		self.assertEqual((row.open_company, row.open_account), (D(-13), D(-13)))

	def test_basis_residual_positive_last_term(self) -> None:
		"""Apply a positive residual to the last AR term, even if it is not the highest idx."""
		terms = (_term(2, "50", paid="10", due=LATER), _term(1, "49"))
		result = invoice_open_items(_invoice("100", terms, _entry("100"), _payment("-10")), 2)
		self.assertEqual({row.term_idx: row.open_company for row in result.rows}, {2: D(40), 1: D(50)})

	def test_basis_residual_negative_adjustment(self) -> None:
		"""Leave the term bases intact and put a negative residual in Adjustments."""
		terms = (_term(1, "50"), _term(2, "51", due=LATER))
		result = invoice_open_items(_invoice("100", terms, _entry("100"), _payment("-10")), 2)
		self.assertEqual([row.open_company for row in result.rows], [D(40), D(51), D(-1)])
		self.assertEqual(result.rows[-1].adjustment_kind, "surplus")
		self.assertIsNone(result.breach)

	def test_negative_pool_extra_open(self) -> None:
		"""Restore unreconciled advance to the last open term."""
		terms = (_term(1, "40"), _term(2, "40", due=LATER))
		result = invoice_open_items(_invoice("100", terms, _entry("100"), total_advance=D(20)), 2)
		self.assertEqual([row.open_company for row in result.rows], [D(40), D(60)])
		self.assertIsNone(result.breach)

	def test_fx_account_split_remainder(self) -> None:
		"""Give the last open term the account-currency rounding remainder."""
		terms = (_term(1, "10"), _term(2, "10"), _term(3, "10", due=LATER))
		result = invoice_open_items(_invoice("30", terms, _entry("30", "10")), 2)
		self.assertEqual([row.open_account for row in result.rows], [D("3.33"), D("3.33"), D("3.34")])
		self.assertEqual([row.amount_account for row in result.rows], [D(10)] * 3)
		self.assertIsNone(result.breach)

	def test_below_precision_not_open(self) -> None:
		"""Round the voucher balance before the open test."""
		for paid, expected in (("-99.996", []), ("-99.995", [D("0.01")])):
			with self.subTest(paid=paid):
				result = invoice_open_items(_invoice("100", (), _entry("100"), _payment(paid)), 2)
				self.assertEqual([row.open_company for row in result.rows], expected)

	def test_fx_remainder_not_open(self) -> None:
		"""A balance that rounds to zero in either currency is closed."""
		for company, account, company_paid, account_paid in (
			("100", "9.999", "-99.99", "-10"),
			("100.001", "10", "-100", "-9.99"),
		):
			with self.subTest(company=company, account=account):
				inv = _invoice("100", (), _entry(company, account), _payment(company_paid, account_paid))
				self.assertEqual(invoice_open_items(inv, 2).rows, ())

	def test_invariant_breach_one_undated_term(self) -> None:
		"""Dropping a negative schedule term cannot lose part of the balance."""
		terms = (_term(1, "-5"), _term(2, "105", due=LATER))
		result = invoice_open_items(_invoice("100", terms, _entry("100", "10")), 2)
		self.assertEqual(result.breach, "invariant")
		self.assertEqual(_open_rows(result), [(0, "term", None, D(100), D(10))])

	def test_open_gt_total_breach_row(self) -> None:
		"""Compare term open with T and replace all rows, including surplus."""
		terms = (_term(1, "60"), _term(2, "55", due=LATER))
		result = invoice_open_items(_invoice("100", terms, _entry("105")), 2)
		self.assertEqual(result.breach, "open_gt_total")
		self.assertEqual(_open_rows(result), [(0, "breach", None, D(0), D(0))])
		self.assertIsNone(result.rows[0].adjustment_kind)

	def test_penny_over_schedule_is_terms_plus_one_surplus_not_breach(self) -> None:
		"""A 30.00 / 30.00 / 30.01 schedule on 90.00 gives its terms and one -0.01 surplus (net 90.00)."""
		terms = (_term(1, "30"), _term(2, "30", due=DUE), _term(3, "30.01", due=LATER))
		result = invoice_open_items(_invoice("90", terms, _entry("90")), 2)
		self.assertIsNone(result.breach)
		self.assertEqual(
			[(row.kind, row.adjustment_kind, row.open_company) for row in result.rows],
			[
				("term", None, D("30")),
				("term", None, D("30")),
				("term", None, D("30.01")),
				("adjustment", "surplus", D("-0.01")),
			],
		)
		self.assertEqual(sum((row.open_company for row in result.rows), D(0)), D("90"))
		self.assertEqual(sum((row.open_account for row in result.rows), D(0)), D("90"))

	def test_real_breach_on_the_penny_over_schedule_stays_one_breach_row(self) -> None:
		"""A balance of 90.02 on the same schedule puts the net open above T: one breach row."""
		terms = (_term(1, "30"), _term(2, "30", due=DUE), _term(3, "30.01", due=LATER))
		result = invoice_open_items(_invoice("90", terms, _entry("90.02")), 2)
		self.assertEqual(result.breach, "open_gt_total")
		self.assertEqual(_open_rows(result), [(0, "breach", None, D(0), D(0))])

	def test_rounding_open_exceeds_grand_not_breach(self) -> None:
		"""Allow an open amount above G up to T, including a term above its share."""
		terms = (_term(1, "50"), _term(2, "50", due=LATER))
		inv = _invoice(
			"99.98",
			terms,
			_entry("100.01"),
			base_rounding_adjustment=D("0.03"),
			base_rounded_total=D("100.01"),
		)
		result = invoice_open_items(inv, 2)
		self.assertEqual(
			[(row.amount_company, row.open_company) for row in result.rows],
			[(D("50.01"), D("50")), (D("50"), D("50.01"))],
		)
		self.assertIsNone(result.breach)
		no_rounding = replace(inv, base_rounding_adjustment=D(0))
		self.assertEqual(invoice_open_items(no_rounding, 2).breach, "open_gt_total")

	def test_je_two_parties(self) -> None:
		"""Keep distinct balances for each account and party in one JE."""
		rows = (
			_entry("50", voucher_type=JE, account="A", due_date=DUE),
			_entry("25", voucher_type=JE, account="A", party="Second", due_date=LATER),
			_entry("-5", voucher_type=JE, account="B"),
			_payment("-20", against_voucher_type=JE, account="A"),
		)
		result = other_open_items(_voucher(JE, *rows), 2)
		self.assertEqual(
			{
				(row.account, row.party): (row.kind, row.due_date, row.amount_company, row.open_company)
				for row in result.rows
			},
			{
				("A", "First"): ("due", DUE, D(50), D(30)),
				("A", "Second"): ("due", LATER, D(25), D(25)),
				("B", "First"): ("adjustment", None, D(-5), D(-5)),
			},
		)

	def test_foreign_only_party_group_gives_no_row(self) -> None:
		"""EDG-m5: a party whose only entries against the voucher come from other vouchers has no own row to date."""
		own_elsewhere = _entry(
			"40", voucher_type=JE, voucher_no="INV", against_voucher_type=SI, against_voucher_no="OTHER"
		)
		for amount, name in (("-20", "credit"), ("20", "debit")):
			with self.subTest(name):
				foreign = _payment(amount, against_voucher_type=JE, against_voucher_no="INV")
				kept = _entry("25", voucher_type=JE, account="B", due_date=LATER)
				result = other_open_items(_voucher(JE, own_elsewhere, foreign, kept), 2)
				self.assertEqual([(row.account, row.open_company) for row in result.rows], [("B", D(25))])
				exchange = other_open_items(
					_voucher(JE, own_elsewhere, foreign, je_voucher_type="Exchange Gain Or Loss"), 2
				)
				self.assertEqual(exchange.rows, ())

	def test_unallocated_pe_adjustment(self) -> None:
		"""Report only the unallocated part of a payment as its own adjustment."""
		allocated = _payment("-35")
		unallocated = _payment("-15", against_voucher_type=PE, against_voucher_no="PE-1")
		result = other_open_items(_voucher(PE, allocated, unallocated, voucher_no="PE-1"), 2)
		[row] = result.rows
		self.assertEqual(
			(row.kind, row.adjustment_kind, row.open_company), ("adjustment", "unallocated_payment", D(-15))
		)

	def test_employee_expense_claim_due(self) -> None:
		"""Positive Payable PLE sign gives a due, with posting date as the fallback."""
		for due in (DUE, None):
			with self.subTest(due=due):
				entry = _entry("25", voucher_type="Expense Claim", party_type="Employee", due_date=due)
				[row] = other_open_items(_voucher("Expense Claim", entry, side="Payable"), 2).rows
				self.assertEqual(
					(row.kind, row.due_date, row.party_type, row.open_company),
					("due", due or POSTING, "Employee", D(25)),
				)

	def test_zero_total(self) -> None:
		"""A K-44 zero-total invoice or return does not enter the index."""
		for is_return in (False, True):
			with self.subTest(is_return=is_return):
				inv = _invoice("0", (_term(1, "0"),), _entry("10"), is_return=is_return)
				result = invoice_open_items(inv, 2)
				self.assertEqual(result.rows, ())
				self.assertIsNone(result.breach)

	def test_no_schedule_term(self) -> None:
		"""Use the header due date and keep the voucher's full and open amounts."""
		inv = _invoice(
			"100",
			(),
			_entry("100", "20"),
			_payment("-25", "-5"),
			_payment("-50", "-10", delinked=True),
			_payment("-50", "-10", party="Second"),
		)
		result = invoice_open_items(inv, 2)
		self.assertEqual(_open_rows(result), [(0, "term", DUE, D(75), D(15))])
		self.assertEqual((result.rows[0].amount_company, result.rows[0].amount_account), (D(100), D(20)))
		self.assertEqual(other_open_items(inv, 2).rows, ())

	def test_adjustment_kind_each_value(self) -> None:
		"""Classify order advances, JE flags, return, surplus, exchange and ordinary credits."""
		cases = (
			(PE, {"against_voucher_type": "Sales Order"}, {}, "advance"),
			(JE, {"against_voucher_type": "Purchase Order"}, {}, "advance"),
			(JE, {"is_advance": "Yes"}, {}, "advance"),
			(PE, {"is_advance": "Yes"}, {}, "unallocated_payment"),
			(JE, {"is_advance": "No"}, {}, "journal_entry"),
			(JE, {}, {}, "journal_entry"),
			(
				JE,
				{"is_advance": "Yes"},
				{"je_voucher_type": "Exchange Rate Revaluation"},
				"exchange_adjustment",
			),
			(JE, {}, {"je_voucher_type": "Exchange Gain Or Loss"}, "exchange_adjustment"),
			("Expense Claim", {"against_voucher_type": "Purchase Order"}, {}, "other"),
		)
		for doctype, facts, header, expected in cases:
			with self.subTest(doctype=doctype, facts=facts, header=header):
				entry = _entry("-5", voucher_type=doctype, **facts)
				[row] = other_open_items(_voucher(doctype, entry, **header), 2).rows
				self.assertEqual((row.kind, row.adjustment_kind), ("adjustment", expected))

		advance = _entry(
			"-5", "-2", voucher_type=JE, against_voucher_type="Purchase Order", against_voucher_no="PO-1"
		)
		ordinary = _entry("-10", "-4", voucher_type=JE)
		result = other_open_items(_voucher(JE, advance, ordinary), 2)
		self.assertEqual(
			[(row.adjustment_kind, row.open_company, row.open_account) for row in result.rows],
			[("advance", D(-5), D(-2)), ("journal_entry", D(-10), D(-4))],
		)

		entry = _entry("5", "0", voucher_type=JE)
		[row] = other_open_items(_voucher(JE, entry, je_voucher_type="Exchange Gain Or Loss"), 2).rows
		self.assertEqual(
			(row.kind, row.adjustment_kind, row.open_account), ("adjustment", "exchange_adjustment", D(0))
		)
		entry = _entry("0", "5", voucher_type=JE)
		result = other_open_items(_voucher(JE, entry, je_voucher_type="Exchange Rate Revaluation"), 2)
		self.assertEqual(result.rows, ())

		for doctype in (SI, PI):
			with self.subTest(doctype=doctype):
				inv = _invoice(
					"-10", (), _entry("-10", voucher_type=doctype), voucher_type=doctype, is_return=True
				)
				[row] = invoice_open_items(inv, 2).rows
				self.assertEqual(row.adjustment_kind, "return")
		inv = _invoice("10", (), _entry("10"), _payment("-11"))
		[row] = invoice_open_items(inv, 2).rows
		self.assertEqual(row.adjustment_kind, "surplus")

	def test_share_tie_100_01_all_rounding_methods(self) -> None:
		"""The share tie is half-up for every System Settings rounding method."""
		terms = (_term(2, "1"), _term(1, "1"))
		try:
			frappe = import_module("frappe")
		except ModuleNotFoundError as error:
			if error.name != "frappe":
				raise
			frappe = ModuleType("frappe")
		methods = (
			("Banker's Rounding (legacy)", ROUND_HALF_EVEN),
			("Banker's Rounding", ROUND_HALF_EVEN),
			("Commercial Rounding", ROUND_HALF_UP),
		)
		with patch.dict(modules, {"frappe": frappe}):
			for method, rounding in methods:
				settings = {"rounding_method": method}
				with (
					self.subTest(method=method),
					localcontext(rounding=rounding),
					patch.object(frappe, "get_system_settings", settings.get, create=True),
				):
					self.assertEqual(frappe.get_system_settings("rounding_method"), method)
					self.assertEqual(term_shares(D("100.01"), terms, 2), {1: D("50.01"), 2: D("50.00")})

	def test_share_sigma_zero_portion_then_last(self) -> None:
		"""Use the portion sum, then give the highest idx the whole total."""
		terms = (_term(9, "0", portion="1"), _term(1, "0", portion="3"))
		self.assertEqual(term_shares(D(42), terms, 2), {1: D("31.50"), 9: D("10.50")})
		zero_portions = tuple(replace(term, invoice_portion=D(0)) for term in terms)
		self.assertEqual(term_shares(D(42), zero_portions, 2), {1: D(0), 9: D(42)})

	def test_share_negative_return(self) -> None:
		"""Round negative ties away from zero and keep the signed total."""
		terms = (_term(1, "1"), _term(2, "1"))
		self.assertEqual(term_shares(D("-100.01"), terms, 2), {1: D("-50.01"), 2: D("-50.00")})

	def test_share_identities_n_tax_g_t(self) -> None:
		"""Multiply before dividing and preserve each full amount across shares."""
		terms = (_term(1, "1"), _term(2, "2"))
		net, grand, total = D("2.025"), D("20.025"), D("21.00")
		net_shares = term_shares(net, terms, 2)
		grand_shares = term_shares(grand, terms, 2)
		total_shares = term_shares(total, terms, 2)
		self.assertEqual(net_shares, {1: D("0.68"), 2: D("1.345")})
		self.assertEqual(grand_shares, {1: D("6.68"), 2: D("13.345")})
		self.assertEqual(total_shares, {1: D("7.00"), 2: D("14.00")})
		self.assertEqual(sum(net_shares.values()), net)
		self.assertEqual(sum(grand_shares.values()), grand)
		self.assertEqual(sum(total_shares.values()), total)
		tax = {idx: grand_shares[idx] - amount for idx, amount in net_shares.items()}
		rounding = {idx: total_shares[idx] - amount for idx, amount in grand_shares.items()}
		self.assertEqual(tax, {1: D("6.00"), 2: D("12.000")})
		self.assertEqual(rounding, {1: D("0.32"), 2: D("0.655")})
		self.assertEqual(sum(tax.values()), grand - net)
		self.assertEqual(sum(rounding.values()), total - grand)


def _entry(company: str, account_amount: str | None = None, **facts) -> dict:
	"""Build a signed payment ledger entry in the invoice's account."""
	return {
		"amount": D(company),
		"amount_in_account_currency": D(account_amount if account_amount is not None else company),
		"account": "Debtors",
		"account_currency": "USD",
		"party_type": "Customer",
		"party": "First",
		"voucher_type": SI,
		"voucher_no": "INV",
		"against_voucher_no": "INV",
		**facts,
	}


def _payment(company: str, account_amount: str | None = None, **facts) -> dict:
	"""Build a payment allocated to the test invoice by default."""
	return _entry(
		company,
		account_amount,
		**{"voucher_type": PE, "voucher_no": "PE-1", "against_voucher_type": SI, **facts},
	)


def _term(
	idx: int,
	basis: str,
	*,
	due: date = DUE,
	paid: str = "0",
	base_paid: str | None = None,
	discount: str = "0",
	portion: str = "0",
) -> TermInput:
	"""Build a schedule row with amounts stated as decimal strings."""
	return TermInput(
		idx=idx,
		due_date=due,
		base_payment_amount=D(basis),
		paid_amount=D(paid),
		base_paid_amount=D(base_paid) if base_paid is not None else None,
		discounted_amount=D(discount),
		invoice_portion=D(portion),
	)


def _invoice(total: str, terms: tuple[TermInput, ...], *entries: dict, **facts) -> InvoiceInput:
	"""Build an invoice with its schedules and candidate ledger entries."""
	return InvoiceInput(
		**{
			"voucher_type": SI,
			"voucher_no": "INV",
			"side": "Receivable",
			"posting_date": POSTING,
			"due_date": DUE,
			"terms": terms,
			"base_grand_total": D(total),
			"ple_rows": entries,
			**facts,
		}
	)


def _voucher(doctype: str, *entries: dict, **facts) -> VoucherInput:
	"""Build a non-invoice voucher with its candidate ledger entries."""
	return VoucherInput(
		**{
			"voucher_type": doctype,
			"voucher_no": "INV",
			"side": "Receivable",
			"posting_date": POSTING,
			"ple_rows": entries,
			**facts,
		}
	)


def _open_rows(result: VoucherResult) -> list[tuple[int, str, date | None, Decimal, Decimal]]:
	"""Read row identity, date and open amounts in both currencies."""
	return [(row.term_idx, row.kind, row.due_date, row.open_company, row.open_account) for row in result.rows]
