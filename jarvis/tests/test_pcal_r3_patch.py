"""AC3. Exercise the retirement patch with scratch data and keys."""

from contextlib import ExitStack
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, call, patch
from uuid import uuid4

import frappe
from redis.exceptions import ConnectionError, ResponseError

from jarvis.patches import v2_37_retire_payment_calendar_v1 as retire
from jarvis.tests.payment_calendar_fixtures import require_calendar_test_site

DOCTYPES = (
	"Jarvis Payment Calendar Cache Head",
	"Jarvis Payment Calendar Cache Generation",
	"Jarvis Payment Calendar Cache Row",
	"Jarvis Payment Calendar Settings",
)
FIELDS = (
	"payment_calendar_chat_handoff",
	"payment_calendar_reader",
	"payment_calendar_reader_companies",
	"payment_calendar_reader_shadow_companies",
	"payment_calendar_cache",
	"payment_calendar_cache_companies",
	"payment_calendar_cache_full_cadence",
)
REDIS_FAMILIES = ("actors", "active:*", "index:*", "reader:*", "cache:*", "shadow:*", "[0-9a-f]" * 32 + ":*")


class TestPatchContract(TestCase):
	def test_approved_lists(self):
		self.assertEqual(retire.DOCTYPES, DOCTYPES)
		self.assertEqual(
			retire.DROP_STATEMENTS, {doctype: f"DROP TABLE IF EXISTS `tab{doctype}`" for doctype in DOCTYPES}
		)
		self.assertEqual(retire.SETTINGS_FIELDS, FIELDS)
		self.assertEqual(retire.REDIS_KEY_ROOT, "jarvis:pcal:")
		self.assertEqual(retire.REDIS_FAMILIES, REDIS_FAMILIES)

	def test_drops_tables_before_database_writes_without_committing(self):
		db = Mock()
		db.exists.return_value = False
		db.sql.return_value = [(0,)]
		stub = SimpleNamespace(db=db, clear_cache=Mock(), clear_document_cache=Mock())
		with (
			patch.object(retire, "frappe", stub),
			patch.object(retire, "_drop_tables", return_value=0) as drop_tables,
			patch.object(retire, "_purge_redis", return_value=0),
		):
			db.attach_mock(drop_tables, "drop_tables")
			retire.execute()
		self.assertEqual(db.mock_calls[0], call.drop_tables(DOCTYPES))
		db.commit.assert_not_called()

	def test_i_unlinks_in_batches_of_500(self):
		site_root = b"test|jarvis:pcal:"
		keys = [site_root + f"active:{index}".encode() for index in range(501)]
		cache = Mock()
		cache.make_key.return_value = site_root
		cache.scan_iter.side_effect = lambda match, count: iter(
			keys if match == site_root + b"active:*" else ()
		)
		cache.unlink.side_effect = lambda *batch: len(batch)
		with patch.object(retire, "frappe", SimpleNamespace(cache=cache)):
			self.assertEqual(retire._purge_redis(), len(keys))
		self.assertEqual(cache.unlink.call_args_list, [call(*keys[:500]), call(keys[500])])

	def test_j_redis_failure_is_logged_once_and_does_not_fail_patch(self):
		cache = Mock()
		cache.make_key.side_effect = lambda key: f"test|{key}".encode()
		cache.scan_iter.side_effect = ConnectionError("private key")
		stub = SimpleNamespace(
			cache=cache, db=Mock(), clear_document_cache=Mock(), clear_cache=Mock(), log_error=Mock()
		)
		stub.db.sql.return_value = [(0,)]
		with patch.object(retire, "frappe", stub):
			retire.execute(doctypes=(), settings_doctype="R3T log test", redis_key_root="jarvis:pcal:r3tlog:")
		stub.log_error.assert_called_once()
		self.assertEqual(stub.log_error.call_args.kwargs["title"], "Payment Calendar R3: Redis purge skipped")
		self.assertNotIn("private key", stub.log_error.call_args.kwargs["message"])

	def test_j_unknown_unlink_command_falls_back_to_delete(self):
		cache = Mock()
		cache.make_key.return_value = b"test|jarvis:pcal:"
		key = b"test|jarvis:pcal:actors"
		cache.scan_iter.side_effect = lambda match, count: iter((key,) if match == key else ())
		cache.unlink.side_effect = ResponseError("unknown command 'unlink'")
		cache.delete.return_value = 1
		stub = SimpleNamespace(cache=cache, log_error=Mock())
		with patch.object(retire, "frappe", stub):
			self.assertEqual(retire._purge_redis(), 1)
		cache.unlink.assert_called_once_with(key)
		cache.delete.assert_called_once_with(key)
		stub.log_error.assert_not_called()

	def test_j_failure_inside_a_batch_keeps_the_count_and_logs_once(self):
		site_root = b"test|jarvis:pcal:"
		matches = {
			site_root + b"active:*": site_root + b"active:1",
			site_root + b"reader:*": site_root + b"reader:2",
			site_root + b"cache:*": site_root + b"cache:3",
		}
		keys = list(matches.values())
		error = ResponseError("permission denied for private key")
		for fallback in (False, True):
			with self.subTest(fallback=fallback):
				cache = Mock()
				cache.make_key.return_value = site_root
				cache.scan_iter.side_effect = lambda match, count: iter(
					(matches[match],) if match in matches else ()
				)
				cache.unlink.side_effect = [
					1,
					ResponseError("unknown command 'unlink'") if fallback else error,
				]
				cache.delete.side_effect = error
				stub = SimpleNamespace(cache=cache, log_error=Mock())
				with patch.object(retire, "frappe", stub), patch.object(retire, "REDIS_BATCH_SIZE", 1):
					self.assertEqual(retire._purge_redis(), 1)
				self.assertEqual(cache.unlink.call_args_list, [call(key) for key in keys[:2]])
				self.assertEqual(cache.delete.call_args_list, [call(keys[1])] if fallback else [])
				stub.log_error.assert_called_once()
				self.assertEqual(
					stub.log_error.call_args.kwargs["title"], "Payment Calendar R3: Redis purge skipped"
				)
				self.assertNotIn("private key", stub.log_error.call_args.kwargs["message"])

	def test_k_lock_wait_and_deadlock_each_get_one_retry(self):
		for error in (frappe.QueryTimeoutError("wait"), frappe.QueryDeadlockError("deadlock")):
			with self.subTest(error=type(error).__name__):
				self.assertEqual(self.drop_with_errors(error, None, None), 1)

	def test_k_retry_names_the_second_lock_error_even_if_restoring_fails(self):
		for error, cause in (
			(frappe.QueryTimeoutError("wait"), "lock wait timed out"),
			(frappe.QueryDeadlockError("deadlock"), "deadlock"),
		):
			with (
				self.subTest(cause=cause),
				self.assertRaisesRegex(
					RuntimeError, rf"tabJarvis Payment Calendar Cache Head after retry \({cause}\)"
				) as raised,
			):
				self.drop_with_errors(frappe.QueryTimeoutError("wait"), error, OSError("connection lost"))
			self.assertIs(raised.exception.__cause__, error)

	def test_k_unrelated_retry_error_survives_a_restore_failure(self):
		error = ValueError("DROP privilege missing")
		with self.assertRaises(ValueError) as raised:
			self.drop_with_errors(frappe.QueryDeadlockError("deadlock"), error, OSError("connection lost"))
		self.assertIs(raised.exception, error)

	def test_k_restore_failure_after_successful_drop_is_reported(self):
		with self.assertRaisesRegex(OSError, "connection lost"):
			self.drop_with_errors(frappe.QueryDeadlockError("deadlock"), None, OSError("connection lost"))

	def test_k_retry_that_finds_no_table_does_not_count_it(self):
		notes = [("Note", 1051, "Unknown table")]
		self.assertEqual(self.drop_with_errors(frappe.QueryTimeoutError("wait"), None, None, notes), 0)

	def drop_with_errors(self, first, retry, restore, notes=()):
		doctype = "Jarvis Payment Calendar Cache Head"
		drop = call("DROP TABLE IF EXISTS `tabJarvis Payment Calendar Cache Head`")
		get_settings = "SELECT @@SESSION.lock_wait_timeout, @@SESSION.sql_notes, @@SESSION.max_error_count"
		set_settings = "SET SESSION lock_wait_timeout = %s, sql_notes = %s, max_error_count = %s"
		previous_settings = (600, 0, 0)
		db = Mock()
		results = [[previous_settings], None, first, retry]
		expected_calls = [call(get_settings), call(set_settings, (60, 1, 64)), drop, drop]
		if retry is None:
			results.append(notes)
			expected_calls.append(call("SHOW WARNINGS"))
		db.sql.side_effect = [*results, restore]
		expected_calls.append(call(set_settings, previous_settings))
		stub = SimpleNamespace(
			db=db, QueryTimeoutError=frappe.QueryTimeoutError, QueryDeadlockError=frappe.QueryDeadlockError
		)
		with patch.object(retire, "frappe", stub), patch.object(retire, "sleep") as sleep:
			try:
				return retire._drop_tables((doctype,))
			finally:
				sleep.assert_called_once_with(5)
				self.assertEqual(db.sql.call_args_list, expected_calls)


