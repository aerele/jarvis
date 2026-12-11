"""Check that the Payment Calendar refreshes the current user's access."""

from unittest import TestCase

import frappe

from jarvis.payment_calendar import access
from jarvis.tests.payment_calendar_fixtures import CalendarFixtures, require_calendar_test_site


class AccessCase(TestCase):
	def setUp(self):
		require_calendar_test_site()
		frappe.set_user("Administrator")
		frappe.db.savepoint("calendar_access")
		self.fx = CalendarFixtures()

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback(save_point="calendar_access")

	def finance_user(self):
		user = self.fx.user()
		frappe.get_doc("User", user).add_roles("Jarvis User")
		frappe.clear_cache(user=user)
		frappe.set_user(user)
		return user


class TestPaymentCalendarAccess(AccessCase):
	def test_actual_administrator_actor_is_allowed_without_impersonation(self):
		self.assertEqual(access.refresh_actor_access(), "Administrator")

	def test_role_revocation_is_seen_without_trusting_the_roles_cache(self):
		user = self.finance_user()
		self.assertEqual(access.refresh_actor_access(), user)
		frappe.set_user("Administrator")
		frappe.db.delete("Has Role", {"parent": user, "parenttype": "User", "role": "Jarvis User"})
		frappe.set_user(user)
		frappe.cache.hset("roles", user, ["Jarvis User"])
		with self.assertRaises(frappe.PermissionError):
			access.refresh_actor_access()

	def test_user_deactivation_is_checked_even_if_the_session_exists(self):
		user = self.finance_user()
		frappe.db.set_value("User", user, "enabled", 0, update_modified=False)
		with self.assertRaises(frappe.PermissionError):
			access.refresh_actor_access()
