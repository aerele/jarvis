"""Check the declared permission fingerprint inputs and report link doctypes."""

from unittest import TestCase

from jarvis.payment_calendar import access
from jarvis.tests.payment_calendar_fixtures import require_calendar_test_site


class TestPaymentCalendarFingerprint(TestCase):
	def test_the_declared_inputs_are_unique(self):
		self.assertEqual(len(access.FINGERPRINT_INPUTS), len(set(access.FINGERPRINT_INPUTS)))

	def test_the_report_link_columns_still_name_the_hashed_doctypes(self):
		"""A new Link column in the report would need its doctype here: read them from the report source."""
		import re

		from erpnext.accounts.report.accounts_receivable import accounts_receivable

		require_calendar_test_site()
		with open(accounts_receivable.__file__) as source:
			text = source.read()
		linked = set(re.findall(r'options="([A-Z][A-Za-z ]+)"', text))
		self.assertLessEqual(linked, set(access._doctypes()))
