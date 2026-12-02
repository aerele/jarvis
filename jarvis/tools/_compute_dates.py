"""Dates the compute sandbox's reads return, comparable with ISO date text.

A script compares a record's Date field with text all the time: ``r.due_date < today()``
(``today()`` is text), ``r.posting_date >= '2026-09-01'``. Plain Python refuses that
with a TypeError, and every such failure costs a whole extra model round. So every
Date and Datetime value a read helper hands the script (get_list, get_doc, get_value,
run_report rows) becomes a ``date`` / ``datetime`` here: a subclass that, compared
with ``<, <=, >, >=, ==, !=`` (either operand order) against ISO text (``2026-09-01``,
``2026-09-01 10:30:00``), first turns the text into a date with ``getdate`` (into a
datetime with ``get_datetime``).

Precision follows the more precise side, so no comparison quietly drops a time:

- a date against text with a time (``r.due_date <= now()``) compares as a date and
  time, the date counting as its midnight;
- a date and time against date-only text (``r.creation <= '2026-09-30'``) is ambiguous
  (is the 30th included?) and an ordering refuses it with a TypeError that names both
  fixes (``r.creation.date() <= getdate('2026-09-30')``, or a full time); ``==`` / ``!=``
  answer not-equal, as plain Python always has.

Everything else is the base type's: arithmetic (``date - date``, ``date + timedelta``
stay this type), ``.month`` / ``.strftime``, ``isinstance(x, date)``, sorting, the hash,
``str`` / JSON text and ``repr``. The hash is the date's, so a dict key or set member is
found by an ordinary date but NOT by its text: ``'2026-09-01' in {r.posting_date for r
in rows}`` is False even though ``r.posting_date == '2026-09-01'`` is True (a hash cannot
match both a str and a date); build such sets from ``getdate(x)`` or ``str(x)``. Ordering against text that is not a valid ISO date (``'01-09-2026'``,
``'Paid'``) is refused with a TypeError naming the text, as plain Python refused it, now
saying how to fix it. ``==`` / ``!=`` against such text answer not-equal, as they
always have: Frappe's own code compares the values it is handed with text
(``fallback_value == value`` against ``'0001-01-01'`` when a date is put back into a
filter), so an equality must never raise.
"""

from __future__ import annotations

import datetime as _dt
import functools
import operator
import re

# ISO date, optionally with a time: what getdate / get_datetime read the same on every
# site, whatever its date format setting.
_ISO = re.compile(r"\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?)?", re.ASCII)
# Length of a bare YYYY-MM-DD: anything longer carries a time.
_DATE_ONLY_LEN = 10
# Characters of the offending text an error message quotes.
_QUOTE_CHARS = 60


def _quote(text: str) -> str:
	return repr(text if len(text) <= _QUOTE_CHARS else text[:_QUOTE_CHARS] + "...")


def _refuse(value, text: str):
	kind = "date and time" if isinstance(value, _dt.datetime) else "date"
	raise TypeError(
		f"cannot compare the {kind} {value} with the text {_quote(text)}: it is not a valid date in "
		"YYYY-MM-DD form. Write the date as '2026-09-01' (or '2026-09-01 10:30:00' with a time), "
		"or convert the text first with getdate(x)."
	)


@functools.lru_cache(maxsize=1024)
def _parse(text: str, with_time: bool):
	"""``text`` (ISO) as a date or datetime through Frappe's own helpers; None when it
	is not one (2026-02-30). Cached: a loop compares every row with the same text."""
	from frappe.utils import get_datetime, getdate

	try:
		value = get_datetime(text) if with_time else getdate(text)
	except Exception:
		return None
	return value if isinstance(value, _dt.date) else None


def _refuse_day(value, text: str):
	raise TypeError(
		f"cannot order the date and time {value} against the date-only text {_quote(text)}: it is "
		"unclear whether that whole day is included. Compare dates, e.g. "
		f"value.date() <= getdate({_quote(text)}), or write the full time, e.g. "
		"'2026-09-30 23:59:59'."
	)


