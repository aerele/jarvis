"""Committed MariaDB fixtures for the chat File owner repair.

Mutation checks:
M1 T02, M2 T03/T19, M3 T05, M4 T06, M5 T14, M6 T13, M7 T11/T12,
M8 T12b, M9 T08, M10 T07, M11 T11, M12 T16, M13 T09, M14 T17,
M15/M16 (revert hold/one-shot) T15, M17 T15 conflicts, M18 T20,
M19 T16, M20 T21, M21 T15b, M22 T15c, M23 T18 state/hold,
M24 T06/T18, M25 AC-DF-8, M26 T18 lifted hold, M27 AC-DF-13.
"""

import inspect
import json
import shutil
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from datetime import timedelta
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import DEFAULT, Mock, patch

import frappe
import frappe.client
import frappe.handler
import frappe.share
from frappe.core.doctype.file.file import File
from frappe.core.doctype.file.utils import find_file_by_url
from frappe.model.document import Document
from frappe.tests.utils import FrappeTestCase
from frappe.utils import CallbackManager, background_jobs, now_datetime
from frappe.utils.file_manager import save_file
from pypika.terms import Criterion
from werkzeug.datastructures import MultiDict

from jarvis.chat import agent_runs, collaboration_files, sharing, turn_handler
from jarvis.chat import file_owner_fix as fix
from jarvis.exceptions import InvalidArgumentError
from jarvis.intake import capture
from jarvis.patches import v2_34_chat_file_owner_fix as patch_entry
from jarvis.permissions import ensure_jarvis_user_role
from jarvis.tests._collaboration_committed import repeatable_read
from jarvis.tests._collaboration_test_site import require_collaboration_test_site
from jarvis.tests._share_helpers import SHARE, as_user, make_message, make_user
from jarvis.tests.test_chat_file_owner import make_png
from jarvis.tools.read_file import read_file
from jarvis.triggers import engine as triggers

CONV = "Jarvis Conversation"
MESSAGE = "Jarvis Chat Message"
ADMIN = "Administrator"
ERRORS = (fix.BATCH_FAILED, fix.PATCH_FAILED, fix.SWEEP_FAILED, fix.STATE_REBUILT, *fix.ALERTS.values())


