"""The one grammar of a run-time date placeholder (``{{today}}``, ``{{today-7}}``, ``{{week_start}}``).

Pure Python, no Frappe: the step placeholder check (``steps/placeholders.py``), the stack lint
(``stacks/lint.py``) and the template strip (``site_templates/strip.py``) all ask this module, so
the three agree on what a date is.
"""

from __future__ import annotations

import re

TODAY = "today"
WEEK_START = "week_start"
MONTH_START = "month_start"
MAX_DAYS = 3650
# ``today-7`` or ``today+30``: a whole number of days, no spaces, no leading zero.
DATE_SHIFT_RE = re.compile(r"today([+-])(0|[1-9][0-9]{0,3})\Z")
# A name that LOOKS like a date form (a scope, then a sign, then anything but braces), so a wrong
# form is refused with the date sentence instead of staying plain text. One greedy class and no
# nested quantifier: the match is linear in the text. The name is stripped by the caller.
DATE_LIKE = r"(?:today|week_start|month_start)\s*[+-][^{}]*"
_DATE_LIKE_RE = re.compile(DATE_LIKE + r"\Z")


def is_date(name: str) -> bool:
	"""True for a run-time date: ``today``, ``today-N``, ``today+N`` (N 0 to 3650), ``week_start``,
	``month_start``. Nothing else, no spaces."""
	if name in (TODAY, WEEK_START, MONTH_START):
		return True
	match = DATE_SHIFT_RE.match(name)
	return bool(match) and int(match.group(2)) <= MAX_DAYS


def date_like(name: str) -> bool:
	"""True for a name that tries to be a date form: ``today - 7``, ``today-9999``,
	``week_start+1``. ``today_total`` and ``todays`` are not date forms: they are unknown names."""
	return bool(_DATE_LIKE_RE.match(name))
