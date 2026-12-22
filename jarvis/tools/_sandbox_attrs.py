"""Static pre-check for attribute reads that the Frappe server-script sandbox blocks.

This is a UX pre-check that gives a clear message BEFORE save. It is NOT a security
control: the Frappe sandbox (``frappe.utils.safe_exec``) enforces the rule at run time,
and nothing here changes it. The helper therefore fails open: any input it cannot parse
or walk returns no errors, and the compile pass and the sandbox stay the backstop.

Frappe refuses to READ any attribute whose name is in ``UNSAFE_ATTRIBUTES`` (for example
``"x".format(..)``). Store and Del are not checked by name, so only ``ast.Load`` is
flagged. Messages hold line numbers, attribute names and fixed hints, never source text.

The last section (``check_sandbox_code``) is the agent-write guard: unlike the rest of
this module it raises, so an agent cannot save a Server Script or Report script that the
sandbox would refuse.
"""

from __future__ import annotations

import ast
import re
from collections import Counter
from collections.abc import Set as AbstractSet

import frappe
from frappe.utils import cint

from jarvis.exceptions import SandboxCodeError

# Used only when frappe.utils.safe_exec cannot be imported (a Frappe rename).
_FALLBACK_UNSAFE_ATTRIBUTES = frozenset({"format", "format_map"})
_PARSE_FAILURES = (SyntaxError, ValueError, RecursionError, MemoryError)
# The one source for "which names get the format hint": used here for the save-time
# hints and by triggers.engine for the run-time hint.
FORMAT_NAMES = frozenset({"format", "format_map"})

_HINT_FORMAT_CALL = (
	'Use an f-string (f"PO {doc.name}") or % formatting ("PO %s" % doc.name). '
	'For translated text: _("PO %s") % doc.name'
)
_HINT_FRAPPE_FORMAT = "Use frappe.format_value(value, df)"
_HINT_FORMAT_READ = 'To read a field with this name, use doc.get("format")'
_HINT_OTHER = "This attribute is not available in the sandbox"
# A workflow condition is an expression, not a script: it may not build text at all
# (no f-string, no % formatting), so the hint points at comparing fields directly.
_HINT_CONDITION_CALL = 'Compare fields directly (for example doc.status == "Open")'
_SUBJECT_CONDITION = "condition"

_fallback_logged = False


def dotted(node: ast.Attribute) -> str | None:
	"""Reconstruct a static attribute chain (frappe.db.sql). None if the base
	isn't a plain name (so aliased/indexed access is left to the compile pass)."""
	parts = []
	cur: ast.AST = node
	while isinstance(cur, ast.Attribute):
		parts.append(cur.attr)
		cur = cur.value
	if not isinstance(cur, ast.Name):
		return None
	parts.append(cur.id)
	return ".".join(reversed(parts))


def _log_fallback_once(exc: BaseException) -> None:
	"""Error Log row (kept on production) the first time the fallback set is used.
	Logging must never raise out of the check."""
	global _fallback_logged
	if _fallback_logged:
		return
	_fallback_logged = True
	try:
		frappe.log_error(
			title="Jarvis: UNSAFE_ATTRIBUTES not importable",
			message=(
				"frappe.utils.safe_exec.UNSAFE_ATTRIBUTES could not be imported "
				f"({type(exc).__name__}); the unsafe-attribute check uses its fallback set "
				"(format, format_map). Frappe may have renamed it."
			),
			defer_insert=True,
		)
	except Exception:
		pass


def _unsafe_attributes() -> AbstractSet[str]:
	"""Frappe's own blocked-attribute set, read at call time so a Frappe upgrade is
	picked up without a code change. Falls back (and logs once) if it is gone."""
	try:
		from frappe.utils.safe_exec import UNSAFE_ATTRIBUTES
	except ImportError as e:
		_log_fallback_once(e)
		return _FALLBACK_UNSAFE_ATTRIBUTES
	return UNSAFE_ATTRIBUTES


def runtime_hint(name: str) -> str | None:
	"""Short hint appended to a Failed-run summary when the sandbox blocked ``.name``.
	Only the format names have one; any other name returns None."""
	if name in FORMAT_NAMES:
		return f" - .{name} is blocked in the sandbox; use an f-string or % formatting"
	return None


