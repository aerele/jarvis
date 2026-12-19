"""Two code checks on a whole run (BASE-10: base checks C2 and C4; C1 is ``steps/readback.py``).

Pure Python, no Frappe import at the top (the sentences are made by the callers), so the rules can
be read and tried on their own. The wording lives in the callers: ``steps/plan.py`` (C2) and
``steps/flow.py`` / ``run_reply.py`` (C4).

C2, no duplicate create in a run. Two planned creates of the same record type are the SAME when:

* both set the same values: every field, child rows included, after trimming and folding the
  case of text, reading ``1``, ``1.0`` and ``1.00`` as one number and leaving out empty values; or
* they are upserts that would create a record with the same ``key`` (the fields the upsert looks
  the record up by).

Conservative on purpose: a record set aside by mistake is a lost record, so a different date, a
different row order or one other field makes two creates different, and the title or the naming
field of a record type alone never makes them the same (two orders of one customer are normal).
A value that a later step fills with the record an earlier write made (``from_write`` slot) is
the same for two items only when the items are the same item (``i``): two items that share a
literal slot name are not the same record.

C4, numbers in a run report come from the data. The text a think step wrote for the person (the
body of ``notify.owner``, or the last step's text when the run has no ``notify.owner``) is read for
numbers. A number must be in the data the run read: the output of any earlier step (the web call's
or app message's ``context`` too) other than the step that wrote the text, as a number or inside a
text, or be the length of a list of that data (a count of the items). Anything else is a number the
model made up or worked out. Reading rules:

* commas and decimals are normalised (``1,25,000.50`` and ``125000.5`` are one number) and a
  number is found when it is within half a paisa of a number of the data, or is a number of the
  data rounded to a whole number, one or two decimals;
* left out: dates and times (``2026-12-07``, ``12/07/2026``, ``7 Dec``, ``Dec 2026``, ``10:30``),
  ordinals (``3rd``), list numbers at the start of a line (``1.``, ``2)``), digits inside a name
  or code (``INV-0023``, ``Q3``), and a number of one or two digits that is also in the think
  step's own prompt;
* a count or a total the model worked out itself is NOT in the data and is listed: the check
  does no arithmetic. That is the price of never trusting a number the model made.

The report is never blocked: it is sent with one plain line "Check these numbers: X, Y (not found
in the data)". Run reports only; the chat is not checked (G9).
"""

from __future__ import annotations

import bisect
import json
import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

# --- C2 -------------------------------------------------------------------------------------

SLOT = "from_write"  # the key of a chained value (``steps.plan.SLOT``)


def same_create(seen: dict, entry: dict) -> dict | None:
	"""The earlier planned create that ``entry`` repeats, else None. ``seen`` is the caller's
	record of the creates it kept (``remember``). Only ``create_doc`` entries are compared."""
	for key in identities(entry):
		if key in seen:
			return seen[key]
	return None


def remember(seen: dict, entry: dict) -> None:
	"""Keep ``entry`` as a kept create, so a later one that repeats it is found."""
	for key in identities(entry):
		seen.setdefault(key, entry)


def identities(entry: dict) -> list[tuple]:
	"""What makes ``entry`` the same record as another: ``[]`` when it is not a create."""
	if entry.get("tool") != "create_doc":
		return []
	args = entry.get("args") if isinstance(entry.get("args"), dict) else {}
	doctype = args.get("doctype")
	values = args.get("values")
	if not isinstance(doctype, str) or not isinstance(values, dict):
		return []
	keys = []
	if isinstance(entry.get("key"), dict) and entry["key"]:
		keys.append(("key", doctype.casefold(), _norm(entry["key"])))
	# A value that is filled just before the write names the record made for ITS item: the same
	# slot of two items is two records, so the item joins the identity.
	own = entry.get("i") if _has_slot(values) else None
	keys.append(("values", doctype.casefold(), own, _norm(values)))
	return keys


def _has_slot(node) -> bool:
	if isinstance(node, dict):
		return SLOT in node or any(_has_slot(v) for v in node.values())
	if isinstance(node, list):
		return any(_has_slot(v) for v in node)
	return False


