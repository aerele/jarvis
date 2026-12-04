"""Document Intake: match the reading to the ERP, then draft (or ask a reviewer).

``finish`` is the last stage of an intake job: merge the trigger's defaults under the
model's reading, resolve Link values, then either create the draft or raise a review
request. Everything that reads ERP data or writes the draft runs as the uploader (never
the rule owner, never Administrator), so the draft holds only values the uploader may
see and exists only if the uploader may create it.

Expected outcomes set the row's final status here and return; unexpected errors raise
and the worker turns them into a Failed row.
"""

import copy
import difflib
import math
import re
from datetime import datetime

import frappe
from frappe import _
from frappe.permissions import get_user_permissions
from frappe.utils import (
	cint,
	escape_html,
	get_datetime,
	getdate,
	validate_email_address,
	validate_phone_number,
	validate_url,
)
from frappe.utils.data import duration_to_seconds

from jarvis._session import impersonate
from jarvis.chat.filebox import attach_file_to_doc
from jarvis.chat.list_filters import escape_like
from jarvis.intake import guards, notify
from jarvis.intake import spec as intake_spec

ACTIVITY = "Jarvis Trigger Activity"
TRIGGER = "Jarvis Trigger"
_CANDIDATES = 3
# Close names are looked up among the newest records only: bounded work per unresolved value.
_CANDIDATE_POOL = 200


class DraftFailed(Exception):
	"""The row has been set to Failed with a safe summary; nothing more to do."""


def _blank(value) -> bool:
	return value is None or (isinstance(value, str) and not value.strip())


# --------------------------------------------------------------------------- #
# Merge and match
# --------------------------------------------------------------------------- #
def merge_values(s, reading: dict) -> dict:
	"""Header values and child rows from the reading, limited to what the spec asked for
	(the model cannot set any other field), with ``defaults`` under them: a read value wins
	only when it is not blank."""
	values = {}
	for fieldname in s.fields:
		values[fieldname] = reading.get(fieldname)
	for fieldname, default in s.defaults.items():
		if _blank(values.get(fieldname)):
			values[fieldname] = default
	if s.table:
		columns = s.table.get("columns") or []
		rows = reading.get(s.table["fieldname"])
		cells = [
			{c: row.get(c) for c in columns}
			for row in (rows if isinstance(rows, list) else [])
			if isinstance(row, dict)
		]
		# An empty row (the model's padding) would insert a blank line item.
		values[s.table["fieldname"]] = [row for row in cells if not all(_blank(v) for v in row.values())]
	return values


def _readable_names(
	doctype: str, filters=None, or_filters=None, fields=None, limit=None, raise_denied: bool = False
) -> list[dict]:
	"""``frappe.get_list`` as the current (uploader) session. No read permission on the
	doctype counts as no records (the value stays unresolved and nothing leaks), unless
	``raise_denied`` asks for the ``PermissionError`` itself."""
	try:
		return frappe.get_list(
			doctype,
			filters=filters,
			or_filters=or_filters,
			fields=fields or ["name"],
			limit_page_length=limit or 0,
		)
	except frappe.PermissionError:
		if raise_denied:
			raise
		return []


def _find_exact(doctype: str, value: str, *, unreadable_ok: bool = False) -> str | None:
	"""The record named ``value`` that the uploader can read. With ``unreadable_ok``, a
	doctype the uploader may not read at all (a Purchase User and UOM) falls back to
	``_exists_exactly``; a readable doctype whose record their User Permissions hide
	stays unresolved."""
	try:
		rows = _readable_names(doctype, filters={"name": value}, limit=1, raise_denied=unreadable_ok)
	except frappe.PermissionError:
		return _exists_exactly(doctype, value)
	return rows[0]["name"] if rows else None


def _exists_exactly(doctype: str, value: str) -> str | None:
	"""``value`` when a record has exactly that name, read WITHOUT permissions on purpose.
	The value came from the uploader's own document, and the insert (run as them) checks the
	same existence without permissions (``get_invalid_links``). Exact names only: never a
	guess or a candidate list, so no other record's name leaks. Never for a sensitive
	doctype (the intake deny-list), a virtual or single one, or a name outside the
	uploader's User Permissions on that doctype."""
	meta = frappe.get_meta(doctype)
	if guards.refused_by_name(doctype) or meta.issingle or meta.get("is_virtual"):
		return None
	allowed = get_user_permissions(frappe.session.user).get(doctype)
	if allowed and value not in {p.get("doc") for p in allowed}:
		return None
	name = frappe.db.get_value(doctype, value, "name")
	# str(): an autoincrement doctype returns an int name.
	return value if name is not None and str(name) == value else None


