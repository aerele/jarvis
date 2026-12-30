"""Queue a job at most once while one waits to start.

frappe's ``deduplicate`` also skips while the job RUNS, so a message that comes in after the
running job's last look would wait for the cron. Here the job gives the mark back before it
looks: a skipped call always means that a later look is still to come.
"""

import frappe

from jarvis._redis_lock import claim, release

_PREFIX = "jarvis:whatsapp:queued:"
# Longer than a queue normally waits. If it runs out, one more job is queued, which is harmless.
_MARK_S = 120


def enqueue_once(mark: str, method: str, *, queue: str, **kwargs) -> None:
	if not claim(_PREFIX + mark, _MARK_S):
		return
	try:
		frappe.enqueue(method, queue=queue, **kwargs)
	except Exception:
		started(mark)
		raise


def started(mark: str) -> None:
	"""The job's first step, before it reads anything."""
	release(_PREFIX + mark)
