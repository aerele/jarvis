"""Redis keys for Payment Calendar v2."""

import re
from hashlib import sha256

import frappe

from jarvis.payment_calendar.open_index import keys as index_keys
from jarvis.payment_calendar.open_index.constants import REDIS_PREFIX
from jarvis.payment_calendar.open_index.keys import company_prefix
from jarvis.payment_calendar.v2 import constants


def book_key(company: str, token: str, settings_fp: str, ym: str, basis: str, generation: int) -> str:
	return _company_key(company, "book", token, settings_fp, constants.BOOK_FORMAT, ym, basis, generation)


def pointer_key(company: str, token: str, settings_fp: str, ym: str, basis: str) -> str:
	return _company_key(company, "pointer", token, settings_fp, constants.BOOK_FORMAT, ym, basis)


def first_fill_book_key(company: str, building_version: int, ym: str, basis: str) -> str:
	return _company_key(company, "first-fill-book", building_version, ym, basis)


def over_budget_key(company: str, view: str, ym: str, basis: str, generation: int) -> str:
	return _company_key(company, "over-budget", view, ym, basis, generation)


def list_key(
	company: str, token: str, build_version: int, source_stamp: str | int, binding_digest: str, sort: str
) -> str:
	return _company_key(company, "list", token, build_version, source_stamp, binding_digest, sort)


def key_list_lease_key(company: str, binding_digest: str, sort: str) -> str:
	return _company_key(company, "key-list-lease", binding_digest, sort)


def restricted_key(company: str, user: str, fingerprint: str, op: str, args_digest: str, tz_date: str) -> str:
	return _company_key(company, "restricted", user_hash(user), fingerprint, op, args_digest, tz_date)


def compute_lease_key(company: str, view: str, ym: str, basis: str) -> str:
	return _company_key(company, "compute-lease", view, ym, basis)


def compute_fail_key(company: str, view: str, ym: str, basis: str) -> str:
	return _company_key(company, "compute-fail", view, ym, basis)


def compute_fail_count_key(company: str, view: str, ym: str, basis: str) -> str:
	return _company_key(company, "compute-fail-count", view, ym, basis)


def updating_key(company: str, build_version: int) -> str:
	return _company_key(company, "updating", build_version)


def delta_req_key(company: str) -> str:
	return _company_key(company, "delta-req")


def last_opened_key(company: str) -> str:
	return _company_key(company, "last-opened")


def restricted_index_key(user: str) -> str:
	return _site_key("restricted-index", user_hash(user))


def restricted_slot_keys() -> tuple[str, ...]:
	return tuple(_site_key("restricted-slot", slot) for slot in range(constants.RESTRICTED_JOBS_PER_SITE))


def warm_lease_key() -> str:
	return _site_key("warm-lease")


def export_status_key(export_id: str) -> str:
	if not isinstance(export_id, str) or not re.fullmatch(constants.EXPORT_ID_RE, export_id):
		raise ValueError("Invalid export ID")
	return _site_key("export-status", export_id)


def export_rl_key(user: str) -> str:
	return _site_key("export-rl", user_hash(user))


def export_user_key(user: str) -> str:
	return _site_key("export-user", user_hash(user))


def export_site_slot_keys() -> tuple[str, ...]:
	return tuple(_site_key("export-site-slot", slot) for slot in range(constants.EXPORTS_PER_SITE))


def export_wait_key() -> str:
	return _site_key("export-wait")


def duck_reader_lease_keys(host: str) -> list[str]:
	from jarvis.payment_calendar.duck.read import reader_keys

	return reader_keys(host)


def duck_host_split_key(host: str) -> bytes:
	from jarvis.payment_calendar.duck.gate import host_split_key

	return host_split_key(host)


NON_COMPANY_KEYS = (
	("restricted-index", restricted_index_key),
	("restricted-slot", restricted_slot_keys),
	("warm-lease", warm_lease_key),
	("export-status", export_status_key),
	("export-rl", export_rl_key),
	("export-user", export_user_key),
	("export-site-slot", export_site_slot_keys),
	("export-wait", export_wait_key),
	("duck_reader_lease", duck_reader_lease_keys),
	("duck_host_split", duck_host_split_key),
)


def user_hash(user: str) -> str:
	if not isinstance(user, str) or not user:
		raise ValueError("A user is required")
	return sha256(user.encode()).hexdigest()[:32]


def _company_key(company: str, *parts: str | int) -> str:
	try:
		return index_keys.key(company, *parts)
	except ValueError:
		raise ValueError("Invalid company key or key part") from None


def _site_key(kind: str, *parts: str | int) -> str:
	suffix = ":".join((kind, *(str(part) for part in parts)))
	return frappe.cache.make_key(f"{REDIS_PREFIX}site:{suffix}").decode()
