"""Payment Calendar open-item index: Index State.

Durable state of the open-item index of one company. The name is the company.
Written only by ``jarvis.payment_calendar.open_index`` with SQL, never by a desk save: ``bulk_insert`` and
``on_duplicate_key_update``, deleted by primary-key list. Read access is denied to every user but
Administrator by ``jarvis.permissions.deny_cache_table_*`` (registered in hooks.py).
"""

from frappe.model.document import Document

from jarvis.permissions import NotRenamable


class JarvisPaymentCalendarIndexState(NotRenamable, Document):
	pass
