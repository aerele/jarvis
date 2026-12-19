"""Run background Payment Calendar exports and remove expired files."""

import hmac
import json
import os
import re
import stat
from codecs import BOM_UTF8
from contextlib import closing
from dataclasses import replace
from datetime import timedelta
from functools import partial
from hashlib import md5, sha256
from pathlib import Path
from secrets import token_hex
from threading import Event, Thread
from time import time

import frappe
from frappe import _, translate
from frappe.utils import escape_html, get_url, now_datetime
from frappe.utils.background_jobs import is_job_enqueued
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError
from rq.timeouts import JobTimeoutException

from jarvis.payment_calendar import pcal_gate, redis_slots
from jarvis.payment_calendar.access import refresh_actor_access
from jarvis.payment_calendar.open_index import metrics
from jarvis.payment_calendar.open_index.constants import DOCTYPE_OPEN_ITEM, INVOICE_DOCTYPE
from jarvis.payment_calendar.v2 import (
	constants,
	csv_writer,
	jobs,
	keys,
	lists,
	masks,
	month_book,
	open_reads,
	payload,
	restricted,
	secret,
	snapshot,
	switches,
	updating,
)
from jarvis.payment_calendar.v2.args import validate
from jarvis.payment_calendar.v2.errors import (
	ExportNotPermitted,
	HiddenByMask,
	LedgerScoped,
	SideForbidden,
	TemporarilyUnavailable,
)

_SECRET_LABEL = "pcal2-export"
_FILE_PREFIX = "/private/files/"
_REDIS_ERRORS = (RedisConnectionError, RedisTimeoutError)
_EXPIRED_FILE_CURSOR = "jarvis:pcal2:export:expired_file_cursor"
_EXPIRED_FILE_BATCH = 500
_EXPORT_FILE_ID_RE = re.compile(r"pcal2-([0-9a-f]{64})-([0-9a-f]{16})")
_EXPORT_FILE_GLOB = "*-" + "[0-9a-f]" * 32 + ".csv"
_REVOKE_QUEUE_TTL_S = 2 * 60 * 60
_YIELD_MARK = "maintenance"

# Scripts use status (or the status prefix), wait list, then site slots.
_QUEUE = """
local function slots(id)
	local free
	for i = 3, #KEYS do
		local token = redis.call('GET', KEYS[i])
		if token == id then return KEYS[i], free end
		if not token and not free then free = KEYS[i] end
	end
	return nil, free
end
local function release(id, last_slot)
	for i = 3, last_slot or #KEYS do
		if redis.call('GET', KEYS[i]) == id then redis.call('DEL', KEYS[i]) end
	end
end
local function listed(id)
	for _, token in ipairs(redis.call('LRANGE', KEYS[2], 0, -1)) do
		if token == id then return true end
	end
	return false
end
local function requeue(id)
	redis.call('LREM', KEYS[2], 0, id)
	redis.call('LPUSH', KEYS[2], id)
end
local function hold(id, ttl)
	local own, free = slots(id)
	if own then return redis.call('EXPIRE', own, ttl) == 1 end
	return free and redis.call('SET', free, id, 'NX', 'EX', ttl)
end
"""

_ADMIT = (
	_QUEUE
	+ """
local state, user = unpack(redis.call('HMGET', KEYS[1], 'state', 'user'))
if (state ~= 'queued' and state ~= 'running') or user ~= ARGV[3] then return {} end
local own, free = slots(ARGV[1])
if own then return {'running', tonumber(redis.call('HGET', KEYS[1], 'attempt'))} end
if state ~= 'queued' then return {} end
if listed(ARGV[1]) then return {'waiting', 0} end
if free and redis.call('LLEN', KEYS[2]) == 0 then
	redis.call('SET', free, ARGV[1], 'NX', 'EX', ARGV[2])
	return {'running', redis.call('HINCRBY', KEYS[1], 'attempt', 1)}
end
redis.call('RPUSH', KEYS[2], ARGV[1])
return {'waiting', 0}
"""
)

_UNHAND = (
	_QUEUE
	+ """
local state, attempt = unpack(redis.call('HMGET', KEYS[1], 'state', 'attempt'))
-- Enqueue can raise after the job starts or after a poll hands out a newer attempt.
if state ~= 'queued' or (ARGV[2] ~= '' and attempt ~= ARGV[2]) then return end
release(ARGV[1])
requeue(ARGV[1])
-- Parked for maintenance: marked as a yielded export, so the wait expiry leaves it alone.
if ARGV[3] == '1' then redis.call('HSET', KEYS[1], 'yield', 'maintenance') end
"""
)

_DISPATCH = (
	_QUEUE
	+ """
while true do
	local id = redis.call('LINDEX', KEYS[2], 0)
	if not id then return end
	local status = KEYS[1] .. id
	if redis.call('HGET', status, 'state') ~= 'queued' then
		redis.call('LPOP', KEYS[2])
	else
		local own, free = slots(id)
		if not own and not free then return end
		redis.call('LPOP', KEYS[2])
		hold(id, ARGV[1])
		return {id, redis.call('HINCRBY', status, 'attempt', 1)}
	end
end
"""
)

_READMIT = (
	_QUEUE
	+ """
local state, attempt, queued_at = unpack(redis.call('HMGET', KEYS[1], 'state', 'attempt', 'queued_at'))
if state ~= 'queued' or attempt ~= ARGV[3] then return end
local id = ARGV[1]
local own, free = slots(id)
if not own then
	if listed(id) then return end
	local waiters = redis.call('LRANGE', KEYS[2], 0, -1)
	if not free or #waiters > 0 then
		for _, waiter in ipairs(waiters) do
			local earlier = redis.call('HGET', ARGV[4] .. waiter, 'queued_at')
			if earlier and earlier <= queued_at then
				redis.call('RPUSH', KEYS[2], id)
				return
			end
		end
		redis.call('LPUSH', KEYS[2], id)
		return
	end
end
redis.call('LREM', KEYS[2], 0, id)
hold(id, ARGV[2])
return redis.call('HINCRBY', KEYS[1], 'attempt', 1)
"""
)

_RENEW_HANDOFF = (
	_QUEUE
	+ """
local state, attempt = unpack(redis.call('HMGET', KEYS[1], 'state', 'attempt'))
if state == 'queued' and attempt == ARGV[3] and hold(ARGV[1], ARGV[2]) then return 1 end
return 0
"""
)

_HOLD_OR_REQUEUE = (
	_QUEUE
	+ """
local function hold_or_requeue(id, ttl)
	if hold(id, ttl) then
		redis.call('LREM', KEYS[2], 0, id)
		return true
	end
	requeue(id)
	redis.call('HSET', KEYS[1], 'state', 'queued')
	redis.call('HDEL', KEYS[1], 'run', 'heartbeat', 'progress')
	return false
end
"""
)

