"""Index State of the open-item index: one row per company (design 4.2, G-3, E-o, I-3; A5, A8).

Reads name their columns, never `*`, and never read `seen_set` unless asked: the seen-set is up to
`SEEN_SET_MAX_BYTES` and most readers do not need it.

Writes are fenced (A5). `begin_write` opens the writer transaction: it checks the lock, then reads the row
`FOR UPDATE` and compares `writer_epoch` with the epoch of the grant. `save` is an UPDATE guarded by the same
epoch that must change exactly one row. Neither ever inserts: a purged state is never created again by a
writer that was already running (only `create` makes a row, and only a reader of a missing state calls it).

MariaDB with `innodb_snapshot_isolation` ON refuses a lock or an insert on a row that another connection
committed after the snapshot of this transaction (#3324). Both go through `txn.replay_on_conflict`.
"""

import json
import secrets
from datetime import datetime, timedelta

import frappe
from frappe.utils import now_datetime

from jarvis.chat import txn
from jarvis.payment_calendar.open_index import metrics
from jarvis.payment_calendar.open_index.constants import (
	DOCTYPE_STATE,
	FULL_RECONCILE_INTERVAL,
	INDEX_FORMAT,
	OVERLAP,
	RECONCILE_INTERVAL,
	SEEN_SET_MAX_BYTES,
)
from jarvis.payment_calendar.open_index.constants import STATE_TABLE as TABLE
from jarvis.payment_calendar.open_index.lock import Lock, LockLost

JSON_COLUMNS = (
	"rebuild_start",
	"rebuild_checkpoint",
	"ple_cursor",
	"invoice_cursor",
	"reconcile_mark",
	"duck_build_progress",
)
# Every column of the state except `seen_set` (read on its own) and Frappe's own bookkeeping columns.
STATE_COLUMNS = (
	"company",
	"index_format",
	"code_version",
	"writer_epoch",
	"build_version",
	"building_version",
	"building_large",
	"building_started",
	"building_heartbeat",
	"rebuild_reason",
	"cache_token",
	"system_timezone",
	"precisions",
	"ple_wm",
	"invoice_wm",
	"unreconcile_wm",
	"ral_wm",
	"lmin_receivable",
	"lmax_receivable",
	"lmin_payable",
	"lmax_payable",
	"window_set",
	"building_lmin_receivable",
	"building_lmax_receivable",
	"building_lmin_payable",
	"building_lmax_payable",
	"building_window_set",
	"index_rows",
	"last_delta_at",
	"last_delta_outcome",
	"last_rebuild_at",
	"last_rebuild_outcome",
	"last_reconcile_at",
	"last_reconcile_outcome",
	"last_full_reconcile_at",
	"last_opened",
	"error_code",
	"duck_pair_status",
	"duck_reason",
	"duck_active",
	"duck_file_a",
	"duck_file_b",
	"duck_wm_a",
	"duck_wm_b",
	"duck_nonce_a",
	"duck_nonce_b",
	"duck_pair_id",
	"duck_format",
	"duck_token",
	"duck_settings_fp",
	"duck_p",
	"duck_caught_up_at",
	"duck_bytes",
	"duck_published_bytes",
	"duck_build_status",
	"duck_build_file",
	"duck_build_file2",
	"duck_build_id",
	"duck_build_nonce",
	"duck_build_wm",
	"duck_build_format",
	"duck_build_token",
	"duck_build_settings_fp",
	"duck_build_p",
	"duck_build_heartbeat",
	"duck_build_recoveries",
	"duck_build_failed_at",
	"duck_rebuild_fp",
	"duck_restore_nonce",
	"duck_auto_day",
	"duck_auto_count",
	"duck_parity_at",
	*JSON_COLUMNS,
)
# `writer_epoch` moves only through the lock grant; `company` is the name.
_PROTECTED = frozenset({"company", "writer_epoch"})
_WRITABLE = frozenset(STATE_COLUMNS) - _PROTECTED
_FENCED = "pcal2_fenced_companies"  # on frappe.local: companies whose writer transaction is open
_EPOCH = datetime(1970, 1, 1)
# The user that every index row is stamped with, whoever queued the job (S-7): a row never names an end user.
STAMP_USER = "Administrator"


