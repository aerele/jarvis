"""A `MemoryError` inside `snapshot.consistent_read` must end the view, not hang the worker.

On pymysql a buffered fetch that runs out of memory leaves its rows alive in a traceback. Every cleanup step then
fails with a new `MemoryError`; CPython reuses its last-resort `MemoryError`, which can get itself as `__context__`,
and `contextlib.ExitStack` walks that loop forever. `snapshot.release_failed_read` frees the rows first.

The two hang tests run in a child process with a faulthandler exit, so the old code fails them instead of hanging
the test runner. The child never leaves a process behind: it exits by itself, and the parent kills its process group
at the timeout. Every test that touches `frappe.db` ends with a rollback and removes what it patched.
"""

import faulthandler
import io
import os
import signal
import subprocess
import sys
import tracemalloc
import weakref
from contextlib import ExitStack, contextmanager
from itertools import pairwise
from unittest import TestCase
from unittest.mock import MagicMock, patch

import frappe

from jarvis.payment_calendar import snapshot
from jarvis.payment_calendar.compatibility import source_profile
from jarvis.payment_calendar.errors import CalendarSourceUnavailable
from jarvis.tests.payment_calendar_fixtures import require_calendar_test_site

MARKER = "SELECT 'payment calendar memory marker'"
CHILD_DEADLINE = 20  # seconds; the child exits by itself when it hangs
CHILD_TIMEOUT = 60  # seconds; the parent kills the child process group
DB_NAMES = ("sql", "commit", "rollback", "begin")
CACHE_NAMES = ("get_value", "set_value", "hget", "hset")
ROLLBACK_WARNING = "view_rollback_failed_after_memory_error"


class _Rows:
	"""Stands for the rows of a buffered fetch."""


# --- Pieces shared by the child process and the in-process tests ---------------------------------------------------


def make_failing_fetch(real_sql, probe, error=None):
	"""A `frappe.db.sql` whose marker query fails like a buffered fetch that ran out of memory.

	The rows live in a local of an inner frame; the first `MemoryError` keeps that frame in its traceback. The fetch
	error is one link deep: Frappe's handler and pymysql's cleanup raise a second `MemoryError` above it.
	"""

	def fail_inside():
		rows = _Rows()
		probe["rows"] = weakref.ref(rows)
		raise error if error is not None else MemoryError()

	def failing_fetch(query, *args, **kwargs):
		if query != MARKER:
			return real_sql(query, *args, **kwargs)
		if error is not None:
			fail_inside()
		try:
			fail_inside()
		except MemoryError:
			second = MemoryError()
			probe["second"] = second
			raise second

	return failing_fetch


def rows_alive(probe) -> bool:
	return probe.get("rows") is not None and probe["rows"]() is not None


def double_close_failure():
	"""The stdlib model of the out-of-memory chain: `close()` raises one `MemoryError` object twice.

	`BufferedWriter.close` chains the error of the flush to the error of the raw close in C, with no cycle check. The
	same object makes `error.__context__ is error`, like CPython's last-resort `MemoryError`.
	"""
	shared = MemoryError()

	class Raw(io.RawIOBase):
		def writable(self):
			return True

		def write(self, data):
			raise shared

		def close(self):
			raise shared

	writer = io.BufferedWriter(Raw())
	writer.write(b"x")
	writer.close()


@contextmanager
def oom_cleanup(probe):
	"""A cleanup step that fails only while the failed fetch's rows are still alive."""
	try:
		yield
	finally:
		if rows_alive(probe):
			double_close_failure()


@contextmanager
def observer(probe, seen):
	"""A cleanup step that records whether the rows were freed before it ran. It never raises."""
	try:
		yield
	finally:
		seen.append(not rows_alive(probe))


@contextmanager
def instance_attr(target, name, value):
	"""Put `value` on `target` as an instance attribute; at the end put back what was there, or remove it.

	Other tests can leave an instance attribute on `frappe.db` (the drift guard assigns the bound methods back), so
	the end state must be the start state, not "no attribute".
	"""
	owned = name in vars(target)
	previous = vars(target).get(name)
	setattr(target, name, value)
	try:
		yield
	finally:
		if owned:
			setattr(target, name, previous)
		else:
			delattr(target, name)


