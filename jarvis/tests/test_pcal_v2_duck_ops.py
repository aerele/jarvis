# PLAN-QUESTION: D2 calls for a stop check at every entry. D7 purge and uninstall must still remove data while stopped.
"""R1c-AC66. Check DuckDB cleanup, job metrics and the operator runbook."""

import os
from builtins import __import__ as original_import
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from unittest import TestCase
from unittest.mock import Mock, call, patch
from uuid import uuid4

import frappe

from jarvis import hooks
from jarvis.payment_calendar import lifecycle, read_log
from jarvis.payment_calendar.duck import build, files, gate, jobs, lock, parity, read, refresh
from jarvis.payment_calendar.duck.constants import DIR_NAME, JANITOR_MIN_AGE
from jarvis.payment_calendar.open_index import delta, keys, metrics, purge
from jarvis.payment_calendar.open_index import jobs as index_jobs
from jarvis.payment_calendar.open_index.constants import STATE_TABLE
from jarvis.payment_calendar.open_index.lock import HeldLock, WriterBusy
from jarvis.payment_calendar.v2 import book_sources, constants, switches
from jarvis.tests.payment_calendar_fixtures import is_calendar_test_site
from jarvis.tests.payment_calendar_test_keys import use_test_key

ALERTS = tuple(kind for kind in metrics.ALERT_KINDS if kind.startswith("duck_"))
RUNBOOK = Path(__file__).resolve().parents[2] / "docs" / "architecture" / "payment-calendar.md"


class TestDuckRunbook(TestCase):
	def test_runbook_mentions_stop_key_and_every_duck_alert(self):
		runbook = RUNBOOK.read_text(encoding="utf-8").split("## Payment Calendar v2 runbook", 1)[1]
		self.assertIn('bench --site "$SITE" set-config pcal_duckdb_disabled 1', runbook)
		self.assertIn("bench set-config -g pcal_duckdb_disabled 1", runbook)
		self.assertIn("50,000 rows per source read", runbook)
		for kind in ALERTS:
			with self.subTest(kind=kind):
				self.assertIn(f"| `{kind}` |", runbook)

	def test_after_uninstall_hook_runs_file_cleanup(self):
		self.assertEqual(
			hooks.after_uninstall, ["jarvis.payment_calendar.duck.files.remove_all_after_uninstall"]
		)
		self.assertFalse(hasattr(hooks, "before_uninstall"))

	def test_runbook_lists_miss_codes_and_host_split_clear_command(self):
		runbook = RUNBOOK.read_text(encoding="utf-8").split("### Check DuckDB metrics and alerts", 1)[1]
		for code in constants.DUCK_MISS_CODES:
			with self.subTest(code=code):
				self.assertIn(f"| `{code}` |", runbook)
		self.assertIn('frappe.cache.execute_command("DEL", host_split_key("READER_HOST"))', runbook)

	def test_runbook_describes_duck_retry_deadline_and_parity_cadence(self):
		runbook = RUNBOOK.read_text(encoding="utf-8").split("## Payment Calendar v2 runbook", 1)[1]
		for text in (
			"`duck_pending`",
			"`retry_expired`",
			"`WRITER_RETRY_FOR_S` (1800 s)",
			"at least 6 days old",
			"at least 8 days old",
			"| `duck_parity_retry_expired` |",
			"| `duck_publish_retry_expired` |",
		):
			with self.subTest(text=text):
				self.assertIn(text, runbook)
		self.assertIn("schedule_idx_duplicate", runbook.split("| `duck_unusable` |", 1)[1].splitlines()[0])

	def test_runbook_removes_duckdb_files_before_revert(self):
		revert = RUNBOOK.read_text(encoding="utf-8").split("### Revert the DuckDB release", 1)[1]
		remove_at = revert.index('rm -r -- "')
		self.assertIn('/private/jarvis_pcal"', revert[remove_at:].splitlines()[0])
		self.assertLess(revert.index("set-config pcal_duckdb_disabled 1"), remove_at)
		self.assertLess(remove_at, revert.index("Revert the PR"))


