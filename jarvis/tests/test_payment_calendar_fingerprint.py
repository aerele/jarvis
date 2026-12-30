"""Check the declared permission fingerprint inputs and report link doctypes."""

from unittest import TestCase

from jarvis.payment_calendar import access
from jarvis.tests.payment_calendar_fixtures import require_calendar_test_site

# The doctypes the Accounts Payable / Receivable columns link to (Link `options`), plus the two the plan names.
REPORT_LINK_DOCTYPES = (
	"Contact",
	"Currency",
	"Customer Group",
	"DocType",
	"Payment Term",
	"Project",
	"Sales Person",
	"Supplier Group",
	"Territory",
)


class TestPaymentCalendarFingerprint(TestCase):
	def test_the_declared_inputs_are_unique(self):
		self.assertEqual(len(access.FINGERPRINT_INPUTS), len(set(access.FINGERPRINT_INPUTS)))

	def test_the_new_inputs_are_declared(self):
		for name in ("server_scripts", "server_script_enabled", "domains"):
			self.assertIn(name, access.FINGERPRINT_INPUTS)

	def test_the_doctypes_the_report_columns_link_to_are_hashed(self):
		self.assertLessEqual(set(REPORT_LINK_DOCTYPES), set(access._doctypes()))

	def test_the_report_link_columns_still_name_the_hashed_doctypes(self):
		"""A new Link column in the report would need its doctype here: read them from the report source."""
		import re

		from erpnext.accounts.report.accounts_receivable import accounts_receivable

		require_calendar_test_site()
		with open(accounts_receivable.__file__) as source:
			text = source.read()
		linked = set(re.findall(r'options="([A-Z][A-Za-z ]+)"', text))
		self.assertLessEqual(linked, set(access._doctypes()))
