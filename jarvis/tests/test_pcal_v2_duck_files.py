# PLAN-QUESTION: D2 owns gate.stopped. D1 checks the same fresh stop key before a native import.
# PLAN-QUESTION: BackupGenerator starts tar. Intercept the command to verify its input paths in process.
# PLAN-QUESTION: Keep tmp if unrelated entries prevent removal of its parent, so cleanup can run again.
"""R1c-AC60. Use isolated files on the disposable calendar test site."""

import os
import re
import shlex
import stat
from contextvars import Context
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import call, patch

import frappe

from jarvis.payment_calendar.duck import constants, files, lock
from jarvis.payment_calendar.open_index.lock import LockLost, WriterBusy
from jarvis.tests.payment_calendar_fixtures import is_calendar_test_site
from jarvis.tests.test_pcal_v2_duck_proofs_spill import RETRY_ROWS, WINDOW_QUERY, _create_spill_input


class TestDuckFiles(TestCase):
	def setUp(self):
		self.assertTrue(is_calendar_test_site(), "DuckDB files require the disposable local or CI test site")
		self.site_path = frappe.get_site_path
		root = Path(self.site_path("private", constants.DIR_NAME))
		root.mkdir(mode=0o700, exist_ok=True)
		area = TemporaryDirectory(prefix="_JPC2_", dir=root)
		self.addCleanup(area.cleanup)
		self.root = Path(area.name).resolve() / constants.DIR_NAME
		self.tmp = self.root / constants.TMP_DIR
		site_paths = patch.object(frappe, "get_site_path", side_effect=self._get_site_path)
		site_paths.start()
		self.addCleanup(site_paths.stop)

	def test_dir_and_tmp_0700_not_link_owner_checked(self):
		self.assertEqual(files.directory().resolve(), self.root)
		for path in (self.root, self.tmp):
			self.assertEqual(stat.S_IMODE(path.lstat().st_mode), 0o700)
			path.chmod(0o750)
			with self.assertRaises(files.UnsafePath):
				files.directory()
			path.chmod(0o700)
		with patch.object(os, "geteuid", return_value=os.geteuid() + 1):
			with self.assertRaises(files.UnsafePath):
				files.existing_directory()
		target = self.root.with_name("outside")
		target.mkdir(mode=0o700)
		self.tmp.rmdir()
		self.tmp.symlink_to(target, target_is_directory=True)
		with self.assertRaises(files.UnsafePath):
			files.directory()
		self.tmp.unlink()
		self.root.rmdir()
		self.root.symlink_to(target, target_is_directory=True)
		with self.assertRaises(files.UnsafePath):
			files.existing_directory()

	def test_existing_directory_never_creates(self):
		self.assertIsNone(files.existing_directory())
		self.assertFalse(self.root.exists())
		self.root.mkdir(mode=0o700)
		self.assertIsNone(files.existing_directory())
		self.assertFalse(self.tmp.exists())
		self.assertEqual(files.directory(), self.root)
		self.assertEqual(stat.S_IMODE(self.tmp.lstat().st_mode), 0o700)

	def test_db_files_0600(self):
		with patch.object(type(self.root), "chmod", autospec=True, side_effect=Path.chmod) as chmod:
			name = self._create()
			dst = files.new_name()
			with lock.duck_lock(dst):
				files.copy(name, dst)
		self.assertEqual(chmod.call_args_list, [call(self.root / name, 0o600), call(self.root / dst, 0o600)])
		for file in (name, dst):
			self.assertEqual(stat.S_IMODE((self.root / file).lstat().st_mode), 0o600)
		self.assertEqual(files.size(dst), files.size(name))

	def test_name_regex_and_realpath_refused(self):
		name = files.new_name()
		self.assertRegex(name, constants.NAME_RE)
		candidate = files.directory() / name
		outside = self.root.parent / "outside.duckdb"
		outside.touch()
		candidate.symlink_to(outside)
		for unsafe in ("../x.duckdb", "A" * 32 + ".duckdb", name):
			with self.subTest(name=unsafe), self.assertRaises(files.UnsafePath):
				files.path_of(unsafe)
		candidate.unlink()
		candidate.touch()
		resolve = Path.resolve

		def resolve_outside(path, *args, **kwargs):
			return outside if path == candidate else resolve(path, *args, **kwargs)

		with patch.object(type(candidate), "resolve", resolve_outside):
			with self.assertRaises(files.UnsafePath):
				files.path_of(name)

	def test_family_deletes_real_wal_and_partial_copy(self):
		import duckdb

		name = files.new_name()
		base = files.directory() / name
		with lock.duck_lock(name):
			with duckdb.connect(str(base), config={"threads": 1}) as conn:
				conn.execute("SET wal_autocheckpoint = '1TB'")
				conn.execute("PRAGMA disable_checkpoint_on_shutdown")
				conn.execute("CREATE TABLE sample AS SELECT 1 AS n")
			wal, partial = Path(f"{base}.wal"), Path(f"{base}.tmp")
			self.assertGreater(wal.stat().st_size, 0)
			partial.write_bytes(b"partial")
			self.assertEqual(files.family(name), [base, wal, partial])
			files.delete_family(name)
			files.delete_family(name)
			self.assertTrue(all(not path.exists() for path in (base, wal, partial)))

			base.touch()
			outside = self.root.parent / "other"
			outside.write_bytes(b"keep")
			wal.symlink_to(outside)
			with self.assertRaises(files.UnsafePath):
				files.delete_family(name)
			self.assertTrue(base.exists())
			self.assertTrue(wal.is_symlink())
			self.assertEqual(outside.read_bytes(), b"keep")

	def test_connect_refuses_absent_file(self):
		name = files.new_name()
		with lock.duck_lock(name):
			for writer in (True, False):
				with self.subTest(writer=writer), self.assertRaises(files.MissingFile):
					with files.connect(name, writer=writer):
						self.fail("Missing file opened")
		self.assertFalse(self.root.exists())

	def test_missing_spill_directory_is_unreadable_until_a_writer_repairs_it(self):
		name = self._create()
		self.tmp.rmdir()
		with self.assertRaises(files.MissingFile), files.connect(name, writer=False):
			self.fail("Read opened without a spill directory")
		self.assertFalse(self.tmp.exists())
		with lock.duck_lock(name), files.connect(name, writer=True) as conn:
			self.assertEqual(conn.execute("SELECT 1").fetchone(), (1,))
		self.assertEqual(stat.S_IMODE(self.tmp.lstat().st_mode), 0o700)

	def test_connect_set_order_enforced(self):
		import duckdb

		name = self._create()
		with patch.object(duckdb, "connect", wraps=duckdb.connect) as native:
			with files.connect(name, writer=False) as conn:
				self.assertEqual(
					conn.execute(
						"""
						SELECT current_setting('enable_external_access'), current_setting('lock_configuration'),
							current_setting('max_temp_directory_size'), current_setting('autoload_known_extensions'),
							current_setting('autoinstall_known_extensions'), current_setting('allow_community_extensions'),
							current_setting('preserve_insertion_order')
						"""
					).fetchone(),
					(False, True, "256.0 MiB", False, False, False, False),
				)
			self.assertTrue(native.call_args.kwargs["read_only"])
			self.assertEqual(
				set(native.call_args.kwargs["config"]),
				{
					"temp_directory",
					"memory_limit",
					"threads",
					"autoload_known_extensions",
					"autoinstall_known_extensions",
					"allow_community_extensions",
					"preserve_insertion_order",
				},
			)

		with (
			patch.object(files, "WEB", {"memory_limit": "64MB", "threads": 1}),
			patch.object(files, "WEB_MAX_TEMP", "1MB"),
			files.connect(name, writer=False) as conn,
		):
			_create_spill_input(conn, RETRY_ROWS)
			with self.assertRaisesRegex(duckdb.OutOfMemoryException, "max_temp_directory_size"):
				conn.execute(WINDOW_QUERY).fetchone()

	def test_connect_own_tmp_dir_removed_in_finally(self):
		first, second = self._create(), self._create()
		with files.connect(first, writer=False) as conn:
			first_tmp = self._spill_path(conn)
			self.assertEqual(stat.S_IMODE(first_tmp.lstat().st_mode), 0o700)
			with self.assertRaisesRegex(RuntimeError, "^test failure$"):
				with files.connect(second, writer=False) as other:
					second_tmp = self._spill_path(other)
					self.assertNotEqual(first_tmp, second_tmp)
					self.assertTrue(second_tmp.is_dir())
					raise RuntimeError("test failure")
			self.assertTrue(first_tmp.is_dir())
			self.assertFalse(second_tmp.exists())
		self.assertFalse(first_tmp.exists())

		import duckdb

		with patch.object(duckdb, "connect", side_effect=RuntimeError("test open failure")):
			with self.assertRaisesRegex(RuntimeError, "^test open failure$"):
				with files.connect(first, writer=False):
					self.fail("Connection opened")
		self.assertEqual(list(self.tmp.iterdir()), [])

	def test_reap_tmp_skips_young_and_links(self):
		files.directory()
		old = time() - 3_600
		young = self._spill_folder(1)
		stale = self._spill_folder(2)
		stale_file = stale / "duckdb_temp"
		stale_file.touch()
		os.utime(stale_file, (old, old))
		os.utime(stale, (old, old))
		recent_file = self._spill_folder(3)
		(recent_file / "recent").touch()
		os.utime(recent_file, (old, old))
		link = self.tmp / ("1-" + "0" * 16)
		link.symlink_to(stale, target_is_directory=True)
		contains_link = self._spill_folder(4)
		(contains_link / "link").symlink_to(young)
		os.utime(contains_link / "link", (old, old), follow_symlinks=False)
		os.utime(contains_link, (old, old))

		files.reap_tmp(timedelta(minutes=30))
		self.assertFalse(stale.exists())
		self.assertTrue(young.is_dir())
		self.assertTrue(recent_file.is_dir())
		self.assertTrue(contains_link.is_dir())
		self.assertTrue(link.is_symlink())

	def test_create_writes_meta_dirty(self):
		wm = datetime(2026, 12, 6, 12, 30)
		name = self._create({"wm": wm, "p": 0, "state": "clean", "build_cursor": None})
		self.assertRegex(files.format_id(), rf"^{re.escape(constants.DUCK_FORMAT_BASE)}-\d+\.\d+$")
		with files.connect(name, writer=False) as conn:
			self.assertEqual(
				files.read_meta(conn),
				{"wm": "2026-12-06T12:30:00.000000", "p": "0", "state": "dirty", "build_cursor": None},
			)
		with lock.duck_lock(name), self.assertRaises(FileExistsError):
			files.create(name, {"state": "clean"})
		with files.connect(name, writer=False) as conn:
			self.assertEqual(files.read_meta(conn)["state"], "dirty")

	def test_file_record_to_duck_path_refused(self):
		from frappe import app
		from werkzeug.test import Client

		name = files.new_name()
		path = Path(self.site_path("private", constants.DIR_NAME, name))
		path.touch(exist_ok=False)
		self.addCleanup(path.unlink, missing_ok=True)
		url = f"/private/{constants.DIR_NAME}/{name}"

		def get():
			with Client(app.application).get(url, buffered=True) as response:
				return response.status_code

		with (
			patch.object(frappe, "get_site_path", self.site_path),
			patch.multiple(app, _site=frappe.local.site, _sites_path=str(Path(self.site_path()).parent)),
		):
			record = frappe.get_doc({"doctype": "File", "is_private": 1, "file_name": name, "file_url": url})
			with self.assertRaises(frappe.ValidationError):
				record.validate_file_path()
			self.assertIn(Context().run(get), {403, 404})

	def test_backup_with_files_excludes_dir(self):
		from frappe.utils.backups import BackupGenerator

		marker = files.directory() / files.new_name()
		marker.touch()
		with (
			patch.object(BackupGenerator, "setup_backup_tables"),
			patch.object(frappe.utils, "execute_in_shell") as shell,
		):
			backup = BackupGenerator(
				"test",
				"test",
				"",
				backup_path_files=str(self.root.parent / "public.tar"),
				backup_path_private_files=str(self.root.parent / "private.tar"),
			)
			backup.backup_files()
		sources = [Path(shlex.split(call.args[0])[-1]).resolve() for call in shell.call_args_list]
		self.assertEqual(
			sources, [Path(self.site_path(folder, "files")).resolve() for folder in ("public", "private")]
		)
		self.assertTrue(all(not marker.is_relative_to(source) for source in sources))

	def test_config_locked_external_access_off(self):
		import duckdb

		name = self._create()
		csv = self.root / "sample.csv"
		csv.write_text("value\n1\n", encoding="utf-8")
		with files.connect(name, writer=False) as conn:
			with self.assertRaises(duckdb.InvalidInputException):
				conn.execute("SET memory_limit = '1GB'")
			with self.assertRaises(duckdb.PermissionException):
				conn.execute("SELECT * FROM read_csv(?)", [str(csv)])

	def test_decimal_38_9_roundtrip(self):
		name = self._create()
		amount = Decimal("123456789.123456789")
		with lock.duck_lock(name), files.connect(name, writer=True) as conn:
			conn.execute("INSERT INTO posting (n, g, t) VALUES (?, ?, ?)", [amount] * 3)
			conn.execute("INSERT INTO due (n, g, t) VALUES (?, ?, ?)", [-amount] * 3)
			conn.execute("BEGIN")
			files.write_meta(conn, {"p": 3})
			conn.execute("ROLLBACK")
			self.assertIsNone(files.read_meta(conn).get("p"))
		with files.connect(name, writer=False) as conn:
			posting = conn.execute("SELECT n, g, t, typeof(n) FROM posting").fetchone()
			due = conn.execute("SELECT n, g, t, typeof(n) FROM due").fetchone()
			self.assertIsInstance(posting[0], Decimal)
			self.assertEqual(posting, (amount, amount, amount, "DECIMAL(38,9)"))
			self.assertEqual(due, (-amount, -amount, -amount, "DECIMAL(38,9)"))

	def test_classify_messages(self):
		import duckdb

		for error, expected in (
			(duckdb.IOException("Could not set lock on file"), "lock"),
			(duckdb.IOException("not a valid DuckDB database"), "unreadable"),
			(duckdb.IOException("Could not read enough bytes"), "unreadable"),
			(duckdb.IOException("empty file is not a valid DuckDB database"), "unreadable"),
			(duckdb.IOException("Cannot open database"), "unreadable"),
			(files.MissingFile(), "unreadable"),
			(duckdb.InterruptException("interrupted"), "interrupt"),
			(duckdb.ConnectionException("another error"), "query"),
			(duckdb.OutOfMemoryException("out of memory"), "query"),
		):
			with self.subTest(error=str(error)):
				self.assertEqual(files.classify(error), expected)
		name = self._create()
		with files.connect(name, writer=False):
			with self.assertRaisesRegex(duckdb.ConnectionException, "different configuration") as error:
				with duckdb.connect(str(self.root / name), read_only=True, config={"threads": 1}):
					self.fail("Second open used the same configuration")
			self.assertEqual(files.classify(error.exception), "lock")

	def test_concurrent_reads_share_spill_and_keep_settings_locked(self):
		import duckdb

		name = self._create()
		with files.connect(name, writer=False) as first:
			spill = self._spill_path(first)
			with files.connect(name, writer=False) as second:
				self.assertEqual(self._spill_path(second), spill)
				self.assertEqual(second.execute("SELECT 1").fetchone(), (1,))
				with self.assertRaises(duckdb.InvalidInputException):
					second.execute("SET memory_limit = '1GB'")
			files.reap_tmp(0)
			self.assertTrue(spill.is_dir())
			self.assertEqual(first.execute("SELECT 1").fetchone(), (1,))
		self.assertFalse(spill.exists())

	def test_free_ok_per_company_bytes(self):
		files.directory()
		free = constants.MIN_FREE_BYTES + constants.SPILL_RESERVE_BYTES
		with (
			patch.dict(files._free_by_volume, clear=True),
			patch.object(os, "statvfs", return_value=SimpleNamespace(f_bavail=free, f_frsize=1)) as usage,
		):
			self.assertTrue(files.free_ok(constants.MIN_FREE_BYTES // 2))
			self.assertFalse(files.free_ok(constants.MIN_FREE_BYTES // 2 + 1))
			self.assertFalse(files.free_ok(0, extra=constants.MIN_FREE_BYTES + 1))
		usage.assert_called_once()

	def test_duck_lock_per_file(self):
		name = self._create()
		other_name = files.new_name()
		for operation, args in (
			(files.create, (other_name, {})),
			(files.copy, (name, other_name)),
			(files.delete_family, (name,)),
		):
			with self.assertRaises(LockLost):
				operation(*args)
		with self.assertRaises(LockLost):
			with files.connect(name, writer=True):
				self.fail("Writer opened without the lock")
		with lock.duck_lock(name) as held:
			self.assertRegex(held.name, r"^jpcal2_duck_[0-9a-f]{40}$")
			with self.assertRaises(WriterBusy), lock.duck_lock(name):
				self.fail("The same name got a second lock")
			with lock.duck_lock(other_name) as other:
				self.assertNotEqual(held.name, other.name)
				other.assert_held()
			with files.connect(name, writer=True):
				pass
		with lock.duck_lock(name):
			pass

	def test_after_uninstall_dry_run_keeps_files(self):
		name = self._create()
		with patch.object(frappe, "get_installed_apps", return_value=["frappe", "jarvis"]):
			files.remove_all_after_uninstall()
		self.assertTrue((self.root / name).is_file())

	def test_after_uninstall_deletes_only_name_re(self):
		name = self._create()
		foreign = self.root / "keep.duckdb"
		foreign.touch()
		link = self.root / files.new_name()
		link.symlink_to(foreign)
		old_tmp = self._spill_folder(1)
		(old_tmp / "spill").touch()
		with patch.object(frappe, "get_installed_apps", return_value=["frappe"]):
			files.remove_all_after_uninstall()
			self.assertFalse((self.root / name).exists())
			self.assertFalse(old_tmp.exists())
			self.assertTrue(foreign.exists())
			self.assertTrue(link.is_symlink())
			link.unlink()
			foreign.unlink()
			files.remove_all_after_uninstall()
			self.assertFalse(self.root.exists())

	def test_after_uninstall_logs_unsafe_directory_without_path(self):
		self.root.mkdir(mode=0o700)
		self.root.chmod(0o750)
		with (
			patch.object(frappe, "get_installed_apps", return_value=["frappe"]),
			patch.object(frappe, "logger") as logger,
		):
			files.remove_all_after_uninstall()
		logger.return_value.warning.assert_called_once_with(
			"DuckDB uninstall cleanup failed class=%s", "UnsafePath"
		)
		self.assertTrue(self.root.is_dir())

	def test_after_uninstall_continues_after_unlink_error(self):
		first, second = sorted((self._create(), self._create()))
		unlink = Path.unlink

		def refuse_one(path, *args, **kwargs):
			if path == self.root / first:
				raise PermissionError("private path")
			return unlink(path, *args, **kwargs)

		with (
			patch.object(frappe, "get_installed_apps", return_value=["frappe"]),
			patch.object(frappe, "logger") as logger,
			patch.object(Path, "unlink", refuse_one),
		):
			files.remove_all_after_uninstall()
		logger.return_value.warning.assert_called_once_with(
			"DuckDB uninstall cleanup failed class=%s", "PermissionError"
		)
		self.assertTrue((self.root / first).is_file())
		self.assertFalse((self.root / second).exists())

	def test_after_uninstall_deletes_sidecar_without_base_or_spill_directory(self):
		self.root.mkdir(mode=0o700)
		partial = self.root / f"{files.new_name()}.tmp"
		partial.touch()
		with patch.object(frappe, "get_installed_apps", return_value=["frappe"]):
			files.remove_all_after_uninstall()
		self.assertFalse(partial.exists())
		self.assertFalse(self.root.exists())

	def _create(self, meta=None):
		name = files.new_name()
		with lock.duck_lock(name):
			files.create(name, meta or {})
		return name

	def _get_site_path(self, *parts):
		if parts[:2] == ("private", constants.DIR_NAME):
			return str(self.root.joinpath(*parts[2:]))
		return self.site_path(*parts)

	def _spill_folder(self, index):
		path = self.tmp / f"1-{index:016x}"
		path.mkdir(mode=0o700)
		return path

	def _spill_path(self, conn):
		path = Path(conn.execute("SELECT current_setting('temp_directory')").fetchone()[0])
		self.assertEqual(path.parent, self.tmp)
		self.assertTrue(re.fullmatch(constants.TMP_RE, path.name))
		return path