_CLAIM = (
	_HOLD_OR_REQUEUE
	+ """
local state, user, attempt, heartbeat, queued_at, yielded =
	unpack(redis.call('HMGET', KEYS[1], 'state', 'user', 'attempt', 'heartbeat', 'queued_at', 'yield'))
if not state or state == 'complete' or state == 'failed' then return 'finished' end
if user ~= ARGV[3] or attempt ~= ARGV[4] then return 'duplicate' end
local heartbeat_at = tonumber(heartbeat)
if state == 'running' and (not heartbeat_at or heartbeat_at >= tonumber(ARGV[7])) then
	return 'duplicate'
end
-- A record that yielded to maintenance keeps its place however long the window was.
if state == 'queued' and queued_at and queued_at < ARGV[8] and yielded ~= 'maintenance' then
	return 'expired'
end
if not hold_or_requeue(ARGV[1], ARGV[2]) then return 'waiting' end
-- Only a start clears the mark. The wait clock restarts here, as an ISO string like queued_at.
redis.call('HSET', KEYS[1], 'state', 'running', 'run', ARGV[5], 'heartbeat', ARGV[6], 'progress', 0,
	'queued_at', ARGV[9])
redis.call('HDEL', KEYS[1], 'yield')
return 'started'
"""
)

_HOLD = (
	_HOLD_OR_REQUEUE
	+ """
if redis.call('HGET', KEYS[1], 'state') ~= 'queued' then return 'waiting' end
if hold_or_requeue(ARGV[1], ARGV[2]) then return 'held' end
return 'waiting'
"""
)

_HEARTBEAT = (
	_HOLD_OR_REQUEUE
	+ """
local state, run = unpack(redis.call('HMGET', KEYS[1], 'state', 'run'))
if state ~= 'running' or run ~= ARGV[3] then return 0 end
if not hold_or_requeue(ARGV[1], ARGV[2]) then return 0 end
redis.call('HSET', KEYS[1], 'heartbeat', ARGV[4])
if ARGV[5] ~= '' then redis.call('HSET', KEYS[1], 'progress', ARGV[5]) end
return 1
"""
)

_FAIL_STALE = """
local state, attempt, heartbeat, queued_at, yielded = unpack(
	redis.call('HMGET', KEYS[1], 'state', 'attempt', 'heartbeat', 'queued_at', 'yield')
)
if attempt ~= ARGV[2] then return 0 end
local heartbeat_at = tonumber(heartbeat)
if (state == 'queued' and queued_at and queued_at < ARGV[3] and yielded ~= 'maintenance')
	or (state == 'running' and heartbeat_at and heartbeat_at < tonumber(ARGV[4])) then
	redis.call('HSET', KEYS[1], 'state', 'failed', 'code', 'internal_error')
	redis.call('LREM', KEYS[2], 0, ARGV[1])
	return 1
end
return 0
"""

# User key last in KEYS, as _CANCEL_ADMISSION. Never re-holds a slot: the slot only goes back.
_YIELD = (
	_QUEUE
	+ """
local id = ARGV[1]
local user_key = KEYS[#KEYS]
local state, run = unpack(redis.call('HMGET', KEYS[1], 'state', 'run'))
if state ~= 'running' or run ~= ARGV[2] then return 0 end
release(id, #KEYS - 1)
requeue(id)
redis.call('HSET', KEYS[1], 'state', 'queued', 'yield', 'maintenance')
redis.call('HDEL', KEYS[1], 'run', 'heartbeat', 'progress')
redis.call('EXPIRE', KEYS[1], ARGV[3])
if redis.call('GET', user_key) == id then redis.call('EXPIRE', user_key, ARGV[4]) end
return 1
"""
)

_FINISH = """
local state, run = unpack(redis.call('HMGET', KEYS[1], 'state', 'run'))
if not state then return -1 end
if state ~= 'running' or run ~= ARGV[1] then return 0 end
redis.call('HSET', KEYS[1], unpack(ARGV, 2))
return 1
"""

_RELEASE = (
	_QUEUE
	+ """
release(ARGV[1])
redis.call('LREM', KEYS[2], 0, ARGV[1])
if ARGV[2] == '1' and redis.call('GET', KEYS[1]) == ARGV[1] then redis.call('DEL', KEYS[1]) end
"""
)

_CANCEL_ADMISSION = (
	_QUEUE
	+ """
local id = ARGV[1]
local user_key = KEYS[#KEYS]
local state, user = unpack(redis.call('HMGET', KEYS[1], 'state', 'user'))
if state and (state ~= 'queued' or user ~= ARGV[2]) then return end
release(id, #KEYS - 1)
redis.call('LREM', KEYS[2], 0, id)
redis.call('DEL', KEYS[1])
if redis.call('GET', user_key) == id then redis.call('DEL', user_key) end
"""
)


def admit(user, export_id):
	"""Return the admission state and the attempt that holds a slot, if any."""
	result = _eval(
		_ADMIT,
		_queue_keys(keys.export_status_key(export_id)),
		export_id,
		constants.EXPORT_SLOT_QUEUE_TTL_S,
		user,
	)
	if not result:
		raise TemporarilyUnavailable
	state, attempt = result
	return state.decode(), attempt or None


def cancel_admission(user, export_id):
	"""Clear a request whose admission failed before the caller received its ID."""
	queue = (*_queue_keys(keys.export_status_key(export_id)), keys.export_user_key(user))
	try:
		_eval(_CANCEL_ADMISSION, queue, export_id, user)
	except _REDIS_ERRORS:
		# The command can be retried after a lost response. It checks which export owns each key.
		_best_effort(_eval, _CANCEL_ADMISSION, queue, export_id, user)
	except Exception as exc:
		_warn("cancel_admission", exc)


def unhand(export_id, *, attempt=None, for_maintenance=False):
	"""Return a slot after an unsuccessful enqueue, while the attempt is queued.

	`for_maintenance`: the export is parked because maintenance mode is on. It gets the same `yield` mark as a
	yielded export, so it does not expire after `EXPORT_WAIT_MAX_S`: it restarts after the deploy."""
	_eval(
		_UNHAND,
		_queue_keys(keys.export_status_key(export_id)),
		export_id,
		attempt or "",
		"1" if for_maintenance else "0",
	)


