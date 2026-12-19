"""Test helper for the open-item index: run a test on one Frappe major only, and record that it did.

`@major_only("16", pair="test_other")` skips the test on every other major. `pair` is None, the name of the
test that covers the other major, or "single:<reason>" for a test that has no counterpart. The static guard in
`test_pcal_v2_guard.py` reads the decorators with `ast`: it fails a bare skip anywhere else, a `pair` that names
no test for the other major, and a test pinned to both majors.

This is the only module of the suite that may skip a test.
"""

import unittest
from typing import NamedTuple

import frappe

MAJORS = ("15", "16")
SINGLE_PREFIX = "single:"


class Registered(NamedTuple):
	module: str
	func: str
	major: str
	pair: str | None


# Filled when a decorator runs, on every major, so a run can list what it left out.
REGISTRY: list[Registered] = []


def current_major() -> str:
	"""The installed Frappe major as a string, for example "16"."""
	return str(frappe.__version__).split(".", 1)[0]


def _check(major: str, pair: str | None) -> None:
	if major not in MAJORS:
		raise ValueError(f"major_only: major must be one of {MAJORS}, not {major!r}")
	if pair is None:
		return
	if not isinstance(pair, str) or not pair.strip():
		raise ValueError("major_only: pair must be None, a test name or 'single:<reason>'")
	if pair.startswith(SINGLE_PREFIX) and not pair[len(SINGLE_PREFIX) :].strip():
		raise ValueError("major_only: 'single:' needs a reason")


def major_only(major: str, pair: str | None = None):
	"""Decorator: run the test only on Frappe `major`; skip it, with the reason, on any other major."""
	_check(major, pair)

	def decorate(func):
		REGISTRY.append(Registered(func.__module__, func.__name__, major, pair))
		if current_major() == major:
			return func
		return unittest.skip(f"Frappe v{major} only")(func)

	return decorate
