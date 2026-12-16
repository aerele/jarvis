"""Payment Calendar open-item index: Open Item.

One open item of a voucher in one index build.
Written only by ``jarvis.payment_calendar.open_index`` with SQL, never by a desk save: ``bulk_insert`` and
``on_duplicate_key_update``, deleted by primary-key list. Read access is denied to every user but
Administrator by ``jarvis.permissions.deny_cache_table_*`` (registered in hooks.py).
"""

import frappe
from frappe.model.document import Document

from jarvis.permissions import NotRenamable


class JarvisPaymentCalendarOpenItem(NotRenamable, Document):
	pass


def on_doctype_update():
	"""Every index leads with company and build_version, so a purge or a per-build scan never reads other rows.

	add_index and add_unique no-op when the index exists, so repeated migrates are harmless.
	"""
	table = "Jarvis Payment Calendar Open Item"
	frappe.db.add_index(
		table,
		["company", "build_version", "side", "kind", "open_company"],
		index_name="company_build_side_kind_open",
	)
	frappe.db.add_index(
		table, ["company", "build_version", "side", "due_date"], index_name="company_build_side_due"
	)
	frappe.db.add_index(
		table, ["company", "build_version", "side", "posting_date"], index_name="company_build_side_posting"
	)
	frappe.db.add_index(
		table, ["company", "build_version", "voucher_type", "voucher_no"], index_name="company_build_voucher"
	)
	frappe.db.add_index(
		table, ["company", "build_version", "party_type", "party"], index_name="company_build_party"
	)