def _find_close_match(doctype: str, value: str) -> str | None:
	"""One record whose name or title equals ``value`` ignoring case; None when there
	are none or several (a guess between two is worse than a blank)."""
	title_field = frappe.get_meta(doctype).title_field
	fields = ["name"] + ([title_field] if title_field and title_field != "name" else [])
	pattern = escape_like(value)
	or_filters = [[doctype, f, "like", pattern] for f in fields]
	wanted = value.casefold()
	# The LIKE only narrows; the exact comparison below is the real test.
	hits = {
		r["name"]
		for r in _readable_names(doctype, or_filters=or_filters, fields=fields, limit=20)
		if any(str(r.get(f) or "").casefold() == wanted for f in fields)
	}
	return hits.pop() if len(hits) == 1 else None


def _candidates(doctype: str, value: str) -> list[str]:
	rows = _readable_names(doctype, limit=_CANDIDATE_POOL)
	by_fold = {r["name"].casefold(): r["name"] for r in rows}
	close = difflib.get_close_matches(value.casefold(), list(by_fold), n=_CANDIDATES, cutoff=0.6)
	return [by_fold[c] for c in close]


def _resolve_one(doctype: str, value, *, fuzzy: bool, memo: dict) -> tuple[str | None, list[str]]:
	"""(resolved name or None, candidates). As the current session user, except an exact
	name in a doctype they cannot read (``_find_exact``). ``memo``
	lives for one ``resolve_links`` call: a sheet repeating the same value queries once."""
	if _blank(value):
		return None, []
	text = str(value).strip()
	key = (doctype, text, fuzzy)
	if key not in memo:
		memo[key] = _lookup(doctype, text, fuzzy)
	return memo[key]


def _lookup(doctype: str, text: str, fuzzy: bool) -> tuple[str | None, list[str]]:
	# Match fields (a supplier, a customer) never fall back: a counterparty the uploader
	# cannot read stays unresolved.
	name = _find_exact(doctype, text, unreadable_ok=not fuzzy)
	# The database compares names case-insensitively; a field that is not a match field
	# keeps only a value that is the record's name exactly, never a re-cased guess.
	if name and not fuzzy and name != text:
		name = None
	if not name and fuzzy:
		name = _find_close_match(doctype, text)
	return (name, []) if name else (None, _candidates(doctype, text))


_NUMBER_TYPES = {"Int", "Float", "Currency", "Percent"}
_CURRENCY_END = re.compile(
	r"(?i)^[\s\u20b9$\u20ac\u00a3\u00a5]*(?:(?:inr|usd|eur|gbp|rs)\b\.?\s*)?|"
	r"\s*(?:\b(?:inr|usd|eur|gbp|rs)\.?|[\u20b9$\u20ac\u00a3\u00a5])?\s*$"
)
_DATE_TOKENS = {"yyyy": "%Y", "dd": "%d", "mm": "%m"}


def _site_formats() -> tuple[str, str]:
	"""(number format, date format) from System Settings, with Frappe's defaults."""
	return (
		frappe.get_system_settings("number_format") or "#,###.##",
		frappe.get_system_settings("date_format") or "yyyy-mm-dd",
	)


def _separators(number_format: str) -> tuple[str, str]:
	"""(thousands separator, decimal separator) of a System Settings number format.

	``frappe.utils.number_format`` exists on Frappe 16 only; Frappe 15 (and a v15 backport)
	has ``get_number_format_info`` instead, which v16 keeps as a deprecated alias."""
	try:
		from frappe.utils.number_format import NumberFormat
	except ImportError:
		from frappe.utils import get_number_format_info

		decimal, thousands, _precision = get_number_format_info(number_format)
		return thousands, decimal
	info = NumberFormat.from_string(number_format)
	return info.thousands_separator, info.decimal_separator


def _number_pattern(number_format: str) -> re.Pattern:
	"""Regex for a number written in the site's format: optional sign, digits grouped the
	way the format groups them (3-3-3, or 2-2-3 for the Indian format), at most one
	decimal separator that is the format's own. Anything else is not a number."""
	thousands, decimal_separator = _separators(number_format)
	group, decimal = re.escape(thousands), re.escape(decimal_separator)
	if number_format == "#,##,###.##":
		whole = rf"\d{{1,2}}(?:{group}\d{{2}})*{group}\d{{3}}|\d+"
	else:
		whole = rf"\d{{1,3}}(?:{group}\d{{3}})+|\d+"
	# "#.###" and "#,###" have no decimal separator (it is ""): integers only, or an
	# over-long group such as "1.2345" would read as 1234.5.
	fraction = rf"(?:{decimal}(\d+))?" if decimal_separator else "()"
	return re.compile(rf"([+-]?)({whole}){fraction}")


def _number(value, fieldtype: str, number_format: str):
	"""A float/int, or None when ``value`` is not a plain number in the site's format.
	Frappe would turn "N/A" into 0 (and a wrong separator into a wrong value), so anything
	unparseable must stay blank."""
	if isinstance(value, bool) or not isinstance(value, str | int | float):
		return None
	if isinstance(value, str):
		text = value.replace("\u00a0", " ").replace("\u202f", " ")
		text = text.strip()
		sign = text[0] if text[:1] in ("+", "-") else ""
		match = _number_pattern(number_format).fullmatch(sign + _CURRENCY_END.sub("", text[len(sign) :]))
		if not match:
			return None
		digits = match.group(2).replace(_separators(number_format)[0], "")
		number = float(f"{match.group(1)}{digits}.{match.group(3) or 0}")
	else:
		number = float(value)
	if not math.isfinite(number):
		return None
	if fieldtype == "Int" and number != int(number):
		return None
	return int(number) if number == int(number) else number