class TestChatFileOwnerFix(FrappeTestCase):
	def setUp(self):
		super().setUp()
		require_collaboration_test_site(frappe.local.site)
		frappe.db.rollback()
		self.previous_user = frappe.session.user
		frappe.set_user(ADMIN)
		self.t0 = now_datetime()
		self.tag = f"cfof-{uuid.uuid4().hex[:12]}"
		self.files, self.messages, self.conversations, self.users, self.todos = [], [], [], [], []
		self.deleted_users = {}
		self.control_before = frappe.get_all("DefaultValue", filters={"parent": fix.CONTROL}, fields=["*"])
		self.stack = ExitStack()
		self.addCleanup(self.stack.close)
		self.audit = Path(self.stack.enter_context(TemporaryDirectory())) / "chat_file_owner"
		self.stack.enter_context(patch.object(fix, "AUDIT_DIR", self.audit))
		self.stack.enter_context(patch.dict(frappe.conf, {"jarvis_hold_chat_file_owner_fix": 0}))
		self.addCleanup(self.cleanup_fixture)
		frappe.db.delete("DefaultValue", {"parent": fix.CONTROL})
		ensure_jarvis_user_role()
		self.a = self.user("a")
		self.b = self.user("b")
		self.c = self.user("c")
		self.s = self.user("s", role="System Manager")
		for user in (self.a, self.b, self.c):
			self.assertNotIn("System Manager", frappe.get_roles(user))
		self.conversation = self.chat(self.b)
		self.message = self.message_on(self.conversation)
		bystander_message = self.message_on(self.chat(self.b))
		correct = self.raw_file(attached_to_name=bystander_message, owner=self.b)
		wrong = self.raw_file(attached_to_name=bystander_message, owner=self.a)
		self.bystanders = (correct, wrong)
		# Cleanup finds the bystanders by tag. The repair uses only self.files.
		self.files.clear()
		self.share(correct, self.c)
		self.share(wrong, self.c)
		self.share(wrong, self.b)
		frappe.db.commit()
		self.bystander_files_before = [self.row(file) for file in self.bystanders]
		self.bystander_shares_before = self.file_shares([file.name for file in self.bystanders])
		self.addCleanup(self.assert_bystanders_unchanged)

	def assert_bystanders_unchanged(self):
		self.assertEqual([self.row(file) for file in self.bystanders], self.bystander_files_before)
		self.assertEqual(
			self.file_shares([file.name for file in self.bystanders]), self.bystander_shares_before
		)

	def cleanup_fixture(self):
		frappe.db.rollback()
		frappe.set_user(ADMIN)
		files = set(self.files) | set(
			frappe.get_all("File", filters={"file_name": ["like", f"{self.tag}%"]}, pluck="name")
		)
		for doctype, field, names in (
			("DocShare", "share_name", files),
			("Version", "docname", files),
			("File", "name", files),
			("Comment", "reference_name", [*self.messages, *files, *self.conversations]),
			(MESSAGE, "name", self.messages),
			(SHARE, "conversation", self.conversations),
			(CONV, "name", self.conversations),
			("ToDo", "name", self.todos),
		):
			if names:
				frappe.db.delete(doctype, {field: ["in", names]})
		for user in self.users:
			if user in self.deleted_users and not frappe.db.exists("User", user):
				frappe.get_doc({"doctype": "User", **self.deleted_users[user]}).db_insert()
			if frappe.db.exists("User", user):
				frappe.delete_doc("User", user, ignore_permissions=True, force=True)
		side_effects = list(self.fixture_side_effects(files))
		for table, matches in side_effects:
			frappe.qb.from_(table).delete().where(matches).run()
		frappe.db.delete("Error Log", {"method": ["in", ERRORS], "creation": [">=", self.t0]})
		frappe.db.delete("DefaultValue", {"parent": fix.CONTROL})
		for row in self.control_before:
			frappe.get_doc({"doctype": "DefaultValue", **row}).db_insert()
		frappe.db.commit()
		for path in self.disk_paths():
			path.unlink()
		frappe.clear_cache()
		frappe.set_user(self.previous_user)
		self.assertEqual(self.disk_paths(), set())
		self.assertFalse(frappe.db.exists("File", {"file_name": ["like", f"{self.tag}%"]}))
		for table, matches in side_effects:
			leftover = frappe.qb.from_(table).select(table.name).where(matches).limit(1).run()
			self.assertFalse(leftover, f"Fixture rows remain in {table.get_table_name()}")

	def fixture_side_effects(self, files):
		tagged = f"%{self.tag}%"
		contact = frappe.qb.DocType("Contact")
		contact_matches = contact.name.like(tagged) | contact.email_id.like(tagged)
		contacts = frappe.qb.from_(contact).select(contact.name).where(contact_matches).run(pluck=True)
		for doctype in ("Contact Email", "Dynamic Link"):
			child = frappe.qb.DocType(doctype)
			matches = child.parent.like(tagged)
			if contacts:
				matches |= child.parent.isin(contacts)
			if doctype == "Contact Email":
				matches |= child.email_id.like(tagged)
			yield child, (child.parenttype == "Contact") & matches
		yield contact, contact_matches

		fixture_names = {
			"User": self.users,
			"Notification Settings": self.users,
			"Contact": contacts,
			"File": sorted(files),
			MESSAGE: self.messages,
			CONV: self.conversations,
			"ToDo": self.todos,
		}
		yield from self.fixture_log_matches(
			{doctype: names for doctype, names in fixture_names.items() if names}, tagged
		)

	def fixture_log_matches(self, fixture_names, tagged):
		archive = frappe.qb.DocType("Deleted Document")
		archive_names = [
			(archive.deleted_doctype == doctype) & archive.deleted_name.isin(names)
			for doctype, names in fixture_names.items()
		]
		# Match complete JSON strings for fixture names that do not contain the tag.
		doc_names = {name for names in fixture_names.values() for name in names if self.tag not in name}
		archive_refs = Criterion.any(
			[
				archive.deleted_name.like(tagged),
				archive.data.like(tagged),
				*(archive.data.like(f"%{json.dumps(name)}%") for name in sorted(doc_names)),
			]
		)
		yield archive, Criterion.any([*archive_names, (archive.creation >= self.t0) & archive_refs])

		if fixture_names and frappe.db.table_exists("Permission Log"):
			log = frappe.qb.DocType("Permission Log")
			log_matches = [
				((log.for_doctype == doctype) & log.for_document.isin(names))
				| ((log.reference_type == doctype) & log.reference.isin(names))
				for doctype, names in fixture_names.items()
			]
			if self.users:
				log_matches.append(log.changed_by.isin(self.users))
			yield log, Criterion.any(log_matches)

	def user(self, label, *, role="Jarvis User", enabled=1):
		email = f"{self.tag}-{label}@example.com"
		self.users.append(email)
		return make_user(email, role, enabled=enabled)

	def chat(self, owner):
		with as_user(owner):
			doc = frappe.get_doc({"doctype": CONV, "title": self.tag})
			doc.insert(ignore_permissions=True)
		self.conversations.append(doc.name)
		return doc.name

	def message_on(self, conversation):
		with as_user(self.a):
			name = make_message(conversation, role="assistant", content=self.tag)
		self.messages.append(name)
		return name

	def png(self, message=None, *, owner=None, content=None, unattached=False):
		label = f"{self.tag}-{uuid.uuid4().hex[:10]}.png"
		with as_user(owner or self.a):
			doc = save_file(
				label,
				content or make_png(label),
				None if unattached else MESSAGE,
				None if unattached else message or self.message,
				is_private=1,
			)
		self.files.append(doc.name)
		return doc

	def raw_file(self, *, source=None, owner=None, **values):
		label = f"{self.tag}-{uuid.uuid4().hex[:10]}.png"
		now = now_datetime()
		doc = frappe.get_doc(
			{
				"doctype": "File",
				"file_name": label,
				"file_url": source.file_url if source else f"/private/files/{label}",
				"content_hash": source.content_hash if source else None,
				"is_private": 1,
				"is_folder": 0,
				"attached_to_doctype": MESSAGE,
				"attached_to_name": self.message,
				"owner": owner,
				"modified_by": owner,
				"creation": now,
				"modified": now,
				**values,
			}
		)
		doc.set_new_name()
		doc.db_insert()
		self.files.append(doc.name)
		return doc

	def remove_user(self, user):
		self.deleted_users[user] = frappe.db.get_value("User", user, "*", as_dict=True)
		frappe.db.delete("User", {"name": user})

	def share(self, file, user=None, *, by=ADMIN, everyone=0):
		with as_user(by):
			name = frappe.share.add_docshare(
				"File", file.name, user, everyone=everyone, flags={"ignore_share_permission": True}
			).name
		return self.grant(name)

	def grant(self, name):
		return frappe.db.get_value("DocShare", name, "*", as_dict=True)

	def file_shares(self, names):
		return frappe.get_all(
			"DocShare",
			filters={"share_doctype": "File", "share_name": ["in", names]},
			fields=["*"],
			order_by="name",
		)

	def row(self, file):
		return frappe.db.get_value("File", file.name, "*", as_dict=True)

	def owner(self, file):
		return self.row(file).owner

	def apply(self, budget=240):
		frappe.db.commit()
		return fix.apply(budget_s=budget, limit_names=self.files)

	def sweep(self):
		frappe.db.commit()
		fix.sweep(limit_names=self.files)

	def read(self):
		return fix.dry_run(limit_names=self.files)

	def status(self):
		with patch.object(fix, "dry_run", side_effect=partial(fix.dry_run, limit_names=self.files)):
			return fix.status()

	def read_only_sql(self, key):
		query = fix.READ_ONLY_SQL[key].replace(" WHERE ", " WHERE f.name IN %s AND ", 1)
		return frappe.db.sql(query, (tuple(self.files),), as_dict=True)

	def records(self, run_id):
		return list(fix._records(run_id))

	def logs(self, title):
		return frappe.db.count("Error Log", {"method": title, "creation": [">=", self.t0]})

	def disk_paths(self):
		return {
			path
			for directory in ("private", "public")
			for path in Path(frappe.get_site_path(directory, "files")).glob(f"*{self.tag}*")
		}

	def test_t01_wrong_owner_loses_access(self):
		file = self.png()
		before = self.row(file)
		with as_user(self.a):
			self.assertIsNotNone(find_file_by_url(file.file_url))
			frappe.get_cached_doc("File", file.name)
		run = self.apply()
		after = self.row(file)
		self.assertEqual(after.owner, self.b)
		self.assertGreater(after.modified, before.modified)
		self.assertEqual(after.modified_by, ADMIN)
		for field in ("file_url", "is_private", "content_hash", "attached_to_doctype", "attached_to_name"):
			self.assertEqual(before[field], after[field], field)
		with as_user(self.a):
			for permission in ("read", "write", "delete"):
				self.assertFalse(frappe.has_permission("File", permission, doc=file.name))
			self.assertIsNone(find_file_by_url(file.file_url))
			with self.assertRaises(frappe.PermissionError):
				frappe.handler.download_file(file.file_url)
			with self.assertRaisesRegex(InvalidArgumentError, "no matching file"):
				read_file(filename=file.file_name[2:-4])
		with as_user(self.b):
			self.assertTrue(frappe.has_permission("File", "read", doc=file.name))
			self.assertEqual(find_file_by_url(file.file_url).name, file.name)
		(record,) = self.records(run["run_id"])
		self.assertEqual((record["class"], record.old_owner, record.new_owner), ("KW", self.a, self.b))
		self.assertFalse(frappe.db.exists("Version", {"ref_doctype": "File", "docname": file.name}))

	def test_t02_correct_file_is_neither_updated_nor_locked(self):
		file = self.png(owner=self.b)
		before = self.row(file)
		with patch.object(frappe.db, "sql", wraps=frappe.db.sql) as sql:
			run = self.apply()
		queries = [str(call.args[0]).lower() for call in sql.call_args_list]
		self.assertFalse(any("update `tabfile`" in query for query in queries))
		self.assertFalse(any("`tabfile`" in query and "for update" in query for query in queries))
		self.assertEqual(self.row(file), before)
		self.assertEqual(run["changed"], 0)
		self.assertEqual(fix._audit_runs(), [])

	def test_t03_admin_file_and_admin_conversation(self):
		candidate = self.png(owner=ADMIN)
		kept = self.share(candidate, self.c, by=self.s)
		correct = self.png(self.message_on(self.chat(ADMIN)), owner=ADMIN)
		before = self.row(correct)
		run = self.apply()
		self.assertEqual(self.owner(candidate), self.b)
		self.assertEqual(self.row(correct), before)
		self.assertEqual(self.grant(kept.name), kept)
		(record,) = self.records(run["run_id"])
		self.assertEqual(record["class"], "KA")
		self.assertEqual(record.kept_shares, [kept.name])

	def test_t04_wrong_owner_in_admin_conversation(self):
		file = self.png(self.message_on(self.chat(ADMIN)))
		self.apply()
		self.assertEqual(self.owner(file), ADMIN)

	def test_t05_invalid_conversation_owner_precedes_correct_owner(self):
		deleted = self.user("deleted")
		deleted_chat = self.chat(deleted)
		self.remove_user(deleted)
		for invalid in (deleted, "Guest", "", None):
			with self.subTest(invalid=invalid):
				chat = deleted_chat if invalid == deleted else self.chat(self.b)
				message = self.message_on(chat)
				file = self.png(message)
				same = self.raw_file(
					attached_to_name=message, owner=invalid, creation=self.t0 - timedelta(days=1)
				)
				admin = self.png(message, owner=ADMIN)
				before = self.row(admin)
				frappe.db.set_value(CONV, chat, "owner", invalid)
				self.apply()
				self.assertEqual(self.owner(file), ADMIN)
				self.assertEqual(self.owner(same), ADMIN)
				self.assertEqual(self.row(admin), before)

	def test_t06_orphan_cutoff_and_new_equal_invalid_owner(self):
		missing_message = self.message_on(self.conversation)
		orphan_a = self.png(missing_message)
		orphan_b = self.png(missing_message, owner=self.b)
		admin = self.png(missing_message, owner=ADMIN)
		admin_before = self.row(admin)
		frappe.db.delete(MESSAGE, {"name": missing_message})
		chat = self.chat(self.b)
		missing_chat = self.png(self.message_on(chat))
		frappe.db.delete(CONV, {"name": chat})
		user = self.user("later-deleted")
		later_chat = self.chat(user)
		later_msg = self.message_on(later_chat)
		self.apply()
		for file in (orphan_a, orphan_b, missing_chat):
			self.assertEqual(self.owner(file), ADMIN)
		self.assertEqual(self.row(admin), admin_before)
		anchor = fix._first_apply_at()
		new_message = self.message_on(self.conversation)
		within = self.raw_file(
			owner=self.b, attached_to_name=new_message, creation=anchor + timedelta(hours=23)
		)
		after = self.raw_file(
			owner=self.b, attached_to_name=new_message, creation=anchor + timedelta(hours=25)
		)
		equal = self.raw_file(owner=user, attached_to_name=later_msg, creation=anchor + timedelta(minutes=1))
		frappe.db.delete(MESSAGE, {"name": new_message})
		self.remove_user(user)
		self.apply()
		self.assertEqual(self.owner(within), ADMIN)
		self.assertEqual(self.owner(after), self.b)
		self.assertEqual(self.owner(equal), user)

	def test_t07_public_file_is_reported_without_a_privacy_flip(self):
		file = self.png()
		frappe.db.commit()
		file.reload()
		file.is_private = 0
		file.save(ignore_version=False)
		frappe.db.commit()
		current = self.row(file)
		self.assertTrue(current.file_url.startswith("/files/"))
		(public,) = self.read()["public"]
		self.assertEqual((public["name"], public["class"], public["same_hash_count"]), (file.name, "KW", 1))
		self.assertTrue(any(version.owner == ADMIN for version in public["versions"]))
		disk_file = next(
			iter(Path(frappe.get_site_path("public", "files")).glob(Path(current.file_url).name))
		)
		self.sweep()
		self.sweep()
		self.assertEqual(self.owner(file), self.b)
		self.assertEqual(self.row(file).is_private, 0)
		self.assertEqual(self.row(file).file_url, current.file_url)
		self.assertTrue(disk_file.is_file())
		self.assertEqual(self.logs(fix.ALERTS["public"]), 1)

	def test_t08_share_removal_and_full_audit(self):
		wrong = self.png()
		removed = [
			self.share(wrong, self.c, by=self.s),
			self.share(wrong, self.s),
			self.share(wrong, by=self.s, everyone=1),
			self.share(wrong, self.a),
		]
		kept = self.share(wrong, self.b)
		ka = self.png(owner=ADMIN)
		k0 = self.png(owner=self.b)
		other_kept = [self.share(ka, self.c), self.share(k0, self.c)]
		orphan_message = self.message_on(self.conversation)
		orphan = self.png(orphan_message)
		removed.append(self.share(orphan, everyone=1))
		frappe.db.delete(MESSAGE, {"name": orphan_message})
		invalid_chat = self.chat(self.b)
		invalid = self.png(self.message_on(invalid_chat))
		removed.append(self.share(invalid, everyone=1))
		frappe.db.set_value(CONV, invalid_chat, "owner", "Guest")
		run = self.apply()
		records = self.records(run["run_id"])
		audited = {row["name"]: row for record in records for row in record.removed_shares}
		self.assertEqual(audited, {row.name: json.loads(json.dumps(row, default=str)) for row in removed})
		for row in removed:
			self.assertIsNone(self.grant(row.name))
		for row in [kept, *other_kept]:
			self.assertEqual(self.grant(row.name), row)
		self.assertIn(kept.name, next(record for record in records if record.file == wrong.name).kept_shares)
		self.assertIn(
			other_kept[0].name, next(record for record in records if record.file == ka.name).kept_shares
		)
		self.assertNotIn(k0.name, [record.file for record in records])
		later = self.share(wrong, self.c)
		self.assertEqual({row.name for row in self.status()["residual_shares"]}, {later.name})

	def test_t09_residual_readers_are_list_only_and_deduplicated(self):
		bytes_ = make_png(self.tag)
		older = self.png(unattached=True, content=bytes_)
		wrong = self.png(content=bytes_)
		same_upload = self.png(unattached=True, content=bytes_)
		self.share(wrong, self.c)
		with as_user(self.c):
			source = find_file_by_url(wrong.file_url)
			self.assertEqual(source.name, wrong.name)
			copy = self.png(unattached=True, content=source.get_content(), owner=self.c)
		todo = frappe.get_doc({"doctype": "ToDo", "description": self.tag, "allocated_to": self.a}).insert()
		self.todos.append(todo.name)
		chat_c = self.message_on(self.chat(self.c))
		chat_other = self.message_on(self.chat(self.s))
		residuals = [
			older,
			same_upload,
			self.raw_file(source=wrong, owner=self.a, attached_to_doctype=None, attached_to_name=None),
			self.raw_file(source=wrong, owner=self.a, attached_to_doctype="ToDo", attached_to_name=todo.name),
			copy,
			self.raw_file(source=wrong, owner=self.c, attached_to_name=chat_c),
		]
		other = self.raw_file(source=wrong, owner=self.a, attached_to_name=chat_other)
		grant = self.share(residuals[-1], self.a)
		expected = {file.name for file in residuals} | {wrong.name, other.name}
		dry = self.read()["residual_readers"]
		self.assertEqual({row["name"] for row in dry}, expected)
		self.assertEqual(len(dry), len(expected))
		older_report = next(row for row in dry if row["name"] == older.name)
		self.assertEqual(len(older_report["matches"]), 2)
		self.assertFalse(any(pair["newer"] for pair in older_report["matches"]))
		self.assertTrue(all(pair["was_old_owner"] for pair in older_report["matches"]))
		self.assertEqual({row.name for row in self.read_only_sql("D7")}, expected)
		before = [self.row(file) for file in residuals]
		self.assertEqual(self.apply()["changed"], 2)
		self.assertEqual([self.row(file) for file in residuals], before)
		self.assertEqual(self.grant(grant.name), grant)
		self.assertTrue(
			{file.name for file in residuals} <= {row["name"] for row in self.status()["residual_readers"]}
		)

	def test_t10_second_apply_has_no_additional_audit(self):
		self.png()
		self.assertEqual(self.apply()["changed"], 1)
		before = set(fix._audit_runs())
		self.assertEqual(self.apply()["changed"], 0)
		self.assertEqual(set(fix._audit_runs()), before)

	def test_t11_batch_budget_preserves_cursor_and_anchor(self):
		files = [self.png() for _ in range(7)]
		runs = []
		with patch.object(fix, "SCAN", 2):
			for index in range(4):
				with patch.object(fix, "_monotonic", side_effect=[0, 0, 2]):
					runs.append(self.apply(budget=1))
				if index < 3:
					self.assertIsNotNone(fix._load_state()["cursor"])
				if index == 0:
					anchor = fix._first_apply_at()
				self.assertEqual(fix._first_apply_at(), anchor)
				self.assertEqual(sum(self.owner(file) == self.b for file in files), min((index + 1) * 2, 7))
		self.assertEqual([run["stopped"] for run in runs], ["budget", "budget", "budget", "done"])
		self.assertEqual([run["changed"] for run in runs], [2, 2, 2, 1])
		status = self.status()
		self.assertEqual([run["run_id"] for run in status["runs"]], [run["run_id"] for run in runs])
		self.assertEqual(
			sorted(record.file for run in runs for record in self.records(run["run_id"])),
			sorted(file.name for file in files),
		)

	def test_t12_failed_batch_rolls_back_but_keeps_both_audits(self):
		files = sorted([self.png(), self.png()], key=lambda file: file.name)
		grant = self.share(files[1], self.c)
		delete = frappe.db.delete

		def crash(doctype, *args, **kwargs):
			if doctype == "DocShare":
				raise RuntimeError("injected crash before commit")
			return delete(doctype, *args, **kwargs)

		frappe.db.commit()
		with (
			patch.object(fix, "SCAN", 1),
			patch.object(frappe.db, "delete", side_effect=crash),
		):
			run = fix.apply(limit_names=self.files)
		self.assertEqual(run["stopped"], "error")
		(run_id,) = fix._audit_runs()
		self.assertEqual([record.file for record in self.records(run_id)], [file.name for file in files])
		self.assertEqual([self.owner(file) for file in files], [self.b, self.a])
		self.assertEqual(self.grant(grant.name), grant)
		self.assertEqual(self.logs(fix.BATCH_FAILED), 1)
		(dry,) = fix.revert(run_id)["runs"]
		self.assertEqual(dry["restored"], [files[0].name])
		self.assertEqual(dry["skipped"], {files[1].name: "changed since"})
		self.assertEqual(self.apply()["changed"], 1)

	def test_t12b_committed_batch_already_has_an_audit(self):
		file = self.png()
		frappe.db.commit()
		commit = frappe.db.commit
		armed = False

		def crash():
			nonlocal armed
			commit()
			if armed:
				armed = False
				raise RuntimeError("injected crash after commit returns")

		# Arm from the UPDATE, so a mutant that audits after commit still hits the crash.
		sql = frappe.db.sql

		def arm_on_update(query, *args, **kwargs):
			nonlocal armed
			result = sql(query, *args, **kwargs)
			if isinstance(query, str) and query.startswith("UPDATE `tabFile`"):
				armed = True
			return result

		with (
			patch.object(frappe.db, "sql", side_effect=arm_on_update),
			patch.object(frappe.db, "commit", side_effect=crash),
		):
			run = fix.apply(limit_names=self.files)
		self.assertEqual(run["stopped"], "error")
		self.assertEqual(self.owner(file), self.b)
		(record,) = self.records(run["run_id"])
		self.assertEqual(record.file, file.name)

	def test_t12_audit_write_error_leaves_file_and_grants_untouched(self):
		file = self.png()
		grant = self.share(file, self.c)
		before = self.row(file)
		with patch.object(fix, "_append_audit", side_effect=OSError("injected audit write failure")):
			run = self.apply()
		self.assertEqual(run["stopped"], "audit_error")
		self.assertEqual(self.row(file), before)
		self.assertEqual(self.grant(grant.name), grant)
		self.assertEqual(self.logs(fix.BATCH_FAILED), 1)
		self.assertEqual(self.apply()["changed"], 1)

	def test_t13_rechecks_current_class_and_scope_after_primary_key_locks(self):
		corrected = self.png()
		moved = self.png()
		message = self.message_on(self.conversation)
		orphaned = self.png(message)
		moved_before = self.row(moved)
		lock = fix._lock_files

		def concurrent_change(names):
			connection = frappe.db.get_connection()
			try:
				with connection.cursor() as cursor:
					cursor.execute(
						"UPDATE `tabFile` SET owner = %s WHERE name = %s", (self.b, corrected.name)
					)
					cursor.execute(
						"UPDATE `tabFile` SET attached_to_doctype = 'ToDo', attached_to_name = 'other' WHERE name = %s",
						(moved.name,),
					)
					cursor.execute("DELETE FROM `tabJarvis Chat Message` WHERE name = %s", (message,))
				connection.commit()
			finally:
				connection.close()
			return lock(names)

		with repeatable_read(), patch.object(fix, "_lock_files", side_effect=concurrent_change):
			run = self.apply()
		self.assertEqual(self.owner(corrected), self.b)
		self.assertEqual((self.owner(moved), self.row(moved).modified), (self.a, moved_before.modified))
		self.assertEqual(self.owner(orphaned), ADMIN)
		(record,) = self.records(run["run_id"])
		self.assertEqual((record.file, record["class"]), (orphaned.name, "KO"))

	def test_t14_does_not_run_file_or_share_hooks_or_change_disk(self):
		self.apply()
		file = self.png()
		grant = self.share(file, self.c)
		before = self.disk_paths()
		with ExitStack() as stack:
			alerts = stack.enter_context(patch.object(frappe, "log_error"))
			spies = [
				stack.enter_context(patch.object(target, method, wraps=getattr(target, method)))
				for target, method in (
					(File, "delete_file_data_content"),
					(frappe, "delete_doc"),
					(frappe.share, "remove"),
					(Document, "save"),
					(capture, "_capture"),
					(triggers, "dispatch"),
				)
			]
			self.sweep()
		for spy in spies:
			spy.assert_not_called()
		alerts.assert_called_once_with(title=fix.ALERTS["late"], message=alerts.call_args.kwargs["message"])
		self.assertEqual(self.disk_paths(), before)
		self.assertIsNone(self.grant(grant.name))
		self.assertEqual(self.owner(file), self.b)

	def test_t15_revert_is_one_shot_and_holds_the_sweep(self):
		file = self.png()
		grant = self.share(file, self.c)
		before = self.row(file)
		run = self.apply()
		self.assertIsNone(self.grant(grant.name))
		state_before = self.audit.joinpath("state.json").read_bytes()
		self.assertEqual(fix.revert(run["run_id"])["runs"][0]["restored"], [file.name])
		self.assertIsNone(fix._control("hold"))
		self.assertEqual(self.audit.joinpath("state.json").read_bytes(), state_before)
		self.assertFalse(fix._marker(run["run_id"]).exists())
		reverted = fix.revert(run["run_id"], dry_run=False)
		self.assertEqual(reverted["runs"][0]["restored"], [file.name])
		self.assertEqual(self.row(file), before)
		self.assertEqual(self.grant(grant.name), grant)
		with self.assertRaisesRegex(ValueError, "already reverted"):
			fix.revert(run["run_id"], dry_run=False)
		self.sweep()
		self.assertEqual(self.owner(file), self.a)
		self.assertIsNotNone(fix._control("hold"))
		fix.resume()
		self.assertIsNone(fix._control("hold"))
		self.assertEqual(self.apply()["changed"], 1)
		with self.assertRaisesRegex(ValueError, "already reverted"):
			fix.revert(run["run_id"], dry_run=False)

	def test_t15_revert_skips_logical_share_conflicts_and_new_changes(self):
		conflict, edited, everyone = self.png(), self.png(), self.png()
		original = self.share(conflict, self.c)
		everyone_original = self.share(everyone, by=ADMIN, everyone=1)
		run = self.apply()
		replacement = self.share(conflict, self.c)
		everyone_replacement = self.share(everyone, by=self.s, everyone=1)
		self.assertNotEqual(original.name, replacement.name)
		self.assertNotEqual(everyone_original.owner, everyone_replacement.owner)
		self.assertNotEqual(everyone_original.name, everyone_replacement.name)
		# Keep the owner but change modified, to exercise both halves of the CAS.
		frappe.db.set_value("File", edited.name, "modified", self.row(edited).modified + timedelta(seconds=1))
		frappe.db.commit()
		(result,) = fix.revert(run["run_id"], dry_run=False)["runs"]
		self.assertEqual(
			result["skipped"],
			{conflict.name: "share conflict", edited.name: "changed since", everyone.name: "share conflict"},
		)
		for file in (conflict, edited, everyone):
			self.assertEqual(self.owner(file), self.b)
		self.assertEqual(self.grant(replacement.name), replacement)
		self.assertEqual(self.grant(everyone_replacement.name), everyone_replacement)

	def test_failed_commits_roll_back_at_each_site(self):
		pending, repaired = self.png(), self.png()
		for file in (pending, repaired):
			self.share(file, self.c)
		commit = frappe.db.commit
		commit()
		run_id = fix.apply(limit_names=[repaired.name])["run_id"]
		(record,) = self.records(run_id)
		state_path = self.audit / "state.json"
		state_path.unlink()
		# Keep the audit so _load_state(rebuild=True) takes its recovery path.
		frappe.db.delete("DefaultValue", {"parent": fix.CONTROL, "defkey": "first_apply_at"})
		commit()
		files_before = [self.row(file) for file in (pending, repaired)]
		shares_before = self.file_shares(self.files)
		state = fix._load_state()
		batch_id = fix._new_run_id(state)
		site_lock = fix._site_lock

		def revert_after_resume():
			def lock_after_resume(timeout):
				# Resume can clear the first hold while revert waits for the lock.
				frappe.db.delete("DefaultValue", {"parent": fix.CONTROL, "defkey": "hold"})
				commit()
				return site_lock(timeout=timeout)

			with patch.object(fix, "_site_lock", side_effect=lock_after_resume):
				fix.revert(run_id, dry_run=False)

		def commit_batch():
			records = fix._prepare_batch(batch_id, 1, [pending.name], None)
			fix._commit_batch(batch_id, records)

		# Frappe can store Error Log in MyISAM, which keeps inserts after rollback.
		((log_transactions,),) = frappe.db.sql(
			"""SELECT e.TRANSACTIONS FROM information_schema.TABLES t
			JOIN information_schema.ENGINES e ON e.ENGINE = t.ENGINE
			WHERE t.TABLE_SCHEMA = DATABASE() AND t.TABLE_NAME = 'tabError Log'"""
		)
		log_titles = {
			"alert": fix.ALERTS["held"],
			"failure log": fix.BATCH_FAILED,
			"state rebuild": fix.STATE_REBUILT,
		}
		cases = (
			("revert before lock", partial(fix.revert, run_id, dry_run=False), 1, 1),
			("revert under lock", revert_after_resume, 2, 1),
			("first apply", partial(fix._apply_locked, state, None, 0, self.files), 1, 1),
			("batch", commit_batch, 1, 1),
			("revert record", partial(fix._revert_record, record, dry_run=False), 1, 2),
			("alert", partial(fix._alert, state, "held", "Injected test alert"), 1, 1),
			("failure log", partial(fix._log_failure, fix.BATCH_FAILED, "Injected test failure"), 1, 2),
			("state rebuild", partial(fix._load_state, rebuild=True), 1, 1),
			("resume", fix.resume, 1, 1),
		)
		for site, operation, failed_commit, rollback_count in cases:
			with self.subTest(site=site):
				hold = None
				if site == "resume":
					hold = '{"by": "Administrator"}'
					fix._write_control("hold", hold)
					commit()

				logs_before = {title: self.logs(title) for title in log_titles.values()}
				with (
					patch.object(
						frappe.db,
						"commit",
						wraps=commit,
						side_effect=[DEFAULT] * (failed_commit - 1)
						+ [RuntimeError("injected commit failure")],
					) as commit_spy,
					patch.object(frappe.db, "rollback", wraps=frappe.db.rollback) as rollback,
				):
					if site == "failure log":
						self.assertIsNone(operation())
					else:
						with self.assertRaisesRegex(RuntimeError, "injected commit failure"):
							operation()
				self.assertEqual(commit_spy.call_count, failed_commit)
				# Revert also rolls back in finally. Failure logging rolls back before inserting.
				self.assertEqual(rollback.call_count, rollback_count)
				self.assertEqual(fix._control("hold"), hold)
				self.assertIsNone(fix._first_apply_at())
				self.assertEqual([self.row(file) for file in (pending, repaired)], files_before)
				self.assertEqual(self.file_shares(self.files), shares_before)
				for title, count_before in logs_before.items():
					log_survives = log_transactions == "NO" and log_titles.get(site) == title
					self.assertEqual(self.logs(title), count_before + int(log_survives), title)
				self.assertEqual(state, {"cursor": None, "runs": [], "alerts": {}})
				self.assertFalse(state_path.exists())
				self.assertFalse(fix._marker(run_id).exists())
				if site == "batch":
					# The audit is synced before the attempted database commit.
					self.assertEqual([row.file for row in self.records(batch_id)], [pending.name])

	def test_t15b_later_run_takes_precedence_even_if_old_cas_matches(self):
		again, once = self.png(), self.png()
		one = self.apply()
		record = next(record for record in self.records(one["run_id"]) if record.file == again.name)
		frappe.db.set_value("File", again.name, "owner", self.a, update_modified=False)
		two = self.apply()
		self.assertEqual(two["changed"], 1)
		self.assertGreater(two["run_id"], one["run_id"])
		frappe.db.set_value("File", again.name, "modified", record.new_modified, update_modified=False)
		frappe.db.commit()
		(result,) = fix.revert(one["run_id"], dry_run=False)["runs"]
		self.assertEqual(result["skipped"], {again.name: "later run"})
		self.assertEqual(result["restored"], [once.name])
		self.assertEqual((self.owner(again), self.owner(once)), (self.b, self.a))

	def test_t15b_all_restores_earlier_run_after_later_run_was_reverted(self):
		file = self.png()
		kept = self.share(file, self.b)
		self.share(file, self.s)
		before = self.row(file)
		shares_before = self.file_shares([file.name])
		one = self.apply()
		self.assertEqual(self.owner(file), self.b)
		self.assertEqual(self.file_shares([file.name]), [kept])

		frappe.db.set_value(CONV, self.conversation, "owner", self.c)
		two = self.apply()
		self.assertEqual(self.owner(file), self.c)
		self.assertEqual(self.file_shares([file.name]), [])
		(later,) = fix.revert(two["run_id"], dry_run=False)["runs"]
		self.assertEqual(later["restored"], [file.name])
		self.assertEqual(self.owner(file), self.b)
		self.assertEqual(self.file_shares([file.name]), [kept])

		(earlier,) = fix.revert(all=True, dry_run=False)["runs"]
		self.assertEqual(earlier, {"run_id": one["run_id"], "restored": [file.name], "skipped": {}})
		self.assertEqual(self.row(file), before)
		self.assertEqual(self.file_shares([file.name]), shares_before)

	def test_t15b_all_restores_same_file_across_two_runs(self):
		file = self.png()
		kept = self.share(file, self.b)
		self.share(file, self.s)
		before = self.row(file)
		shares_before = self.file_shares([file.name])
		one = self.apply()
		self.assertEqual(self.owner(file), self.b)
		self.assertEqual(self.file_shares([file.name]), [kept])

		frappe.db.set_value(CONV, self.conversation, "owner", self.c)
		two = self.apply()
		self.assertEqual(self.owner(file), self.c)
		self.assertEqual(self.file_shares([file.name]), [])

		result = fix.revert(all=True, dry_run=False)
		self.assertEqual(
			result["runs"],
			[
				{"run_id": two["run_id"], "restored": [file.name], "skipped": {}},
				{"run_id": one["run_id"], "restored": [file.name], "skipped": {}},
			],
		)
		self.assertEqual(self.row(file), before)
		self.assertEqual(self.file_shares([file.name]), shares_before)
		for run in (one, two):
			self.assertTrue(fix._marker(run["run_id"]).exists())
		self.assertEqual(fix.revert(all=True)["runs"], [])

	def test_t15c_revert_waits_for_apply_and_sets_hold_before_next_batch(self):
		files = sorted([self.png() for _ in range(4)], key=lambda file: file.name)
		frappe.db.commit()
		site = frappe.local.site
		sites_path = frappe.local.sites_path
		first_batch = threading.Event()
		continue_apply = threading.Event()
		run_id = []
		commit_batch = fix._commit_batch
		site_lock = fix._site_lock

		def pause_after_commit(source, records):
			commit_batch(source, records)
			if not first_batch.is_set():
				run_id.append(source)
				first_batch.set()
				if not continue_apply.wait(10):
					raise TimeoutError("Revert did not reach the lock.")

		@contextmanager
		def observe_lock(timeout=0):
			if timeout == 900:
				self.assertIsNotNone(fix._control("hold"))
				continue_apply.set()
			with site_lock(timeout) as lock:
				yield lock

		def worker():
			frappe.init(site, sites_path=sites_path)
			frappe.connect()
			try:
				return fix.apply(limit_names=self.files)
			finally:
				frappe.destroy()

		with (
			patch.object(fix, "SCAN", 2),
			patch.object(fix, "_site_lock", side_effect=observe_lock),
			patch.object(fix, "_commit_batch", side_effect=pause_after_commit),
			ThreadPoolExecutor(max_workers=1) as pool,
		):
			future = pool.submit(worker)
			try:
				self.assertTrue(first_batch.wait(10), "Apply did not commit its first batch.")
				result = fix.revert(run_id[0], dry_run=False)
			finally:
				continue_apply.set()
			applied = future.result(timeout=10)
		self.assertEqual(applied["stopped"], "held")
		self.assertEqual(applied["changed"], 2)
		self.assertEqual(set(result["runs"][0]["restored"]), {file.name for file in files[:2]})
		self.assertTrue(all(self.owner(file) == self.a for file in files))
		self.assertIsNotNone(fix._control("hold"))

	def make_t16_files(self):
		missing = self.message_on(self.conversation)
		self.png(missing)
		frappe.db.delete(MESSAGE, {"name": missing})
		invalid = self.chat(self.b)
		invalid_message = self.message_on(invalid)
		invalid_file = self.raw_file(attached_to_name=invalid_message, owner=None)
		frappe.db.set_value(CONV, invalid, "owner", None)
		null = self.raw_file(owner=None)
		correct_case = self.raw_file(owner=self.b.upper())
		correct_space = self.raw_file(owner=f"{self.b} ")
		self.png(owner=ADMIN)
		disabled = self.user("disabled", enabled=0)
		direct = self.raw_file(owner=self.a, attached_to_name=self.message_on(self.chat(disabled)))
		wrong = self.png()
		self.share(wrong, self.c)
		public = self.raw_file(owner=self.a, is_private=0)
		self.raw_file(owner=self.a, attached_to_name=None)
		self.raw_file(owner=self.a, is_folder=1)
		self.raw_file(owner=self.a, attached_to_doctype=CONV)
		return frappe._dict(
			null=null,
			invalid=invalid_file,
			direct=direct,
			disabled=disabled,
			correct_case=correct_case,
			correct_space=correct_space,
			public=public,
		)

	def test_t16_dry_run_apply_and_owner_sql_agree(self):
		fixtures = self.make_t16_files()
		frappe.db.commit()
		before = [frappe.db.get_value("File", name, "*", as_dict=True) for name in self.files]
		shares = self.file_shares(self.files)
		with patch.object(fix, "classify", wraps=fix.classify) as classify:
			with (
				patch.object(frappe.db, "sql", wraps=frappe.db.sql) as sql,
				patch.object(frappe.db, "commit", wraps=frappe.db.commit) as commit,
			):
				report = self.read()
			commit.assert_not_called()
			for call in sql.call_args_list:
				self.assertTrue(str(call.args[0]).lstrip().lower().startswith(("select", "show", "describe")))
			self.assertGreater(classify.call_count, 0)
			self.assertFalse(self.audit.exists())
			self.assertIsNone(fix._first_apply_at())
			self.assertEqual(self.file_shares(self.files), shares)
			self.assertEqual([self.row(row) for row in before], before)
			queries = {key: self.read_only_sql(key) for key in fix.READ_ONLY_SQL}
			for key, kind in (("D1", "KW"), ("D2", "KA"), ("D3", "KX"), ("D4", "KO")):
				self.assertEqual(sum(row.n for row in queries[key]), report["changes"][kind])
			self.assertEqual({row.name for row in queries["D5"]}, {fixtures.public.name})
			self.assertEqual(len(queries["D6"]), len(report["shares_remove"]) + len(report["shares_keep"]))
			self.assertEqual(queries["D7"], [])
			classify.reset_mock()
			run = self.apply()
			self.assertGreater(classify.call_count, 0)
			classify.reset_mock()
			self.sweep()
			self.assertGreater(classify.call_count, 0)
		applied = {}
		for record in self.records(run["run_id"]):
			kind = record["class"]
			applied[kind] = applied.get(kind, 0) + 1
		self.assertEqual(applied, {kind: n for kind, n in report["changes"].items() if n})
		self.assertEqual(
			(self.owner(fixtures.null), self.owner(fixtures.invalid), self.owner(fixtures.direct)),
			(self.b, ADMIN, fixtures.disabled),
		)
		self.assertEqual(
			(self.owner(fixtures.correct_case), self.owner(fixtures.correct_space)),
			(self.b.upper(), f"{self.b} "),
		)

	def test_t17_patch_only_enqueues_once_after_commit(self):
		queue = Mock()
		job = Mock()
		job.get_status.return_value = background_jobs.JobStatus.QUEUED
		callbacks = CallbackManager()

		def get_job(job_id):
			queued = queue.enqueue_call.call_args
			if queued and queued.kwargs["job_id"] == background_jobs.create_job_id(job_id):
				return job
			return None

		with (
			patch.dict(frappe.flags, {"in_migrate": True}),
			patch.object(frappe.db, "after_commit", callbacks),
			patch.object(frappe.db, "commit") as commit,
			patch.object(frappe, "enqueue", wraps=frappe.enqueue) as enqueue,
			patch.object(fix, "apply") as apply,
			patch.object(background_jobs, "get_queue", return_value=queue) as get_queue,
			patch.object(background_jobs, "_check_queue_size"),
			patch.object(background_jobs, "get_job", side_effect=get_job),
		):
			with patch.dict(frappe.conf, {"jarvis_hold_chat_file_owner_fix": 1}):
				patch_entry.execute()
			enqueue.assert_not_called()
			patch_entry.execute()
			enqueue.assert_called_once_with(
				"jarvis.chat.file_owner_fix.run_job",
				queue="long",
				enqueue_after_commit=True,
				job_id="jarvis_chat_file_owner_fix",
				deduplicate=True,
			)
			queue.enqueue_call.assert_not_called()
			callbacks.run()
			queue.enqueue_call.assert_called_once()
			patch_entry.execute()
			callbacks.run()
			queue.enqueue_call.assert_called_once()
		get_queue.assert_called_once_with("long", is_async=True)
		commit.assert_not_called()
		apply.assert_not_called()

	def test_t17_job_runs_apply_unless_held(self):
		done = {"stopped": "done", "changed": 1}
		with patch.object(fix, "apply", return_value=done) as apply:
			with patch.dict(frappe.flags, {"in_migrate": True}):
				self.assertEqual(fix.run_job()["stopped"], "held")
			with patch.dict(frappe.conf, {"jarvis_hold_chat_file_owner_fix": 1}):
				self.assertEqual(fix.run_job()["stopped"], "held")
			apply.assert_not_called()
			self.assertEqual(fix.run_job(), done)
		apply.assert_called_once_with(budget_s=240)

	def test_t17_job_returns_error_when_apply_or_logging_fails(self):
		with patch.object(fix, "apply", side_effect=RuntimeError("injected job failure")):
			self.assertEqual(fix.run_job(), {"stopped": "error", "changed": 0})
			self.assertEqual(self.logs(fix.PATCH_FAILED), 1)
			with patch.object(frappe, "log_error", side_effect=RuntimeError("injected log failure")):
				self.assertEqual(fix.run_job(), {"stopped": "error", "changed": 0})

	def test_t17_migrate_queue_fallback_does_not_apply(self):
		for source, error in (
			("get_job", background_jobs.ConnectionError("injected Redis connection failure")),
			("get_queue", RuntimeError("injected queue setup failure")),
		):
			with self.subTest(source=source):
				logs_before = self.logs(fix.PATCH_FAILED)
				with (
					patch.dict(frappe.flags, {"in_migrate": True}),
					patch.object(
						background_jobs,
						"get_job",
						return_value=None,
						side_effect=error if source == "get_job" else None,
					),
					patch.object(
						background_jobs, "get_queue", side_effect=error if source == "get_queue" else None
					),
					patch.object(fix, "apply") as apply,
					patch.object(frappe.db, "commit") as commit,
					patch.object(frappe, "log_error", wraps=frappe.log_error) as log_error,
				):
					self.assertIsNone(patch_entry.execute())
					log_error.assert_called_once_with(
						title=fix.PATCH_FAILED, message=f"{type(error).__name__}: {error}"
					)
					self.assertEqual(self.logs(fix.PATCH_FAILED), logs_before + 1)
				apply.assert_not_called()
				commit.assert_not_called()

	def test_t18_sweep_starts_after_hold_and_repairs_late_writes(self):
		file = self.png()
		with patch.dict(frappe.conf, {"jarvis_hold_chat_file_owner_fix": 1}):
			self.sweep()
			self.sweep()
			self.assertIsNone(fix._first_apply_at())
			self.assertEqual(self.owner(file), self.a)
		self.assertEqual(self.logs(fix.ALERTS["held"]), 1)
		at = self.t0 + timedelta(seconds=10)
		with patch.object(fix, "_now", return_value=at):
			self.sweep()
		self.assertEqual(self.owner(file), self.b)
		self.assertEqual(fix._first_apply_at(), at)
		late = self.raw_file(owner=self.a, creation=at + timedelta(minutes=1))
		with patch.object(fix, "_now", return_value=at + timedelta(hours=1)):
			self.sweep()
			self.sweep()
		self.assertEqual(self.owner(late), self.b)
		self.assertEqual(sum(self.status()["late_rows"].values()), 1)
		self.assertEqual(self.logs(fix.ALERTS["late"]), 1)

	def test_t18_sweep_rebuilds_state_without_resetting_control_or_reopening_old_rows(self):
		self.assertEqual(self.apply()["stopped"], "done")
		self.assertEqual(self.logs(fix.STATE_REBUILT), 0)
		anchor = fix._first_apply_at()
		message = self.message_on(self.conversation)
		orphan = self.raw_file(owner=self.b, attached_to_name=message, creation=anchor + timedelta(hours=25))
		frappe.db.delete(MESSAGE, {"name": message})
		state = self.audit / "state.json"
		for expected_logs, corrupt in enumerate((False, True), start=1):
			with self.subTest(corrupt=corrupt):
				if corrupt:
					state.write_text("{bad")
				else:
					state.unlink()
				candidate = self.png()
				with patch.object(fix, "_scan", wraps=fix._scan) as scan:
					self.sweep()
				self.assertIsNone(scan.call_args_list[0].args[0])
				self.assertEqual(self.owner(candidate), self.b)
				self.assertEqual(self.owner(orphan), self.b)
				self.assertEqual(fix._first_apply_at(), anchor)
				self.assertEqual(self.logs(fix.STATE_REBUILT), expected_logs)
		source = max(fix._audit_runs())
		fix.revert(source, dry_run=False)
		shutil.rmtree(self.audit)
		with patch.object(fix, "apply", wraps=fix.apply) as apply:
			self.sweep()
		apply.assert_not_called()
		self.assertEqual(self.owner(candidate), self.a)
		self.assertIsNotNone(fix._control("hold"))

	def test_t18_apply_logs_missing_state_when_only_audit_remains(self):
		self.png()
		run = self.apply()
		self.assertEqual(fix._audit_runs(), [run["run_id"]])
		self.assertEqual(self.logs(fix.STATE_REBUILT), 0)
		(self.audit / "state.json").unlink()
		frappe.db.delete("DefaultValue", {"parent": fix.CONTROL, "defkey": "first_apply_at"})
		self.assertIsNone(fix._first_apply_at())
		self.assertEqual(self.apply()["stopped"], "done")
		self.assertEqual(self.logs(fix.STATE_REBUILT), 1)

	def test_t18_sweep_repairs_late_rows_that_became_orphans_or_invalid(self):
		self.apply()
		anchor = fix._first_apply_at()
		message = self.message_on(self.conversation)
		late_orphan = self.raw_file(
			owner=self.a, attached_to_name=message, creation=anchor + timedelta(hours=1)
		)
		frappe.db.delete(MESSAGE, {"name": message})
		user = self.user("late-invalid")
		message = self.message_on(self.chat(user))
		late_invalid = self.raw_file(
			owner=self.a, attached_to_name=message, creation=anchor + timedelta(hours=25)
		)
		self.remove_user(user)
		self.sweep()
		self.assertEqual((self.owner(late_orphan), self.owner(late_invalid)), (ADMIN, ADMIN))
		self.assertEqual(self.status()["late_rows"], {})

	def test_t18_sweep_sunsets_after_a_clean_full_pass(self):
		self.png()
		self.sweep()
		anchor = fix._first_apply_at()
		with patch.object(fix, "_now", return_value=anchor + timedelta(days=15)):
			with patch.object(fix, "_scan", wraps=fix._scan) as scan:
				self.sweep()
				scan.assert_called()
				scan.reset_mock()
				self.sweep()
				scan.assert_not_called()

	def test_t18_sweep_sunsets_after_a_clean_pass_across_runs(self):
		first, _ = sorted((self.png(), self.png()), key=lambda file: file.name)
		self.sweep()
		frappe.db.set_value("File", first.name, "owner", self.a)
		after_window = fix._first_apply_at() + timedelta(days=15)
		with patch.object(fix, "_now", return_value=after_window), patch.object(fix, "SCAN", 1):
			for expected_changes in ((1, 0, 0), (0, 0, 0)):
				for stopped, changed in zip(("budget", "budget", "done"), expected_changes, strict=True):
					with patch.object(fix, "_monotonic", side_effect=[0, 0, fix.SWEEP_BUDGET]):
						self.sweep()
					run = fix._load_state()["runs"][-1]
					self.assertEqual((run["stopped"], run["changed"]), (stopped, changed))
			with patch.object(fix, "apply", wraps=fix.apply) as apply:
				self.sweep()
			apply.assert_not_called()

	def test_t19_collaborative_owner_reads_repaired_kw_and_ka_files(self):
		conversation = self.chat(self.b)
		message = self.message_on(conversation)
		files = [self.png(message), self.png(message, owner=ADMIN)]
		frappe.db.set_value(
			MESSAGE, message, "canvas", json.dumps([{"file_url": file.file_url} for file in files])
		)
		frappe.db.set_value(CONV, conversation, "collaboration_active", 1)
		frappe.db.commit()
		with as_user(self.b):
			for file in files:
				with self.assertRaises(frappe.PermissionError):
					collaboration_files.read_file(conversation, file.file_url)
		self.assertEqual(self.apply()["changed"], 2)
		with as_user(self.b):
			for file in files:
				self.assertEqual(collaboration_files.read_file(conversation, file.file_url).name, file.name)

	def test_t19_collaborator_reads_repaired_file_and_non_member_is_denied(self):
		conversation = self.chat(self.b)
		message = self.message_on(conversation)
		file = self.png(message)
		frappe.db.set_value(MESSAGE, message, "canvas", json.dumps([{"file_url": file.file_url}]))
		frappe.db.set_value(CONV, conversation, "collaboration_active", 1)
		grant = frappe.get_doc(
			{
				"doctype": SHARE,
				"conversation": conversation,
				"user": self.c,
				"shared_by": self.b,
				"access_mode": "Chat",
				"access_revision": 2,
			}
		)
		grant.db_insert()
		self.assertEqual(self.apply()["changed"], 1)
		self.assertEqual(self.owner(file), self.b)
		with patch.object(sharing, "sharing_enabled", return_value=True):
			for user in (self.b, self.c):
				with as_user(user):
					self.assertEqual(
						collaboration_files.read_file(conversation, file.file_url).name, file.name
					)
			with as_user(self.a), self.assertRaises(frappe.PermissionError):
				collaboration_files.read_file(conversation, file.file_url)

	def test_t20_pre_fix_document_cannot_save_after_repair(self):
		file = self.png()
		stale = frappe.get_doc("File", file.name)
		self.apply()
		with self.assertRaises(frappe.TimestampMismatchError):
			stale.save()
		self.assertEqual(self.owner(file), self.b)

	def test_t21_no_public_methods_and_only_admin_can_mutate(self):
		from jarvis.hooks import scheduler_events

		for _, function in inspect.getmembers(fix, inspect.isfunction):
			if function.__module__ == fix.__name__:
				self.assertNotIn(function, frappe.whitelisted)
		with as_user(self.s):
			for function, kwargs in (
				(fix.apply, {"limit_names": []}),
				(fix.revert, {"all": True}),
				(fix.resume, {}),
			):
				with self.assertRaises(frappe.PermissionError):
					function(**kwargs)
		patches = Path(frappe.get_app_path("jarvis", "patches.txt")).read_text().splitlines()
		patches = [line.strip() for line in patches]
		entry = "jarvis.patches.v2_34_chat_file_owner_fix"
		self.assertEqual(patches.count(entry), 1)
		preceding = patches[: patches.index(entry)]
		section = next((line for line in reversed(preceding) if line.startswith("[")), None)
		self.assertEqual(section, "[post_model_sync]")
		self.assertIn("jarvis.chat.file_owner_fix.sweep", scheduler_events["hourly_long"])

	def test_t_pf3_writer_and_cleanup_helpers_are_present(self):
		self.assertTrue(callable(turn_handler._as_turn_owner))
		self.assertTrue(callable(agent_runs._fefo_conversation_owner))

	def test_ac08_m25_keyset_has_range_access(self):
		index = frappe.db.get_index_name(["attached_to_doctype", "attached_to_name"])
		file = self.png()
		with patch.object(frappe.db, "sql", return_value=[]) as sql:
			fix._scan((file.attached_to_name, ""), None)
		query, parameters = sql.call_args.args
		plan = frappe.db.sql(f"EXPLAIN {query}", parameters, as_dict=True)
		file_plan = next(row for row in plan if row.table == "f")
		self.assertEqual(file_plan.type, "range")
		self.assertEqual(file_plan.key, index)
		self.assertNotIn("filesort", (file_plan.Extra or "").lower())
		self.assertIn(f"FORCE INDEX ({index})", query)

	def test_ac12_audit_path_cannot_be_registered_or_served(self):
		from frappe.utils.response import download_private_file
		from werkzeug.exceptions import Forbidden, NotFound

		self.png()
		run = self.apply()
		with patch.object(fix, "AUDIT_DIR", None):
			self.assertEqual(
				fix._audit_dir(), Path(frappe.get_site_path("private", "jarvis_datafix", "chat_file_owner"))
			)
		url = f"/private/jarvis_datafix/chat_file_owner/{run['run_id']}.jsonl"
		values = {"doctype": "File", "file_url": url, "file_name": f"{self.tag}.jsonl", "is_private": 1}
		with as_user(self.c):
			with patch.object(
				frappe.local,
				"form_dict",
				frappe._dict(file_url=url, file_name=values["file_name"], is_private=1),
			):
				with patch.object(
					frappe.local,
					"request",
					frappe._dict(files=MultiDict(), host="localhost", headers={}),
					create=True,
				):
					with self.assertRaises((frappe.ValidationError, frappe.PermissionError)):
						frappe.handler.upload_file()
			with self.assertRaises((frappe.ValidationError, frappe.PermissionError)):
				frappe.client.insert(values)
			with self.assertRaises((Forbidden, NotFound)):
				download_private_file(url)
		self.assertFalse(frappe.db.exists("File", {"file_url": url}))

	def test_ac13_m27_two_database_names_do_not_contend(self):
		db_name = frappe.db.cur_db_name
		with fix._site_lock() as first:
			self.assertTrue(first)
			with fix._site_lock() as same_site:
				self.assertIsNone(same_site)
			second_connection = frappe.db.get_connection()
			with (
				patch.object(frappe.db, "cur_db_name", f"{db_name}_second_test_site"),
				patch.object(frappe.db, "get_connection", return_value=second_connection),
				fix._site_lock() as second,
			):
				self.assertTrue(second)
				self.assertNotEqual(first[1], second[1])
				self.assertTrue(fix._lock_held(first))
				self.assertTrue(fix._lock_held(second))

	@contextmanager
	def temporary_file_tables(self, files, shares):
		tables = (("File", files), ("DocShare", shares))
		with ExitStack() as stack:
			# The temporary tables hide site rows from this connection.
			for doctype, _ in tables:
				table = f"`tab{doctype}`"
				((_, schema),) = frappe.db.sql(f"SHOW CREATE TABLE {table}")
				frappe.db.sql(schema.replace("CREATE TABLE", "CREATE TEMPORARY TABLE", 1))
				stack.callback(frappe.db.sql, f"DROP TEMPORARY TABLE {table}")
			stack.callback(frappe.db.rollback)
			for doctype, rows in tables:
				fields = list(rows[0])
				frappe.db.bulk_insert(
					doctype, fields, [tuple(row[field] for field in fields) for row in rows]
				)
			frappe.db.commit()
			yield

	def assert_unrestricted_and_locked_file_flag_projections_match(self, fixtures):
		scanned = {row.name: row for row in fix._scan_with_index(None)}
		locked = {row.name: row for row in fix._read_locked_files(fix._lock_files(scanned))}
		self.assertEqual(scanned.keys(), locked.keys())
		self.assertEqual({fix.classify(row)[0] for row in scanned.values()}, {"KO", "KX", "K0", "KA", "KW"})
		self.assertIsNone(scanned[fixtures.null.name].owner)
		self.assertIsNone(scanned[fixtures.invalid.name].owner)
		self.assertIsNone(scanned[fixtures.invalid.name].conv_owner)
		for name, row in scanned.items():
			with self.subTest(file=name):
				self.assertEqual(list(row), list(locked[name]))
				self.assertEqual(dict(row), dict(locked[name]))

	def test_unrestricted_repair_handles_bystanders_by_owner(self):
		fixtures = self.make_t16_files()
		correct, wrong = self.bystanders
		_, wrong_before = self.bystander_files_before
		names = [*self.files, correct.name, wrong.name]
		frappe.db.commit()
		files_before = [frappe.db.get_value("File", name, "*", as_dict=True) for name in names]
		shares_before = self.file_shares(names)
		at = now_datetime()
		results = {}
		for mode, scope in (("unscoped", {}), ("name_scoped", {"limit_names": names})):
			with (
				self.temporary_file_tables(files_before, shares_before),
				patch.object(fix, "AUDIT_DIR", self.audit / mode),
				patch.object(fix, "_now", return_value=at),
			):
				frappe.db.delete("DefaultValue", {"parent": fix.CONTROL, "defkey": "first_apply_at"})
				frappe.db.commit()
				if not scope:
					self.assert_unrestricted_and_locked_file_flag_projections_match(fixtures)
				report = fix.dry_run(**scope)
				self.assertEqual(report["counts"], {"KO": 1, "KX": 1, "K0": 3, "KA": 1, "KW": 5})
				run = fix.apply(**scope)
				self.assertEqual((run["stopped"], run["changed"]), ("done", 8))
				run_id = run.pop("run_id")
				records = self.records(run_id)
				classes = {record.file: record["class"] for record in records}
				self.assertEqual(
					classes,
					{
						file: kind
						for kind, samples in report["samples"].items()
						if kind != "K0"
						for file in samples
					},
				)
				files_after = [self.row(row) for row in files_before]
				for before, after in zip(files_before, files_after, strict=True):
					if before.name not in classes:
						self.assertEqual(after, before)
				wrong_after = self.row(wrong)
				self.assertGreater(wrong_after.modified, wrong_before.modified)
				self.assertEqual(
					wrong_after,
					{**wrong_before, "owner": self.b, "modified": wrong_after.modified, "modified_by": ADMIN},
				)
				shares_after = self.file_shares(names)
				removed = {share["name"] for share in report["shares_remove"]}
				self.assertEqual(
					shares_after, [share for share in shares_before if share.name not in removed]
				)
				self.assertEqual(
					[share for share in shares_after if share.share_name in (correct.name, wrong.name)],
					[
						share
						for share in self.bystander_shares_before
						if share.share_name == correct.name or share.user == self.b
					],
				)
				for record in records:
					record.pop("run_id")
				results[mode] = (report, run, records, files_after, shares_after)

				if not scope:
					status = fix.status()
					self.assertEqual(status["counts"], {"KO": 1, "KX": 1, "K0": 9, "KA": 0, "KW": 0})
					self.assertEqual(sum(status["changes"].values()), 0)
					self.assertEqual([row["name"] for row in status["public"]], [fixtures.public.name])
					fix.sweep()
					sweep = fix._load_state()["runs"][-1]
					self.assertEqual((sweep["stopped"], sweep["changed"]), ("done", 0))
					self.assertEqual(self.logs(fix.ALERTS["public"]), 1)
		self.assertEqual(results["unscoped"], results["name_scoped"])
