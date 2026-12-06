"""A schedule (a five field cron text) in plain words, for cards and the routine list.

One helper: ``words(cron, tz, own_tz, hour12)`` gives ``(text, custom)``. ``custom`` is True
when the text could not be said, and then ``text`` is "On a custom schedule" (the raw cron text
belongs on a smaller second line). This is the only copy of the words: the server sends them
with every routine (``trigger.when``) and the frontend shows them as they are
(``frontend/src/lib/agentRoutineWhen.js`` keeps no table of its own).

The time zone is named only when it is not the person's own. The clock is 12-hour unless the
site's time format is the short 24-hour one ("HH:mm"); Frappe's default "HH:mm:ss" is a default
nobody chose, so it does not switch the routine words to 24-hour.
"""

from __future__ import annotations

import re
from datetime import datetime
from zoneinfo import ZoneInfo

import frappe

CUSTOM = "On a custom schedule"
DAYS = ("Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday")
_NUMBER = re.compile(r"\d{1,2}")
_DAY_LIST = re.compile(r"[0-7](,[0-7])+")
_STEP = re.compile(r"\*/(\d{1,2})")
# Names that are the same clock under two spellings.
_SAME_ZONE = {"Asia/Calcutta": "Asia/Kolkata"}


def words(cron, tz=None, own_tz=None, hour12: bool = True) -> tuple[str, bool]:
	"""``(plain words, custom)`` for ``cron``. ``tz`` is the routine's zone, ``own_tz`` the person's."""
	fields = str(cron or "").split()
	text = _describe(fields, hour12) if len(fields) == 5 else None
	if not text:
		return CUSTOM, True
	if _clock_based(fields) and tz and own_tz and not same_zone(tz, own_tz):
		text += f" ({tz})"
	return text, False


def own_timezone() -> str:
	"""The person's own zone (the site's, as every Frappe user clock reads it)."""
	from frappe.utils import get_system_timezone

	return get_system_timezone()


def hour12_for_site() -> bool:
	return _site_time_format() != "HH:mm"


def _site_time_format():
	return frappe.db.get_single_value("System Settings", "time_format")


def plain(cron, tz=None) -> tuple[str, bool]:
	"""``words`` for the person in this request: their zone and the site's clock."""
	return words(cron, tz=tz, own_tz=own_timezone(), hour12=hour12_for_site())


def clock(hour: int, minute: int, hour12: bool = True) -> str:
	if not hour12:
		return f"{hour:02d}:{minute:02d}"
	return f"{hour % 12 or 12}:{minute:02d} {'AM' if hour < 12 else 'PM'}"


def _describe(f: list[str], hour12: bool) -> str | None:
	minute, hour, dom, month, dow = f
	every = ("*", "*", "*")
	if f == ["*"] * 5:
		return "Every minute"
	step = _STEP.fullmatch(minute)
	if step and f[1:] == ["*"] * 4:
		n = int(step.group(1))
		return f"Every {n} minutes" if 2 <= n <= 59 else None
	if not _in_range(minute, 59):
		return None
	if hour == "*" and f[2:] == list(every) and minute == "0":
		return "Every hour"
	step = _STEP.fullmatch(hour)
	if step and minute == "0" and f[2:] == list(every):
		n = int(step.group(1))
		return f"Every {n} hours" if 2 <= n <= 23 else None
	if not _in_range(hour, 23):
		return None
	at = clock(int(hour), int(minute), hour12)
	if month != "*":
		return None
	if dom == "*":
		if dow == "*":
			return f"Every day at {at}"
		if dow == "1-5":
			return f"Every weekday at {at}"
		if _in_range(dow, 7):
			return f"Every {DAYS[int(dow) % 7]} at {at}"
		if _DAY_LIST.fullmatch(dow):
			names = [DAYS[int(d) % 7] for d in dow.split(",")]
			if len(set(names)) == len(names):
				return f"Every {', '.join(names[:-1])} and {names[-1]} at {at}"
		return None
	if dow == "*" and _in_range(dom, 31) and int(dom) >= 1:
		return f"On the {_ordinal(int(dom))} of every month at {at}"
	return None


def _in_range(field: str, top: int) -> bool:
	return bool(_NUMBER.fullmatch(field)) and int(field) <= top


def _ordinal(n: int) -> str:
	if 10 < n % 100 < 14:
		return f"{n}th"
	return f"{n}{({1: 'st', 2: 'nd', 3: 'rd'}).get(n % 10, 'th')}"


def _clock_based(fields: list[str]) -> bool:
	"""Whether the text names a time of day (a zone matters only then)."""
	return _NUMBER.fullmatch(fields[1]) is not None


def same_zone(a: str, b: str) -> bool:
	a, b = _SAME_ZONE.get(a, a), _SAME_ZONE.get(b, b)
	if a == b:
		return True
	try:
		return datetime.now(ZoneInfo(a)).utcoffset() == datetime.now(ZoneInfo(b)).utcoffset()
	except Exception:
		return False
