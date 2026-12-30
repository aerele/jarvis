"""A guarded commit the WhatsApp code shares."""

from contextlib import contextmanager

import frappe


@contextmanager
def committed():
	"""Commit what the block wrote, or roll all of it back if the block fails.

	Used only where a row must outlive a throw that comes later in the same request (the
	throw rolls the request back), or must be saved before another system is told about it.
	"""
	try:
		yield
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- see the docstring
	except Exception:
		frappe.db.rollback()
		raise
