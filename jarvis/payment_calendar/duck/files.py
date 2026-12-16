"""Private files and native DuckDB connections for Payment Calendar totals."""

import os
import re
import secrets
import shutil
import stat
import sys
from contextlib import contextmanager, suppress
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
from threading import Lock
from time import monotonic, time

import frappe

from jarvis.payment_calendar.duck import lock
from jarvis.payment_calendar.duck.constants import (
	DIR_NAME,
	DISABLE_KEY,
	DUCK_FORMAT_BASE,
	GATE_CACHE_S,
	JOB,
	JOB_MAX_TEMP,
	MIN_FREE_BYTES,
	NAME_RE,
	SIDECARS,
	SPILL_RESERVE_BYTES,
	TMP_DIR,
	TMP_RE,
	WEB,
	WEB_MAX_TEMP,
)
from jarvis.payment_calendar.open_index.lock import LockLost, WriterBusy

_SCHEMA = """
	CREATE TABLE due (
		side VARCHAR, voucher VARCHAR, posting_date DATE, due_date DATE, term_idx INTEGER,
		n DECIMAL(38,9), g DECIMAL(38,9), t DECIMAL(38,9),
		is_opening BOOLEAN, is_return BOOLEAN
	);
	CREATE TABLE posting (
		side VARCHAR, voucher VARCHAR, posting_date DATE,
		n DECIMAL(38,9), g DECIMAL(38,9), t DECIMAL(38,9),
		is_opening BOOLEAN, is_return BOOLEAN
	);
	CREATE TABLE pcal_meta (k VARCHAR PRIMARY KEY, v VARCHAR);
"""
_free_by_volume: dict[int, tuple[float, int]] = {}
_spill_token = secrets.token_hex(16)
_spill_lock = Lock()
_spill_users: dict[Path, int] = {}


class UnsafePath(ValueError):
	"""The path does not satisfy the private file rules."""


class MissingFile(Exception):
	"""The named database file is absent."""


def directory() -> Path:
	root = _site_directory()
	_private_directory(root, create=True)
	_private_directory(root / TMP_DIR, create=True)
	return root


def existing_directory(*, require_tmp: bool = True) -> Path | None:
	root = _site_directory()
	try:
		_private_directory(root)
	except FileNotFoundError:
		return None
	try:
		_private_directory(root / TMP_DIR)
	except FileNotFoundError:
		if require_tmp:
			return None
	return root


def new_name() -> str:
	return f"{secrets.token_hex(16)}.duckdb"


def path_of(name: str) -> Path:
	if not isinstance(name, str) or not re.fullmatch(NAME_RE, name):
		raise UnsafePath("Invalid DuckDB file name.")
	root = existing_directory() or _site_directory()
	path = root / name
	_regular_file(path)
	if path.resolve().parent != root.resolve():
		raise UnsafePath("DuckDB file resolves outside the private directory.")
	return path


def family(name: str) -> list[Path]:
	base = path_of(name)
	return [base, *(base.with_name(base.name + suffix) for suffix in SIDECARS)]


def delete_family(name: str) -> None:
	lock.assert_held(name)
	members = family(name)
	for path in members:
		_regular_file(path)
	for path in members:
		path.unlink(missing_ok=True)


def create(name: str, meta: dict) -> None:
	lock.assert_held(name)
	directory()
	members = family(name)
	if any(_regular_file(path) is not None for path in members):
		raise FileExistsError("DuckDB file or sidecar already exists.")
	base = members[0]
	try:
		with _open(base, writer=True) as conn:
			conn.execute(_SCHEMA)
			write_meta(conn, {**meta, "state": "dirty"})
		base.chmod(0o600)
	except BaseException:
		# A cleanup failure must not hide an open or write failure.
		with suppress(LockLost, OSError, UnsafePath):
			delete_family(name)
		raise


@contextmanager
def connect(name: str, *, writer: bool):
	"""Open an existing file. Checkpoint a writer on successful exit."""
	if writer:
		lock.assert_held(name)
	base, *sidecars = family(name)
	if _regular_file(base) is None:
		raise MissingFile("DuckDB file is absent.")
	for path in sidecars:
		_regular_file(path)
	with _open(base, writer=writer) as conn:
		yield conn


