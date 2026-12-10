"""R1a-AC140: the jobs module of the open-item index, the only module that enqueues (design 7, S-7, B7).

Nothing here enqueues a real job: `frappe.enqueue` and the RQ job lookup are patched, and the tests assert the
call (queue, timeout, job id, dedupe, arguments).

Run ONLY on the test site:
    bench --site test_jarvis run-tests --module jarvis.tests.test_pcal_v2_jobs
"""

import importlib
import importlib.util
import secrets
from datetime import datetime, timedelta, timezone
from unittest import TestCase
from unittest.mock import MagicMock, Mock, patch

import frappe
from frappe.utils import CallbackManager, background_jobs
from redis.exceptions import ConnectionError as RedisConnectionError
from rq.exceptions import InvalidJobOperation, NoSuchJobError

from jarvis.payment_calendar import read_log
from jarvis.payment_calendar.open_index import constants, jobs, metrics, rebuild, state
from jarvis.payment_calendar.v2 import jobs as v2_jobs
from jarvis.payment_calendar.v2.args import Args
from jarvis.payment_calendar.v2.errors import TemporarilyUnavailable
from jarvis.tests._frappe_local import patch_local

KEY = "k" * 44
PKG = "jarvis.payment_calendar.open_index"
# Job modules that are not in the tree yet. `test_methods_resolve` checks their paths only. T10-T13 are merged,
# so every job target must import and resolve.
NOT_MERGED_YET: set[str] = set()


def _company() -> str:
	return f"_JPC2_Jobs Co {secrets.token_hex(6)}"


def _job(status="queued", age=timedelta(0)):
	job = MagicMock()
	job.get_status.return_value = status
	job.enqueued_at = datetime.now(timezone.utc) - age
	return job