def _date_format_string(date_format: str) -> str:
	out = date_format.lower()
	for token, code in _DATE_TOKENS.items():
		out = out.replace(token, code)
	return out


_ISO_ZONED = r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})"


def _zoned(text: str, fieldtype: str) -> str | None:
	"""An ISO datetime that carries Z or an offset: a Date keeps the written day, a
	Datetime is moved to the site's time zone (Frappe stores naive local time)."""
	try:
		parsed = datetime.fromisoformat(text.replace(" ", "T", 1))
	except ValueError:
		return None
	if fieldtype == "Date":
		return str(parsed.date())
	from zoneinfo import ZoneInfo

	zone = ZoneInfo(frappe.utils.get_system_timezone())
	return str(parsed.astimezone(zone).replace(tzinfo=None, microsecond=0))


def _date(value, fieldtype: str, date_format: str) -> str | None:
	"""ISO text as is; any other text only in the site's own date format. A guess
	between day-first and month-first would silently store the wrong date."""
	if not isinstance(value, str):
		return None
	text = value.strip()
	if re.fullmatch(_ISO_ZONED, text):
		return _zoned(text, fieldtype)
	if re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?)?", text):
		try:
			return str(getdate(text) if fieldtype == "Date" else get_datetime(text))
		except Exception:
			return None
	fmt = _date_format_string(date_format)
	candidates = [fmt] if fieldtype == "Date" else [f"{fmt} %H:%M:%S", f"{fmt} %H:%M", fmt]
	for candidate in candidates:
		try:
			parsed = datetime.strptime(text, candidate)
		except ValueError:
			continue
		return str(parsed.date() if fieldtype == "Date" else parsed)
	return None


def _clean(df, value):
	"""(cleaned value, reason or None). A reason means the value must stay blank."""
	if _blank(value):
		return None, None
	if isinstance(value, list | dict):
		return None, "unreadable"
	if df.fieldtype in _NUMBER_TYPES:
		number = _number(value, df.fieldtype, _site_formats()[0])
		return (number, None) if number is not None else (None, "not a number")
	if df.fieldtype in ("Date", "Datetime"):
		parsed = _date(value, df.fieldtype, _site_formats()[1])
		return (parsed, None) if parsed else (None, "not a date")
	if df.fieldtype == "Select":
		options = intake_spec.select_options(df)
		# A Select with no options listed accepts anything, as Frappe does.
		return (value, None) if not options or str(value) in options else (None, "not an option")
	if df.fieldtype == "Check":
		flag = _yes_no(value)
		return (flag, None) if flag is not None else (None, "not a yes/no value")
	if df.fieldtype == "Time":
		clock = _time(value)
		return (clock, None) if clock else (None, "not a time")
	if df.fieldtype == "Duration":
		seconds = _duration(value)
		return (seconds, None) if seconds is not None else (None, "not a duration")
	if df.fieldtype == "Rating":
		rating = _rating(value, df)
		return (rating, None) if rating is not None else (None, "not a rating")
	if df.fieldtype in _TEXT_TYPES:
		return _text(df, value)
	return value, None


_TEXT_TYPES = {"Data", "Phone"}
_DEFAULT_DATA_LENGTH = 140


def _text(df, value):
	"""Data and Phone values: within the field's length, and well formed when the field
	says it is an Email, Phone or URL."""
	text = str(value).strip()
	if len(text) > (cint(df.length) or _DEFAULT_DATA_LENGTH):
		return None, "too long"
	kind = df.options if df.fieldtype == "Data" else "Phone"
	if kind == "Email" and not validate_email_address(text):
		return None, "not an email address"
	if kind == "Phone" and not validate_phone_number(text):
		return None, "not a phone number"
	if kind == "URL" and not validate_url(text):
		return None, "not a URL"
	return text, None


def _time(value) -> str | None:
	"""HH:MM or HH:MM:SS (24 hour) as HH:MM:SS, else None."""
	match = re.fullmatch(r"(\d{1,2}):(\d{2})(?::(\d{2}))?", str(value).strip())
	if not match:
		return None
	hour, minute, second = (int(g or 0) for g in match.groups())
	return f"{hour:02d}:{minute:02d}:{second:02d}" if hour < 24 and minute < 60 and second < 60 else None


def _duration(value) -> int | None:
	"""Seconds, from a plain number or '1d 2h 3m 4s' style text, else None."""
	if isinstance(value, bool):
		return None
	if isinstance(value, int | float):
		return int(value) if math.isfinite(value) and value >= 0 else None
	text = str(value).strip()
	if re.fullmatch(r"\d+", text):
		return int(text)
	if re.fullmatch(r"(?:\d+\s*[dhms]\s*)+", text, re.I):
		return int(duration_to_seconds(text))
	return None


