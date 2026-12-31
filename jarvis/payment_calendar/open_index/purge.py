"""Purge of the open-item index: one company, a whole site, the Redis keys and the janitor job (design 5 Purge,
G-3a, A6, B4; plan T13, BN-17, BN-37).

`purge_in_transaction(company)` runs in the CALLER's transaction (a Company delete, a Transaction Deletion
Record). It locks the Index State row first (`SELECT ... FOR UPDATE`, the order of the writer: Index State, then
Book Month, so a delta that holds the row and has bumped a book makes the purge wait, never deadlock), deletes the
Index State row and the company's Book Month rows, and captures the build versions the company has. After the
commit it queues `purge_rows_job` for those versions, always (the job also clears the company's Redis keys, so no
Redis scan runs in a request). The commit also removes the captured DuckDB file families under their file locks.
A database error in the transaction propagates, so the caller fails as one unit and nothing is queued.
The caller's transaction cannot be replayed, and its view can be older than a calendar commit to the rows it
removes, so the lock and the writes run inside `txn.allow_stale_view_locks()` (#3324).

The rows of the big tables (Open Item, Open Day, Outlier Term, Open Candidate) go in the job, by (company,
build_version in the captured versions) and never by company alone: a company created again before the job runs has
a new build version, and that build stays (A6).
A lost job is covered by the orphan sweep of the janitor (`janitor_job`, T12).

The Build Summary rows (the hold of the company and the measurement of its builds) outlive the company: the purge
keeps them and blanks their `sample` column (the one column that holds voucher names). `drop_old_summaries` deletes the rows older than
`SUMMARY_KEEP_DAYS`. A flip can commit a summary row during the delete, outside the view of the delete, so the
blank-out also names the row of the build of the locked state row (`build_summary.summary_name`). The lock stops the
next flip.

`purge_rows_job` has a time budget (`PURGE_SLICE_S`): past it the job queues itself again for the same versions and
stops (every delete is idempotent). In maintenance mode it returns at once, or after the chunk in hand, and queues
nothing: the orphan sweep of the daily job finishes the purge later (D1). It writes one `purge` metrics line per run.
A job that cannot be queued, and a Redis purge that fails, each queue an alert (`enqueue_failed`, `purge_failed`).

The Redis purge is its own SCAN loop on the company prefix (`keys.company_prefix`). `frappe.cache.keys`,
`get_keys` and `delete_keys` are never used: they run `KEYS`, which blocks Redis (G-3a).

Every handler is inert without work: no Index State table (B4) or no state row of the company means no write, no
job and no Redis call.
"""

import time
from datetime import timedelta

import frappe
from frappe.query_builder.functions import Coalesce
from frappe.utils import now_datetime
from redis.exceptions import RedisError

from jarvis.chat import txn
from jarvis.payment_calendar.errors import TIMEOUTS
from jarvis.payment_calendar.open_index import build_summary, jobs, keys, metrics, state
from jarvis.payment_calendar.open_index.constants import (
	DELETE_CHUNK,
	DOCTYPE_BOOK_MONTH,
	DOCTYPE_BUILD_SUMMARY,
	DOCTYPE_STATE,
	INDEX_TABLES,
	STATE_TABLE,
	SUMMARY_KEEP_DAYS,
	present,
)
from jarvis.payment_calendar.open_index.lock import LockLost, WriterBusy
from jarvis.payment_calendar.v2 import constants, switches
from jarvis.payment_calendar.v2 import keys as v2_keys

MONTH_TABLE = f"tab{DOCTYPE_BOOK_MONTH}"
SCAN_COUNT = 500
RETENTION_OPERATION = "schedule_retention"
# Seconds. A purge job runs on `long` with a 300 s limit (`jobs.LONG_TIMEOUT_S`); it stops with room to spare.
PURGE_SLICE_S = 240
# `SCAN MATCH` glob characters. The prefix holds none today; escaped all the same, so no name can widen the match.
_GLOB = str.maketrans({char: f"\\{char}" for char in "\\*?[]"})


