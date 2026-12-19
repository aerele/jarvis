"""Renew a Redis lease or claim it again after it expires."""

from collections.abc import Sequence

import frappe

HOLD = """
local owner = redis.call('GET', KEYS[1])
if owner == ARGV[1] then
	return redis.call('EXPIRE', KEYS[1], ARGV[2])
end
if not owner and redis.call('SET', KEYS[1], ARGV[1], 'NX', 'EX', ARGV[2]) then
	return 1
end
return 0
"""

_HOLD_ANY = """
local free = nil
for index, key in ipairs(KEYS) do
	local owner = redis.call('GET', key)
	if owner == ARGV[1] then
		redis.call('EXPIRE', key, ARGV[2])
		return index
	end
	if not owner and not free then
		free = index
	end
end
if free and redis.call('SET', KEYS[free], ARGV[1], 'NX', 'EX', ARGV[2]) then
	return free
end
return nil
"""


def hold(key: str | bytes, token: str, ttl: int) -> bool:
	return bool(frappe.cache.eval(HOLD, 1, key, token, ttl))


def hold_any(keys: Sequence[str | bytes], token: str, ttl: int) -> str | bytes | None:
	"""Renew the owned slot first, or take the first free slot."""
	index = frappe.cache.eval(_HOLD_ANY, len(keys), *keys, token, ttl)
	return keys[index - 1] if index is not None else None
