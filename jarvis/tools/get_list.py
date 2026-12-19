import re
from typing import NamedTuple

import frappe
from frappe.model import get_permitted_fields

from jarvis.exceptions import (
	InvalidArgumentError,
	PermissionDeniedError,
	ResultTooLargeError,
)
from jarvis.tools._secret_guard import (
	is_secret_doctype,
	refuse_secret_doctype,
	refuse_secret_fields,
	secret_fields_reachable,
	strip_secret_fields,
)

MAX_LIMIT = 1000
LIST_PAGE_V1 = "list-page-v1"

# Row guard: refuse a result over this size unless the caller passes
# ``confirm_large=True``. Sits below ``MAX_LIMIT`` (the hard ceiling on
# Frappe's ``limit`` parameter) and above the default ``limit=20`` so
# narrow queries fit silently and only the agent's wide ``limit=N``
# calls trigger the guard. See ``ResultTooLargeError`` for the
# 2026-06-22 outage that motivated this.
ROW_GUARD = 200

_CHILD_TABLE_FIELDTYPES = ("Table", "Table MultiSelect")


class ListRows(NamedTuple):
	"""What ``_list_rows`` read: the rows, whether a row past ``limit`` matched, and
	the effective ``order_by``."""

	rows: list[dict]
	has_more: bool
	order_by: str | None


class RequestedFieldsDeniedError(PermissionDeniedError):
	"""A requested SELECT field the caller cannot read. ``fields`` names them, so a
	caller with its own audience (the dashboard runner) can word the message itself."""

	def __init__(self, doctype: str, fields: list[str]):
		super().__init__(
			f"no read permission on field(s) {', '.join(fields)} of {doctype}; ask again without them"
		)
		self.fields = fields


# One pass over a SQL-ish fragment: a single-quoted literal, a double-quoted or
# backtick-quoted name, or a bare identifier. Each branch is unambiguous (an
# unterminated single quote matches nothing and its text is scanned), so the scan is
# linear.
_TOKEN = re.compile(r"'[^']*'|\"[^\"]*\"?|`[^`]*`?|[A-Za-z_][A-Za-z0-9_]*")
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
# Anything after which this scanner and MariaDB could disagree on where a quote opens
# or closes: SQL comments and a backslash (an escaped quote). See ``_idents``.
_QUOTE_TRICKS = ("--", "#", "/*", "\\")


def _idents(text) -> list[str]:
	"""The identifiers a SQL-ish fragment reads (``rate desc``, ``max(rate)``,
	```tabX`.`rate```), in order, once each. A trailing ``as <alias>``, function
	names (an identifier right before ``(``) and a plain single-quoted string
	literal are not reads.

	This is a permission guard, so it fails closed. Only a plain ``'literal'`` is
	skipped. Double-quoted text is scanned like a backtick name (on PostgreSQL it
	quotes an identifier, and ``"'"`` must never open a single-quote literal that
	swallows a real field). A fragment with a comment marker or a backslash may
	read quotes differently from MariaDB, so nothing in it is skipped, the trailing
	alias included: every identifier counts, which can only deny more."""
	text = str(text)
	if any(trick in text for trick in _QUOTE_TRICKS):
		# Not even the alias is stripped: a comment can hide where the alias starts.
		return list(dict.fromkeys(_calls_removed(text, _IDENT.finditer(text))))
	text = _without_alias(text)
	names = []
	for match in _TOKEN.finditer(text):
		token = match.group()
		if token[0] == "'":
			continue
		if token[0] in '`"':
			names += _IDENT.findall(token)
		else:
			names += _calls_removed(text, [match])
	return list(dict.fromkeys(names))


def _calls_removed(text: str, matches) -> list[str]:
	"""The matched identifiers that are not a function name (right before ``(``)."""
	return [m.group() for m in matches if not text.startswith("(", m.end())]


def _without_alias(text: str) -> str:
	"""``name as n`` -> ``name``; also ``as `n```. Scans from the right only."""
	text = text.rstrip()
	if text.endswith("`"):
		start = text.rfind("`", 0, len(text) - 1)
		head = text[:start] if start > 0 else ""
	else:
		start = len(text)
		while start and (text[start - 1].isalnum() or text[start - 1] == "_"):
			start -= 1
		head = text[:start]
	stripped = head.rstrip()
	if (
		len(stripped) > 3
		and len(stripped) < len(head)
		and stripped[-2:].lower() == "as"
		and stripped[-3].isspace()
	):
		return stripped[:-2]
	return text


