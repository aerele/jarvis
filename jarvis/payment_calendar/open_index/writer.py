"""The writer of the open-item index: apply a `BuildResult` to one build (design I-1, S-7, A5; plan T7, BN-18).

`apply` runs in the caller's fenced transaction and never commits: the caller (delta, rebuild slice,
reconcile) adds its own writes (Book Month, watermarks) and commits once, after its own
`lock.assert_held()`. `apply` never retries (BN-35): on a deadlock or lock-wait timeout it rolls back the
whole transaction and raises `WriteConflict`. The slice owner then runs the WHOLE slice again from its last
committed cursor with `retry_slice` (slices are idempotent), so more than one `apply` per transaction is safe.

For every voucher of `result.voucher_keys` the old Open Item rows go and the new ones come, even when no new
row comes back (BN-18); the same holds for the Outlier Term rows of `result.outlier_keys`. Open Day is then
recomputed, from Open Item, for every key that an old or a new row touches. Rows are deleted by primary-key
list and written with `bulk_insert`; the company and the build are in every WHERE.
"""

import hashlib
import time
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

import frappe
from frappe.utils import now_datetime

from jarvis.payment_calendar.open_index import state
from jarvis.payment_calendar.open_index.constants import (
	DEADLOCK_RETRIES,
	DELETE_CHUNK,
	DOCTYPE_OPEN_DAY,
	DOCTYPE_OPEN_ITEM,
	DOCTYPE_OUTLIER,
	INSERT_CHUNK,
	INVOICE_DOCTYPE,
	UNDATED,
)
from jarvis.payment_calendar.open_index.lock import Lock, LockLost
from jarvis.payment_calendar.open_index.voucher_build import BuildResult

ITEM_TABLE = f"tab{DOCTYPE_OPEN_ITEM}"
DAY_TABLE = f"tab{DOCTYPE_OPEN_DAY}"
OUTLIER_TABLE = f"tab{DOCTYPE_OUTLIER}"

_ITEM_FIELDS = (
	"name",
	"company",
	"build_version",
	"side",
	"voucher_type",
	"voucher_no",
	"account",
	"party_type",
	"party",
	"term_idx",
	"due_date",
	"posting_date",
	"kind",
	"adjustment_kind",
	"amount_company",
	"open_company",
	"open_account",
	"account_currency",
	"amount_account",
	"is_opening",
	"return_against",
	"row_hash",
)
_OUTLIER_FIELDS = (
	"name",
	"company",
	"build_version",
	"side",
	"invoice",
	"term_idx",
	"due_date",
	"posting_date",
)
_STAMP_FIELDS = ("creation", "modified", "modified_by", "owner")
_DAY_FIELDS = (
	"name",
	"company",
	"build_version",
	"side",
	"date_basis",
	"day",
	"kind",
	"open_company",
	"item_count",
	"voucher_count",
)

_INVOICE_DOCTYPES = frozenset(INVOICE_DOCTYPE.values())
_SIDE_OF = {doctype: side for side, doctype in INVOICE_DOCTYPE.items()}
_DUE_KINDS = (
	"term",
	"due",
)  # dated by `due_date`; an adjustment is always on UNDATED (R4); breach is never summed
_RETRY_ERRNOS = (1213, 1205)  # deadlock, lock wait timeout (a native error that Frappe did not convert)
_BACKOFF_S = 0.2
# Money is read as text and summed in the database: no float on the way (G-7).
_AGGREGATES = (
	"CAST(SUM(open_company) AS CHAR) AS open_total, COUNT(*) AS n_items, "
	"COUNT(DISTINCT voucher_type, voucher_no) AS n_vouchers"
)


class WriteConflict(Exception):
	"""A deadlock or lock wait timeout ended the transaction (rolled back). The slice owner runs the slice again."""


