"""Store snapshot-scoped book sums and enforce the shared company cache budget."""

import json
from dataclasses import dataclass
from datetime import date, datetime, timedelta

import frappe
from redis.exceptions import RedisError

from jarvis.payment_calendar.open_index import book_month
from jarvis.payment_calendar.open_index.keys import key as company_key
from jarvis.payment_calendar.v2 import constants, formats, keys, snapshot
from jarvis.payment_calendar.v2.money import dec
from jarvis.payment_calendar.v2.month_book import BookSums

# The first-fill script compares fixed-width integers as strings to keep each microsecond exact.
_STAMP_WIDTH = 18
_MICROSECOND = timedelta(microseconds=1)
_EPOCH = datetime.min

# KEYS: data, company LRU, company sizes. ARGV: company prefix (with separator), byte limit.
_BUDGET = """
local function forget(key)
	local size = redis.call('HGET', KEYS[3], key)
	if size then
		redis.call('HINCRBY', KEYS[3], 'total', -tonumber(size))
		redis.call('HDEL', KEYS[3], key)
	end
	redis.call('ZREM', KEYS[2], key)
end

local function touch(size)
	local key = KEYS[1]
	local ttl = redis.call('PTTL', key)
	if ttl == -2 then
		forget(key)
		return
	end
	if size > tonumber(ARGV[2]) then
		redis.call('DEL', key)
		forget(key)
		return
	end
	-- Redis may evict one metadata key before its companion.
	local metadata = redis.call('EXISTS', KEYS[2], KEYS[3])
	if metadata == 1 then
		redis.call('DEL', KEYS[2], KEYS[3])
		metadata = 0
	end
	local previous = redis.call('HGET', KEYS[3], key) or 0
	local total = redis.call('HINCRBY', KEYS[3], 'total', size - tonumber(previous))
	redis.call('HSET', KEYS[3], key, size)
	local last = redis.call('ZREVRANGE', KEYS[2], 0, 0, 'WITHSCORES')
	redis.call('ZADD', KEYS[2], (tonumber(last[2]) or 0) + 1, key)
	while total > tonumber(ARGV[2]) do
		local oldest = redis.call('ZRANGE', KEYS[2], 0, 0)[1]
		if string.sub(oldest, 1, #ARGV[1]) == ARGV[1] then
			redis.call('DEL', oldest)
		end
		forget(oldest)
		total = tonumber(redis.call('HGET', KEYS[3], 'total'))
	end
	for i = 2, 3 do
		local current_ttl = redis.call('PTTL', KEYS[i])
		if ttl == -1 then
			redis.call('PERSIST', KEYS[i])
		elseif metadata == 0 or current_ttl >= 0 and ttl > current_ttl then
			redis.call('PEXPIRE', KEYS[i], ttl)
		end
	end
end
"""

_STORE = (
	_BUDGET
	+ """
local generation = ARGV[5]
local previous = redis.call('GET', KEYS[4])
redis.call('SET', KEYS[1], ARGV[3], 'EX', ARGV[4])
if not previous or #generation > #previous or (#generation == #previous and generation > previous) then
	redis.call('SET', KEYS[4], generation, 'EX', ARGV[4])
	if previous then
		local old_key = ARGV[6] .. previous
		redis.call('DEL', old_key)
		forget(old_key)
	end
elseif generation == previous then
	redis.call('EXPIRE', KEYS[4], ARGV[4])
end
touch(#ARGV[3])
"""
)

_STORE_FIRST_FILL = (
	_BUDGET
	+ """
local previous = redis.call('GET', KEYS[1])
local value = ARGV[3]
local width = tonumber(ARGV[5])
if previous and (string.sub(previous, 1, width) > string.sub(value, 1, width) or
		string.sub(previous, width + 1, width * 2) > string.sub(value, width + 1, width * 2)) then
	return
end
redis.call('SET', KEYS[1], value, 'EX', ARGV[4])
touch(#value)
"""
)

_TOUCH = (
	_BUDGET
	+ """
touch(tonumber(ARGV[3]) or redis.call('STRLEN', KEYS[1]))
"""
)


@dataclass(frozen=True)
class BookValue:
	"""Invoice book days from one snapshot. Missing sides have no cached sums."""

	sums: dict[str, dict[date, BookSums]]
	computed_at: datetime
	invoice_wm: datetime | None = None


@dataclass(frozen=True)
class Hit:
	value: BookValue


@dataclass(frozen=True)
class Stale:
	value: BookValue


@dataclass(frozen=True)
class Miss:
	pass


def generation_for(company, snap, month) -> int | None:
	"""Read before book SQL, in the same snapshot. None disables generation storage."""
	if not snap.build_version:
		return None
	name = book_month.book_month_name(company, date.fromisoformat(f"{month}-01"))
	rows = snapshot.select(
		f"SELECT generation FROM `{book_month.TABLE}` WHERE name = %s AND company = %s",
		(name, company),
		conn=snap.conn,
	)
	return int(rows[0].generation or 0) if rows else 0


