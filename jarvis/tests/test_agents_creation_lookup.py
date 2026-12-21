"""B3: the creation lookups read only what the person may read, and write one private profile."""

from __future__ import annotations

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis.agents.creation import lookup
from jarvis.tests.test_part3_security import _ensure_user

ME = "cv-lookup-me@example.com"
BOSS = "cv-lookup-boss@example.com"
PROFILE = "Jarvis Work Profile"


class TestCreationLookup(FrappeTestCase):
	def setUp(self):
		super().setUp()
		_ensure_user(ME, ["Jarvis User", "Employee"])
		_ensure_user(BOSS, ["Jarvis User", "Employee"])
		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user("Administrator")

	def note(self, owner: str, title: str):
		"""A public Note owned by ``owner`` (public Notes are readable by everyone)."""
		doc = frappe.get_doc({"doctype": "Note", "title": title, "public": 1, "content": "x"})
		doc.insert(ignore_permissions=True)
		frappe.db.set_value("Note", doc.name, {"owner": owner, "modified_by": owner}, update_modified=False)
		return doc.name

	def test_activity_counts_only_her_records_and_skips_unreadable_doctypes(self):
		mine = self.note(ME, "cv mine 1")
		self.note(ME, "cv mine 2")
		self.note(BOSS, "cv boss 1")
		frappe.set_user(ME)
		result = lookup.activity(ME, ["Note", "Sales Invoice"])
		self.assertIn("Sales Invoice", result["skipped"])
		self.assertNotIn("Sales Invoice", result["doctypes"])
		note = result["doctypes"]["Note"]
		# She can read the boss's public note, so only the owner filter keeps it out of her count.
		self.assertEqual(note["made"], 2)
		self.assertIn(mine, note["recent"])
		self.assertEqual(sum(note["weekday"]), 2)

	def employee(self, user: str, name: str, branch: str, reports_to: str | None = None):
		company = frappe.db.get_value("Company", {}, "name")
		if not company:
			self.skipTest("no Company on this site")
		gender = frappe.db.get_value("Gender", {}, "name")
		if not gender:  # a fresh site has none and an Employee needs one
			gender = (
				frappe.get_doc({"doctype": "Gender", "gender": "Cv Test"})
				.insert(ignore_permissions=True)
				.name
			)
		doc = frappe.get_doc(
			{
				"doctype": "Employee",
				"first_name": name,
				"gender": gender,
				"date_of_birth": "1990-01-01",
				"date_of_joining": "2020-01-01",
				"company": company,
				"user_id": user,
				"branch": branch,
				"reports_to": reports_to,
			}
		)
		doc.insert(ignore_permissions=True)
		return doc.name

	def test_projects_role_brings_tasks_and_timesheets(self):
		# A developer's work is Tasks and Timesheets: without this role row the creation flow
		# found no work part for them and blocked at "Tick at least one part of your work".
		dev = _ensure_user("cv-lookup-dev@example.com", ["Jarvis User", "Projects User"])
		found = lookup.candidate_doctypes(dev, [])
		self.assertIn("Task", found)
		self.assertIn("Timesheet", found)

	def test_org_never_names_a_manager_she_cannot_read(self):
		for branch in ("cv-branch-a", "cv-branch-b"):
			if not frappe.db.exists("Branch", branch):
				frappe.get_doc({"doctype": "Branch", "branch": branch}).insert(ignore_permissions=True)
		boss = self.employee(BOSS, "CvBossSecret", "cv-branch-b")
		self.employee(ME, "CvMe", "cv-branch-a", reports_to=boss)
		# She may read Employees of her own branch only, so the boss row is hidden from her.
		frappe.get_doc(
			{"doctype": "User Permission", "user": ME, "allow": "Branch", "for_value": "cv-branch-a"}
		).insert(ignore_permissions=True)
		frappe.clear_cache(user=ME)
		frappe.set_user(ME)
		result = lookup.org(ME, [])
		self.assertEqual(result["employee"].employee_name, "CvMe")
		self.assertEqual(result["managers"], [{"role_words": "your manager"}])
		self.assertNotIn("CvBossSecret", frappe.as_json(result))

	def test_build_profile_refuses_another_session_and_upserts_one_row(self):
		frappe.set_user(BOSS)
		with self.assertRaises(frappe.PermissionError):
			lookup.build_profile(ME, [])
		frappe.set_user(ME)
		first = lookup.build_profile(ME, ["Note"])
		second = lookup.build_profile(ME, ["Note"])
		self.assertEqual(first, second)
		self.assertEqual(frappe.db.count(PROFILE, {"user": ME}), 1)
		self.assertTrue(frappe.db.get_value(PROFILE, first, "looked_up_at"))
