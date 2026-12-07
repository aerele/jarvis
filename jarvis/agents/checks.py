"""Code checks on what a routine's think step returns.

The agent server checks the JSON shape against the schema; only code can check facts
against the input (F0 test T3). ``validate`` runs the schema check again here (the
model can answer through a path that did not check it) and then the named rules.
An output with any error is never written: the runner retries the item once and then
puts it in the run's exceptions.

There is no ``jsonschema`` package on the bench, so ``schema_errors`` checks the
small part of JSON Schema a routine uses: ``type``, ``required``, ``properties``,
``additionalProperties: false``, ``items``, ``minItems``, ``maxItems``,
``maxLength`` and ``enum``.
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

MAX_ERRORS = 20
# ``found_in_text``: every string and number the model answers must be in the text the run
# started with (a web call's or an app message's ``context.data``), never in another answer.
FOUND_RULE = "found_in_text"
# Two numbers are the same amount when they differ by less than half a paisa or cent.
_AMOUNT_TOLERANCE = 0.005
# Words that promise a price, a discount or a guarantee nobody approved.
PRICE_PROMISES = (
	r"\b\d+(\.\d+)?\s*%\s*(off|discount)\b",
	r"\bdiscount(s|ed)?\b",
	r"\bfree of (charge|cost)\b",
	r"\b(lowest|best|guaranteed|special) (price|rate)s?\b",
	r"\bprice (lock|guarantee|match)\b",
	r"\bwe (will|can) (match|beat)\b",
	r"\bguarantee(d)?\b",
)
_PRICE_RE = re.compile("|".join(PRICE_PROMISES), re.IGNORECASE)
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_MAX_LENGTH_RE = re.compile(r"^max_length:([1-9][0-9]{0,5})$")
# ``keep_if:days_overdue>30``: a ``check.rule`` rule that keeps the items whose number field is
# above (>), at least (>=), below (<) or at most (<=) a plain number. It judges one item against a
# number, never an output, so it is not a ``RULES`` entry and a think step cannot list it.
KEEP_IF_PREFIX = "keep_if:"
KEEP_IF_EXAMPLE = "keep_if:days_overdue>30"
_KEEP_IF_RE = re.compile(
	r"\Akeep_if:([A-Za-z_][A-Za-z0-9_]{0,63})(>=|<=|>|<)(-?[0-9]{1,15}(?:\.[0-9]{1,6})?)\Z"
)
KEEP_IF_WORDS = {">": "above", ">=": "at least", "<": "below", "<=": "at most"}
_TYPES = {
	"string": str,
	"object": dict,
	"array": list,
	"boolean": bool,
}


def validate(output, schema: dict, validators: list, input_items: list, outside_text=None) -> list[str]:
	"""The errors in ``output``: first the schema shape, then each rule in
	``validators`` (names from ``RULES``). An empty list means the output may be used.
	``input_items`` is what the model was given: one item for a step that runs per
	item, else the whole list. ``outside_text`` is the RAW text the run started with
	(``context.data``): ``found_in_text`` compares against it and against nothing else, so
	without it every value fails (it never falls back to the model's input)."""
	errors = schema_errors(output, schema or {})
	if errors:
		return errors[:MAX_ERRORS]
	for name in validators or []:
		rule, arg = _parse(name)
		if rule is None:
			errors.append(f"unknown check {name}")
			continue
		source = [] if rule == FOUND_RULE and outside_text is None else input_items or []
		if rule == FOUND_RULE and outside_text is not None:
			source = [outside_text]
		errors.extend(RULES[rule](output, source, arg, schema or {}))
	return errors[:MAX_ERRORS]


def rule_ok(name) -> bool:
	"""True when ``name`` is a rule ``validate`` knows (``max_length`` with a number)."""
	return _parse(name)[0] is not None


def _parse(name) -> tuple[str | None, int | None]:
	if not isinstance(name, str):
		return None, None
	match = _MAX_LENGTH_RE.match(name)
	if match:
		return "max_length", int(match.group(1))
	return (name, None) if name in RULES and name != "max_length" else (None, None)


def parse_keep_if(rule) -> tuple[str, str, str] | None:
	"""``("days_overdue", ">", "30")`` for ``keep_if:days_overdue>30``, None for any other text.
	The number stays text, so ``30.50`` is read exactly (the runner compares as Decimal)."""
	match = _KEEP_IF_RE.match(rule) if isinstance(rule, str) else None
	return match.groups() if match else None


def keep_if_words(rule: str) -> str | None:
	"""``"days overdue above 30"`` for ``keep_if:days_overdue>30``; None for any other rule."""
	parsed = parse_keep_if(rule)
	if parsed is None:
		return None
	field, op, number = parsed
	return f"{field.replace('_', ' ')} {KEEP_IF_WORDS[op]} {number}"


# Schema


def schema_errors(value, schema: dict, path: str = "output") -> list[str]:
	"""Errors of ``value`` against the supported part of JSON Schema."""
	if not isinstance(schema, dict):
		return []
	kinds = schema.get("type")
	if kinds is not None and not _type_ok(value, kinds):
		return [f"{path} must be {_kind_words(kinds)}"]
	if "enum" in schema and value not in (schema.get("enum") or []):
		return [f"{path} is not one of the allowed values"]
	if (
		isinstance(value, str)
		and isinstance(schema.get("maxLength"), int)
		and len(value) > schema["maxLength"]
	):
		return [f"{path} is longer than {schema['maxLength']} characters"]
	if isinstance(value, dict):
		return _object_errors(value, schema, path)
	if isinstance(value, list):
		return _array_errors(value, schema, path)
	return []


def _object_errors(value: dict, schema: dict, path: str) -> list[str]:
	errors = []
	props = schema.get("properties") or {}
	for key in schema.get("required") or []:
		if key not in value:
			errors.append(f"{path}.{key} is missing")
	if schema.get("additionalProperties") is False:
		errors.extend(f"{path}.{key} is not allowed" for key in value if key not in props)
	for key, sub in props.items():
		if key in value:
			errors.extend(schema_errors(value[key], sub, f"{path}.{key}"))
	return errors


def _array_errors(value: list, schema: dict, path: str) -> list[str]:
	errors = []
	low, high = schema.get("minItems"), schema.get("maxItems")
	if isinstance(low, int) and len(value) < low:
		errors.append(f"{path} has fewer than {low} items")
	if isinstance(high, int) and len(value) > high:
		errors.append(f"{path} has more than {high} items")
	items = schema.get("items")
	if isinstance(items, dict):
		for i, item in enumerate(value):
			errors.extend(schema_errors(item, items, f"{path}[{i}]"))
	return errors


def _type_ok(value, kinds) -> bool:
	for kind in kinds if isinstance(kinds, list) else [kinds]:
		if kind == "null" and value is None:
			return True
		if kind == "number" and isinstance(value, int | float) and not isinstance(value, bool):
			return True
		if kind == "integer" and isinstance(value, int) and not isinstance(value, bool):
			return True
		expected = _TYPES.get(kind)
		if expected and isinstance(value, expected):
			return True
	return False


def _kind_words(kinds) -> str:
	return " or ".join(kinds) if isinstance(kinds, list) else str(kinds)


# Rules


def _required_fields(output, _inputs, _arg, schema) -> list[str]:
	"""Every field the schema marks required has a value (not empty text or list)."""
	errors = []
	for path, value in _walk_required(output, schema, "output"):
		if value is None or value == "" or value == [] or value == {}:
			errors.append(f"{path} is empty")
	return errors


def _walk_required(value, schema, path):
	if not isinstance(schema, dict):
		return
	if isinstance(value, dict):
		props = schema.get("properties") or {}
		for key in schema.get("required") or []:
			yield f"{path}.{key}", value.get(key)
		for key, sub in props.items():
			if key in value:
				yield from _walk_required(value[key], sub, f"{path}.{key}")
	elif isinstance(value, list) and isinstance(schema.get("items"), dict):
		for i, item in enumerate(value):
			yield from _walk_required(item, schema["items"], f"{path}[{i}]")


def _names_and_numbers(output, inputs, _arg, _schema) -> list[str]:
	"""Each record in the output must copy its facts from one input item: every field
	the record shares with that item holds the item's value exactly, every number in
	the record is a number of that item, and every email-like or name-like value (an
	address anywhere in the record, or a key such as ``to``, ``email_id``, ``name``,
	``customer_name``, ``supplier_id``) is a text of that item, copied exactly. A
	record is matched to the input item it shares the most values with; a record that
	shares none is unknown."""
	items = [i for i in inputs if isinstance(i, dict)]
	errors = []
	for path, record in _records(output, "output"):
		source = _best_match(record, items)
		if source is None:
			errors.append(f"{path} does not match any input item")
			continue
		numbers = [v for v in _scalars(source) if _is_number(v)]
		texts = {v for v in _scalars(source) if isinstance(v, str)}
		for key, value in record.items():
			if key in source and not _same(value, source[key]):
				errors.append(f"{path}.{key} is {value!r}, but the input has {source[key]!r}")
			elif key not in source and _is_number(value) and not any(_same(value, n) for n in numbers):
				errors.append(f"{path}.{key} amount {value!r} is not in the input")
			elif key not in source:
				errors.extend(_foreign_texts(f"{path}.{key}", key, value, texts))
	return errors


_NUMBER_TOKEN_RE = re.compile(r"(?<![\w.,-])-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?")
# A text is read as tokens: a number (digits with thousands commas and a decimal part) is one
# token, a run of letters, digits and underscores is one, any other mark is one, a line break
# is one (``_BREAK``). Spaces are never tokens.
_TOKEN_RE = re.compile(r"\d+(?:[.,]\d+)*(?!\w)|\w+|[^\w\s]")
_NUMERIC_STRING_RE = re.compile(r"-?\d+(?:,\d{3})*(?:\.\d+)?\Z")
_BREAK = "\n"
MIN_TEXT = 2  # a string shorter than this is found only when it is a whole text


def _found_in_text(output, outside, _arg, _schema) -> list[str]:
	"""Every string and number in ``output`` is in the text ``outside`` (``context.data``, its
	strings and numbers at any depth). The rule for a string (MT3), read as the portable check
	reads text (NFKC, hidden characters out, spaces collapsed, case folded):

	- it holds no hidden character (control, format such as bidi or zero-width, private use,
	  unassigned): refused, never cleaned, because the answer is stored as it is;
	- its tokens are WHOLE tokens of one text, next to each other, in order: "a" is not in
	  "banana", "10" is not in "1000", "Acme" is not in "Acmeland";
	- a name that starts with a capital letter and has no digit must not be the start of a longer
	  run of capitalized words on the same line: "Acme" is not found in "Acme Corporation" (it is
	  found in "Customer: Acme" and in a text that names "Acme" alone elsewhere);
	- a string under ``MIN_TEXT`` characters is found only when it is a whole text;
	- a string that is a number ("1200.5") is also found as the same number in the text
	  ("1,200.50"); a number is found when it is a whole number token of the text (2 is not in
	  2026). Booleans and null say nothing.

	So the model cannot invent a name, a quantity or a rate: it can only copy what was sent."""
	from jarvis.agents.site_templates import store, strip

	texts, numbers, wholes = [], set(), set()
	for value in _scalars(outside):
		if isinstance(value, str):
			texts.append(_tokens(value))
			wholes.add(strip.fold(value))
			for token in _NUMBER_TOKEN_RE.findall(strip.plain_text(value)):
				_add_number(numbers, token)
		elif _is_number(value):
			_add_number(numbers, value)
	errors = []
	for path, value in _leaves(output, "output"):
		if isinstance(value, str):
			if store.hidden_in(value):
				errors.append(f"{path} {value[:60]!r} has a hidden character")
			elif not _string_found(value, texts, numbers, wholes):
				errors.append(f"{path} {value[:60]!r} is not in the text")
		elif _is_number(value) and not _in_numbers(numbers, value):
			errors.append(f"{path} number {value!r} is not in the text")
	return errors


def _tokens(text: str) -> list[tuple[str, bool]]:
	"""``(folded token, starts with a capital)`` of ``text``, a line break as ``_BREAK``."""
	import unicodedata

	from jarvis.agents.site_templates import strip

	text = unicodedata.normalize("NFKC", text)
	out = []
	for line in text.splitlines() or [""]:
		if out and out[-1][0] != _BREAK:
			out.append((_BREAK, False))
		for token in _TOKEN_RE.findall(strip.plain_text(line)):
			out.append((token.casefold(), token[0].isupper()))
	return out


def _string_found(value: str, texts: list, numbers: set, wholes: set) -> bool:
	from jarvis.agents.site_templates import strip

	wanted = strip.fold(value)
	if not wanted:
		return True
	if _NUMERIC_STRING_RE.match(wanted) and _in_numbers(numbers, wanted):
		return True
	if len(wanted) < MIN_TEXT:
		return wanted in wholes
	words = [t for t, _cap in _tokens(value)]
	return any(_has_run(text, words) for text in texts)


def names_in_text(outside, name: str) -> bool:
	"""True when ``name`` stands in the outside text (``context.data``, its strings at any depth) as
	whole tokens next to each other, in order, in any case ("acme corporation" names "Acme
	Corporation"). No capital rule: the record match asks it of a longer record name that a
	lowercase text hides from ``found_in_text``."""
	words = [t for t, _cap in _tokens(name or "")]
	if not words:
		return False
	n = len(words)
	for value in _scalars(outside):
		if not isinstance(value, str):
			continue
		text = [t for t, _cap in _tokens(value)]
		if any(text[i : i + n] == words for i in range(len(text) - n + 1)):
			return True
	return False


def _has_run(text: list, words: list) -> bool:
	"""``words`` are next to each other in ``text`` (tokens, so whole words), and when they are
	a name (a capital first, no digit) at least one place is not the start of a longer name."""
	n = len(words)
	name = not any(any(ch.isdigit() for ch in w) for w in words)
	for i in range(len(text) - n + 1):
		if [t for t, _cap in text[i : i + n]] != words:
			continue
		if not (name and text[i][1]):
			return True
		after = text[i + n] if i + n < len(text) else None
		if not (after and after[1] and (after[0][0].isalpha())):
			return True
	return False


def _add_number(numbers: set, value) -> None:
	number = _decimal(value)
	if number is not None:
		numbers.add(number)


def _in_numbers(numbers: set, value) -> bool:
	number = _decimal(value)
	return number is not None and number in numbers


def _decimal(value) -> Decimal | None:
	try:
		number = Decimal(str(value).replace(",", "").strip())
	except (InvalidOperation, ValueError):
		return None
	return number.normalize() if number.is_finite() else None


def _leaves(value, path):
	"""Every string and number of ``value`` with its path (dict keys are not values)."""
	if isinstance(value, dict):
		for k, v in value.items():
			yield from _leaves(v, f"{path}.{k}")
	elif isinstance(value, list):
		for i, v in enumerate(value):
			yield from _leaves(v, f"{path}[{i}]")
	elif isinstance(value, str) or _is_number(value):
		yield path, value


def _foreign_texts(path: str, key: str, value, texts: set) -> list[str]:
	"""Email-like and name-like values under ``key`` that the input item does not have."""
	errors = []
	keyed = _email_key(key) or _name_key(key)
	for sub, text in _texts(value, path):
		if text and text not in texts and (keyed or _EMAIL_RE.match(text.strip())):
			errors.append(f"{sub} {text!r} is not in the input")
	return errors


def _email_key(key: str) -> bool:
	low = key.lower()
	return "email" in low or "mail_to" in low or low in ("to", "cc", "bcc", "recipient", "recipients")


def _name_key(key: str) -> bool:
	low = key.lower()
	return low == "name" or low.endswith("_name") or low.endswith("_id")


def _records(output, path):
	"""The records to check: each object in the first list of objects in the output,
	or the output itself."""
	if isinstance(output, dict):
		for key, value in output.items():
			if isinstance(value, list) and value and all(isinstance(v, dict) for v in value):
				return [(f"{path}.{key}[{i}]", v) for i, v in enumerate(value)]
		return [(path, output)]
	if isinstance(output, list):
		return [(f"{path}[{i}]", v) for i, v in enumerate(output) if isinstance(v, dict)]
	return []


def best_match_index(record: dict, items: list) -> int | None:
	"""The index in ``items`` of the dict ``record`` shares the most values with."""
	best, score = None, 0
	for i, item in enumerate(items):
		if not isinstance(item, dict):
			continue
		shared = sum(1 for k, v in record.items() if k in item and _same(v, item[k]))
		if shared > score:
			best, score = i, shared
	return best


def _best_match(record: dict, items: list[dict]) -> dict | None:
	best, score = None, 0
	for item in items:
		shared = sum(1 for k, v in record.items() if k in item and _same(v, item[k]))
		if shared > score:
			best, score = item, shared
	return best


def _scalars(value):
	if isinstance(value, dict):
		for v in value.values():
			yield from _scalars(v)
	elif isinstance(value, list):
		for v in value:
			yield from _scalars(v)
	else:
		yield value


def _is_number(value) -> bool:
	return isinstance(value, int | float) and not isinstance(value, bool)


def _same(a, b) -> bool:
	if _is_number(a) and _is_number(b):
		return abs(float(a) - float(b)) < _AMOUNT_TOLERANCE
	return a == b


def _max_length(output, _inputs, arg, _schema) -> list[str]:
	return [
		f"{path} is longer than {arg} characters"
		for path, text in _texts(output, "output")
		if len(text) > (arg or 0)
	]


def _no_price_promises(output, _inputs, _arg, _schema) -> list[str]:
	errors = []
	for path, text in _texts(output, "output"):
		match = _PRICE_RE.search(text)
		if match:
			errors.append(f"{path} promises a price or discount: {match.group(0)!r}")
	return errors


def _texts(value, path):
	if isinstance(value, str):
		yield path, value
	elif isinstance(value, dict):
		for k, v in value.items():
			yield from _texts(v, f"{path}.{k}")
	elif isinstance(value, list):
		for i, v in enumerate(value):
			yield from _texts(v, f"{path}[{i}]")


RULES = {
	"required_fields": _required_fields,
	"names_and_numbers_from_input": _names_and_numbers,
	"max_length": _max_length,
	"no_price_promises": _no_price_promises,
	FOUND_RULE: _found_in_text,
}