class JobsCase(TestCase):
	def setUp(self):
		patcher = patch.dict(frappe.conf, {"encryption_key": frappe.conf.get("encryption_key") or KEY})
		patcher.start()
		self.addCleanup(patcher.stop)
		self.enqueue = patch.object(frappe, "enqueue", return_value=MagicMock()).start()
		self.get_job = patch.object(jobs, "get_job", return_value=None).start()
		self.addCleanup(patch.stopall)
		metrics._reset_queue()
		self.addCleanup(metrics._reset_queue)
		self.company = _company()
		self.digest = read_log.company_digest(self.company)
		self.hash = jobs.company_hash(self.company)

	def _call(self):
		self.assertEqual(self.enqueue.call_count, 1)
		return self.enqueue.call_args

	# --- queues, timeouts, methods ----------------------------------------------------------------

	def test_queues_and_timeouts(self):
		cases = (
			(lambda: jobs.enqueue_delta(self.company), "job_entries.job_delta", "default", 150),
			(lambda: jobs.enqueue_reconcile(self.company, True), "job_entries.job_reconcile", "default", 150),
			(
				lambda: jobs.enqueue_rebuild_slice(self.company, 77),
				"job_entries.job_rebuild_slice",
				"long",
				300,
			),
			(lambda: jobs.enqueue_purge_rows(self.company, [5, 6]), "purge.", "long", 300),
			(lambda: jobs.enqueue_janitor(self.company), "purge.", "long", 300),
		)
		for call, module, queue, timeout in cases:
			with self.subTest(module=module):
				self.enqueue.reset_mock()
				self.assertTrue(call())
				args, kwargs = self._call()
				self.assertIsInstance(args[0], str)
				self.assertTrue(args[0].startswith(f"{PKG}.{module}"), args[0])
				self.assertEqual(kwargs["queue"], queue)
				self.assertEqual(kwargs["timeout"], timeout)
				self.assertIs(kwargs["enqueue_after_commit"], False)
				self.assertIs(kwargs["deduplicate"], True)

	def test_arguments_and_no_user(self):
		jobs.enqueue_delta(self.company)
		kwargs = self._call().kwargs
		self.assertEqual((kwargs["company"], kwargs["requeued"]), (self.company, False))
		self.enqueue.reset_mock()
		jobs.enqueue_delta(self.company, requeued=True)
		self.assertIs(self._call().kwargs["requeued"], True)
		self.enqueue.reset_mock()
		jobs.enqueue_reconcile(self.company, False)
		kwargs = self._call().kwargs
		self.assertEqual((kwargs["company"], kwargs["full"]), (self.company, False))
		self.enqueue.reset_mock()
		jobs.enqueue_rebuild_slice(self.company, 123456789)
		kwargs = self._call().kwargs
		self.assertEqual((kwargs["company"], kwargs["build_version"]), (self.company, 123456789))
		self.enqueue.reset_mock()
		jobs.enqueue_purge_rows(self.company, {9, 4})
		kwargs = self._call().kwargs
		self.assertEqual((kwargs["company"], kwargs["versions"]), (self.company, [4, 9]))
		self.enqueue.reset_mock()
		jobs.enqueue_janitor(self.company)
		kwargs = self._call().kwargs
		self.assertEqual(kwargs["company"], self.company)
		self.assertEqual(set(kwargs) & {"versions", "build_version", "full", "requeued"}, set())
		for name in ("user", "actor", "session_user"):
			self.assertNotIn(name, kwargs)

	def test_expected_method_paths(self):
		self.assertEqual(
			jobs.METHODS,
			{
				"delta": f"{PKG}.job_entries.job_delta",
				"rebuild": f"{PKG}.job_entries.job_rebuild_slice",
				"reconcile": f"{PKG}.job_entries.job_reconcile",
				"purge_rows": f"{PKG}.purge.purge_rows_job",
				"purge_sitewide": f"{PKG}.purge.purge_sitewide_job",
				"janitor": f"{PKG}.purge.janitor_job",
			},
		)

	def test_methods_resolve(self):
		pending = set()
		for module, path in jobs.METHODS.items():
			dotted, _, name = path.rpartition(".")
			if importlib.util.find_spec(dotted) is None:
				pending.add(module)
				continue
			self.assertTrue(callable(getattr(importlib.import_module(dotted), name, None)), path)
		self.assertLessEqual(pending, NOT_MERGED_YET)

	def test_jobs_module_imports_no_job_target(self):
		# No import cycle: the targets are dotted strings, never imported by jobs.py.
		source = importlib.util.find_spec(jobs.__name__).origin
		with open(source) as handle:
			text = handle.read()
		for module in ("delta", "rebuild", "reconcile", "purge", "rebuild_flip"):
			self.assertNotIn(f"import {module}", text)
			self.assertNotIn(f"open_index.{module} import", text)

	# --- job id and dedupe ------------------------------------------------------------------------

	def test_job_id_has_digest_not_name(self):
		calls = (
			(lambda: jobs.enqueue_delta(self.company), "pcal2:delta:"),
			(lambda: jobs.enqueue_reconcile(self.company, False), "pcal2:reconcile:"),
			(lambda: jobs.enqueue_reconcile(self.company, True), "pcal2:reconcile_full:"),
			(lambda: jobs.enqueue_rebuild_slice(self.company, 1), "pcal2:rebuild:"),
			(lambda: jobs.enqueue_purge_rows(self.company, [1]), "pcal2:purge_rows:"),
			(lambda: jobs.enqueue_janitor(self.company), "pcal2:janitor:"),
		)
		ids = set()
		for call, prefix in calls:
			with self.subTest(prefix=prefix):
				self.enqueue.reset_mock()
				call()
				job_id = self._call().kwargs["job_id"]
				self.assertTrue(job_id.startswith(prefix + self.hash), job_id)
				self.assertNotEqual(self.hash, self.digest)  # BN-17: a plain hash, never the HMAC digest
				self.assertNotIn(self.company, job_id)
				self.assertNotIn("Jobs Co", job_id)
				ids.add(job_id)
		self.assertEqual(len(ids), len(calls))

	def test_job_id_is_stable_per_company(self):
		jobs.enqueue_delta(self.company)
		first = self._call().kwargs["job_id"]
		self.enqueue.reset_mock()
		jobs.enqueue_delta(self.company)
		self.assertEqual(self._call().kwargs["job_id"], first)
		self.enqueue.reset_mock()
		jobs.enqueue_delta(_company())
		self.assertNotEqual(self._call().kwargs["job_id"], first)

	def test_purge_job_id_differs_per_version_set(self):
		jobs.enqueue_purge_rows(self.company, [1, 2])
		first = self._call().kwargs["job_id"]
		self.enqueue.reset_mock()
		jobs.enqueue_purge_rows(self.company, [2, 1])
		self.assertEqual(self._call().kwargs["job_id"], first)
		self.enqueue.reset_mock()
		jobs.enqueue_purge_rows(self.company, [3])
		self.assertNotEqual(self._call().kwargs["job_id"], first)

	def test_job_id_and_dedupe_without_encryption_key(self):
		"""MNT-m10 (BN-41): the id is a plain hash, so a site with no encryption key keeps its deduplication."""
		with patch.dict(frappe.conf, {"encryption_key": None}):
			for call in (
				lambda: jobs.enqueue_delta(self.company),
				lambda: jobs.enqueue_reconcile(self.company, True),
				lambda: jobs.enqueue_rebuild_slice(self.company, 1),
				lambda: jobs.enqueue_purge_rows(self.company, [1]),
				lambda: jobs.enqueue_janitor(self.company),
			):
				self.enqueue.reset_mock()
				self.assertTrue(call())
				kwargs = self._call().kwargs
				self.assertIn(self.hash, kwargs["job_id"])
				self.assertNotIn(self.company, kwargs["job_id"])
				self.assertIs(kwargs["deduplicate"], True)

	def test_rebuild_job_id_holds_the_build_version(self):
		"""CDX-3: a slice of a purged build that still waits must not hide the first fill of the new build."""
		jobs.enqueue_rebuild_slice(self.company, 111)
		old = self._call().kwargs["job_id"]
		self.enqueue.reset_mock()
		jobs.enqueue_rebuild_slice(self.company, 222)
		new = self._call().kwargs["job_id"]
		self.enqueue.reset_mock()
		jobs.enqueue_rebuild_slice(self.company, 111)
		self.assertNotEqual(old, new)
		self.assertEqual(self._call().kwargs["job_id"], old)  # the same build still deduplicates
		self.assertTrue(new.endswith(":222"))

	def test_purge_then_first_fill_with_the_old_slice_still_queued(self):
		"""Frappe's own dedupe: an id that is queued drops the second enqueue. Different build, different id."""
		seen = set()

		def fake_enqueue(method, *, job_id=None, deduplicate=False, **kwargs):
			if deduplicate and job_id in seen:
				return None
			seen.add(job_id)
			return MagicMock()

		self.enqueue.side_effect = fake_enqueue
		self.assertTrue(jobs.enqueue_rebuild_slice(self.company, 111))  # the old build's slice, still queued
		self.assertTrue(jobs.enqueue_rebuild_slice(self.company, 222))  # purge + first fill: a new build
		self.assertFalse(
			jobs.enqueue_rebuild_slice(self.company, 222)
		)  # the same build is still deduplicated

	def test_sitewide_purge_enqueue(self):
		self.assertTrue(jobs.enqueue_sitewide_purge())
		args, kwargs = self._call()
		self.assertEqual(args[0], f"{PKG}.purge.purge_sitewide_job")
		self.assertEqual(
			(kwargs["queue"], kwargs["timeout"], kwargs["job_id"], kwargs["deduplicate"]),
			("long", 300, f"pcal2:purge_sitewide:{read_log.SITE_DIGEST}", True),
		)
		self.assertIs(kwargs["enqueue_after_commit"], False)
		self.assertNotIn("company", kwargs)

	def test_sitewide_purge_dedupe_drop_is_false_without_alert(self):
		self.enqueue.return_value = None
		self.assertFalse(jobs.enqueue_sitewide_purge())
		self.assertEqual(self._alerts(), {})

	def test_enqueue_failure_queues_an_alert_by_class(self):
		self.enqueue.side_effect = ConnectionError(f"redis down for {self.company}")
		self.assertFalse(jobs.enqueue_delta(self.company))
		self.enqueue.assert_called_once()
		self.assertEqual(self._alerts(), {("enqueue_failed", self.digest): "enqueue_failed op=delta"})
		metrics._reset_queue()
		self.enqueue.reset_mock()
		self.assertFalse(jobs.enqueue_sitewide_purge())
		self.enqueue.assert_called_once()
		self.assertEqual(
			self._alerts(), {("enqueue_failed", read_log.SITE_DIGEST): "enqueue_failed op=purge_sitewide"}
		)

	def test_dedupe_drop_returns_false(self):
		self.enqueue.return_value = None
		self.assertFalse(jobs.enqueue_delta(self.company))

	# --- a job that queues its own next step ------------------------------------------------------

	def test_continuation_from_own_running_job_skips_dedupe(self):
		# The running job holds the id in state "started": frappe's dedupe would drop its own next step.
		running = frappe._dict(method=jobs.METHODS["delta"], kwargs={"company": self.company})
		with patch_local("job", running):
			jobs.enqueue_delta(self.company)
		self.assertNotIn("job_id", self._call().kwargs)
		self.assertIsNot(self._call().kwargs.get("deduplicate"), True)

	def test_continuation_id_differs_from_running_id(self):
		jobs.enqueue_rebuild_slice(self.company, 77)
		first_id = self._call().kwargs["job_id"]
		self.enqueue.reset_mock()
		running = frappe._dict(
			method=jobs.METHODS["rebuild"], kwargs={"company": self.company, "build_version": 77}
		)
		with patch_local("job", running):
			jobs.enqueue_rebuild_slice(self.company, 77, slice_seq=1)
		kwargs = self._call().kwargs
		self.assertEqual(kwargs["job_id"], f"{first_id}:1")
		self.assertTrue(kwargs["deduplicate"])

	def test_queued_past_backlog_after_alerts_once(self):
		row = state.IndexState(company=self.company, building_version=77, rebuild_checkpoint={"slice_seq": 2})
		self.get_job.return_value = _job("queued", timedelta(minutes=59))
		rebuild.check_waiting(row)
		self.assertEqual(self._alerts(), {})
		self.get_job.return_value = _job("queued", timedelta(minutes=61))
		rebuild.check_waiting(row)
		rebuild.check_waiting(row)
		self.assertEqual(list(self._alerts()), [("queue_backlog", self.digest)])
		self.get_job.assert_called_with(f"pcal2:rebuild:{self.hash}:77:2")

	def test_other_job_or_company_still_dedupes(self):
		for job in (
			frappe._dict(method=jobs.METHODS["rebuild"], kwargs={"company": self.company}),
			frappe._dict(method=jobs.METHODS["delta"], kwargs={"company": _company()}),
		):
			self.enqueue.reset_mock()
			with patch_local("job", job):
				jobs.enqueue_delta(self.company)
			kwargs = self._call().kwargs
			self.assertTrue(kwargs["job_id"].startswith("pcal2:delta:"))
			self.assertIs(kwargs["deduplicate"], True)

	# --- failures ---------------------------------------------------------------------------------

	def test_enqueue_retries_when_finished_job_disappears(self):
		for error in (InvalidJobOperation, NoSuchJobError):
			with self.subTest(error=error):
				self.enqueue.reset_mock()
				self.enqueue.side_effect = [error, Mock()]
				self.assertTrue(jobs.enqueue_delta(self.company))
				self.assertEqual(self.enqueue.call_count, 2)
				first, second = self.enqueue.call_args_list
				self.assertEqual(first, second)
				self.assertEqual(self._alerts(), {})

	def test_enqueue_retry_can_deduplicate_without_alert(self):
		self.enqueue.side_effect = [InvalidJobOperation, None]
		self.assertFalse(jobs.enqueue_delta(self.company))
		self.assertEqual(self.enqueue.call_count, 2)
		self.assertEqual(self._alerts(), {})

	def test_enqueue_retry_failure_queues_one_alert(self):
		self.enqueue.side_effect = [InvalidJobOperation, InvalidJobOperation]
		self.assertFalse(jobs.enqueue_delta(self.company))
		self.assertEqual(self.enqueue.call_count, 2)
		self.assertEqual(self._alerts(), {("enqueue_failed", self.digest): "enqueue_failed op=delta"})

	def test_enqueue_error_is_logged_by_class_and_false(self):
		self.enqueue.side_effect = ConnectionError(f"redis down for {self.company}")
		logger = MagicMock()
		with patch.object(frappe, "logger", return_value=logger):
			self.assertFalse(jobs.enqueue_delta(self.company))
		logger.error.assert_called_once()
		message = " ".join(str(part) for part in logger.error.call_args.args)
		self.assertIn("ConnectionError", message)
		self.assertNotIn(self.company, message)

	def test_job_deadline_is_not_swallowed(self):
		self.enqueue.side_effect = TimeoutError("deadline")
		with self.assertRaises(TimeoutError):
			jobs.enqueue_delta(self.company)
		self.enqueue.assert_called_once()
		self.assertEqual(self._alerts(), {})

	def test_enqueue_retry_deadline_is_not_swallowed(self):
		self.enqueue.side_effect = [InvalidJobOperation, TimeoutError("deadline")]
		with self.assertRaises(TimeoutError):
			jobs.enqueue_delta(self.company)
		self.assertEqual(self.enqueue.call_count, 2)
		self.assertEqual(self._alerts(), {})

	# --- queue backlog ----------------------------------------------------------------------------

	def _alerts(self) -> dict:
		return dict(getattr(frappe.local, metrics.LOCAL_QUEUE, {}))

	def test_queue_backlog_alert(self):
		stale = timedelta(minutes=61)
		self.get_job.return_value = _job("queued", stale)
		jobs.enqueue_delta(self.company)
		self.assertEqual(list(self._alerts()), [("queue_backlog", self.digest)])
		self.assertEqual(self.enqueue.call_count, 1)

	def test_no_backlog_alert_when_job_is_young_or_not_queued(self):
		stale = timedelta(minutes=61)
		for job in (
			None,
			_job("queued", timedelta(minutes=59)),
			_job("started", stale),
			_job("finished", stale),
		):
			self.get_job.return_value = job
			jobs.enqueue_delta(self.company)
			self.assertEqual(self._alerts(), {})

	def test_backlog_with_naive_utc_timestamp(self):
		job = _job("queued")
		job.enqueued_at = datetime.utcnow() - timedelta(minutes=61)
		self.get_job.return_value = job
		jobs.enqueue_delta(self.company)
		self.assertEqual(len(self._alerts()), 1)

	def test_backlog_looks_up_the_job_id_it_enqueues(self):
		jobs.enqueue_rebuild_slice(self.company, 1)
		self.assertEqual(self.get_job.call_args.args[0], self._call().kwargs["job_id"])

	def test_backlog_lookup_failure_never_blocks_enqueue(self):
		self.get_job.side_effect = ConnectionError("redis")
		self.assertTrue(jobs.enqueue_delta(self.company))
		self.assertEqual(self._alerts(), {})

	def test_stale_after_by_major(self):
		with patch.object(frappe, "__version__", "15.1.0"):
			self.assertEqual(jobs.major(), "15")
		with patch.object(frappe, "__version__", "16.2.0"):
			self.assertEqual(jobs.major(), "16")
		# A major the table does not know uses the longer limit.
		with patch.object(frappe, "__version__", "17.0.0"):
			self.assertEqual(jobs.stale_after(), max(constants.STALE_AFTER.values()))

	def test_no_scheduler_entry_and_no_whitelist(self):
		from jarvis import hooks

		self.assertNotIn(
			"open_index", repr(hooks.scheduler_events), "Keep open_index paths out of scheduler_events"
		)
		with open(importlib.util.find_spec(jobs.__name__).origin) as handle:
			self.assertNotIn("@frappe.whitelist", handle.read())