def _filter_fieldnames(filters) -> set:
	"""The field each filter condition tests, from Frappe's filter shapes:
	``{field: value}``, ``[[field, op, value]]``, ``[[doctype, field, op, value]]``,
	a single ``[field, op, value]``, or the same as a JSON string. Only the field
	position is read, so a filter VALUE that happens to spell a field name is not
	mistaken for a reference."""
	if isinstance(filters, str):
		try:
			filters = frappe.parse_json(filters)
		except Exception:
			return set()
	refs = []
	if isinstance(filters, dict):
		refs = list(filters)
	elif isinstance(filters, list | tuple) and filters:
		conditions = filters if isinstance(filters[0], list | tuple | dict) else [filters]
		for cond in conditions:
			if isinstance(cond, dict):
				refs += list(cond)
			elif isinstance(cond, list | tuple) and cond:
				refs.append(cond[1] if len(cond) >= 4 else cond[0])
	names = set()
	for ref in refs:
		if isinstance(ref, str) and ref.strip():
			names.add(ref.replace("`", "").rsplit(".", 1)[-1].strip())
	return names


def _aggregate_fieldnames(fields) -> set:
	"""Identifiers inside aggregate / function select entries (``{"MAX": "rate"}``,
	``"max(rate)"``, ``"sum(rate) as total"``). A plain field name is left to
	Frappe, which drops a permlevel-denied SELECT field on its own."""
	names = set()
	for entry in fields or []:
		if isinstance(entry, dict) or (isinstance(entry, str) and "(" in entry):
			names.update(_entry_fieldnames(entry))
	return names


def assert_child_query_fields_readable(doctype, parent_doctype, fields, filters, order_by) -> None:
	"""Refuse a child-table filter / sort / aggregate on a field the caller cannot
	read through ``parent_doctype``.

	Frappe's query engine checks a child's SELECT fields against
	``parent_doctype``, but passes NO parent to the field check for filters,
	``order_by`` and aggregate arguments - and a child DocType has no permissions
	of its own, so that check is skipped. ``get_list("Delivery Note Item",
	fields=[{"MAX": "rate"}], parent_doctype="Delivery Note")`` therefore returned
	a rate the caller cannot see, and filtering or sorting on it leaked it too.
	Until core passes the parent there, enforce it here."""
	if not parent_doctype or frappe.session.user == "Administrator":
		return
	meta = frappe.get_meta(doctype)
	if not meta.istable:
		return
	levels = set(meta.get_permlevel_access(permission_type="read", parenttype=parent_doctype))
	denied = {df.fieldname for df in meta.fields if df.permlevel and df.permlevel not in levels}
	if not denied:
		return
	referenced = _filter_fieldnames(filters) | set(_idents(order_by or "")) | _aggregate_fieldnames(fields)
	hit = sorted(referenced & denied)
	if hit:
		raise PermissionDeniedError(
			f"no read permission on {doctype} field(s) {', '.join(hit)} through {parent_doctype}, "
			"so they cannot be filtered, sorted or aggregated on"
		)


def assert_no_secret_read(doctype: str, fields, filters, order_by) -> None:
	"""Refuse a read of a credentials doctype, and a select / filter / sort on a secret
	field (``api_key like 'a%'`` leaks the key one character at a time). Every name is
	checked against the doctype AND every doctype it links or nests, always: a dotted
	``link_field.field``, a ``[doctype, field, op, value]`` condition and a
	```tabOther`.field`` reference all read another table, and guessing which shape was
	used is how a guard gets bypassed. Runs before the permission check, so no role
	changes the answer."""
	refuse_secret_doctype(doctype)
	if isinstance(fields, str):
		fields = [fields]
	named = _filter_fieldnames(filters) | set(_idents(order_by or ""))
	for entry in fields or []:
		named.update(_entry_fieldnames(entry))
	refuse_secret_fields(doctype, named, reachable=True)
	for other in _other_doctypes(doctype, fields, filters, order_by):
		refuse_secret_doctype(other)
		refuse_secret_fields(other, named)
	_assert_deleted_copy_is_scoped(doctype, fields, filters, named)