@dataclass(frozen=True)
class ApplyStats:
	"""What one `apply` changed. `rows_delta` = Open Item rows inserted - deleted."""

	vouchers: int
	items_deleted: int
	items_inserted: int
	outliers_deleted: int
	outliers_inserted: int
	open_days_written: int
	open_days_deleted: int

	@property
	def rows_delta(self) -> int:
		return self.items_inserted - self.items_deleted


# -- apply ------------------------------------------------------------------------------------


def apply(lock: Lock, company: str, build_version: int, result: BuildResult) -> ApplyStats:
	"""Replace the rows of `result` in build `build_version` of `company`, in the caller's transaction.

	Raises `LockLost` when the lock or the fence is gone, or `build_version` is neither the current nor the
	building build of the state. Raises `ValueError` for a result that holds a row of another company or
	build, or a row outside its own key lists (nothing is written then). Raises `WriteConflict` (after a
	rollback of the whole transaction) on a deadlock or lock wait timeout.
	"""
	_check_result(company, build_version, result)
	try:
		return _apply_once(lock, company, build_version, result)
	except Exception as error:
		if not _is_retryable(error):
			raise
		frappe.db.rollback()  # the earlier writes of the caller's slice go too: it runs the slice again
		raise WriteConflict(str(error)) from error


def retry_slice(run, *, reset=None):
	"""Run `run()` (one whole slice); on a deadlock or lock wait run it again, up to `DEADLOCK_RETRIES` more times.

	One loop for the delta slice, the rebuild slice and the reconcile chunk. A conflict is a `WriteConflict`
	(`apply` has rolled back already) or a raw deadlock / lock-wait error from any other statement of the slice
	(`frappe.QueryDeadlockError`, `frappe.QueryTimeoutError`, a native 1213 or 1205); the raw one is rolled back
	here. `reset()` runs before each new attempt to restore the slice owner's in-memory state (cursors, seen
	parties). Each retry writes one log line (class and attempt, no text). The last conflict is raised as a
	`WriteConflict`. Only a slice that starts from its last committed cursor may use this.
	"""
	for attempt in range(DEADLOCK_RETRIES + 1):
		try:
			return run()
		except Exception as error:
			conflict = isinstance(error, WriteConflict)
			if not conflict and not _is_retryable(error):
				raise
			if not conflict:
				frappe.db.rollback()  # the whole slice goes: it runs again from its last committed cursor
			if attempt == DEADLOCK_RETRIES:
				if conflict:
					raise
				raise WriteConflict(type(error).__name__) from error
			frappe.logger("payment_calendar").warning(
				"pcal2_write_retry class=%s attempt=%s", type(error).__name__, attempt + 1
			)
			if reset is not None:
				reset()
			time.sleep(_BACKOFF_S * 2**attempt)


def _apply_once(lock: Lock, company: str, build_version: int, result: BuildResult) -> ApplyStats:
	row = state.begin_write(lock)
	if not build_version or build_version not in (row.build_version, row.building_version):
		raise LockLost(f"Build {build_version} is neither the current nor the building build of the state.")

	old_items = _old_items(company, build_version, result.voucher_keys)
	old_outliers = _old_outlier_names(company, build_version, result.outlier_keys)
	items_deleted = _delete(ITEM_TABLE, company, build_version, [old["name"] for old in old_items])
	outliers_deleted = _delete(OUTLIER_TABLE, company, build_version, old_outliers)
	_insert(DOCTYPE_OPEN_ITEM, _ITEM_FIELDS, result.items)
	_insert(DOCTYPE_OUTLIER, _OUTLIER_FIELDS, result.outliers)

	written, removed = recompute_open_day(
		company, build_version, open_day_keys(old_items) | open_day_keys(result.items)
	)
	stats = ApplyStats(
		vouchers=len(result.voucher_keys),
		items_deleted=items_deleted,
		items_inserted=len(result.items),
		outliers_deleted=outliers_deleted,
		outliers_inserted=len(result.outliers),
		open_days_written=written,
		open_days_deleted=removed,
	)
	# `index_rows` counts the current build (SC2). A building build is counted by its rebuild, at the flip.
	if stats.rows_delta and build_version == row.build_version:
		state.save(lock, row, {"index_rows": max(0, (row.index_rows or 0) + stats.rows_delta)})
	lock.assert_held()  # the caller commits next: a lost lock must stop it here
	return stats


