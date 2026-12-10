"""Redis keys of the open-item index (plan BN-17, BN-23).

Every key of a company starts with `company_prefix(company)`:

	<db_name>|jarvis:pcal2:<16 hex of sha256(company)>

`frappe.cache.make_key` adds the database name, so the same company on two sites never shares a key. The hash
is a plain sha256: it needs no `encryption_key` and never writes the site config. A company name never reaches
Redis, so a name with `*`, `:` or spaces cannot widen a `SCAN` pattern. The hash has a fixed length, so no
company prefix is the start of another one. A purge scans `company_prefix(company) + ":*"`.

Separator rule: `key()` joins the parts with ":". A part is a token of `[A-Za-z0-9_.-]` (or a non-negative
int), so a part can neither add a separator nor a glob character. A caller that needs another value (a
timestamp, a user) hashes it first.
"""

import hashlib
import re

import frappe

from jarvis.payment_calendar.open_index.constants import REDIS_PREFIX

SEPARATOR = ":"
DIGEST_LENGTH = 16
_PART = re.compile(r"[A-Za-z0-9_.\-]+")


def company_prefix(company: str) -> str:
	"""The site-namespaced key prefix of one company."""
	if not isinstance(company, str) or not company:
		raise ValueError("A company name is needed for a Redis key prefix")
	digest = hashlib.sha256(company.encode()).hexdigest()[:DIGEST_LENGTH]
	return frappe.cache.make_key(REDIS_PREFIX + digest).decode()


def key(company: str, *parts: str | int) -> str:
	"""`company_prefix` and the parts, joined with ":"."""
	return SEPARATOR.join((company_prefix(company), *(_token(part) for part in parts)))


def _token(part) -> str:
	# `bool` is an int: refuse it, a flag is never a key part.
	if isinstance(part, int) and not isinstance(part, bool) and part >= 0:
		return str(part)
	if isinstance(part, str) and _PART.fullmatch(part):
		return part
	raise ValueError(f"Not a valid Redis key part: {part!r}")
