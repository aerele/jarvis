"""Exercise the Desk RQ Job list and cleanup patch on test_jarvis under the test lock."""

import json
from contextlib import redirect_stdout
from dataclasses import asdict
from io import StringIO
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

import frappe
from frappe.core.doctype.rq_job import rq_job
from frappe.utils.background_jobs import create_job_id, get_queue
from redis.exceptions import RedisError
from rq.job import Job, JobStatus

from jarvis.api_errors import is_jarvis_error
from jarvis.patches import v2_36_remove_unserializable_pcal_rq_jobs as cleanup
from jarvis.payment_calendar import read_log
from jarvis.payment_calendar.open_index import metrics
from jarvis.payment_calendar.v2 import jobs, key_lists
from jarvis.payment_calendar.v2.args import Args
from jarvis.tests._frappe_local import patch_local


class TestPaymentCalendarRQJobJSON(TestCase):
	def setUp(self):
		if getattr(frappe.local, "site", None) != "test_jarvis":
			self.skipTest("Requires test_jarvis")
		self.addCleanup(frappe.set_user, frappe.session.user)
		frappe.set_user("Administrator")
		self.token = uuid4().hex

	def test_rq_job_list_and_failed_job_cleanup(self):
		default = get_queue("default")
		short = get_queue("short")
		args = Args(company="Test Company", sort="outstanding")
		binding = key_lists.Binding(args, "digest", "list-key", {"user": "test-user"}, "capacity-key")
		deferred = self._make_job(
			default,
			"pcal2:restricted:deferred",
			jobs.RESTRICTED_METHOD,
			{"args": asdict(args)},
			deferred=True,
		)
		restricted = self._make_job(default, "pcal2:restricted:old", jobs.RESTRICTED_METHOD, {"args": args})
		key_list = self._make_job(short, "pcal2:key-list:old", jobs.KEY_LIST_METHOD, {"binding": binding})
		with patch_local("site", "test_jarvis2"):
			other_site = self._make_job(
				default, "pcal2:restricted:old", jobs.RESTRICTED_METHOD, {"args": args}
			)
		other_job = self._make_job(short, "unrelated", "frappe.utils.now", {})
		ids = [restricted, key_list, other_site, other_job, deferred]

		if int(frappe.__version__.split(".")[0]) >= 16:
			rows = {
				row.name: json.loads(row.arguments)["kwargs"]
				for row in rq_job.RQJob.get_list(filters=[["RQ Job", "name", "in", ids]])
			}
			self.assertEqual(rows[deferred], {"args": asdict(args)})
			self.assertEqual(rows[restricted], {"args": asdict(args)})
			self.assertEqual(
				rows[key_list],
				{
					"binding": {
						"args": asdict(args),
						"digest": "digest",
						"key": "list-key",
						"capacity_key": "capacity-key",
					}
				},
			)
			self.assertIn(other_job, rows)
			self.assertNotIn(other_site, rows)

		logger = self.enterContext(patch.object(frappe, "logger"))
		for expected_removed in (2, 0):
			with self.subTest(expected_removed=expected_removed), redirect_stdout(StringIO()) as output:
				logger.reset_mock()
				cleanup.execute()
				message = f"Removed {expected_removed} failed Payment Calendar RQ jobs"
				self.assertEqual(output.getvalue().strip(), message)
				logger.assert_called_once_with("payment_calendar")
				logger.return_value.info.assert_called_once_with(message)
				remaining = Job.fetch_many(ids, connection=default.connection)
				self.assertEqual(
					[job.id if job else None for job in remaining],
					[None, None, other_site, other_job, deferred],
				)
				self.assertNotIn(restricted, default.failed_job_registry)
				self.assertNotIn(key_list, short.failed_job_registry)
				self.assertIn(other_site, default.failed_job_registry)
				self.assertIn(other_job, short.failed_job_registry)
				self.assertIn(deferred, default.deferred_job_registry)
				self.assertNotIn(deferred, default.get_job_ids())

	def test_malformed_binding_writes_compute_failed_error_log(self):
		company = f"RQ Job JSON test {self.token}"
		failure = jobs.read_job_failure_key(company, "key_list", self.token)
		self.addCleanup(jobs.clear_read_job_failure, failure)
		with (
			patch.dict(
				frappe.conf, {"encryption_key": frappe.conf.get("encryption_key") or "rq-job-json-test"}
			),
			patch_local(metrics.LOCAL_QUEUE, {}),
			patch_local(metrics.LOCAL_BUILDS, {}),
		):
			digest = read_log.company_digest(company)
			self.addCleanup(frappe.cache.delete, read_log._window_key("pcal2:compute_failed", digest))
			logs = self._record_error_logs()
			key_lists.build(company, {"digest": self.token}, "outstanding")
		row = self._get_error_log(logs)
		self.assertEqual(row.method, "jarvis.payment_calendar.compute_failed")
		self.assertEqual(row.error.split("\n", 1)[0], f"company={digest} key_list_failed class=TypeError")

	def test_redis_cleanup_error_is_forwarded(self):
		logs = self._record_error_logs()
		with (
			patch.object(cleanup, "get_redis_conn", side_effect=RedisError("Test Redis failure")),
			patch.object(frappe, "logger") as logger,
			redirect_stdout(StringIO()) as output,
		):
			cleanup.execute()
		message = (
			"Payment Calendar RQ cleanup stopped on a Redis error after removing 0 jobs. "
			"Re-run the patch with "
			"bench --site <site> execute jarvis.patches.v2_36_remove_unserializable_pcal_rq_jobs.execute"
		)
		self.assertNotIn("Removed 0 failed Payment Calendar RQ jobs", output.getvalue())
		self.assertIn(message, output.getvalue())
		logger.assert_any_call("payment_calendar")
		logger.return_value.info.assert_called_once_with(message)
		row = self._get_error_log(logs)
		self.assertEqual(row.method, "jarvis.payment_calendar.rq_cleanup_failed")
		self.assertTrue(is_jarvis_error(row.method, row.error))
		self.assertNotIn("Test Redis failure", row.error)

	def _make_job(self, queue, suffix, method, kwargs, *, deferred=False):
		job = Job.create(
			"frappe.utils.background_jobs.execute_job",
			id=create_job_id(f"{suffix}:{self.token}"),
			origin=queue.name,
			connection=queue.connection,
			status=JobStatus.DEFERRED if deferred else JobStatus.FAILED,
			kwargs={"site": frappe.local.site, "user": "Administrator", "method": method, "kwargs": kwargs},
		)
		registry = queue.deferred_job_registry if deferred else queue.failed_job_registry
		self.addCleanup(self._delete_job, registry, job)
		# Register the real queue even on a fresh bench. No job enters its runnable list.
		queue.connection.sadd(queue.redis_queues_keys, queue.key)
		job.save()
		if deferred:
			registry.add(job, ttl=600)
		else:
			registry.add(job, ttl=600, exc_string="Test job")
		return job.id

	def _delete_job(self, registry, job):
		registry.remove(job)
		if Job.exists(job.id, connection=job.connection):
			job.delete(remove_from_queue=False)

	def _record_error_logs(self):
		log_error = frappe.log_error
		names = []

		def record(*args, **kwargs):
			doc = log_error(*args, **kwargs)
			names.append(doc.name)
			self.addCleanup(self._delete_error_log, doc.name)
			return doc

		self.enterContext(patch.object(frappe, "log_error", side_effect=record))
		return names

	def _get_error_log(self, names):
		self.assertEqual(len(names), 1)
		row = frappe.db.get_value("Error Log", names[0], ["method", "error"], as_dict=True)
		self.assertIsNotNone(row)
		return row

	def _delete_error_log(self, name):
		frappe.db.delete("Error Log", {"name": name})
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- remove the test's own Error Log row
