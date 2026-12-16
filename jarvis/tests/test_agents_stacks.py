"""Site stacks (STK-1): the DocTypes, who may see and edit them, publish and frozen versions.

Not run on this branch's worktree (the bench runs the test stack's checkout): run on a
throwaway test site, never on jarvis.localhost, agents.localhost or an admin site."""

from __future__ import annotations

import json
from unittest.mock import patch

import frappe

from jarvis.agents.stacks import api, sharing, store
from jarvis.tests._user_agent_helpers import OTHER, OWNER, UserAgentCase, _as

STACK = sharing.STACK
VERSION = sharing.VERSION
BOOK = {
	"key": "open_todos",
	"title": "Open to-dos",
	"steps": [
		{
			"step": "erp.list",
			"out": "todos",
			"params": {"doctype": "ToDo", "fields": ["name", "status"], "limit": 10},
		},
		{"step": "notify.owner", "params": {"input_from": "todos", "template": "{count} open."}},
	],
}
VALUES = {
	"stack_name": "Collections tone",
	"description": "Polite wording for payment reminders. Use when a reminder is drafted.",
	"principles": "Never threaten. Never promise a discount.",
	"tools": [],
	"needs": {"modules": ["Desk"]},
	"skills": [
		{
			"name": "polite-reminder",
			"description": "How to word a payment reminder. Use when drafting one.",
			"body": "Thank the customer, name the amount, ask for a date.",
		}
	],
	"playbooks": [BOOK],
}


class StackCase(UserAgentCase):
	def setUp(self):
		super().setUp()
		for doctype in (
			VERSION,
			STACK,
			"Jarvis Agent Stack Skill",
			"Jarvis Agent Stack Playbook",
			sharing.ACCESS,
		):
			frappe.db.delete(doctype)
		# Real customer and people names on the test site are not this test's concern (L6).
		self._start(patch("jarvis.agents.stacks.env.site_names", return_value=[]))
		# A site that has the Aerele stacks folder set lists them too; these tests count site stacks.
		self._start(patch("jarvis.agents.content_bundle.stacks_dir", return_value=None))

	def make(self, owner: str = OWNER, **values):
		with _as(owner):
			return store.save(owner, {**VALUES, **values})

	def publish(self, name: str, owner: str = OWNER, level: str = "minor"):
		with _as(owner):
			return store.publish(owner, name, level)

	def share(self, name: str, rows: list, owner: str = OWNER):
		with _as(owner):
			return store.set_access(owner, name, sharing.SHARED, rows)


class TestStackRow(StackCase):
	def test_a_new_stack_is_a_checked_draft_with_a_site_id(self):
		doc = self.make()
		self.assertEqual(doc.stack_id, "site.collections-tone")
		self.assertEqual((doc.status, doc.version, doc.owner), (sharing.DRAFT, None, OWNER))
		self.assertEqual(json.loads(doc.lint_json), [])
		self.assertGreater(json.loads(doc.cost_json)["skill_list_tokens"], 0)
		self.assertEqual(self.make().stack_id, "site.collections-tone-2")

	def test_reserved_and_long_names_are_trimmed(self):
		doc = self.make(stack_name="Jarvis-" + "x" * 60)
		self.assertTrue(doc.stack_id.startswith("site.x"))
		self.assertLessEqual(len(doc.stack_id.split(".", 1)[1]), 24)

	def test_server_fields_keep_their_values(self):
		doc = self.make()
		with _as(OWNER):
			doc = frappe.get_doc(STACK, doc.name)
			doc.update(
				{
					"status": sharing.PUBLISHED,
					"version": "9.0.0",
					"stack_id": "site.other",
					"forked_from": "x",
				}
			)
			doc.save()
		row = frappe.db.get_value(
			STACK, doc.name, ["status", "version", "stack_id", "forked_from"], as_dict=True
		)
		self.assertEqual(
			(row.status, row.version, row.stack_id, row.forked_from),
			(sharing.DRAFT, None, "site.collections-tone", None),
		)

	def test_a_draft_with_errors_saves_and_shows_them(self):
		doc = self.make(principles="x" * 500)
		self.assertTrue(any(f["rule"] == "L7" and f["level"] == "error" for f in json.loads(doc.lint_json)))

	def test_storage_limits_hold_a_save(self):
		for values in (
			{"stack_name": " "},
			{"skills": [VALUES["skills"][0], VALUES["skills"][0]]},
			{"playbooks": [{"key": "a", "steps": "x"}, {"key": "a"}]},
			{"tools": {"not": "a list"}},
		):
			with self.subTest(values=values), self.assertRaises(frappe.ValidationError):
				self.make(**values)
		with self.assertRaises(frappe.ValidationError):
			with _as(OWNER):
				store.save(OWNER, {"owner": OTHER})

	def test_only_the_owner_changes_or_deletes_it(self):
		doc = self.make()
		with _as(OTHER), self.assertRaises(frappe.PermissionError):
			store.save(OTHER, {"description": "Mine now."}, doc.name)
		with _as(OTHER), self.assertRaises(frappe.PermissionError):
			api.delete_stack(doc.name)
		with _as(OTHER):
			stolen = frappe.get_doc(STACK, doc.name)
			stolen.description = "Mine now."
			with self.assertRaises(frappe.PermissionError):
				stolen.save(ignore_permissions=True)

	def test_no_write_from_inside_a_tool_call(self):
		with (
			patch("jarvis.tools.registry.in_tool_dispatch", return_value=True),
			self.assertRaises(frappe.PermissionError),
		):
			self.make()

	def test_administrator_cannot_own_one(self):
		with self.assertRaises(frappe.PermissionError):
			store.save("Administrator", VALUES)

	def test_feature_off(self):
		self.make()
		self.flag(False)
		with _as(OWNER):
			self.assertEqual(api.list_stacks()["data"], [])
			with self.assertRaises(frappe.PermissionError):
				store.save(OWNER, VALUES)


