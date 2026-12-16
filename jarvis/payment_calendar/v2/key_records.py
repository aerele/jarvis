"""Fixed-width list keys in Redis, with optional compression by block."""

import json
import zlib

from jarvis.payment_calendar.v2 import constants
from jarvis.payment_calendar.v2.errors import CursorStale

FIELDS = ("row_kind", "voucher_type", "voucher_no", "term_idx", "row_id")
RECORDS_PER_BLOCK = 256


def row_key(row):
	return tuple(row[field] for field in FIELDS)


def pack(key):
	width = constants.KEY_RECORD_BYTES
	record = json.dumps(key, separators=(",", ":"), ensure_ascii=False).encode()
	return record.ljust(width, b" ") if len(record) <= width else None


def pack_blocks(keys, *, compressed):
	"""Return packed keys and the byte offsets of compressed blocks, if used."""
	records = bytearray()
	offsets = [0] if compressed else None
	for first in range(0, len(keys), RECORDS_PER_BLOCK):
		block = bytearray()
		for key in keys[first : first + RECORDS_PER_BLOCK]:
			record = pack(key)
			if record is None:
				return None, None
			block.extend(record)
		records.extend(zlib.compress(block) if compressed else block)
		if compressed:
			offsets.append(len(records))
		if len(records) > constants.KEY_LIST_MAX_BYTES:
			return None, None
	return bytes(records), offsets


def unpack(records):
	width = constants.KEY_RECORD_BYTES
	if len(records) % width:
		raise CursorStale
	return [tuple(json.loads(records[i : i + width])) for i in range(0, len(records), width)]


def page(number, size, count, fetch, *, offsets=None):
	"""Fetch only the byte ranges that contain keys for this page."""
	first = (number - 1) * size
	stop = min(first + size, count)
	if first >= stop:
		return []
	width = constants.KEY_RECORD_BYTES
	try:
		if offsets is None:
			records = _range(fetch, first * width, stop * width)
		else:
			first_block = first // RECORDS_PER_BLOCK
			last_block = (stop - 1) // RECORDS_PER_BLOCK
			records = b"".join(
				zlib.decompress(_range(fetch, offsets[i], offsets[i + 1]))
				for i in range(first_block, last_block + 1)
			)
			start = (first % RECORDS_PER_BLOCK) * width
			records = records[start : start + (stop - first) * width]
		if len(records) != (stop - first) * width:
			raise CursorStale
		return unpack(records)
	except (ValueError, TypeError, IndexError, zlib.error):
		raise CursorStale from None


def _range(fetch, start, stop):
	records = fetch(start, stop - 1)
	if records is None or len(records) != stop - start:
		raise CursorStale
	return records
