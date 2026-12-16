"""User and payroll fixtures shared by the v2 mask, context, restricted and export tests."""

from contextlib import contextmanager
from decimal import Decimal
from typing import NamedTuple

import frappe
from frappe.model.document import Document

from jarvis.payment_calendar.open_index import voucher_build
from jarvis.payment_calendar.open_index.constants import DOCTYPE_OPEN_ITEM
from jarvis.tests.pcal_v2_fixtures import V2Fixtures

PAYROLL = "Payroll Entry"
JOURNAL = "Journal Entry"
BUILD = 7_000_000_000_001


class PayrollTarget(NamedTuple):
	build: int
	target: Document
	accrual: Document
	payment: Document
	items: tuple


class MaskFixtures(V2Fixtures):
	def __init__(self, prefix):
		super().__init__(prefix)
		self._masked_doctypes = set()
		self._mask_users = set()

	def mask_user(self, *roles):
		"""Create a Desk user. By default give the user the Accounts User role."""
		roles = roles or ("Accounts User",)
		with self.as_mask_user("Administrator"):
			user = frappe.get_doc(
				doctype="User",
				email=self._next_name("mask").lower().lstrip("_") + "@example.com",
				first_name="Calendar mask fixture",
				user_type="System User",
				send_welcome_email=0,
				roles=[{"role": role} for role in (*roles, "Jarvis User")],
			).insert(ignore_permissions=True)
		self._mask_users.add(user.name)
		return user.name

	def select_only_user(self):
		"""Create a user who can select Sales Invoices and read the other calendar doctypes."""
		with self.as_mask_user("Administrator"):
			role = self._next_name("SelectOnly")
			frappe.get_doc(doctype="Role", role_name=role).insert(ignore_permissions=True)
			for doctype in (
				"Sales Invoice",
				"Purchase Invoice",
				"Journal Entry",
				"Payment Entry",
				"Company",
				"Customer",
				"Supplier",
			):
				self._masked_doctypes.add(doctype)
				frappe.get_doc(
					doctype="Custom DocPerm",
					parent=doctype,
					role=role,
					read=int(doctype != "Sales Invoice"),
					select=1,
				).insert(ignore_permissions=True)
				frappe.clear_cache(doctype=doctype)
			return self.mask_user(role)

	def hide_field(self, doctype, fieldname, *, native=False):
		"""Move a field to a permlevel the fixture user lacks, or set a v16 native mask."""
		with self.as_mask_user("Administrator"):
			self._masked_doctypes.add(doctype)
			frappe.get_doc(
				doctype="Property Setter",
				doctype_or_field="DocField",
				doc_type=doctype,
				field_name=fieldname,
				property="mask" if native else "permlevel",
				property_type="Check" if native else "Int",
				value="1" if native else "2",
			).insert(ignore_permissions=True)
			frappe.clear_cache(doctype=doctype)

	@staticmethod
	@contextmanager
	def as_mask_user(user):
		original_user = frappe.session.user
		frappe.set_user(user)
		try:
			yield
		finally:
			frappe.set_user(original_user)

	def clear_mask_caches(self):
		"""Clear the metadata and role caches after the caller rolls back."""
		for doctype in self._masked_doctypes:
			frappe.clear_cache(doctype=doctype)
		for user in self._mask_users:
			frappe.clear_cache(user=user)

	def payroll_target(self, build=BUILD):
		"""Build the open rows for a payroll accrual of 1,000 and a bank payment of 400."""
		assert "hrms" in frappe.get_installed_apps(), "The payroll fixture requires HRMS."
		target = self._insert_payroll_doc(
			PAYROLL,
			"Payroll",
			start_date=self.today,
			end_date=self.today,
			payroll_payable_account=self.payable,
		)
		accrual = self._insert_payroll_doc(JOURNAL, "Accrual", voucher_type=JOURNAL, is_opening="No")
		payment = self._insert_payroll_doc(JOURNAL, "Bank", voucher_type="Bank Entry", is_opening="No")
		self._payroll_ledger_row(accrual, target, Decimal("1000"))
		self._payroll_ledger_row(payment, target, Decimal("-400"))

		keys = [(doc.doctype, doc.name) for doc in (target, accrual, payment)]
		result = voucher_build.build(self.company, build, keys, window={})
		for item in result.items:
			frappe.get_doc(doctype=DOCTYPE_OPEN_ITEM, **item).db_insert()
		return PayrollTarget(build, target, accrual, payment, result.items)

	def _insert_payroll_doc(self, doctype, label, **fields):
		doc = frappe.get_doc(
			doctype=doctype,
			name=self._next_name(label),
			docstatus=1,
			company=self.company,
			posting_date=self.today,
			**fields,
		)
		doc.db_insert()
		return doc

	def _payroll_ledger_row(self, journal, target, amount):
		frappe.get_doc(
			doctype="Payment Ledger Entry",
			name=self._next_name("PayrollLedger"),
			company=self.company,
			posting_date=self.today,
			account_type="Payable",
			account=self.payable,
			account_currency="INR",
			party_type="Supplier",
			party=self.supplier,
			voucher_type=journal.doctype,
			voucher_no=journal.name,
			against_voucher_type=target.doctype,
			against_voucher_no=target.name,
			amount=amount,
			amount_in_account_currency=amount,
			delinked=0,
		).db_insert()
