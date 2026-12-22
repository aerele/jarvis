"""Party scopes omitted by the standard report must never imply company coverage."""

from unittest import TestCase
from unittest.mock import patch

import frappe

from jarvis.payment_calendar import batch_permission
from jarvis.payment_calendar.permissions import visible_names
from jarvis.tests.batch_permission_fixtures import HOOK_PATH, HOOK_STATE, hooks
from jarvis.tests.payment_calendar_fixtures import CalendarFixtures, require_calendar_test_site

_selected_supplier = None


class TestMissingPartyNames(TestCase):
	"""A missing party name (`None` or `""`) names no document, so it is never visible and never reaches the sort."""

	def setUp(self):
		require_calendar_test_site()
		frappe.set_user("Administrator")
		frappe.db.savepoint("calendar_missing_names")
		self.fx = CalendarFixtures()

	def tearDown(self):
		HOOK_STATE.clear()
		frappe.set_user("Administrator")
		frappe.db.rollback(save_point="calendar_missing_names")

	def test_a_missing_name_is_dropped_before_the_sort(self):
		supplier = self.fx.supplier
		self.assertEqual(visible_names("Supplier", [None, "", supplier]), {supplier})
		self.assertEqual(visible_names("Supplier", [supplier, None]), {supplier})

	def test_input_with_only_missing_names_is_empty(self):
		self.assertEqual(visible_names("Supplier", [None, ""]), set())
		self.assertEqual(visible_names("Supplier", [None]), set())

	def test_a_missing_name_is_dropped_when_a_has_permission_hook_decides(self):
		user = self.fx.user()
		frappe.set_user(user)
		other = self.fx.insert(
			"Supplier", "OtherSupplier", supplier_name="Other fixture", supplier_type="Company", disabled=0
		)
		HOOK_STATE["deny"] = {other}
		for switch in (0, 1):
			with self.subTest(batch_switch=switch):
				with (
					hooks({"Supplier": [HOOK_PATH + "deny_listed"]}),
					patch.dict(frappe.local.conf, {batch_permission.SWITCH: switch}),
				):
					self.assertEqual(
						visible_names("Supplier", [None, "", self.fx.supplier, other]), {self.fx.supplier}
					)
					self.assertEqual(visible_names("Supplier", [None, ""]), set())