def _norm(value):
	"""A hashable form that is equal for values a person would call the same."""
	if isinstance(value, bool):
		return ("b", value)
	if isinstance(value, int | float | Decimal):
		try:
			return ("n", format(Decimal(str(value)).normalize(), "f"))
		except InvalidOperation:
			return ("s", str(value))
	if isinstance(value, str):
		return ("s", " ".join(value.split()).casefold())
	if isinstance(value, dict):
		pairs = ((str(k), _norm(v)) for k, v in value.items())
		return ("d", tuple(sorted((k, v) for k, v in pairs if v not in (("s", ""), ("z", None)))))
	if isinstance(value, list | tuple):
		return ("l", tuple(_norm(v) for v in value))
	return ("z", None)


# --- C4 -------------------------------------------------------------------------------------

MAX_SHOWN = 8
# A number of the text: digits with thousands commas (1,234 and 1,25,000) and a decimal part. Not
# glued to a word, a dot, a comma or a hyphen before it ("INV-0023", "Q3", "v2.1" are not numbers).
_NUMBER_RE = re.compile(r"(?<![\w.,-])-?\d+(?:,\d{2,3})*(?:\.\d+)?")
_MONTH = (
	r"(?:january|february|march|april|may|june|july|august|september|october|november|december"
	r"|jan|feb|mar|apr|jun|jul|aug|sept|sep|oct|nov|dec)"
)
_YEAR = r"(?:,?\s+\d{4})?"
_NOISE = re.compile(
	"|".join(
		(
			r"\b\d{4}-\d{1,2}-\d{1,2}\b",
			r"\b\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}\b",
			rf"\b\d{{1,2}}(?:st|nd|rd|th)?\s+(?:of\s+)?{_MONTH}\b\.?{_YEAR}",
			rf"\b{_MONTH}\b\.?\s+\d{{1,2}}(?:st|nd|rd|th)?\b{_YEAR}",
			rf"\b{_MONTH}\b\.?,?\s+\d{{4}}\b",
			r"\b\d{1,2}:\d{2}(?::\d{2})?\b",
			r"\b\d+(?:st|nd|rd|th)\b",
		)
	),
	re.IGNORECASE,
)
_LIST_NUMBER = re.compile(r"^[ \t]*(?:[-*•][ \t]*)?\(?\d{1,3}[.)][ \t]", re.MULTILINE)
_TOLERANCE = Decimal("0.005")
_THINK = "think.json"
# An agent step writes text like a think step: its numbers are checked against the data too, but
# its own answer is never data for another text (``_data_numbers``).
_AGENT = ("agent.task", "agent.ask")


def unfound_numbers(state: dict, text: str, *, out: str | None = None, step_no=None) -> list[str]:
	"""Each number of ``text`` (as written, once) that is not in the run's data. ``text`` was
	written by the think step whose output name is ``out`` (or whose number is ``step_no``).
	``[]`` when that is not a think step: a number a code step or a person set is not checked."""
	step = _think_step(state, out, step_no)
	if step is None or not isinstance(text, str) or not text.strip():
		return []
	name, prompt = step
	found = _data_numbers(state, name)
	# SE4: sorted ONCE, so each number of the text is one set look-up and one bisect, not a scan of
	# every number of the data (the cost was text numbers times data numbers).
	ordered = _ordered(found)
	small = {n for n, shown in _numbers(prompt) if len(shown.lstrip("-").split(".")[0]) <= 2}
	missing: list[str] = []
	listed: set[str] = set()
	for number, shown in _numbers(text):
		if number in small or shown in listed or _found(found, number, ordered):
			continue
		listed.add(shown)
		missing.append(shown)
	return missing


def warning_line(numbers: list[str]) -> str:
	"""The plain warning line for ``numbers`` (``unfound_numbers``), or "" for none."""
	if not numbers:
		return ""
	from frappe import _

	shown = ", ".join(numbers[:MAX_SHOWN])
	if len(numbers) > MAX_SHOWN:
		shown += ", " + _("and {0} more").format(len(numbers) - MAX_SHOWN)
	return _("Check these numbers: {0} (not found in the data)").format(shown)


