# PLAN-QUESTION: P4 runs before files.classify exists. Pin the native error messages
# and missing metadata here. D1 tests their mapping through the Jarvis classifier.
"""R1c-AC59, P1 and P4. These proofs use DuckDB files and no MariaDB rows."""

import multiprocessing
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from unittest import TestCase

from jarvis.tests._duckdb import close_default_connection

WAIT_S = 10
LOCK_MESSAGE = "Could not set lock on file"

tearDownModule = close_default_connection


class TestDuckLockProofs(TestCase):
	def setUp(self):
		self.directory = _test_directory(self)

	def test_two_process_lock(self):
		from duckdb import connect

		ctx = multiprocessing.get_context("spawn")
		for holder_read_only, contender_read_only in ((False, True), (True, False), (True, True)):
			with self.subTest(holder=holder_read_only, contender=contender_read_only):
				path = self.directory / f"lock-{holder_read_only}-{contender_read_only}.duckdb"
				with connect(str(path), config={"threads": 1}) as conn:
					conn.execute("CREATE TABLE probe AS SELECT 7 AS value")

				holder = ctx.Event()
				contender = ctx.Event()
				release = ctx.Event()
				with _spawn(ctx, _open_locked_file, path, holder_read_only, holder, release) as holder_result:
					_wait(holder, "first open")
					self.assertEqual(_result(holder_result)[:2], ("open", (7,)))
					with _spawn(
						ctx, _open_locked_file, path, contender_read_only, contender, release
					) as contender_result:
						_wait(contender, "second open")
						outcome, detail, elapsed = _result(contender_result)
						if holder_read_only and contender_read_only:
							self.assertEqual((outcome, detail), ("open", (7,)))
						else:
							self.assertEqual(outcome, "IOException")
							self.assertIn(LOCK_MESSAGE, detail)
							self.assertLessEqual(elapsed, 1)
						release.set()

	def test_damaged_files(self):
		import duckdb

		garbage = self.directory / "garbage.duckdb"
		garbage.write_bytes(b"garbage" * 100)
		empty = self.directory / "empty.duckdb"
		empty.touch()
		cut = self.directory / "cut.duckdb"
		with duckdb.connect(str(cut), config={"threads": 1}) as conn:
			conn.execute("CREATE TABLE probe AS SELECT 7 AS value")
			conn.execute("CHECKPOINT")
		with cut.open("r+b") as stream:
			stream.truncate(128)

		for path, message in (
			(garbage, "not a valid DuckDB database"),
			(empty, "not a valid DuckDB database"),
			(cut, "Could not read enough bytes"),
		):
			with self.subTest(file=path.name):
				with self.assertRaisesRegex(duckdb.IOException, message) as error:
					with duckdb.connect(str(path), read_only=True, config={"threads": 1}):
						pass
				self.assertNotIn(LOCK_MESSAGE, str(error.exception))

	def test_valid_file_without_pcal_meta_has_no_identity(self):
		from duckdb import connect

		path = self.directory / "no-meta.duckdb"
		with connect(str(path), config={"threads": 1}) as conn:
			conn.execute("CREATE TABLE probe AS SELECT 7 AS value")
		with connect(str(path), read_only=True, config={"threads": 1}) as conn:
			self.assertEqual(conn.execute("SELECT value FROM probe").fetchone(), (7,))
			self.assertIsNone(
				conn.execute(
					"SELECT table_name FROM information_schema.tables WHERE table_name = ?", ["pcal_meta"]
				).fetchone()
			)


def _open_locked_file(path, read_only, opened, release, result):
	import duckdb

	started = monotonic()
	try:
		conn = duckdb.connect(str(path), read_only=read_only, config={"threads": 1})
	except duckdb.IOException as error:
		result.send((type(error).__name__, str(error), monotonic() - started))
		opened.set()
		return

	with conn:
		result.send(("open", conn.execute("SELECT value FROM probe").fetchone(), monotonic() - started))
		opened.set()
		_wait(release, "release the file lock")


def _test_directory(test):
	import frappe

	from jarvis.tests.payment_calendar_fixtures import is_calendar_test_site

	test.assertTrue(is_calendar_test_site(), "DuckDB proofs require the disposable local or CI test site")
	root = Path(frappe.get_site_path("private", "jarvis_pcal"))
	root.mkdir(mode=0o700, exist_ok=True)
	directory = TemporaryDirectory(prefix="_JPC2_", dir=root)
	test.addCleanup(directory.cleanup)
	return Path(directory.name).resolve()


@contextmanager
def _spawn(ctx, target, *args):
	receiver, sender = ctx.Pipe(duplex=False)
	with receiver, sender:
		process = ctx.Process(target=target, args=(*args, sender))
		process.start()
		sender.close()
		try:
			yield receiver
			process.join(WAIT_S)
			if process.exitcode != 0:
				raise AssertionError(f"{target.__name__} exit code: {process.exitcode}")
		finally:
			if process.is_alive():
				process.kill()
				process.join(WAIT_S)
			process.close()


def _wait(event, action):
	if not event.wait(WAIT_S):
		raise AssertionError(f"Timed out waiting for {action}")


def _result(receiver):
	if not receiver.poll(WAIT_S):
		raise AssertionError("Timed out waiting for DuckDB proof result")
	try:
		return receiver.recv()
	except EOFError as error:
		raise AssertionError("DuckDB proof child exited before it reported a result") from error
