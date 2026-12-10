"""Decide if the DuckDB totals can serve a request or a job can write a file."""

import json
import re
import stat
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha1, sha256
from pathlib import Path

import frappe
from frappe.utils.caching import request_cache, site_cache
from packaging.version import InvalidVersion, Version
from redis.exceptions import RedisError

from jarvis.payment_calendar import read_log, redis_slots
from jarvis.payment_calendar.duck import files
from jarvis.payment_calendar.duck.constants import (
	ACTIVE_FOR,
	DISABLE_KEY,
	FLIP_STALL_TURNS,
	GATE_CACHE_S,
	MIN_FRAPPE,
	NETWORK_FS_PREFIXES,
	UNREADABLE_CACHE_S,
)
from jarvis.payment_calendar.duck.meter import RowMeter
from jarvis.payment_calendar.errors import TIMEOUTS
from jarvis.payment_calendar.open_index import jobs, keys, metrics, voucher_build
from jarvis.payment_calendar.open_index.state import IndexState
from jarvis.payment_calendar.v2 import formats, snapshot
from jarvis.payment_calendar.v2.constants import BOOK_FORMAT

_MOUNTS = Path("/proc/mounts")
_MOUNT_ESCAPE = re.compile(r"\\([0-7]{3})")


@dataclass(frozen=True)
class Identity:
	format: str
	token: str
	settings_fp: str
	p: int
	company_digest: str

	@property
	def fp(self) -> str:
		payload = json.dumps((self.format, self.token, self.settings_fp, self.p, self.company_digest))
		return sha1(payload.encode(), usedforsecurity=False).hexdigest()


@dataclass(frozen=True)
class Action:
	kind: str
	arg: str


@dataclass(frozen=True)
class Usable:
	ok: bool
	code: str | None
	action: Action | None


class _IdentityBudgetExceeded(Exception):
	"""A format read spent the remaining row budget."""


def stopped() -> bool:
	return bool(frappe.get_site_config().get(DISABLE_KEY))


def pair_ready(state: IndexState | None) -> bool:
	return state is not None and state.duck_pair_status == "ready"


def site_ok(*, write: bool = False) -> tuple[bool, str | None]:
	try:
		if stopped():
			return False, "disabled"
		failure = _site_failure()
		if failure == "index_missing":
			column = deleted_doc_column()
			metrics.queue_alert("index_missing", "", f"doctype=Deleted Document column={column}")
		if failure == "native_import_os_error":
			metrics.queue_alert("duck_read_error", "", "duck_site_check")
		if failure:
			log_site_failure(failure)
			return False, "site_not_ok"
		if write:
			if not files.free_ok(0):
				metrics.queue_alert("duck_low_disk", "", "duck_site_disk")
				log_site_failure("low_disk")
				return False, "site_not_ok"
			files.directory()
	except TIMEOUTS:
		raise
	except (files.UnsafePath, OSError):
		metrics.queue_alert("duck_read_error", "", "duck_site_check")
		log_site_failure("path_error")
		return False, "site_not_ok"
	return True, None


def identity(company: str, state: IndexState, meter: RowMeter | None = None) -> Identity:
	token = state.cache_token
	if meter is None:
		return Identity(
			files.format_id(),
			token,
			formats.settings_fp(company),
			formats.share_precision(company),
			read_log.company_digest(company),
		)
	cache = _request_identities()
	key = (company, token)
	if key not in cache:
		file_format = files.format_id()
		settings_fp, p = _metered_formats(company, meter)
		cache[key] = Identity(file_format, token, settings_fp, p, read_log.company_digest(company))
	return cache[key]


@request_cache
def _request_identities() -> dict[tuple[str, str], Identity]:
	return {}


def usable(company: str, state: IndexState, now: datetime, host: str, meter: RowMeter) -> Usable:
	"""Check the ready pair in the caller's snapshot and return any action to the caller."""
	try:
		current = identity(company, state, meter)
	except _IdentityBudgetExceeded:
		return Usable(False, "replace_cap", None)
	except TIMEOUTS:
		raise
	except (files.UnsafePath, OSError):
		log_site_failure("path_error")
		return Usable(False, "site_not_ok", Action("alert", "duck_read_error"))
	except (ImportError, RuntimeError):
		log_site_failure("identity_error")
		return Usable(False, "site_not_ok", None)
	if (state.duck_format, state.duck_token, state.duck_settings_fp, state.duck_p) != (
		current.format,
		current.token,
		current.settings_fp,
		current.p,
	):
		return Usable(False, "not_built", Action("identity_rebuild", current.fp))

	if state.duck_caught_up_at is None or now - state.duck_caught_up_at > 2 * jobs.stale_after():
		return _stale(state, now, "duck_stale")
	try:
		misses = frappe.cache.execute_command("GET", keys.key(company, "duck_flip_misses"))
		if int(misses or 0) >= FLIP_STALL_TURNS:
			return _stale(state, now, "duck_flip_stalled")
		if _unreadable(company, state, host):
			return Usable(False, "unreadable", None)
	except (RedisError, ValueError):
		return Usable(False, "lease_full", Action("alert", "duck_lease_full"))

	try:
		if not files.free_ok(state.duck_bytes or 0):
			log_site_failure("low_disk")
			return Usable(False, "site_not_ok", Action("alert", "duck_low_disk"))
	except TIMEOUTS:
		raise
	except (files.UnsafePath, OSError):
		log_site_failure("path_error")
		return Usable(False, "site_not_ok", Action("alert", "duck_read_error"))
	return Usable(True, None, None)