def _plain(value):
	"""``value`` as the plain base type, so comparing it never re-enters this module."""
	if isinstance(value, _dt.datetime):
		return _plain_datetime(value)
	return _dt.date(value.year, value.month, value.day)


def _pair(value, other: str, equality: bool):
	"""``(left, right)`` plain values to compare ``value`` with the text ``other`` at the
	more precise side's precision, or NotImplemented (an equality with text that is not
	a comparable date answers unequal, as before). Refuses an ordering it cannot do
	exactly."""
	text = other.strip()
	if _ISO.fullmatch(text):
		has_time = len(text) > _DATE_ONLY_LEN
		if isinstance(value, _dt.datetime):
			if not has_time:
				if equality:
					return NotImplemented
				_refuse_day(value, other)
			parsed = _parse(text, True)
			if parsed is not None:
				return _plain(value), parsed
		else:
			parsed = _parse(text, has_time)
			if parsed is not None:
				left = _dt.datetime(value.year, value.month, value.day) if has_time else _plain(value)
				return left, parsed
	if equality:
		return NotImplemented
	_refuse(value, other)


class _TextCompare:
	"""The six comparisons, with ISO text on the other side turned into a date first."""

	__slots__ = ()

	def _text(self, other: str, op, equality: bool = False):
		pair = _pair(self, other, equality)
		return NotImplemented if pair is NotImplemented else op(*pair)

	def __lt__(self, other):
		return self._text(other, operator.lt) if isinstance(other, str) else super().__lt__(other)

	def __le__(self, other):
		return self._text(other, operator.le) if isinstance(other, str) else super().__le__(other)

	def __gt__(self, other):
		return self._text(other, operator.gt) if isinstance(other, str) else super().__gt__(other)

	def __ge__(self, other):
		return self._text(other, operator.ge) if isinstance(other, str) else super().__ge__(other)

	def __eq__(self, other):
		return self._text(other, operator.eq, True) if isinstance(other, str) else super().__eq__(other)

	def __ne__(self, other):
		return self._text(other, operator.ne, True) if isinstance(other, str) else super().__ne__(other)


class date(_TextCompare, _dt.date):
	"""A ``datetime.date`` that also compares with ISO date text (see the module)."""

	__slots__ = ()
	# Defining __eq__ drops the inherited hash: keep the base type's.
	__hash__ = _dt.date.__hash__

	def __repr__(self):
		return repr(_dt.date(self.year, self.month, self.day))


class datetime(_TextCompare, _dt.datetime):
	"""A ``datetime.datetime`` that also compares with ISO date / date-time text."""

	__slots__ = ()
	__hash__ = _dt.datetime.__hash__

	def __repr__(self):
		return repr(_plain_datetime(self))

	def date(self):
		return date(self.year, self.month, self.day)


def _plain_datetime(value: _dt.datetime, cls: type = _dt.datetime) -> _dt.datetime:
	return cls(
		value.year,
		value.month,
		value.day,
		value.hour,
		value.minute,
		value.second,
		value.microsecond,
		value.tzinfo,
		fold=value.fold,
	)


TYPES = frozenset({date, datetime})
_PLAIN = frozenset({_dt.date, _dt.datetime})


def comparable(value):
	"""``value`` as this module's date / datetime when it is a plain one; else as it is."""
	t = type(value)
	if t is _dt.date:
		return date(value.year, value.month, value.day)
	if t is _dt.datetime:
		return _plain_datetime(value, datetime)
	return value


def convert_row(row: dict) -> None:
	"""The plain dates and datetimes among ``row``'s values made comparable, in place. A
	row without any (most columns are text and numbers) is recognised in C."""
	# nosemgrep: frappe-no-functional-code -- map runs the type check in C, once per row of up to 100k
	if _PLAIN.isdisjoint(map(type, row.values())):
		return
	for key, value in row.items():
		if type(value) in _PLAIN:
			dict.__setitem__(row, key, comparable(value))