class IndexState:
	"""The named columns of one Index State row; JSON columns are decoded. Missing columns are `None`."""

	__slots__ = STATE_COLUMNS

	def __init__(self, **values):
		unknown = set(values) - set(STATE_COLUMNS)
		if unknown:
			raise TypeError(f"unknown Index State columns: {sorted(unknown)}")
		for column in STATE_COLUMNS:
			setattr(self, column, values.get(column))

	@classmethod
	def from_row(cls, row) -> "IndexState":
		values = dict(row)
		for column in JSON_COLUMNS:
			values[column] = _decode_json(values.get(column))
		return cls(**values)


class SeenSet:
	"""PLE rows already applied inside the overlap, as {name: change value in microseconds} (4.2, A8).

	The key is the pair (name, change value): a row changed again after it was applied is not "seen".
	A dropped set (`dropped` = True, stored as NULL) knows nothing: callers treat it as "re-read the overlap".
	"""

	def __init__(self, entries: dict[str, int] | None = None, dropped: bool = False):
		self._entries = dict(entries or {})
		self.dropped = dropped

	@classmethod
	def dropped_set(cls) -> "SeenSet":
		return cls(dropped=True)

	@classmethod
	def decode(cls, text: str | None) -> "SeenSet":
		"""NULL and text that is not a JSON map of integers both mean dropped: the safe answer."""
		if text is None:
			return cls.dropped_set()
		try:
			data = json.loads(text)
			if not isinstance(data, dict):
				raise ValueError
			return cls({str(name): int(value) for name, value in data.items()})
		except (ValueError, TypeError):
			return cls.dropped_set()

	def add(self, name: str, change) -> None:
		self._entries[name] = _micros(change)
		self.dropped = False

	def contains(self, name: str, change) -> bool:
		return self._entries.get(name) == _micros(change)

	def prune(self, floor) -> None:
		"""Forget entries with a change value below `floor` (an entry AT the floor stays)."""
		limit = _micros(floor)
		self._entries = {name: value for name, value in self._entries.items() if value >= limit}

	def drop(self) -> None:
		self._entries = {}
		self.dropped = True

	def encode(self) -> str:
		return json.dumps(self._entries, sort_keys=True, separators=(",", ":"))

	def __len__(self) -> int:
		return len(self._entries)


def get(company: str) -> IndexState | None:
	"""The state of `company` by primary key (named columns, no seen-set), or None."""
	rows = frappe.db.sql(  # nosemgrep: frappe-sql-format-injection -- TABLE and STATE_COLUMNS, company bound
		f"SELECT {_column_list()} FROM `{TABLE}` WHERE name = %s",
		(company,),
		as_dict=True,
	)
	return IndexState.from_row(rows[0]) if rows else None


def get_seen(company: str) -> SeenSet:
	"""The seen-set of `company`. No row, NULL or damaged text: a dropped set."""
	rows = frappe.db.sql(  # nosemgrep: frappe-sql-format-injection -- TABLE, company bound
		f"SELECT seen_set FROM `{TABLE}` WHERE name = %s",
		(company,),
	)
	return SeenSet.decode(rows[0][0]) if rows else SeenSet.dropped_set()


def create(company: str) -> bool:
	"""Make the state of `company` if it is missing; True when this call made it. Never changes a row.

	A company that does not exist gets no state (False): a job or a read that runs after the company was deleted
	must not make an orphan row that no purge would remove (SEC-m3).

	If another connection changed the row after this transaction's snapshot, a transaction that holds only reads
	is ended, and the company check and the insert run again. With a pending write or callback,
	`frappe.QueryDeadlockError` goes to the caller.
	"""

	def insert() -> bool:
		if not company_exists(company):
			return False
		stamp = now_datetime()
		frappe.db.sql(
			f"INSERT IGNORE INTO `{TABLE}` (name, company, index_format, system_timezone, precisions, cache_token, "
			"writer_epoch, build_version, building_version, window_set, creation, modified, owner, modified_by) "
			"VALUES (%s, %s, %s, %s, %s, %s, 0, 0, 0, 0, %s, %s, %s, %s)",
			(
				company,
				company,
				INDEX_FORMAT,
				system_timezone(),
				precisions(company),
				new_cache_token(),
				stamp,
				stamp,
				STAMP_USER,
				STAMP_USER,
			),
		)
		return _rows_changed() == 1

	return txn.replay_on_conflict(insert, label="pcal2_state_create")


def company_exists(company: str) -> bool:
	"""True when a Company document of this name exists."""
	return bool(company) and bool(frappe.db.exists("Company", company))