def purge_in_transaction(company: str, *, recheck=None, blank_sample: bool = False) -> list[int] | None:
	"""Delete the Index State row and the Book Month rows of `company` in the caller's transaction.

	Return None when there is nothing to purge (no state table, no company, no state row): no job, and no write but
	the `sample` blank-out below.
	Otherwise return the sorted build versions. After commit, queue the row and Redis purge and delete the
	captured DuckDB files. A rollback queues nothing and keeps the files.
	A recheck receives the locked row's activity stamp and building version.
	`blank_sample` is True only for a Company delete or a Transaction Deletion: the Build Summary rows stay, but their
	`sample` column (voucher names) goes. The retention drop of an inactive company that still exists keeps it.
	The blank-out runs AFTER the Index State row is locked and deleted (a flip also locks that row first, then inserts
	its summary row and updates the state row last), and at the end when there is no state row. Its read of the Build
	Summary takes no lock and its UPDATE names rows by primary key. For a build that has no summary row, that UPDATE
	can take a gap lock on the primary key (`_blank_summary_samples`).
	"""
	if not company:
		return None
	if not frappe.db.table_exists(DOCTYPE_STATE):
		return _nothing_to_purge(company, blank_sample)
	if not frappe.db.sql(  # nosemgrep: frappe-sql-format-injection -- STATE_TABLE is constant, company is bound
		f"SELECT name FROM `{STATE_TABLE}` WHERE name = %s", (company,)
	):
		return _nothing_to_purge(company, blank_sample)
	with txn.allow_stale_view_locks():
		locked = frappe.db.sql(
			f"SELECT build_version, building_version, IFNULL(last_opened, creation), "  # nosemgrep: frappe-sql-format-injection -- constant table name
			"duck_file_a, duck_file_b, duck_build_file, duck_build_file2 "
			f"FROM `{STATE_TABLE}` WHERE name = %s FOR UPDATE",
			(company,),
		)
		if not locked:  # gone between the read and the lock: another purge won
			return _nothing_to_purge(company, blank_sample)
		build_version, building_version, last_activity, *duck_files = locked[0]
		if recheck is not None and not recheck(last_activity, building_version):
			return None
		versions = _versions(company, (build_version, building_version))
		names = tuple(name for name in duck_files if name)
		frappe.db.sql(  # nosemgrep: frappe-sql-format-injection -- MONTH_TABLE is constant, company is bound
			f"DELETE FROM `{MONTH_TABLE}` WHERE company = %s", (company,)
		)
		frappe.db.sql(  # nosemgrep: frappe-sql-format-injection -- STATE_TABLE is constant, company is bound
			f"DELETE FROM `{STATE_TABLE}` WHERE name = %s", (company,)
		)
		if blank_sample:
			_blank_summary_samples(company, build_version)
	frappe.db.after_commit.add(lambda: _after_commit(company, versions, names))
	return versions


def _nothing_to_purge(company: str, blank_sample: bool) -> None:
	"""No state row to lock (an inactive company that the retention drop purged): only the sample blank-out is left."""
	if blank_sample:
		_blank_summary_samples(company)