def owned_names(target, names):
	return {name for name in names if name in vars(target)}


def child_main(case, site, sites_path):
	"""The child of the two hang tests. `case`: `inner_stack` or `own_stack`."""
	faulthandler.dump_traceback_later(CHILD_DEADLINE, exit=True)
	frappe.init(site=site, sites_path=sites_path)
	frappe.connect()
	print("FILE", snapshot.__file__, flush=True)
	probe = {}
	frappe.db.sql = make_failing_fetch(frappe.db.sql, probe)
	if case == "own_stack":
		snapshot.book_memo = lambda: oom_cleanup(probe)
	try:
		with snapshot.consistent_read():
			with ExitStack() as stack:
				if case == "inner_stack":
					stack.enter_context(oom_cleanup(probe))
				frappe.db.sql(MARKER)
	except BaseException as exc:
		print("VERDICT", type(exc).__name__, flush=True)
	else:
		print("VERDICT none", flush=True)
	frappe.destroy()


# --- T1, T2: the hang, in a child process --------------------------------------------------------------------------


class TestConsistentReadMemoryHang(TestCase):
	def setUp(self):
		require_calendar_test_site()

	def run_child(self, case):
		sites_path = os.path.abspath(frappe.local.sites_path)
		code = (
			"from jarvis.tests.test_payment_calendar_snapshot_memory import child_main; "
			f"child_main({case!r}, {frappe.local.site!r}, {sites_path!r})"
		)
		env = dict(os.environ, PYTHONPATH=os.pathsep.join(path for path in sys.path if path))
		child = subprocess.Popen(
			[sys.executable, "-c", code],
			cwd=sites_path,
			env=env,
			stdout=subprocess.PIPE,
			stderr=subprocess.PIPE,
			text=True,
			start_new_session=True,
		)
		try:
			out, err = child.communicate(timeout=CHILD_TIMEOUT)
		except subprocess.TimeoutExpired:
			os.killpg(child.pid, signal.SIGKILL)
			out, err = child.communicate()
			self.fail(f"the child ran longer than {CHILD_TIMEOUT} s\nstdout:\n{out}\nstderr:\n{err}")
		finally:
			if child.poll() is None:
				os.killpg(child.pid, signal.SIGKILL)
				child.wait()
		return child.returncode, out, err

	def assert_child_ends_with_memory_error(self, case):
		code, out, err = self.run_child(case)
		report = f"exit {code}\nstdout:\n{out}\nstderr (faulthandler stack of a hang):\n{err}"
		files = [line.split(" ", 1)[1] for line in out.splitlines() if line.startswith("FILE ")]
		self.assertEqual(files, [snapshot.__file__], f"the child ran other code\n{report}")
		self.assertIn("VERDICT MemoryError", out.splitlines(), report)
		self.assertEqual(code, 0, report)

	def test_memory_error_in_an_inner_stack_does_not_hang(self):
		"""The model of `refresh_caps` and `ViewMemo`: a stack inside the view body."""
		self.assert_child_ends_with_memory_error("inner_stack")

	def test_memory_error_in_the_view_stack_does_not_hang(self):
		"""The stack of `consistent_read` itself (`book_memo` is one of its steps)."""
		self.assert_child_ends_with_memory_error("own_stack")


# --- T3, T4, T6: memory is free before cleanup, and only for MemoryError ------------------------------------------


class ViewCase(TestCase):
	def setUp(self):
		require_calendar_test_site()
		self.addCleanup(frappe.db.rollback)
		self.probe = {}
		self.db_baseline = owned_names(frappe.db, DB_NAMES)
		self.cache_baseline = owned_names(frappe.cache, CACHE_NAMES)

	def assert_view_left_clean(self, expected_db=()):
		self.assertEqual(owned_names(frappe.db, DB_NAMES), self.db_baseline | set(expected_db))
		self.assertEqual(owned_names(frappe.cache, CACHE_NAMES), self.cache_baseline)
		if source_profile().major == "16":
			self.assertEqual(owned_names(frappe.client_cache, ("get_value", "set_value")), set())
		self.assertFalse(snapshot.view_is_open())
		self.assertFalse(snapshot.view_is_broken())


