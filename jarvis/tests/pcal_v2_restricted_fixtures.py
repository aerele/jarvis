"""Actors and open rows for restricted Payment Calendar reads."""

from decimal import Decimal

import frappe

from jarvis.payment_calendar.open_index import purge, voucher_build
from jarvis.payment_calendar.open_index.constants import DOCTYPE_OPEN_ITEM, DOCTYPE_STATE
from jarvis.tests.pcal_v2_mask_fixtures import MaskFixtures
from jarvis.tests.pcal_v2_open_fixtures import BUILD, CLOCK, OpenFixtures


class RestrictedFixtures(MaskFixtures, OpenFixtures):
	def restricted_build(self):
		self.open_build()
		frappe.db.set_value(DOCTYPE_STATE, self.company, {"last_reconcile_at": CLOCK, "last_delta_at": CLOCK})

	def clean_restricted(self):
		frappe.db.rollback()
		for doctype in (DOCTYPE_OPEN_ITEM, DOCTYPE_STATE):
			frappe.db.delete(doctype, {"company": self.company})
		self.cleanup()
		frappe.db.commit()
		purge.purge_redis(self.company)

	def permit(self, user, doctype, name, applicable_for=None):
		return frappe.get_doc(
			doctype="User Permission",
			user=user,
			allow=doctype,
			for_value=name,
			apply_to_all_doctypes=not applicable_for,
			applicable_for=applicable_for,
		).insert(ignore_permissions=True)

	def indexed_invoice(self, amount, *, customer=None):
		invoice = self.invoice(terms=0, amount=Decimal(amount), customer=customer or self.customer)
		result = voucher_build.build(self.company, BUILD, [(invoice.doctype, invoice.name)], window={})
		for row in result.items:
			frappe.get_doc(doctype=DOCTYPE_OPEN_ITEM, **row).db_insert()
		return invoice
