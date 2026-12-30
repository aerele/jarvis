"""List seeds on top of the ledger and open-index fixtures."""

from contextlib import contextmanager
from unittest.mock import patch

import frappe

from jarvis.payment_calendar.open_index.constants import DOCTYPE_OPEN_DAY, DOCTYPE_OPEN_ITEM, DOCTYPE_STATE
from jarvis.payment_calendar.open_index.keys import company_prefix
from jarvis.payment_calendar.v2 import masks
from jarvis.tests.pcal_v2_fixtures import _COMPANY_ROWS, _delete_rows
from jarvis.tests.pcal_v2_open_fixtures import BUILD, TODAY, OpenFixtures
from jarvis.tests.test_pcal_v2_writer import _item


class ListFixtures(OpenFixtures):
	def foreign_invoice(self, currency, rate):
		account = self._account(f"{currency} Debtors", "Asset", "Receivable", currency=currency)
		customer = self._make_party("Customer", currency, account=account, currency=currency)
		return self.invoice(
			terms=0, currency=currency, conversion_rate=rate, debit_to=account, customer=customer
		)

	def seed_due(self, label, *, voucher_type="Journal Entry", voucher_no=None, build=BUILD, **fields):
		row = _item(
			self.company,
			build,
			voucher_type,
			voucher_no if voucher_no is not None else f"{self.prefix}-{label}",
			**{"posting_date": TODAY, "due_date": TODAY, "kind": "due", "party": self.customer, **fields},
		)
		self.apply_items(row)
		return row

	def clean_case(self):
		frappe.db.rollback()
		for doctype in (DOCTYPE_OPEN_DAY, DOCTYPE_OPEN_ITEM):
			frappe.db.delete(doctype, {"company": self.company})
		for doctype in _COMPANY_ROWS[: _COMPANY_ROWS.index("Employee")]:
			if frappe.db.exists("DocType", doctype):
				_delete_rows(doctype, {"company": self.company})
		frappe.db.commit()

	def clean_lists(self):
		frappe.db.rollback()
		for key in frappe.cache.scan_iter(match=f"{company_prefix(self.company)}:*"):
			frappe.cache.delete(key)
		for doctype in (DOCTYPE_OPEN_DAY, DOCTYPE_OPEN_ITEM, DOCTYPE_STATE):
			frappe.db.delete(doctype, {"company": self.company})
		self.cleanup()
		frappe.db.commit()

	@contextmanager
	def hidden(self, side, hidden):
		def read_map(_gate, current, _types, *, indexed_masks=()):
			return hidden if current == side else {}

		with patch.object(masks, "hidden_map", side_effect=read_map):
			yield