class TestMemoryFreeBeforeCleanup(ViewCase):
	def test_rows_are_freed_before_every_cleanup_step(self):
		seen = []
		fetch = make_failing_fetch(frappe.db.sql, self.probe)
		with instance_attr(frappe.db, "sql", fetch):
			with patch.object(snapshot, "book_memo", lambda: observer(self.probe, seen)):
				# Not `assertRaises`: it drops the traceback of the error it keeps.
				try:
					with snapshot.consistent_read():
						with ExitStack() as stack:
							stack.enter_context(observer(self.probe, seen))
							frappe.db.sql(MARKER)
				except MemoryError as caught:
					error = caught
				else:
					self.fail("the view ended without an error")
			self.assert_view_left_clean(expected_db=("sql",))
		self.assertEqual(owned_names(frappe.db, DB_NAMES), self.db_baseline)

		self.assertEqual(seen, [True, True], "the rows were still alive at a cleanup step")
		self.assertIs(error, self.probe["second"])
		self.assertIsInstance(error.__context__, MemoryError)
		self.assertIsNot(error.__context__, error)
		read_sql_frames = []
		trace = error.__traceback__
		while trace is not None:
			if trace.tb_frame.f_code.co_name == "read_sql":
				read_sql_frames.append(trace)
			trace = trace.tb_next
		self.assertEqual(len(read_sql_frames), 1, "the error was re-raised with a new traceback entry")

	def test_rows_of_an_error_in_the_view_body_are_freed(self):
		"""D1: a `MemoryError` that is not from `frappe.db.sql` frees its rows at the end of the view."""
		seen = []

		def body_fetch():
			rows = _Rows()
			self.probe["rows"] = weakref.ref(rows)
			raise MemoryError()

		with patch.object(snapshot, "book_memo", lambda: observer(self.probe, seen)):
			with self.assertRaises(MemoryError):
				with snapshot.consistent_read():
					body_fetch()
		self.assert_view_left_clean()
		self.assertEqual(seen, [True], "the rows were still alive at the cleanup of the view")

	def test_errors_that_are_not_memory_errors_keep_their_frames(self):
		errors = (
			CalendarSourceUnavailable("x"),
			frappe.db.ProgrammingError("x"),
		)
		for error in errors:
			with self.subTest(error=type(error).__name__):
				probe = {}
				fetch = make_failing_fetch(frappe.db.sql, probe, error=error)
				# Not `assertRaises`: it clears the frames of the traceback it receives.
				with instance_attr(frappe.db, "sql", fetch):
					try:
						with snapshot.consistent_read():
							frappe.db.sql(MARKER)
					except type(error) as caught:
						self.assertIs(caught, error)
					else:
						self.fail("the view ended without an error")
				self.assertTrue(rows_alive(probe), "a frame of a non-MemoryError was cleared")
				self.assert_view_left_clean()


# --- T5: the helper, with no database ------------------------------------------------------------------------------


def raise_with_rows(refs):
	rows = _Rows()
	refs.append(weakref.ref(rows))
	raise MemoryError()


def error_with_rows(refs):
	"""A `MemoryError` whose traceback holds a finished frame that holds rows."""
	try:
		raise_with_rows(refs)
	except MemoryError as exc:
		return exc


def chain_with_rows(length, refs):
	errors = [error_with_rows(refs) for _ in range(length)]
	for error, following in pairwise(errors):
		error.__context__ = following
	return errors


def line_numbers(errors):
	numbers = []
	for error in errors:
		trace = error.__traceback__
		while trace is not None:
			numbers.append((trace.tb_frame.f_code, trace.tb_lineno))
			trace = trace.tb_next
	return numbers


def raising_set():
	raise MemoryError()


@contextmanager
def no_line_tracer():
	"""Pause a `sys.settrace` tracer while memory is measured.

	On Python < 3.12 coverage traces with `sys.settrace`, and its tracer allocates as it records lines, so the
	push run (coverage on) read 424 B where the helper allocates 0 B. Python 3.12+ coverage uses
	`sys.monitoring`, which this leaves alone."""
	saved = sys.gettrace()
	sys.settrace(None)
	try:
		yield
	finally:
		sys.settrace(saved)


