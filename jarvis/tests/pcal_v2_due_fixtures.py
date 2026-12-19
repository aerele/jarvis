"""Due Date book fixtures built on the R1b voucher fixtures."""

from datetime import timedelta

import frappe

from jarvis.payment_calendar.open_index import change_sources
from jarvis.payment_calendar.open_index.constants import DOCTYPE_OPEN_ITEM, DOCTYPE_OUTLIER
from jarvis.tests.pcal_v2_book_fixtures import BookFixtures


class DueFixtures(BookFixtures):
	def with_due_dates(self, *dates, **fields):
		"""Submit an invoice and set its schedule to the specified due dates."""
		invoice = self.invoice(terms=len(dates), **fields)
		for term, day in zip(invoice.payment_schedule, dates, strict=True):
			frappe.db.set_value("Payment Schedule", term.name, "due_date", day, update_modified=False)
		return invoice.reload()

	def set_invoice_change(self, invoice, change):
		"""Set both possible PLE change columns to the same test time."""
		frappe.db.set_value(
			change_sources.PLE,
			{"company": self.company, "voucher_type": invoice.doctype, "voucher_no": invoice.name},
			{"creation": change, "modified": change},
			update_modified=False,
		)

	def outlier(self, invoice, due_date, build, *, idx=0, side="Receivable"):
		frappe.db.bulk_insert(
			DOCTYPE_OUTLIER,
			["name", "company", "build_version", "side", "invoice", "term_idx", "posting_date", "due_date"],
			[
				(
					self._next_name("Outlier"),
					self.company,
					build,
					side,
					invoice.name,
					idx,
					invoice.posting_date,
					due_date,
				)
			],
		)

	def open_item(self, voucher, due_date, build, *, kind="due", side="Receivable"):
		frappe.db.bulk_insert(
			DOCTYPE_OPEN_ITEM,
			[
				"name",
				"company",
				"build_version",
				"side",
				"kind",
				"voucher_type",
				"voucher_no",
				"posting_date",
				"due_date",
				"party_type",
				"party",
				"account_currency",
				"amount_company",
				"amount_account",
				"open_company",
				"open_account",
			],
			[
				(
					self._next_name("OpenItem"),
					self.company,
					build,
					side,
					kind,
					voucher.doctype,
					voucher.name,
					voucher.posting_date,
					due_date,
					"Customer",
					self.customer,
					"USD",
					"120.00",
					"15.00",
					"80.00",
					"10.00",
				)
			],
		)

	def seed_outliers(self, count, due_date, build):
		posting_date = due_date - timedelta(days=400)
		names = [self._next_name("OutlierInvoice") for _ in range(count)]
		frappe.db.bulk_insert(
			"Sales Invoice",
			[
				"name",
				"company",
				"docstatus",
				"posting_date",
				"due_date",
				"net_total",
				"grand_total",
				"base_net_total",
				"base_grand_total",
			],
			[(name, self.company, 1, posting_date, due_date, 1, 1, 1, 1) for name in names],
		)
		frappe.db.bulk_insert(
			DOCTYPE_OUTLIER,
			["name", "company", "build_version", "side", "invoice", "posting_date", "due_date", "term_idx"],
			[
				(
					self._next_name("Outlier"),
					self.company,
					build,
					"Receivable",
					name,
					posting_date,
					due_date,
					0,
				)
				for name in names
			],
		)

	def legacy_return_schedule(self, invoice, due_date):
		frappe.db.bulk_insert(
			"Payment Schedule",
			["name", "parent", "parenttype", "parentfield", "idx", "due_date", "base_payment_amount"],
			[
				(
					self._next_name("LegacySchedule"),
					invoice.name,
					invoice.doctype,
					"payment_schedule",
					1,
					due_date,
					20,
				)
			],
		)
