"""Payment Calendar open-item index: Book Month.

Generation of one (company, month) book.
Written only by ``jarvis.payment_calendar.open_index`` with SQL, never by a desk save: ``bulk_insert`` and
``on_duplicate_key_update``, deleted by primary-key list. Read access is denied to every user but
Administrator by ``jarvis.permissions.deny_cache_table_*`` (registered in hooks.py).
"""

import frappe
from frappe.model.document import Document

from jarvis.permissions import NotRenamable


class JarvisPaymentCalendarBookMonth(NotRenamable, Document):
	pass


def on_doctype_update():
	"""One row per (company, month).

	add_index and add_unique no-op when the index exists, so repeated migrates are harmless.
	"""
	frappe.db.add_unique(
		"Jarvis Payment Calendar Book Month", ["company", "month"], constraint_name="company_month"
	)
