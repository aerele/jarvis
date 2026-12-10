# PLAN-QUESTION: D4 adds changes.py after D2. D4 can re-export the Deleted Document column rule from gate.
# PLAN-QUESTION: R1b format helpers can load whole metadata and defaults on a miss. Use bounded reads
# for a metered identity and check its fingerprint and precision against the R1b helpers.
"""R1c-AC61 and AC-K4. Gate checks use the live path on a miss."""

import builtins
import importlib.util
import json
import os
import subprocess
import sys
from collections import defaultdict
from contextlib import ExitStack, contextmanager
from contextvars import Context
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4

import frappe
from frappe.installer import update_site_config
from frappe.utils.redis_wrapper import RedisWrapper
from redis.exceptions import ConnectionError

from jarvis.payment_calendar import read_log
from jarvis.payment_calendar.duck import files, gate
from jarvis.payment_calendar.duck.constants import (
	DISABLE_KEY,
	FLIP_STALL_TURNS,
	MIN_FRAPPE,
	NETWORK_FS_PREFIXES,
	UNCOUNTED_READS_MAX,
	UNREADABLE_CACHE_S,
)
from jarvis.payment_calendar.duck.meter import RowMeter
from jarvis.payment_calendar.open_index import jobs, keys, metrics
from jarvis.payment_calendar.open_index.state import IndexState
from jarvis.payment_calendar.v2 import formats, snapshot
from jarvis.tests._frappe_local import patch_local
from jarvis.tests.payment_calendar_fixtures import is_calendar_test_site
from jarvis.tests.payment_calendar_test_keys import use_test_key

NOW = datetime(2026, 12, 6, 12)
COMPANY = "_JPC2_gate"
HOST = "pcal-gate-reader"
NONCE = "a" * 32
NOT_OK = (False, "site_not_ok")
DISABLED = (False, "disabled")


class TestDuckSiteConfig(TestCase):
	def setUp(self):
		gate.clear()
		self.addCleanup(gate.clear)
		stack = ExitStack()
		self.addCleanup(stack.close)
		bench = Path(stack.enter_context(TemporaryDirectory(prefix="_JPC2_gate_")))
		(bench / "config").mkdir()
		self.sites = bench / "sites"
		self.sites.mkdir()
		(self.sites / "apps.txt").write_text("frappe\n")
		self.common = self.sites / "common_site_config.json"
		self.common.write_text("{}")
		self.site = "test_jarvis"
		self.site_config = self._make_site(self.site, "pcal_gate_a")
		stack.enter_context(patch.dict(os.environ, {"FRAPPE_BENCH_ROOT": str(bench)}))
		self.writer = self._site_context(self.site)

	def test_disabled_no_duckdb_import(self):
		self._set_stop_key(self.site_config, 1)
		script = """
import sys
from unittest.mock import patch

import frappe

with patch.object(frappe, "setup_module_map"):
    frappe.init(sys.argv[1], sites_path=sys.argv[2])
assert "duckdb" not in sys.modules
from jarvis.payment_calendar.duck import gate
assert gate.stopped() is True
assert gate.site_ok() == (False, "disabled")
assert gate.site_ok(write=True) == (False, "disabled")
assert "duckdb" not in sys.modules
"""
		root = Path(__file__).resolve().parents[2]
		environment = dict(os.environ)
		environment["PYTHONPATH"] = os.pathsep.join(filter(None, (str(root), environment.get("PYTHONPATH"))))
		child = subprocess.run(
			[sys.executable, "-c", script, self.site, str(self.sites)],
			env=environment,
			cwd=self.sites,
			capture_output=True,
			text=True,
			timeout=10,
			check=False,
		)
		self.assertEqual(child.returncode, 0, child.stderr)

	def test_stop_key_takes_effect_on_next_call_without_clear(self):
		reader = self._site_context(self.site)
		with _site_checks():
			self.assertTrue(reader.run(gate.site_ok)[0])
			self._set_stop_key(self.site_config, 1)
			self.assertTrue(reader.run(gate.stopped))
			self.assertEqual(reader.run(gate.site_ok), DISABLED)
			self._set_stop_key(self.site_config, 0)
			self.assertFalse(reader.run(gate.stopped))
			self.assertTrue(reader.run(gate.site_ok)[0])

	def test_bench_wide_stop_key(self):
		reader = self._site_context(self.site)
		self._set_stop_key(self.common, 1)
		self.assertTrue(reader.run(gate.stopped))
		self.assertEqual(reader.run(gate.site_ok), DISABLED)

	def test_cache_per_site(self):
		other = "pcal-gate-b.test"
		self._make_site(other, "pcal_gate_b")
		first, second = self._site_context(self.site), self._site_context(other)
		with _site_checks() as checks:
			checks.return_value = True
			self.assertTrue(first.run(gate.site_ok)[0])
			checks.return_value = False
			self.assertTrue(first.run(gate.site_ok)[0])
			self.assertEqual(second.run(gate.site_ok), NOT_OK)
			self.assertTrue(first.run(gate.site_ok)[0])
		self.assertEqual(checks.call_count, 2)

	def test_host_split_flag_site_scoped_two_sites(self):
		other = "pcal-gate-b.test"
		self._make_site(other, "pcal_gate_b")
		first, second = self._site_context(self.site), self._site_context(other)
		first_key = first.run(gate.host_split_key, HOST)
		self.assertEqual(first_key, ("pcal_gate_a|jpcal2:duck_host_split:" + HOST).encode())
		row = _ready_pair()
		with _usable_checks({first_key: b"1"}):
			self.assertEqual(first.run(_usable, row), gate.Usable(False, "unreadable", None))
			self.assertTrue(second.run(_usable, row).ok)

	def _make_site(self, name, db_name):
		path = self.sites / name
		(path / "locks").mkdir(parents=True)
		(path / "private").mkdir()
		config = path / "site_config.json"
		config.write_text(json.dumps({"db_name": db_name, "db_type": "mariadb"}))
		return config

	def _site_context(self, site):
		context = Context()
		with patch.object(frappe, "setup_module_map"):
			context.run(frappe.init, site, sites_path=str(self.sites))
		context.run(setattr, frappe.local, "db", Mock())
		self.addCleanup(context.run, frappe.destroy)
		return context

	def _set_stop_key(self, path, value):
		previous = json.loads(path.read_text()).get(DISABLE_KEY, "None")
		self.addCleanup(self._update_stop_key, path, previous)
		self._update_stop_key(path, value)

	def _update_stop_key(self, path, value):
		self.writer.run(update_site_config, DISABLE_KEY, value, validate=False, site_config_path=str(path))