def _blank_summary_samples(company: str, build_version: int = 0) -> None:
	"""Keep the company's Build Summary rows and clear their `sample` column, in the caller's transaction.

	The rows are read first (a read that takes no lock, on the `company_version` index) and the UPDATE names them,
	in primary-key chunks of `DELETE_CHUNK`: no statement locks a range of the `company_version` index, so the UPDATE
	of the rows that the read shows locks no row of another company (a flip of another company inserts its row at once).

	`build_version` is that of the locked state row. A flip can commit the summary row of this build after the
	caller's view, so the read does not show it: its name goes into the UPDATE too. A name that no row has takes a
	gap lock on the primary key until the commit, and an insert into that gap waits. So a name that the view shows is
	not added again: only a build without a summary row takes this lock.
	"""
	if not frappe.db.table_exists(DOCTYPE_BUILD_SUMMARY):
		return
	summary = frappe.qb.DocType(DOCTYPE_BUILD_SUMMARY)
	rows = (
		frappe.qb.from_(summary)
		.select(summary.name, summary.sample.notnull())
		.where(summary.company == company)
		.run()
	)
	names = [name for name, has_sample in rows if has_sample]
	if build_version:
		current = build_summary.summary_name(company, build_version)
		if current not in {name for name, _ in rows}:
			names.append(current)
	if not names:
		return
	with txn.allow_stale_view_locks():
		for start in range(0, len(names), DELETE_CHUNK):
			chunk = names[start : start + DELETE_CHUNK]
			frappe.qb.update(summary).set(summary.sample, None).where(summary.name.isin(chunk)).run()


def has_summary_samples() -> bool:
	"""True when any Build Summary row still holds a `sample` (a site-wide Transaction Deletion has work)."""
	if not frappe.db.table_exists(DOCTYPE_BUILD_SUMMARY):
		return False
	summary = frappe.qb.DocType(DOCTYPE_BUILD_SUMMARY)
	return bool(frappe.qb.from_(summary).select(summary.name).where(summary.sample.notnull()).limit(1).run())


def blank_all_summary_samples() -> int:
	"""Clear the `sample` column of every Build Summary row (a site-wide Transaction Deletion). Return the rows changed.

	Primary-key chunks of `DELETE_CHUNK`, one commit per chunk (a job, never a request), so no statement locks the
	table: the `sample` column has no index.
	"""
	if not frappe.db.table_exists(DOCTYPE_BUILD_SUMMARY):
		return 0
	summary = frappe.qb.DocType(DOCTYPE_BUILD_SUMMARY)
	changed = 0
	while names := (
		frappe.qb.from_(summary)
		.select(summary.name)
		.where(summary.sample.notnull())
		.limit(DELETE_CHUNK)
		.run(pluck=True)
	):
		try:
			frappe.qb.update(summary).set(summary.sample, None).where(summary.name.isin(names)).run()
			frappe.db.commit()  # nosemgrep: frappe-manual-commit -- job, one chunk per transaction; never a request
		except BaseException:
			frappe.db.rollback()  # the open chunk goes; the chunks that committed stay
			raise
		changed += len(names)
	return changed


def drop_old_summaries() -> int:
	"""Delete the Build Summary rows whose `flipped_at` is older than `SUMMARY_KEEP_DAYS`. Return the rows deleted.

	Primary-key chunks of `DELETE_CHUNK`, one commit per chunk (a job, never a request). A site without the table
	has nothing to do.
	"""
	if not frappe.db.table_exists(DOCTYPE_BUILD_SUMMARY):
		return 0
	frappe.db.rollback()
	summary = frappe.qb.DocType(DOCTYPE_BUILD_SUMMARY)
	cutoff = now_datetime() - timedelta(days=SUMMARY_KEEP_DAYS)
	age = Coalesce(summary.flipped_at, summary.creation)  # a row without `flipped_at` ages by its creation
	deleted = 0
	while names := (
		frappe.qb.from_(summary).select(summary.name).where(age < cutoff).limit(DELETE_CHUNK).run(pluck=True)
	):
		try:
			frappe.qb.from_(summary).delete().where(summary.name.isin(names)).run()
			frappe.db.commit()  # nosemgrep: frappe-manual-commit -- scheduled job, one chunk per transaction; never a request
		except BaseException:
			frappe.db.rollback()  # the open chunk goes; the chunks that committed stay
			raise
		deleted += len(names)
	return deleted


def purge_and_commit(company: str, *, recheck=None, blank_sample: bool = False) -> bool:
	"""Finish a scheduled purge in its own transaction."""
	removed = purge_in_transaction(company, recheck=recheck, blank_sample=blank_sample)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- scheduler commits one company at a time
	return removed is not None


