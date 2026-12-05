"""A routine title that sounds like an ERP report (owner's live test, 2026-12-01).

The person said "run the Daily Item Stock Balance Report now", and the agent looked for an ERP
report of that name instead of its own routine. When a report tool is given a name that is no
report, and that name matches one of this person's routines on this agent, the refusal says so
and points at the routine action. The reverse: a routine action given a name that is no routine
but is a report the person may read says "run the report".

Both are only hints on a call that was failing anyway. Any doubt (not the agent's own chat, a
read that fails) keeps the old refusal.
"""

from __future__ import annotations

import re

import frappe

from jarvis.exceptions import InvalidArgumentError, RoutineNotReportError

ROUTINE = "Jarvis Routine"
MAX_NAMED = 3
MIN_CONTAINED = 6
MAX_TITLE = 80
SPARE_WORDS = ("report", "routine")
IS_ROUTINE = 'That is one of your routines, not an ERP report: "{0}". Run it with your routine action.'
ARE_ROUTINES = 'Those are your routines, not ERP reports: "{0}". Run one with your routine action.'
IS_REPORT = "That is an ERP report, not a routine. Run the report."


def unknown_report(report_name: str) -> InvalidArgumentError:
	"""The error for a report name that does not exist: the routine hint when it fits, the
	old ``unknown Report`` otherwise."""
	try:
		titles = matching_titles(report_name)
	except Exception:
		titles = []
	if not titles:
		return InvalidArgumentError(f"unknown Report: {report_name}")
	return RoutineNotReportError(_hint(titles))


def matching_titles(name: str) -> list[str]:
	"""Up to ``MAX_NAMED`` titles of this person's routines on this agent that match ``name``
	(best match first), in an agent's interactive chat only; none anywhere else."""
	from jarvis.agents import self_routines

	try:
		agent, user = self_routines.chat_scope()
	except Exception:
		return []
	# system context: the filter on agent and routine_owner is the row rule
	titles = frappe.db.get_values(ROUTINE, {"agent": agent, "routine_owner": user}, "title", order_by="title")
	scored = [(score(name, t[0]), t[0]) for t in titles if t and t[0]]
	return [title for s, title in sorted((x for x in scored if x[0]), key=lambda x: x[0])][:MAX_NAMED]


def score(name: str, title: str) -> int:
	"""0 for no match; 1 exact (ignoring case and punctuation), 2 the same without a trailing
	"report" or "routine", 3 one contains the other (the shorter one at least ``MIN_CONTAINED``
	characters, on word boundaries). A lower number is a better match, so callers sort on it
	after dropping 0 (``matching_titles`` keeps only the matches)."""
	a, b = _words(name), _words(title)
	if not a or not b:
		return 0
	if a == b:
		return 1
	if _core(a) == _core(b):
		return 2
	short, long_ = sorted((_core(a), _core(b)), key=len)
	if len(" ".join(short)) >= MIN_CONTAINED and _contains(long_, short):
		return 3
	return 0


def routine_hint_for_report(ref: str) -> str | None:
	"""``IS_REPORT`` when ``ref`` is a report the person may read, else None."""
	try:
		if frappe.db.exists("Report", ref) and frappe.has_permission("Report", "read", ref):
			return IS_REPORT
	except Exception:
		return None
	return None


def _words(text: str) -> list[str]:
	return re.findall(r"\w+", str(text or "").casefold())


def _core(words: list[str]) -> list[str]:
	return words[:-1] if len(words) > 1 and words[-1] in SPARE_WORDS else words


def _contains(long_: list[str], short: list[str]) -> bool:
	n = len(short)
	return any(long_[i : i + n] == short for i in range(len(long_) - n + 1))


def _hint(titles: list[str]) -> str:
	shown = [" ".join(t.split())[:MAX_TITLE].replace('"', "'") for t in titles]
	if len(shown) == 1:
		return IS_ROUTINE.format(shown[0])
	return ARE_ROUTINES.format('", "'.join(shown))