def begin_write(lock: Lock) -> IndexState:
	"""Open the writer transaction: lock the state row and check the epoch (A5). Raises `LockLost`.

	The lock grant commits to the row on its own connection, so an older snapshot cannot lock it. A transaction
	that holds only reads is then ended and the row is locked again, so data read before the lock can be old:
	check it against the returned row. With a pending write or callback, `frappe.QueryDeadlockError` goes to
	the caller.
	"""
	lock.assert_held()

	def lock_row() -> list:
		return frappe.db.sql(  # nosemgrep: frappe-sql-format-injection -- TABLE and STATE_COLUMNS are constants, company is bound
			f"SELECT {_column_list()} FROM `{TABLE}` WHERE name = %s FOR UPDATE",
			(lock.company,),
			as_dict=True,
		)

	rows = txn.replay_on_conflict(lock_row, label="pcal2_begin_write")
	if not rows or rows[0].writer_epoch != lock.epoch:
		raise LockLost(f"The writer fence of {lock.name} no longer matches the Index State row.")
	_mark_fenced(lock.company)
	return IndexState.from_row(rows[0])


def save(lock: Lock, state: IndexState, fields: dict) -> None:
	"""Write `fields` under the fence; exactly one row must change, else `LockLost`. Never inserts.

	`fields` maps column names to values. JSON columns take JSON-able values (datetimes as text). The key
	`seen_set` takes a `SeenSet` (or None); one over `SEEN_SET_MAX_BYTES` is stored as NULL and alerted (A8).
	"""
	assignments, values = _assignments(lock.company, fields)
	stamp = now_datetime()
	# `modified` must always move: MariaDB counts changed rows, so an identical save would count as zero.
	frappe.db.sql(
		f"UPDATE `{TABLE}` SET {', '.join(assignments)}"
		f"{', ' if assignments else ''}modified = GREATEST(%s, COALESCE(modified + INTERVAL 1 MICROSECOND, %s)) "
		"WHERE name = %s AND writer_epoch = %s",
		(*values, stamp, stamp, lock.company, lock.epoch),
	)
	if _rows_changed() != 1:
		raise LockLost(f"The Index State row of {lock.name} was not changed: the fence is lost.")
	for column, value in fields.items():
		if column != "seen_set":
			setattr(state, column, value)


def mark_reconcile_due(company: str) -> None:
	"""Set `last_reconcile_at` to NULL, so `reconcile_due` is true and the next tick or page open queues one.

	For a reconcile that maintenance mode kept from running while a run or a stop had work left for it: a
	reconcile job does nothing in maintenance, and nothing else records that work. It is one UPDATE of one
	column in its own commit, with no fence: only the end of a reconcile writes this column, and a reconcile
	that ends at the same time has done the work. Call it only in maintenance mode: a NULL turns the overview
	to "preparing" until a reconcile ends.
	"""
	_clear_stamp(company, "last_reconcile_at")


def mark_full_reconcile_due(company: str) -> None:
	"""Set `last_full_reconcile_at` to NULL, so `reconcile_due` is `full` and the next tick or page open queues the full run.

	For the full reconcile that the flip of an `open-only` build owes and could not queue because maintenance mode was on.
	It is the same write as `mark_reconcile_due`, on the column of the full run: the overview reads `last_reconcile_at`
	alone, so it stays as it is. Call it only in maintenance mode.
	"""
	_clear_stamp(company, "last_full_reconcile_at")


def _clear_stamp(company: str, column: str) -> None:
	frappe.db.rollback()
	index_state = frappe.qb.DocType(DOCTYPE_STATE)
	frappe.qb.update(index_state).set(index_state[column], None).where(index_state.name == company).run()
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- the mark must outlive the stopped job


def is_fenced(company: str) -> bool:
	"""True while the writer transaction of `company` (opened by `begin_write`) is still open."""
	return company in getattr(frappe.local, _FENCED, ())


def rebuild_reason(state: IndexState) -> str | None:
	"""Why this state needs a rebuild: `format` (E-o), `timezone` (4.2), `precision` (EDG-m4), `first_fill`; else None.

	`precision`: the stored open and share precisions differ from the ones the build would use now (a change of
	System Settings or of the company currency format): term shares and rounding are stale. A state with no
	stored pair (written before the field existed) has no precision reason."""
	if state.index_format != INDEX_FORMAT:
		return "format"
	if state.system_timezone != system_timezone():
		return "timezone"
	if state.precisions and state.company and state.precisions != precisions(state.company):
		return "precision"
	if not state.build_version and not state.building_version:
		return "first_fill"
	return None


