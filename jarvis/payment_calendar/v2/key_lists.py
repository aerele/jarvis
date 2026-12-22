"""Build ordered list keys in jobs and read one page from the company cache."""

import json
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from hashlib import sha256
from time import monotonic
from uuid import uuid4

import frappe
from redis.exceptions import RedisError

from jarvis.payment_calendar import redis_slots
from jarvis.payment_calendar.errors import TIMEOUTS
from jarvis.payment_calendar.open_index import metrics
from jarvis.payment_calendar.open_index.constants import UNDATED
from jarvis.payment_calendar.open_index.keys import key as company_key
from jarvis.payment_calendar.v2 import (
	book_cache,
	constants,
	formats,
	jobs,
	key_records,
	keys,
	leases,
	open_reads,
	snapshot,
	switches,
)
from jarvis.payment_calendar.v2.args import Args, _canonical_json
from jarvis.payment_calendar.v2.errors import TemporarilyUnavailable
from jarvis.payment_calendar.v2.money import dec, nadd
from jarvis.payment_calendar.v2.payload import ListTotals

_HEADER_BYTES = 8
_HEADROOM_S = 5
_AMOUNTS = ("net", "grand", "total", "open_company")
_JOB_BINDING_FIELDS = ("args", "digest", "key", "capacity_key")

# Keep the header and records together so Redis cannot evict them separately.
_HEADER = """
local size = tonumber(redis.call('GETRANGE', KEYS[1], 0, 7), 16)
if size then
	return redis.call('GETRANGE', KEYS[1], 0, 7 + size)
end
"""
_PAGE = """
if redis.call('GETRANGE', KEYS[1], 0, #ARGV[1] - 1) == ARGV[1] then
	return redis.call('GETRANGE', KEYS[1], ARGV[2], ARGV[3])
end
"""
_STORE = (
	book_cache._BUDGET
	+ """
if redis.call('GET', KEYS[4]) ~= ARGV[3] or redis.call('EXISTS', KEYS[5]) == 1 then
	return 0
end
if KEYS[1] == KEYS[5] then
	redis.call('DEL', KEYS[6])
	forget(KEYS[6])
end
redis.call('SET', KEYS[1], ARGV[4], 'EX', ARGV[5])
touch(#ARGV[4])
return redis.call('EXISTS', KEYS[1])
"""
)


@dataclass(frozen=True)
class Binding:
	args: Args
	digest: str
	key: str
	cursor_fields: dict = field(compare=False, repr=False)
	capacity_key: str = ""

	def __json__(self):
		return self.job_payload()

	def job_payload(self):
		payload = {name: getattr(self, name) for name in _JOB_BINDING_FIELDS}
		payload["args"] = self.args.job_payload()
		return payload

	@classmethod
	def from_job_dict(cls, values):
		if (
			type(values) is not dict
			or values.keys() != set(_JOB_BINDING_FIELDS)
			or not isinstance(values["digest"], str)
		):
			raise TypeError("Invalid Payment Calendar key-list job binding")
		return cls(
			Args.from_job_dict(values["args"]), values["digest"], values["key"], {}, values["capacity_key"]
		)


@dataclass(frozen=True)
class KeyList:
	key: str
	header: bytes
	stamp: str
	totals: ListTotals | None
	too_large: bool

	@property
	def offset(self):
		return len(self.header)


def bind(read, sort, order):
	"""Bind the normalized selection and data version from the gated read."""
	from jarvis.payment_calendar.v2 import lists

	snap = read.snap
	cursor_fields = lists._binding(read, sort, order)
	cursor_fields.pop("page_size")
	cursor_fields["today"] = snap.today.isoformat()
	cursor_fields["settings"] = formats.settings_fp(snap.company)
	source = {}
	if read.book:
		source["generation"] = book_cache.generation_for(snap.company, snap, read.ym)
	if not read.book or sort == "outstanding":
		source["delta"] = lists._stable(snap.state.last_delta_at) if snap.state else None
	cursor_fields.update(source)
	digest = sha256(_canonical_json(cursor_fields)).hexdigest()
	stamp = sha256(_canonical_json(source)).hexdigest()
	key = keys.list_key(
		snap.company, cursor_fields["cache_token"] or "none", snap.build_version, stamp, digest, sort
	)
	args = replace(read.args, sort=sort, order=order, cursor=None, page_size=None)
	return Binding(args, digest, key, cursor_fields, read.capacity_key)


