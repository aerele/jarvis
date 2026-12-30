# PLAN-QUESTION: P3 describes a fallback if read-only WAL replay changes.
# Pin the verified successful outcome. D1 and D5 own the fallback classification.
"""R1c-AC59, P2 and P3. These proofs use DuckDB files and no MariaDB rows."""

import multiprocessing
import os
import secrets
import stat
from contextlib import ExitStack
from pathlib import Path
from threading import Event, Thread
from unittest import TestCase

from jarvis.tests._duckdb import close_default_connection
from jarvis.tests.test_pcal_v2_duck_proofs_lock import (
	WAIT_S,
	_result,
	_spawn,
	_test_directory,
	_wait,
)

# D0 adds the product constant. D1-P runs before D0.
JOB_MAX_TEMP = "1GiB"
TINY_MAX_TEMP = "1MB"
SPILL_ROWS = 2_000_000
RETRY_ROWS = 1_500_000
WINDOW_QUERY = """
	SELECT count(*), sum(i * row_num)
	FROM (SELECT i, row_number() OVER (ORDER BY h) AS row_num FROM spill_input)
"""

tearDownModule = close_default_connection


class TestDuckSpillProofs(TestCase):
	def setUp(self):
		self.directory = _test_directory(self)
		self.ctx = multiprocessing.get_context("spawn")

	def test_temp_spill_with_external_access_off(self):
		from duckdb import connect

		(self.directory / "tmp").mkdir(mode=0o700)
		reader = self.directory / "reader.duckdb"
		with connect(str(reader), config={"threads": 1}) as conn:
			conn.execute("CHECKPOINT")

		row_count, results = self._concurrent_spills(reader)
		expected = _reference_row(row_count)
		directories = set()
		for result in results:
			self.assertNotIn("error", result, result)
			self.assertEqual(result["row"], expected)
			self.assertEqual(result["settings"], (False, True, False, False, False, False))
			self.assertTrue(result["locked"])
			self.assertTrue(result["listed"], result)
			self.assertEqual(result["spill_dirs"], {result["temp_dir"]})
			self.assertEqual(result["after_close"], [])
			directories.add(result["temp_dir"])
		self.assertEqual(len(directories), 3)

		with _spawn(self.ctx, _spill_control, self.directory, row_count) as result_pipe:
			control = _result(result_pipe)
			self._check_permission_errors([control])
			self.assertEqual(control.get("error"), "OutOfMemoryException", control)
			self.assertEqual(control["phase"], "query", control)
			self.assertEqual(control["settings"][:2], (True, True))
			self.assertIn("max_temp_directory_size", control["message"])
			self.assertEqual(control["after_close"], [])
		self.assertEqual(list((self.directory / "tmp").iterdir()), [])

	def test_read_only_open_with_leftover_wal(self):
		path = self.directory / "leftover.duckdb"
		committed = self.ctx.Event()
		with _spawn(self.ctx, _write_leftover_wal, path, committed):
			_wait(committed, "WAL writer commit")
		self.assertGreater(path.with_suffix(".duckdb.wal").stat().st_size, 0)
		with _spawn(self.ctx, _read_leftover_wal, path) as reader:
			self.assertEqual(_result(reader), [(1,), (2,)])

	def _concurrent_spills(self, reader):
		start = self.ctx.Event()
		decision = self.ctx.Event()
		retry = self.ctx.Event()
		with ExitStack() as children:
			pipes = []
			ready_events = []
			for index, path in enumerate(
				(reader, self.directory / "writer-a.duckdb", self.directory / "writer-b.duckdb")
			):
				ready = self.ctx.Event()
				ready_events.append(ready)
				pipes.append(
					children.enter_context(
						_spawn(self.ctx, _spill_worker, path, index == 0, ready, start, decision, retry)
					)
				)
			for ready in ready_events:
				_wait(ready, "spill child ready")
			start.set()
			results = [_result(pipe) for pipe in pipes]
			self._check_permission_errors(results)
			for result in results:
				self.assertIn(result.get("error"), (None, "OutOfMemoryException"), result)
			retry_needed = any(result.get("error") == "OutOfMemoryException" for result in results)
			if retry_needed:
				print(
					f"D1-P build note: P2 ran out of memory at {SPILL_ROWS} rows. Retrying at {RETRY_ROWS}."
				)
				retry.set()
			decision.set()
			if retry_needed:
				results = [_result(pipe) for pipe in pipes]
				self._check_permission_errors(results)
				return RETRY_ROWS, results
			return SPILL_ROWS, results

	def _check_permission_errors(self, results):
		for result in results:
			if (
				result.get("error") == "PermissionException"
				or "external access" in result.get("message", "").lower()
			):
				self.fail(f"STOP R1c: DuckDB spill access was refused. {result['message']}")