def _assert_deleted_copy_is_scoped(doctype: str, fields, filters, named: set) -> None:
	"""A Deleted Document row keeps the whole deleted record as JSON in ``data``. Reading
	it (or ``*``) is allowed only with a filter that pins ``deleted_doctype`` to doctypes
	that are not credential stores. Decided from the request, before the query, so an
	alias on the column cannot hide it."""
	if doctype.casefold() != "deleted document":
		return
	star = any(isinstance(f, str) and f.strip().endswith("*") for f in fields or [])
	if not star and "data" not in {name.casefold() for name in named}:
		return
	pinned = _pinned_deleted_doctypes(filters)
	# The database compares names without regard to case or trailing spaces, so a value
	# counts only when it is, letter for letter, the stored name of a real DocType.
	exact = [name for name in pinned if frappe.db.get_value("DocType", name, "name") == name]
	if not pinned or len(exact) != len(pinned) or any(is_secret_doctype(n, wide=True) for n in exact):
		raise PermissionDeniedError(
			"Reading the saved copy of deleted records needs a filter on deleted_doctype "
			"(equal to, or in, the doctypes you want), and never a credentials doctype."
		)


def _pinned_deleted_doctypes(filters) -> list:
	"""The doctypes an ``=`` or ``in`` filter on ``deleted_doctype`` allows, else []."""
	if isinstance(filters, str):
		try:
			filters = frappe.parse_json(filters)
		except Exception:
			return []
	conditions = []
	if isinstance(filters, dict):
		conditions = [[key, value] for key, value in filters.items()]
	elif isinstance(filters, list | tuple) and filters:
		conditions = filters if isinstance(filters[0], list | tuple) else [filters]
	for cond in conditions:
		if not isinstance(cond, list | tuple) or len(cond) < 2:
			continue
		parts = list(cond[1:] if len(cond) >= 4 else cond)
		if not isinstance(parts[0], str) or parts[0].replace("`", "").rsplit(".", 1)[-1] != "deleted_doctype":
			continue
		value = parts[1:]
		if len(value) == 1 and isinstance(value[0], list | tuple) and len(value[0]) == 2:
			value = list(value[0])  # {field: [op, operand]}
		if len(value) == 1 and isinstance(value[0], str):
			return [value[0]]
		if len(value) == 2 and value[0] in ("=", "=="):
			return [value[1]] if isinstance(value[1], str) else []
		if len(value) == 2 and str(value[0]).lower() == "in" and isinstance(value[1], list | tuple):
			return (
				[v for v in value[1] if isinstance(v, str)]
				if all(isinstance(v, str) for v in value[1])
				else []
			)
	return []


_TABLE_REF = re.compile(r"`?tab([^`.\"']+?)`?\s*\.")


def _other_doctypes(doctype: str, fields, filters, order_by) -> set:
	"""Doctypes a read names besides its own: the first element of a four-part filter
	condition, and every ```tabName``` table reference in the select, filters or sort."""
	found = set(_TABLE_REF.findall(f"{fields} {filters} {order_by}"))
	if isinstance(filters, str):
		try:
			filters = frappe.parse_json(filters)
		except Exception:
			filters = None
	if isinstance(filters, list | tuple):
		for cond in filters:
			if isinstance(cond, list | tuple) and len(cond) >= 4 and isinstance(cond[0], str):
				found.add(cond[0])
	found.discard(doctype)
	return {name for name in found if frappe.db.exists("DocType", name)}


def strip_selected_secrets(doctype: str, fields, rows: list) -> list:
	"""``rows`` without secret fields when the select was a ``*``, which names none. A
	``*`` can be qualified with another table, so the secret names of every doctype this
	one reaches are dropped, not only its own."""
	if any(isinstance(f, str) and f.strip().endswith("*") for f in fields or []):
		reachable = secret_fields_reachable(doctype)
		for row in rows:
			strip_secret_fields(doctype, row)
			for name in reachable:
				row.pop(name, None)
	return rows