# -- Open Day ---------------------------------------------------------------------------------


def open_day_name(company: str, build_version: int, side: str, date_basis: str, day: date, kind: str) -> str:
	return _sha1(company, build_version, side, date_basis, day.isoformat(), kind)


def open_day_keys(rows) -> set[tuple]:
	"""The Open Day keys (side, date_basis, day, kind) that Open Item `rows` (dicts) count into (I-1, R4).

	Due basis: term, due and adjustment rows; an adjustment always on UNDATED, a row without due date on
	UNDATED. Posting basis: SI / PI term rows that are not opening, on the posting date. A breach row: none.
	"""
	keys = set()
	for row in rows:
		kind, side = row["kind"], row["side"]
		if kind == "adjustment":
			keys.add((side, "due", UNDATED, kind))
		elif kind in _DUE_KINDS:
			keys.add((side, "due", row["due_date"] or UNDATED, kind))
		if _counts_on_posting(row):
			keys.add((side, "posting", row["posting_date"], "term"))
	return keys


def recompute_open_day(company: str, build_version: int, day_keys) -> tuple[int, int]:
	"""Recompute each key of `day_keys` from Open Item: upsert its total, delete it when it is empty.

	Returns (rows written, rows deleted). Needs the writer transaction (`state.begin_write`) of `company`.
	"""
	if not state.is_fenced(company):
		raise RuntimeError("Open Day recompute needs state.begin_write first, in the same transaction.")
	keys = {tuple(key) for key in day_keys}
	totals = {}
	for (side, basis), group in _by_side_and_basis(keys).items():
		reader = _due_totals if basis == "due" else _posting_totals
		totals.update(reader(company, build_version, side, group))
	present = {key: totals[key] for key in keys if key in totals}
	_upsert_days(company, build_version, present)
	empty = sorted(keys - present.keys(), key=lambda key: tuple(str(part) for part in key))
	removed = _delete(
		DAY_TABLE, company, build_version, [open_day_name(company, build_version, *key) for key in empty]
	)
	return len(present), removed


def _counts_on_posting(row) -> bool:
	return (
		row["voucher_type"] in _INVOICE_DOCTYPES
		and row["kind"] == "term"
		and not row["is_opening"]
		and row["posting_date"] is not None
	)


def _by_side_and_basis(keys) -> dict[tuple, list]:
	grouped: dict[tuple, list] = {}
	for key in sorted(keys, key=lambda key: tuple(str(part) for part in key)):
		grouped.setdefault((key[0], key[1]), []).append(key)
	return grouped


def _due_totals(company, build_version, side, keys) -> dict:
	totals = {}
	dated = [key for key in keys if key[3] in _DUE_KINDS]
	if dated:
		days = sorted({key[2] for key in dated})
		kinds = sorted({key[3] for key in dated})
		condition = "due_date IN %(days)s"
		if UNDATED in days:
			condition = f"({condition} OR due_date IS NULL)"  # no due date = the undated day
		rows = frappe.db.sql(
			f"SELECT CAST(IFNULL(due_date, %(undated)s) AS DATE) AS bucket, kind, {_AGGREGATES} FROM `{ITEM_TABLE}` "  # nosemgrep: frappe-sql-format-injection -- constants only; values are bound
			"WHERE company = %(company)s AND build_version = %(build_version)s AND side = %(side)s "
			f"AND kind IN %(kinds)s AND {condition} GROUP BY bucket, kind",  # nosemgrep: frappe-sql-format-injection -- condition is a fixed text
			{
				"undated": UNDATED,
				"company": company,
				"build_version": build_version,
				"side": side,
				"kinds": kinds,
				"days": days,
			},
			as_dict=True,
		)
		wanted = {(key[2], key[3]) for key in dated}
		for row in rows:
			if (row.bucket, row.kind) in wanted:
				totals[(side, "due", row.bucket, row.kind)] = _total(row)
	if (side, "due", UNDATED, "adjustment") in keys:
		row = frappe.db.sql(
			f"SELECT {_AGGREGATES} FROM `{ITEM_TABLE}` "  # nosemgrep: frappe-sql-format-injection -- constants only; values are bound
			"WHERE company = %(company)s AND build_version = %(build_version)s AND side = %(side)s "
			"AND kind = 'adjustment'",
			{"company": company, "build_version": build_version, "side": side},
			as_dict=True,
		)[0]
		if row.n_items:
			totals[(side, "due", UNDATED, "adjustment")] = _total(row)
	return totals


