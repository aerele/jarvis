"""The check after each write (SLC-RC2 = base C1 = R13): read the record back and compare.

Right after a routine's create or update is stored (its committed key on disk), the record is
read again as the writer and each plain value the write set is compared with what is stored.
A controller that changed a value, or a record that is gone, gives one plain line in the run's
exceptions and notes, so the run never reads "Completed" over a write that did not hold.

Compared by field type, so a stored value in its own form is not a false alarm: numbers to the
field's precision, checks as 0 or 1, dates and times as dates and times, text trimmed. Item
rows, rich text (cleaned by Frappe on save), passwords and unknown fields are not compared.
Never raises: the write is already stored, and a failed check must not end the run."""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import cint, flt, get_datetime, get_time, getdate

SKIP_TYPES = frozenset(
	(
		"Table",
		"Table MultiSelect",
		"Text Editor",
		"HTML Editor",
		"Markdown Editor",
		"Password",
		"Attach",
		"Attach Image",
		"Signature",
		"Code",
		"JSON",
	)
)
NUMBER_TYPES = frozenset(("Float", "Currency", "Percent"))
GONE = "Step {0}: {1} {2} could not be found after it was saved."
DIFFERS = "Step {0}: {1} {2} has {3} = {4} after it was saved, not {5}."
MAX_SHOWN = 60


def check(step_no: int, tool: str, args: dict, data) -> list[str]:
	"""Plain lines for what did not hold after one write (``[]`` when all of it did, or when it
	cannot be checked). ``data`` is the tool's result (a create's new name)."""
	try:
		return _check(step_no, tool, args or {}, data)
	except Exception:
		frappe.log_error(title="Routine read-back failed")
		return []


def _check(step_no: int, tool: str, args: dict, data) -> list[str]:
	doctype = args.get("doctype")
	if tool == "create_doc":
		name = data.get("name") if isinstance(data, dict) else None
		written = args.get("values")
	elif tool == "update_doc":
		name, written = args.get("name"), args.get("changes")
	else:
		return []
	if not doctype or not isinstance(name, str) or not name or not isinstance(written, dict):
		return []
	meta = frappe.get_meta(doctype)
	fields = {k: (meta.get_field(k), v) for k, v in written.items() if _comparable(meta.get_field(k), v)}
	try:
		rows = frappe.get_list(doctype, filters={"name": name}, fields=["name", *fields], limit=1)
	except frappe.PermissionError:
		# The writer may write but not read it back: not checkable, not a failure.
		frappe.clear_last_message()
		return []
	if not rows:
		return [_(GONE).format(step_no, doctype, name)]
	stored, lines = rows[0], []
	for key, (df, want) in fields.items():
		have = stored.get(key)
		if not same(df, want, have):
			lines.append(
				_(DIFFERS).format(step_no, doctype, name, df.label or key, _shown(have), _shown(want))
			)
	return lines


def _comparable(df, value) -> bool:
	"""A stored, plain field: not a row table, rich text, secret or computed (virtual) field."""
	return (
		bool(df)
		and df.fieldtype not in SKIP_TYPES
		and not df.is_virtual
		and not isinstance(value, list | dict)
	)


def same(df, want, have) -> bool:
	"""Whether a written value and the stored one are the same for a field of ``df``'s type."""
	if _empty(want) and _empty(have):
		return True
	kind = df.fieldtype
	try:
		if kind == "Check":
			return cint(want) == cint(have)
		if kind == "Int":
			return cint(want) == cint(have)
		if kind in NUMBER_TYPES:
			from frappe.model.meta import get_field_precision

			precision = get_field_precision(df) or 9
			return flt(want, precision) == flt(have, precision)
		if kind == "Date":
			return getdate(want) == getdate(have)
		if kind == "Datetime":
			return get_datetime(want) == get_datetime(have)
		if kind == "Time":
			return get_time(want) == get_time(have)
		if kind in ("Link", "Dynamic Link"):
			# Frappe stores a link with the record's own spelling of its name.
			return str(want).strip().casefold() == str(have or "").strip().casefold()
	except Exception:
		return str(want).strip() == str(have).strip()
	return str(want if want is not None else "").strip() == str(have if have is not None else "").strip()


def _empty(value) -> bool:
	return value is None or (isinstance(value, str) and not value.strip())


def _shown(value) -> str:
	text = "(empty)" if _empty(value) else str(value)
	text = " ".join(text.split())
	return text if len(text) <= MAX_SHOWN else text[: MAX_SHOWN - 3] + "..."