def lookup(binding, sort):
	"""Read the current list header or enqueue its build."""
	try:
		key = binding.key
		header = frappe.cache.eval(_HEADER, 1, key)
		if header is None and binding.capacity_key:
			key = binding.capacity_key
			header = frappe.cache.eval(_HEADER, 1, key)
		if header is None:
			jobs.require_read_job_available(_failure_key(binding))
			lease = keys.key_list_lease_key(binding.args.company, binding.digest, sort)
			leased = frappe.cache.get(  # nosemgrep: frappe-cache-breaks-multitenancy -- key_list_lease_key is site-prefixed
				lease,
			)
			if not switches.maintenance_on() and not leased:
				jobs.enqueue_key_list(binding.args.company, binding, sort)
			return None
		data = json.loads(header[_HEADER_BYTES:])
		too_large = data["too_large"]
		# Older capacity markers stored a zero count without computing totals.
		unavailable = data.get("unavailable", too_large and data["count"] == 0)
		totals = None if unavailable else _totals(data)
		size = len(header) if too_large else len(header) + totals.count * constants.KEY_RECORD_BYTES
		book_cache.touch_budget(binding.args.company, key, size)
		return KeyList(key, header, data["stamp"], totals, too_large)
	except RedisError:
		raise TemporarilyUnavailable from None


def build(company, binding, sort, *, lease_token=None):
	"""Build a slice and keep its last sort position for the next job."""
	try:
		job_binding = jobs.from_job_value(Binding, binding)
		if company != job_binding.args.company or sort != job_binding.args.sort:
			return
		failure = _failure_key(job_binding)
	except (TypeError, ValueError) as exc:
		binding_start = monotonic()
		try:
			_refuse_job_binding(company, binding, exc)
			frappe.db.rollback()
			metrics.flush_alerts()
		finally:
			metrics.metrics_line(
				"key_list",
				company,
				rows=0,
				ms=int((monotonic() - binding_start) * 1000),
				outcome="invalid_job_binding",
			)
		return
	binding = job_binding
	start = monotonic()
	deadline = start + constants.JOB_TIMEOUT_S - _HEADROOM_S
	lease = keys.key_list_lease_key(company, binding.digest, sort)
	token = lease_token or uuid4().hex
	ttl = constants.LEASE_TTL_S
	checkpoint = company_key(company, "key-list-checkpoint", binding.digest, token)
	owned = lease_token is not None
	continued = False
	rows = 0
	try:
		if lease_token is None:
			owned = redis_slots.claim(lease, token, ttl)
		published = (binding.key, binding.capacity_key) if binding.capacity_key else (binding.key,)
		if not owned or not leases.hold(lease, token, ttl) or frappe.cache.exists(*published):
			return
		saved = (
			frappe.cache.get(  # nosemgrep: frappe-cache-breaks-multitenancy -- company_key adds the site prefix, read the raw build checkpoint
				checkpoint,
			)
			if lease_token
			else None
		)
		result = snapshot.consistent(company, lambda: _build_slice(binding, saved, deadline))
		if result is None:
			return
		data, records, complete = result
		rows = data["count"]
		value = _encode(data, records)
		if complete and records and len(value) > constants.KEY_LIST_MAX_BYTES:
			data["too_large"] = True
			value = _encode(data, b"")
		final = (binding.capacity_key or binding.key) if data["too_large"] else binding.key
		target = final if complete else checkpoint
		stored = _store(company, target, final, checkpoint, lease, token, value)
		if (
			not stored
			and frappe.cache.get(lease)  # nosemgrep: frappe-cache-breaks-multitenancy -- site-prefixed lease
			== token.encode()
			and not frappe.cache.exists(*published)
		):
			raise TemporarilyUnavailable
		if complete and stored:
			jobs.clear_read_job_failure(failure)
		if stored and not complete and leases.hold(lease, token, ttl):
			continued = jobs.enqueue_key_list(company, binding, sort, lease_token=token)
			if not continued:
				raise TemporarilyUnavailable
	except Exception as exc:
		jobs.read_job_failed(company, "key_list", failure, exc)
		if isinstance(exc, TIMEOUTS):
			raise
	finally:
		try:
			if owned and not continued:
				redis_slots.release(lease, token)
		finally:
			try:
				frappe.db.rollback()
				metrics.flush_alerts()
			finally:
				metrics.metrics_line("key_list", company, rows=rows, ms=int((monotonic() - start) * 1000))


