"""Refresh the inactive totals file and publish it with a fenced flip."""

import json
from dataclasses import dataclass
from datetime import datetime
from itertools import groupby
from secrets import token_hex
from time import monotonic, sleep

import frappe
from frappe.utils import now_datetime
from redis.exceptions import RedisError

from jarvis.payment_calendar import redis_slots
from jarvis.payment_calendar.duck import build, changes, content, files, gate, jobs, source
from jarvis.payment_calendar.duck.constants import (
	BATCH_VOUCHERS,
	FLIP_BACKOFF_S,
	FLIP_MISS_TTL_S,
	FLIP_STALL_TURNS,
	TURN_CHANGED_MAX,
	TURN_OWNER_TTL_S,
	TURN_SLICE_S,
)
from jarvis.payment_calendar.duck.lock import duck_lock
from jarvis.payment_calendar.duck.meter import RowMeter
from jarvis.payment_calendar.errors import TIMEOUTS
from jarvis.payment_calendar.open_index import change_sources, keys, metrics
from jarvis.payment_calendar.open_index.constants import SIDES
from jarvis.payment_calendar.open_index.lock import LockLost, WriterBusy

_UNREADABLE = "inactive_unreadable"


def run_turn(company, *, turn_id=None) -> str:
	started = monotonic()
	meter = RowMeter(None)
	outcome = "error"
	with build._job_transaction():
		try:
			outcome = _run_turn(company, turn_id, started + TURN_SLICE_S, meter)
			return outcome
		finally:
			metrics.metrics_line(
				"duck_turn",
				company,
				rows=meter.spent,
				ms=int((monotonic() - started) * 1000),
				outcome=outcome,
			)


def _run_turn(company, turn_id, deadline, meter):
	if gate.stopped() or not gate.site_ok(write=True)[0]:
		return "stopped"
	row = build._committed(company)
	if not gate.pair_ready(row):
		return "none"

	owner = _Owner(company, turn_id)
	outcome = owner.acquire()
	if outcome:
		return outcome
	try:
		outcome = _owned_turn(company, owner, row, deadline, meter)
		return outcome
	finally:
		if outcome != "continue":
			redis_slots.release(owner.key, owner.token)


def _owned_turn(company, owner, row, deadline, meter):
	if gate.stopped():
		return "stopped"
	identity = gate.identity(company, row)
	if _pair_identity(row) != build._identity_values(identity):
		if owner.reclaimed:
			return "superseded"
		build.start_build(company, "identity", rebuild_fp=identity.fp)
		return "rebuild"
	if row.duck_reason == "turn_size" and build.alive(company, row, now_datetime()):
		return "none"

	target = _Target.from_row(row)
	turn = _Turn(company, owner, target, identity, deadline, meter)
	outcome = turn.run()
	if outcome in (_UNREADABLE, "turn_size"):
		build.start_build(company, outcome)
		return "rebuild"
	return outcome


class _Owner:
	def __init__(self, company, token):
		self.key = keys.key(company, "duck_turn_owner")
		self.continuation = token is not None
		self.token = token if self.continuation else token_hex(16)
		self.reclaimed = False

	def acquire(self):
		try:
			if not self.continuation:
				return None if redis_slots.claim(self.key, self.token, TURN_OWNER_TTL_S) else "none"
			if self.renew():
				return None
			if frappe.cache.execute_command("GET", self.key) is not None:
				return "superseded"
			self.reclaimed = redis_slots.claim(self.key, self.token, TURN_OWNER_TTL_S)
			return None if self.reclaimed else "superseded"
		except RedisError:
			return "retry"

	def renew(self):
		return redis_slots.renew(self.key, self.token, TURN_OWNER_TTL_S)

	def check(self):
		if gate.stopped():
			return "stopped"
		return None if self.renew() else "superseded"


@dataclass(frozen=True)
class _Target:
	pair_id: str
	active: str
	slot: str
	name: str
	nonce: str
	wm: datetime
	active_name: str
	pair_identity: tuple
	cache_token: str

	@classmethod
	def from_row(cls, row):
		slot = "b" if row.duck_active == "a" else "a"
		return cls(
			row.duck_pair_id,
			row.duck_active,
			slot,
			getattr(row, f"duck_file_{slot}"),
			getattr(row, f"duck_nonce_{slot}"),
			getattr(row, f"duck_wm_{slot}"),
			getattr(row, f"duck_file_{row.duck_active}", None),
			_pair_identity(row),
			row.cache_token,
		)

	def matches(self, row):
		return gate.pair_ready(row) and self == self.from_row(row)


