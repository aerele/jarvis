"""Verify DuckDB book totals and maintain the files on one site."""

import random
import re
import stat
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from threading import Event, Thread
from time import monotonic, time

import frappe
from frappe.utils import now_datetime
from frappe.utils.background_jobs import is_job_enqueued
from redis.exceptions import RedisError

from jarvis.payment_calendar import read_log, redis_slots
from jarvis.payment_calendar.duck import build, changes, files, gate, jobs, read
from jarvis.payment_calendar.duck.constants import (
	COMPACT_FACTOR,
	HEARTBEAT_EVERY_S,
	JANITOR_MIN_AGE,
	NAME_RE,
	PARITY_CATCHUP_AFTER,
	PARITY_DUE_AFTER,
	PARITY_RANDOM_DUE_MONTHS,
	PARITY_TRIES_MAX,
	REPOST_JOB_PREFIX,
	REPOST_WINDOW,
	SIDECARS,
	TURN_CHANGED_MAX,
	WRITER_RETRY_FOR_S,
)
from jarvis.payment_calendar.duck.lock import duck_lock
from jarvis.payment_calendar.duck.meter import RowMeter
from jarvis.payment_calendar.errors import TIMEOUTS
from jarvis.payment_calendar.open_index import bench_slots, book_month, keys, metrics, state
from jarvis.payment_calendar.open_index import jobs as index_jobs
from jarvis.payment_calendar.open_index.change_sources import RAL
from jarvis.payment_calendar.open_index.constants import INVOICE_DOCTYPE, OVERLAP, SIDES
from jarvis.payment_calendar.open_index.lock import LockLost, WriterBusy, writer_lock
from jarvis.payment_calendar.v2 import book_sources, due_book, month_book, switches
from jarvis.payment_calendar.v2.constants import STATEMENT_MAX_S
from jarvis.payment_calendar.v2.money import nadd, nsub
from jarvis.payment_calendar.v2.month_book import BookSums

_BASES = ("posting", "due")
_SIDES = {doctype: side for side, doctype in INVOICE_DOCTYPE.items()}
_ZERO = BookSums(0, Decimal(0), Decimal(0), Decimal(0))


def check(
	company, target, *, name, nonce, build_id=None, attempt=0, retry_until=None, identity_changed=False
) -> str:
	"""Compare one named file, then apply the result only to that same target."""
	if gate.stopped():
		return "incomplete"
	if target not in ("active", "candidate"):
		raise ValueError("Invalid DuckDB parity target.")
	if retry_until is None:
		retry_until = time() + WRITER_RETRY_FOR_S
	started = monotonic()
	stats = _Stats(RowMeter(None), build_id=build_id if target == "candidate" else None)
	outcome = "incomplete"
	with build._job_transaction():
		try:
			if not gate.site_ok(write=True)[0]:
				return outcome
			row = build._committed(company)
			selected = _Target.from_row(row, target, read_log.company_digest(company)) if row else None
			if selected is None or (selected.file.name, selected.file.nonce) != (name, nonce):
				outcome = "stale_target"
				return outcome
			if target == "candidate" and selected.build_id != build_id:
				outcome = "stale_target"
				return outcome
			if time() >= retry_until:
				outcome = _parity_retry_expired(company)
				return outcome
			with _liveness(company, build_id if target == "candidate" else None) as check_slot:
				if identity_changed or not selected.current_identity(company, row):
					outcome = "identity_changed" if target == "candidate" else "stale_target"
				else:
					if target == "candidate":

						def heartbeat(current):
							check_slot(current)
							return {"duck_build_heartbeat": now_datetime()}

						with suppress(WriterBusy):
							if not build._save(company, selected.matches, heartbeat):
								outcome = "stale_target"
								return outcome
					if _maintenance_stop(company, stats):
						outcome = "stopped"
						return outcome
					outcome = _compare(company, selected, stats)
					# Maintenance ends the check before it writes anything: `attempt`, the saved result
					# and the parity job stay as they are. Recovery re-queues the check later.
					if outcome == "stopped" or _maintenance_stop(company, stats):
						outcome = "stopped"
						return outcome
				outcome = _apply(company, selected, outcome, attempt, check_slot, retry_until)
			return outcome
		except bench_slots.SlotLost:
			outcome = "busy"
			return outcome
		finally:
			metrics.metrics_line(
				"duck_parity",
				company,
				target=target,
				outcome=outcome,
				rows=stats.meter.spent,
				months=stats.months,
				repost_keys=stats.repost_keys,
				ms=int((monotonic() - started) * 1000),
			)


