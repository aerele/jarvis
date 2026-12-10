"""Payment Calendar open-item index: Open Day.

Open amount of one (side, date basis, day, kind) in one index build.
Written only by ``jarvis.payment_calendar.open_index`` with SQL, never by a desk save: ``bulk_insert`` and
``on_duplicate_key_update``, deleted by primary-key list. Read access is denied to every user but
Administrator by ``jarvis.permissions.deny_cache_table_*`` (registered in hooks.py).
"""

import frappe
from frappe.model.document import Document

from jarvis.permissions import NotRenamable


class JarvisPaymentCalendarOpenDay(NotRenamable, Document):
	pass


def on_doctype_update():
	"""One row per key: the writer relies on this unique index for its upsert.

	add_index and add_unique no-op when the index exists, so repeated migrates are harmless.
	"""
	frappe.db.add_unique(
		"Jarvis Payment Calendar Open Day",
		["company", "build_version", "side", "date_basis", "day", "kind"],
		constraint_name="company_build_side_basis_day_kind",
	)
