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
	holds_secrets,
	refuse_secret_doctype,
	refuse_secret_fields,
	scrub_version_data,
	secret_fields,
	strip_secret_fields,
)

MAX_LIMIT = 1000
LIST_PAGE_V1 = "list-page-v1"
_PAGE_NOTE = "This is a live query, not a snapshot or a total count. Keep filters, fields and order unchanged when paging. Later pages do not prove earlier rows were read. Reconcile expected records and states before claiming workflow completion. If has_more is true but next_start is null, use a narrower query or report."

# Models have told people they lack access when a filter simply matched nothing. Rows the
# caller may not read are dropped silently, so this must not claim that no record exists.
EMPTY_NOTE = (
	"Nothing the user can see matches these filters. An empty answer alone is not evidence of missing "
	"access, so do not claim that from it. Say that no records they can see matched, name the filters "
	"and the exact date window, and offer to widen it."
)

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


def _filter_conditions(filters):
	"""Frappe's filter shapes as ``[(doctype or None, field, (op, value))]``:
	``{field: value}``, ``[[field, op, value]]``, ``[[doctype, field, op, value]]``, a
	single ``[field, op, value]``, or the same as a JSON string. ``None`` when the
	filters cannot be read (a caller that guards access must then refuse)."""
	if isinstance(filters, str):
		try:
			filters = frappe.parse_json(filters)
		except Exception:
			return None
	if not filters:
		return []
	if isinstance(filters, dict):
		return _dict_conditions(filters)
	if not isinstance(filters, list | tuple):
		return None
	conditions = filters if isinstance(filters[0], list | tuple | dict) else [filters]
	found = []
	for cond in conditions:
		if isinstance(cond, dict):
			found += _dict_conditions(cond)
		elif isinstance(cond, list | tuple) and not cond:
			continue  # an empty condition filters nothing
		elif isinstance(cond, list | tuple):
			if len(cond) >= 4:
				if not isinstance(cond[0], str):
					return None
				found.append((cond[0], cond[1], tuple(cond[2:])))
			elif len(cond) == 3:
				found.append((None, cond[0], tuple(cond[1:])))
			else:
				found.append((None, cond[0], ("=", *cond[1:])))
		else:
			return None
	# A wrapped group puts a list where the field goes: it cannot be checked.
	return found if all(isinstance(field, str) for _, field, _ in found) else None


def _dict_conditions(filters: dict) -> list:
	return [
		(None, key, tuple(value) if isinstance(value, list | tuple) else ("=", value))
		for key, value in filters.items()
	]


def _filter_fieldnames(filters) -> set:
	"""The field each filter condition tests. Only the field position is read, so a
	filter VALUE that happens to spell a field name is not mistaken for a reference."""
	conditions = _filter_conditions(filters)
	if conditions is None:
		raise InvalidArgumentError("filters must be a dict, a list of conditions or their JSON.")
	names = set()
	for _, ref, _ in conditions:
		if ref.strip():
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


_STAR_PART = re.compile(r"(?:(`[^`]+`|[A-Za-z_]\w*)\s*\.\s*)?\*")
# ``qty * rate``: a star with an operand on each side multiplies, it selects no column.
_ARITHMETIC_STAR = re.compile(r"(?<=[\w`)])\s*\*\s*(?=[\w`(])")
# ``a.b.c``: a second qualifier this scanner would read differently from MariaDB.
_DOUBLE_QUALIFIED = re.compile(r"\.\s*(?:`[^`]*`|\w+)\s*\.")
_WORD = re.compile(r"[A-Za-z_]\w*")
_FUNCTION_STAR = re.compile(r"[A-Za-z_]\w*\s*\(\s*\*\s*\)")
_COUNT_STAR = re.compile(r"[A-Za-z_]\w*\s*\(\s*\*\s*\)(?:\s+as\s+\S+)?", re.I)
_QUALIFIED = re.compile(r"(`[^`]+`|[A-Za-z_]\w*)\s*\.\s*(`[^`]*`|[A-Za-z_]\w*)")
_UNRESOLVED = object()