class TestDuckGate(TestCase):
	def setUp(self):
		use_test_key(self)
		gate.clear()
		self.addCleanup(gate.clear)
		stack = ExitStack()
		self.addCleanup(stack.close)
		stack.enter_context(patch.object(frappe, "get_site_config", return_value={}))
		self.alert = stack.enter_context(patch.object(metrics, "queue_alert"))
		self.enqueue = stack.enter_context(patch.object(frappe, "enqueue"))
		self.db = stack.enter_context(patch.object(frappe, "db", new=Mock()))
		stack.enter_context(patch_local("request_cache", defaultdict(dict)))

	def test_write_gate_repairs_missing_spill_directory(self):
		with TemporaryDirectory(prefix="_JPC2_gate_") as folder:
			private = Path(folder)
			root = private / "jarvis_pcal"
			root.mkdir(mode=0o700)
			with (
				patch.object(
					frappe, "get_site_path", side_effect=lambda *parts: private.joinpath(*parts[1:])
				),
				patch.object(gate, "_filesystem_type", return_value="ext4"),
				patch.object(snapshot, "isolation_ok", return_value=True),
				patch.object(files, "free_ok", return_value=True),
			):
				self.assertEqual(gate.site_ok(), (True, None))
				self.assertFalse((root / "tmp").exists())
				self.assertEqual(gate.site_ok(write=True), (True, None))
				self.assertEqual((root / "tmp").stat().st_mode & 0o777, 0o700)

	def test_site_failure_logs_each_cause_once(self):
		with (
			_site_checks(),
			patch.object(metrics, "metrics_line") as log,
			patch.object(read_log, "_first_in_window", side_effect=(b"first", False, b"second")) as claim,
			patch.object(frappe, "__version__", "15.0.0"),
		):
			for _ in range(2):
				self.assertEqual(gate.site_ok(), NOT_OK)
			with patch.object(gate, "_filesystem_type", return_value="nfs"):
				gate.clear()
				version = ".".join(map(str, MIN_FRAPPE["16"]))
				with patch.object(frappe, "__version__", version):
					self.assertEqual(gate.site_ok(), NOT_OK)
		self.assertEqual(claim.call_count, 3)
		self.assertEqual(
			[entry.kwargs["cause"] for entry in log.call_args_list],
			["frappe_unsupported", "network_filesystem"],
		)

	def test_metered_identity_reuses_sql_for_request_and_token(self):
		self.db.sql.return_value = [("1",)]
		row = IndexState(cache_token="token")
		first, second, third = RowMeter(100), RowMeter(100), RowMeter(100)
		with patch.object(files, "format_id", return_value="format"):
			identity = gate.identity(COMPANY, row, first)
			reads = self.db.sql.call_count
			self.assertGreater(reads, 0)
			self.assertEqual(gate.identity(COMPANY, row, second), identity)
			self.assertEqual(self.db.sql.call_count, reads)
			self.assertEqual((first.spent, second.spent), (reads, 0))
			self.assertEqual(gate.identity(COMPANY, IndexState(cache_token="next"), third).token, "next")
			self.assertEqual(self.db.sql.call_count, 2 * reads)
			self.assertEqual(third.spent, reads)
			frappe.local.request_cache.clear()
			self.assertEqual(gate.identity(COMPANY, row, RowMeter(100)), identity)
			self.assertEqual(self.db.sql.call_count, 3 * reads)

	def test_import_error_of_native_module_live(self):
		for error in (ImportError, OSError):
			with (
				self.subTest(error=error),
				_site_checks(),
				patch.object(importlib.util, "find_spec", return_value=object()),
			):
				gate.clear()
				with patch.object(builtins, "__import__", side_effect=_reject_duckdb(error)) as native:
					self.assertEqual(gate.site_ok(), NOT_OK)
				self.assertIn("duckdb", [entry.args[0] for entry in native.call_args_list])
		self.db.get_column_index.assert_not_called()
		self.alert.assert_called_once_with("duck_read_error", "", "duck_site_check")

	def test_old_frappe_live(self):
		for version in ("15.114.99", "16.26.99", "17.0.0"):
			with self.subTest(version=version), patch.object(frappe, "__version__", version):
				gate.clear()
				self.assertEqual(gate.site_ok(), NOT_OK)
		self.db.get_column_index.assert_not_called()

	def test_missing_frappe_duckdb_wrapper_live(self):
		with TemporaryDirectory(prefix="_JPC2_gate_") as folder:
			with patch.object(frappe, "__file__", str(Path(folder) / "__init__.py")):
				self.assertEqual(gate.site_ok(), NOT_OK)
		self.db.get_column_index.assert_not_called()

	def test_network_mount_live(self):
		with TemporaryDirectory(prefix="_JPC2_gate_") as folder:
			root = Path(folder)
			mounts = root / "mounts"
			private_dir = root / "site private"
			mount = str(private_dir.resolve()).replace(" ", r"\040")
			with (
				patch.object(gate, "_MOUNTS", mounts),
				patch.object(files, "existing_directory", return_value=None),
				patch.object(frappe, "get_site_path", return_value=str(private_dir)),
				patch.object(files, "directory") as create,
				patch.object(snapshot, "isolation_ok", return_value=True),
			):
				for prefix in (*NETWORK_FS_PREFIXES, "ext4"):
					with self.subTest(prefix=prefix):
						mounts.write_text(f"remote {mount} {prefix} rw 0 0\nroot / ext4 rw 0 0\n")
						gate.clear()
						self.assertEqual(gate.site_ok()[0], prefix == "ext4")
				create.assert_not_called()
				self.assertFalse(private_dir.exists())

	def test_low_disk_live_alert(self):
		with _site_checks(), patch.object(files, "free_ok", return_value=False) as free_ok:
			self.assertTrue(gate.site_ok()[0])
			free_ok.assert_not_called()
			self.assertEqual(gate.site_ok(write=True), NOT_OK)
			free_ok.assert_called_once_with(0)
		self.alert.assert_called_once_with("duck_low_disk", "", "duck_site_disk")

		self.alert.reset_mock()
		with _usable_checks(free_ok=False) as space:
			self.assertEqual(
				_usable(_ready_pair()),
				gate.Usable(False, "site_not_ok", gate.Action("alert", "duck_low_disk")),
			)
		space.assert_called_once_with(1024)
		self.alert.assert_not_called()

	def test_not_repeatable_read_live(self):
		with _site_checks() as isolation:
			isolation.return_value = False
			self.assertEqual(gate.site_ok(), NOT_OK)
		isolation.assert_called_once_with()

	def test_deleted_document_index_missing_live_alert(self):
		for major, column in (("15", "modified"), ("16", "creation")):
			version = ".".join(map(str, MIN_FRAPPE[major]))
			with self.subTest(major=major), patch.object(frappe, "__version__", version), _site_checks():
				gate.clear()
				self.db.get_column_index.reset_mock(return_value=True)
				self.db.get_column_index.return_value = None
				self.alert.reset_mock()
				self.assertEqual(gate.site_ok(), NOT_OK)
				self.db.get_column_index.assert_called_once_with("tabDeleted Document", column)
				self.alert.assert_called_once_with(
					"index_missing", "", f"doctype=Deleted Document column={column}"
				)

	def test_unsafe_path_site_not_ok_alert_no_restore(self):
		for error in (files.UnsafePath, OSError):
			with self.subTest(error=error), patch.object(files, "existing_directory", side_effect=error):
				gate.clear()
				self.alert.reset_mock()
				self.assertEqual(gate.site_ok(), NOT_OK)
				self.alert.assert_called_once_with("duck_read_error", "", "duck_site_check")
		self.enqueue.assert_not_called()

	def test_stale_caught_up_live(self):
		threshold = NOW - 2 * jobs.stale_after()
		row = _ready_pair(duck_caught_up_at=threshold)
		with _usable_checks():
			self.assertTrue(_usable(row).ok)
			row.duck_caught_up_at -= timedelta(microseconds=1)
			self.assertEqual(_usable(row), gate.Usable(False, "stale", gate.Action("alert", "duck_stale")))
			row.last_opened = None
			self.assertEqual(_usable(row), gate.Usable(False, "stale", None))
			row.duck_caught_up_at = None
			self.assertEqual(_usable(row), gate.Usable(False, "stale", None))

	def test_flip_misses_live_then_reset(self):
		flip_key = keys.key(COMPANY, "duck_flip_misses")
		redis = {flip_key: str(FLIP_STALL_TURNS - 1).encode()}
		row = _ready_pair()
		with _usable_checks(redis):
			self.assertTrue(_usable(row).ok)
			redis[flip_key] = str(FLIP_STALL_TURNS).encode()
			self.assertEqual(
				_usable(row), gate.Usable(False, "stale", gate.Action("alert", "duck_flip_stalled"))
			)
			del redis[flip_key]
			self.assertTrue(_usable(row).ok)

	def test_identity_change_returns_rebuild_action(self):
		for field, changed in (("format", "old"), ("token", "old"), ("settings_fp", "old"), ("p", 2)):
			with self.subTest(field=field), _usable_checks() as space:
				row = _ready_pair(**{f"duck_{field}": changed})
				want = gate.Action("identity_rebuild", _current_identity().fp)
				self.assertEqual(_usable(row), gate.Usable(False, "not_built", want))
				space.assert_not_called()
		self.enqueue.assert_not_called()
		self.alert.assert_not_called()

	def test_pair_ready_no_io(self):
		with (
			patch.object(builtins, "__import__", side_effect=_reject_duckdb(AssertionError)),
			patch.object(frappe, "get_site_config", side_effect=AssertionError),
		):
			self.assertFalse(gate.pair_ready(None))
			for status in (None, "", "none", "unusable"):
				self.assertFalse(gate.pair_ready(IndexState(duck_pair_status=status)))
			self.assertTrue(gate.pair_ready(_ready_pair()))
		self.assertEqual(self.db.mock_calls, [])

	def test_building_candidate_keeps_pair_usable(self):
		with _usable_checks():
			for status in ("building", "verifying"):
				row = _ready_pair(duck_build_status=status)
				self.assertTrue(gate.pair_ready(row))
				self.assertTrue(_usable(row).ok)

	def test_host_split_flag_skips_for_host_only(self):
		with _usable_checks({gate.host_split_key(HOST): b"1"}):
			self.assertEqual(_usable(_ready_pair()), gate.Usable(False, "unreadable", None))
			self.assertTrue(_usable(_ready_pair(), host="pcal-gate-other").ok)

	def test_mark_unreadable_is_scoped_to_company_nonce_and_host(self):
		redis = {}
		with (
			_usable_checks(redis),
			patch.object(frappe.cache, "execute_command", side_effect=_redis(redis)) as spy,
		):
			gate.mark_unreadable(COMPANY, NONCE, HOST)
			command, key, value, ex, ttl = spy.call_args.args
			self.assertEqual((command, value, ex, ttl), ("SET", "1", "EX", UNREADABLE_CACHE_S))
			self.assertTrue(key.startswith(keys.company_prefix(COMPANY) + ":"))
			self.assertEqual(_usable(_ready_pair()), gate.Usable(False, "unreadable", None))
			self.assertTrue(_usable(_ready_pair(duck_nonce_a="b" * 32)).ok)
			self.assertTrue(_usable(_ready_pair(), host="pcal-gate-other").ok)
			self.assertTrue(_usable(_ready_pair(), company="_JPC2_other").ok)

	def test_redis_error_falls_back(self):
		with _usable_checks(), patch.object(frappe.cache, "execute_command", side_effect=ConnectionError):
			self.assertEqual(
				_usable(_ready_pair()),
				gate.Usable(False, "lease_full", gate.Action("alert", "duck_lease_full")),
			)
		self.enqueue.assert_not_called()

	def test_identity_over_budget_falls_back_and_restores_sql(self):
		self.db.sql = Mock(return_value=[(1,)])
		with patch.object(files, "format_id", return_value="format"):
			sql = self.db.sql
			meter = RowMeter(0)
			self.assertEqual(_usable(_ready_pair(), meter=meter), gate.Usable(False, "replace_cap", None))
			self.assertEqual(meter.spent, 1)
			self.assertIs(self.db.sql, sql)
			self.db.sql.assert_called_once()