def read_meta(conn) -> dict:
	try:
		return dict(conn.execute("SELECT k, v FROM main.pcal_meta").fetchall())
	except _native_type("CatalogException"):
		return {}


def write_meta(conn, items: dict) -> None:
	if not items:
		return
	values = [(key, _meta_text(value)) for key, value in items.items()]
	conn.executemany("INSERT OR REPLACE INTO pcal_meta (k, v) VALUES (?, ?)", values)


def copy(src: str, dst: str) -> None:
	"""Copy a checkpointed file to the reserved destination under its lock."""
	lock.assert_held(dst)
	if src == dst:
		raise UnsafePath("DuckDB copy requires different names.")
	source = path_of(src)
	target, wal, partial = family(dst)
	for path in (target, wal, partial):
		_regular_file(path)
	partial.unlink(missing_ok=True)
	try:
		with (
			source.open("rb") as reader,
			os.fdopen(os.open(partial, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as writer,
		):
			shutil.copyfileobj(reader, writer)
		wal.unlink(missing_ok=True)
		os.replace(partial, target)
		target.chmod(0o600)
	finally:
		partial.unlink(missing_ok=True)


def size(name: str) -> int:
	path = path_of(name)
	info = _regular_file(path)
	if info is None:
		raise MissingFile("DuckDB file is absent.")
	return info.st_size


def format_id() -> str:
	_check_enabled()
	import duckdb

	major_minor = ".".join(duckdb.__version__.split(".")[:2])
	return f"{DUCK_FORMAT_BASE}-{major_minor}"


def classify(exc: Exception) -> str:
	message = str(exc)
	if "Could not set lock on file" in message or (
		isinstance(exc, _native_type("ConnectionException")) and "different configuration" in message
	):
		return "lock"
	if isinstance(exc, _native_type("InterruptException")):
		return "interrupt"
	if isinstance(exc, MissingFile) or isinstance(exc, _native_type("IOException")):
		return "unreadable"
	return "query"


def free_bytes() -> int:
	path = existing_directory(require_tmp=False) or Path(frappe.get_site_path("private"))
	volume = path.stat().st_dev
	now = monotonic()
	expires, available = _free_by_volume.get(volume, (0, 0))
	if now >= expires:
		usage = os.statvfs(path)
		available = usage.f_bavail * usage.f_frsize
		_free_by_volume[volume] = (now + GATE_CACHE_S, available)
	return available


def free_ok(company_bytes: int, extra: int = 0) -> bool:
	required = max(MIN_FREE_BYTES, 2 * company_bytes, extra) + SPILL_RESERVE_BYTES
	return free_bytes() >= required


def reap_tmp(min_age: timedelta | int) -> None:
	root = existing_directory()
	if root is None:
		return
	age = min_age.total_seconds() if isinstance(min_age, timedelta) else min_age
	cutoff = time() - age
	for path in (root / TMP_DIR).iterdir():
		if not re.fullmatch(TMP_RE, path.name):
			continue
		with _spill_lock, suppress(FileNotFoundError):
			if path not in _spill_users:
				_reap_tmp_folder(path, cutoff)


def remove_all_after_uninstall() -> None:
	try:
		if "jarvis" in frappe.get_installed_apps():
			return
		root = existing_directory(require_tmp=False)
		if root is None:
			return
		names = {
			path.name.rsplit(".", 1)[0] if path.name.endswith(SIDECARS) else path.name
			for path in root.iterdir()
		}
		for name in sorted(names):
			if not re.fullmatch(NAME_RE, name):
				continue
			try:
				with lock.duck_lock(name):
					delete_family(name)
			except (UnsafePath, OSError, WriterBusy, LockLost) as exc:
				_log_uninstall_failure(exc)
		reap_tmp(0)
		tmp = root / TMP_DIR
		if set(root.iterdir()) == {tmp} and not any(tmp.iterdir()):
			tmp.rmdir()
		if not any(root.iterdir()):
			root.rmdir()
	except Exception as exc:
		_log_uninstall_failure(exc)


def _log_uninstall_failure(exc: Exception) -> None:
	with suppress(Exception):
		frappe.logger("payment_calendar").warning(
			"DuckDB uninstall cleanup failed class=%s", type(exc).__name__
		)


@contextmanager
def _open(path: Path, *, writer: bool):
	_check_enabled()
	# Separate database instances can use the same spill file names.
	spill_root = path.parent / TMP_DIR
	suffix = sha256(f"{_spill_token}:{path.name}".encode()).hexdigest()[:16]
	spill = spill_root / f"{os.getpid()}-{suffix}"
	with _spill_lock:
		try:
			_private_directory(spill_root, create=writer)
		except FileNotFoundError:
			raise MissingFile("DuckDB spill directory is absent.") from None
		_private_directory(spill, create=True)
		try:
			conn = _connect(path, spill, writer=writer)
		except BaseException:
			if spill not in _spill_users:
				with suppress(OSError, UnsafePath):
					_remove_tmp_folder(spill)
			raise
		_spill_users[spill] = _spill_users.get(spill, 0) + 1
	try:
		yield conn
		if writer:
			conn.execute("CHECKPOINT")
	finally:
		with _spill_lock:
			try:
				conn.close()
			finally:
				_spill_users[spill] -= 1
				if not _spill_users[spill]:
					del _spill_users[spill]
					_remove_tmp_folder(spill)


def _connect(path: Path, spill: Path, *, writer: bool):
	import duckdb

	conn = duckdb.connect(
		str(path),
		read_only=not writer,
		config={
			"temp_directory": str(spill),
			**(JOB if writer else WEB),
			"autoload_known_extensions": False,
			"autoinstall_known_extensions": False,
			"allow_community_extensions": False,
			"preserve_insertion_order": False,
		},
	)
	try:
		if spill not in _spill_users:
			# The spill cap takes effect only after connect. Lock the settings last.
			conn.execute("SET max_temp_directory_size = ?", [JOB_MAX_TEMP if writer else WEB_MAX_TEMP])
			conn.execute("SET enable_external_access = false")
			conn.execute("SET lock_configuration = true")
	except BaseException:
		conn.close()
		raise
	return conn


def _check_enabled() -> None:
	if frappe.get_site_config().get(DISABLE_KEY):
		raise RuntimeError("DuckDB is disabled.")


def _site_directory() -> Path:
	return Path(frappe.get_site_path("private", DIR_NAME)).absolute()


def _private_directory(path: Path, *, create: bool = False) -> None:
	if create:
		with suppress(FileExistsError):
			os.mkdir(path, 0o700)
	info = path.lstat()
	if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
		raise UnsafePath("DuckDB directory must be owned by the process user and have mode 0700.")


def _regular_file(path: Path) -> os.stat_result | None:
	try:
		info = path.lstat()
	except FileNotFoundError:
		return None
	if not stat.S_ISREG(info.st_mode):
		raise UnsafePath("DuckDB file or sidecar is not a regular file.")
	return info


def _reap_tmp_folder(path: Path, cutoff: float) -> None:
	info = path.lstat()
	if (
		not stat.S_ISDIR(info.st_mode)
		or info.st_uid != os.geteuid()
		or stat.S_IMODE(info.st_mode) != 0o700
		or info.st_mtime >= cutoff
	):
		return
	for entry in path.iterdir():
		info = entry.lstat()
		if not stat.S_ISREG(info.st_mode) or info.st_mtime >= cutoff:
			return
	_remove_tmp_folder(path)


def _remove_tmp_folder(path: Path) -> None:
	_private_directory(path)
	for entry in path.iterdir():
		if _regular_file(entry) is not None:
			entry.unlink(missing_ok=True)
	path.rmdir()


def _meta_text(value) -> str | None:
	if isinstance(value, datetime):
		return value.isoformat(timespec="microseconds")
	return None if value is None else str(value)


def _native_type(name: str):
	return getattr(sys.modules.get("duckdb"), name, ())
