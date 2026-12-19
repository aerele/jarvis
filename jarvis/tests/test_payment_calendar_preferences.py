import json
from unittest import TestCase

import frappe

from jarvis.chat.usage import get_or_create_user_settings
from jarvis.payment_calendar import lifecycle, preferences
from jarvis.payment_calendar.v2 import prefs
from jarvis.tests.payment_calendar_fixtures import CalendarFixtures, require_calendar_test_site


class TestPaymentCalendarPreferences(TestCase):
	def setUp(self):
		require_calendar_test_site()
		frappe.set_user("Administrator")
		frappe.db.savepoint("calendar_preferences")
		self.fx = CalendarFixtures()
		self.user = self.fx.user()
		frappe.get_doc("User", self.user).add_roles("Jarvis User")
		frappe.set_user(self.user)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback(save_point="calendar_preferences")

	def save_legacy_selection(self, accounts):
		doc = get_or_create_user_settings(self.user)
		doc.set(preferences.FIELD, json.dumps({"company": self.fx.company, "accounts": accounts}))
		doc.save()
		return doc

	def test_roundtrip_contains_only_account_ids_and_company(self):
		doc = self.save_legacy_selection([self.fx.bank, self.fx.bank])
		result = {"company": self.fx.company, "accounts": [self.fx.bank]}
		self.assertEqual(doc.owner, self.user)
		self.assertEqual(json.loads(doc.payment_calendar_preferences), result)

	def test_v2_save_other_company_drops_v1_accounts(self):
		frappe.set_user("Administrator")
		other = CalendarFixtures()
		frappe.set_user(self.user)
		self.save_legacy_selection([self.fx.bank])
		prefs.save(other.company, "posting", "net", "party")
		stored = frappe.db.get_value(preferences.DOCTYPE, {"user": self.user}, preferences.FIELD)
		self.assertEqual(json.loads(stored)["accounts"], [])

	def test_direct_document_saves_cannot_smuggle_amounts_or_other_accounts(self):
		self.save_legacy_selection([self.fx.bank])
		doc = frappe.get_doc("Jarvis User Settings", {"user": self.user})
		other = CalendarFixtures()
		for data in (
			{"company": self.fx.company, "accounts": [self.fx.bank], "balance": "9999"},
			{"company": self.fx.company, "accounts": [other.bank]},
		):
			with self.subTest(data=data), self.assertRaises(frappe.ValidationError):
				doc.payment_calendar_preferences = json.dumps(data)
				doc.save()

	def test_user_disable_clears_only_calendar_preferences(self):
		self.save_legacy_selection([self.fx.bank])
		frappe.db.set_value("Jarvis User Settings", {"user": self.user}, "sidebar_order", "keep")
		frappe.set_user("Administrator")
		doc = frappe.get_doc("User", self.user)
		doc.enabled = 0
		lifecycle.on_user_update(doc)
		self.assertFalse(
			frappe.db.get_value("Jarvis User Settings", {"user": self.user}, "payment_calendar_preferences")
		)
		self.assertEqual(
			frappe.db.get_value("Jarvis User Settings", {"user": self.user}, "sidebar_order"), "keep"
		)

	def test_workspace_reset_clears_calendar_preferences(self):
		self.save_legacy_selection([])
		frappe.set_user("Administrator")
		lifecycle.reset_workspace()
		self.assertFalse(
			frappe.db.get_value("Jarvis User Settings", {"user": self.user}, "payment_calendar_preferences")
		)

	def test_another_users_settings_owner_check_is_unchanged(self):
		self.save_legacy_selection([])
		doc = frappe.get_doc("Jarvis User Settings", {"user": self.user})
		frappe.set_user("Administrator")
		other = self.fx.user()
		frappe.get_doc("User", other).add_roles("Jarvis User")
		frappe.set_user(other)
		doc.notify_enabled = not doc.notify_enabled
		with self.assertRaises(frappe.PermissionError):
			doc.save()
