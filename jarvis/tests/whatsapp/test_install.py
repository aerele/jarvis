"""The Contact opt-in field is added for any user the WhatsApp API lets in."""

import frappe
from frappe.tests import IntegrationTestCase

from jarvis.whatsapp import install

USER = "wa-jarvis-admin@example.com"


class TestOptInField(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		# Add the column once, as Administrator. Changing the table commits, so the test
		# itself only removes and re-adds the Custom Field row, which rolls back.
		install.ensure_opt_in_field()

	@classmethod
	def tearDownClass(cls):
		# Adding the field can change the Contact table, which commits, so the test user
		# may outlive the rollback. Remove it for good.
		frappe.set_user("Administrator")
		frappe.delete_doc("User", USER, force=True, ignore_permissions=True, ignore_missing=True)
		frappe.db.commit()  # nosemgrep: frappe-manual-commit
		super().tearDownClass()

	def setUp(self):
		if not frappe.db.exists("User", USER):
			frappe.get_doc(
				{"doctype": "User", "email": USER, "first_name": "WA Admin", "send_welcome_email": 0}
			).insert(ignore_permissions=True)
		user = frappe.get_doc("User", USER)
		user.set("roles", [])
		user.add_roles("Jarvis Admin")

	def tearDown(self):
		frappe.set_user("Administrator")

	def test_jarvis_admin_without_system_manager_adds_the_field(self):
		frappe.db.delete("Custom Field", {"dt": "Contact", "fieldname": install.FIELD})
		frappe.set_user(USER)
		self.assertNotIn("System Manager", frappe.get_roles())
		self.assertFalse(frappe.has_permission("Custom Field", "create"))

		install.ensure_opt_in_field()

		self.assertTrue(frappe.db.exists("Custom Field", {"dt": "Contact", "fieldname": install.FIELD}))

	def test_it_does_nothing_when_the_field_exists(self):
		before = frappe.db.count("Custom Field", {"dt": "Contact", "fieldname": install.FIELD})
		install.ensure_opt_in_field()
		self.assertEqual(
			frappe.db.count("Custom Field", {"dt": "Contact", "fieldname": install.FIELD}), before
		)
