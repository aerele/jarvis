"""Versions and version ranges of stacks (design 2b, 2e). Pure Python, no Frappe.

A version is ``MAJOR.MINOR.PATCH`` (three whole numbers). A range is one or more
comparators joined by spaces or commas, all of which must hold: ``>=1.0 <2``, ``^1.2``,
``~1.2.3``, ``=1.0.0``, ``1.0.0``. A short version (``1`` or ``1.2``) reads as ``1.0.0``
or ``1.2.0``. ``^1.2`` is ``>=1.2.0 <2.0.0`` (``^0.3`` is ``>=0.3.0 <0.4.0``); ``~1.2`` is
``>=1.2.0 <1.3.0``.
"""

from __future__ import annotations

import re

VERSION_RE = re.compile(r"^(0|[1-9]\d{0,5})\.(0|[1-9]\d{0,5})\.(0|[1-9]\d{0,5})$")
_PART_RE = re.compile(r"^(0|[1-9]\d{0,5})(?:\.(0|[1-9]\d{0,5}))?(?:\.(0|[1-9]\d{0,5}))?$")
_COMPARATOR_RE = re.compile(r"^(\^|~|>=|<=|>|<|=)?(.+)$")
LEVELS = ("major", "minor", "patch")
FIRST = "1.0.0"

Version = tuple[int, int, int]


def parse(text) -> Version | None:
	"""``(major, minor, patch)`` of a full version, or None."""
	match = VERSION_RE.match(text) if isinstance(text, str) else None
	return tuple(int(p) for p in match.groups()) if match else None  # type: ignore[return-value]


def is_version(text) -> bool:
	return parse(text) is not None


def text(version: Version) -> str:
	return ".".join(str(p) for p in version)


def bump(current: str | None, level: str = "minor") -> str:
	"""The next version after ``current`` (``FIRST`` when there is none yet)."""
	parsed = parse(current) if current else None
	if parsed is None:
		return FIRST
	major, minor, patch = parsed
	if level == "major":
		return text((major + 1, 0, 0))
	if level == "patch":
		return text((major, minor, patch + 1))
	return text((major, minor + 1, 0))


def _short(part: str) -> tuple[Version, int] | None:
	"""A version that may leave out minor and patch, and how many parts it gave."""
	match = _PART_RE.match(part)
	if not match:
		return None
	given = [g for g in match.groups() if g is not None]
	nums = [int(g) for g in given] + [0] * (3 - len(given))
	return (nums[0], nums[1], nums[2]), len(given)


def comparators(spec) -> list[tuple[str, Version]] | None:
	"""The range as ``[(op, version)]`` with ops ``>=``, ``>``, ``<=``, ``<``, ``=``, or None
	when it does not parse."""
	if not isinstance(spec, str) or not spec.strip():
		return None
	out: list[tuple[str, Version]] = []
	for token in re.split(r"[\s,]+", spec.strip()):
		match = _COMPARATOR_RE.match(token)
		short = _short(match.group(2)) if match else None
		if short is None:
			return None
		op, (version, count) = match.group(1) or "=", short
		if op == "^":
			upper = (version[0] + 1, 0, 0) if version[0] else (0, version[1] + 1, 0)
			out += [(">=", version), ("<", upper)]
		elif op == "~":
			upper = (version[0], version[1] + 1, 0) if count > 1 else (version[0] + 1, 0, 0)
			out += [(">=", version), ("<", upper)]
		else:
			out.append((op, version))
	return out


def is_range(spec) -> bool:
	return comparators(spec) is not None


def satisfies(version: str, spec: str) -> bool:
	"""True when ``version`` is inside the range ``spec``. False for anything that does not parse."""
	parsed, parts = parse(version), comparators(spec)
	if parsed is None or parts is None:
		return False
	checks = {
		">=": lambda v: parsed >= v,
		">": lambda v: parsed > v,
		"<=": lambda v: parsed <= v,
		"<": lambda v: parsed < v,
		"=": lambda v: parsed == v,
	}
	return all(checks[op](v) for op, v in parts)


def lowest(spec: str) -> Version | None:
	"""The lowest version the range lets in (``0.0.0`` when it has no lower bound), or None
	when it does not parse. Used by L9: a calculation must exist in every version allowed."""
	parts = comparators(spec)
	if parts is None:
		return None
	low: Version = (0, 0, 0)
	for op, v in parts:
		if op in (">=", "="):
			low = max(low, v)
		elif op == ">":
			low = max(low, (v[0], v[1], v[2] + 1))
	return low
