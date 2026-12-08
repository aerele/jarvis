"""Site key fixture for Payment Calendar tests."""

import frappe

TEST_KEY = "t" * 44


def use_test_key(case):
	"""Set a fixed key in memory. Call first in setUp so key-dependent cleanups run before restore.

	Set frappe.conf directly so the key stays in place if a test calls patch.stopall().
	"""
	previous = frappe.conf.get("encryption_key")
	frappe.conf["encryption_key"] = TEST_KEY

	def restore():
		if previous is None:
			frappe.conf.pop("encryption_key", None)
		else:
			frappe.conf["encryption_key"] = previous

	case.addCleanup(restore)