def page(keylist, page, size):
	"""Read the selected zero-based byte range from the published list."""

	def fetch(start, stop):
		return frappe.cache.eval(
			_PAGE, 1, keylist.key, keylist.header, keylist.offset + start, keylist.offset + stop
		)

	try:
		return key_records.page(page, size, keylist.totals.count, fetch)
	except RedisError:
		raise TemporarilyUnavailable from None


def over_capacity(count):
	return count * constants.KEY_RECORD_BYTES > constants.KEY_LIST_MAX_BYTES


def _refuse_job_binding(company, binding, exc):
	if type(binding) is dict and isinstance(digest := binding.get("digest"), str):
		try:
			failure = jobs.read_job_failure_key(company, "key_list", digest)
		except ValueError:
			# The key builder refuses some strings.
			pass
		else:
			jobs.read_job_failed(company, "key_list", failure, exc)
	frappe.logger("payment_calendar").warning("pcal2_key_list_invalid_job_binding")


def _failure_key(binding):
	return jobs.read_job_failure_key(binding.args.company, "key_list", binding.digest)


@dataclass
class _Slice:
	records: bytearray = field(default_factory=bytearray)
	count: int = 0
	amounts: list = field(default_factory=lambda: [dec(0)] * len(_AMOUNTS))
	types: set = field(default_factory=set)
	anchor: list | None = None

	@classmethod
	def load(cls, saved, version):
		if saved is not None:
			end = _HEADER_BYTES + int(saved[:_HEADER_BYTES], 16)
			data = json.loads(saved[_HEADER_BYTES:end])
			if data["version"] == version:
				return cls(
					bytearray(saved[end:]),
					data["count"],
					[dec(amount) for amount in data["amounts"]],
					set(data["types"]),
					data["anchor"],
				)
		return cls()

	def add(self, row, anchor, record):
		self.records.extend(record)
		self.count += 1
		self.amounts = [
			nadd(current, row[name] if row[name] is not None else 0)
			for current, name in zip(self.amounts, _AMOUNTS, strict=True)
		]
		self.types.add(row["voucher_type"])
		self.anchor = anchor

	def metadata(self, **fields):
		return {
			"count": self.count,
			"amounts": [str(amount) for amount in self.amounts],
			"types": sorted(self.types),
			**fields,
		}


def _build_slice(binding, saved, deadline):
	from jarvis.payment_calendar.v2 import lists

	args = binding.args
	snap = open_reads.snapshot(args.company)
	read = lists._ListRead(args, snap)
	if binding != bind(read, args.sort, args.order):
		return None
	state_stamp = snapshot.stamp(args.company)
	version = sha256(
		_canonical_json(
			[
				[lists._stable(value) for value in state_stamp] if state_stamp else None,
				sorted(getattr(snap.updating, "vouchers", ())),
				snap.open_state,
			]
		)
	).hexdigest()
	work = _Slice.load(saved, version)
	width = constants.KEY_RECORD_BYTES
	limit = constants.KEY_LIST_MAX_BYTES // width - work.count + 1
	complete = True
	too_large = False
	maintenance = switches.MaintenanceCheck()
	with _stream(read, args.sort, args.order, work.anchor, limit) as rows:
		for row in rows:
			record = key_records.pack(key_records.row_key(row))
			if record is None or over_capacity(work.count + 1):
				too_large = True
				break
			work.add(row, position(read, args.sort, row), record)
			# Maintenance acts as a spent deadline that stores and queues nothing: the caller
			# returns, releases the lease and the next page open rebuilds the list.
			if maintenance.due_and_on():
				return None
			if monotonic() >= deadline:
				complete = False
				break
	fields = {"stamp": uuid4().hex, "too_large": too_large}
	if too_large:
		return _capacity_metadata(read, fields, deadline), b"", True
	if not complete:
		fields.update(anchor=work.anchor, version=version)
	return work.metadata(**fields), work.records, complete