def _posting_totals(company, build_version, side, keys) -> dict:
	days = sorted({key[2] for key in keys if key[3] == "term"})
	if not days:
		return {}
	rows = frappe.db.sql(
		f"SELECT posting_date AS bucket, {_AGGREGATES} FROM `{ITEM_TABLE}` "  # nosemgrep: frappe-sql-format-injection -- constants only; values are bound
		"WHERE company = %(company)s AND build_version = %(build_version)s AND side = %(side)s "
		"AND kind = 'term' AND is_opening = 0 AND voucher_type IN %(types)s AND posting_date IN %(days)s "
		"GROUP BY bucket",
		{
			"company": company,
			"build_version": build_version,
			"side": side,
			"types": sorted(_INVOICE_DOCTYPES),
			"days": days,
		},
		as_dict=True,
	)
	return {(side, "posting", row.bucket, "term"): _total(row) for row in rows}


def _total(row) -> tuple[Decimal, int, int]:
	return Decimal(row.open_total), row.n_items, row.n_vouchers


def _upsert_days(company: str, build_version: int, totals: dict) -> None:
	stamp, user = now_datetime(), state.STAMP_USER
	rows = [
		(
			open_day_name(company, build_version, *key),
			company,
			build_version,
			*key,  # side, date_basis, day, kind: the order of _DAY_FIELDS
			*total,  # open_company, item_count, voucher_count
		)
		for key, total in sorted(totals.items(), key=lambda pair: tuple(str(part) for part in pair[0]))
	]
	for start in range(0, len(rows), INSERT_CHUNK):
		chunk = rows[start : start + INSERT_CHUNK]
		placeholders = ", ".join(["(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"] * len(chunk))
		values = []
		for row in chunk:
			values += [*row, stamp, stamp, user, user]
		frappe.db.sql(
			f"INSERT INTO `{DAY_TABLE}` ({', '.join(f'`{field}`' for field in _DAY_FIELDS)}, "  # nosemgrep: frappe-sql-format-injection -- constant names; values are bound
			f"creation, modified, owner, modified_by) VALUES {placeholders} "  # nosemgrep: frappe-sql-format-injection -- only placeholders are formatted in
			"ON DUPLICATE KEY UPDATE open_company = VALUES(open_company), item_count = VALUES(item_count), "
			"voucher_count = VALUES(voucher_count), modified = VALUES(modified)",
			values,
		)


# -- Open Item / Outlier Term rows ------------------------------------------------------------


def _old_items(company: str, build_version: int, voucher_keys) -> list:
	"""The columns of the current rows of the vouchers that the Open Day keys come from."""
	by_type: dict[str, list[str]] = {}
	for voucher_type, voucher_no in voucher_keys:
		by_type.setdefault(voucher_type, []).append(voucher_no)
	rows = []
	for voucher_type, names in sorted(by_type.items()):
		for chunk in _chunks(names, DELETE_CHUNK):
			rows += frappe.db.sql(
				"SELECT name, side, voucher_type, voucher_no, kind, due_date, posting_date, is_opening "
				f"FROM `{ITEM_TABLE}` "  # nosemgrep: frappe-sql-format-injection -- constant table name
				"WHERE company = %(company)s AND build_version = %(build_version)s "
				"AND voucher_type = %(voucher_type)s AND voucher_no IN %(names)s",
				{
					"company": company,
					"build_version": build_version,
					"voucher_type": voucher_type,
					"names": chunk,
				},
				as_dict=True,
			)
	return rows