def traced_peak(call) -> int:
	"""The peak of the memory that `call()` allocates, in bytes, as `tracemalloc` sees it."""
	with no_line_tracer():
		tracemalloc.start()
		try:
			base = tracemalloc.get_traced_memory()[0]
			tracemalloc.reset_peak()
			call()
			return tracemalloc.get_traced_memory()[1] - base
		finally:
			tracemalloc.stop()


def phase_one_peak(error, skip) -> int:
	"""The peak that phase 1 of the helper reaches, read when phase 2 calls `set()`."""
	peaks, base = [], [0]

	def probe_set():
		peaks.append(tracemalloc.get_traced_memory()[1] - base[0])
		return set()

	with patch.object(snapshot, "set", probe_set, create=True), no_line_tracer():
		tracemalloc.start()
		try:
			base[0] = tracemalloc.get_traced_memory()[0]
			tracemalloc.reset_peak()
			snapshot.release_failed_read(error, skip=skip)
		finally:
			tracemalloc.stop()
	assert len(peaks) == 1, "phase 2 must call `set()` once, after phase 1 and nowhere else"
	return peaks[0]


class _Deadline(BaseException):
	"""Not an `Exception`, so the `except Exception` of the helper cannot swallow the guard."""


class TestReleaseFailedRead(TestCase):
	def setUp(self):
		def expire(signum, frame):
			raise _Deadline("the helper did not end")

		self.addCleanup(signal.signal, signal.SIGALRM, signal.signal(signal.SIGALRM, expire))
		self.addCleanup(signal.setitimer, signal.ITIMER_REAL, 0)
		signal.setitimer(signal.ITIMER_REAL, 5)

	def test_a_self_loop_is_cut(self):
		error = MemoryError()
		error.__context__ = error
		snapshot.release_failed_read(error, skip=0)
		self.assertIsNone(error.__context__)

	def test_only_the_closing_link_of_a_rho_chain_is_cut(self):
		a, b, c = MemoryError(), MemoryError(), MemoryError()
		a.__context__, b.__context__, c.__context__ = b, c, b
		snapshot.release_failed_read(a, skip=0)
		self.assertIs(a.__context__, b)
		self.assertIs(b.__context__, c)
		self.assertIsNone(c.__context__)

	def test_a_chain_with_no_loop_is_unchanged(self):
		a, b, c = MemoryError(), MemoryError(), MemoryError()
		a.__context__, b.__context__ = b, c
		snapshot.release_failed_read(a, skip=0)
		self.assertIs(a.__context__, b)
		self.assertIs(b.__context__, c)
		self.assertIsNone(c.__context__)

	def test_the_frames_of_every_error_in_the_chain_are_cleared(self):
		refs = []
		errors = chain_with_rows(4, refs)
		self.assertTrue(all(ref() is not None for ref in refs))
		snapshot.release_failed_read(errors[0], skip=0)
		self.assertEqual([ref() for ref in refs], [None] * 4)

	def test_line_numbers_stay_for_the_job_log(self):
		errors = chain_with_rows(3, [])
		before = line_numbers(errors)
		snapshot.release_failed_read(errors[0], skip=0)
		self.assertEqual(line_numbers(errors), before)

	def test_a_failing_allocation_in_the_loop_check_does_not_undo_the_release(self):
		refs = []
		errors = chain_with_rows(4, refs)
		errors[3].__context__ = errors[3]
		with patch.object(snapshot, "set", raising_set, create=True):
			snapshot.release_failed_read(errors[0], skip=0)
		self.assertEqual([ref() for ref in refs], [None] * 4)
		self.assertIs(errors[3].__context__, errors[3], "the loop check did not run")

	def test_the_walk_is_bounded(self):
		refs = []
		errors = chain_with_rows(150, refs)
		snapshot.release_failed_read(errors[0], skip=0)
		self.assertTrue(all(ref() is None for ref in refs[:100]))
		self.assertTrue(all(ref() is not None for ref in refs[100:]))

	def test_running_frames_at_the_head_are_skipped_without_allocation(self):
		"""Phase 1 allocates nothing but what reading `tb_frame` costs: clearing a running frame would raise.

		Two things add to the bytes of every read, and both are the same for the read cost and for phase 1:
		an audit hook (CPython audits `tb_frame`) and a line tracer such as coverage (it records each line it
		sees first). Each measured path therefore runs once before it is measured, so the tracer has seen every
		line, and the allowance is the cost of one read of the same traceback. With neither, it is 0 B.
		"""
		refs = []
		try:
			raise_with_rows(refs)
		except MemoryError as exc:
			error = exc  # the first entry of its traceback is this running frame
		finished = error.__traceback__.tb_next
		traced_peak(lambda: finished.tb_frame)
		read_cost = traced_peak(lambda: finished.tb_frame)

		phase_one_peak(error, skip=1)
		self.assertIsNone(refs[0](), "the finished frame was not cleared")
		self.assertLessEqual(phase_one_peak(error, skip=1), read_cost, "phase 1 allocated")

		phase_one_peak(error, skip=0)
		self.assertGreater(
			phase_one_peak(error, skip=0), read_cost, "clearing the running frame did not fail"
		)

	def test_a_skip_longer_than_the_traceback_is_not_an_error(self):
		error = error_with_rows([])
		snapshot.release_failed_read(error, skip=50)
		snapshot.release_failed_read(MemoryError(), skip=3)

	def test_a_suspended_generator_frame(self):
		"""Python 3.12 closes the generator and runs its `finally`; 3.13 and later refuse. No error either way."""
		events, held = [], []

		def generator():
			try:
				try:
					raise MemoryError()
				except MemoryError as exc:
					held.append(exc)
					yield
			finally:
				events.append("finally")

		running = generator()
		next(running)
		snapshot.release_failed_read(held[0], skip=0)
		self.assertEqual(events, [] if sys.version_info >= (3, 13) else ["finally"])
		running.close()