def lookup(company, snap, token, month, basis) -> Hit | Stale | Miss:
	if not snap.build_version:
		return Miss()
	generation = generation_for(company, snap, month)
	fingerprint = formats.settings_fp(company)
	pointer = keys.pointer_key(company, token, fingerprint, month, basis)
	key = keys.book_key(company, token, fingerprint, month, basis, generation)
	try:
		raw = frappe.cache.get(key)  # nosemgrep: frappe-cache-breaks-multitenancy -- site key from book_key
		if raw is not None:
			return Hit(_read_value(company, key, raw))
		for _ in range(2):
			current = frappe.cache.get(  # nosemgrep: frappe-cache-breaks-multitenancy -- pointer_key is site-prefixed
				pointer,
			)
			if current is None:
				break
			pointed_generation = int(current)
			if pointed_generation > generation:
				break
			key = keys.book_key(company, token, fingerprint, month, basis, pointed_generation)
			raw = frappe.cache.get(  # nosemgrep: frappe-cache-breaks-multitenancy -- book_key adds the site prefix
				key,
			)
			if raw is not None:
				value = _read_value(company, key, raw)
				return Hit(value) if pointed_generation == generation else Stale(value)
	except RedisError:
		pass
	return Miss()


def store(company, token, month, basis, generation, value) -> None:
	"""Publish under the generation read before SQL. None means first fill."""
	if generation is None:
		return
	fingerprint = formats.settings_fp(company)
	key = keys.book_key(company, token, fingerprint, month, basis, generation)
	pointer = keys.pointer_key(company, token, fingerprint, month, basis)
	raw = _encode(value)
	if len(raw) > constants.COMPANY_BUDGET_BYTES:
		return
	try:
		frappe.cache.eval(
			_STORE,
			4,
			*_budget_keys(company, key),
			pointer,
			*_budget_args(company),
			raw,
			constants.BOOK_KEY_TTL_S,
			generation,
			key.removesuffix(str(generation)),
		)
	except RedisError:
		pass


def lookup_first_fill(company, snap, month, basis) -> Hit | Stale | Miss:
	if snap.build_version or not snap.state or not snap.state.building_version:
		return Miss()
	key = keys.first_fill_book_key(company, snap.state.building_version, month, basis)
	try:
		raw = frappe.cache.get(  # nosemgrep: frappe-cache-breaks-multitenancy -- first_fill_book_key is site-prefixed
			key,
		)
		if raw is None:
			return Miss()
		size = 2 * _STAMP_WIDTH
		stamp = _stamp(snap)
		stored_stamp = raw[:_STAMP_WIDTH], raw[_STAMP_WIDTH:size]
		if any(before > after for before, after in zip(stored_stamp, stamp, strict=True)):
			return Miss()
		row = json.loads(raw[size:])
		if row["settings_fp"] != formats.settings_fp(company):
			return Miss()
		value = _decode(row)
		_touch(company, key)
		return Hit(value) if stored_stamp == stamp else Stale(value)
	except RedisError:
		return Miss()


def store_first_fill(company, snap, month, basis, value) -> None:
	if snap.build_version or not snap.state or not snap.state.building_version:
		return
	key = keys.first_fill_book_key(company, snap.state.building_version, month, basis)
	raw = b"".join(_stamp(snap)) + _encode(value, settings_fp=formats.settings_fp(company))
	if len(raw) > constants.COMPANY_BUDGET_BYTES:
		return
	try:
		frappe.cache.eval(
			_STORE_FIRST_FILL,
			3,
			*_budget_keys(company, key),
			*_budget_args(company),
			raw,
			constants.FIRST_FILL_KEY_TTL_S,
			_STAMP_WIDTH,
		)
	except RedisError:
		pass


def touch_budget(company, key, size) -> None:
	"""Count a stored key list in the same byte budget as the books."""
	prefix = _budget_args(company)[0]
	if not key.startswith(prefix.encode() if isinstance(key, bytes) else prefix):
		return
	try:
		_touch(company, key, size)
	except RedisError:
		pass


def _read_value(company, key, raw) -> BookValue:
	value = _decode(json.loads(raw))
	_touch(company, key)
	return value


def _encode(value, **metadata) -> bytes:
	data = {
		"sums": {
			side: {
				day.isoformat(): (sums.count, str(dec(sums.net)), str(dec(sums.grand)), str(dec(sums.total)))
				for day, sums in days.items()
			}
			for side, days in value.sums.items()
		},
		"computed_at": value.computed_at.isoformat(),
		"invoice_wm": value.invoice_wm.isoformat() if value.invoice_wm is not None else None,
		**metadata,
	}
	return json.dumps(data, separators=(",", ":")).encode()


def _decode(data) -> BookValue:
	return BookValue(
		{
			side: {
				date.fromisoformat(day): BookSums(count, dec(net), dec(grand), dec(total))
				for day, (count, net, grand, total) in days.items()
			}
			for side, days in data["sums"].items()
		},
		datetime.fromisoformat(data["computed_at"]),
		datetime.fromisoformat(data["invoice_wm"]) if data["invoice_wm"] is not None else None,
	)


def _stamp(snap) -> tuple[bytes, bytes]:
	return _stamp_part(snap.state.ple_wm), _stamp_part(snap.state.invoice_wm)


def _stamp_part(watermark) -> bytes:
	micros = 0 if watermark is None else (watermark - _EPOCH) // _MICROSECOND + 1
	return f"{micros:0{_STAMP_WIDTH}d}".encode()


def _budget_keys(company, key):
	return key, company_key(company, "budget-lru"), company_key(company, "budget-sizes")


def _budget_args(company):
	return keys.company_prefix(company) + ":", constants.COMPANY_BUDGET_BYTES


def _touch(company, key, size=""):
	frappe.cache.eval(_TOUCH, 3, *_budget_keys(company, key), *_budget_args(company), size)
