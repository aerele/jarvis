"""ERPNext voucher fixtures for Payment Calendar v2 books."""

from datetime import date
from decimal import Decimal
from unittest.mock import patch

import frappe

from jarvis.tests.pcal_v2_fixtures import V2Fixtures


class BookFixtures(V2Fixtures):
	def inclusive_tax_invoice(self, *, side: str, posting_date: date):
		"""Submit a multi-term invoice with inclusive tax and whole-unit rounding."""
		tax_account = self._account("Fixture Tax", "Liability", "Tax")
		tax = {
			"charge_type": "On Net Total",
			"account_head": tax_account,
			"cost_center": self.cost_center,
			"description": "Inclusive tax",
			"rate": 10,
			"included_in_print_rate": 1,
		}
		if side == "Payable":
			tax.update(category="Total", add_deduct_tax="Add")

		with patch(
			"erpnext.controllers.taxes_and_totals.round_based_on_smallest_currency_fraction",
			side_effect=lambda value, _currency, _precision: round(value),
		):
			return self.invoice(
				side=side,
				amount=Decimal("110.25"),
				posting_date=posting_date,
				disable_rounded_total=0,
				taxes=[tax],
			)

	def seed_peer_postings(self, count: int, posting_date: date) -> list[str]:
		"""Seed the other company's posting-index range without submitting vouchers."""
		if not frappe.db.exists("Company", self._peer):
			self._make_company(self._peer)
		names = [self._next_name("PeerSalesInvoice") for _ in range(count)]
		frappe.db.bulk_insert(
			"Sales Invoice",
			[
				"name",
				"company",
				"posting_date",
				"docstatus",
				"is_opening",
				"net_total",
				"grand_total",
				"base_net_total",
				"base_grand_total",
			],
			[(name, self._peer, posting_date, 1, "No", 1, 1, 1, 1) for name in names],
		)
		return names
