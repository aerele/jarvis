"""R1b-AC46. Test company and user purges on the calendar test site."""

from datetime import datetime
from inspect import isfunction, signature
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4

import frappe
from frappe.desk.doctype.bulk_update.bulk_update import _bulk_action
from rq.timeouts import JobTimeoutException

from jarvis.chat.usage import get_or_create_user_settings
from jarvis.payment_calendar import lifecycle
from jarvis.payment_calendar.open_index import keys as index_keys
from jarvis.payment_calendar.open_index import metrics, purge, state
from jarvis.payment_calendar.open_index.constants import DOCTYPE_STATE, REDIS_PREFIX
from jarvis.payment_calendar.v2 import book_cache, export_job, keys, restricted, warm
from jarvis.tests._frappe_local import patch_local
from jarvis.tests.payment_calendar_fixtures import is_calendar_test_site
from jarvis.tests.pcal_v2_open_fixtures import freeze_site_time
from jarvis.tests.race_harness import open_read_view, other_connection, snapshot_isolation_on

CLOCK = datetime(2026, 3, 1, 8)
YM = "2026-03"
SETTINGS = "Jarvis User Settings"
PREFERENCES = "payment_calendar_preferences"
STORED = '{"company": "_Test Company", "accounts": []}'


def preference_db(error):
	"""A stand-in for `frappe.db` whose preference write fails with `error`."""
	db = Mock()
	db.has_column.return_value = True
	db.set_value.side_effect = error
	db.is_interface_error.return_value = False
	db.OperationalError = frappe.db.OperationalError
	db.InternalError = frappe.db.InternalError
	return db


def not_changed(user):
	"""The message for a User save or delete that a database error stopped."""
	return f"User <strong>{user}</strong> was not changed because of a database error. Try again."


class TestUserPurgeFailure(TestCase):
	def test_user_trash_logs_preference_write_failure_and_keeps_purge_retry(self):
		doc = SimpleNamespace(name="calendar-user@example.test")
		db = preference_db(RuntimeError("preferences write failed"))

		with (
			patch_local("db", db),
			patch.object(restricted, "purge_user") as purge_user,
			patch.object(frappe, "logger") as logger,
		):
			lifecycle.on_user_trash(doc)

			logger.return_value.warning.assert_called_once_with(
				"Payment Calendar lifecycle: purge_unavailable"
			)
			purge_user.assert_called_once_with(doc.name)
			db.after_commit.add.assert_called_once()
			(retry,) = db.after_commit.add.call_args.args
			retry()
			self.assertEqual([call.args for call in purge_user.call_args_list], [(doc.name,)] * 2)

	def test_errors_that_may_lose_the_save_go_up(self):
		database_error = frappe.db.OperationalError
		errors = (
			database_error(1213, "deadlock"),
			database_error(1205, "lock wait"),
			database_error(1020, "record changed"),
			JobTimeoutException("job deadline"),
		)
		for error in errors:
			with (
				self.subTest(error=error),
				patch_local("db", preference_db(error)),
				patch.object(restricted, "purge_user"),
				patch.object(frappe, "msgprint") as msgprint,
			):
				with self.assertRaises(type(error)):
					lifecycle.on_user_trash(SimpleNamespace(name="calendar-user@example.test"))
				# A job has no user to tell.
				self.assertEqual(msgprint.call_count, 0 if isinstance(error, JobTimeoutException) else 1)

	def test_failed_message_does_not_replace_the_database_error(self):
		error = frappe.db.OperationalError(1020, "record changed")
		with (
			patch_local("db", preference_db(error)),
			patch.object(restricted, "purge_user"),
			patch.object(frappe, "msgprint", side_effect=RuntimeError("no message")) as msgprint,
			self.assertRaises(frappe.db.OperationalError),
		):
			lifecycle.on_user_trash(SimpleNamespace(name="calendar-user@example.test"))
		msgprint.assert_called_once()

	def test_message_escapes_the_user_name(self):
		with (
			patch_local("db", preference_db(frappe.db.OperationalError(1213, "deadlock"))),
			patch.object(restricted, "purge_user"),
			patch.object(frappe, "msgprint") as msgprint,
			self.assertRaises(frappe.db.OperationalError),
		):
			lifecycle.on_user_trash(SimpleNamespace(name='<a href="x">@example.test'))
		msgprint.assert_called_once_with(
			not_changed("&lt;a href=&quot;x&quot;&gt;@example.test"), title="Not Saved", indicator="red"
		)

	def test_deadline_in_the_retry_after_commit_is_only_logged(self):
		# On v15 an error here stops the callbacks that follow, and the data is saved already.
		for error in (JobTimeoutException("job deadline"), TimeoutError("job deadline")):
			db = preference_db(None)
			with (
				self.subTest(error=error),
				patch_local("db", db),
				patch.object(restricted, "purge_user", side_effect=[None, error]),
				patch.object(frappe, "logger") as logger,
			):
				lifecycle.on_user_trash(SimpleNamespace(name="calendar-user@example.test"))
				(retry,) = db.after_commit.add.call_args.args
				retry()
				logger.return_value.warning.assert_called_once_with(
					"Payment Calendar lifecycle: restricted_purge_unavailable"
				)

	def test_job_deadline_in_restricted_purge_goes_up(self):
		for error in (JobTimeoutException("job deadline"), TimeoutError("job deadline")):
			with (
				self.subTest(error=error),
				patch.object(restricted, "purge_user", side_effect=error),
				self.assertRaises(type(error)),
			):
				lifecycle.on_user_trash(SimpleNamespace(name="calendar-user@example.test"))

	def test_statement_error_is_logged_and_the_user_change_goes_on(self):
		error = frappe.db.OperationalError(1054, "unknown column")
		with (
			patch_local("db", preference_db(error)),
			patch.object(restricted, "purge_user", side_effect=RuntimeError("cache down")),
			patch.object(frappe, "logger") as logger,
		):
			lifecycle.on_user_trash(SimpleNamespace(name="calendar-user@example.test"))

		self.assertEqual(
			[call.args for call in logger.return_value.warning.call_args_list],
			[
				("Payment Calendar lifecycle: restricted_purge_unavailable",),
				("Payment Calendar lifecycle: purge_unavailable",),
			],
		)