class TestDuckGateIdentity(TestCase):
	def setUp(self):
		use_test_key(self)
		self.assertTrue(
			is_calendar_test_site(), "Identity reads require the disposable local or CI test site"
		)
		gate.clear()
		self.addCleanup(gate.clear)

	def test_identity_cold_cache_rows_within_uncounted_max(self):
		suffix = uuid4().hex[:8]
		company = f"{COMPANY}_{suffix}"
		frappe.db.sql(
			"INSERT INTO `tabCompany` (name, company_name, abbr, default_currency) VALUES (%s, %s, %s, %s)",
			(company, company, suffix, "INR"),
		)
		self.addCleanup(frappe.db.sql, "DELETE FROM `tabCompany` WHERE name = %s", (company,))
		db = frappe.local.db
		sql = db.sql
		cold_value_cache = db.value_cache.copy()
		cold_value_cache.clear()
		row_counts = []

		def record_rows(*args, **kwargs):
			rows = sql(*args, **kwargs)
			if isinstance(rows, (list, tuple)):
				row_counts.append(len(rows))
			return rows

		formats.clear()
		with (
			patch.object(db, "value_cache", cold_value_cache),
			patch.object(db, "sql", side_effect=record_rows),
			patch.object(frappe, "get_meta", side_effect=AssertionError("Identity must bound cold reads")),
			patch.object(files, "format_id", return_value="format"),
		):
			meter = RowMeter(UNCOUNTED_READS_MAX)
			result = gate.identity(company, IndexState(cache_token="token"), meter)
		self.assertEqual(result.token, "token")
		self.assertEqual(result.company_digest, read_log.company_digest(company))
		self.assertEqual(result.settings_fp, formats.settings_fp(company))
		self.assertEqual(result.p, formats.share_precision(company))
		self.assertGreater(sum(row_counts), 0)
		self.assertEqual(meter.spent, sum(row_counts))
		self.assertLessEqual(meter.spent, UNCOUNTED_READS_MAX)