def _hint(node: ast.Attribute, is_call_func: bool, subject: str = "script") -> str:
	"""Save-time hint; ``is_call_func`` is True when the attribute is being called
	(``x.format(..)``) rather than only read (``f = x.format``)."""
	if node.attr in FORMAT_NAMES:
		if dotted(node) == "frappe.format":
			return _HINT_FRAPPE_FORMAT
		if not is_call_func:
			return _HINT_FORMAT_READ
		return _HINT_CONDITION_CALL if subject == _SUBJECT_CONDITION else _HINT_FORMAT_CALL
	return _HINT_OTHER


def _message(line: int, attr: str, hint: str, subject: str) -> str:
	if subject == _SUBJECT_CONDITION:
		return (
			f"line {line}: .{attr} is blocked in Frappe's restricted expression evaluator "
			f"and fails when the condition is evaluated. {hint}"
		)
	return (
		f"line {line}: .{attr} is blocked in the server-script sandbox and fails when the script runs. {hint}"
	)


def unsafe_attribute_errors(code_or_tree, *, mode: str = "exec", subject: str = "script") -> list[str]:
	"""One error per sandbox-blocked attribute READ, ordered by line.

	``code_or_tree`` is source text or an already parsed ``ast.AST``. ``mode`` is the
	parse mode for text (``"exec"`` for a script, ``"eval"`` for a condition).
	``subject`` picks the wording: ``"script"`` (default) or ``"condition"``. Never
	raises: any failure returns ``[]``."""
	try:
		tree = code_or_tree
		if isinstance(code_or_tree, str):
			tree = ast.parse(code_or_tree, mode=mode)
		if not isinstance(tree, ast.AST):
			return []
		blocked = _unsafe_attributes()
		call_funcs: set[int] = set()
		found: list[tuple[int, int, str]] = []
		# ast.walk is iterative and visits a parent before its children, so a Call is
		# seen before its func Attribute.
		for node in ast.walk(tree):
			if isinstance(node, ast.Call):
				call_funcs.add(id(node.func))
			elif isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load) and node.attr in blocked:
				# end_lineno is the line of the attribute name itself, which differs from
				# lineno when the chain spans lines.
				line = getattr(node, "end_lineno", None) or getattr(node, "lineno", 0)
				hint = _hint(node, id(node) in call_funcs, subject)
				found.append(
					(
						line,
						getattr(node, "end_col_offset", None) or getattr(node, "col_offset", 0),
						_message(line, node.attr, hint, subject),
					)
				)
		found.sort(key=lambda item: item[:2])
		return [message for _line, _col, message in found]
	except _PARSE_FAILURES:
		return []
	except Exception:
		# Fail open (a UX pre-check must never turn a save into an HTTP 500): an
		# unexpected import error or a reshaped UNSAFE_ATTRIBUTES lands here.
		return []


def capped(errors: list[str], cap: int = 10) -> list[str]:
	"""At most ``cap`` errors, plus a ``(+N more)`` tail line when some were cut."""
	shown = list(errors[:cap])
	extra = len(errors) - len(shown)
	if extra > 0:
		shown.append(f"(+{extra} more)")
	return shown


def error_text(errors: list[str], cap: int = 10) -> str:
	"""``capped(errors, cap)`` joined with newlines."""
	return "\n".join(capped(errors, cap))


# The fields an agent write can fill with code that runs in the Frappe sandbox.
SANDBOX_CODE_FIELDS = {"Server Script": ("script",), "Report": ("report_script",)}
_FIX_LINE = "Fix every line, then call validate_script before you write it."
_STORED_HEADING = "Already in the stored script (not why this write is refused, fix these too):"
_LINE_NUMBER = re.compile(r"\bline \d+", re.IGNORECASE)
_ONCE_PER_SCRIPT = re.compile(r"`(frappe\.[A-Za-z_]\w*)`")