class TestUserSaveConflict(TestCase):
	"""The preference write meets a change that another connection committed (MariaDB 1020).

	The server has then rolled back the whole transaction, so the User save must not report success.
	The rows are committed for the second connection, and each test removes them.
	"""

	def setUp(self):
		self.assertTrue(is_calendar_test_site())
		frappe.set_user("Administrator")
		frappe.db.rollback()
		self.addCleanup(frappe.clear_messages)
		self.user = self._make_user()

	def test_user_save_fails_as_one_unit_and_the_next_save_works(self):
		with snapshot_isolation_on():
			doc = frappe.get_doc("User", self.user)
			doc.enabled = 0
			self._commit_competing_change()
			frappe.clear_messages()
			with self.assertRaises(frappe.QueryDeadlockError):
				doc.save()
			self._assert_told_not_changed()
			frappe.db.rollback()
			self.assertEqual(self._committed_user(self.user), (1, STORED))

			doc = frappe.get_doc("User", self.user)
			doc.enabled = 0
			doc.save()
			frappe.db.commit()

		self.assertEqual(self._committed_user(self.user), (0, ""))

	def test_user_trash_hook_fails_on_the_same_conflict(self):
		with snapshot_isolation_on():
			open_read_view()
			self._commit_competing_change()
			frappe.clear_messages()
			with self.assertRaises(frappe.QueryDeadlockError):
				lifecycle.on_user_trash(SimpleNamespace(name=self.user))
			self._assert_told_not_changed()
			frappe.db.rollback()

		self.assertEqual(self._committed_user(self.user), (1, STORED))

	def test_bulk_edit_names_only_the_user_that_was_not_changed(self):
		other = self._make_user()
		with snapshot_isolation_on(), patch.object(frappe, "log_error"):
			open_read_view()
			self._commit_competing_change()
			frappe.clear_messages()
			failed = _bulk_action("User", [self.user, other], "update", {"enabled": 0})

		self.assertEqual(failed, [self.user])
		self.assertEqual(self._committed_user(self.user), (1, STORED))
		self.assertEqual(self._committed_user(other), (0, ""))
		self._assert_told_not_changed()
		self.assertFalse([entry for entry in frappe.message_log if other in entry.get("message")])

	def _make_user(self):
		"""A committed user with stored calendar preferences, removed at the end of the test."""
		user = f"{uuid4().hex}@example.test"
		self.addCleanup(self._delete_user, user)
		frappe.get_doc(doctype="User", email=user, first_name="Calendar", send_welcome_email=0).insert(
			ignore_permissions=True
		)
		settings = get_or_create_user_settings(user).name
		frappe.db.set_value(SETTINGS, settings, PREFERENCES, STORED, update_modified=False)
		frappe.db.commit()
		return user

	def _assert_told_not_changed(self):
		"""The reply carries this message also when the site hides tracebacks."""
		messages = [(entry.get("title"), entry.get("message")) for entry in frappe.message_log]
		self.assertIn(("Not Saved", not_changed(self.user)), messages)

	def _commit_competing_change(self):
		with other_connection() as other:
			other.sql(f"UPDATE `tab{SETTINGS}` SET modified = NOW(6) WHERE user = %s", (self.user,))
			other.commit()

	def _committed_user(self, user):
		"""(enabled, preferences) as another connection reads them."""
		with other_connection() as other:
			((enabled, stored),) = other.sql(
				f"SELECT u.enabled, s.{PREFERENCES} FROM `tabUser` u "
				f"JOIN `tab{SETTINGS}` s ON s.user = u.name WHERE u.name = %s",
				(user,),
			)
		return enabled, stored or ""

	def _delete_user(self, user):
		frappe.db.rollback()
		for name in frappe.get_all(SETTINGS, filters={"user": user}, pluck="name"):
			frappe.delete_doc(SETTINGS, name, ignore_permissions=True, force=True)
		if frappe.db.exists("User", user):
			frappe.delete_doc("User", user, ignore_permissions=True, force=True)
		# Frappe makes a Contact for a new User and keeps it after the delete.
		for name in frappe.get_all("Contact", filters={"email_id": user}, pluck="name"):
			frappe.delete_doc("Contact", name, ignore_permissions=True, force=True)
		frappe.db.commit()