def retention_drop(cutoff) -> int:
	"""Drop inactive indexes in activity order, including when a candidate fails."""
	frappe.db.rollback()
	dropped = 0
	cursor = None
	limit = constants.RETENTION_DROPS_PER_RUN
	while dropped < limit:
		candidates = _retention_candidates(cutoff, cursor, limit)
		for company, last_activity in candidates:
			dropped += _drop_inactive(company, cutoff)
			if dropped == limit:
				return dropped
		if len(candidates) < limit:
			break
		cursor = (last_activity, company)
	return dropped


def _retention_candidates(cutoff, cursor, limit):
	after_cursor = "AND (IFNULL(last_opened, creation), name) > (%s, %s)" if cursor else ""
	return frappe.db.sql(  # nosemgrep: frappe-sql-format-injection -- fixed cursor clause and STATE_TABLE, all values bound
		f"""SELECT name, IFNULL(last_opened, creation) FROM `{STATE_TABLE}`
		WHERE IFNULL(last_opened, creation) < %s AND building_version = 0 {after_cursor}
		ORDER BY IFNULL(last_opened, creation), name LIMIT %s""",
		(cutoff, *(cursor or ()), limit),
	)


def _drop_inactive(company, cutoff) -> bool:
	def still_inactive(last_activity, building_version):
		if building_version or last_activity is None or last_activity >= cutoff:
			return False
		try:
			return not frappe.cache.execute_command("EXISTS", v2_keys.last_opened_key(company))
		except RedisError:
			return True

	try:
		return purge_and_commit(company, recheck=still_inactive)
	except TIMEOUTS:
		frappe.db.rollback()
		raise
	except Exception as exc:
		frappe.db.rollback()
		failure = exc
	jobs.log_scheduled_failure(RETENTION_OPERATION, failure)
	return False


def has_other_states(company: str) -> bool:
	"""True when a company other than `company` has an Index State row (a site-wide purge has work)."""
	if not frappe.db.table_exists(DOCTYPE_STATE):
		return False
	return bool(
		frappe.db.sql(  # nosemgrep: frappe-sql-format-injection -- STATE_TABLE is constant, company is bound
			f"SELECT name FROM `{STATE_TABLE}` WHERE name != %s LIMIT 1",
			(company or "",),
		)
	)


def purge_sitewide_job() -> int:
	"""The job of a site-wide Transaction Deletion Record: purge every company that has an Index State.

	The own company of the record is already gone (purged in the record's transaction). Companies go in name
	order, each in its own transaction; the commit runs the row job and the Redis purge of that company. A
	database error rolls back that company and propagates. At the end it blanks the `sample` column of EVERY Build
	Summary row, also of a company that has no Index State. Return the number of companies purged.
	"""
	frappe.db.rollback()
	companies = []
	if frappe.db.table_exists(DOCTYPE_STATE):
		companies = [
			row[0]
			for row in frappe.db.sql(  # nosemgrep: frappe-sql-format-injection -- STATE_TABLE is constant
				f"SELECT name FROM `{STATE_TABLE}` ORDER BY name",
			)
		]
	purged = 0
	for company in companies:
		try:
			if purge_in_transaction(company, blank_sample=True) is not None:
				purged += 1
			frappe.db.commit()  # nosemgrep: frappe-manual-commit -- job, one company per transaction; never a request
		except BaseException:
			frappe.db.rollback()
			raise
	try:
		blank_all_summary_samples()
	except BaseException:
		frappe.db.rollback()
		raise
	metrics.flush_alerts()
	return purged


