"""Operational digests, day counters and Error Log deduplication."""

from __future__ import annotations

from hashlib import sha256
from hmac import new as hmac_new

import frappe

from jarvis.payment_calendar.errors import TIMEOUTS

# One Error Log row per (operation, exception class) in this many seconds; Frappe does not group the rows.
ERROR_LOG_WINDOW = 300
# HMAC domain of every operational digest (company, row key): a log, a key or an Error Log row names a
# company only by this digest, which cannot be reversed without the site's encryption key.
OPS_DOMAIN = b"pcal-ops"
DIGEST_HEX = 16
# The day counters live for 35 days.
COUNTER_TTL_S = 35 * 24 * 3600


def error_log_once(
	title: str,
	message: str,
	operation: str,
	exception_class: str,
	*,
	window: int = ERROR_LOG_WINDOW,
	when_cache_down: bool = True,
) -> None:
	"""`frappe.log_error` at most once per (operation, exception class) in `window` seconds.

	A repeating failure would otherwise write a row per request. `when_cache_down` says whether the row is
	written when the cache cannot answer: a request-path failure writes it, a repeating background job does not.
	When the insert itself fails the window is freed again, so the next failure can still write the row.
	"""
	key = _first_in_window(operation, exception_class, window)
	if key is None:
		if not when_cache_down:
			return
	elif key is False:
		return
	try:
		frappe.log_error(title=title, message=message)
	except Exception:
		if key:
			_free_window(key)
		raise


def _window_key(operation: str, exception_class: str):
	return frappe.cache.make_key(f"jarvis:pcal:errlog:{operation}:{exception_class}")


def window_open(operation: str, exception_class: str) -> bool | None:
	"""True when no row is recorded for (operation, class) in its window, False when one is, None when the cache is down.

	It claims nothing. A caller that writes the row itself calls `close_window` only after the row is committed,
	so a failed or rolled-back write never leaves a key that hides the alert for the rest of the window.
	"""
	try:
		return not frappe.cache.execute_command("EXISTS", _window_key(operation, exception_class))
	except TIMEOUTS:
		raise
	except Exception:
		return None


def close_window(operation: str, exception_class: str, window: int) -> None:
	"""Record that the row of (operation, class) was written: no other row for `window` seconds. Best effort."""
	try:
		frappe.cache.execute_command("SET", _window_key(operation, exception_class), "1", "EX", window)
	except TIMEOUTS:
		raise
	except Exception:
		pass


def _first_in_window(operation: str, exception_class: str, window: int):
	"""The window key when this is the first failure in the window, False when it is not, None when the cache is down."""
	try:
		key = _window_key(operation, exception_class)
		return key if frappe.cache.execute_command("SET", key, "1", "NX", "EX", window) else False
	except TIMEOUTS:
		raise
	except Exception:
		return None


def _free_window(key) -> None:
	try:
		frappe.cache.execute_command("DEL", key)
	except TIMEOUTS:
		raise
	except Exception:
		pass


def ops_digest(value: str) -> str:
	"""HMAC of `value` under a subkey of the site's encryption key, `DIGEST_HEX` hex characters.

	The subkey is HMAC(encryption_key, domain), so the site key itself never keys a digest (the acceptance
	harness does the same). The key is read from the site config and never created (`get_encryption_key`
	writes site_config). A caller checks that the key exists first; without one this raises `RuntimeError`.
	"""
	key = frappe.conf.get("encryption_key")
	if not key:
		raise RuntimeError("no encryption key")
	subkey = hmac_new(str(key).encode(), OPS_DOMAIN, sha256).digest()
	return hmac_new(subkey, value.encode(), sha256).hexdigest()[:DIGEST_HEX]


def company_digest(company: str) -> str:
	return ops_digest(company)


# The digest that stands for "the site" where no company applies, and where a site has no encryption key.
SITE_DIGEST = "site"


def company_digest_or(company: str, default: str | None = None) -> str | None:
	"""`company_digest`, or `default` on a site with no encryption key (nothing can be keyed by a digest then)."""
	try:
		return company_digest(company)
	except RuntimeError:
		return default


def site_count(klass: str, date: str) -> int:
	"""Count one site-level event of the day and return the new count.

	One Redis string `jarvis:pcal:site:day:<date>:<klass>` (INCR, `COUNTER_TTL_S`): no company digest, because
	the permission batch has no company. `klass` is a fixed name, which may end in a doctype name. A cache error
	propagates: the caller decides what an unknown count means.
	The count and the expiry are two commands: a failure between them leaves a day counter without an expiry
	(a counter of at most one site day, deleted by `reset_breaker`), which is accepted.
	"""
	key = frappe.cache.make_key(f"jarvis:pcal:site:day:{date}:{klass}")
	count = frappe.cache.execute_command("INCR", key)
	frappe.cache.execute_command("EXPIRE", key, COUNTER_TTL_S)
	return int(count)