def assert_no_secret_read(doctype: str, fields, filters, order_by, parent_doctype=None) -> None:
	"""Refuse a read of a credentials doctype, and a select / filter / sort on a secret
	field (``api_key like 'a%'`` leaks the key one character at a time). Each reference
	is checked against the doctype it reads: the read doctype for a bare name, the link
	target for ``link_field.field``, the named table for ```tabOther`.field`` and a
	four-part filter. A reference that cannot be resolved is refused when its field is
	secret on the read doctype or on a doctype the request names. Runs before the
	permission check, so no role changes the answer. ``get_list`` has no ``or_filters``
	or ``group_by``; this covers every argument it does take."""
	refuse_secret_doctype(doctype)
	# A parent_doctype that does not exist is ignored here, as it always was for a
	# doctype that is not a child table; the child-table path rejects it later.
	if not isinstance(parent_doctype, str) or _doctype_named(parent_doctype) is _UNRESOLVED:
		parent_doctype = None
	if parent_doctype:
		refuse_secret_doctype(parent_doctype)
	# Frappe reads a flat list such as ["name", "like", x] as the FIELDS of the query and
	# the fields as its filters, so what is checked here would not be what runs.
	if isinstance(filters, list) and len(filters) > 1 and isinstance(filters[0], str):
		raise InvalidArgumentError("Pass filters as a list of conditions, [[field, op, value]], or a dict.")
	entries = _select_entries(fields)
	conditions = _filter_conditions(filters)
	if conditions is None:
		raise InvalidArgumentError("filters must be a dict, a list of conditions or their JSON.")
	if order_by is not None and not isinstance(order_by, str):
		raise InvalidArgumentError("order_by must be a string.")
	_refuse_foreign_star(doctype, entries)

	selected = _select_refs(doctype, entries)
	tested = []  # filtered or sorted on
	for explicit, ref, _ in conditions:
		for qualifier, name in _text_refs(ref):
			tested.append((_table_of(doctype, qualifier, explicit), name))
	for qualifier, name in _text_refs(order_by or ""):
		tested.append((_table_of(doctype, qualifier), name))
	refs = selected + tested

	own, unresolved, named = set(), set(), {doctype}
	if isinstance(parent_doctype, str) and parent_doctype:
		named.add(parent_doctype)
	for table, name in refs:
		if table is None:
			own.add(name)
		elif table is _UNRESOLVED:
			unresolved.add(name)
		else:
			named.add(table)
			refuse_secret_doctype(table)
			refuse_secret_fields(table, [name])
			if name == "*" and secret_fields(table):
				raise PermissionDeniedError(f"{table} has credential fields; select them by name, not *.")
	# A bare name reads the doctype's own column, but once the request names another
	# table the database may resolve it there, so it is checked against each of them.
	for target in named:
		refuse_secret_fields(target, own | unresolved)
	_assert_deleted_copy_is_scoped(doctype, entries, own, conditions)
	_assert_version_data_is_scrubbable(doctype, entries, selected, tested)


def _select_entries(fields) -> list:
	if fields is None:
		return []
	if isinstance(fields, str):
		return [fields]
	if isinstance(fields, list | tuple | set):
		return list(fields)
	raise InvalidArgumentError("fields must be a list of field names.")


def _star_parts(entry) -> list[str]:
	"""The ``*`` pieces of a select entry. An entry may hold several comma-separated
	fields (Frappe splits it), so ``"*, name"`` is a star; ``count(*)`` selects no column."""
	if not isinstance(entry, str):
		return []
	# ``ifnull(count(*), 0)``: a function over ``*`` counts rows wherever it is nested.
	parts = (part.strip() for part in _FUNCTION_STAR.sub(" ", entry).split(","))
	return [
		part for part in parts if "*" in _ARITHMETIC_STAR.sub(" ", part) and not _COUNT_STAR.fullmatch(part)
	]


def _selects_star(fields) -> bool:
	return any(_star_parts(entry) for entry in _select_entries(fields))


def _refuse_foreign_star(doctype: str, entries: list) -> None:
	"""``*`` selects the read doctype's own columns; a qualified one (```tabOther`.*``,
	``link.*``) would select another table's, secret columns included."""
	own = {doctype.casefold(), f"tab{doctype}".casefold()}
	for entry in entries:
		for part in _star_parts(entry):
			# Fail closed: a star in any form other than a plain or own-table ``*``
			# (``distinct *``, ``t.* as x``, an expression) is refused, never guessed at.
			match = _STAR_PART.fullmatch(part)
			if not match or (match.group(1) and match.group(1).strip("`").casefold() not in own):
				raise PermissionDeniedError(
					"A select of * must be a plain * on the doctype being read: no other "
					"table, keyword or expression around it."
				)


def _select_refs(doctype: str, entries: list) -> list:
	"""``(table, field)`` for every field the select reads, at any depth of an entry. A
	child query (``{"items": ["item_code"]}``) reads the doctype its key points at."""
	refs = []
	for entry in entries:
		if not isinstance(entry, str | dict):
			raise InvalidArgumentError("Each field must be a name or an aggregate dict.")
		for keys, text in _leaf_strings(entry):
			child = _child_table_of(doctype, keys)
			if child:
				refs += [(child, name) for _, name in _text_refs(text)]
				refs += [(child, "*") for _ in _star_parts(text)]
			else:
				refs += [(_table_of(doctype, q), name) for q, name in _text_refs(text)]
	return refs