class TestPublish(StackCase):
	def test_first_publish_is_1_0_0_and_frozen(self):
		doc = self.make()
		doc, version, result = self.publish(doc.name)
		self.assertEqual(
			(doc.status, doc.version, doc.latest_version), (sharing.PUBLISHED, "1.0.0", version.name)
		)
		self.assertEqual(json.loads(version.changes_json), ["First version."])
		snapshot = json.loads(version.snapshot_json)
		self.assertEqual(snapshot["card"]["version"], "1.0.0")
		self.assertIn("skills/polite-reminder/SKILL.md", snapshot["files"])
		with _as(OWNER):
			frozen = frappe.get_doc(VERSION, version.name)
			frozen.version = "1.0.1"
			with self.assertRaises(frappe.PermissionError):
				frozen.save(ignore_permissions=True)

	def test_nothing_changed_then_a_change_then_minor_and_patch(self):
		doc = self.make()
		self.publish(doc.name)
		with self.assertRaises(frappe.ValidationError):
			self.publish(doc.name)
		with _as(OWNER):
			store.save(OWNER, {"principles": "Never threaten."}, doc.name)
		self.assertEqual(frappe.db.get_value(STACK, doc.name, "has_changes"), 1)
		doc, version, _result = self.publish(doc.name)
		self.assertEqual((doc.version, doc.has_changes), ("1.1.0", 0))
		self.assertIn("The rules changed.", json.loads(version.changes_json))
		with _as(OWNER):
			store.save(OWNER, {"description": "Polite reminders. Use when drafting one."}, doc.name)
		self.assertEqual(self.publish(doc.name, level="patch")[0].version, "1.1.1")

	def test_sharing_is_not_a_content_change(self):
		doc = self.make()
		self.publish(doc.name)
		self.share(doc.name, [{"principal_type": "User", "principal": OTHER}])
		self.assertEqual(frappe.db.get_value(STACK, doc.name, "has_changes"), 0)

	def test_errors_block_publish(self):
		doc = self.make(principles="x" * 500)
		with self.assertRaises(frappe.ValidationError):
			self.publish(doc.name)
		self.assertFalse(frappe.db.exists(VERSION, {"stack": doc.name}))

	def test_a_version_is_made_only_by_publish_and_goes_with_its_stack(self):
		doc = self.make()
		with self.assertRaises(frappe.PermissionError):
			frappe.get_doc(
				{"doctype": VERSION, "stack": doc.name, "version": "1.0.0", "snapshot_json": "{}"}
			).insert(ignore_permissions=True)
		_doc, version, _r = self.publish(doc.name)
		with self.assertRaises(frappe.PermissionError):
			frappe.delete_doc(VERSION, version.name, ignore_permissions=True)
		with _as(OWNER):
			api.delete_stack(doc.name)
		self.assertFalse(frappe.db.exists(VERSION, version.name))
		self.assertFalse(frappe.db.exists(STACK, doc.name))

	def test_publish_needs_the_owner(self):
		doc = self.make()
		with _as(OTHER), self.assertRaises(frappe.PermissionError):
			store.publish(OTHER, doc.name)