def seed(company, today) -> int:
	iso_year, iso_week, _ = today.isocalendar()
	value = f"{read_log.company_digest(company)}:{iso_year}:{iso_week}"
	return int.from_bytes(sha256(value.encode()).digest()[:8], "big")


def compact_if_needed(company):
	"""Start a new pair when the current pair has grown past its compaction limit."""
	if gate.stopped():
		return
	with build._job_transaction():
		row = build._committed(company)
		if gate.pair_ready(row) and (row.duck_bytes or 0) > COMPACT_FACTOR * (row.duck_published_bytes or 0):
			build.start_build(company, "compact")


def weekly():
	"""Queue due active-pair checks for recently opened calendars."""
	if gate.stopped():
		return
	with build._job_transaction():
		frappe.db.rollback()
		now = now_datetime()
		companies = jobs._active_companies(now, parity_due=now - PARITY_DUE_AFTER)
		if not companies or not gate.site_ok(write=True)[0]:
			return
		for company in companies:
			if gate.stopped():
				return
			try:
				row = build._committed(company)
				if not gate.pair_ready(row) or not _weekly_due(company, row.duck_parity_at, now):
					continue
				target = read.ActiveFile.from_state(company, row)
				if target is not None:
					jobs.enqueue_parity(company, "active", name=target.name, nonce=target.nonce)
					compact_if_needed(company)
			except TIMEOUTS:
				raise
			except Exception as exc:
				failure = exc
			else:
				continue
			try:
				index_jobs.log_scheduled_failure("duck_parity_weekly", failure)
			finally:
				frappe.db.rollback()


def janitor():
	"""Remove old unreferenced file families and old spill directories."""
	if gate.stopped():
		return
	with build._job_transaction():
		try:
			root = files.existing_directory()
		except files.UnsafePath:
			return
		if root is None:
			return
		cutoff = time() - JANITOR_MIN_AGE.total_seconds()
		names = {
			path.name.removesuffix(path.suffix) if path.suffix in SIDECARS else path.name
			for path in root.iterdir()
		}
		for name in names:
			if gate.stopped():
				return
			if re.fullmatch(NAME_RE, name):
				with suppress(FileNotFoundError, files.UnsafePath, WriterBusy, LockLost):
					path = root / name
					if _old_family(path, cutoff):
						with duck_lock(name):
							if _old_family(path, cutoff) and not gate.stopped():
								build._delete_if_unreferenced(name)
		if not gate.stopped():
			files.reap_tmp(JANITOR_MIN_AGE)


@dataclass
class _Stats:
	meter: RowMeter
	months: int = 0
	repost_keys: int = 0
	build_id: str | None = None


@dataclass(frozen=True)
class _Target:
	kind: str
	build_id: str
	slot: str | None
	file: read.ActiveFile

	@classmethod
	def from_row(cls, row, kind, digest):
		if row is None:
			return None
		if kind == "candidate":
			if row.duck_build_status != "verifying":
				return None
			build_id, slot = row.duck_build_id, None
			name, nonce, wm = row.duck_build_file, row.duck_build_nonce, row.duck_build_wm
			format_id, token, fp, p = build._captured_identity(row)
		else:
			if not gate.pair_ready(row) or row.duck_active not in ("a", "b"):
				return None
			build_id, slot = row.duck_pair_id, row.duck_active
			name = getattr(row, f"duck_file_{slot}")
			nonce = getattr(row, f"duck_nonce_{slot}")
			wm = getattr(row, f"duck_wm_{slot}")
			format_id, token, fp, p = row.duck_format, row.duck_token, row.duck_settings_fp, row.duck_p
		if not (build_id and name and nonce and isinstance(wm, datetime)):
			return None
		return cls(
			kind,
			build_id,
			slot,
			read.ActiveFile(name, nonce, wm, gate.Identity(format_id, token, fp, p, digest)),
		)

	def matches(self, row):
		return self == self.from_row(row, self.kind, self.file.identity.company_digest)

	def current_identity(self, company, row):
		return self.file.identity == gate.identity(company, row)