def _code_fields_to_check(doctype: str, values: dict, before) -> tuple[str, ...]:
	"""The mapped code fields of ``doctype`` that an agent write must check.

	Create (``before`` is None): each field in ``values``. Update: each field whose
	value differs from ``before``, plus every field when the update makes stored code
	active. Server Script: ``disabled`` 1 to 0, or a changed ``script_type`` while the
	script is enabled after the update. Report that is a Script Report after the update:
	``disabled`` 1 to 0, ``is_standard`` "Yes" to "No" (Frappe then runs report_script),
	or ``report_type`` changed to "Script Report"."""
	fields = SANDBOX_CODE_FIELDS.get(doctype, ())
	if before is None:
		return tuple(f for f in fields if f in values)
	changed = tuple(f for f in fields if f in values and values[f] != before.get(f))
	activated = False
	if doctype == "Server Script":
		enabled_now = cint(values.get("disabled", before.get("disabled"))) == 0
		activated = (
			"disabled" in values and cint(before.get("disabled")) == 1 and cint(values["disabled"]) == 0
		) or (enabled_now and "script_type" in values and values["script_type"] != before.get("script_type"))
	elif doctype == "Report":
		if values.get("report_type", before.get("report_type")) == "Script Report":
			activated = (
				("report_type" in values and before.get("report_type") != "Script Report")
				or (
					"disabled" in values
					and cint(before.get("disabled")) == 1
					and cint(values["disabled"]) == 0
				)
				or (
					"is_standard" in values
					and before.get("is_standard") == "Yes"
					and values["is_standard"] == "No"
				)
			)
	return fields if activated else changed


def _beyond_parser_limits(code: str) -> bool:
	"""True when Python cannot parse ``code`` because of its own depth or memory limits.
	That says nothing about the script, so the check fails open, as it always has."""
	try:
		ast.parse(code)
	except (RecursionError, MemoryError):
		return True
	except SyntaxError as exc:
		return "too many nested" in str(exc)
	except ValueError:
		return False
	return False


def _script_findings(
	doctype: str, code: str, values: dict, before, *, written: bool
) -> tuple[list[str], list[str]]:
	"""``(errors, warnings)`` for one code field of an agent write.

	A Server Script, or a Report that is a Script Report after the write, gets the
	whole ``validate_script`` check (the same function the tool runs, so the rule the
	persona states, "validate before the card", is held by the code). Any other Report
	keeps the blocked-attribute check alone, and so does stored code this write only
	makes active: nobody changed it, and refusing to re-enable a script for a rule that
	was not checked when it was saved would lock the user out of their own script. The
	validator never executes the code; if it cannot run, the blocked-attribute check
	stands and the failure is logged."""
	if not written or _beyond_parser_limits(code):
		return unsafe_attribute_errors(code), []
	if doctype == "Report":
		report_type = values.get("report_type", before.get("report_type") if before is not None else None)
		if report_type != "Script Report":
			return unsafe_attribute_errors(code), []
	script_type = values.get("script_type", before.get("script_type") if before is not None else None)
	try:
		from jarvis.tools.validate_script import validate_script

		found = validate_script(code, script_type if isinstance(script_type, str) else None)
		return list(found["errors"]), list(found["warnings"])
	except Exception:
		frappe.log_error(
			title="jarvis.sandbox_attrs: validate_script could not run",
			message=frappe.get_traceback(),
		)
		return unsafe_attribute_errors(code), []


def _normalised(code):
	"""``code`` with LF line endings and nothing blank at its end: texts equal here are
	the same script. Spaces at the end of a line stay, because they change a triple-quoted
	string and break a backslash continuation."""
	if not isinstance(code, str):
		return code
	return code.replace("\r\n", "\n").replace("\r", "\n").rstrip()


def _stored_errors(code) -> list[str]:
	"""The ``validate_script`` errors stored code already has, which an edit may keep.
	Empty, so that every error of the new code counts, when there is no stored code or it
	cannot be validated."""
	if not isinstance(code, str) or not code.strip():
		return []
	try:
		ast.parse(code)
	except _PARSE_FAILURES:
		return []
	try:
		from jarvis.tools.validate_script import validate_script

		return list(validate_script(code)["errors"])
	except Exception:
		frappe.log_error(
			title="jarvis.sandbox_attrs: validate_script could not run on stored code",
			message=frappe.get_traceback(),
		)
		return []


def _statement_at(code: str, number: int):
	"""The source of the smallest statement that covers line ``number``, so a call
	spread over several lines is compared whole. None when there is none."""
	try:
		tree = ast.parse(code)
	except _PARSE_FAILURES:
		return None
	covering = [
		node
		for node in ast.walk(tree)
		if isinstance(node, ast.stmt) and node.lineno <= number <= (node.end_lineno or node.lineno)
	]
	if not covering:
		return None
	start = max(node.lineno for node in covering)
	innermost = [node for node in covering if node.lineno == start]
	# Two statements on one line (``a = 1; b = f()``): the error cannot be tied to one.
	if len(innermost) != 1:
		return None
	return ast.get_source_segment(code, innermost[0])


