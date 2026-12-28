"""These tests delete every WhatsApp sender and stored message of the site they run on."""

import unittest

import frappe

USER_DT = "Jarvis WhatsApp User"


def skip_on_a_real_site() -> None:
	"""Call first in ``setUp``. A sender linked to a person who is not a test user is real."""
	if frappe.db.exists(USER_DT, {"user": ("not like", "%@example.com")}):
		raise unittest.SkipTest("This site has real WhatsApp senders. Run these tests on a test site.")