def purge_rows_job(company: str, versions) -> int:
	"""Clear the Redis keys of `company`, then delete its index rows (the `INDEX_TABLES`) in the given builds.

	Primary-key chunks of `DELETE_CHUNK`, one commit per chunk. The company and the version stay in the WHERE of
	every statement (equality, never a pattern), so another company, or a newer build of this one, keeps its rows.
	Past `PURGE_SLICE_S` the job queues itself again for the same versions (what is gone is gone) and stops.
	In maintenance mode the job returns at once, or stops after the chunk in hand, and queues nothing (the daily
	orphan sweep finishes it). Write one `purge` metrics line either way, tagged `reason=maintenance` when that
	is why it stopped, so a maintenance stop never looks like a finished purge.
	"""
	if switches.maintenance_on():
		metrics.metrics_line(
			"purge",
			company,
			rows=0,
			versions=len({int(version) for version in versions}),
			redis_deleted=0,
			requeued=False,
			reason="maintenance",
		)
		metrics.flush_alerts()
		return 0
	started = time.monotonic()
	frappe.db.rollback()
	ordered = sorted({int(version) for version in versions})
	redis_deleted = purge_redis(company)
	deleted, again, stopped = _delete_rows(company, ordered, started)
	if again:
		jobs.enqueue_purge_rows(
			company, ordered
		)  # a refusal queues an `enqueue_failed` alert; the janitor sweeps
	metrics.metrics_line(
		"purge",
		company,
		rows=deleted,
		versions=len(ordered),
		redis_deleted=redis_deleted,
		requeued=again,
		**({"reason": "maintenance"} if stopped else {}),
	)
	metrics.flush_alerts()
	return deleted


def _delete_rows(company: str, versions: list[int], started: float) -> tuple[int, bool, bool]:
	"""Delete the rows of the versions in chunks.

	Return (rows deleted, True when the job must queue itself again, True when maintenance stopped it). A spent
	budget asks for a new job. Maintenance mode ends the loop after the chunk in hand and asks for none. One
	`MaintenanceCheck` for the whole run throttles the config read to once a second, not once a chunk."""
	check = switches.MaintenanceCheck()
	deleted = 0
	tables = present(INDEX_TABLES)
	for version in versions:
		for table in tables:
			while count := delete_build_chunk(table, company, version):
				frappe.db.commit()  # nosemgrep: frappe-manual-commit -- job, one chunk per transaction; never a request
				deleted += count
				if check.due_and_on():
					return deleted, False, True
				if time.monotonic() - started > PURGE_SLICE_S:
					return deleted, True, False
			frappe.db.rollback()  # ends the empty read that found nothing
	return deleted, False, False


def purge_redis(company: str) -> int:
	"""Delete the Redis keys of `company`: SCAN on its prefix, never KEYS (G-3a). Return the keys deleted.

	Redis that is down or fails is logged by class (never a name or a message), queues a `purge_failed` alert (the
	job flushes it) and returns what was deleted so far: the cache token already made every old key useless, so a
	purge of the rows must not wait for Redis. A job deadline propagates.
	"""
	deleted = 0
	try:
		pattern = keys.company_prefix(company).translate(_GLOB) + keys.SEPARATOR + "*"
		cursor = 0
		while True:
			cursor, found = frappe.cache.scan(cursor=cursor, match=pattern, count=SCAN_COUNT)
			if found:
				frappe.cache.unlink(*found)
				deleted += len(found)
			if not cursor:
				break
	except TIMEOUTS:
		raise
	except Exception as exc:
		frappe.logger("payment_calendar").warning("pcal2_purge_redis failed class=%s", type(exc).__name__)
		metrics.queue_alert("purge_failed", company, "purge_redis_failed")
	return deleted


