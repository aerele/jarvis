"""The text of a Telegram change card (Amendments 26): the WHOLE sealed call, never cut.

One line per field ("Label: value"); a child table as a numbered list, one row per line,
its fields joined by " · "; any other argument of the call as ``key: <JSON>``. The card
gets an Approve button only when ``is_full``: the call can be shown exactly and the text
fits one Telegram message. A call is NOT full when a key is not a real field of the form
(or of the child form for rows), a value is a nested object where a plain value belongs,
or a string could fool the eye (outer spaces, control, format or bidi characters,
zero-width or a leading combining mark). Values read one way only: None and "" are
"(empty)", a boolean or a Check is "Yes" / "No", a number is plain, and a string that
reads like a marker or a number is shown in quotes. It is judged from the call itself, so
the press can judge the sealed call again.
"""

from __future__ import annotations

import html
import json
import unicodedata

import frappe

MAX_TEXT = 3800
SEP = " · "
EMPTY = "(empty)"
_MARKERS = frozenset({EMPTY, "Yes", "No"})
# A value holding any of these could read as layout (another line, field, row cell, an
# old -> new change, or a quoted value): it is shown quoted on one line, JSON style.
_LAYOUT = ("\n", "\r", "\t", "->", "→", "·", ": ", '"')
_MAIN = {"create_doc": "values", "update_doc": "changes"}
_TABLES = ("Table", "Table MultiSelect")
_DATA = frappe._dict(fieldtype="Data")


class NotFull(Exception):
	"""The call cannot be shown exactly on one card."""


def is_full(tool: str, args, view: dict | None = None) -> bool:
	"""Whether the whole call can be shown exactly on one card (only then: Approve).
	``view``: the record as the person sees it now (``record_view``), display only."""
	try:
		return len(render(tool, args, view=view)) <= MAX_TEXT
	except NotFull:
		return False
	except Exception:
		frappe.log_error(title="jarvis.telegram_card.render_failed", message=frappe.get_traceback())
		return False


def render(tool: str, args, ttl_min: int = 10, view: dict | None = None) -> str:
	"""The card text (Telegram HTML, every piece escaped). Raises ``NotFull``.

	Create: the record to be made, every field and row. Update: which record (type, name,
	title) and each changed field as "Label: old -> new" (the old value from ``view``,
	display only; what runs is the sealed call). Delete / submit / cancel: the record
	and the action in plain words."""
	if tool not in _HEADS or not isinstance(args, dict):
		raise NotFull("tool")
	if tool == "attach_to_doc":
		return _attach(args, ttl_min)
	meta = _meta(args.get("doctype"))
	view = view or {}
	main = _MAIN.get(tool)
	lines = [f"<b>{_esc(_head(tool, meta, args, view))}</b>"]
	if main:
		values = args.get(main)
		if not isinstance(values, dict):
			raise NotFull(main)
		old = view.get("old") if tool == "update_doc" else None
		for field, value in values.items():
			lines += _field_lines(meta, field, value, old)
	shown = {"doctype", *((main,) if main else ()), *(("name",) if tool != "create_doc" else ())}
	# Any other argument (mapped_from, fields, ...) as ASCII JSON: every character escaped.
	for key in sorted((k for k in args if k not in shown), key=str):
		lines.append(f"{_esc(_text(key))}: {_esc(json.dumps(args[key], sort_keys=True, default=str))}")
	lines += ["", f"Approve within {ttl_min} minutes."]
	return "\n".join(lines)


def _attach(args: dict, ttl_min: int) -> str:
	"""Amendments 31: "Attach <file> to <record>?" The file by its stored name (display only;
	what runs is the sealed call), the record by type and name. Every piece escaped."""
	ref, doctype, name = args.get("file_url"), args.get("target_doctype"), args.get("target_name")
	if not all(isinstance(v, str) and v.strip() for v in (ref, doctype, name)) or set(args) - {
		"file_url",
		"target_doctype",
		"target_name",
	}:
		raise NotFull("attach")
	meta = _meta(doctype)
	lines = [
		f"<b>{_esc(f'Attach {_file_label(ref)} to {meta.name} {_text(name)}?')}</b>",
		"",
		f"Approve within {ttl_min} minutes.",
	]
	return "\n".join(lines)


FILE_PLACEHOLDER = "a file"


def _file_label(ref: str) -> str:
	"""The cleaned name of the File ``ref`` (a file URL or a File id) when the session user (the
	card's person) may read it; else ``FILE_PLACEHOLDER``. A missing file and a file they may not
	read look the same, so a card never tells whether a file exists."""
	from jarvis.agents.channel_files import clean_name
	from jarvis.tools._file_source import resolve_file

	try:
		doc = resolve_file(file_url=ref) if ref.startswith("/") else resolve_file(file_id=ref)
		if doc.is_folder or not frappe.has_permission("File", "read", doc=doc.name):
			return FILE_PLACEHOLDER
		return clean_name(doc.file_name) or FILE_PLACEHOLDER
	except Exception:
		return FILE_PLACEHOLDER


def too_long(tool: str, args) -> str:
	"""The one line of a card that cannot show the whole call."""
	args = args if isinstance(args, dict) else {}
	doctype = args.get("doctype") if isinstance(args.get("doctype"), str) else "record"
	verb = _HEADS.get(tool, "Change")
	return _esc(f"{verb} {doctype}: too long to show here. Open Jarvis to see it all.")