@dataclass(frozen=True)
class _Complete:
	nonce: str
	wm: datetime


class _Turn:
	def __init__(self, company, owner, target, identity, deadline, meter):
		self.company = company
		self.owner = owner
		self.target = target
		self.identity = identity
		self.deadline = deadline
		self.meter = meter

	def run(self):
		try:
			with duck_lock(self.target.name):
				row = build._committed(self.company)
				if not self.target.matches(row):
					return "superseded"
				if not files.path_of(self.target.name).exists():
					return "superseded" if self.owner.reclaimed else _UNREADABLE
				if not files.free_ok(row.duck_bytes or 0):
					metrics.queue_alert("duck_low_disk", self.company, "duck_turn")
					return "retry"

				result = self._write()
				if isinstance(result, _Complete):
					size = files.size(self.target.name)
					try:
						size += files.size(self.target.active_name)
					except files.MissingFile:
						# A missing old active file contributes zero bytes to the pair.
						pass
					return _flip(self.company, self.target, self.owner, result, size, self.deadline)
		except WriterBusy:
			return "retry"
		except LockLost:
			return "superseded"
		except files.MissingFile:
			return "superseded" if self.owner.reclaimed else _UNREADABLE
		except TIMEOUTS:
			raise
		except (files.UnsafePath, OSError):
			metrics.queue_alert("duck_read_error", self.company, "duck_turn")
			return "retry"

		if result == "continue":
			outcome = self.owner.check()
			if outcome:
				return outcome
			if not jobs.enqueue_turn(self.company, turn_id=self.owner.token):
				return "retry"
		return result

	def _write(self):
		for _ in _attempts(self.deadline):
			outcome = self.owner.check()
			if outcome:
				return outcome
			opened = False
			meta_read = False
			try:
				with files.connect(self.target.name, writer=True) as conn:
					opened = True
					meta = files.read_meta(conn)
					meta_read = True
					return self._apply(conn, meta)
			except TIMEOUTS:
				raise
			except source.DuplicateScheduleIndex as exc:
				outcome = self.owner.check()
				if outcome:
					return outcome
				fields = {"duck_pair_status": "unusable", "duck_reason": exc.reason}
				if not build._save(self.company, self.target.matches, fields):
					return "superseded"
				metrics.queue_alert("duck_unusable", self.company, exc.reason)
				return "unusable"
			except Exception as exc:
				if gate.stopped():
					return "stopped"
				if isinstance(exc, (LockLost, WriterBusy, files.UnsafePath, OSError)):
					raise
				kind = files.classify(exc)
				if not opened and kind == "lock":
					continue
				if not meta_read and kind == "unreadable":
					return "superseded" if self.owner.reclaimed else _UNREADABLE
				if kind == "interrupt":
					return "retry"
				metrics.queue_alert("duck_read_error", self.company, "duck_turn")
				return "retry"
		_flip_missed(self.company)
		return "retry"

	def _apply(self, conn, meta):
		resume = (
			self.owner.continuation
			and meta.get("turn_id") == self.owner.token
			and meta.get("state") == "dirty"
		)
		if self.owner.reclaimed and not resume:
			return "superseded"
		if not self._matches_meta(meta):
			return "superseded" if self.owner.reclaimed else _UNREADABLE
		try:
			wm, after = _position(meta) if resume else (changes.turn_watermark(), None)
		except (KeyError, ValueError, TypeError):
			return "superseded" if self.owner.reclaimed else _UNREADABLE

		changed = changes.changed_set(
			self.company, change_sources.run_from(self.target.wm), TURN_CHANGED_MAX, meter=self.meter
		)
		if isinstance(changed, changes.Overflow):
			return "turn_size"
		keys_left = sorted(key for key in changed if after is None or key > after)
		start_meta = (
			{}
			if resume
			else {
				"base_nonce": self.target.nonce,
				"base_wm": self.target.wm,
				"turn_id": self.owner.token,
				"turn_wm": wm,
				"state": "dirty",
				"applied_through": None,
			}
		)
		return self._batches(conn, keys_left, wm, start_meta)

	def _matches_meta(self, meta):
		return (
			meta.get("file_id") == self.target.name
			and meta.get("company_digest") == self.identity.company_digest
			and tuple(meta.get(field) for field in build._IDENTITY_FIELDS)
			== tuple(str(value) for value in self.target.pair_identity)
			and self.target.nonce in (meta.get("nonce"), meta.get("base_nonce"))
			and meta.get("state") in ("clean", "dirty")
		)

	def _batches(self, conn, keys_left, wm, start_meta):
		for offset in range(0, len(keys_left) or 1, BATCH_VOUCHERS):
			outcome = self.owner.check()
			if outcome:
				return outcome
			batch = keys_left[offset : offset + BATCH_VOUCHERS]
			metadata = start_meta if offset == 0 else {}
			if batch:
				metadata["applied_through"] = json.dumps(batch[-1])
			last = offset + len(batch) == len(keys_left)
			if last:
				nonce = token_hex(16)
				metadata.update(wm=wm, nonce=nonce, state="clean")
			_apply_batch(conn, self.company, self.identity.p, batch, metadata, self.meter)
			if last:
				return _Complete(nonce, wm)
			if monotonic() >= self.deadline:
				return "continue"