def dispatch_next(*, enqueue_failed=False):
	"""Give a slot to the next queued export. Stop after an unsuccessful enqueue."""
	if enqueue_failed or switches.maintenance_on():
		# In maintenance no export starts. A yielded export keeps its place at the head.
		return
	queue = _queue_keys(_status_prefix())
	while handed := _eval(_DISPATCH, queue, constants.EXPORT_SLOT_QUEUE_TTL_S):
		raw_id, attempt = handed
		export_id = raw_id.decode()
		record = _record(export_id)
		if not record:
			_release(export_id)
			continue
		if record["state"] != "queued" or int(record["attempt"]) != attempt:
			continue
		if _wait_expired(record):
			_expire(export_id, record)
			continue
		_enqueue(export_id, record, attempt)
		return


def kick(export_id):
	"""Recover a queued orphan or fail a job whose heartbeat has stopped."""
	if switches.maintenance_on():
		# No state change at all in maintenance. The janitor or a poll restarts the export after it.
		return
	enqueue_failed = False
	try:
		record = _record(export_id)
		if not record:
			return
		if _wait_expired(record) or _run_stale(record):
			_expire(export_id, record)
		elif record["state"] == "queued" and not is_job_enqueued(f"{export_id}:{record['attempt']}"):
			attempt = _eval(
				_READMIT,
				_queue_keys(keys.export_status_key(export_id)),
				export_id,
				constants.EXPORT_SLOT_QUEUE_TTL_S,
				record["attempt"],
				_status_prefix(),
			)
			if attempt:
				enqueue_failed = not _enqueue(export_id, record, attempt)
	except _REDIS_ERRORS:
		raise TemporarilyUnavailable from None
	finally:
		_best_effort(dispatch_next, enqueue_failed=enqueue_failed)


def hold_or_requeue(export_id):
	"""Keep or reclaim a worker slot, or return the queued export to the head."""
	return _eval(
		_HOLD,
		_queue_keys(keys.export_status_key(export_id)),
		export_id,
		constants.EXPORT_SLOT_TTL_S,
	).decode()


def run_export(user, export_id, args, attempt):
	"""Stream one export as its owner and record refusals and failures."""
	previous_user = None
	previous_lang = None
	job = None
	lang_resolved = None
	run = None
	try:
		previous_user = frappe.session.user
		run = _ExportRun(export_id, user)
		result = run.claim(attempt)
		if result == "finished":
			_best_effort(_release, export_id, user)
			_best_effort(dispatch_next)
		if result == "expired":
			kick(export_id)
		if result != "started":
			return
		run.active = True
		with run.heartbeat:
			if switches.maintenance_on():
				raise MaintenanceYield
			record = _record(export_id)
			if not record:
				raise _StopRun
			args = validate("export_list", **json.loads(record["args"]))
			run.company = args.company
			from jarvis.payment_calendar.v2 import export

			frappe.set_user(user)  # nosemgrep: frappe-setuser -- claim checks owner, finally restores user
			previous_lang = frappe.local.lang
			job = getattr(frappe.local, "job", None)
			if job is not None:
				# v16 otherwise resolves the RQ enqueuer's language on the first translation.
				lang_resolved = job.get("lang_resolved")
				job.lang_resolved = True
			frappe.set_user_lang(user)
			_refresh_export_actor()
			count = run.write(args, int(record["rows"]))
			run.heartbeat.check()
			_begin_publication()
			_refresh_export_actor()
			side = args.side.capitalize()
			run.recheck(side)
			export._check_invoice_export(INVOICE_DOCTYPE[side])
			run.publish()
			run.heartbeat.check()
			pcal_gate.require_ledger(run.company, user, lock=True)
			frappe.db.commit()  # nosemgrep: frappe-manual-commit -- commit the File under the ledger lock before marking the export complete
		run.complete(count, record["expires_at"])
	except _StopRun:
		if run is not None:
			_best_effort(frappe.db.rollback)
			_best_effort(_discard_disk, run.part, run.final)
	except MaintenanceYield:
		# Not a failure: no `run.fail`, no notice. The snapshot connection is closed already.
		_best_effort(frappe.db.rollback)
		_best_effort(_discard_disk, run.part, None)
		_best_effort(metrics.metrics_line, "export", run.company, outcome="yielded", reason="maintenance")
		# 0 means another run or a stale-fail owns the record: end quietly, as for `_StopRun`.
		_best_effort(run.yield_for_maintenance)
	except Exception as exc:
		code, cause = _export_failure(exc)
		if cause is None:
			_warn("run", exc)
		_best_effort(frappe.db.rollback)
		if run is not None:
			_best_effort(_discard_disk, run.part, run.final)
			if run.active:
				if cause is not None:
					_best_effort(
						metrics.metrics_line,
						"export_refused",
						run.company,
						reason=type(exc).__name__,
						cause=cause,
						**run.ledger_fields,
					)
				_best_effort(run.fail, code, cause)
	finally:
		if run is not None and run.terminal:
			_best_effort(_release, export_id, user)
			_best_effort(dispatch_next)
		if previous_user is not None and previous_user != user:
			_best_effort(frappe.set_user, previous_user)
		if previous_lang is not None:
			frappe.local.lang = previous_lang
		if job is not None:
			if lang_resolved is None:
				job.pop("lang_resolved", None)
			else:
				job.lang_resolved = lang_resolved
		_best_effort(metrics.flush_alerts)


def _refresh_export_actor():
	try:
		refresh_actor_access()
	except frappe.PermissionError as exc:
		raise ExportNotPermitted("permission") from exc


def stage_dir() -> Path:
	"""Return the process-owned directory where exports are written."""
	path = Path(frappe.get_site_path("private", constants.EXPORT_STAGE_DIR))
	path.mkdir(mode=0o700, exist_ok=True)
	info = path.lstat()
	if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
		raise OSError("Invalid export staging directory")
	return path


def file_mark(rand_hex) -> str:
	return _mark(secret.derive(_SECRET_LABEL), rand_hex)


def is_jarvis_file(file_name) -> bool:
	if not file_name or not re.fullmatch(constants.EXPORT_FILE_RE, file_name):
		return False
	rand, mark = file_name[-36:-20], file_name[-20:-4]
	return any(hmac.compare_digest(mark, _mark(key, rand)) for key in secret.candidates(_SECRET_LABEL))


def export_file_filters():
	return {
		"folder": _folder(),
		"is_private": 1,
		"is_folder": 0,
		"attached_to_doctype": ("is", "not set"),
		"attached_to_name": ("is", "not set"),
	}


def retained_export_file(url, *, owner=None):
	from jarvis.payment_calendar.v2 import export

	name = _export_url_name(url)
	if not name:
		return None
	filters = export_file_filters() | {"file_url": url, "file_name": name}
	if owner is not None:
		filters["owner"] = owner
	file = frappe.db.get_value(
		"File", filters, ["name", "file_name", "creation"], order_by="creation asc", as_dict=True
	)
	if not file or file.creation <= now_datetime() - export.retention():
		return None
	path = _checked_path(name, url)
	return file if path and path.is_file() else None