def record_view(doctype, name) -> dict:
	"""``{title, old}`` of the record an update or verb names, read as the session user
	(the linked person) like the web card: nothing when they may not read the record, and
	only the fields their permission levels allow. Display only, never sealed as the call."""
	try:
		if not (isinstance(doctype, str) and isinstance(name, str) and frappe.db.exists(doctype, name)):
			return {}
		if not frappe.has_permission(doctype, "read", name):
			return {}
		meta = frappe.get_meta(doctype)
		levels = set(meta.get_permlevel_access("read") or []) | {0}
		fields = [
			df.fieldname
			for df in meta.fields
			if df.fieldtype not in _TABLES and (df.permlevel or 0) in levels
		]
		fields = [f for f in fields if frappe.db.has_column(doctype, f)]
		row = frappe.db.get_value(doctype, name, fields, as_dict=True) or {}
		title = row.get(meta.title_field) if meta.title_field else None
		return {"title": title if title != name else None, "old": row}
	except Exception:
		frappe.clear_messages()
		return {}


_HEADS = {
	"attach_to_doc": "Attach",
	"create_doc": "New",
	"update_doc": "Change",
	"delete_doc": "Delete",
	"submit_doc": "Submit",
	"cancel_doc": "Cancel",
}


def _head(tool: str, meta, args: dict, view: dict) -> str:
	if tool == "create_doc":
		return f"New {meta.name}"
	head = f"{_HEADS[tool]} {meta.name} {_value(_DATA, _text(args.get('name')))}"
	title = view.get("title")
	return f"{head} ({_old_text(title)})" if title else head


def _field_lines(meta, field, value, old: dict | None = None) -> list[str]:
	from jarvis.chat._record_summary import is_secret

	df = _field(meta, field)
	if is_secret(meta, field):
		raise NotFull("secret")  # the web card masks it; a phone never shows it
	label = _esc(_label(meta, df))
	if df.fieldtype in _TABLES:
		if not isinstance(value, list) or not all(isinstance(r, dict) for r in value):
			raise NotFull("rows")
		child = _meta(df.options)
		# An update replaces the table with exactly these rows.
		title = f"{label} (new rows)" if old is not None else label
		lines = [f"{title}:" if value else f"{title}: 0 rows"]
		for i, row in enumerate(value, 1):
			if any(is_secret(child, k) for k in row):
				raise NotFull("secret")
			cells = [
				f"{_label(child, _field(child, k))}: {_value(_field(child, k), v)}" for k, v in row.items()
			]
			lines.append(f"{i}. {_esc(SEP.join(cells))}")
		return lines
	new = _esc(_value(df, value))
	if old is not None and df.fieldname in old:
		return [f"{label}: {_esc(_old(df, old[df.fieldname]))} -> {new}"]
	return [f"{label}: {new}"]


def _old(df, value) -> str:
	"""An old value for display: as a new one would be shown, or quoted ASCII JSON when
	it could fool the eye (never a reason to refuse: it does not run)."""
	if value is not None and not isinstance(value, str | int | float | bool):
		value = str(value)
	try:
		return _value(df, value)
	except NotFull:
		return json.dumps(value, default=str)


def _old_text(value) -> str:
	return _old(_DATA, None if value is None else str(value))


def _value(df, value) -> str:
	if value is None or value == "":
		return EMPTY
	if isinstance(value, bool) or (df.fieldtype == "Check" and value in (0, 1)):
		return "Yes" if value else "No"
	if isinstance(value, int | float):
		return str(value)
	if not isinstance(value, str):
		raise NotFull("nested")
	text = _text(value, breaks=True)
	layout = any(mark in text for mark in _LAYOUT)
	return json.dumps(text, ensure_ascii=False) if layout or text in _MARKERS or _numeric(text) else text


def _text(value, *, breaks: bool = False) -> str:
	"""A string shown as it is, or ``NotFull`` when it could fool the eye. ``breaks``: a
	line break or tab is allowed (the caller then shows the value quoted, ``\\n`` visible)."""
	if not isinstance(value, str) or value != value.strip():
		raise NotFull("text")
	for ch in value:
		category = unicodedata.category(ch)
		if breaks and ch in "\n\r\t":
			continue
		# Cc control, Cf format (bidi overrides, zero-width), Zl / Zp line breaks.
		if category in ("Cc", "Cf", "Zl", "Zp", "Cs", "Co", "Cn"):
			raise NotFull("text")
	if value and unicodedata.category(value[0]) in ("Mn", "Me", "Mc"):
		raise NotFull("text")
	return value


def _numeric(text: str) -> bool:
	try:
		float(text)
		return True
	except ValueError:
		return False


def _field(meta, field):
	df = meta.get_field(field) if isinstance(field, str) else None
	if df is None:
		raise NotFull("field")
	return df


def _label(meta, df) -> str:
	"""The label; the field name after it when another field of the form shares it."""
	label = df.label or df.fieldname
	shared = sum(1 for f in meta.fields if (f.label or f.fieldname) == label) > 1
	return f"{label} ({df.fieldname})" if shared else label


def _meta(doctype):
	if not isinstance(doctype, str) or not doctype or not frappe.db.exists("DocType", doctype):
		raise NotFull("doctype")
	return frappe.get_meta(doctype)


def _esc(text: str) -> str:
	return html.escape(str(text), quote=False)
