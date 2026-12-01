"""Dates the compute sandbox's reads return, comparable with ISO date text.

A script compares a record's Date field with text all the time: ``r.due_date < today()``
(``today()`` is text), ``r.posting_date >= '2026-09-01'``. Plain Python refuses that
with a TypeError, and every such failure costs a whole extra model round. So every
Date and Datetime value a read helper hands the script (get_list, get_doc, get_value,
run_report rows) becomes a ``date`` / ``datetime`` here: a subclass that, compared
with ``<, <=, >, >=, ==, !=`` (either operand order) against ISO text (``2026-09-01``,
``2026-09-01 10:30:00``), first turns the text into a date with ``getdate`` (into a
datetime with ``get_datetime``).

Everything else is the base type's: arithmetic (``date - date``, ``date + timedelta``
stay this type), ``.month`` / ``.strftime``, ``isinstance(x, date)``, sorting, the hash
(a dict key or set member is found by an ordinary date), ``str`` / JSON text and
``repr``. Ordering against text that is not a valid ISO date (``'01-09-2026'``,
``'Paid'``) is refused with a TypeError naming the text, as plain Python refused it, now
saying how to fix it. ``==`` / ``!=`` against such text answer not-equal, as they
always have: Frappe's own code compares the values it is handed with text
(``fallback_value == value`` against ``'0001-01-01'`` when a date is put back into a
filter), so an equality must never raise.
"""

from __future__ import annotations

import datetime as _dt
import functools
import re

# ISO date, optionally with a time: what getdate / get_datetime read the same on every
# site, whatever its date format setting.
_ISO = re.compile(r"\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?)?")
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


def _coerce(value, other, equality: bool):
	"""``other`` ready to compare with ``value``: ISO text becomes a date (a datetime when
	``value`` is one); other text is NotImplemented for an equality (unequal, as before)
	and refused for an ordering; anything that is not text is returned as it is."""
	if not isinstance(other, str):
		return other
	text = other.strip()
	if _ISO.fullmatch(text):
		parsed = _parse(text, isinstance(value, _dt.datetime))
		if parsed is not None:
			return parsed
	if equality:
		return NotImplemented
	_refuse(value, other)


class _TextCompare:
	"""The six comparisons, with ISO text on the other side turned into a date first."""

	__slots__ = ()

	def _other(self, other, equality: bool = False):
		return _coerce(self, other, equality)

	def __lt__(self, other):
		return super().__lt__(self._other(other))

	def __le__(self, other):
		return super().__le__(self._other(other))

	def __gt__(self, other):
		return super().__gt__(self._other(other))

	def __ge__(self, other):
		return super().__ge__(self._other(other))

	def __eq__(self, other):
		other = self._other(other, equality=True)
		return NotImplemented if other is NotImplemented else super().__eq__(other)

	def __ne__(self, other):
		other = self._other(other, equality=True)
		return NotImplemented if other is NotImplemented else super().__ne__(other)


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