def janitor_job(company: str, *, retry: bool = False) -> int:
	"""The janitor job queued after a flip: the stale builds of `company`, then the orphan sweep. Return the rows deleted.

	The sweep also finishes the purge of a company whose `purge_rows_job` was lost (A6), so any later flip repairs it.
	A company with a building build first gets `rebuild.resume_if_dead`: a janitor run also restarts a dead rebuild
	chain (RES-M1). When either cleanup phase requests more time, queue one retry for this company after both phases.
	In maintenance mode the job stops after the chunk in hand and queues no retry; `pcal_daily` queues it again.
	"""
	from jarvis.payment_calendar.open_index import (
		rebuild,  # `rebuild` imports `jobs`; keep the cycle out of import time
	)

	if switches.maintenance_on():
		return 0  # before the retry sleep: a deploy must not wait for it
	if retry:
		# Frappe runs its workers with the RQ scheduler disabled.
		time.sleep(jobs.JANITOR_RETRY_S)
	row = state.get(company)
	if row is not None and row.building_version and switches.jobs_allowed():
		rebuild.resume_if_dead(company, row)
	more = False

	def requeue(_company: str) -> None:
		nonlocal more
		more = True

	deleted = rebuild.janitor_company(company, requeue=requeue)
	if not switches.maintenance_on():
		deleted += rebuild.sweep_orphans(requeue=requeue)
	if more and not switches.maintenance_on():
		jobs.enqueue_janitor_retry(company)
	metrics.flush_alerts()
	return deleted


def _versions(company: str, pointers) -> list[int]:
	"""The build versions of the company: both pointers (but 0) and every version that has an index row.

	The pointers come from the locked row. The row versions come from the leading `(company, build_version)` of
	the indexes (no scan of other companies). That is a plain read, so it can miss a build that was committed
	after the caller's view; `sweep_orphans` deletes the rows of such a build.
	"""
	versions = {int(version) for version in pointers if version}
	for table in present(INDEX_TABLES):
		rows = frappe.db.sql(  # nosemgrep: frappe-sql-format-injection -- table comes from INDEX_TABLES, company is bound
			f"SELECT DISTINCT build_version FROM `{table}` WHERE company = %s", (company,)
		)
		versions.update(int(row[0]) for row in rows if row[0])
	return sorted(versions)


def _after_commit(company: str, versions: list[int], names: tuple[str, ...]) -> None:
	"""Queue the row and Redis purge, then delete any files the removed state named."""
	jobs.enqueue_purge_rows(
		company, versions
	)  # an enqueue error is logged by class and alerted inside `jobs`
	if names:
		_delete_duck_files(names)
	metrics.flush_alerts()


def _delete_duck_files(names: tuple[str, ...]) -> None:
	"""Remove committed purge files even when DuckDB totals are disabled."""
	from jarvis.payment_calendar.duck import files
	from jarvis.payment_calendar.duck.lock import duck_lock

	for name in names:
		try:
			with duck_lock(name):
				files.delete_family(name)
		except WriterBusy:
			continue  # The janitor can retry now that Index State no longer names the file.
		except TIMEOUTS:
			raise
		except (LockLost, OSError, files.UnsafePath) as exc:
			frappe.logger("payment_calendar").warning("pcal2_purge_duck failed class=%s", type(exc).__name__)


def delete_build_chunk(table: str, company: str, version: int) -> int:
	"""Delete up to `DELETE_CHUNK` rows by primary key; the company and the build stay in the WHERE.

	The one chunk delete of the index: the purge job, the janitor and the orphan sweep all call it. The caller
	commits. Return the rows found (0: nothing left)."""
	names = [
		row[0]
		for row in frappe.db.sql(  # nosemgrep: frappe-sql-format-injection -- callers supply INDEX_TABLES entries, all values bound
			f"SELECT name FROM `{table}` WHERE company = %s AND build_version = %s LIMIT %s",
			(company, version, DELETE_CHUNK),
		)
	]
	if names:
		frappe.db.sql(
			f"DELETE FROM `{table}` WHERE name IN %(names)s AND company = %(company)s "  # nosemgrep: frappe-sql-format-injection -- constant table names
			"AND build_version = %(version)s",
			{"names": names, "company": company, "version": version},
		)
	return len(names)