def _error_key(error: str, code: str):
	"""What makes two errors "the same one": the message without its line number, and
	the whole statement it points at. None for an error that names no line or no
	statement, which can then never be matched to a stored one."""
	found = _LINE_NUMBER.search(error)
	if not found or not isinstance(code, str):
		return None
	statement = _statement_at(_normalised(code), int(re.search(r"\d+", found.group(0)).group(0)))
	return (_LINE_NUMBER.sub("line", error), statement) if statement else None


def _uses(code, token: str) -> int:
	"""How many times parsed ``code`` reads the dotted name ``token``. Text is not
	counted: a string or a comment is not a use, and an alias would hide one."""
	try:
		tree = ast.parse(_normalised(code)) if isinstance(code, str) else None
	except _PARSE_FAILURES:
		return 0
	if tree is None:
		return 0
	head, _, attr = token.rpartition(".")
	return sum(
		1
		for node in ast.walk(tree)
		if isinstance(node, ast.Attribute)
		and node.attr == attr
		and isinstance(node.value, ast.Name)
		and node.value.id == head
	)


def _uses_more(error: str, code: str, stored) -> bool:
	"""Some errors are reported once per script however often the thing is used
	(``frappe.qb``, a missing ``frappe.x``). For those, one more use in the new code than
	in the stored code is a new error, though the message is the same."""
	token = _ONCE_PER_SCRIPT.search(error)
	return bool(token) and _uses(code, token.group(1)) > _uses(stored, token.group(1))


def _split_errors(errors: list[str], code: str, stored) -> tuple[list[str], list[str]]:
	"""``(introduced, existing)``: the ``errors`` of the new ``code``, told apart from
	those ``stored`` already had. An error is an existing one only when the stored code
	has the same message on the very same statement, counted: a new call of a refused
	function is never excused by an old one elsewhere. A blocked attribute read is
	always introduced: that older check covers the whole new code."""
	blocked = set(unsafe_attribute_errors(code))
	allowance = Counter(key for key in (_error_key(error, stored) for error in _stored_errors(stored)) if key)
	introduced, existing = [], []
	for error in errors:
		key = _error_key(error, code)
		if key and error not in blocked and allowance[key] > 0 and not _uses_more(error, code, stored):
			allowance[key] -= 1
			existing.append(error)
		else:
			introduced.append(error)
	return introduced, existing


def check_sandbox_code(doctype: str, values: dict, before=None) -> None:
	"""Refuse an agent write of sandbox code that ``validate_script`` reports errors for.

	``values`` is what the write sets; ``before`` is the loaded document for an update
	(None for a create). The code checked is the value that applies after the write.
	Raises ``SandboxCodeError`` with every offending line (plain text). An update that
	changes the code is refused only for errors it introduces (see ``_split_errors``),
	and the message then lists the stored script's own errors apart. On an update the
	message names the document; when the failing code is the stored value (the update
	only makes it active) it says so."""
	for field in _code_fields_to_check(doctype, values, before):
		code = values[field] if field in values else before.get(field)
		if not isinstance(code, str) or not code.strip():
			continue
		# Sending the stored code back unchanged writes nothing new: it is judged as
		# stored code, so a legacy script can still be re-enabled.
		written = field in values and (
			before is None or _normalised(values[field]) != _normalised(before.get(field))
		)
		errors, warnings = _script_findings(doctype, code, values, before, written=written)
		existing = []
		if errors and written and before is not None:
			errors, existing = _split_errors(errors, code, before.get(field))
		if not errors:
			continue
		who = f"{doctype} {before.get('name')}" if before is not None and before.get("name") else doctype
		if before is not None and (field not in values or values[field] == before.get(field)):
			head = f"{who} {field} (stored code, which this update makes active):\n"
			tail = f"Send a corrected {field} in the same update, or call validate_script first."
		else:
			head, tail = f"{who} {field}:\n", _FIX_LINE
		# Warnings never block; they ride along only when errors already refuse the write.
		warned = f"\nWarnings (fix these too):\n{error_text(warnings)}" if warnings else ""
		already = f"\n{_STORED_HEADING}\n{error_text(existing)}" if existing else ""
		raise SandboxCodeError(head + error_text(errors) + already + warned + "\n" + tail)
