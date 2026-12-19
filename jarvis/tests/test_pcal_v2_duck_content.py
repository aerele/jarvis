# PLAN-QUESTION: §1.1 does not define DuckHeader or the Python row types.
# Use base invoice fields on DuckHeader and named tuples in §1.2 column order.
"""R1c-AC04 checks for the pure DuckDB row builder."""

from dataclasses import replace
from datetime import date
from decimal import Decimal
from unittest import TestCase
from unittest.mock import patch

from jarvis.payment_calendar.duck import content
from jarvis.payment_calendar.open_index.open_amounts import TermInput, term_shares

D = Decimal
POSTING = date(2026, 12, 1)
DUE = date(2026, 12, 15)
LATER = date(2026, 12, 31)


class DuckContentCase(TestCase):
	def setUp(self) -> None:
		self.header = content.DuckHeader(
			side="Receivable",
			voucher="_JPC2_INVOICE",
			posting_date=POSTING,
			due_date=DUE,
			base_net_total=D("2.025"),
			base_grand_total=D("20.025"),
			base_rounded_total=D("21"),
			base_rounding_adjustment=D("0.975"),
			is_opening=True,
			is_return=False,
		)
		self.terms = [TermInput(9, LATER, D(2)), TermInput(1, DUE, D(1))]

	def test_shares_equal_term_shares(self) -> None:
		amounts = (D("2.025"), D("20.025"), D("21"))
		for p in (2, 3):
			with self.subTest(p=p):
				rows, _ = content.invoice_rows(self.header, self.terms, p)
				net, grand, total = (term_shares(amount, self.terms, p) for amount in amounts)
				self.assertEqual(
					{row.term_idx: (row.due_date, row.n, row.g, row.t) for row in rows},
					{
						1: (DUE, net[1], grand[1], total[1]),
						9: (LATER, net[9], grand[9], total[9]),
					},
				)
				self.assertEqual(len(rows), len(self.terms))

	def test_no_party_fields(self) -> None:
		rows, posting = content.invoice_rows(self.header, self.terms, 2)
		self.assertEqual(
			rows[0]._fields,
			(
				"side",
				"voucher",
				"posting_date",
				"due_date",
				"term_idx",
				"n",
				"g",
				"t",
				"is_opening",
				"is_return",
			),
		)
		self.assertEqual(
			posting._fields, ("side", "voucher", "posting_date", "n", "g", "t", "is_opening", "is_return")
		)
		for row in [*rows, posting]:
			self.assertEqual(
				(row.side, row.voucher, row.posting_date), ("Receivable", "_JPC2_INVOICE", POSTING)
			)
			self.assertIs(row.is_opening, True)
			self.assertIs(row.is_return, False)
			for amount in (row.n, row.g, row.t):
				self.assertIsInstance(amount, Decimal)

	def test_return_on_posting_date(self) -> None:
		header = replace(
			self.header,
			side="Payable",
			base_net_total=D("-2.025"),
			base_grand_total=D("-20.025"),
			base_rounded_total=D("-21"),
			base_rounding_adjustment=D("-0.975"),
			is_opening=False,
			is_return=True,
		)
		for terms in ([], self.terms):
			with self.subTest(scheduled=bool(terms)):
				rows, posting = content.invoice_rows(header, terms, 2)
				self.assertEqual(
					rows,
					[
						(
							"Payable",
							header.voucher,
							POSTING,
							POSTING,
							0,
							D("-2.025"),
							D("-20.025"),
							D("-21"),
							False,
							True,
						)
					],
				)
				self.assertEqual(
					posting,
					("Payable", header.voucher, POSTING, D("-2.025"), D("-20.025"), D("-21"), False, True),
				)

	def test_t_rule_rounding_adjustment(self) -> None:
		for adjustment, rounded, expected in (
			("0.975", "21", "21"),
			("0", "21", "20.025"),
			("0.975", "0", "20.025"),
		):
			with self.subTest(adjustment=adjustment, rounded=rounded):
				header = replace(
					self.header, base_rounding_adjustment=D(adjustment), base_rounded_total=D(rounded)
				)
				rows, posting = content.invoice_rows(header, [], 2)
				self.assertEqual(
					rows,
					[
						(
							"Receivable",
							header.voucher,
							POSTING,
							DUE,
							0,
							D("2.025"),
							D("20.025"),
							D(expected),
							True,
							False,
						)
					],
				)
				self.assertEqual(posting.t, D(expected))

	def test_sigma_zero_portion_then_last(self) -> None:
		terms = [
			TermInput(9, DUE, D(0), invoice_portion=D(1)),
			TermInput(1, LATER, D(0), invoice_portion=D(3)),
		]
		with_portions, _ = content.invoice_rows(self.header, terms, 2)
		self.assertEqual(
			{row.term_idx: (row.n, row.g, row.t) for row in with_portions},
			{1: (D("1.52"), D("15.02"), D("15.75")), 9: (D("0.505"), D("5.005"), D("5.25"))},
		)
		zero_portions = [replace(term, invoice_portion=D(0)) for term in terms]
		without_portions, _ = content.invoice_rows(self.header, zero_portions, 2)
		self.assertEqual(
			{row.term_idx: (row.n, row.g, row.t) for row in without_portions},
			{1: (D(0), D(0), D(0)), 9: (D("2.025"), D("20.025"), D("21"))},
		)

	def test_posting_row_raw_values(self) -> None:
		header = replace(
			self.header,
			base_net_total=D("123456789.123456789"),
			base_grand_total=D("123456790.987654321"),
			base_rounded_total=D("123456791"),
			base_rounding_adjustment=D("0.012345679"),
		)
		# Change the shares to detect any use of them in the posting row.
		with patch.object(content, "term_shares", return_value={1: D(1), 9: D(2)}):
			rows, posting = content.invoice_rows(header, self.terms, 2)
		self.assertEqual({row.term_idx: row.n for row in rows}, {1: D(1), 9: D(2)})
		self.assertEqual(
			(posting.n, posting.g, posting.t),
			(D("123456789.123456789"), D("123456790.987654321"), D("123456791")),
		)

	def test_p_zero_jpy(self) -> None:
		header = replace(
			self.header,
			base_net_total=D(101),
			base_grand_total=D(103),
			base_rounded_total=D(104),
			base_rounding_adjustment=D(1),
		)
		terms = [TermInput(1, DUE, D(1)), TermInput(9, None, D(1))]
		rows, _ = content.invoice_rows(header, terms, 0)
		self.assertEqual(
			{row.term_idx: (row.due_date, row.n, row.g, row.t) for row in rows},
			{1: (DUE, D(51), D(52), D(52)), 9: (None, D(50), D(51), D(52))},
		)