class FixedIdJobsCase(TestCase):
	def _read_jobs(self):
		company = "Company"
		digest = jobs.company_hash(company)
		return (
			(
				v2_jobs.enqueue_compute_month,
				(company, "calendar", "2026-12", "posting"),
				f"pcal2:compute:{digest}:calendar:2026-12:posting",
			),
			(v2_jobs.enqueue_updating, (company, 17), f"pcal2:updating:{digest}:17"),
			(
				v2_jobs.enqueue_restricted,
				("reader", company, "get_overview", Args(company=company), "key", "token"),
				"token",
			),
		)

	def test_read_jobs_retry_if_finished_job_disappears(self):
		with patch.object(frappe, "cache") as cache:
			cache.make_key.return_value = b"failure-key"
			cache.get.return_value = None
			for submit, args, job_id in self._read_jobs():
				with (
					self.subTest(job=submit.__name__),
					patch.object(frappe, "enqueue", side_effect=[InvalidJobOperation, None]) as enqueue,
				):
					result = submit(*args)
					self.assertEqual(enqueue.call_count, 2)
					first, second = enqueue.call_args_list
					self.assertEqual(first, second)
					self.assertEqual(first.kwargs["job_id"], job_id)
					self.assertIs(first.kwargs["deduplicate"], True)
					if submit is not v2_jobs.enqueue_restricted:
						self.assertEqual(result, job_id)

	def test_read_jobs_are_unavailable_if_retry_also_fails(self):
		with patch.object(frappe, "cache") as cache:
			cache.make_key.return_value = b"failure-key"
			cache.get.return_value = None
			for submit, args, _ in self._read_jobs():
				with (
					self.subTest(job=submit.__name__),
					patch.object(
						frappe, "enqueue", side_effect=[InvalidJobOperation, InvalidJobOperation]
					) as enqueue,
				):
					with self.assertRaises(TemporarilyUnavailable):
						submit(*args)
					self.assertEqual(enqueue.call_count, 2)

	def test_first_fill_retry_registers_one_after_commit_callback(self):
		company = "Company"
		job_id = f"pcal2:first_fill:{jobs.company_hash(company)}"
		old_job = _job("finished")
		old_job.delete.side_effect = InvalidJobOperation
		queue = Mock(count=0)
		with (
			patch.object(frappe.db, "after_commit", CallbackManager()),
			patch.object(background_jobs, "get_job", side_effect=[old_job, None]) as get_job,
			patch.object(background_jobs, "get_queue", return_value=queue),
			patch.object(background_jobs, "_check_queue_size"),
		):
			self.addCleanup(frappe.db.after_commit.reset)
			v2_jobs.enqueue_first_fill(company)
			self.assertEqual(get_job.call_count, 2)
			get_job.assert_called_with(job_id)
			old_job.delete.assert_called_once_with()
			self.assertEqual(len(frappe.db.after_commit._functions), 1)
			queue.enqueue_call.assert_not_called()
			frappe.db.after_commit.run()
		queue.enqueue_call.assert_called_once()
		request = queue.enqueue_call.call_args.kwargs
		self.assertEqual(request["job_id"], background_jobs.create_job_id(job_id))
		self.assertEqual(request["kwargs"]["method"], v2_jobs.FIRST_FILL_METHOD)
		self.assertEqual(request["kwargs"]["kwargs"], {"company": company})


class RestrictedJobsCase(TestCase):
	def test_enqueue_restricted_maps_redis_connection_error(self):
		with (
			patch.object(frappe, "enqueue", side_effect=RedisConnectionError),
			self.assertRaises(TemporarilyUnavailable),
		):
			v2_jobs.enqueue_restricted(
				"reader", "Company", "get_overview", Args(company="Company"), "key", "token"
			)
