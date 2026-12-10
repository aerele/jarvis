"""Temporary overrides for attributes on Frappe's context-local state."""

from contextlib import contextmanager

import frappe


@contextmanager
def patch_local(name, value):
	"""Yield the replacement and restore the previous local binding on exit."""
	local = frappe.local
	had_value = hasattr(local, name)
	old_value = getattr(local, name) if had_value else None
	try:
		setattr(local, name, value)
		yield value
	finally:
		if had_value:
			setattr(local, name, old_value)
		elif hasattr(local, name):
			delattr(local, name)