def _capacity_metadata(read, fields, deadline):
	from jarvis.payment_calendar.v2 import lists

	unavailable = {**_Slice().metadata(**fields), "unavailable": True}
	remaining = min(constants.STATEMENT_MAX_S, int(deadline - monotonic()))
	if remaining < 1:
		return unavailable
	try:
		totals = lists._totals(*read.query(), statement_seconds=remaining)
	except Exception as exc:
		if not lists.statement_timeout(exc):
			raise
		return unavailable
	return {
		**fields,
		"unavailable": False,
		"count": totals.count,
		"amounts": [str(getattr(totals, field)) for field in ("net", "grand", "total", "outstanding")],
		"types": sorted(totals.voucher_types),
	}


@contextmanager
def _stream(read, sort, order, anchor, limit):
	from jarvis.payment_calendar.v2 import lists

	query, params = read.query()
	params["key_list_limit"] = limit
	params["key_list_seconds"] = constants.STATEMENT_MAX_S
	seek = seek_clause(read, sort, order, anchor, params)
	sql = (
		f"SET STATEMENT max_statement_time = %(key_list_seconds)s FOR {lists._project(query)}{seek} "
		f"ORDER BY {read.ordered(sort, order)} LIMIT %(key_list_limit)s"
	)

	with frappe.db.unbuffered_cursor():
		yield frappe.db.sql(sql, params, as_dict=True, as_iterator=True)


def _sort_fields(read, sort):
	day = read.day_field
	if sort == "date":
		rank = f"({day} IS NULL OR {day} = %(undated)s)"
		return (rank, f"CASE WHEN {rank} THEN NULL ELSE {day} END")
	if sort == "outstanding":
		return ("updating", "ABS(list_rows.open_company)")
	if sort == "party":
		return ("party_name", "party")
	return ()


def position(read, sort, row):
	from jarvis.payment_calendar.v2 import lists

	match sort:
		case "date":
			day = row[read.day_field]
			undated = day is None or day == UNDATED
			values = (int(undated), None if undated else lists._stable(day))
		case "outstanding":
			amount = row["open_company"]
			values = (
				int(row["updating"]),
				format(dec(amount).copy_abs(), "f") if amount is not None else None,
			)
		case "party":
			values = (row["party_name"], row["party"])
		case _:
			values = ()
	return [*values, *(row[field] for field in ("voucher_no", "term_idx", "row_id", "voucher_type"))]


def seek_clause(read, sort, order, anchor, params, *, reverse=False):
	if anchor is None:
		return ""
	fields = (*_sort_fields(read, sort), "voucher_no", "term_idx", "row_id", "voucher_type")
	sort_columns = len(fields) - 4
	prefix = []
	branches = []
	for i, (expression, value) in enumerate(zip(fields, anchor, strict=True)):
		desc = order == "desc" and i < sort_columns and (sort == "party" or i == 1)
		desc = desc != reverse
		param = f"key_list_after_{i}"
		params[param] = value
		bound = f"%({param})s"
		if sort == "outstanding" and i == 1:
			bound = f"CAST({bound} AS DECIMAL(65,30))"
		if value is None:
			comparison = None if desc else f"{expression} IS NOT NULL"
		elif desc:
			comparison = f"({expression} < {bound} OR {expression} IS NULL)"
		else:
			comparison = f"{expression} > {bound}"
		if comparison:
			branches.append("(" + " AND ".join([*prefix, comparison]) + ")")
		prefix.append(f"{expression} <=> {bound}")
	return " WHERE " + " OR ".join(branches)


def _totals(data):
	return ListTotals(data["count"], *(dec(amount) for amount in data["amounts"]), frozenset(data["types"]))


def _encode(data, records):
	header = _canonical_json(data)
	return f"{len(header):08x}".encode() + header + records


def _store(company, target, final, checkpoint, lease, token, value):
	return frappe.cache.eval(
		_STORE,
		6,
		*book_cache._budget_keys(company, target),
		lease,
		final,
		checkpoint,
		*book_cache._budget_args(company),
		token,
		value,
		constants.BOOK_KEY_TTL_S,
	)