def _rating(value, df) -> float | None:
	"""Frappe stores a rating as a fraction of its stars (0 to 1); the prompt asks the model
	for a star count, 0 up to the field's star count (``options``, default 5)."""
	if isinstance(value, bool) or not isinstance(value, int | float | str):
		return None
	try:
		number = float(str(value).strip())
	except ValueError:
		return None
	stars = cint(df.options) or 5
	if not math.isfinite(number) or number < 0 or number > stars:
		return None
	return round(number / stars, 4)


_YES_NO = {"1": 1, "true": 1, "0": 0, "false": 0}


def _yes_no(value) -> int | None:
	"""1 or 0 for 1/0/true/false (any case, bool or text), else None. Frappe would store
	any non-zero text as 1, so "maybe" must stay blank instead of ticking the box."""
	if isinstance(value, bool):
		return int(value)
	if isinstance(value, int | float) and value in (0, 1):
		return int(value)
	if isinstance(value, str):
		return _YES_NO.get(value.strip().casefold())
	return None


def normalise(s, values: dict) -> tuple[dict, list[dict]]:
	"""Header values and child cells made safe to insert: numbers parsed (thousands
	separators and currency signs dropped), dates parsed, lists/dicts refused. Anything
	unusable becomes blank and is listed as ``{field, row, value, candidates, reason}``."""
	meta = frappe.get_meta(s.target)
	table = (s.table or {}).get("fieldname")
	out, problems = dict(values), []

	def clean(df, value, row):
		cleaned, reason = _clean(df, value)
		if reason:
			problems.append(
				{"field": df.fieldname, "row": row, "value": value, "candidates": [], "reason": reason}
			)
		return cleaned

	for fieldname, value in values.items():
		df = meta.get_field(fieldname)
		if fieldname != table and df:
			out[fieldname] = clean(df, value, None)
	child = intake_spec._child_doctype(s)
	if table and child:
		child_meta = frappe.get_meta(child)
		out[table] = [
			{
				k: clean(child_meta.get_field(k), v, i) if child_meta.get_field(k) else v
				for k, v in row.items()
			}
			for i, row in enumerate(values.get(table) or [], start=1)
		]
	return out, problems


def resolve_links(s, values: dict) -> tuple[dict, list[dict]]:
	"""Resolve Link values as the current session user (call inside ``impersonate``).

	Fields in ``s.match``: exact name, else ONE case-insensitive match on the name or
	the title field. Other Link fields (header or child column): only an exact name.
	Values that are not plain numbers, dates or scalars are blanked first (see
	``normalise``). Anything not resolved is blanked and listed as
	``{field, row, value, candidates}`` (``reason`` too for a normalise entry); ``row`` is None for a header field and the
	1-based row number for a child column. Returns ``(new values, unresolved)``."""
	meta = frappe.get_meta(s.target)
	out, unresolved = normalise(s, values)
	memo: dict = {}

	def resolve(df, value, row):
		name, candidates = _resolve_one(
			df.options, value, fuzzy=df.fieldname in s.match and row is None, memo=memo
		)
		if name is None and not _blank(value):
			unresolved.append({"field": df.fieldname, "row": row, "value": value, "candidates": candidates})
		return name

	for df in meta.fields:
		if df.fieldtype == "Link" and df.fieldname in out and not _blank(out[df.fieldname]):
			out[df.fieldname] = resolve(df, out[df.fieldname], None)

	table = (s.table or {}).get("fieldname")
	child = intake_spec._child_doctype(s)
	if table and child:
		child_meta = frappe.get_meta(child)
		rows = []
		for i, row in enumerate(out.get(table) or [], start=1):
			row = dict(row)
			for df in child_meta.fields:
				if df.fieldtype == "Link" and not _blank(row.get(df.fieldname)):
					row[df.fieldname] = resolve(df, row[df.fieldname], i)
			rows.append(row)
		out[table] = rows
	return out, unresolved


# --------------------------------------------------------------------------- #
# What is still missing
# --------------------------------------------------------------------------- #
def _label(meta, fieldname: str) -> str:
	if fieldname == PAGES_FIELD:
		return "Pages"
	df = meta.get_field(fieldname)
	return (df.label if df and df.label else fieldname).strip()