@contextmanager
def _liveness(company, build_id):
	if not build_id:
		yield None
		return
	slot = bench_slots.claim(company, build._BENCH_KIND)
	if slot is None:
		raise bench_slots.SlotLost
	key = keys.key(company, "duck_parity_alive")
	ttl = 2 * HEARTBEAT_EVERY_S
	try:
		claimed = redis_slots.claim(key, build_id, ttl)
	except RedisError:
		claimed = False
	done = Event()
	lost = False

	def renew():
		nonlocal lost
		# Both keys are resolved on the job thread.
		while not done.wait(HEARTBEAT_EVERY_S):
			if not slot.renew() or (claimed and not redis_slots.renew(key, build_id, ttl)):
				lost = True
				return

	def check_slot(row=None):
		if lost or (row is not None and not build.alive(company, row, now_datetime())) or not slot.renew():
			raise bench_slots.SlotLost

	worker = Thread(target=renew, daemon=True)
	try:
		worker.start()
		yield check_slot
	finally:
		done.set()
		# Redis may be unreachable. Keep the join bounded and let the lease expire if needed.
		if worker.ident is not None:
			worker.join(timeout=1)
		if claimed:
			redis_slots.release(key, build_id)


@contextmanager
def _snapshot():
	frappe.db.rollback()
	[(previous,)] = frappe.db.sql("SELECT @@SESSION.max_statement_time")
	frappe.db.sql("SET SESSION max_statement_time = %s", (STATEMENT_MAX_S,))
	try:
		frappe.db.sql("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
		yield
	finally:
		frappe.db.rollback()
		frappe.db.sql("SET SESSION max_statement_time = %s", (previous,))


def _compare(company, target, stats):
	try:
		with _snapshot():
			row = state.get(company)
			if not target.matches(row):
				return "stale_target"
			now = now_datetime()
			posting = {side: _posting_bounds(company, side) for side in SIDES}
			due_months = _due_months(company, now.date(), _month_pool(company, posting))
			stats.months = len(due_months)
			changed = changes.changed_set(
				company, target.file.wm - OVERLAP, TURN_CHANGED_MAX, meter=stats.meter
			)
			if isinstance(changed, changes.Overflow):
				return "incomplete"
			reposts = _repost_keys(company, now)
			stats.repost_keys = len(reposts)
			stats.meter.try_charge(len(reposts))
			exclude = changed | reposts
			if gate.stopped() or any(chr(30) in name or chr(31) in name for _, name in exclude):
				return "incomplete"

			with files.connect(target.file.name, writer=False) as conn:
				meta = files.read_meta(conn)
				if not target.file.matches(meta) or meta.get("build_id") != target.build_id:
					return "incomplete"
				# Include file-only Posting months, for example after an old invoice was deleted.
				block = read.file_sums(
					conn, date.min, date.max, exclude, target.file.identity.p, sides=SIDES, bases=_BASES
				)

			return _compare_live(company, row, posting, due_months, block, changed - reposts, reposts, stats)
	except TIMEOUTS:
		raise
	except Exception as exc:
		frappe.logger("payment_calendar").warning("pcal2 duck parity read class=%s", type(exc).__name__)
		return "incomplete"


def _maintenance_stop(company, stats) -> bool:
	return switches.stop_for_maintenance(company, "duck", stats.build_id)


def _compare_live(company, row, posting, due_months, block, changed, reposts, stats):
	posting_months = set()
	for side in SIDES:
		low, high = posting[side]
		posting_months.update(_months_between(low, high))
		posting_months.update(day.replace(day=1) for day in block[side, "posting"])
	stats.months += len(posting_months)
	for side in SIDES:
		if gate.stopped():
			return "incomplete"
		if _maintenance_stop(company, stats):
			return "stopped"
		updates = sorted(name for key_side, name in changed if key_side == side)
		busy = sorted(name for key_side, name in reposts if key_side == side)
		window = due_book._stored_window(row, side)
		low, high = posting[side]
		if low is not None and (window is None or window is due_book.Window.EMPTY):
			return "incomplete"

		file_posting = block[side, "posting"]
		if low is not None and not _matches_live(
			file_posting, month_book.posting_days, (company, side, low, high), updates, busy, stats.meter
		):
			return "fail"
		if low is None and file_posting:
			return "fail"
		file_due = {month: {} for month in due_months}
		for day, value in block[side, "due"].items():
			month = day.replace(day=1)
			if month in file_due:
				file_due[month][day] = value
		for month in due_months:
			if gate.stopped():
				return "incomplete"
			if _maintenance_stop(company, stats):
				return "stopped"
			end = book_sources.month_range(month.isoformat()[:7])[1]
			if not _matches_live(
				file_due[month],
				due_book.due_days,
				(company, side, month, end, window, row),
				updates,
				busy,
				stats.meter,
			):
				return "fail"
	return "pass"


def _matches_live(file_days, live, args, changed, reposts, meter):
	all_days = live(*args)
	changed_days = live(*args, names=changed) if changed else {}
	repost_days = live(*args, names=reposts) if reposts else {}
	meter.try_charge(len(all_days) + len(changed_days) + len(repost_days))
	for day in file_days.keys() | all_days.keys() | changed_days.keys() | repost_days.keys():
		file = file_days.get(day, _ZERO)
		full = all_days.get(day, _ZERO)
		correction = changed_days.get(day, _ZERO)
		ignored = repost_days.get(day, _ZERO)
		if file.count + correction.count != full.count - ignored.count:
			return False
		if any(
			nadd(value, extra) != nsub(total, excluded)
			for value, extra, total, excluded in zip(
				file[1:], correction[1:], full[1:], ignored[1:], strict=True
			)
		):
			return False
	return True


def _posting_bounds(company, side):
	doctype = INVOICE_DOCTYPE[side]
	[(low, high)] = frappe.db.sql(
		f"SELECT MIN(inv.posting_date), MAX(inv.posting_date) FROM `tab{doctype}` inv "
		"WHERE inv.company = %s AND inv.docstatus = %s "
		f"AND {month_book.ledger_writing_sql('inv', side)}",
		(company, 1),
	)
	if low is None:
		return None, None
	return low.replace(day=1), book_sources.month_range(high.isoformat()[:7])[1]


def _month_pool(company, posting):
	months = {month for low, high in posting.values() for month in _months_between(low, high)}
	rows = frappe.db.sql(  # nosemgrep: frappe-sql-format-injection -- book_month.TABLE, company bound
		f"SELECT month FROM `{book_month.TABLE}` WHERE company = %s", (company,)
	)
	months.update(month for (month,) in rows if month is not None)
	return months


def _months_between(low, high):
	while low is not None and low < high:
		yield low
		low = book_sources.month_range(low.isoformat()[:7])[1]


def _due_months(company, today, pool):
	current = today.replace(day=1)
	choices = sorted(pool - {current})
	picked = random.Random(seed(company, today)).sample(choices, min(PARITY_RANDOM_DUE_MONTHS, len(choices)))
	return tuple(sorted([current, *picked]))


def _repost_keys(company, now):
	has_status = frappe.get_meta(RAL).has_field("status")
	status_filter = "AND ral.status IN %(statuses)s" if has_status else ""
	rows = frappe.db.sql(
		"SELECT ral.name, item.voucher_type, item.voucher_no "
		"FROM `tabRepost Accounting Ledger` ral "
		"JOIN `tabRepost Accounting Ledger Items` item ON item.parent = ral.name "
		"AND item.parenttype = %(parenttype)s "
		"WHERE ral.company = %(company)s AND ral.docstatus = %(submitted)s "
		"AND ral.modified >= %(since)s AND item.voucher_type IN %(types)s "
		f"{status_filter}",
		{
			"parenttype": RAL,
			"company": company,
			"submitted": 1,
			"since": now - REPOST_WINDOW,
			"types": tuple(_SIDES),
			"statuses": ("Queued", "In Progress"),
		},
	)
	if not has_status:
		return frozenset((_SIDES[doctype], voucher) for _, doctype, voucher in rows if voucher)
	live = {name for name in {row[0] for row in rows} if is_job_enqueued(REPOST_JOB_PREFIX + name)}
	return frozenset(
		(_SIDES[doctype], voucher) for name, doctype, voucher in rows if name in live and voucher
	)


def _apply(company, target, outcome, attempt, check_slot, retry_until):
	if outcome == "stale_target":
		return outcome
	if gate.stopped():
		return "incomplete"
	if target.kind == "active" and outcome == "incomplete":
		return outcome
	try:
		outcome, row, changed = build._retry_writer(
			lambda: _save_result(company, target, outcome, attempt, check_slot)
		)
	except LockLost:
		return "stale_target"
	except WriterBusy:
		if gate.stopped():
			return "incomplete"
		if time() >= retry_until:
			return _parity_retry_expired(company)
		if check_slot is not None:
			check_slot()
		jobs.enqueue_parity(
			company,
			target.kind,
			name=target.file.name,
			nonce=target.file.nonce,
			build_id=target.build_id if target.kind == "candidate" else None,
			attempt=attempt,
			delay_s=jobs.WRITER_RETRY_DELAY_S,
			retry_until=retry_until,
			identity_changed=outcome == "identity_changed",
		)
		return "retry"

	if changed is not None:
		build._restart_after_identity_change(company, changed)
	if row is None:
		return outcome
	if outcome == "fail":
		metrics.queue_alert("duck_parity", company, f"target={target.kind} totals differ")
		if target.kind == "active":
			build.start_build(company, "parity")
		else:
			metrics.queue_alert("duck_build_failed", company, "candidate totals differ")
	elif target.kind == "candidate":
		if outcome == "pass":
			jobs.enqueue_publish(company, target.build_id, target.file.nonce)
		elif attempt + 1 < PARITY_TRIES_MAX:
			jobs.enqueue_parity(
				company,
				"candidate",
				name=target.file.name,
				nonce=target.file.nonce,
				build_id=target.build_id,
				attempt=attempt + 1,
				recovery=row.duck_build_recoveries or 0,
				delay_s=jobs.PARITY_RETRY_DELAY_S * (attempt + 1),
			)
		else:
			metrics.queue_alert("duck_build_failed", company, "candidate parity incomplete")
	return outcome


def _parity_retry_expired(company):
	metrics.queue_alert("duck_parity_retry_expired", company, "parity writer retry expired")
	return "retry_expired"


def _save_result(company, target, outcome, attempt, check_slot):
	try:
		with writer_lock(company) as lock:
			frappe.db.rollback()
			row = state.begin_write(lock)
			if not target.matches(row):
				return "stale_target", None, None
			if gate.stopped():
				return "incomplete", None, None
			identity = gate.identity(company, row)
			if check_slot is not None:
				check_slot(row)
			if outcome == "identity_changed" or target.file.identity != identity:
				if target.kind == "active":
					return "stale_target", None, None
				state.save(lock, row, build._failure("identity_changed"))
				frappe.db.commit()  # nosemgrep: frappe-manual-commit -- save the identity failure before releasing the bench slot
				bench_slots.release(company, build._BENCH_KIND)
				return "stale_target", None, identity
			fields = _result_fields(target.kind, outcome, attempt)
			state.save(lock, row, fields)
			frappe.db.commit()  # nosemgrep: frappe-manual-commit -- save the parity result before releasing a failed build's slot
			if fields.get("duck_build_status") == "failed":
				bench_slots.release(company, build._BENCH_KIND)
			return outcome, row, None
	finally:
		frappe.db.rollback()


def _result_fields(kind, outcome, attempt):
	now = now_datetime()
	if kind == "active":
		if outcome == "fail":
			return {"duck_pair_status": "unusable", "duck_reason": "parity"}
		return {"duck_parity_at": now}
	if outcome == "fail" or (outcome == "incomplete" and attempt + 1 >= PARITY_TRIES_MAX):
		reason = "parity" if outcome == "fail" else "parity_incomplete"
		return {
			"duck_build_status": "failed",
			"duck_build_file": None,
			"duck_build_file2": None,
			"duck_build_failed_at": now,
			"duck_reason": reason,
		}
	return {"duck_build_heartbeat": now}


def _weekly_due(company, stamp, now):
	if stamp is not None:
		if stamp <= now - PARITY_CATCHUP_AFTER:
			return True
		if stamp > now - PARITY_DUE_AFTER:
			return False
	digest = sha256((frappe.local.site + company).encode()).hexdigest()
	return now.weekday() == int(digest, 16) % 7


def _old_regular_file(path, cutoff):
	data = path.lstat()
	return stat.S_ISREG(data.st_mode) and data.st_mtime < cutoff


def _old_family(base, cutoff):
	try:
		return _old_regular_file(base, cutoff)
	except FileNotFoundError:
		for suffix in SIDECARS:
			with suppress(FileNotFoundError):
				if _old_regular_file(base.with_name(base.name + suffix), cutoff):
					return True
		return False
