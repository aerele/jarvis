"""Remove this site's failed restricted and key-list RQ jobs after the payload change."""

import frappe
from frappe.utils.background_jobs import create_job_id, get_queues, get_redis_conn
from redis.exceptions import RedisError
from rq.job import Job


def execute():
	prefixes = (create_job_id("pcal2:restricted:"), create_job_id("pcal2:key-list:"))
	removed = 0
	try:
		connection = get_redis_conn()
		for queue in get_queues(connection=connection):
			registry = queue.failed_job_registry
			ids = [job_id for job_id in registry.get_job_ids() if job_id.startswith(prefixes)]
			for job in Job.fetch_many(ids, connection=connection):
				if job is None:
					continue
				registry.remove(job, delete_job=True)
				removed += 1
		message = f"Removed {removed} failed Payment Calendar RQ jobs"
		print(message)
		frappe.logger("payment_calendar").info(message)
	except RedisError:
		message = (
			f"Payment Calendar RQ cleanup stopped on a Redis error after removing {removed} jobs. "
			"Re-run the patch with "
			"bench --site <site> execute jarvis.patches.v2_36_remove_unserializable_pcal_rq_jobs.execute"
		)
		print(message)
		frappe.logger("payment_calendar").info(message)
		frappe.log_error(
			title="jarvis.payment_calendar.rq_cleanup_failed",
			message="Could not complete the cleanup of failed Payment Calendar jobs in Redis.",
		)