def _leaf_strings(node, keys: tuple = ()):
	"""``(dict keys above it, string)`` for every string in a select entry. The value of an
	``as`` key (any case, as Frappe reads it) is the column's alias, not a read. A member
	that is not a name, a number, a list or a dict cannot be checked, so it is refused."""
	if isinstance(node, str):
		yield keys, node
	elif isinstance(node, dict):
		for key, value in node.items():
			if not isinstance(key, str):
				raise InvalidArgumentError("A field dict takes string keys only.")
			if key.lower() == "as" and isinstance(value, str | None):
				continue
			yield from _leaf_strings(value, (*keys, key))
	elif isinstance(node, list | tuple):
		for item in node:
			yield from _leaf_strings(item, keys)
	elif not isinstance(node, int | float | None):
		raise InvalidArgumentError("A field entry takes names, numbers, lists and dicts only.")


def _child_table_of(doctype: str, keys: tuple):
	"""The table read under ``keys``, or None for the read doctype: a key that names no
	table is a function or an operator, whose arguments are the doctype's own fields."""
	for key in reversed(keys):
		table = _table_of(doctype, key)
		if isinstance(table, str):
			return table
	return None


def _text_refs(text) -> list:
	"""``(qualifier or None, field)`` for each identifier of a SQL-ish fragment, reusing
	``_idents`` for the unqualified ones. Fails closed on a comment marker or backslash,
	where this scanner and MariaDB could read the quotes differently."""
	if not isinstance(text, str):
		raise InvalidArgumentError("A field reference must be a string.")
	if _DOUBLE_QUALIFIED.search(text):
		raise InvalidArgumentError("A field reference can have one table qualifier at most.")
	if any(trick in text for trick in _QUOTE_TRICKS) or '"' in text:
		# This scanner and MariaDB could read the quoting differently, so nothing is
		# parsed. With a table qualifier in such text the target cannot be known: refuse.
		# Without one, every word is a possible field of the read doctype.
		if "`" in text or "." in text:
			raise InvalidArgumentError(
				"A field reference cannot mix a table qualifier with comment markers, "
				"backslashes or double quotes."
			)
		return [(None, word) for word in _WORD.findall(text)]
	qualified = [(q.strip("`"), f.strip("`")) for q, f in _QUALIFIED.findall(text)]
	return qualified + [(None, name) for name in _idents(_QUALIFIED.sub(" ", text))]


def _table_of(doctype: str, qualifier, explicit=None):
	"""The table a reference reads: None for the read doctype, a DocType name, or
	``_UNRESOLVED``. A qualifier is the doctype's own table, a link or table field
	(``link_field.field``) or a ``tab<DocType>`` name; ``explicit`` is the first element
	of a four-part filter."""
	if qualifier:
		name = qualifier.strip()
		if name.casefold() in (doctype.casefold(), f"tab{doctype}".casefold()):
			return None
		df = frappe.get_meta(doctype).get_field(name)
		if df and df.fieldtype in ("Link", *_CHILD_TABLE_FIELDTYPES) and df.options:
			return df.options
		return _doctype_named(name[3:]) if name[:3].casefold() == "tab" else _UNRESOLVED
	if isinstance(explicit, str) and explicit.strip():
		if explicit.strip().casefold() == doctype.casefold():
			return None
		return _doctype_named(explicit)
	return None


def _doctype_named(name: str):
	name = name.strip()
	return name if name and frappe.db.exists("DocType", name) else _UNRESOLVED


def _assert_deleted_copy_is_scoped(doctype: str, entries: list, own: set, conditions: list) -> None:
	"""A Deleted Document row keeps the whole deleted record as JSON in ``data``. Reading
	it (or ``*``) is allowed only with a filter that pins ``deleted_doctype`` to doctypes
	that are not credential stores. Decided from the request, before the query, so an
	alias on the column cannot hide it."""
	if doctype.strip().casefold() != "deleted document":
		return
	if not any(_star_parts(entry) for entry in entries) and "data" not in {n.casefold() for n in own}:
		return
	pinned = _pinned_deleted_doctypes(conditions)
	# The database compares names without regard to case or trailing spaces, so a value
	# counts only when it is, letter for letter, the stored name of a real DocType.
	exact = [name for name in pinned if frappe.db.get_value("DocType", name, "name") == name]
	if not pinned or len(exact) != len(pinned) or any(holds_secrets(n) for n in exact):
		raise PermissionDeniedError(
			"Reading the saved copy of deleted records needs a filter on deleted_doctype "
			"(equal to, or in, the doctypes you want), and never a doctype that holds credentials."
		)


