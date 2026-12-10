"""Read the shared Payment Calendar v2 contract fixtures."""

import json
import re
from copy import deepcopy
from pathlib import Path

from jarvis.payment_calendar.v2.constants import EXPORT_FILE_RE, EXPORT_ID_RE

_FIXTURE_PATH = Path(__file__).resolve().parents[2] / "frontend/src/api/paymentCalendarV2Fixtures.json"
_CURSOR_FIELDS = {"cursor", "next_cursor", "prev_cursor"}


def load() -> dict:
	return json.loads(_FIXTURE_PATH.read_text(encoding="utf-8"))


def resolve(fid) -> dict:
	return _resolve(load(), fid)


def normalize(payload):
	"""Copy the payload and replace the variable tokens used in fixture comparisons."""
	if isinstance(payload, list):
		return [normalize(value) for value in payload]
	if isinstance(payload, dict):
		return {key: _normalize_field(key, value) for key, value in payload.items()}
	return payload


def _resolve(fixtures, fid):
	fixture = fixtures[fid]
	if "$base" not in fixture:
		return deepcopy(fixture)

	result = _resolve(fixtures, fixture["$base"])
	_merge(result, fixture.get("$merge", {}))
	for path, value in fixture.get("$set", {}).items():
		_set_path(result, path, value)
	for key, patch in fixture.get("$map", {}).items():
		for row in result["data"][key]:
			_merge(row, patch)
	return result


def _merge(target, patch):
	for key, value in patch.items():
		if isinstance(value, dict) and isinstance(target.get(key), dict):
			_merge(target[key], value)
		else:
			target[key] = deepcopy(value)


def _set_path(target, path, value):
	*parts, key = path.split(".")
	for part in parts:
		target = target[int(part) if isinstance(target, list) else part]
	target[int(key) if isinstance(target, list) else key] = deepcopy(value)


def _normalize_field(key, value):
	if key in _CURSOR_FIELDS and isinstance(value, str):
		return "<cursor>"
	if key == "export_id":
		if not isinstance(value, str) or re.fullmatch(EXPORT_ID_RE, value) is None:
			raise ValueError("Invalid export_id")
		return "<export_id>"
	if key == "file_url" and value is not None:
		if not isinstance(value, str):
			raise ValueError("Invalid file_url")
		prefix, separator, filename = value.rpartition("/")
		if re.fullmatch(EXPORT_FILE_RE, filename) is None:
			raise ValueError("Invalid file_url")
		return f"{prefix}{separator}<file>"
	return normalize(value)