def missing_fields(s, values: dict, unresolved: list[dict]) -> list[dict]:
	"""Mandatory header fields and mandatory child columns (per row) that are blank,
	each ``{field, row, value, candidates, reason}``. Unresolved links were blanked, so
	they appear here through the same blank check, with the reason from ``unresolved``."""
	header, columns = intake_spec.mandatory_fields(s)
	meta = frappe.get_meta(s.target)
	# Mandatory only when its own condition holds for the values read (mandatory_depends_on).
	header += [
		df.fieldname
		for df in meta.fields
		if df.fieldname not in header and intake_spec.depends_mandatory(df, values)
	]
	out = []

	def add(fieldname, row, label):
		hit = next((u for u in unresolved if u["field"] == fieldname and u["row"] == row), None)
		out.append(
			{
				"field": fieldname,
				"row": row,
				"value": hit["value"] if hit else None,
				"candidates": hit["candidates"] if hit else [],
				"reason": _issue_text(label, row, hit),
			}
		)

	for fieldname in header:
		# Frappe fills a fetch_from field on insert once its source link has a value.
		if intake_spec.fetched_from_value(meta.get_field(fieldname), values):
			continue
		if _blank(values.get(fieldname)):
			add(fieldname, None, _label(meta, fieldname))
	table = (s.table or {}).get("fieldname")
	child = intake_spec._child_doctype(s)
	if table and child:
		child_meta = frappe.get_meta(child)
		rows = values.get(table) or []
		if not rows and meta.get_field(table).reqd:
			out.append(
				{
					"field": table,
					"row": None,
					"value": None,
					"candidates": [],
					"reason": f"{_label(meta, table)}: no rows read",
				}
			)
		for i, row in enumerate(rows, start=1):
			row_columns = columns + [
				df.fieldname
				for df in child_meta.fields
				if df.fieldname not in columns and intake_spec.depends_mandatory(df, row)
			]
			for fieldname in row_columns:
				if intake_spec.fetched_from_value(child_meta.get_field(fieldname), row):
					continue
				if _blank(row.get(fieldname)):
					add(fieldname, i, _label(child_meta, fieldname))
	return out


def _issue_text(label: str, row, hit: dict | None) -> str:
	"""One line for a reviewer or the comment: 'Qty, row 3: unreadable',
	'Item BRK-2299: not found, closest BRK-2290'."""
	if hit and hit.get("reason"):
		return f"{label}, row {row}: {hit['reason']}" if row else f"{label}: {hit['reason']}"
	if hit:
		close = ", ".join(hit["candidates"])
		where = f", row {row}" if row else ""
		return f"{label} {hit['value']}{where}: not found" + (f", closest {close}" if close else "")
	return f"{label}, row {row}: unreadable" if row else f"{label}: unreadable"


# --------------------------------------------------------------------------- #
# finish and create
# --------------------------------------------------------------------------- #
def _fail(row, trigger, summary: str, detail: str = "", tell_uploader: bool = True, keep: bool = False):
	"""End the row Failed (``detail`` is a short reason, never raw exception text), mark the
	source record's status field Failed too, tell the uploader (a reviewer's reject sends
	its own notice) and stop the caller. With ``keep`` the row is left exactly as it is
	(a reviewer's answers were refused and the request stays open): only the raise happens."""
	if keep:
		raise DraftFailed(summary)
	row.db_set({"status": "Failed", "summary": summary, "detail": detail[:140]})
	_guarded(_write_back, row, trigger, "Failed", None)
	if tell_uploader:
		notify.row_ended(row, summary)
	raise DraftFailed(summary)


def _load_spec(row):
	trigger = (
		frappe.db.get_value(TRIGGER, row.trigger, intake_spec.TRIGGER_FIELDS, as_dict=True) or frappe._dict()
	)
	return trigger, intake_spec.load(trigger)


def _uploader(row, trigger, keep: bool = False, tell_uploader: bool = True) -> str:
	from jarvis.permissions import is_valid_unattended_owner

	user = row.event_user
	# Checked again here: a review approval can run days after the worker's own check.
	if not is_valid_unattended_owner(user):
		_fail(
			row,
			trigger,
			_("The uploader can't be used for unattended work."),
			tell_uploader=tell_uploader,
			keep=keep,
		)
	return user


def _refuse_target(row, trigger, s, uploader: str, keep: bool, tell_uploader: bool) -> None:
	"""The last gate before an insert, for the worker and a review approval alike: a rule
	saved before the deny-list grew, or edited around validation, must not produce a draft."""
	if guards.refused_doctype(s.target) or intake_spec.sensitive_picks(s) or intake_spec.table_refused(s):
		_fail(row, trigger, guards.TARGET_REFUSED_SUMMARY, tell_uploader=tell_uploader, keep=keep)
	if refusal := guards.create_refusal(uploader, s.target):
		_fail(row, trigger, refusal, tell_uploader=tell_uploader, keep=keep)


def finish(activity, reading: dict) -> None:
	"""Turn the model's reading into a draft or a review request and end the row.

	``reading`` may hold the reserved ``_note`` (for example "Read 10 of 14 pages"); it is
	popped from a copy and appended to the final summary so the uploader sees it."""
	reading = dict(reading)
	note = reading.pop("_note", "") or ""
	try:
		_finish(activity, reading, note)
	except DraftFailed:
		return