def needs_rebuild(state: IndexState, now: datetime) -> bool:
	"""True when `rebuild_reason` names a reason. `now` is part of the frozen signature; no rule uses it."""
	return rebuild_reason(state) is not None


def reconcile_due(state: IndexState, now: datetime) -> str:
	"""`full` (never, or 24 h or more since the last full one), `partial` (6 h or more), else `none`."""
	if _older_than(state.last_full_reconcile_at, now, FULL_RECONCILE_INTERVAL):
		return "full"
	if _older_than(state.last_reconcile_at, now, RECONCILE_INTERVAL):
		return "partial"
	return "none"


def unapplied(state: IndexState, seen: SeenSet, ple_rows) -> list:
	"""The rows (each with `name` and `change`) the index has not applied yet (I-3).

	Unapplied = change > `ple_wm`, or at or above `ple_wm - OVERLAP` and not in the seen-set. A dropped
	seen-set only has the first rule. Without a watermark nothing has been applied.
	"""
	wm = state.ple_wm
	floor = None if wm is None else wm - OVERLAP
	return [row for row in ple_rows if _is_unapplied(row, wm, floor, seen)]


def new_build_version() -> int:
	"""A random non-zero 62-bit number: 0 means "no build" (ruling #6)."""
	version = 0
	while version == 0:
		version = secrets.randbits(62)
	return version


def new_cache_token() -> str:
	return secrets.token_hex(16)


def system_timezone() -> str:
	return frappe.utils.get_system_timezone()


def precisions(company: str) -> str:
	"""The (open, share) precisions a build of `company` uses now, as text: `"2,2"` (rule D-1, K-37)."""
	from jarvis.payment_calendar.open_index import (
		voucher_build,  # the build module reads state for nothing; keep import light
	)

	open_precision, share_precision = voucher_build.precisions(company)
	return f"{open_precision},{share_precision}"


def _is_unapplied(row, wm, floor, seen: SeenSet) -> bool:
	name, change = _field(row, "name"), _field(row, "change")
	if wm is None or change > wm:
		return True
	if seen.dropped:
		return False
	return change >= floor and not seen.contains(name, change)


def _assignments(company: str, fields: dict) -> tuple[list[str], list]:
	assignments, values = [], []
	for column, value in fields.items():
		if column == "seen_set":
			value = _encode_seen(company, value)
		elif column in JSON_COLUMNS:
			value = None if value is None else json.dumps(value, sort_keys=True, default=str)
		elif column not in _WRITABLE:
			raise ValueError(f"Index State column {column!r} is not writable")
		assignments.append(f"`{column}` = %s")
		values.append(value)
	return assignments, values


def _encode_seen(company: str, seen: SeenSet | None) -> str | None:
	if seen is None or seen.dropped:
		return None
	text = seen.encode()
	if len(text.encode()) <= SEEN_SET_MAX_BYTES:
		return text
	# Cut whole, never partly: a partial set would call applied rows "not seen" at random.
	metrics.queue_alert("seen_set_dropped", company, f"seen_set_dropped entries={len(seen)}")
	seen.drop()
	return None


def _mark_fenced(company: str) -> None:
	"""Remember the open writer transaction; a commit or a rollback ends it (Frappe resets the other list)."""
	fenced = getattr(frappe.local, _FENCED, None)
	if fenced is None:
		fenced = set()
		setattr(frappe.local, _FENCED, fenced)
	if not fenced:
		frappe.db.after_commit.add(_clear_fence)
		frappe.db.after_rollback.add(_clear_fence)
	fenced.add(company)


def _clear_fence() -> None:
	getattr(frappe.local, _FENCED, set()).clear()


def _rows_changed() -> int:
	"""Rows the last write changed (MariaDB counts changed rows, not matched rows)."""
	return frappe.db._cursor.rowcount


def _column_list() -> str:
	return ", ".join(f"`{column}`" for column in STATE_COLUMNS)


def _decode_json(text):
	if not text:
		return None
	try:
		return json.loads(text)
	except ValueError:
		return None


def _micros(value) -> int:
	if isinstance(value, int):
		return value
	return (value - _EPOCH) // timedelta(microseconds=1)


def _older_than(stamp: datetime | None, now: datetime, interval: timedelta) -> bool:
	return stamp is None or now - stamp >= interval


def _field(row, key: str):
	return row[key] if isinstance(row, dict) else getattr(row, key)