def _pinned_deleted_doctypes(conditions: list) -> list:
	"""The doctypes an ``=`` or ``in`` condition on ``deleted_doctype`` allows, else []."""
	for explicit, ref, rest in conditions:
		if not isinstance(ref, str) or ref.replace("`", "").rsplit(".", 1)[-1].strip() != "deleted_doctype":
			continue
		if isinstance(explicit, str) and explicit.strip().casefold() != "deleted document":
			continue
		if len(rest) != 2 or not isinstance(rest[0], str):
			continue
		op, value = rest[0].lower(), rest[1]
		if op in ("=", "==") and isinstance(value, str):
			return [value]
		if op == "in" and isinstance(value, list | tuple) and all(isinstance(v, str) for v in value):
			return list(value)
	return []


# A column of Version as its own name: no alias, function or expression around it.
_VERSION_COLUMN = re.compile(r"(?:`?tabVersion`?\.)?(?:\*|`?([A-Za-z_]\w*)`?)", re.I)


def _is_version(doctype) -> bool:
	return isinstance(doctype, str) and doctype.strip().casefold() == "version"


def _plain_columns(entries: list) -> list | None:
	"""The column names (``*`` included) of a select made of plain columns, else None."""
	names = []
	for entry in entries:
		if not isinstance(entry, str):
			return None
		for part in entry.split(","):
			match = _VERSION_COLUMN.fullmatch(part.strip())
			if not match:
				return None
			names.append(match.group(1) or "*")
	return names


def _assert_version_data_is_scrubbable(doctype: str, entries: list, selected: list, tested: list) -> None:
	"""``Version.data`` records field values, so it leaves only as a column whose secret
	values can be removed afterwards: selected from Version itself, as plain ``data`` beside
	a ``ref_doctype`` that is really that column. Never filtered or sorted on."""

	def is_data(table, name) -> bool:
		target = table if isinstance(table, str) else doctype
		return name.casefold() == "data" and _is_version(target)

	if any(is_data(*ref) for ref in tested):
		raise PermissionDeniedError(
			"Version.data cannot be filtered or sorted on. Filter on ref_doctype and docname."
		)
	star = _is_version(doctype) and any(_star_parts(entry) for entry in entries)
	if not star and not any(is_data(*ref) for ref in selected):
		return
	columns = _plain_columns(entries) if _is_version(doctype) else None
	# The scrub finds both columns by their exact names.
	if columns is None or any(c != c.lower() and c.lower() in ("data", "ref_doctype") for c in columns):
		raise PermissionDeniedError(
			"A read of Version.data takes plain Version column names only: no alias, function or expression."
		)


def reads_version_data(doctype: str, fields) -> bool:
	"""Whether a select that passed ``assert_no_secret_read`` returns ``Version.data``."""
	if not _is_version(doctype):
		return False
	columns = _plain_columns(_select_entries(fields)) or []
	return "data" in columns or "*" in columns


def _with_ref_doctype(doctype: str, fields) -> tuple:
	"""``(fields to query, whether ref_doctype was added)``: the scrub of ``Version.data``
	needs the row to say which doctype it is about."""
	if not reads_version_data(doctype, fields):
		return fields, False
	entries = _select_entries(fields)
	columns = _plain_columns(entries)
	if "*" in columns or "ref_doctype" in columns:
		return fields, False
	return [*entries, "ref_doctype"], True


def strip_selected_secrets(doctype: str, fields, rows: list) -> list:
	"""``rows`` without the read doctype's own secret fields when the select held a
	``*``, which names none. Other tables' stars are refused before the query."""
	if _selects_star(fields):
		for row in rows:
			strip_secret_fields(doctype, row)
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
		"note": EMPTY_NOTE if not rows and start == 0 else _PAGE_NOTE,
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

	assert_no_secret_read(doctype, fields, filters, order_by, parent_doctype)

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
	query_fields, added_ref_doctype = _with_ref_doctype(doctype, fields)
	rows = frappe.get_list(
		doctype,
		fields=query_fields or ["name"],
		filters=filters or {},
		order_by=query_order_by if paged else order_by,
		limit=limit + 1 if read_extra else limit,
		parent_doctype=parent_doctype,
		**page_args,
	)
	strip_selected_secrets(doctype, fields, rows)
	for row in rows:
		scrub_version_data(doctype, row)
		if added_ref_doctype:
			row.pop("ref_doctype", None)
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
		# Function and operator keys are upper case; any other key opens a child query,
		# whose fields are not this doctype's.
		return list(
			dict.fromkeys(
				name
				for keys, text in _leaf_strings(entry)
				if all(key.isupper() for key in keys)
				for name in _idents(text)
			)
		)
	if isinstance(entry, str):
		return _idents(entry)
	return []