class TestDuckOps(TestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		if not is_calendar_test_site():
			raise AssertionError("DuckDB operations require the disposable calendar test site.")
		prefix = f"_JPC2_{uuid4().hex[:12]}"
		cls.company, cls.peer = f"{prefix}_a", f"{prefix}_b"
		cls.addClassCleanup(cls._delete_fixtures)
		cls._insert_fixtures()

	@classmethod
	def _insert_fixtures(cls):
		for company in (cls.company, cls.peer):
			frappe.db.sql(
				f"INSERT INTO `{STATE_TABLE}` (name, company, build_version, cache_token) VALUES (%s, %s, %s, %s)",
				(company, company, 1, uuid4().hex),
			)
		frappe.db.commit()

	@classmethod
	def _delete_fixtures(cls):
		frappe.db.rollback()
		frappe.db.sql(f"DELETE FROM `{STATE_TABLE}` WHERE name IN (%s, %s)", (cls.company, cls.peer))
		frappe.db.commit()

	def setUp(self):
		use_test_key(self)
		frappe.db.rollback()
		gate.clear()
		metrics._reset_queue()
		self.addCleanup(metrics._reset_queue)
		self.addCleanup(self._restore_fixtures)
		self.enqueue = self.enterContext(patch.object(frappe, "enqueue", return_value="job"))

	def test_company_trash_deletes_duck_files_wal_and_both_build_names(self):
		families = self._families(self.company, 4)
		peer = self._families(self.peer, 1)
		with patch.object(lifecycle, "_purge_company_index", wraps=lifecycle._purge_company_index) as index:
			lifecycle.on_company_trash(frappe._dict(name=self.company))
		index.assert_called_once_with(self.company)
		self._assert_files(families + peer, exist=True)
		frappe.db.rollback()
		self._assert_files(families + peer, exist=True)
		self.enqueue.assert_not_called()

		lifecycle.on_company_trash(frappe._dict(name=self.company))
		frappe.db.commit()
		self._assert_files(families, exist=False)
		self._assert_files(peer, exist=True)

	def test_purge_never_built_site_no_directory_no_import(self):
		self._isolated_directory()
		with (
			patch("builtins.__import__", side_effect=_without_duckdb),
			patch.object(files, "directory", side_effect=AssertionError("Unexpected directory creation")),
			patch.object(
				files, "existing_directory", side_effect=AssertionError("Unexpected directory check")
			),
		):
			purge.purge_in_transaction(self.company)
			frappe.db.commit()
		self.assertFalse(self.root.exists())

	def test_purge_skips_busy_file_without_wait_and_janitor_retries(self):
		busy, available = self._families(self.company, 2)
		lock_calls = []
		duck_lock = lock.duck_lock

		@contextmanager
		def lock_once(name, *, wait_s=0):
			lock_calls.append((name, wait_s))
			self.assertFalse(frappe.db.exists(purge.DOCTYPE_STATE, self.company))
			if name == busy[0].name:
				raise WriterBusy
			with duck_lock(name, wait_s=wait_s):
				yield

		with patch.object(lock, "duck_lock", lock_once):
			purge.purge_in_transaction(self.company)
			frappe.db.commit()
		self.assertEqual(lock_calls, [(busy[0].name, 0), (available[0].name, 0)])
		self._assert_files((busy,), exist=True)
		self._assert_files((available,), exist=False)

		old = time() - JANITOR_MIN_AGE.total_seconds() - 1
		os.utime(busy[0], (old, old))
		with patch.object(gate, "stopped", return_value=False):
			parity.janitor()
		self._assert_files((busy,), exist=False)

	def test_purge_refuses_unsafe_paths_and_continues(self):
		link, traversal, safe = self._families(self.company, 3)
		peer = self._families(self.peer, 1)
		link[0].unlink()
		link[0].symlink_to(peer[0][0].resolve())
		outside = self.root.parent / traversal[0].name
		self.addCleanup(outside.unlink, missing_ok=True)
		outside.touch()
		frappe.db.sql(
			f"UPDATE `{STATE_TABLE}` SET duck_file_b = %s WHERE name = %s",
			(f"../{outside.name}", self.company),
		)
		frappe.db.commit()

		purge.purge_in_transaction(self.company)
		frappe.db.commit()
		self.assertTrue(link[0].is_symlink())
		self.assertTrue(outside.is_file())
		self._assert_files((safe,), exist=False)
		self._assert_files(peer, exist=True)

	def test_rename_purges_old_name_files(self):
		old = self._families(self.company, 4)
		new = self._families(self.peer, 1)
		lifecycle.on_company_rename(
			frappe._dict(name=self.peer), "after_rename", old=self.company, new=self.peer
		)
		frappe.db.commit()
		self._assert_files(old, exist=False)
		self._assert_files(new, exist=True)

	def test_tdr_sitewide_files(self):
		own = self._families(self.company, 4)
		other = self._families(self.peer, 4)
		doc = frappe._dict(company=self.company)
		with (
			patch.object(lifecycle, "_is_site_wide", return_value=True),
			patch.object(
				lifecycle,
				"_purge_index_for_deletion_record",
				wraps=lifecycle._purge_index_for_deletion_record,
			) as index,
		):
			lifecycle.on_deletion_record(doc, "on_submit")
			frappe.db.commit()
		index.assert_called_once_with(doc)
		self._assert_files(own, exist=False)
		self._assert_files(other, exist=True)
		sitewide = [job for job in self.enqueue.call_args_list if job.args[0].endswith(".purge_sitewide_job")]
		self.assertEqual(len(sitewide), 1)
		sql = frappe.db.sql

		def fixture_companies(query, *args, **kwargs):
			if query == f"SELECT name FROM `{STATE_TABLE}` ORDER BY name":
				return sql(
					f"SELECT name FROM `{STATE_TABLE}` WHERE name IN (%s, %s) ORDER BY name",
					(self.company, self.peer),
				)
			return sql(query, *args, **kwargs)

		# The job must not purge data that belongs to another test.
		with patch.object(frappe.db, "sql", side_effect=fixture_companies):
			self.assertEqual(frappe.get_attr(sitewide[0].args[0])(), 1)
		self._assert_files(other, exist=False)

	def test_purge_keeps_host_leases(self):
		host = f"pcal-test-{uuid4().hex}"
		shared = (*read.reader_keys(host), gate.host_split_key(host))
		prefixed = keys.key(self.company, "duck_turn_owner")
		cache = frappe.cache
		self.addCleanup(cache.delete, prefixed, *shared)
		for key in (prefixed, *shared):
			self.assertTrue(cache.set(key, "test", nx=True, ex=300))
		# These keys already have their final form. Frappe's exists adds a site prefix.
		self.assertEqual(cache.execute_command("EXISTS", prefixed, *shared), 1 + len(shared))

		purge.purge_in_transaction(self.company)
		frappe.db.commit()
		job = self.enqueue.call_args
		frappe.get_attr(job.args[0])(**{k: job.kwargs[k] for k in ("company", "versions")})
		self.assertFalse(cache.execute_command("EXISTS", prefixed))
		self.assertEqual(cache.execute_command("EXISTS", *shared), len(shared))

	def test_delta_queues_turn_only_after_normal_slice_commit_with_triggers(self):
		slice_ = delta._Slice(frappe._dict(company=self.company, lock=Mock(spec=HeldLock), target=None))
		slice_.ple = slice_.invoice = {"done": True}
		slice_.pos = Mock()
		with (
			patch.object(slice_, "_marks", return_value={}),
			patch.object(slice_, "_recompute_sides", return_value=set()),
			patch.object(slice_, "_seen", return_value=set()),
			patch.object(gate, "stopped") as stopped,
			patch.object(jobs, "enqueue_turn") as enqueue,
		):
			for enabled, target, commit, disabled, expected in (
				(False, None, True, False, 0),
				(True, 1, True, False, 0),
				(True, None, False, False, 0),
				(True, None, True, True, 0),
				(True, None, True, False, 1),
			):
				with self.subTest(enabled=enabled, target=target, commit=commit, disabled=disabled):
					slice_.target = target
					slice_.ple = slice_.invoice = {"done": True}
					stopped.return_value = disabled
					with switches.triggers_on_in_test(enabled):
						with patch.object(frappe.db, "commit"):
							self.assertEqual(slice_._finish(), delta.DONE)
							enqueue.assert_not_called()
						if commit:
							frappe.db.commit()
						else:
							frappe.db.rollback()
					self.assertEqual(enqueue.call_count, expected)
					if expected:
						enqueue.assert_called_once_with(self.company)

	def test_metrics_line_reason_codes_no_names(self):
		digest = read_log.company_digest(self.company)
		with (
			patch.object(frappe, "logger") as logger,
			patch.object(gate, "stopped", return_value=False),
			patch.object(gate, "site_ok", return_value=(False, "site_not_ok")),
		):
			for op, job in self._measured_jobs():
				with self.subTest(op=op):
					logger.reset_mock()
					job()
					logger.return_value.info.assert_called_once()
					line = logger.return_value.info.call_args.args[0]
					prefix, *pairs = line.split()
					fields = dict(pair.split("=", 1) for pair in pairs)
					self.assertEqual(prefix, "pcal2_metrics")
					self.assertEqual(fields["op"], op)
					self.assertEqual(fields["company"], digest)
					self.assertTrue(fields["rows"].isdecimal())
					self.assertTrue(fields["ms"].isdecimal())
					self.assertRegex(fields["outcome"], r"^[a-z_]+$")
					self.assertNotIn(self.company, line)
			for code in constants.DUCK_MISS_CODES:
				with self.subTest(code=code):
					answers = {
						("Receivable", "posting"): {
							"2026-12": book_sources.BookAnswer("live", {}, "ready", duck_miss=code)
						}
					}
					metrics.metrics_line(
						"api_v2.get_calendar", self.company, **book_sources.call_sources(answers)
					)
					line = logger.return_value.info.call_args.args[0]
					self.assertIn(f"duck_miss=2026-12:posting:{code}", line)
					self.assertNotIn(self.company, line)

	def test_each_alert_once_per_day(self):
		cache = frappe.cache
		digest = read_log.company_digest(self.company)
		windows = {kind: read_log._window_key(f"pcal2:{kind}", digest) for kind in ALERTS}
		self.addCleanup(cache.delete, *windows.values())
		with (
			patch.object(frappe, "log_error") as log,
			patch.object(read_log, "close_window", wraps=read_log.close_window) as close,
		):
			for kind, key in windows.items():
				with self.subTest(kind=kind):
					log.reset_mock()
					close.reset_mock()
					for _ in range(2):
						metrics.queue_alert(kind, self.company, self.company)
						metrics.flush_alerts()
					log.assert_called_once_with(
						title=metrics.error_title(kind), message=f"company={digest} withheld"
					)
					close.assert_called_once_with(f"pcal2:{kind}", digest, 86_400)
					self.assertGreater(cache.ttl(key), 0)

	def test_jobs_flush_alerts_after_commit(self):
		order = Mock()
		order.commit.side_effect = frappe.db.commit
		order.rollback.side_effect = frappe.db.rollback
		self._isolated_directory()
		extra = (
			partial(build.start_build, self.company, "manual"),
			partial(build.publish, self.company, "build", "nonce"),
			partial(jobs.identity_rebuild, self.company, "identity"),
			jobs.scheduled_turns,
			parity.weekly,
			parity.janitor,
		)
		with (
			patch.object(gate, "stopped", return_value=False),
			patch.object(gate, "site_ok", return_value=(False, "site_not_ok")),
			patch.object(jobs, "_active_companies", return_value=[]),
			patch.object(frappe.db, "commit", order.commit),
			patch.object(frappe.db, "rollback", order.rollback),
			patch.object(metrics, "flush_alerts", order.flush),
		):
			for job in (*[job for _, job in self._measured_jobs()], *extra):
				with self.subTest(job=job):
					order.reset_mock()
					job()
					order.flush.assert_called_once_with()
					self.assertEqual(order.mock_calls[-2:], [call.rollback(), call.flush()])
			order.reset_mock()
			with patch.object(jobs, "_restore", side_effect=lambda *args: frappe.db.commit() or "started"):
				self.assertEqual(jobs.restore(self.company, "nonce", "host"), "started")
			self.assertEqual(order.mock_calls, [call.commit(), call.rollback(), call.flush()])

	def test_scheduled_errors_log_once_per_operation_and_class_per_window(self):
		with (
			patch.object(gate, "stopped", return_value=False),
			patch.object(gate, "site_ok", return_value=(True, None)),
			patch.object(frappe.db, "sql", return_value=[(self.company,)]),
			patch.object(build, "_committed", side_effect=ValueError(self.company)),
			patch.object(frappe, "log_error") as log,
			patch.object(index_jobs.redis_slots, "claim", side_effect=[True, False, True, False]) as claim,
		):
			for job, operation in (
				(jobs.scheduled_turns, "duck_scheduled_turns"),
				(parity.weekly, "duck_parity_weekly"),
			):
				with self.subTest(operation=operation):
					log.reset_mock()
					claim.reset_mock()
					job()
					job()
					log.assert_called_once()
					title = f"jarvis.payment_calendar.{operation}"
					self.assertEqual(log.call_args.kwargs["title"], title)
					self.assertEqual(log.call_args.kwargs["message"], "Scheduled step failed: ValueError")
					key = frappe.cache.make_key(f"{title}:scheduled_error:ValueError")
					self.assertEqual(claim.call_args_list, [call(key, "1", metrics.ALERT_WINDOW_S)] * 2)

	def _restore_fixtures(self):
		self._delete_fixtures()
		self._insert_fixtures()

	def _isolated_directory(self):
		if not hasattr(self, "root"):
			base = Path(frappe.get_site_path("private", DIR_NAME))
			area = self.enterContext(TemporaryDirectory(prefix="_JPC2_", dir=base.parent))
			self.root = Path(area) / DIR_NAME
			get_site_path = frappe.get_site_path

			def test_path(*parts):
				return str(self.root) if parts == ("private", DIR_NAME) else get_site_path(*parts)

			self.enterContext(patch.object(frappe, "get_site_path", test_path))

	def _families(self, company, count):
		self._isolated_directory()
		files.directory()
		names = [files.new_name() for _ in range(count)]
		families = [files.family(name) for name in names]
		for family in families:
			for path in family:
				self.addCleanup(path.unlink, missing_ok=True)
				path.touch()
		frappe.db.sql(
			f"UPDATE `{STATE_TABLE}` SET duck_file_a = %s, duck_file_b = %s, "
			"duck_build_file = %s, duck_build_file2 = %s WHERE name = %s",
			(*names, *([None] * (4 - count)), company),
		)
		frappe.db.commit()
		return families

	def _assert_files(self, families, *, exist):
		for family in families:
			for path in family:
				self.assertEqual(path.exists(), exist, path.name)

	def _measured_jobs(self):
		return (
			("duck_build_slice", partial(build.run_build_slice, self.company, "build")),
			("duck_turn", partial(refresh.run_turn, self.company)),
			("duck_parity", partial(parity.check, self.company, "active", name="file", nonce="nonce")),
			("duck_restore", partial(jobs.restore, self.company, "nonce", "host")),
		)


def _without_duckdb(name, *args, **kwargs):
	if name == "duckdb" or name.startswith("duckdb."):
		raise AssertionError("Unexpected DuckDB import")
	return original_import(name, *args, **kwargs)