class TestPatchData(TestCase):
	def setUp(self):
		require_calendar_test_site()
		self.run_id = uuid4().hex[:12]
		self.doctypes = tuple(self.scratch_doctype(doctype) for doctype in DOCTYPES)
		self.drop_statements = {
			doctype: "DROP TABLE IF EXISTS `tab" + doctype + "`" for doctype in self.doctypes
		}
		self.single = self.scratch_doctype("Jarvis Payment Calendar Single")
		self.other_single = self.scratch_doctype("Jarvis Payment Calendar Other Single")
		context = ExitStack()
		self.addCleanup(context.close)
		context.enter_context(patch.dict(frappe.conf, {"developer_mode": 0}))
		context.enter_context(patch.dict(frappe.flags, {"in_patch": True}))
		context.enter_context(patch.dict(frappe.session, {"user": "Administrator"}))
		self.addCleanup(self.clean_scratch_data)

	def test_a_and_b_two_runs_remove_all_four_records_and_tables(self):
		for doctype in self.doctypes:
			self.create_table(doctype)
			self.create_doctype(doctype)
		for tables in (4, 0):
			with patch("builtins.print") as summary:
				self.run_patch()
			summary.assert_any_call(
				f"Payment Calendar v1 retirement: {tables} tables dropped, 0 Singles rows removed, 0 Redis keys removed."
			)
			self.assert_doctypes_gone()

	def test_c_and_d_drop_a_table_without_a_record_and_accept_absent_doctypes(self):
		self.create_table(self.doctypes[0])
		self.run_patch()
		self.assert_doctypes_gone()

	def test_e_rerun_finishes_after_a_partial_drop(self):
		for doctype in self.doctypes:
			self.create_table(doctype)
			self.create_doctype(doctype)
		drop_table = retire._drop_table

		def drop_until_interrupted(doctype):
			if doctype == self.doctypes[1]:
				raise RuntimeError("interrupted")
			return drop_table(doctype)

		with (
			patch.object(retire, "_drop_table", side_effect=drop_until_interrupted),
			self.assertRaisesRegex(RuntimeError, "interrupted"),
		):
			self.run_patch()
		self.assertFalse(frappe.db.table_exists(self.doctypes[0], cached=False))
		self.assertTrue(frappe.db.table_exists(self.doctypes[1], cached=False))
		self.run_patch()
		self.assert_doctypes_gone()

	def test_f_customizations_are_removed_and_audit_rows_are_kept(self):
		removed, kept = [], []
		for index, doctype in enumerate(self.doctypes):
			self.create_doctype(doctype)
			name = f"r3t{self.run_id}_{index}"
			for kind, values in (
				("Custom Field", {"dt": doctype, "fieldname": name, "fieldtype": "Data"}),
				("Property Setter", {"doc_type": doctype, "property": "track_changes", "value": "1"}),
				("Custom DocPerm", {"parent": doctype, "role": "System Manager", "read": 1}),
				("Version", {"ref_doctype": doctype, "docname": name, "data": "{}"}),
				("Deleted Document", {"deleted_doctype": doctype, "deleted_name": name, "data": "{}"}),
			):
				self.addCleanup(frappe.db.delete, kind, {"name": name})
				frappe.get_doc({"doctype": kind, "name": name, **values}).db_insert()
				(kept if kind in ("Version", "Deleted Document") else removed).append((kind, name))
		self.run_patch()
		for kind, name in removed:
			self.assertFalse(frappe.db.exists(kind, name), (kind, name))
		for kind, name in kept:
			self.assertTrue(frappe.db.exists(kind, name), (kind, name))

	def test_g_only_the_seven_retired_fields_are_removed(self):
		self.create_doctype(self.single, single=True)
		self.create_doctype(self.other_single, single=True)
		keep = self.scratch_field("keep")
		peer_field = self.scratch_field(FIELDS[0])
		for field in (*map(self.scratch_field, FIELDS), keep):
			frappe.db.sql(
				"INSERT INTO `tabSingles` (doctype, field, value) VALUES (%s, %s, %s)",
				(self.single, field, self.run_id),
			)
		frappe.db.sql(
			"INSERT INTO `tabSingles` (doctype, field, value) VALUES (%s, %s, %s)",
			(self.other_single, peer_field, self.run_id),
		)
		with patch("builtins.print") as summary:
			self.run_patch()
		summary.assert_any_call(
			"Payment Calendar v1 retirement: 0 tables dropped, 7 Singles rows removed, 0 Redis keys removed."
		)
		remaining = frappe.db.sql("SELECT field, value FROM `tabSingles` WHERE doctype = %s", (self.single,))
		self.assertEqual(list(remaining), [(keep, self.run_id)])
		peer = frappe.db.sql("SELECT field, value FROM `tabSingles` WHERE doctype = %s", (self.other_single,))
		self.assertEqual(list(peer), [(peer_field, self.run_id)])

	def run_patch(self):
		# Match the transaction boundaries in Frappe's patch handler.
		frappe.db.commit()
		with patch.object(retire, "DROP_STATEMENTS", self.drop_statements):
			retire.execute(
				doctypes=tuple(map(self.scratch_doctype, retire.DOCTYPES)),
				settings_doctype=self.single,
				settings_fields=tuple(map(self.scratch_field, retire.SETTINGS_FIELDS)),
				redis_key_root=f"jarvis:pcal:r3t{self.run_id}:",
			)
		frappe.db.commit()

	def scratch_doctype(self, doctype):
		return f"R3T {self.run_id} {doctype.removeprefix('Jarvis Payment Calendar ')}"

	def scratch_field(self, field):
		return f"r3t{self.run_id}_{field}"

	def create_table(self, doctype):
		frappe.db.sql_ddl("CREATE TABLE `tab" + doctype + "` (name VARCHAR(140) PRIMARY KEY)")

	def create_doctype(self, doctype, *, single=False):
		frappe.db.sql(
			"INSERT INTO `tabDocType` (name, module, custom, issingle, owner, modified_by, docstatus, creation, modified)"
			" VALUES (%s, 'Jarvis', 0, %s, 'Administrator', 'Administrator', 0, NOW(), NOW())",
			(doctype, int(single)),
		)

	def assert_doctypes_gone(self):
		for doctype in self.doctypes:
			self.assertFalse(frappe.db.exists("DocType", doctype), doctype)
			self.assertFalse(frappe.db.table_exists(doctype, cached=False), doctype)

	def clean_scratch_data(self):
		singles = (self.single, self.other_single)
		frappe.db.delete("Singles", {"doctype": ("in", singles)})
		frappe.db.delete("DocType", {"name": ("in", (*self.doctypes, *singles))})
		frappe.db.delete(
			"Deleted Document", {"deleted_doctype": "DocType", "deleted_name": ("in", self.doctypes)}
		)
		frappe.db.commit()
		for statement in self.drop_statements.values():
			frappe.db.sql(statement)