def _child_table_parents(doctype: str) -> list[str]:
	"""DocTypes that own ``doctype`` as a child table (via a Table field).

	Frappe derives a child DocType's read permission from its parent, so when a
	caller queries a child table without a parent we surface the candidate
	parents to point them at ``parent_doctype``. Reads schema metadata via
	``frappe.get_all`` (permissions bypassed) - ``DocField`` is itself a child
	table, so ``get_list`` here would hit the very wall we are explaining.
	Checks both standard fields (``DocField``) and ``Custom Field`` (``dt``).
	"""
	parents = frappe.get_all(
		"DocField",
		filters={"fieldtype": ["in", _CHILD_TABLE_FIELDTYPES], "options": doctype},
		pluck="parent",
	)
	parents += frappe.get_all(
		"Custom Field",
		filters={"fieldtype": ["in", _CHILD_TABLE_FIELDTYPES], "options": doctype},
		pluck="dt",
	)
	return list(dict.fromkeys(parents))


def _readable_child_parents(doctype: str) -> list[str]:
	"""Owning parents of child ``doctype`` the current user can read it THROUGH.

	A child (istable) DocType carries no permissions of its own; Frappe derives
	its read access from a parent via ``has_permission(child, parent_doctype=P)``.
	This factors the F1 readable-parent comprehension - ``_child_table_parents``
	filtered to the parents the caller actually has that derived read on,
	order-preserving. Shared by ``query.py``'s step-3 DocType gate, its field-ACL
	resolver (``_permitted_read_fields``) and its record-level scoping-parent
	resolver, so all three agree on which parents a child is reachable through.
	"""
	return [
		p
		for p in _child_table_parents(doctype)
		if frappe.has_permission(doctype, ptype="read", parent_doctype=p)
	]


def assert_child_table_field_readable(child_doctype: str, parent_doctype: str) -> None:
	"""Refuse a read of ``child_doctype`` rows through ``parent_doctype`` when the
	parent's Table field holding them sits at a permlevel the caller cannot read.

	Read on the parent DocType only covers permlevel 0. A Table field at a higher
	permlevel hides its rows from a caller without read at that level on the
	parent, and a child DocType has no permissions to say so itself. Every Table
	field on the parent that points at the child must be readable: the child rows
	do not record which field a caller reached them through (``parentfield`` is
	not filtered here), so one hidden field is enough to refuse. Shared by
	``get_list`` and the ``query`` tool's child record gate. Administrator skips."""
	if frappe.session.user == "Administrator":
		return
	parent_meta = frappe.get_meta(parent_doctype)
	levels = None
	hidden = []
	for df in parent_meta.fields:
		if df.fieldtype not in _CHILD_TABLE_FIELDTYPES or df.options != child_doctype:
			continue
		if not df.permlevel:
			continue
		if levels is None:
			levels = set(parent_meta.get_permlevel_access("read"))
		if df.permlevel not in levels:
			hidden.append(df.fieldname)
	if hidden:
		raise PermissionDeniedError(
			f"no read permission on {child_doctype} through {parent_doctype}: its table "
			f"field(s) {', '.join(sorted(hidden))} are restricted by permission level"
		)


def get_list(
	doctype: str,
	fields: list[str] | None = None,
	filters: dict | list | None = None,
	order_by: str | None = None,
	limit: int = 20,
	confirm_large: bool = False,
	parent_doctype: str | None = None,
	list_mode: str | None = None,
	start: int = 0,
) -> list[dict] | dict:
	"""List documents with filters.

	``list_mode="list-page-v1"`` opts into a rows/coverage envelope and ``start``
	offset (0..100000); omitted mode preserves the legacy bare list. Plain fields
	and deterministic ordering are required in paged mode. A permission-aware
	limit+1 query detects more rows without a separate count. ``complete`` means
	one initial page exhausted the readable query, never business completion.
	Offsets are live, not snapshot cursors. The agent response-budget guard can
	shorten a page and adjusts coverage to resume at the first omitted row.
	The canonical specimens in tests/fixtures/list-page-v1.json are shared with
	the runtime tool plugin; evolve producer and consumer tests together.

	Frappe's get_list applies per-user record permissions automatically.
	We additionally enforce DocType-level read permission and cap the limit.

	Child (Table) DocTypes have no permissions of their own - Frappe derives
	their access from a parent DocType. To read child rows (e.g. a Timesheet's
	``time_logs``) pass ``parent_doctype`` (the owning DocType) and usually
	filter by ``parent``; permission is then derived from the parent. Calling
	get_list on a child DocType without ``parent_doctype`` raises
	``InvalidArgumentError``. Note child tables lack parent-only fields (e.g.
	employee/date live on ``Timesheet``, not ``Timesheet Detail``) - to filter
	or aggregate by those, query the parent with a join via the ``query`` tool
	or use ``run_report``.

	Row guard: results above ``ROW_GUARD`` (200) rows raise
	``ResultTooLargeError`` unless ``confirm_large=True``. The agent
	should respond by narrowing the filter, aggregating the question
	via ``query``, or - for genuine export workflows - retrying
	with ``confirm_large=True``.
	"""
	listed = _list_rows(
		doctype,
		fields=fields,
		filters=filters,
		order_by=order_by,
		limit=limit,
		confirm_large=confirm_large,
		parent_doctype=parent_doctype,
		list_mode=list_mode,
		start=start,
	)
	rows = listed.rows
	if list_mode != LIST_PAGE_V1:
		return rows
	next_start = start + len(rows) if listed.has_more and start + len(rows) <= 100_000 else None
	return {
		"list_contract": LIST_PAGE_V1,
		"rows": rows,
		"coverage": {
			"start": start,
			"limit": limit,
			"returned": len(rows),
			"has_more": bool(listed.has_more),
			"next_start": next_start,
			"complete": start == 0 and not listed.has_more,
			"order_by": listed.order_by,
			"scope": "current user's readable matching records at query time",
		},
		"note": "This is a live query, not a snapshot or a total count. Keep filters, fields and order unchanged when paging. Later pages do not prove earlier rows were read. Reconcile expected records and states before claiming workflow completion. If has_more is true but next_start is null, use a narrower query or report.",
	}