class TestSharing(StackCase):
	def test_private_and_draft_stacks_stay_hidden(self):
		doc = self.make()
		self.share(doc.name, [{"principal_type": "User", "principal": OTHER}])
		with _as(OTHER):
			self.assertEqual(api.list_stacks()["data"], [])
			with self.assertRaises(frappe.PermissionError):
				api.get_stack(doc.name)
		self.assertFalse(sharing.may_use(doc.name, OTHER))

	def test_a_shared_person_reads_the_published_copy_only(self):
		doc = self.make()
		self.publish(doc.name)
		self.share(doc.name, [{"principal_type": "User", "principal": OTHER}])
		with _as(OWNER):
			store.save(OWNER, {"principles": "Working copy, not published."}, doc.name)
		with _as(OTHER):
			cards = api.list_stacks()["data"]
			view = api.get_stack(doc.name)["data"]
			versions = api.list_stack_versions(doc.name)["data"]
		self.assertEqual([(c["name"], c["mine"], c["version"]) for c in cards], [(doc.name, False, "1.0.0")])
		self.assertEqual(view["principles"], VALUES["principles"])
		self.assertNotIn("findings", view)
		self.assertNotIn("access", view)
		self.assertEqual([v["version"] for v in versions], ["1.0.0"])

	def test_a_role_row_shares_it(self):
		doc = self.make()
		self.publish(doc.name)
		self.share(doc.name, [{"principal_type": "Role", "principal": "Jarvis User"}])
		self.assertTrue(sharing.may_use(doc.name, OTHER))
		self.assertFalse(sharing.may_edit(doc.name, OTHER))

	def test_unshare_takes_it_away(self):
		doc = self.make()
		self.publish(doc.name)
		self.share(doc.name, [{"principal_type": "User", "principal": OTHER}])
		with _as(OWNER):
			store.set_access(OWNER, doc.name, sharing.PRIVATE, [])
		self.assertFalse(sharing.may_use(doc.name, OTHER))

	def test_never_share_targets_and_duplicates(self):
		doc = self.make()
		for rows in (
			[{"principal_type": "Role", "principal": "All"}],
			[{"principal_type": "User", "principal": "Guest"}],
			[{"principal_type": "User", "principal": OTHER}, {"principal_type": "User", "principal": OTHER}],
			[{"principal_type": "Role", "principal": "No Such Role"}],
		):
			with self.subTest(rows=rows), self.assertRaises((frappe.ValidationError, frappe.PermissionError)):
				self.share(doc.name, rows)

	def test_permission_hooks(self):
		doc = self.make()
		row = frappe.get_doc(STACK, doc.name)
		self.assertTrue(sharing.stack_has_permission(row, "write", OWNER))
		self.assertFalse(sharing.stack_has_permission(row, "read", OTHER))
		self.publish(doc.name)
		self.share(doc.name, [{"principal_type": "User", "principal": OTHER}])
		row = frappe.get_doc(STACK, doc.name)
		self.assertTrue(sharing.stack_has_permission(row, "read", OTHER))
		self.assertFalse(sharing.stack_has_permission(row, "write", OTHER))
		version = frappe.get_doc(VERSION, row.latest_version)
		self.assertTrue(sharing.version_has_permission(version, "read", OTHER))
		self.assertFalse(sharing.version_has_permission(version, "write", OWNER))
		self.assertIn(frappe.db.escape(OTHER), sharing.stack_query_conditions(OTHER))
		self.assertEqual(sharing.stack_query_conditions("Administrator"), "")


class TestApi(StackCase):
	def test_save_check_publish_round_trip(self):
		with _as(OWNER):
			made = api.save_stack(values=json.dumps(VALUES))["data"]
			self.assertEqual((made["mine"], made["status"], made["findings"]), (True, sharing.DRAFT, []))
			changed = api.save_stack(name=made["name"], values={"principles": "x" * 500})["data"]
			self.assertTrue(changed["findings"])
			check = api.check_stack(made["name"])["data"]
			self.assertGreater(check["errors"], 0)
			api.save_stack(name=made["name"], values={"principles": "Never threaten."})
			published = api.publish_stack(made["name"])["data"]
			self.assertEqual(published["version"], "1.0.0")
			version = api.get_stack_version(made["name"], "1.0.0")["data"]
			self.assertEqual(version["principles"], "Never threaten.")
			self.assertEqual(version["skills"][0]["name"], "polite-reminder")
			shared = api.set_stack_access(
				made["name"], sharing.SHARED, json.dumps([{"principal_type": "User", "principal": OTHER}])
			)
			self.assertEqual(shared["data"]["access"], [{"principal_type": "User", "principal": OTHER}])
			with self.assertRaises(frappe.ValidationError):
				api.save_stack(values={"stack_name": "x", "status": "Published"})

	def test_a_stranger_reads_nothing(self):
		doc = self.make()
		self.publish(doc.name)
		with _as(OTHER):
			for call in (
				lambda: api.get_stack(doc.name),
				lambda: api.check_stack(doc.name),
				lambda: api.list_stack_versions(doc.name),
				lambda: api.get_stack_version(doc.name, "1.0.0"),
				lambda: api.publish_stack(doc.name),
				lambda: api.set_stack_access(doc.name, sharing.PRIVATE, []),
			):
				with self.assertRaises(frappe.PermissionError):
					call()