class TestPatchRedis(TestCase):
	def test_h_and_i_purge_only_the_v1_site_keys_using_scan(self):
		require_calendar_test_site()
		cache = frappe.cache
		root = f"jarvis:pcal:r3t{uuid4().hex[:12]}:"
		site_root = cache.make_key(root)
		retired = [
			cache.make_key(root + suffix)
			for suffix in (
				"actors",
				"active:1",
				"index:1",
				"reader:slot:1",
				"cache:alerting:1",
				"shadow:lease",
				"a" * 32 + ":status:1",
			)
		]
		kept = [
			cache.make_key(root + suffix)
			for suffix in (
				"permission_breaker:1",
				"errlog:1",
				"site:day:1",
				"srcdefs:1",
				"pcal2:1",
				"jpcal2:1",
				"a" * 31 + ":status:1",
				"a" * 33 + ":status:1",
				"g" * 32 + ":status:1",
				"actors:1",
			)
		]
		kept.append(root.encode() + b"cache:slot:1")  # The bench-wide slot has no site prefix.
		kept.append(b"r3t-peer|" + root.encode() + b"actors")
		self.addCleanup(cache.delete, *retired, *kept)
		for key in retired + kept:
			cache.set(key, b"seeded", ex=600)

		patterns = [site_root + family.encode() for family in REDIS_FAMILIES]

		def scan_scratch(*, match, count):
			self.assertIn(match, patterns)
			return cache.scan_iter(match=match, count=count)

		spy = Mock(wraps=cache)
		spy.scan_iter.side_effect = scan_scratch
		for method in ("keys", "get_keys", "delete_keys"):
			getattr(spy, method).side_effect = AssertionError(f"Unexpected Redis call: {method}")
		with patch.object(retire, "frappe", SimpleNamespace(cache=spy)):
			for expected in (len(retired), 0):
				self.assertEqual(retire._purge_redis(root, retire.REDIS_FAMILIES), expected)
				for key in retired:
					self.assertIsNone(cache.get(key), key)
				for key in kept:
					self.assertEqual(cache.get(key), b"seeded", key)
		self.assertEqual(
			spy.scan_iter.call_args_list, [call(match=pattern, count=500) for pattern in patterns] * 2
		)
		spy.keys.assert_not_called()
		spy.get_keys.assert_not_called()
		spy.delete_keys.assert_not_called()