def _spill_worker(path, read_only, ready, start, decision, retry, result):
	ready.set()
	_wait(start, "start the concurrent spill queries")
	result.send(_spill_attempt(path, read_only, SPILL_ROWS, JOB_MAX_TEMP))
	_wait(decision, "spill retry decision")
	if retry.is_set():
		result.send(_spill_attempt(path, read_only, RETRY_ROWS, JOB_MAX_TEMP))


def _spill_control(directory, row_count, result):
	result.send(_spill_attempt(directory / "control.duckdb", False, row_count, TINY_MAX_TEMP, control=True))


def _spill_attempt(path, read_only, row_count, max_temp, *, control=False):
	import duckdb

	temp_dir = path.parent / "tmp" / f"{os.getpid()}-{secrets.token_hex(8)}"
	temp_dir.mkdir(mode=0o700)
	if stat.S_IMODE(temp_dir.stat().st_mode) != 0o700:
		raise AssertionError("Spill directory must have mode 0700")

	report = {"temp_dir": temp_dir}
	phase = "connect"
	try:
		with duckdb.connect(
			str(path),
			read_only=read_only,
			config={
				"temp_directory": str(temp_dir),
				"memory_limit": "64MB",
				"threads": 1,
				"autoload_known_extensions": False,
				"autoinstall_known_extensions": False,
				"allow_community_extensions": False,
				"preserve_insertion_order": False,
			},
		) as conn:
			conn.execute("SET max_temp_directory_size = ?", [max_temp])
			# The tiny-limit control leaves external access on.
			if not control:
				conn.execute("SET enable_external_access = false")
			conn.execute("SET lock_configuration = true")
			report["settings"] = conn.execute(
				"""
				SELECT current_setting('enable_external_access'), current_setting('lock_configuration'),
					current_setting('autoload_known_extensions'), current_setting('autoinstall_known_extensions'),
					current_setting('allow_community_extensions'), current_setting('preserve_insertion_order')
				"""
			).fetchone()
			try:
				conn.execute("SET memory_limit = '1GB'")
			except duckdb.InvalidInputException:
				report["locked"] = True
			else:
				report["locked"] = False

			phase = "setup"
			_create_spill_input(conn, row_count)
			phase = "query"
			watch = _SpillWatcher(temp_dir)
			watch.start()
			try:
				report["row"] = conn.execute(WINDOW_QUERY).fetchone()
			finally:
				watch.stop.set()
				watch.join(WAIT_S)
			if watch.is_alive():
				raise AssertionError("Spill watcher did not exit")
			report.update(listed=watch.listed, spill_dirs=watch.spill_dirs)
	except duckdb.Error as error:
		report.update(error=type(error).__name__, message=str(error), phase=phase)

	report["after_close"] = sorted(entry.name for entry in temp_dir.iterdir())
	if not report["after_close"]:
		temp_dir.rmdir()
	return report


def _create_spill_input(conn, row_count):
	# Generate the strings in the query so the tiny-limit control reaches the window.
	conn.execute("CREATE TEMP TABLE spill_input (i BIGINT, h VARCHAR AS (md5(i::VARCHAR)) VIRTUAL)")
	conn.execute("INSERT INTO spill_input (i) SELECT range FROM range(?)", [row_count])


def _reference_row(row_count):
	from duckdb import connect

	with connect(":memory:", config={"threads": 1}) as conn:
		_create_spill_input(conn, row_count)
		return conn.execute(WINDOW_QUERY).fetchone()


class _SpillWatcher(Thread):
	def __init__(self, directory):
		super().__init__(daemon=True)
		self.directory = directory
		self.stop = Event()
		self.listed = set()
		self.spill_dirs = set()

	def run(self):
		while not self.stop.is_set():
			self.listed.update(entry.name for entry in self.directory.glob("duckdb_temp*"))
			for fd in Path("/proc/self/fd").iterdir():
				try:
					target = fd.readlink()
				except FileNotFoundError:
					continue
				if target.name.startswith("duckdb_temp"):
					self.spill_dirs.add(target.parent)
			self.stop.wait(0.002)


def _write_leftover_wal(path, committed, _result_pipe):
	from duckdb import connect

	conn = connect(str(path), config={"threads": 1})
	conn.execute("SET wal_autocheckpoint = '1TB'")
	conn.execute("PRAGMA disable_checkpoint_on_shutdown")
	conn.execute("CREATE TABLE probe (value INTEGER)")
	conn.execute("BEGIN")
	conn.execute("INSERT INTO probe VALUES (?), (?)", [1, 2])
	conn.execute("COMMIT")
	committed.set()
	os._exit(0)


def _read_leftover_wal(path, result):
	from duckdb import connect

	with connect(str(path), read_only=True, config={"threads": 1}) as conn:
		result.send(conn.execute("SELECT value FROM probe ORDER BY value").fetchall())