@contextmanager
def _site_checks():
	with (
		patch.object(files, "existing_directory", return_value=Path.cwd()),
		patch.object(gate, "_filesystem_type", return_value="ext4"),
		patch.object(snapshot, "isolation_ok", return_value=True) as isolation,
	):
		yield isolation


def _reject_duckdb(error):
	original = builtins.__import__

	def import_(name, *args, **kwargs):
		if name == "duckdb":
			raise error("native import rejected")
		return original(name, *args, **kwargs)

	return import_


def _ready_pair(**changes):
	values = {
		"duck_pair_status": "ready",
		"duck_format": "format",
		"duck_token": "token",
		"duck_settings_fp": "settings",
		"duck_p": 0,
		"duck_caught_up_at": NOW,
		"last_opened": NOW,
		"duck_active": "a",
		"duck_nonce_a": NONCE,
		"duck_bytes": 1024,
	}
	return IndexState(**(values | changes))


def _current_identity():
	return gate.Identity("format", "token", "settings", 0, "digest")


def _usable(row, *, host=HOST, company=COMPANY, meter=None):
	return gate.usable(company, row, NOW, host, meter if meter is not None else RowMeter(1_000))


def _redis(data):
	def execute(command, key, *args):
		if command == "GET":
			return data.get(key)
		if command == "SET":
			data[key] = args[0]
			return True
		raise AssertionError(f"Unexpected Redis command {command}")

	return execute


@contextmanager
def _usable_checks(redis=None, *, free_ok=True):
	wrapper = RedisWrapper()
	with (
		patch.object(gate, "identity", return_value=_current_identity()),
		patch.object(frappe, "cache", wrapper),
		patch.object(wrapper, "execute_command", side_effect=_redis({} if redis is None else redis)),
		patch.object(files, "free_ok", return_value=free_ok) as space,
	):
		yield space
