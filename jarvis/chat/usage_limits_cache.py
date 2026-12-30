"""What the two live readings on Settings -> Usage share: plan limits and API credit.

A page only reads the cache. When a reading is missing or due, it queues a background job
that asks the providers and stores a new one; ``refreshing`` tells the page to ask again.

A reading is one document: ``read_at``, ``due_at``, ``failed`` and the module's own data.
Its key changes whenever the connection may have changed, so a reading never outlives the
sign-in or key it was made with, and a job overtaken by a change stores one nobody reads.
"""

import hashlib
import logging
import secrets
import time
from datetime import datetime, timezone

import frappe

from jarvis._cache_latch import claim_once

GENERATION_KEY = "jarvis:usage-limits:generation"
GENERATION_TTL_S = 7 * 86400
# After a failed reading, the user's own Retry waits only this long.
RETRY_GAP_S = 15
RETRY_MARK_TTL_S = 300
FAILURE_LOG_EVERY_S = 3600
# Settings fields that change with the connection. None of them is a secret.
_CONNECTION_FIELDS = ("modified", "llm_pool_synced_at", "llm_direct_synced_at", "last_sync_status")


def warn(msg: str) -> None:
	try:
		frappe.logger("jarvis.usage").warning(msg, exc_info=True)
	except Exception:
		logging.getLogger(__name__).warning(msg, exc_info=True)


def log_failure(name: str, title: str) -> None:
	"""The current exception in the Error Log, at most once an hour for each ``name``."""
	try:
		if not claim_once(f"jarvis:{name}:failure-logged", FAILURE_LOG_EVERY_S):
			return
	except Exception:
		warn("usage limits failure throttle unavailable")
	# The plain traceback: the default one also lists local variables, keys and headers included.
	frappe.log_error(title=title, message=frappe.get_traceback())


def digest(value) -> str:
	return hashlib.sha256(str(value).encode("utf-8")).hexdigest()[:24] if value else ""


def iso_utc(ts: float) -> str:
	return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def cache_get(key: str):
	try:
		try:
			return frappe.cache.get_value(key, use_local_cache=False)
		except TypeError:
			# Frappe 15 has no such argument. expires=True: a miss is otherwise kept in the
			# request's local cache and hides the value stored after it.
			return frappe.cache.get_value(key, expires=True)
	except Exception:
		warn("usage limits cache read failed")
		return None


def cache_set(key: str, value, expires_in_sec: int) -> None:
	try:
		frappe.cache.set_value(key, value, expires_in_sec=expires_in_sec)
	except Exception:
		warn("usage limits cache write failed")


def _new_generation() -> None:
	cache_set(GENERATION_KEY, secrets.token_hex(8), GENERATION_TTL_S)


def invalidate_usage_limits() -> None:
	"""Forget every reading: the LLM connection changed. Runs now and again after the commit,
	because a job in between would still read the old settings."""
	_new_generation()
	frappe.db.after_commit.add(_new_generation)


def settings_and_key(name: str) -> tuple:
	"""Jarvis Settings and the cache key of reading ``name`` for that connection. The
	generation is read first, so a change in between can only give a key nobody uses."""
	generation = cache_get(GENERATION_KEY) or "0"
	settings = frappe.get_cached_doc("Jarvis Settings")
	state = [str(getattr(settings, field, None) or "") for field in _CONNECTION_FIELDS]
	return settings, f"jarvis:{name}:{digest(repr([generation, *state]))}"


def read_or_queue(key: str, job: str, *, retry: bool = False) -> tuple[dict, bool]:
	"""``(reading, refreshing)``: what is cached under ``key`` ({} when nothing is), and
	whether ``job`` was queued for a newer one. ``retry`` is the user's own Retry: it does not
	wait out the pause after a failure."""
	reading = cache_get(key)
	reading = reading if isinstance(reading, dict) else {}
	now = time.time()
	due = reading.get("due_at", 0) <= now
	if retry and not due and reading.get("failed") and now - reading["read_at"] >= RETRY_GAP_S:
		due = True
		# Stays due until the job stores its answer, so the page's next reads still say so.
		cache_set(key, {**reading, "due_at": now}, RETRY_MARK_TTL_S)
	if due:
		# One job per connection: a job still running for the old one does not block it.
		frappe.enqueue(job, queue="short", job_id=key, deduplicate=True)
	return reading, due
