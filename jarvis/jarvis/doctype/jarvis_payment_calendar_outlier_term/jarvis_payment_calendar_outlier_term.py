"""Payment Calendar open-item index: Outlier Term.

A payment term outside the lag window of one index build.
Written only by ``jarvis.payment_calendar.open_index`` with SQL, never by a desk save: ``bulk_insert`` and
``on_duplicate_key_update``, deleted by primary-key list. Read access is denied to every user but
Administrator by ``jarvis.permissions.deny_cache_table_*`` (registered in hooks.py).
"""

import frappe
from frappe.model.document import Document

from jarvis.permissions import NotRenamable


class JarvisPaymentCalendarOutlierTerm(NotRenamable, Document):
	pass


def on_doctype_update():
	"""Both indexes lead with company and build_version.

	add_index and add_unique no-op when the index exists, so repeated migrates are harmless.
	"""
	table = "Jarvis Payment Calendar Outlier Term"
	frappe.db.add_index(
		table, ["company", "build_version", "side", "due_date"], index_name="company_build_side_due"
	)
	frappe.db.add_index(table, ["company", "build_version", "invoice"], index_name="company_build_invoice")