def _finish(row, reading: dict, note: str) -> None:
	trigger, s = _load_spec(row)
	uploader = _uploader(row, trigger)
	with impersonate(uploader):
		values, unresolved = resolve_links(s, merge_values(s, reading))
		missing = missing_fields(s, values, unresolved)
	if note and not s.allow_incomplete:
		# A file read in part may lack line items or totals: strict mode never saves it unseen.
		missing = [*missing, _truncated_item(note)]
	if missing and not s.allow_incomplete:
		_review(row, trigger, values, missing, note)
		return
	create(row, values, allow_missing=bool(missing), unresolved=unresolved, note=note)


# Not a field: the one "missing" entry that says the file was read only in part.
PAGES_FIELD = "_pages"


def _truncated_item(note: str) -> dict:
	"""The review entry for a file read in part; ``note`` is ``Read N of M pages``."""
	match = re.search(r"(\d+) of (\d+)", note)
	text = (
		f"Only {match.group(1)} of {match.group(2)} pages read" if match else "Only part of the file was read"
	)
	return {"field": PAGES_FIELD, "row": None, "value": None, "candidates": [], "reason": text}


def _with_note(summary: str, note: str) -> str:
	return f"{summary}. {note}" if note else summary


def _review(row, trigger, values: dict, missing: list[dict], note: str) -> None:
	# Imported late: review imports this module at the top (import cycle).
	from jarvis.intake import review

	approval = review.raise_request(row, values, missing)
	count = len(missing)
	summary = _with_note(f"Waiting for a reviewer: {count} field(s) need a value", note)
	row.db_set({"status": "Needs Review", "approval_request": approval, "summary": summary})
	_guarded(_write_back, row, trigger, "Needs Review", None)
	notify.review_waiting(row, count)


def _has_default(meta, fieldname: str) -> bool:
	"""True when the DocField carries its own default: Frappe fills it on insert, so a blank
	reading is not something the engineer has to check."""
	df = meta.get_field(fieldname)
	return bool(df and df.default not in (None, ""))


def _ignored_blanks(
	s, values: dict, missing: list[dict], unresolved: list[dict]
) -> tuple[list[str], list[str]]:
	"""Lines for the draft's comment, as ``(to_check, blanks)``. ``to_check`` holds every
	mandatory field left blank and each value whose link did not resolve: the engineer has
	to look at these and they are counted. ``blanks`` holds optional header fields and
	optional table columns read as blank ("Label: blank", "Label: blank in rows 1, 2"):
	listed for information, not counted. A blank optional field whose DocField has a
	default is left out (the doctype applies it)."""
	meta = frappe.get_meta(s.target)
	to_check = [m["reason"] for m in missing]
	seen = {(m["field"], m["row"]) for m in missing}
	child = intake_spec._child_doctype(s)
	child_meta = frappe.get_meta(child) if child else None
	for u in unresolved:
		if (u["field"], u["row"]) not in seen:
			label = _label(child_meta if u["row"] else meta, u["field"])
			to_check.append(_issue_text(label, u["row"], u))
			seen.add((u["field"], u["row"]))
	blanks = [
		f"{_label(meta, fieldname)}: blank"
		for fieldname in s.fields
		if (fieldname, None) not in seen
		and _blank(values.get(fieldname))
		and not _has_default(meta, fieldname)
	]
	table = (s.table or {}).get("fieldname")
	if table and child_meta:
		rows = values.get(table) or []
		for fieldname in s.table.get("columns") or []:
			if _has_default(child_meta, fieldname):
				continue
			blank_rows = [
				i
				for i, row in enumerate(rows, start=1)
				if (fieldname, i) not in seen and _blank(row.get(fieldname))
			]
			if blank_rows:
				word = "row" if len(blank_rows) == 1 else "rows"
				blanks.append(
					f"{_label(child_meta, fieldname)}: blank in {word} {', '.join(str(r) for r in blank_rows)}"
				)
	return to_check, blanks


def create(
	activity,
	values: dict,
	*,
	allow_missing: bool,
	unresolved: list[dict] | None = None,
	note: str | None = None,
	keep_row: bool = False,
	tell_uploader: bool = True,
) -> tuple[str, str]:
	"""Insert the draft as the uploader, attach the source file, comment on blanks, end the
	row, write back to the source record and tell the uploader. Returns
	``(doctype, name)``. A permission or validation refusal ends the row Failed and raises
	``DraftFailed`` (callers outside ``finish`` catch it). ``values`` are already resolved;
	``note`` defaults to the one saved with the reading. With ``keep_row`` a refusal raises
	``DraftFailed`` (its text is the reason) and leaves the row, the source record and the
	uploader's bell untouched: a reviewer's approval uses it so the request can stay open.
	``tell_uploader=False`` sends no "failed" bell when a refusal does end the row Failed."""
	row = activity
	trigger, s = _load_spec(row)
	uploader = _uploader(row, trigger, keep_row, tell_uploader)
	_refuse_target(row, trigger, s, uploader, keep_row, tell_uploader)
	unresolved = unresolved or []
	if note is None:
		note = frappe.parse_json(row.get("reading_json") or "{}").get("_note", "") or ""
	with impersonate(uploader):
		missing = missing_fields(s, values, unresolved)
		doc = _existing_draft(row)
		resumed = doc is not None
		if not resumed:
			doc = _insert(row, trigger, s, values, allow_missing, keep_row, tell_uploader)
			# Linked at once: if anything below raises, a retry finds this draft
			# instead of inserting a second one.
			row.db_set({"draft_doctype": doc.doctype, "draft_name": doc.name})
		to_check, blanks = _ignored_blanks(s, values, missing, unresolved)
		field_count = len(to_check)
		lines = to_check + blanks
		mismatch = _total_mismatch(row, doc)
		if mismatch:
			lines.append(mismatch)
		_attach_and_comment(row, doc, lines, resumed, note)
	status = "Needs Review" if missing else "Success"
	summary = f"Draft ready: {doc.doctype} {doc.name}"
	if field_count:
		summary += f" ({field_count} field(s) to check)"
	if mismatch:
		summary += f". {mismatch}"
	row.db_set(
		{
			"status": status,
			"summary": _with_note(summary, note),
			"draft_doctype": doc.doctype,
			"draft_name": doc.name,
		}
	)
	_guarded(_write_back, row, trigger, status, doc.name)
	bell = f"Draft ready: {doc.doctype} {doc.name}" + (f". {mismatch}" if mismatch else "")
	notify.notify(uploader, _with_note(bell, note), doc)
	return doc.doctype, doc.name