# --- T7: a rollback error does not replace a MemoryError ----------------------------------------------------------


class TestRollbackAfterMemoryError(ViewCase):
	def fake_rollback(self, error):
		"""The first call (the entry of the view) is real; the next one, the last, raises `error`."""
		calls = []
		real = frappe.db.rollback

		def rollback():
			calls.append(1)
			if len(calls) == 1:
				return real()
			raise error

		return rollback

	def run_read(self, error, body=None):
		"""Returns the error that left the view; removes the fake rollback before the final rollback."""
		rollback = self.fake_rollback(error)
		fetch = make_failing_fetch(frappe.db.sql, self.probe)
		try:
			with instance_attr(frappe.db, "sql", fetch):
				with instance_attr(frappe.db, "rollback", rollback):
					with snapshot.consistent_read():
						if body:
							body()
						else:
							frappe.db.sql(MARKER)
		except BaseException as raised:
			return raised
		self.fail("the view ended without an error")

	def test_the_memory_error_stays_on_top(self):
		logger = MagicMock()
		with patch.object(frappe, "logger", return_value=logger) as get_logger:
			raised = self.run_read(frappe.db.InternalError("closed by pymysql"))
		self.assertIs(raised, self.probe["second"])
		get_logger.assert_called_once_with("payment_calendar")
		logger.warning.assert_called_once_with(ROLLBACK_WARNING)

	def test_a_failing_logger_does_not_replace_the_memory_error(self):
		logger = MagicMock()
		logger.warning.side_effect = OSError("disk full")
		with patch.object(frappe, "logger", return_value=logger):
			raised = self.run_read(frappe.db.InternalError("closed by pymysql"))
		self.assertIs(raised, self.probe["second"])

	def test_a_timeout_still_propagates(self):
		timeout = TimeoutError("job deadline")
		raised = self.run_read(timeout)
		self.assertIs(raised, timeout)

	def test_a_rollback_error_without_a_memory_error_propagates(self):
		failure = frappe.db.InternalError("closed by pymysql")

		def body():
			raise ValueError("not a memory error")

		logger = MagicMock()
		with patch.object(frappe, "logger", return_value=logger):
			raised = self.run_read(failure, body=body)
		self.assertIs(raised, failure)
		logger.warning.assert_not_called()
