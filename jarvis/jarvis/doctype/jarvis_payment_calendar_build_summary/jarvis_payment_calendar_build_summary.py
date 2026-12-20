"""Payment Calendar open-item index: Build Summary.

One row for each index build that flipped: the hold of the company (a miss of the open selector) and the rebuild measurement.
A row is inserted once and never edited, with two exceptions: a Company delete or a Transaction Deletion clears its
`sample` column, and the retention drop deletes rows older than `SUMMARY_KEEP_DAYS`. Written only by
``jarvis.payment_calendar.open_index`` with SQL, never by a desk save. It belongs to no build, so no cleanup of a
stale build deletes it. Read access is denied to every user but Administrator by
``jarvis.permissions.deny_cache_table_*`` (registered in hooks.py).
"""

import frappe
from frappe.model.document import Document

from jarvis.permissions import NotRenamable


class JarvisPaymentCalendarBuildSummary(NotRenamable, Document):
	pass


def on_doctype_update():
	"""The index leads with company, then the selector version.

	The hold read (`open_selector.hold_reason`), the health counts and the `sample` blank-out of a purge filter on `company`; without this
	index the blank-out locks the whole table under REPEATABLE READ. add_index no-ops when the index exists, so
	repeated migrates are harmless.
	"""
	frappe.db.add_index(
		"Jarvis Payment Calendar Build Summary",
		["company", "selector_version"],
		index_name="company_version",
	)