def janitor():
	"""Wake orphaned jobs and remove expired exports from this site."""
	_best_effort(_kick_waiting)
	shared_hashes = 0
	try:
		candidates = _expired_files()
		# Start a new read view before locking the File rows one at a time.
		frappe.db.rollback()
		for file in candidates:
			try:
				shared_hashes += _delete_export(file)
			except Exception as exc:
				_best_effort(frappe.db.rollback)
				_warn("janitor", exc)
		_sweep_stage()
		frappe.db.rollback()
		_sweep_orphaned_exports()
	finally:
		_best_effort(metrics.flush_alerts)
		metrics.metrics_line("export_janitor", "", shared_hash=shared_hashes)


def enqueue_revocation(user):
	"""Queue one waiting revocation per user, even when an import commits each row."""
	key = _revocation_key(user)
	token = token_hex(16)
	if not frappe.cache.set(  # nosemgrep: frappe-cache-breaks-multitenancy -- make_key adds the site prefix, NX and TTL deduplicate the job
		key,
		token,
		nx=True,
		ex=_REVOKE_QUEUE_TTL_S,
	):
		return
	try:
		jobs.enqueue_export_revocation(user, token)
	except Exception:
		_best_effort(_clear_revocation, user, token)
		raise


def _revocation_key(user):
	return frappe.cache.make_key(f"jarvis:pcal2:export:revoke:{keys.user_hash(user)}")


def _clear_revocation(user, token):
	frappe.cache.eval(redis_slots.RELEASE, 1, _revocation_key(user), token)


def revoke_scoped(user, *, queue_token=None):
	"""Delete retained calendar exports after a User Permission change."""
	try:
		if queue_token is not None:
			_best_effort(_clear_revocation, user, queue_token)
			# Start a fresh read view after releasing the queue marker.
			frappe.db.rollback()
		files = frappe.get_all(
			"File",
			filters=export_file_filters() | {"owner": user},
			fields=["name", "file_name", "owner"],
			order_by="name",
		)
		frappe.db.rollback()
		for file in files:
			try:
				if is_jarvis_file(file.file_name):
					_delete_export(file, revoke=True)
			except Exception as exc:
				_best_effort(frappe.db.rollback)
				_report_revocation_failure(exc)
	except Exception as exc:
		_best_effort(frappe.db.rollback)
		_report_revocation_failure(exc)
		raise
	finally:
		_best_effort(metrics.flush_alerts)


def _report_revocation_failure(exc):
	_warn("revoke", exc)
	_best_effort(metrics.queue_alert, "export_revoke_failed", "", f"revoke class={type(exc).__name__}")


def _begin_publication():
	isolation, restore = _read_session_isolation()
	# Rollback starts the next transaction. Its gap locks need repeatable read.
	frappe.db.sql("SET SESSION TRANSACTION ISOLATION LEVEL REPEATABLE READ")
	try:
		frappe.db.rollback()
	finally:
		_best_effort(frappe.db.sql, restore, (isolation,))


def _read_session_isolation():
	try:
		isolation = frappe.db.sql("SELECT @@SESSION.transaction_isolation")[0][0]
	except frappe.db.OperationalError as exc:
		if exc.args[0] != 1193:  # ER_UNKNOWN_SYSTEM_VARIABLE on MariaDB before 11.1
			raise
		return frappe.db.sql("SELECT @@SESSION.tx_isolation")[0][0], "SET SESSION tx_isolation = %s"
	return isolation, "SET SESSION transaction_isolation = %s"


def _eval(script, queue, *values):
	return frappe.cache.eval(script, len(queue), *queue, *values)


def _queue_keys(status):
	return status, keys.export_wait_key(), *keys.export_site_slot_keys()


def _status_prefix():
	return keys.export_status_key("pcx-0000000000000000").removesuffix("pcx-0000000000000000")


def _record(export_id):
	raw = frappe.cache.execute_command("HGETALL", keys.export_status_key(export_id))
	return {name.decode(): value.decode() for name, value in raw.items()}


def _release(export_id, user=None):
	user_key = keys.export_user_key(user) if user else keys.export_status_key(export_id)
	# With no record, the user key can only expire or be cleared by a new request.
	_eval(_RELEASE, _queue_keys(user_key), export_id, int(user is not None))


def _renew_handoff(export_id, attempt):
	return _eval(
		_RENEW_HANDOFF,
		_queue_keys(keys.export_status_key(export_id)),
		export_id,
		constants.EXPORT_SLOT_QUEUE_TTL_S,
		attempt,
	)


def _enqueue(export_id, record, attempt):
	# In maintenance a handoff goes back through `unhand` (release, head of the list): a second guard.
	maintenance = switches.maintenance_on()
	if not maintenance and _renew_handoff(export_id, attempt):
		try:
			if jobs.enqueue_export(record["user"], export_id, json.loads(record["args"]), attempt):
				return True
		except Exception as exc:
			_warn("enqueue", exc)
	unhand(export_id, attempt=attempt, for_maintenance=maintenance)
	return False


def _wait_cutoff():
	return (now_datetime() - timedelta(seconds=constants.EXPORT_WAIT_MAX_S)).isoformat()


def _stale_cutoff():
	return int(time()) - constants.EXPORT_STALE_S


def _wait_expired(record):
	return (
		record["state"] == "queued"
		and record.get("yield") != _YIELD_MARK
		and record["queued_at"] < _wait_cutoff()
	)


def _run_stale(record):
	# A running record needs a heartbeat timestamp before we can expire it.
	heartbeat = record.get("heartbeat")
	return record["state"] == "running" and bool(heartbeat) and int(heartbeat) < _stale_cutoff()


def _expire(export_id, record):
	if _eval(
		_FAIL_STALE,
		(keys.export_status_key(export_id), keys.export_wait_key()),
		export_id,
		record["attempt"],
		_wait_cutoff(),
		_stale_cutoff(),
	):
		_best_effort(_release, export_id, record["user"])
		_failure_notice(record["user"], _company(record), "internal_error")


def _company(record):
	try:
		company = json.loads(record["args"]).get("company")
		return company if isinstance(company, str) else ""
	except (KeyError, ValueError, AttributeError):
		return ""