def _old_outlier_names(company: str, build_version: int, outlier_keys) -> list[str]:
	by_side: dict[str, list[str]] = {}
	for doctype, invoice in outlier_keys:
		by_side.setdefault(_SIDE_OF[doctype], []).append(invoice)
	names = []
	for side, invoices in sorted(by_side.items()):
		for chunk in _chunks(invoices, DELETE_CHUNK):
			rows = frappe.db.sql(
				f"SELECT name FROM `{OUTLIER_TABLE}` "  # nosemgrep: frappe-sql-format-injection -- constant table name
				"WHERE company = %(company)s AND build_version = %(build_version)s "
				"AND side = %(side)s AND invoice IN %(invoices)s",
				{"company": company, "build_version": build_version, "side": side, "invoices": chunk},
			)
			names += [row[0] for row in rows]
	return names


def _delete(table: str, company: str, build_version: int, names: list[str]) -> int:
	"""Delete rows by primary-key list; the company and the build stay in the WHERE. Returns the count."""
	deleted = 0
	for chunk in _chunks(names, DELETE_CHUNK):
		frappe.db.sql(
			f"DELETE FROM `{table}` WHERE name IN %(names)s "  # nosemgrep: frappe-sql-format-injection -- table is a module constant
			"AND company = %(company)s AND build_version = %(build_version)s",
			{"names": chunk, "company": company, "build_version": build_version},
		)
		deleted += frappe.db._cursor.rowcount
	return deleted


def _insert(doctype: str, fields: tuple, rows) -> None:
	if not rows:
		return
	stamp, user = now_datetime(), state.STAMP_USER
	values = [(*(row[field] for field in fields), stamp, stamp, user, user) for row in rows]
	frappe.db.bulk_insert(doctype, [*fields, *_STAMP_FIELDS], values, chunk_size=INSERT_CHUNK)


# -- checks -----------------------------------------------------------------------------------


def _check_result(company: str, build_version: int, result: BuildResult) -> None:
	voucher_keys = {tuple(key) for key in result.voucher_keys}
	outlier_keys = {tuple(key) for key in result.outlier_keys}
	names = set()
	for row in result.items:
		if row["company"] != company or row["build_version"] != build_version:
			raise ValueError("An Open Item row of another company or build was passed to the writer.")
		if (row["voucher_type"], row["voucher_no"]) not in voucher_keys:
			raise ValueError("An Open Item row is outside the voucher keys of its result.")
		if row["name"] in names:
			raise ValueError("Two Open Item rows have the same name.")
		names.add(row["name"])
	names = set()
	for row in result.outliers:
		if row["company"] != company or row["build_version"] != build_version:
			raise ValueError("An Outlier Term row of another company or build was passed to the writer.")
		if (INVOICE_DOCTYPE[row["side"]], row["invoice"]) not in outlier_keys:
			raise ValueError("An Outlier Term row is outside the outlier keys of its result.")
		if row["name"] in names:
			raise ValueError("Two Outlier Term rows have the same name.")
		names.add(row["name"])
	for doctype, _ in outlier_keys:
		if doctype not in _SIDE_OF:
			raise ValueError(f"{doctype!r} is not an invoice doctype: it has no outlier rows.")


def _is_retryable(error: Exception) -> bool:
	if isinstance(error, frappe.QueryDeadlockError | frappe.QueryTimeoutError):
		return True
	return (
		isinstance(error, frappe.db.OperationalError) and bool(error.args) and error.args[0] in _RETRY_ERRNOS
	)


def _chunks(items: list, size: int):
	for start in range(0, len(items), size):
		yield items[start : start + size]


def _sha1(*parts) -> str:
	return hashlib.sha1("\0".join(str(part) for part in parts).encode()).hexdigest()
