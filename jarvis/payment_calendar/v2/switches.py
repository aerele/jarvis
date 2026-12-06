"""Switches for Payment Calendar v2 background work."""

from contextlib import contextmanager
from pathlib import Path

import frappe
from frappe.exceptions import IncorrectSitePath
from redis.exceptions import RedisError

from jarvis.payment_calendar import redis_slots
from jarvis.payment_calendar.open_index import keys
from jarvis.payment_calendar.v2 import constants

_CHAIN_STOPPED_TTL_S = 7 * 24 * 60 * 60


def gate_state() -> tuple[bool, str]:
	if not constants.TRIGGERS_ENABLED:
		return False, "flag"
	if _stopped_by_config():
		return False, "key"
	if frappe.flags.in_test and not frappe.flags.pcal_v2_jobs_in_test:
		return False, "in_test"
	return True, "ok"


def jobs_allowed() -> bool:
	return gate_state()[0]


def triggers_allowed() -> bool:
	return jobs_allowed() and (not frappe.flags.in_test or bool(frappe.flags.pcal_v2_triggers_in_test))


def mark_chain_stopped(company: str, kind: str, build_id: str | None = None) -> None:
	if marker := _chain_stopped_key(company, kind, build_id):
		redis_slots.remember(marker, _CHAIN_STOPPED_TTL_S)


def chain_stopped(company: str, kind: str, build_id: str | None = None) -> bool:
	return _check_stop_marker("GET", company, kind, build_id)


def consume_chain_stopped(company: str, kind: str, build_id: str | None = None) -> bool:
	"""Delete the chain's stop marker and grant one recovery without a charge."""
	return _check_stop_marker("DEL", company, kind, build_id)


@contextmanager
def triggers_on_in_test(enabled: bool = True):
	"""Set the trigger flag and both test opt-ins for a test or a flow."""
	from unittest.mock import patch

	with (
		patch.object(constants, "TRIGGERS_ENABLED", enabled),
		patch.dict(frappe.flags, in_test=True, pcal_v2_jobs_in_test=True, pcal_v2_triggers_in_test=enabled),
	):
		yield


def _stopped_by_config() -> bool:
	try:
		site_path = getattr(frappe.local, "site_path", None)
		if site_path and frappe.__version__.startswith("15."):
			# v15 can fall back to the common config when the site file cannot be parsed.
			site_config = frappe.get_file_json(Path(site_path) / "site_config.json")
			if not isinstance(site_config, dict) or _stop_value(site_config):
				return True
		return _stop_value(frappe.get_site_config())
	except (OSError, ValueError, TypeError, IncorrectSitePath):
		return True


def _stop_value(config) -> bool:
	value = config.get(constants.STOP_KEY)
	return bool(value) and value != "0"


def _check_stop_marker(command: str, company: str, kind: str, build_id: str | None) -> bool:
	try:
		marker = _chain_stopped_key(company, kind, build_id)
		return bool(marker and frappe.cache.execute_command(command, marker))
	except RedisError:
		return False


def _chain_stopped_key(company: str, kind: str, build_id: str | None) -> str | None:
	if kind == "duck":
		return keys.key(company, "chain_stopped", kind, build_id) if build_id else None
	return keys.key(company, "chain_stopped", kind)