def _export_failure(exc) -> tuple[str, str | None]:
	if isinstance(exc, LedgerScoped):
		return "ledger_scope", "ledger_scope"
	if isinstance(exc, ExportNotPermitted):
		return "export_not_permitted", exc.cause
	if isinstance(exc, HiddenByMask):
		return "export_not_permitted", "mask"
	if isinstance(exc, SideForbidden):
		return "export_not_permitted", "side"
	if isinstance(
		exc, (TemporarilyUnavailable, frappe.QueryDeadlockError, frappe.QueryTimeoutError, *_REDIS_ERRORS)
	):
		return "temporarily_unavailable", None
	return "internal_error", None


def _failure_notice(user, company, code, cause=None):
	# A poll or janitor can fail an export without running under its owner.
	lang = _best_effort(translate.get_user_lang, user) or "en"
	if code == "ledger_scope":
		subject = _(
			"Your User Permissions limit access to the ledger entries for this export. Ask your administrator.",
			lang=lang,
		)
	elif cause == "mask":
		subject = _(
			"Field permissions prevent this export. Ask your administrator to check which fields you can view.",
			lang=lang,
		)
	elif cause == "row_gate":
		subject = _(
			"You cannot access all records in this export. Ask your administrator to check which records you can view.",
			lang=lang,
		)
	elif code == "export_not_permitted":
		subject = _(
			"You do not have permission to export this Payment Calendar list. Ask your administrator.",
			lang=lang,
		)
	else:
		subject = _("Payment Calendar export failed. Please try again.", lang=lang)
	_best_effort(_notice, user, subject)
	if code not in ("ledger_scope", "export_not_permitted"):
		_best_effort(metrics.queue_alert, "export_failed", company, code)
		_best_effort(metrics.flush_alerts)


def _notice(user, subject, url=None):
	try:
		frappe.get_doc(
			doctype="Notification Log", for_user=user, type="Alert", subject=escape_html(subject), link=url
		).insert(ignore_permissions=True)
		frappe.db.commit()
	except Exception:
		frappe.db.rollback()
		raise