def _total_mismatch(row, doc) -> str:
	"""A plain sentence when the file's printed grand total and the draft's differ by more
	than the tolerance (the larger of 1.00 and 0.5 % of the printed total); else ``""``.
	Nothing is said when no total was read (or it is not a number), the target has no
	``grand_total``, or the draft's total was not computed. The draft matches when its
	grand total or its rounded total is within the tolerance."""
	if not doc.meta.get_field("grand_total") or not doc.get("grand_total"):
		return ""
	raw = frappe.parse_json(row.get("reading_json") or "{}").get(intake_spec.DOCUMENT_TOTAL)
	read = _number(raw, "Currency", _site_formats()[0])
	if read is None:
		return ""
	made = doc.get("grand_total")
	rounded = doc.get("rounded_total") if doc.meta.get_field("rounded_total") else None
	tolerance = max(1.0, 0.005 * abs(read))
	if any(abs(total - read) <= tolerance for total in (made, rounded) if total):
		return ""
	return f"Total differs: invoice {read:,.2f}, draft {made:,.2f}"


def existing_draft(row) -> tuple[str, str] | None:
	"""``(doctype, name)`` of the draft an earlier run of this row already made, if it
	still exists (a deleted draft leaves a dangling link on the row)."""
	if (
		row.get("draft_doctype")
		and row.get("draft_name")
		and frappe.db.exists(row.draft_doctype, row.draft_name)
	):
		return row.draft_doctype, row.draft_name
	return None


def _existing_draft(row):
	made = existing_draft(row)
	return frappe.get_doc(*made) if made else None  # a Document, to call add_comment


def _guarded(fn, *args) -> None:
	"""A side step (comment, attach, write-back) must never undo or hide the draft."""
	try:
		fn(*args)
	except Exception:
		frappe.log_error(
			title=f"Jarvis intake: {getattr(fn, '__name__', 'step').strip('_')} failed",
			message=frappe.get_traceback(),
		)


def _already_attached(row, doc) -> bool:
	url = frappe.db.get_value("File", row.source_file, "file_url")
	return bool(
		url
		and frappe.db.exists(
			"File", {"file_url": url, "attached_to_doctype": doc.doctype, "attached_to_name": doc.name}
		)
	)


def _attach_and_comment(row, doc, lines: list[str], resumed: bool, note: str = "") -> None:
	"""Attach the source file and leave one Comment on the blanks (and on a file read in
	part); both are best effort. On a resume the Comment is only added when the first run
	never got to it."""
	attached = {}
	if row.source_file and not (resumed and _already_attached(row, doc)):
		# The attached copy is a new File: capture must not queue it again.
		frappe.flags.jarvis_intake_attach = True
		try:
			attached = attach_file_to_doc(row.source_file, doc.doctype, doc.name)
		except Exception:
			frappe.log_error(title="Jarvis intake: attach failed", message=frappe.get_traceback())
		finally:
			frappe.flags.jarvis_intake_attach = False
	extra = ([note] if note else []) + ([attached["attach_error"]] if attached.get("attach_error") else [])
	has_comment = resumed and frappe.db.exists(
		"Comment",
		{"reference_doctype": doc.doctype, "reference_name": doc.name, "comment_type": "Comment"},
	)
	if (lines or extra) and not has_comment:
		_guarded(doc.add_comment, "Comment", "<br>".join(escape_html(line) for line in lines + extra))


def _fill_taxes(doc) -> None:
	"""Let an ERPNext transaction fill its own missing values (tax template and rows, party
	details) before the insert, as ERPNext does for the documents it maps. A server-side
	insert only runs ``set_missing_values(for_validate=True)``, which picks the template but
	appends no rows, so a draft would keep a template and no tax rows. ERPNext fills only
	what is empty, so read values survive. Does nothing for a target without
	``set_missing_values`` or a ``taxes`` table, or one that already has tax rows."""
	if not (doc.meta.get_field("taxes") and hasattr(doc, "set_missing_values")) or doc.get("taxes"):
		return
	doc.set_missing_values()