class TestR1bLifecycle(TestCase):
	def setUp(self):
		self.assertTrue(is_calendar_test_site())
		frappe.db.rollback()
		self.addCleanup(frappe.db.rollback)
		self.enterContext(freeze_site_time(CLOCK, state))
		metrics._reset_queue()
		self.addCleanup(metrics._reset_queue)
		self.company = f"_JPC2_{uuid4().hex[:12]}"
		self.other_company = f"{self.company}_other"
		self.user = f"{uuid4().hex}@example.test"
		self.export_id = f"pcx-{uuid4().hex[:16]}"
		self.cache = frappe.cache
		# Give site-scoped and shared keys a namespace unique to this test.
		namespace = f"{REDIS_PREFIX}test-{uuid4().hex}:"
		make_key = self.cache.make_key
		self.namespace_pattern = make_key(namespace) + b"*"
		self.shared_namespace_pattern = namespace + "*"

		def namespaced_key(key, *args, **kwargs):
			if isinstance(key, str):
				for prefix in (REDIS_PREFIX, "jpcal2:"):
					if key.startswith(prefix):
						key = namespace + key[len(prefix) :]
						break
			return make_key(key, *args, **kwargs)

		self.enterContext(patch.object(self.cache, "make_key", side_effect=namespaced_key))
		self.redis_keys = set()
		self.addCleanup(self._clean_redis)
		self.enqueue = self.enterContext(patch.object(purge.jobs, "enqueue_purge_rows", return_value=True))

	def test_all_v2_keys_under_company_prefix_or_allow_listed(self):
		written, allowed = self._write_key_kinds(self.company)
		found = self._scan_company(self.company)
		self.assertEqual(written - found, allowed)
		self.assertEqual(self._scan_namespace(), written)

	def test_company_purge_removes_every_company_key(self):
		written, allowed = self._write_key_kinds(self.company)
		other = self._write_company_keys(self.other_company)
		self._purge_company()
		self.assertFalse(self.cache.execute_command("EXISTS", *(written - allowed)))
		self.assertEqual(self._scan_namespace(), other | allowed)

	def test_company_purge_keeps_export_status_and_file(self):
		file, path = self._export_file()
		status = keys.export_status_key(self.export_id)
		self.redis_keys.add(status)
		self.cache.execute_command(
			"HSET",
			status,
			"owner",
			keys.user_hash(self.user),
			"state",
			"complete",
			"file_url",
			file.file_url,
		)
		self.cache.expire(status, 300)
		self._write_markers((keys.last_opened_key(self.company),))
		self._purge_company()
		self.assertFalse(self._scan_company(self.company))
		self.assertEqual(self.cache.execute_command("HGET", status, "state"), b"complete")
		self.assertEqual(self.cache.execute_command("HGET", status, "file_url"), file.file_url.encode())
		self.assertEqual(frappe.db.get_value("File", file.name, "file_url"), file.file_url)
		self.assertEqual(path.read_bytes(), self.export_id.encode())

	def test_user_permission_change_purges_restricted(self):
		previous = f"{uuid4().hex}@example.test"
		other = f"{uuid4().hex}@example.test"
		other_keys = self._store_restricted(other, self.company)
		affected = (
			(self.user, self.company),
			(self.user, self.other_company),
			(previous, self.other_company),
		)
		result_keys = {key for user, company in affected for key in self._store_restricted(user, company)}
		doc = SimpleNamespace(user=self.user, get_doc_before_save=lambda: SimpleNamespace(user=previous))

		with patch.object(restricted, "purge_user", wraps=restricted.purge_user) as purge_user:
			lifecycle.on_permission_change(doc, "on_update")
			self.assertFalse(self.cache.execute_command("EXISTS", *result_keys))
			# A job can store a result again before the permission change commits.
			for user, company in affected:
				self._store_restricted(user, company)
			frappe.db.commit()

		self.assertCountEqual(
			[call.args for call in purge_user.call_args_list], [(self.user,), (previous,)] * 2
		)
		self.assertFalse(self.cache.execute_command("EXISTS", *result_keys))
		self.assertEqual(self.cache.execute_command("EXISTS", *other_keys), len(other_keys))

	def test_user_disable_purges_restricted(self):
		doc = SimpleNamespace(
			name=self.user, enabled=0, get_doc_before_save=lambda: SimpleNamespace(enabled=1)
		)
		for handler in (lifecycle.on_user_update, lifecycle.on_user_trash):
			with (
				self.subTest(handler=handler.__name__),
				patch.object(restricted, "purge_user", wraps=restricted.purge_user) as purge_user,
			):
				result_keys = self._store_restricted(self.user, self.company)
				handler(doc)
				self.assertFalse(self.cache.execute_command("EXISTS", *result_keys))
				self._store_restricted(self.user, self.company)
				frappe.db.commit()
				self.assertEqual([call.args for call in purge_user.call_args_list], [(self.user,)] * 2)
				self.assertFalse(self.cache.execute_command("EXISTS", *result_keys))

	def test_inert_without_index_state(self):
		seeded = self._write_markers((keys.last_opened_key(self.company),))
		self.assertTrue(frappe.db.table_exists(DOCTYPE_STATE))
		callbacks = len(frappe.db.after_commit._functions)
		with (
			patch.object(frappe.db, "sql", wraps=frappe.db.sql) as sql,
			patch.object(self.cache, "scan") as scan,
		):
			lifecycle.on_company_trash(SimpleNamespace(name=self.company))
			# One PK read of the state row (no lock on a missing row), then the read of the Build Summary sample names
			# (N4: a plain read; the UPDATE by name follows only when a row has a sample). The blank-out runs LAST (after
			# the state lock and delete, or at the end when there is no state row), so it follows the writer order
			# Index State -> others.
			self.assertEqual(sql.call_count, 2)
			sql.assert_any_call(f"SELECT name FROM `{state.TABLE}` WHERE name = %s", (self.company,))
			self.assertEqual(
				str(sql.call_args_list[0].args[0]), f"SELECT name FROM `{state.TABLE}` WHERE name = %s"
			)
			blank = str(sql.call_args_list[1].args[0]).upper()
			self.assertTrue(blank.lstrip().startswith("SELECT"))
			self.assertNotIn("FOR UPDATE", blank)
			scan.assert_not_called()
		self.assertEqual(len(frappe.db.after_commit._functions), callbacks)
		self.enqueue.assert_not_called()
		self.assertEqual(self._scan_company(self.company), seeded)

	def _scan(self, pattern):
		return {key.decode() for key in self.cache.scan_iter(match=pattern)}

	def _scan_namespace(self):
		return self._scan(self.namespace_pattern) | self._scan(self.shared_namespace_pattern)

	def _scan_company(self, company):
		return self._scan(index_keys.company_prefix(company) + ":*")

	def _write_key_kinds(self, company):
		allowlist = keys.NON_COMPANY_KEYS
		self.assertIsInstance(allowlist, tuple)
		by_kind = {kind: self._build_keys(builder, company) for kind, builder in allowlist}
		self.assertEqual(len(by_kind), len(allowlist))
		allowed = {key for built in by_kind.values() for key in built}
		builders = self._public_builders() | {builder for _, builder in allowlist}
		written = self._write_markers(
			key for builder in builders for key in self._build_keys(builder, company)
		)
		return written | self._write_auxiliary_keys(company), allowed

	def _write_company_keys(self, company):
		builders = (
			builder for builder in self._public_builders() if "company" in signature(builder).parameters
		)
		written = self._write_markers(
			key for builder in builders for key in self._build_keys(builder, company)
		)
		return written | self._write_auxiliary_keys(company)

	def _public_builders(self):
		return {
			builder
			for name, builder in vars(keys).items()
			if isfunction(builder) and not name.startswith("_") and name.endswith(("_key", "_keys"))
		}

	def _build_keys(self, builder, company):
		parts = {
			"company": company,
			"token": "token",
			"settings_fp": "settings",
			"ym": YM,
			"basis": "due",
			"generation": 2,
			"building_version": 3,
			"view": "due",
			"build_version": 2,
			"source_stamp": 2,
			"binding_digest": "binding",
			"sort": "date",
			"user": self.user,
			"fingerprint": "proof",
			"op": "get_list",
			"args_digest": "args",
			"tz_date": CLOCK.date().isoformat(),
			"export_id": self.export_id,
			"host": "reader.example.test",
		}
		built = builder(**{name: parts[name] for name in signature(builder).parameters})
		if isinstance(built, bytes):
			return (built.decode(),)
		return (built,) if isinstance(built, str) else built

	def _write_auxiliary_keys(self, company):
		result = self._build_keys(keys.restricted_key, company)[0]
		return self._write_markers(
			(
				*book_cache._budget_keys(company, result)[1:],
				restricted._rows_key(result),
				warm._viewed_months_key(company),
				index_keys.key(company, "refresh-since", YM, "due"),
				index_keys.key(company, "job-progress", "job-digest"),
				index_keys.key(company, "key-list-checkpoint", "binding", "lease-token"),
			)
		)

	def _write_markers(self, names):
		written = set()
		for key in names:
			self.assertTrue(self.cache.set(key, "test", nx=True, ex=300))
			self.redis_keys.add(key)
			written.add(key)
		return written

	def _clean_redis(self):
		remaining = self.redis_keys | self._scan_namespace()
		if remaining:
			self.cache.delete(*remaining)

	def _purge_company(self):
		self.addCleanup(self._delete_state)
		with (
			patch.object(state, "company_exists", return_value=True),
			patch.object(state, "precisions", return_value="2,2"),
		):
			self.assertTrue(state.create(self.company))
		lifecycle.on_company_trash(SimpleNamespace(name=self.company))
		self.enqueue.assert_not_called()
		frappe.db.commit()
		self.enqueue.assert_called_once_with(self.company, [])
		purge.purge_rows_job(self.company, [])

	def _delete_state(self):
		frappe.db.rollback()
		frappe.db.sql(f"DELETE FROM `{state.TABLE}` WHERE name = %s", (self.company,))
		frappe.db.commit()

	def _store_restricted(self, user, company):
		key = keys.restricted_key(company, user, "proof", "get_list", "args", CLOCK.date().isoformat())
		index = keys.restricted_index_key(user)
		rows = restricted._rows_key(key)
		slot = keys.restricted_slot_keys()[0]
		token = restricted._slot_token(key)
		self.cache.set(slot, token, ex=300)
		self.redis_keys.update((key, index, rows, slot))
		restricted._store(user, key, {"data": {}}, b"rows", slot, token)
		self.assertLessEqual({key.encode(), rows.encode()}, self.cache.execute_command("SMEMBERS", index))
		return key, rows, index

	def _export_file(self):
		rand = self.export_id.removeprefix("pcx-")
		name = f"due-in-2026-03-payables-20260301-0800-{rand}{export_job.file_mark(rand)}.csv"
		folder = export_job._folder()
		made_folder = not frappe.db.exists("File", folder)
		export_job._ensure_folder()
		path = Path(frappe.get_site_path("private", "files", name))
		file_url = f"/private/files/{name}"
		self.assertFalse(path.exists())
		self.addCleanup(self._delete_file, path, file_url, folder if made_folder else None)
		file = frappe.get_doc(
			doctype="File", file_name=name, content=self.export_id.encode(), is_private=1, folder=folder
		).insert(ignore_permissions=True)
		self.assertEqual(file.file_url, file_url)
		return file, path

	def _delete_file(self, path, file_url, folder):
		frappe.db.rollback()
		frappe.db.sql("DELETE FROM `tabFile` WHERE file_url = %s", (file_url,))
		if folder and not frappe.db.exists("File", {"folder": folder}):
			frappe.db.sql("DELETE FROM `tabFile` WHERE name = %s", (folder,))
		frappe.db.commit()
		path.unlink(missing_ok=True)
