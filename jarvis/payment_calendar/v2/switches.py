"""Switches for Payment Calendar v2 background work."""

import hashlib
from contextlib import contextmanager
from pathlib import Path
from time import monotonic

import frappe
from frappe.exceptions import IncorrectSitePath
from redis.exceptions import RedisError

from jarvis.payment_calendar import redis_slots
from jarvis.payment_calendar.open_index import keys
from jarvis.payment_calendar.v2 import constants

_CHAIN_STOPPED_TTL_S = 7 * 24 * 60 * 60


class MaintenanceCheck:
	"""Check maintenance_mode at most once per `interval` seconds (monotonic clock)."""

	def __init__(self, interval: float = 1.0):
		self.interval = interval
		self.next_check = 0.0

	def due_and_on(self) -> bool:
		"""True only when a check is due now and `maintenance_on()` is True. The first call always checks."""
		now = monotonic()
		if now < self.next_check:
			return False
		self.next_check = now + self.interval
		return maintenance_on()


def gate_state() -> tuple[bool, str]:
	if not constants.TRIGGERS_ENABLED:
		return False, "flag"
	try:
		config = frappe.get_site_config()  # read once: the key check and the maintenance check share it
	except (OSError, ValueError, TypeError, IncorrectSitePath):
		return False, "key"  # fails closed, like `_stopped_by_config`
	if _stopped_by_config(config):
		return False, "key"
	if maintenance_on(config):
		return False, "maintenance"
	if frappe.flags.in_test and not frappe.flags.pcal_v2_jobs_in_test:
		return False, "in_test"
	return True, "ok"


def jobs_allowed() -> bool:
	return gate_state()[0]


def triggers_allowed() -> bool:
	return jobs_allowed() and (not frappe.flags.in_test or bool(frappe.flags.pcal_v2_triggers_in_test))


def maintenance_on(config=None) -> bool:
	"""Frappe's own truthiness of `maintenance_mode` - a plain `bool`, not the STOP_KEY rule.

	A read error returns False: a maintenance check that cannot read the config must not stop a chain
	that is not actually in maintenance (unlike `_stopped_by_config`, which fails closed). `config` is a site
	config the caller has read already: `gate_state` passes it so one call reads the file once.
	"""
	try:
		return bool((frappe.get_site_config() if config is None else config).get(constants.MAINTENANCE_KEY))
	except (OSError, ValueError, TypeError, IncorrectSitePath):
		return False


def open_selector_mode() -> str | None:
	"""The raw value of the open-selector site key: `off`, `shadow` or `on`. Read fresh at every call.

	An absent key is `OPEN_SELECTOR_DEFAULT`. A value that is not one of the three (a typo, a number, `null`), or a
	config that cannot be read, is `None`. The switch applies no cap and no gate: the build start applies both, and
	the per-unit reads only compare the value with the mode the build froze.
	"""
	try:
		config = frappe.get_site_config()
	except (OSError, ValueError, TypeError, IncorrectSitePath):
		return None
	if constants.OPEN_SELECTOR_KEY not in config:
		return constants.OPEN_SELECTOR_DEFAULT
	value = config[constants.OPEN_SELECTOR_KEY]
	return value if isinstance(value, str) and value in constants.OPEN_SELECTOR_MODES else None


def stop_for_maintenance(company: str, kind: str, build_id: str | None = None) -> bool:
	"""True when maintenance is on; then also mark the chain stopped.

	One helper for every in-loop maintenance check: a loop that sees True ends and queues nothing more.
	"""
	if not maintenance_on():
		return False
	mark_chain_stopped(company, kind, build_id)
	return True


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


def _stopped_by_config(config) -> bool:
	try:
		site_path = getattr(frappe.local, "site_path", None)
		if site_path and frappe.__version__.startswith("15."):
			# v15 can fall back to the common config when the site file cannot be parsed.
			site_config = frappe.get_file_json(Path(site_path) / "site_config.json")
			if not isinstance(site_config, dict) or _stop_value(site_config):
				return True
		return _stop_value(config)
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
	"""A key under the persistent `CHAIN_STOPPED_PREFIX`, so the marker survives `frappe.clear_cache()`.

	Built here, not through `open_index.keys`: that module's keys sit under `REDIS_PREFIX`
	(`jarvis:pcal2:`), which is NOT in `persistent_cache_keys` and is wiped on every clear.
	"""
	if kind == "duck" and not build_id:
		return None
	digest = hashlib.sha256(company.encode()).hexdigest()[: keys.DIGEST_LENGTH]
	kind = keys._token(kind)
	tail = f"{kind}:{keys._token(build_id)}" if build_id else kind
	return frappe.cache.make_key(f"{constants.CHAIN_STOPPED_PREFIX}{digest}:{tail}").decode()