def _list_rows(
	doctype: str,
	fields: list[str] | None = None,
	filters: dict | list | None = None,
	order_by: str | None = None,
	limit: int = 20,
	confirm_large: bool = False,
	parent_doctype: str | None = None,
	list_mode: str | None = None,
	start: int = 0,
	*,
	probe: bool = False,
) -> ListRows:
	"""Validate, permission-check and read the rows of a ``get_list`` call.

	Returns ``ListRows``; ``order_by`` is the effective sort
	(normalized in paged mode). Shared by the public tool and the dashboard runner.
	``has_more`` is only known when one row past ``limit`` was read: always in paged
	mode, and in ``probe`` mode, which the dashboard runner uses for its ``complete``
	flag. A probe also refuses a requested field (aggregate arguments included) the
	caller cannot read: Frappe drops such a field silently, and an empty answer must
	never read as a complete one. A probe is not paged: ``start`` stays 0.
	"""
	if not doctype:
		raise InvalidArgumentError("doctype is required")
	if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0 or limit > MAX_LIMIT:
		raise InvalidArgumentError(f"limit must be between 1 and {MAX_LIMIT}")

	if list_mode not in (None, LIST_PAGE_V1):
		# A near-miss must not quietly lose the coverage the caller asked for.
		raise InvalidArgumentError(f"list_mode must be omitted or {LIST_PAGE_V1!r}, got {list_mode!r}")
	paged = list_mode == LIST_PAGE_V1
	if isinstance(start, bool) or not isinstance(start, int) or not 0 <= start <= 100_000:
		raise InvalidArgumentError("start must be an integer between 0 and 100000")
	if start and not paged:
		raise InvalidArgumentError("Continuation requires list-page-v1 mode; restart or use a report.")
	if paged:
		if fields is not None and not isinstance(fields, list):
			raise InvalidArgumentError("Paged fields must be a list of plain record fields.")
		if order_by is not None and not isinstance(order_by, str):
			raise InvalidArgumentError("Paged order_by must be a string.")
		if any(
			not isinstance(f, str)
			or not re.fullmatch(r"\*|[A-Za-z_][A-Za-z0-9_]*(?:\s+as\s+[A-Za-z_][A-Za-z0-9_]*)?", f, re.I)
			for f in fields or []
		):
			raise InvalidArgumentError(
				"Paged get_list requires plain record fields (optional aliases); use query or run_report for expressions/aggregates/distinct."
			)
		parts = [part.strip() for part in (order_by or "name asc").split(",")]
		if not all(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*(?:\s+(?:asc|desc))?", part, re.I) for part in parts):
			raise InvalidArgumentError("Paged order_by requires plain field names with optional asc/desc.")
		keys = [(part.split()[0], (part.split() + ["asc"])[1].lower()) for part in parts]
		if not any(field.lower() == "name" for field, _ in keys):
			# Same direction as the last key: a mixed asc/desc sort cannot use an index.
			keys.append(("name", keys[-1][1]))
			parts.append(f"name {keys[-1][1]}")
		order_by = ", ".join(parts)
		# Frappe 15 passes a caller's order_by through as written, so a bare `name` is
		# ambiguous once a child-table filter joins a second table (MariaDB 1052).
		query_order_by = ", ".join(f"`tab{doctype}`.`{field}` {direction}" for field, direction in keys)

	assert_no_secret_read(doctype, fields, filters, order_by)

	if frappe.get_meta(doctype).istable:
		if not parent_doctype:
			parents = _child_table_parents(doctype)
			hint = f" (e.g. parent_doctype='{parents[0]}')" if parents else ""
			raise InvalidArgumentError(
				f"'{doctype}' is a child table; pass parent_doctype{hint} and filter by "
				f"parent, or query its parent with a join via the `query` tool / use "
				f"run_report. Child tables lack parent-only fields like employee/date."
			)
	else:
		# parent_doctype only makes sense for child tables; drop a stray value so
		# it never turns a normal query into a "DocType <x> not found" error.
		parent_doctype = None

	if not frappe.has_permission(doctype, ptype="read", parent_doctype=parent_doctype):
		if doctype == "Comment":
			from jarvis.tools.get_comments import COMMENT_REDIRECT_HINT

			raise PermissionDeniedError(f"no read permission on Comment. {COMMENT_REDIRECT_HINT}")
		raise PermissionDeniedError(f"no read permission on {doctype}")
	if parent_doctype:
		assert_child_table_field_readable(doctype, parent_doctype)
	assert_child_query_fields_readable(doctype, parent_doctype, fields, filters, order_by)

	if paged:
		# Sort keys too: the qualified form must not slip past Frappe's own sort gate.
		_assert_requested_fields_readable(doctype, parent_doctype, [*(fields or []), *(f for f, _ in keys)])
	elif probe:
		_assert_requested_fields_readable(doctype, parent_doctype, fields)

	read_extra = paged or probe
	page_args = {"limit_start": start} if paged else {}
	rows = frappe.get_list(
		doctype,
		fields=fields or ["name"],
		filters=filters or {},
		order_by=query_order_by if paged else order_by,
		limit=limit + 1 if read_extra else limit,
		parent_doctype=parent_doctype,
		**page_args,
	)
	strip_selected_secrets(doctype, fields, rows)
	has_more = read_extra and len(rows) > limit
	if read_extra:
		rows = rows[:limit]
	if len(rows) > ROW_GUARD and not confirm_large:
		raise ResultTooLargeError(
			row_count=len(rows),
			limit=ROW_GUARD,
			tool="get_list",
		)
	return ListRows(rows, has_more, order_by)


def _assert_requested_fields_readable(doctype: str, parent_doctype: str | None, fields: list | None) -> None:
	"""Frappe drops a SELECT field it cannot select without saying so, and returns
	no rows at all when it drops every one. A page must not report that as complete.
	Field names inside aggregate arguments (``sum(x) as t``) count as requested. The
	ORM selects no virtual column, so a requested virtual field is refused here too."""
	meta = frappe.get_meta(doctype)
	requested = []
	for entry in fields or []:
		requested += [name for name in _entry_fieldnames(entry) if meta.has_field(name)]
	requested = list(dict.fromkeys(requested))
	if not requested:
		return
	virtual = [name for name in requested if meta.get_field(name).is_virtual]
	if virtual:
		raise InvalidArgumentError(
			f"field(s) {', '.join(virtual)} of {doctype} are virtual and cannot be selected"
		)
	permitted = set(get_permitted_fields(doctype, parenttype=parent_doctype))
	denied = [name for name in requested if name not in permitted]
	if denied:
		raise RequestedFieldsDeniedError(doctype, denied)


def _entry_fieldnames(entry) -> list[str]:
	"""Fields a select entry reads, in order: ``name as n`` -> name,
	``sum(x) as t`` -> x, ``{"MAX": "rate"}`` -> rate. Functions and aliases are not reads."""
	if isinstance(entry, dict):
		return list(dict.fromkeys(name for value in entry.values() for name in _idents(value)))
	if isinstance(entry, str):
		return _idents(entry)
	return []