def _send_email(user, url, filename):
	from jarvis.payment_calendar.v2 import export

	if export.outgoing_email():
		frappe.sendmail(
			recipients=[user],
			subject=_("Your exported report: {0}").format(filename),
			message=_(
				"The report you requested has been generated.<br><br>"
				"Click here to download:<br>"
				"<a href='{0}'>{0}</a><br><br>"
				"This link will expire in {1} hours."
			).format(escape_html(get_url(url)), int(export.retention().total_seconds() // 3600)),
			now=True,
		)


def _warn(op, exc):
	try:
		frappe.logger("payment_calendar").warning("pcal2_export op=%s class=%s", op, type(exc).__name__)
	except Exception:
		pass


def _best_effort(fn, *args, **kwargs):
	try:
		return fn(*args, **kwargs)
	except JobTimeoutException:
		raise
	except Exception as exc:
		_warn(fn.__name__ if hasattr(fn, "__name__") else "cleanup", exc)
		return None


class _StopRun(Exception):
	"""The job no longer holds the current run or a site slot."""


class MaintenanceYield(Exception):
	"""Maintenance is on: the run gives its slot back and the export restarts after it.

	Not a TemporarilyUnavailable: that is a failure, this is not.
	"""


class _Heartbeat:
	def __init__(self, export_id, run):
		self.export_id = export_id
		self.run = run
		self.queue = _queue_keys(keys.export_status_key(export_id))
		self.eval = frappe.cache.eval
		self.done = Event()
		self.failure = None

	def __enter__(self):
		Thread(target=self._pulse, daemon=True).start()
		return self

	def __exit__(self, *_exc):
		self.done.set()

	def check(self, written=None, estimated=None):
		if self.failure:
			raise self.failure
		progress = min(99, 100 * written // max(estimated, 1)) if written is not None else ""
		self._renew(progress)

	def _renew(self, progress=""):
		# Runs on the timer too. Use prebuilt keys and Redis only.
		if not self.eval(
			_HEARTBEAT,
			len(self.queue),
			*self.queue,
			self.export_id,
			constants.EXPORT_SLOT_TTL_S,
			self.run,
			int(time()),
			progress,
		):
			raise _StopRun

	def _pulse(self):
		while not self.done.wait(constants.EXPORT_HEARTBEAT_S):
			try:
				self._renew()
			except Exception as exc:
				self.failure = exc
				return


class _ExportRun:
	def __init__(self, export_id, user):
		self.export_id = export_id
		self.user = user
		self.token = token_hex(16)
		self.heartbeat = _Heartbeat(export_id, self.token)
		self.company = ""
		self.part = None
		self.final = None
		self.active = False
		self.terminal = False
		self.ledger_fields = {}
		self.maintenance = switches.MaintenanceCheck()

	def claim(self, attempt):
		return _eval(
			_CLAIM,
			self.heartbeat.queue,
			self.export_id,
			constants.EXPORT_SLOT_TTL_S,
			self.user,
			attempt,
			self.token,
			int(time()),
			_stale_cutoff(),
			_wait_cutoff(),
			now_datetime().isoformat(),
		).decode()

	def loop_check(self, *progress):
		"""Renew the heartbeat, then yield to maintenance. Only loop calls use it, never the ones after the write."""
		self.heartbeat.check(*progress)
		if self.maintenance.due_and_on():
			raise MaintenanceYield

	def yield_for_maintenance(self):
		"""Return the running export to the head of the wait list in one Lua step."""
		from jarvis.payment_calendar.v2 import export

		queue = (*self.heartbeat.queue, keys.export_user_key(self.user))
		return _eval(
			_YIELD,
			queue,
			self.export_id,
			self.token,
			int(export.retention().total_seconds()),
			constants.EXPORT_USER_TTL_S,
		)

	def write(self, args, estimated):
		"""Retry a transient snapshot failure once before starting the file."""
		try:
			return self._write_snapshot(args, estimated)
		except TemporarilyUnavailable:
			if self.part is not None:
				raise
			self.heartbeat.check()
			frappe.db.rollback()
		return self._write_snapshot(args, estimated)

	def recheck(self, side):
		try:
			gate = pcal_gate.entry(self.company)
		except (frappe.DoesNotExistError, frappe.PermissionError):
			raise ExportNotPermitted("permission") from None
		if side not in gate.allowed_sides:
			raise SideForbidden
		return gate

	def _write_snapshot(self, args, estimated):
		from jarvis.payment_calendar.v2 import export

		side = args.side.capitalize()
		gate = self.recheck(side)
		self.ledger_fields = pcal_gate.ledger_metrics(gate)
		version = snapshot.build_version(snapshot.stamp(self.company))
		with closing(frappe.db.get_connection()) as conn:
			with conn.cursor() as cursor:
				cursor.execute("SET SESSION net_write_timeout = %s", (constants.EXPORT_TIMEOUT_S,))
				cursor.execute("SET SESSION TRANSACTION ISOLATION LEVEL REPEATABLE READ")
				cursor.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
			current = snapshot.build_version(snapshot.stamp(self.company, conn=conn))
			allowed = self._snapshot_allowed(gate, version, current, conn)
			if allowed:
				export._check_invoice_export(INVOICE_DOCTYPE[side])
			snap = open_reads.snapshot(self.company, conn=conn)
			if snap.build_version != current or not isinstance(snap.updating, updating.UpdatingSet):
				raise TemporarilyUnavailable
			if not allowed:
				# Row gates use the main connection. Release its older read snapshot first.
				frappe.db.rollback()
				pcal_gate.clear_indexed_master_masks()
			rows = _ExportRows(
				gate,
				args,
				snap,
				conn,
				allowed,
				loop_check=self.loop_check,
				ledger_fields=self.ledger_fields,
			)
			written = self._write_csv(rows, estimated)
			metrics.metrics_line("export", self.company, **self.ledger_fields, **rows.mask_metrics)
			return written

	def _snapshot_allowed(self, gate, version, current, conn):
		allowed, reasons = pcal_gate.unrestricted(self.company, current, conn=conn, actor=gate.actor)
		if pcal_gate.EVALUATOR_ERROR in reasons and pcal_gate.get_user_permissions(gate.actor).get("Company"):
			metrics.metrics_line("export_gate_refused", self.company, route_reasons=reasons)
			raise ExportNotPermitted("company_scope_evaluator")
		# If the build changed, entry may have checked an older set of voucher types.
		return allowed and current == version

	def _write_csv(self, rows, estimated):
		rand = token_hex(8)
		slug = csv_writer.file_slug(rows.args, now_datetime())
		name = f"{slug}-{rand}{file_mark(rand)}.csv"
		if not re.fullmatch(constants.EXPORT_FILE_RE, name):
			raise ValueError("Invalid export file name")
		part = stage_dir() / f"{name}.part"
		fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
		self.part = part
		self.digest = md5(usedforsecurity=False)
		count = 0
		with os.fdopen(fd, "wb") as target:
			headers = csv_writer.HEADERS["due" if rows.source.list_kind == "open" else rows.source.list_kind]
			self._write(target, csv_writer.encode([headers]))
			for cells in rows.chunks():
				self._write(target, csv_writer.encode(cells)[len(BOM_UTF8) :])
				count += len(cells)
				self.loop_check(count, estimated)
		return count

	def _write(self, target, chunk):
		target.write(chunk)
		self.digest.update(chunk)

	def publish(self):
		name = self.part.name.removesuffix(".part")
		url = _FILE_PREFIX + name
		path = _checked_path(name, url)
		if path is None or path.exists() or frappe.db.exists("File", {"file_url": url}):
			raise OSError("Export path already exists or is invalid")
		_ensure_folder()
		os.replace(self.part, path)
		self.final = path
		file = frappe.get_doc(
			doctype="File",
			file_name=name,
			file_url=url,
			is_private=1,
			owner=self.user,
			folder=_folder(),
			content_hash=self.digest.hexdigest(),
			file_size=path.stat().st_size,
		)
		file.flags.copy_from_existing_file = True
		try:
			file.insert(ignore_permissions=True, set_name=_export_file_id(name, self.company))
		finally:
			# Old Frappe can switch file_url to another export while inserting.
			# Only our exact paths may be touched by rollback.
			for flag in ("new_file", "original_content", "original_path"):
				file.flags.pop(flag, None)
		if (
			file.file_url != url
			or file.file_name != name
			or frappe.db.get_value("File", file.name, "file_url") != url
		):
			raise OSError("Export File URL changed during insert")

	def complete(self, count, expires_at):
		name = self.final.name
		url = _FILE_PREFIX + name
		result = self._finish(
			state="complete",
			progress=100,
			rows=count,
			file_name=name,
			file_url=url,
			expires_at=expires_at,
		)
		if result:
			_best_effort(_notice, self.user, _("Payment Calendar export is ready"), url)
			_best_effort(_send_email, self.user, url, name)

	def fail(self, code, cause=None):
		fields = {"state": "failed", "code": code}
		if cause is not None:
			fields["cause"] = cause
		result = _best_effort(self._finish, **fields)
		if result == 1:
			_failure_notice(self.user, self.company, code, cause)

	def _finish(self, **fields):
		pairs = [part for item in fields.items() for part in item]
		result = _eval(_FINISH, self.heartbeat.queue[:1], self.token, *pairs)
		self.terminal = bool(result)
		return result


class _ExportRows:
	def __init__(self, gate, args, snap, conn, allowed, *, loop_check, ledger_fields=None):
		from jarvis.payment_calendar.v2 import export

		self.gate = gate
		self.args = args
		self.snap = snap
		self.stream = _list_connection(conn)
		self.allowed = allowed
		self.loop_check = loop_check
		self.mask_metrics = {}
		self.read = lists._ListRead(args, snap)
		self.side = self.read.side
		# Read on the export snapshot before starting an unbuffered cursor.
		self.indexed_masks = pcal_gate.indexed_master_masks(
			gate.company, self.side, snap.build_version, conn=conn
		)
		self.voucher_doctypes = gate.voucher_doctypes
		self.scope = (
			restricted.sales_person_scope(gate.actor) if not allowed and self.side == "Receivable" else None
		)
		self.currency = export._company_currency(gate.company) if args.currency == "company" else None
		self.source = lists.list_source(gate, args, snap)
		if allowed:
			self.types = {
				row["voucher_type"]
				for row in snapshot.select(self.source.voucher_types_sql, self.source.params, conn=conn)
			}
			self.types.add(self.read.invoice)
			self.hidden = export._hidden_map(gate, self.side, self.types, indexed_masks=self.indexed_masks)
			export._refuse_mask(gate, args, self.side, snap, self.hidden)
		else:
			export._check_invoice_export(self.read.invoice)
			# The export snapshot can see a newer build than the entry gate.
			if gate.ledger_types:
				self.voucher_doctypes, parties = pcal_gate._index_doctypes(
					gate.company, snap.build_version, conn=conn
				)
				ledger = pcal_gate.ledger_types(
					gate.company,
					snap.build_version,
					self.voucher_doctypes,
					parties,
					gate.allowed_sides,
					user=gate.actor,
					conn=conn,
				)
				gate = self.gate = replace(
					gate,
					ledger_types=gate.ledger_types & ledger.allowed,
					ledger_withheld=tuple(sorted(set(gate.ledger_withheld).union(ledger.withheld))),
					ledger_guard=ledger.guard,
				)
				if ledger_fields is not None:
					ledger_fields.update(pcal_gate.ledger_metrics(gate))
			else:
				self.voucher_doctypes = pcal_gate.indexed_voucher_types(
					gate.company, snap.build_version, conn=conn
				)
			self.types = {row["voucher_type"] for batch in self._prescan(self.source) for row in batch}
			self._refuse_restricted_mask(
				export._hidden_map(gate, self.side, self.types, indexed_masks=self.indexed_masks)
			)
			self.hidden = {
				field: [doctype for doctype in doctypes if doctype in self.types]
				for field, doctypes in masks.hidden_map(
					gate, self.side, sorted(self.types), indexed_masks=self.indexed_masks
				).items()
				if self.types.intersection(doctypes)
			}
		self.party_masks = export._party_masks(
			gate, self.side, self.types, self.hidden, indexed_masks=self.indexed_masks
		)
		self.sort = self.read.sort(self.hidden, self.types)
		if self.sort != (args.sort, args.order):
			self.source = lists.list_source(gate, replace(args, sort=self.sort[0], order=self.sort[1]), snap)

	def chunks(self):
		from jarvis.payment_calendar.v2 import export

		for batch in self.source.execute(self.stream, constants.EXPORT_CHUNK):
			rows = batch if self.allowed else self._visible(batch)
			row_types = {row["voucher_type"] for row in rows}
			new_types = row_types - self.types
			if new_types:
				if not self.allowed:
					raise ExportNotPermitted("row_gate")
				self.types.update(new_types)
				self.hidden = export._hidden_map(
					self.gate, self.side, self.types, indexed_masks=self.indexed_masks
				)
				self.party_masks = export._party_masks(
					self.gate, self.side, self.types, self.hidden, indexed_masks=self.indexed_masks
				)
				# An unexpected doctype was outside the permission and sort checks.
				if (
					self.hidden.keys() & masks.MEMBERSHIP_IDS
					or self.read.sort(self.hidden, self.types) != self.sort
				):
					raise ExportNotPermitted("mask")
			if self.allowed:
				rows = self._check_extra(rows)
			chunk_masks = export._check_row_party_masks(self.side, rows, self.party_masks, self.sort)
			yield [self._cells(row, chunk_masks) for row in rows]

	def _prescan(self, source):
		for batch in source.execute(self.stream, constants.EXPORT_CHUNK):
			self.loop_check()
			yield self._visible(batch)

	def _visible(self, batch):
		rows, partial = restricted.visible_rows(
			self.gate.company,
			self.side,
			batch,
			self.scope,
			voucher_doctypes=self.voucher_doctypes,
			raise_on_failure=True,
			ledger_types=self.gate.ledger_types,
		)
		if partial:
			raise ExportNotPermitted("row_gate")
		return rows

	def _check_extra(self, batch):
		known = set(self.gate.voucher_doctypes) | set(INVOICE_DOCTYPE.values())
		extra = [row for row in batch if row["voucher_type"] not in known]
		if extra and len(self._visible(extra)) != len(extra):
			raise ExportNotPermitted("row_gate")
		return batch

	def _refuse_restricted_mask(self, hidden):
		if not hidden.keys() & masks.MEMBERSHIP_IDS:
			return
		# A masked date must be checked against the whole visible source, even for an empty selection.
		candidates = self._visible_candidates(hidden)
		_, sources = payload._scope(
			{"hidden": hidden},
			{self.args.side: candidates},
			self.args.side,
			view=self.args.view,
		)
		masks.refuse(self.args.kind, self.args.view, self.side, hidden, sources)

	def _visible_candidates(self, hidden):
		index = lists.ListSource(
			f"""SELECT voucher_type, voucher_no, party_type, party, kind, posting_date, due_date
			FROM `tab{DOCTYPE_OPEN_ITEM}` WHERE company = %s AND build_version = %s AND side = %s""",
			(self.gate.company, self.snap.build_version, self.side),
			"open",
			"",
		)
		candidates = {name: set() for name in ("open", "el_placement", "due", "posting", "due_returns")}
		if self.args.view != "posting":
			for batch in self._prescan(index):
				for row in batch:
					doctype = row["voucher_type"]
					candidates["open"].add(doctype)
					if row["kind"] == "due":
						candidates["due"].add(doctype)
						if row["due_date"] and row["due_date"] == row["posting_date"]:
							candidates["el_placement"].add(doctype)
		basis = "posting" if self.args.view == "posting" else "due"
		fields = ("posting_basis",) if basis == "posting" else ("due_basis", "posting_basis")
		if any(self.read.invoice in hidden.get(field, ()) for field in fields):
			self._invoice_candidates(basis, candidates)
		return candidates

	def _invoice_candidates(self, basis, candidates):
		invoice = self.read.invoice
		party_field, party_type, _ = month_book._PARTY_FIELDS[self.side]
		opening = "AND inv.is_opening != 'Yes'" if basis == "posting" else ""
		ledger_writing = month_book.ledger_writing_sql("inv", self.side)
		source = lists.ListSource(
			f"""SELECT %s AS voucher_type, inv.name AS voucher_no, %s AS party_type,
				inv.{party_field} AS party, inv.is_return
			FROM `tab{invoice}` inv
			WHERE inv.company = %s AND inv.docstatus = 1 {opening} AND {ledger_writing}""",
			(invoice, party_type, self.gate.company),
			basis,
			"",
		)
		# A dark date field must not reveal membership through different month selections.
		for batch in self._prescan(source):
			for row in batch:
				candidates[basis].add(invoice)
				if row["is_return"]:
					candidates["due_returns"].add(invoice)

	def _cells(self, row, party_masks):
		p = self.read.precision
		doctype = row["voucher_type"]
		shown = payload._row_payload(
			lists._row_input(row),
			self.hidden,
			self.snap.open_state,
			p,
			party_masks=party_masks,
			mask_metrics=self.mask_metrics,
		)
		shown.update(
			company_currency=self.currency,
			open_state=self.snap.open_state,
			outstanding_hidden=(
				doctype in self.hidden.get("outstanding", ()) or doctype in self.hidden.get("is_return", ())
			),
		)
		return csv_writer.row_cells(shown, self.source.list_kind, self.args.currency, p)


def _list_connection(conn):
	try:
		from MySQLdb.connections import Connection
	except ImportError:
		return conn
	return _MysqlclientListConnection(conn) if isinstance(conn, Connection) else conn


class _MysqlclientListConnection:
	"""Use mysqlclient's streaming cursor for ListSource's PyMySQL cursor request."""

	def __init__(self, conn):
		self.conn = conn

	def cursor(self, _cursor_class):
		from MySQLdb.cursors import SSDictCursor

		return self.conn.cursor(SSDictCursor)


def _mark(key, value):
	return hmac.digest(key, value.encode(), "sha256").hex()[:16]


def _export_file_id(file_name, company):
	# File.name keeps the company reference with the File row after Redis expires.
	digest = sha256(company.encode()).hexdigest()
	mark = _mark(secret.derive(_SECRET_LABEL), f"{file_name}/{digest}")
	return f"pcal2-{digest}-{mark}"


def _source_company(file):
	match = _EXPORT_FILE_ID_RE.fullmatch(file.name)
	if not match:
		return ""
	digest, mark = match.groups()
	if not any(
		hmac.compare_digest(mark, _mark(key, f"{file.file_name}/{digest}"))
		for key in secret.candidates(_SECRET_LABEL)
	):
		return ""
	rows = frappe.db.sql("SELECT name FROM `tabCompany` WHERE SHA2(name, 256) = %s", (digest,))
	return rows[0][0] if rows else ""


def _export_url_name(url):
	if isinstance(url, str) and url.startswith(_FILE_PREFIX):
		name = url.removeprefix(_FILE_PREFIX)
		if is_jarvis_file(name):
			return name
	return None


def _folder():
	return f"Home/{constants.EXPORT_FOLDER}"


def _ensure_folder():
	if not frappe.db.exists("File", _folder()):
		frappe.get_doc(
			doctype="File",
			file_name=constants.EXPORT_FOLDER,
			is_folder=1,
			folder="Home",
			is_private=1,
		).insert(ignore_permissions=True, ignore_if_duplicate=True)


def _checked_path(name, url):
	if url != _FILE_PREFIX + name:
		return None
	root = Path(frappe.get_site_path("private", "files")).resolve()
	path = root / name
	try:
		mode = path.lstat().st_mode
	except FileNotFoundError:
		mode = None
	if (mode is None or stat.S_ISREG(mode)) and path.resolve().is_relative_to(root):
		return path
	return None


def _discard_disk(part, final):
	if part is not None:
		_best_effort(part.unlink, missing_ok=True)
	if final is not None:
		_remove_exact_path(final, _FILE_PREFIX + final.name)


def _remove_exact_path(path, url):
	if _checked_path(path.name, url) == path and not frappe.db.exists("File", {"file_url": url}):
		path.unlink(missing_ok=True)


def _kick_waiting():
	prefix = _status_prefix()
	for raw in frappe.cache.scan_iter(match=f"{prefix}pcx-*", count=1000):
		export_id = raw.decode().removeprefix(prefix)
		if re.fullmatch(constants.EXPORT_ID_RE, export_id):
			record = _record(export_id)
			if record.get("state") in ("queued", "running"):
				_best_effort(kick, export_id)


def _expired_files():
	from jarvis.payment_calendar.v2 import export

	# Advance past files that cannot be removed, then retry them on the next sweep.
	after = _best_effort(frappe.cache.get_value, _EXPIRED_FILE_CURSOR) or ""
	files = frappe.db.sql(
		"""SELECT name
		FROM `tabFile` WHERE folder = %s AND is_private = 1 AND is_folder = 0
		AND attached_to_doctype IS NULL AND attached_to_name IS NULL AND creation < %s
		AND name > %s ORDER BY name LIMIT %s""",
		(_folder(), now_datetime() - export.retention(), after, _EXPIRED_FILE_BATCH),
		as_dict=True,
	)
	if len(files) == _EXPIRED_FILE_BATCH:
		_best_effort(frappe.cache.set_value, _EXPIRED_FILE_CURSOR, files[-1].name)
	elif after:
		_best_effort(frappe.cache.delete_value, _EXPIRED_FILE_CURSOR)
	return files


def _delete_export(candidate, *, revoke=False):
	from jarvis.payment_calendar.v2 import export

	filters = export_file_filters() | {"name": candidate.name}
	if revoke:
		filters["owner"] = candidate.owner
	else:
		filters["creation"] = ("<", now_datetime() - export.retention())

	# Use the row we lock, since Frappe will load it again before on_trash.
	file = frappe.db.get_value(
		"File",
		filters,
		["name", "file_name", "file_url", "content_hash", "thumbnail_url"],
		as_dict=True,
		for_update=True,
		wait=False,
	)
	if not file or not is_jarvis_file(file.file_name):
		frappe.db.rollback()
		return 0
	if revoke and not pcal_gate.ledger_scoped(_source_company(file), candidate.owner):
		frappe.db.rollback()
		return 0
	path = _checked_path(file.file_name, file.file_url)
	# File.on_trash also deletes thumbnail_url. CSV exports never set it.
	if path is None or file.thumbnail_url:
		if revoke:
			raise OSError("Invalid export path or thumbnail")
		metrics.queue_alert("export_failed", "", "janitor_path")
		frappe.db.rollback()
		return 0
	if frappe.db.exists("File", {"file_url": file.file_url, "name": ("!=", file.name)}):
		if revoke:
			raise OSError("Export path shared with another File")
		metrics.queue_alert("export_failed", "", "janitor_shared_url")
		frappe.db.rollback()
		return 0
	shared_hash = bool(
		file.content_hash
		and frappe.db.exists("File", {"content_hash": file.content_hash, "name": ("!=", file.name)})
	)
	frappe.delete_doc("File", file.name, ignore_permissions=True, delete_permanently=True)
	if revoke:
		frappe.db.after_commit.add(partial(_best_effort, _remove_exact_path, path, file.file_url))
	else:
		frappe.db.after_commit.add(partial(_remove_exact_path, path, file.file_url))
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- commit each File deletion before its after-commit disk cleanup
	return int(shared_hash)


def _sweep_stage():
	cutoff = time() - constants.STAGE_MIN_AGE.total_seconds()
	for path in stage_dir().glob("*.part"):
		try:
			info = path.lstat()
			if stat.S_ISREG(info.st_mode) and info.st_mtime < cutoff:
				path.unlink(missing_ok=True)
		except FileNotFoundError:
			continue


def _sweep_orphaned_exports():
	root = Path(frappe.get_site_path("private", "files")).resolve()
	cutoff = time() - constants.STAGE_MIN_AGE.total_seconds()
	for path in root.glob(_EXPORT_FILE_GLOB):
		if not is_jarvis_file(path.name):
			continue
		try:
			info = path.lstat()
			# Leave exports that may still belong to an active publication.
			if stat.S_ISREG(info.st_mode) and info.st_mtime < cutoff:
				_remove_exact_path(path, _FILE_PREFIX + path.name)
		except FileNotFoundError:
			continue
		except OSError as exc:
			_warn("janitor", exc)