def _think_step(state: dict, out, step_no) -> tuple[str, str] | None:
	"""``(out name, prompt)`` of the think step that made a text, else None."""
	for row in (state or {}).get("__steps__") or []:
		if not isinstance(row, dict) or row.get("step") not in (_THINK, *_AGENT):
			continue
		name = (row.get("out") or "").strip()
		if (out and name == out.partition(".")[0]) or (step_no is not None and _same_no(row, step_no)):
			params = _params(row)
			return (
				name or "",
				str(params.get("prompt") or params.get("task") or params.get("question") or ""),
			)
	return None


def _same_no(row: dict, step_no) -> bool:
	try:
		return int(row.get("step_no")) == int(step_no)
	except (TypeError, ValueError):
		return False


def _params(row: dict) -> dict:
	raw = row.get("params") if row.get("params") is not None else row.get("params_json")
	if isinstance(raw, dict):
		return raw
	try:
		value = json.loads(raw) if raw else {}
	except (TypeError, ValueError):
		return {}
	return value if isinstance(value, dict) else {}


def _numbers(text: str) -> list[tuple[Decimal, str]]:
	"""``(value, as written)`` of each number of ``text`` that is not a date, a time, an ordinal
	or a list number."""
	text = _LIST_NUMBER.sub(" ", _NOISE.sub(" ", text or ""))
	found = []
	for match in _NUMBER_RE.finditer(text):
		shown = match.group(0)
		try:
			found.append((Decimal(shown.replace(",", "")).normalize(), shown))
		except InvalidOperation:
			continue
	return found


def _data_numbers(state: dict, skip_out: str) -> set[Decimal]:
	"""The numbers of every earlier output (and ``context``) except ``skip_out``: its numbers,
	the numbers inside its texts, the length of each list, each also rounded."""
	found: set[Decimal] = set()
	agents = {
		(row.get("out") or "").strip()
		for row in state.get("__steps__") or []
		if isinstance(row, dict) and row.get("step") in _AGENT
	}
	stack = [
		v
		for k, v in state.items()
		if not (k.startswith("__") and k.endswith("__")) and k != skip_out and k not in agents
	]
	while stack:
		value = stack.pop()
		if isinstance(value, dict):
			stack.extend(value.values())
		elif isinstance(value, list):
			found.add(Decimal(len(value)))
			stack.extend(value)
		elif isinstance(value, str):
			for n, _shown in _numbers(value):
				found.add(n)
				found.update(_rounded(n))
		elif isinstance(value, int | float) and not isinstance(value, bool):
			try:
				number = Decimal(str(value)).normalize()
			except InvalidOperation:
				continue
			found.add(number)
			found.update(_rounded(number))
	return found


def _rounded(number: Decimal) -> list[Decimal]:
	if not number.is_finite() or number == number.to_integral_value():
		return []
	try:
		return [
			number.quantize(Decimal(places), rounding=ROUND_HALF_UP).normalize()
			for places in ("1", "0.1", "0.01")
		]
	except InvalidOperation:  # more digits than the decimal context holds
		return []


def _ordered(found: set) -> list[Decimal]:
	"""The finite numbers of ``found`` in order, for the half-paisa look-up of ``_found``."""
	return sorted(n for n in found if n.is_finite())


def _found(found: set, number: Decimal, ordered: list | None = None) -> bool:
	"""True when ``number`` is in ``found``, or within half a paisa of a number in it. ``ordered`` is
	``_ordered(found)``, built once by a caller that asks many times."""
	if number in found:
		return True
	if not number.is_finite():
		return False
	ordered = _ordered(found) if ordered is None else ordered
	# the first number above ``number - tolerance``; it is near enough when below ``number + tolerance``
	at = bisect.bisect_right(ordered, number - _TOLERANCE)
	return at < len(ordered) and ordered[at] < number + _TOLERANCE
