"""Payment Calendar open-item index: Open Candidate.

A voucher that the open selector found for one index build (company, build_version).
Written only by ``jarvis.payment_calendar.open_index`` with SQL, never by a desk save: a chunked
``INSERT ... ON DUPLICATE KEY UPDATE`` through ``frappe.qb``, deleted by primary-key list. Read access is denied to every user but
Administrator by ``jarvis.permissions.deny_cache_table_*`` (registered in hooks.py).
"""

import frappe
from frappe.model.document import Document

from jarvis.permissions import NotRenamable


class JarvisPaymentCalendarOpenCandidate(NotRenamable, Document):
	pass


def on_doctype_update():
	"""The index leads with company and build_version, then the reason and the voucher key.

	add_index no-ops when the index exists, so repeated migrates are harmless.
	"""
	frappe.db.add_index(
		"Jarvis Payment Calendar Open Candidate",
		["company", "build_version", "reason", "voucher_type", "voucher_no"],
		index_name="company_build_reason",
	)