def _flip(company, target, owner, completed, size, deadline):
	fields = {
		"duck_active": target.slot,
		f"duck_wm_{target.slot}": completed.wm,
		f"duck_nonce_{target.slot}": completed.nonce,
		"duck_bytes": size,
	}
	for _ in _attempts(deadline):
		outcome = owner.check()
		if outcome:
			return outcome
		try:
			if not build._save(
				company, target.matches, lambda _: {**fields, "duck_caught_up_at": now_datetime()}
			):
				return "superseded"
		except WriterBusy:
			continue
		try:
			frappe.cache.execute_command("DEL", keys.key(company, "duck_flip_misses"))
		except RedisError:
			pass
		return "flipped"
	_flip_missed(company)
	return "retry"


def _apply_batch(conn, company, p, batch, metadata, meter):
	updates = []
	for side, entries in groupby(batch, key=lambda key: key[0]):
		names = [name for _, name in entries]
		due_rows, posting_rows = [], []
		for header, terms in source.invoices(company, side, names, meter=meter):
			due, posting = content.invoice_rows(header, terms, p)
			due_rows.extend(due)
			posting_rows.append(posting)
		updates.append((side, names, due_rows, posting_rows))
	with build._file_transaction(conn):
		for side, names, due_rows, posting_rows in updates:
			for table in ("due", "posting"):
				conn.execute(
					f"DELETE FROM {table} WHERE side = ? AND voucher IN (SELECT unnest(?::VARCHAR[]))",
					[side, names],
				)
			build._insert_rows(conn, "due", due_rows, build._DUE_TYPES)
			build._insert_rows(conn, "posting", posting_rows, build._POSTING_TYPES)
		files.write_meta(conn, metadata)


def _pair_identity(row):
	return tuple(getattr(row, f"duck_{field}") for field in build._IDENTITY_FIELDS)


def _position(meta):
	wm = datetime.fromisoformat(meta["turn_wm"])
	cursor = meta.get("applied_through")
	if cursor is None:
		return wm, None
	side, voucher = json.loads(cursor)
	if side not in SIDES or not isinstance(voucher, str):
		raise ValueError("Invalid DuckDB turn cursor.")
	return wm, (side, voucher)


def _attempts(deadline):
	yield
	for delay in FLIP_BACKOFF_S:
		if monotonic() + delay >= deadline:
			return
		sleep(delay)
		yield


def _flip_missed(company):
	key = keys.key(company, "duck_flip_misses")
	try:
		with frappe.cache.pipeline() as pipe:
			pipe.incr(key)
			pipe.expire(key, FLIP_MISS_TTL_S)
			count, _ = pipe.execute()
	except RedisError:
		return
	if count >= FLIP_STALL_TURNS:
		metrics.queue_alert("duck_flip_stalled", company, "duck_turn")