def _filled_doc(payload: dict):
	"""The Document for ``payload`` with ERPNext's missing values filled, best effort: the
	fill can raise on a partly read payload, and a draft that used to save without taxes
	must still save. On a failure the fill is rolled back and the Document is rebuilt from
	the payload, since the failed call may have half-changed it."""
	# new_doc, not get_doc: it applies the doctype's and the uploader's defaults (the company
	# first of all) the way a new form does. ERPNext's fill needs the company and would stop
	# with "Please select a Company", because get_doc only gets those defaults inside insert().
	doc = frappe.new_doc(payload["doctype"])
	doc.update({k: v for k, v in copy.deepcopy(payload).items() if k != "doctype"})
	savepoint = "jarvis_intake_fill"
	frappe.db.savepoint(savepoint)
	try:
		_fill_taxes(doc)
	except Exception:
		frappe.db.rollback(save_point=savepoint)
		frappe.log_error(title="Jarvis intake: tax fill skipped", message=frappe.get_traceback())
		return frappe.get_doc(copy.deepcopy(payload))
	frappe.db.release_savepoint(savepoint)
	return doc


def _insert(
	row, trigger, s, values: dict, allow_missing: bool, keep: bool = False, tell_uploader: bool = True
):
	payload = {"doctype": s.target}
	table = (s.table or {}).get("fieldname")
	for fieldname, value in values.items():
		if fieldname == table:
			continue
		if not _blank(value):
			payload[fieldname] = value
	if table:
		payload[table] = [{k: v for k, v in r.items() if not _blank(v)} for r in values.get(table) or []]
	savepoint = "jarvis_intake_draft"
	frappe.db.savepoint(savepoint)
	try:
		doc = _filled_doc(payload)
		doc.insert(ignore_mandatory=allow_missing)
	except frappe.PermissionError:
		frappe.db.rollback(save_point=savepoint)
		_fail(row, trigger, guards.create_refusal_text(s.target), tell_uploader=tell_uploader, keep=keep)
	except frappe.ValidationError as e:
		frappe.db.rollback(save_point=savepoint)
		_fail(
			row,
			trigger,
			_("The draft could not be saved: {0}").format(_short(e)),
			_short(e),
			tell_uploader=tell_uploader,
			keep=keep,
		)
	except Exception as e:
		# A duplicate name or a type error from a hook: nothing half-written stays.
		frappe.db.rollback(save_point=savepoint)
		frappe.log_error(title="Jarvis intake: draft insert failed", message=frappe.get_traceback())
		# The uploader sees the summary; raw exception text (paths, SQL, record values)
		# goes to the manager-only detail and the Error Log, never the summary.
		_fail(
			row,
			trigger,
			_("The draft could not be saved."),
			_short(e),
			tell_uploader=tell_uploader,
			keep=keep,
		)
	return doc


def _short(e: Exception) -> str:
	text = frappe.utils.strip_html(str(e)).strip().splitlines()[0] if str(e).strip() else type(e).__name__
	return text[:140]


def write_back(row, trigger, status: str, draft_name: str | None = None) -> None:
	"""Mark the source record of a Record rule with the row's final state. Called from every
	terminal state (the worker's included), never raises: the row's own state matters more."""
	_guarded(_write_back, row, trigger, status, draft_name)


def _write_back(row, trigger, status: str, draft_name: str | None) -> None:
	"""Record sources only: the two fields the admin configured, set with a plain DB write
	(a system write, outside impersonation: it works even when the uploader cannot write the
	record) and nothing else on the record is touched. A submitted or cancelled record is left
	alone: a quiet DB write there would change a document the books rely on."""
	if trigger.get("intake_source") != "Record" or not row.target_docname:
		return
	record_doctype = trigger.get("intake_record_doctype")
	status_field = trigger.get("intake_status_field")
	link_field = trigger.get("intake_link_field")
	if not record_doctype or not (status_field or link_field):
		return  # nothing configured to write: not even a look at the record
	if cint(frappe.db.get_value(record_doctype, row.target_docname, "docstatus")) in (1, 2):
		# Expected for a rule on submitted records: the books' documents stay as they are.
		# One manager-facing line on the row (never over a failure reason already there).
		if not row.get("detail"):
			row.db_set(
				"detail",
				f"Status not written back: {record_doctype} {row.target_docname} is submitted or cancelled.",
			)
		return
	meta = frappe.get_meta(record_doctype)
	updates = {}
	if status_field and meta.has_field(status_field):
		updates[status_field] = status
	if link_field and draft_name and meta.has_field(link_field):
		updates[link_field] = draft_name
	if updates:
		frappe.db.set_value(record_doctype, row.target_docname, updates, update_modified=False)