def mark_unreadable(company: str, nonce: str, host: str) -> None:
	redis_slots.remember(_unreadable_key(company, nonce, host), UNREADABLE_CACHE_S)


def host_split_key(host: str) -> bytes:
	return frappe.cache.make_key(f"jpcal2:duck_host_split:{host}")


def deleted_doc_column() -> str:
	"""Use the indexed change column for this version of Deleted Document."""
	return "modified" if jobs.major() == "15" else "creation"


def clear() -> None:
	_site_failure.clear_cache()


def log_site_failure(cause: str) -> None:
	window = read_log._first_in_window("duck_site_not_ok", cause, metrics.ALERT_WINDOW_S)
	if window is None:
		_log_site_failure_without_redis(cause)
	elif window:
		metrics.metrics_line("duck_site_check", "", outcome="site_not_ok", cause=cause)


@site_cache(ttl=metrics.ALERT_WINDOW_S)
def _log_site_failure_without_redis(cause: str) -> None:
	metrics.metrics_line("duck_site_check", "", outcome="site_not_ok", cause=cause)


@site_cache(ttl=GATE_CACHE_S)
def _site_failure() -> str | None:
	try:
		import duckdb
	except ImportError:
		return "native_import_error"
	except OSError:
		return "native_import_os_error"

	try:
		version = Version(frappe.__version__)
	except InvalidVersion:
		return "frappe_unsupported"
	minimum = MIN_FRAPPE.get(str(version.major))
	if minimum is None or version < Version(".".join(str(part) for part in minimum)):
		return "frappe_unsupported"
	wrapper = Path(frappe.__file__).parent / "database" / "duckdb"
	try:
		is_wrapper_dir = stat.S_ISDIR(wrapper.stat().st_mode)
	except FileNotFoundError:
		return "frappe_wrapper_missing"
	if not is_wrapper_dir:
		return "frappe_wrapper_missing"

	path = files.existing_directory(require_tmp=False) or Path(frappe.get_site_path("private"))
	fs_type = _filesystem_type(path)
	if fs_type is None:
		return "filesystem_unknown"
	if fs_type.startswith(NETWORK_FS_PREFIXES):
		return "network_filesystem"

	if not frappe.db.get_column_index("tabDeleted Document", deleted_doc_column()):
		return "index_missing"
	return None if snapshot.isolation_ok() else "isolation_not_rr"


def _filesystem_type(path: Path) -> str | None:
	path = path.resolve()
	best_depth, fs_type = -1, None
	with _MOUNTS.open(encoding="utf-8", errors="surrogateescape") as mounts:
		for line in mounts:
			columns = line.split()
			if len(columns) < 3:
				continue
			mount = Path(_MOUNT_ESCAPE.sub(lambda match: chr(int(match[1], 8)), columns[1]))
			if mount.is_absolute() and path.is_relative_to(mount) and len(mount.parts) >= best_depth:
				best_depth, fs_type = len(mount.parts), columns[2]
	return fs_type


def _metered_formats(company: str, meter: RowMeter) -> tuple[str, int]:
	# Match v2.formats without loading whole DocType metadata or the site defaults cache.
	def value(query, params):
		rows = frappe.db.sql(query, params)
		if not meter.try_charge(len(rows)):
			raise _IdentityBudgetExceeded
		return rows[0][0] if rows else None

	settings = [
		frappe.as_unicode(
			value(
				"SELECT value FROM `tabSingles` WHERE doctype = %s AND field = %s LIMIT 1",
				("System Settings", field),
			)
		)
		for field in ("currency_precision", "number_format", "time_zone")
	]
	code = value("SELECT default_currency FROM `tabCompany` WHERE name = %s LIMIT 1", (company,))
	currency_format = (
		value("SELECT number_format FROM `tabCurrency` WHERE name = %s LIMIT 1", (code,)) if code else None
	)
	payload = json.dumps([*settings, BOOK_FORMAT, code, currency_format])
	settings_fp = sha1(payload.encode(), usedforsecurity=False).hexdigest()

	def site_default(field):
		return value(
			"""SELECT defvalue FROM `tabDefaultValue`
			WHERE parent = %s AND defkey = %s AND defvalue IS NOT NULL
			ORDER BY creation LIMIT 1""",
			("__default", field),
		)

	configured = site_default("currency_precision")
	p = frappe.cint(configured)
	# Frappe v15 treats 0 as unset for share precision. v16 accepts 0.
	is_unset = p == 0 if jobs.major() == "15" else configured in (None, "")
	if is_unset:
		p = voucher_build._format_precision(site_default("number_format"))
		if currency_format:
			p = max(p, voucher_build._format_precision(currency_format))
	return settings_fp, p


def _stale(state: IndexState, now: datetime, kind: str) -> Usable:
	active = state.last_opened is not None and state.last_opened >= now - ACTIVE_FOR
	return Usable(False, "stale", Action("alert", kind) if active else None)


def _unreadable(company: str, state: IndexState, host: str) -> bool:
	if frappe.cache.execute_command("GET", host_split_key(host)) is not None:
		return True
	nonce = {"a": state.duck_nonce_a, "b": state.duck_nonce_b}.get(state.duck_active)
	return not nonce or frappe.cache.execute_command("GET", _unreadable_key(company, nonce, host)) is not None


def _unreadable_key(company: str, nonce: str, host: str) -> str:
	digest = sha256(host.encode()).hexdigest()
	return keys.key(company, "duck_unreadable", digest, nonce)
