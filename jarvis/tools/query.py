"""Structured query tool — qb-based replacement for run_query.

The operator-authored-SQL design of run_query had two structural
problems with the same root cause: WE didn't construct the query,
the agent did.

1. **Multi-DB lock-in.** Raw MariaDB SQL doesn't run on Postgres or
   SQLite. Frappe v15+ supports all three; the framework recommends
   ``frappe.qb`` over raw SQL specifically because qb handles dialect
   translation (column quoting, function name mapping, etc.).

2. **Record-level permissions can't be enforced.** Frappe's
   ``DatabaseQuery.execute()`` weaves WHERE predicates from User
   Permissions, ``permission_query_conditions`` hooks, DocShare,
   ``if_owner`` constraints, and role-based access into the query at
   build time. There's no public hook to weave those into arbitrary
   operator-authored SQL.

The fix for both: **build the query ourselves** from a structured
spec the agent provides. The spec is dialect-agnostic; ``frappe.qb``
handles dialect translation. The query is constructed via the
``Engine`` API; ``Engine.get_permission_conditions()`` (at
``frappe/database/query.py:1619``) returns a pypika ``Criterion`` we
AND into our query's WHERE clause — that one call covers all five
permission layers natively.

Spec shape::

    {
        "from": "Sales Invoice",
        "alias": "si",
        "joins": [
            {"type": "left", "doctype": "Sales Invoice Item", "alias": "sii", "on": {"sii.parent": "si.name"}}
        ],
        "select": ["si.customer", {"agg": "sum", "field": "sii.qty", "as": "total_qty"}],
        "where": [
            {"field": "si.status", "op": "=", "value": "Submitted"},
            {"field": "si.posting_date", "op": ">=", "value": "2026-06-01"},
        ],
        "group_by": ["si.customer"],
        "having": [{"agg": "sum", "field": "sii.qty", "op": ">", "value": 100}],
        "order_by": [{"field": "total_qty", "dir": "desc"}],
        "limit": 100,
    }

Aliases are mandatory on joined tables; the FROM table's alias is
recommended (so the field references remain consistent across the
spec) but tolerated if omitted (the doctype name itself acts as the
implicit alias).

What this tool gives up vs ``run_query``:

- Window functions (rare; not used by the persona today).
- Recursive CTEs (very rare).
- UNION (express via two ``query`` calls + concat in the caller).
- Inline raw SQL fragments — no ``CASE WHEN ...`` or arbitrary
  expressions. The agent can't smuggle SQL through the spec.

These are the deliberate trade for portability + record-level
permission enforcement.
"""

from __future__ import annotations

import re
from typing import Any, NamedTuple

import frappe
from frappe.model import child_table_fields as _CHILD_FIELDS
from frappe.model import default_fields as _DEFAULT_FIELDS
from frappe.model import get_permitted_fields
from frappe.model import optional_fields as _OPTIONAL_FIELDS
from pypika import Order
from pypika import functions as fn
from pypika.terms import Criterion

from jarvis import compat
from jarvis.exceptions import (
	InvalidArgumentError,
	PermissionDeniedError,
	ResultTooLargeError,
)
from jarvis.tools import _expr
from jarvis.tools._doctype_name import canonical_doctype
from jarvis.tools._export import masking
from jarvis.tools._secret_guard import refuse_secret_doctype, refuse_secret_fields
from jarvis.tools.get_list import EMPTY_NOTE

# Row guard: refuse a result over this size unless the caller passes
# ``confirm_large=True``. Mirrors the run_query guard so the agent's
# mental model carries across the two tools.
ROW_GUARD = 200
MAX_LIMIT = 1000
DEFAULT_LIMIT = 100
# OFFSET ceiling. Operator dashboards rarely page past ~100k; higher
# numbers usually mean the agent should narrow the filter instead of
# paginating into a wall of irrelevant rows. The ceiling sits above
# realistic reporting depth but below "agent typo / accident".
MAX_OFFSET = 100_000

# EXISTS / NOT EXISTS sub-spec recursion cap. Two levels = one nest;
# deeper specs are rejected to prevent runaway agent payloads. The
# common case is a single nest ("rows where there's an X matching Y"),
# which fits comfortably under this cap.
_MAX_SUBSPEC_DEPTH = 2

# Operators that compare the left side with a literal ``value`` (the others take a
# list, a sub-spec or nothing, and check their own ``value``).
_VALUE_OPERATORS = {"=", "!=", "<", "<=", ">", ">=", "like", "not like"}

# Operators allowed in ``where`` / ``having`` clauses. The dispatch
# table below maps each to a callable that produces a pypika Criterion.
_OPERATORS = {
	"=",
	"!=",
	"<",
	"<=",
	">",
	">=",
	"in",
	"not in",
	"like",
	"not like",
	"is null",
	"is not null",
	"between",
	# v0.2 additions: set-existence subqueries. The ``value`` for these
	# operators is a stripped sub-spec (from + alias + joins + where)
	# rather than a literal. Closes the "membership against complex
	# inner predicates" use case that LEFT JOIN + IS NULL gets unwieldy
	# at.
	"exists",
	"not exists",
}

# Aggregate functions allowed in ``select`` and ``having``. Each maps
# to a pypika function class; we instantiate it with the resolved
# column at translation time.
_AGGREGATES = {
	"sum": fn.Sum,
	"count": fn.Count,
	"avg": fn.Avg,
	"min": fn.Min,
	"max": fn.Max,
}

# Join type → pypika method name on the QueryBuilder.
_JOIN_METHODS = {
	"inner": "inner_join",
	"left": "left_join",
	"right": "right_join",
}


class QueryRun(NamedTuple):
	"""A guarded query's result plus whether a row past the effective limit matched."""

	result: dict
	more_rows: bool


def query(spec: dict, confirm_large: bool = False) -> dict:
	"""Execute a structured query spec and return rows + the resolved SQL.

	Returns ``{"sql": "<resolved SQL>", "rows": [...]}``. The SQL is
	included for operator triage / debugging (mirrors run_query). An answer
	with no rows also carries ``note``, so it is not read as a refusal.

	Pipeline:

	1. Validate spec shape (raise ``InvalidArgumentError`` on failure).
	2. Extract referenced DocTypes (FROM + joins).
	3. DocType-level read permission check per referenced DocType.
	4. Per-site DocType allowlist check (reused from run_query).
	5. Build the qb query from the spec. Every concrete column reference
	   (select / where / having / group_by / order_by / join-on / EXISTS)
	   funnels through ``_resolve_field`` → ``_validate_column``, which
	   enforces the **field-level (permlevel) read ACL** — the same layer
	   ``get_list`` applies via ``apply_fieldlevel_read_permissions``. A
	   permlevel>0 field the caller's roles don't cover is rejected here,
	   so this tool now has field-level parity with ``get_list`` (not just
	   the record-level parity of step 6).
	6. Apply ``Engine.get_permission_conditions()`` for each referenced
	   DocType — weaves User Permissions + permission_query_conditions
	   hooks + DocShare + if_owner + role-based access predicates into
	   the WHERE clause. The single critical call that makes this tool
	   permission-honoring where run_query couldn't be.
	7. Execute via ``.run(as_dict=True)``.
	8. Row guard.

	Raises:
		InvalidArgumentError: spec is malformed.
		PermissionDeniedError: caller lacks DocType-level read, a
			referenced DocType is not on the per-site allowlist, OR a
			referenced column is a permlevel-restricted field the caller's
			roles don't cover (field-level ACL).
		ResultTooLargeError: result exceeds ``ROW_GUARD`` and
			``confirm_large`` is False.
	"""
	result = _execute_query(spec, confirm_large=confirm_large, model_output=True).result
	if not result["rows"] and not spec.get("offset"):
		result.setdefault("note", EMPTY_NOTE)
	return result


def query_with_completeness(spec: dict, confirm_large: bool = False) -> tuple[dict, bool]:
	"""``query`` plus whether the rows are the whole answer, for the dashboard runner.

	``complete`` comes from the row check alone (one row past the limit), never from
	the chat byte budget's ``partial``: that budget only shapes what the model reads,
	and the dashboard gets every fetched row. A non-zero ``offset`` is never complete,
	because the skipped rows are not in the answer."""
	run = _execute_query(spec, confirm_large=confirm_large, model_output=True)
	return run.result, not run.more_rows and not spec.get("offset")


def _query_private_server(spec: dict, confirm_large: bool = False) -> dict:
	"""Run a fixed server query without applying the model-output byte budget.

	This is deliberately private and unregistered.  It is only for a server-owned
	private-source transport; it still uses the public query compiler, permission
	weave, field masking, row guard, and requested row limit.  It omits only the
	model-facing result text budget and the saved-query escape hatch that budget
	creates.
	"""
	from jarvis.tools import _private_output

	if not _private_output.is_private():
		raise InvalidArgumentError("Private server queries require the private source transport.")
	return _execute_query(spec, confirm_large=confirm_large, model_output=False).result


def _execute_query(spec: dict, *, confirm_large: bool, model_output: bool) -> QueryRun:
	"""Run the shared guarded query pipeline. Returns a ``QueryRun``:
	``more_rows`` is true when a row past the effective limit matched.

	``model_output`` controls only serialization-facing metadata.  Every data
	access control stays before this switch, so the private path cannot broaden a
	query or exceed its normal row limit.
	"""
	q = compile_spec(spec)
	# Frappe 16 field masking (a no-op on 15); a computed column over a masked
	# field is refused here, before the SELECT runs.
	columns, masked = _masking_for_rows(spec, q)

	# Step 7: execute.
	limit = int(spec.get("limit") or DEFAULT_LIMIT)
	rows = _run_compiled(q.limit(limit + 1), spec)
	more_rows = len(rows) > limit
	partial = more_rows and not spec.get("limit")
	rows = rows[:limit]
	masking.mask_rows(columns, rows, masked)

	# Step 8: row guard (post-execute - we can't know the row count
	# without running, and limiting earlier would break aggregates).
	if len(rows) > ROW_GUARD and not confirm_large:
		raise ResultTooLargeError(
			row_count=len(rows),
			limit=ROW_GUARD,
			tool="query",
		)

	result = {}
	if model_output:
		# Resolve the SQL for the operator triage payload. ``get_sql()``
		# is the qb call that produces the final dialect-specific SQL
		# string; safe to expose since the spec doesn't carry secrets.
		try:
			result["sql"] = q.get_sql()
		except Exception:
			result["sql"] = "<sql resolution failed>"
	result["rows"] = rows
	if more_rows and spec.get("limit"):
		result["more_rows"] = True
		result["note"] = f"Showing the requested first {limit} rows; more rows match."
	from jarvis.tools import _private_output

	if model_output and not _private_output.is_private():
		from jarvis.tools._result_guard import enforce_result_budget

		_, budget_event = enforce_result_budget(result, tool="query")
		# Only a cut answer gets a saved id; an event that cut nothing ("uncapped", "measure_failed")
		# is a complete answer and must not tell the agent to export it again.
		if partial or (budget_event and budget_event["kind"] in _CUTTING_EVENTS):
			from jarvis.tools._export.saved_queries import save

			result["result_id"] = save(spec, preserve_limit=bool(spec.get("limit")))
			result["partial"] = True
			result["note"] = _saved_note(result["result_id"], spec.get("limit"))
	elif partial:
		# Preserve the public incomplete-result signal without offering a model
		# export path.  Deposit source specs always have an explicit cap, but this
		# keeps the helper safe if a future fixed source omits one by mistake.
		result["partial"] = True
	return QueryRun(result, more_rows)


# MariaDB refusals of the SQL the compiler built from a spec. Values are always sent as
# parameters, so a 1064 is almost always a gap in our own SQL builder, not the person's
# mistake; the message says so and gives a way around it.
_DB_REFUSALS = {
	1064: (
		"The database rejected the SQL generated for this query (MariaDB error 1064). This is "
		"a limit of the query builder, not a mistake in the request: try a simpler spec "
		"(fewer computed columns or nested functions), or split it into two queries."
	),
	1111: (
		"The database refused this query (MariaDB error 1111, an aggregate used where it is "
		"not allowed). A total such as sum or count cannot be filtered in 'where' or nested "
		"inside another aggregate: filter on it in 'having' instead."
	),
}

#: How much of the generated, parameterized SQL one refusal log keeps.
_REFUSED_SQL_MAX = 1500
#: One Error Log per refusal code and spec shape per day, so model retries do not flood.
_REFUSAL_LOG_TTL_S = 24 * 3600

# Spec keys whose string values are names (operators, functions, fields, doctypes,
# aliases), and lists whose strings are field references. Every other scalar in a spec
# can be a value from the person's data and is logged only by its type.
_SHAPE_NAME_KEYS = frozenset(
	{"op", "agg", "fn", "dir", "type", "field", "$field", "from", "doctype", "alias", "as", "distinct"}
)
_SHAPE_REF_LISTS = frozenset({"select", "group_by", "order_by"})


def _spec_shape(node: Any, key: str | None = None) -> Any:
	"""``node`` with its structure, keys and names kept and every value replaced by its
	type, so a refused spec is diagnosable from the Error Log without the person's data."""
	if isinstance(node, dict):
		return {k: _spec_shape(v, k) for k, v in node.items()}
	if isinstance(node, list):
		return [_spec_shape(v, key) for v in node]
	if isinstance(node, str | bool) and (key in _SHAPE_NAME_KEYS or key in _SHAPE_REF_LISTS):
		return node
	return f"<{type(node).__name__}>"


def _parameterized_sql(q) -> str:
	"""The SQL ``q.run()`` sends, with every value as a named placeholder (Frappe's own
	``walk``), so it can be logged without the person's data."""
	try:
		sql, _params = q.walk()
	except Exception:
		return "<sql unavailable>"
	return sql[:_REFUSED_SQL_MAX]


def _log_refusal(code: int, q, spec: dict) -> None:
	"""One Error Log per refusal code and spec shape per day: the code, the shape and the
	parameterized SQL, never a value."""
	import hashlib
	import json

	shape = json.dumps(_spec_shape(spec), sort_keys=True, default=str)
	key = f"jarvis:query_refused:{code}:{hashlib.sha1(shape.encode()).hexdigest()[:16]}"
	try:
		# expires=True: on Frappe v15 a miss is otherwise kept in the request's local
		# cache, so a second refusal in the same request would read it and log again.
		if frappe.cache.get_value(key, expires=True):
			return
		frappe.cache.set_value(key, 1, expires_in_sec=_REFUSAL_LOG_TTL_S)
	except Exception:
		pass  # no cache: log rather than lose the record
	frappe.log_error(
		title=f"query: the database refused the generated SQL ({code})",
		message=f"MariaDB {code}\nspec shape: {shape}\nsql: {_parameterized_sql(q)}",
	)


def _run_compiled(q, spec: dict) -> list:
	"""Run a compiled query. A MariaDB syntax (1064) or aggregate-use (1111) refusal is
	an argument error the model can act on, not an HTTP 500, plus one Error Log for us."""
	try:
		return q.run(as_dict=True)
	except frappe.db.ProgrammingError as e:
		code = e.args[0] if e.args else None
		if code not in _DB_REFUSALS:
			raise
		_log_refusal(code, q, spec)
		raise InvalidArgumentError(_DB_REFUSALS[code]) from None


def query_rows(spec: dict, *, max_rows: int) -> tuple[list, dict, bool]:
	"""Every row of ``spec`` for a server-side consumer (the send_email merge), as
	``(rows, masked, limited)``.

	The same gates as ``query``: compile_spec's DocType read, allowlist, field-level
	ACL and record-level weave, and Frappe 16 masking applied value by value. No
	model-facing byte budget and no saved-result id: the rows never reach the model.
	A spec ``limit`` below ``max_rows`` still applies, and ``limited`` says whether it
	cut the result. More than ``max_rows`` rows is refused, never silently cut."""
	q = compile_spec(spec)
	columns, masked = _masking_for_rows(spec, q)
	own_limit = int(spec.get("limit") or 0)
	cap = min(own_limit, max_rows) if own_limit else max_rows
	rows = _run_compiled(q.limit(cap + 1), spec)
	limited = False
	if len(rows) > cap:
		if not own_limit or own_limit > max_rows:
			raise InvalidArgumentError(
				f"this query matches more than {max_rows} rows; narrow it with a filter "
				f"(at most {max_rows} recipients per call)."
			)
		limited = True
		rows = rows[:cap]
	masking.mask_rows(columns, rows, masked)
	return rows, masked, limited


# Budget events that mean the answer was cut (see _result_guard.enforce_result_budget).
_CUTTING_EVENTS = ("truncated", "uncapped_nonrow")


def _saved_note(result_id: str, limit) -> str:
	"""How to get the whole result. An explicit limit stays in the saved query, so say so."""
	call = f"export_query(result_id='{result_id}'). Data is fresh at export time."
	if limit:
		return (
			f"This answer is partial. To export every row of this query (its limit of {limit} stays), "
			f"call {call}"
		)
	return f"This answer is partial. For every matching row, call {call}"


def compile_spec(spec: dict):
	"""Steps 1-6 of ``query``: validate the spec, run every permission gate, and
	build the permission-woven qb query, NOT executed."""
	from jarvis.chat.agent_scope import assert_active_fefo_query_scope

	assert_active_fefo_query_scope(spec)
	return _compile(spec)[0]


def _spec_tables(spec: dict) -> dict:
	"""``{spec alias: DocType}`` for the FROM and every join, spelled the way
	``_build_from_and_aliases`` and the join loop key their alias map."""
	from_dt = canonical_doctype(spec["from"])
	tables = {spec.get("alias") or spec["from"]: from_dt}
	for j in spec.get("joins") or []:
		tables[j["alias"]] = canonical_doctype(j["doctype"])
	return tables


def _result_columns(spec: dict, tables: dict) -> list:
	"""One export-style column per select entry, in order. A plain ``alias.field``
	entry carries its table alias; an aggregate or expression carries none."""
	from jarvis.tools._export.resolvers import _Column

	from_alias = next(iter(tables))
	columns = []
	for item in spec.get("select") or ["name"]:
		if isinstance(item, str):
			alias, _, field = item.rpartition(".")
			columns.append(_Column(field, tables.get(alias or from_alias), None, alias or from_alias))
		else:
			columns.append(_Column(item.get("as") or "", None, None))
	return columns


def _masking_for_rows(spec: dict, q) -> tuple[list, dict]:
	"""``(columns, masked)`` for ``masking.mask_rows`` over this query's rows.

	The tool builds its SELECT with the query builder directly, so Frappe 16's
	masking of a ``mask=1`` field for a user without the mask permission never
	sees it. Same rule as a spec export: a plain masked column is masked value by
	value, a computed column over a masked field is refused. A child table takes
	its masking from the parent its rows are scoped to. Empty on Frappe 15 (no
	masking feature) and for Administrator, who is never masked."""
	if masking.mask_field_value is None or frappe.session.user == "Administrator":
		return [], {}
	tables = _spec_tables(spec)
	alias_map = {alias: (dt, None) for alias, dt in tables.items()}  # the resolver reads the DocType only
	child_parents = {
		alias: _child_scoping_parent(dt, alias, spec, alias_map)
		for alias, dt in tables.items()
		if frappe.get_meta(dt).istable
	}
	masked = masking.masked_fields(tables, child_parents)
	columns = _result_columns(spec, tables)
	if masked:
		_assert_masking_maps_to_rows(columns, q, masked)
	masking.refuse_masked_expressions(columns, q, masked)
	return columns, masked


def _assert_masking_maps_to_rows(columns: list, q, masked: dict) -> None:
	"""Refuse, while anything is masked, a select whose entries do not line up with
	the built query's terms, or whose plain columns share a row key. Masking works
	per row key, so a masked value must never sit under an unmasked column's key."""
	if len(columns) != len(q._selects):
		raise InvalidArgumentError(
			"cannot apply field masking to this select list. Select the masked field "
			"on its own, without computed columns beside it."
		)
	seen = {}
	for column in columns:
		if column.alias is not None:
			seen.setdefault(column.key, []).append(column)
	for key, same_key in seen.items():
		if len(same_key) > 1 and any(c.key in masked.get(c.alias, {}) for c in same_key):
			raise InvalidArgumentError(
				f"column {key!r} is selected from more than one table and one of them is masked "
				f"for you (you lack the mask permission), so the values would share a row key. "
				f"Select the masked field on its own, or give each column its own name with "
				f'{{"expr": {{"field": "<alias>.{key}"}}, "as": "<new_name>"}}.'
			)


def compile_spec_for_export(spec: dict, export_limit: int) -> tuple:
	"""``compile_spec`` for ``export_query``: ``(query, tables, export_doctypes,
	child_parents)``. ``tables`` maps each FROM / join alias to its DocType;
	``export_doctypes`` are the DocTypes whose Export permission the file needs;
	``child_parents`` maps each child-table alias to the parent its rows are scoped to.

	``export_limit`` is the query's LIMIT instead of the spec's own ``limit`` /
	``MAX_LIMIT``, which cap what reaches the model, not a file. A spec ``limit``
	still applies when it is smaller (a deliberate "top 50"), and the query asks for
	ONE ROW PAST it, so the caller can tell whether the limit cut the result and
	say so. An ``offset`` is refused: an export is the whole result, never a page
	of it.

	A child table's rows are the record-level scope of ONE owning parent (the one
	``_weave_record_gate`` scopes it to), so its Export permission is that
	parent's, exactly as Desk exports a child through its parent. Administrator
	has no scoping parent and exports everything anyway."""
	from jarvis.chat.agent_scope import assert_active_fefo_query_scope

	assert_active_fefo_query_scope(spec)
	q, alias_map = _compile(spec, export_limit=export_limit)
	tables = {alias: dt for alias, (dt, _table) in alias_map.items()}
	export_doctypes = []
	child_parents = {}
	for alias, (dt, _table) in alias_map.items():
		if frappe.get_meta(dt).istable:
			if frappe.session.user == "Administrator":
				continue
			dt = child_parents[alias] = _child_scoping_parent(dt, alias, spec, alias_map)
		if dt not in export_doctypes:
			export_doctypes.append(dt)
	return q, tables, export_doctypes, child_parents


def _compile(spec: dict, *, export_limit: int | None = None) -> tuple:
	"""The body of ``compile_spec``: ``(query, alias_map)``."""
	if not isinstance(spec, dict):
		raise InvalidArgumentError("spec must be a dict")

	# Start a fresh per-call memo for the field-level ACL (see
	# _permitted_read_fields). Per-call, so a permission change earlier in this
	# request can't be served stale to this query.
	_reset_acl_memo()

	# Step 1: validate spec shape (lightweight; deep validation happens
	# during translation when we have type context).
	_validate_spec_shape(spec)

	# Step 2: collect all referenced DocTypes for the permission gates.
	doctypes = _collect_doctypes(spec)
	for dt in doctypes:
		refuse_secret_doctype(dt)

	# Step 3: DocType-level read permission gate (mirrors run_query). The plain
	# has_permission check comes first and is the only thing on the happy path -
	# no meta or schema lookup - so a readable DocType (or the mocked gate in
	# tests) never triggers the child-table derivation below, and an unknown
	# DocType still falls through to the downstream translation error rather than
	# a DoesNotExistError here.
	for dt in doctypes:
		if frappe.has_permission(dt, ptype="read"):
			continue
		# Denied by the plain check. For a CHILD (istable) DocType that is a false
		# negative: child DocTypes carry no permissions of their own, so
		# has_child_permission returns False for every non-admin without a parent -
		# which broke every join/read referencing a child table. Mirror get_list:
		# allow the child if the caller can read one of its owning parents
		# (parent_doctype-derived permission). Only reached on an actual denial, so
		# the get_meta / get_all derivation stays off the hot path.
		if frappe.get_meta(dt).istable:
			from jarvis.tools.get_list import _child_table_parents, _readable_child_parents

			if _readable_child_parents(dt):
				continue
			# The child has owning parents but the caller can read NONE of them.
			# Fail with a parent-oriented message (a child is reachable only
			# through a parent DocType) rather than the generic denial below,
			# which is kept for a child with no owning parents at all.
			owning = _child_table_parents(dt)
			if owning:
				raise PermissionDeniedError(
					f"no read permission on child DocType '{dt}': child tables are "
					f"readable only through a parent DocType, and you cannot read "
					f"any of its parents ({', '.join(owning)})"
				)
		if dt == "Comment":
			from jarvis.tools.get_comments import COMMENT_REDIRECT_HINT

			raise PermissionDeniedError(
				f"no read permission on referenced DocType: Comment. {COMMENT_REDIRECT_HINT}"
			)
		raise PermissionDeniedError(f"no read permission on referenced DocType: {dt}")

	# Step 4: per-site DocType allowlist (defense-in-depth).
	allowlist = _load_doctype_allowlist()
	if allowlist is not None:
		for dt in doctypes:
			if dt not in allowlist:
				raise PermissionDeniedError(
					f"DocType {dt!r} is not in this site's query allowlist; "
					f"add it to Jarvis Settings.run_query_doctype_allowlist "
					f"to enable."
				)

	# Step 5: translate spec → qb expression. ``alias_map`` carries the
	# spec-alias → pypika.Table mapping so where/select/group_by/etc.
	# can resolve "alias.field" references.
	from_table, alias_map = _build_from_and_aliases(spec)
	q = frappe.qb.from_(from_table)

	# Joins.
	for j in spec.get("joins") or []:
		# SEC-003: validate the join's table-name + alias sinks.
		join_dt = canonical_doctype(j["doctype"])
		_validate_doctype(join_dt)
		_validate_identifier(j["alias"], "alias")
		joined_table = frappe.qb.DocType(join_dt).as_(j["alias"])
		alias_map[j["alias"]] = (join_dt, joined_table)
		on_criterion = _build_on_criterion(j["on"], alias_map)
		join_method_name = _JOIN_METHODS[j.get("type", "inner")]
		q = getattr(q, join_method_name)(joined_table).on(on_criterion)

	# SELECT.
	select_terms = _build_select(spec.get("select") or ["name"], alias_map)
	q = q.select(*select_terms)

	# DISTINCT (v0.2). Applies to the SELECT - emits ``SELECT DISTINCT``
	# at the SQL level. pypika's ``.distinct()`` is a no-arg toggle on
	# the query builder, idempotent.
	if spec.get("distinct"):
		q = q.distinct()

	# WHERE.
	for w in spec.get("where") or []:
		q = q.where(_build_predicate(w, alias_map))

	# The SELECT output aliases a bare ORDER BY / GROUP BY name may refer to.
	# Any other bare name is a real column and goes through the permlevel ACL.
	select_aliases = frozenset(
		item["as"] for item in (spec.get("select") or []) if isinstance(item, dict) and item.get("as")
	)

	# GROUP BY. ``allow_alias`` mirrors ORDER BY: a bare name may reference
	# a declared SELECT output alias (e.g. a computed ``month`` bucket) rather
	# than a physical column. ``group_by=True`` refuses an alias that shadows a
	# real column, since MariaDB resolves GROUP BY names against the FROM tables
	# first (see ``_resolve_field``).
	for gb in spec.get("group_by") or []:
		q = q.groupby(
			_resolve_field(gb, alias_map, allow_alias=True, select_aliases=select_aliases, group_by=True)
		)

	# HAVING.
	for h in spec.get("having") or []:
		q = q.having(_build_predicate(h, alias_map))

	# ORDER BY.
	for ob in spec.get("order_by") or []:
		field = _resolve_field(ob["field"], alias_map, allow_alias=True, select_aliases=select_aliases)
		direction = Order.desc if ob.get("dir", "asc").lower() == "desc" else Order.asc
		q = q.orderby(field, order=direction)

	# LIMIT. ``or`` would treat 0 as falsy and silently substitute the
	# default; explicit None-check preserves operator intent and lets
	# the validation below catch 0 as the invalid value it is.
	limit_raw = spec.get("limit")
	if export_limit is not None:
		if limit_raw is not None and int(limit_raw) <= 0:
			raise InvalidArgumentError("limit must be a positive number")
		# One past the spec's limit: a row beyond it proves the limit cut the result.
		limit = export_limit if limit_raw is None else min(int(limit_raw) + 1, export_limit)
		if spec.get("offset"):
			raise InvalidArgumentError(
				"an export is the whole result: drop offset (and narrow the filter if it is too large)"
			)
	else:
		limit = DEFAULT_LIMIT if limit_raw is None else int(limit_raw)
		if limit <= 0 or limit > MAX_LIMIT:
			raise InvalidArgumentError(f"limit must be between 1 and {MAX_LIMIT}")
	q = q.limit(limit)

	# OFFSET (v0.2). Optional pagination. Same None-check pattern as
	# limit so an explicit ``offset: 0`` is honored (no-op but valid)
	# and missing offset doesn't accidentally clobber. Default 0 means
	# the qb query doesn't get an OFFSET clause appended.
	offset_raw = spec.get("offset")
	if offset_raw is not None:
		offset = int(offset_raw)
		if offset < 0 or offset > MAX_OFFSET:
			raise InvalidArgumentError(f"offset must be between 0 and {MAX_OFFSET}")
		if offset > 0:
			q = q.offset(offset)

	# Step 6: weave record-level permission predicates per ALIAS.
	# This is the structural difference vs run_query - one call per
	# referenced table, all five permission layers covered. Engine returns
	# ``None`` when the user has no restrictions for the doctype; we
	# skip appending in that case (no-op).
	#
	# A single pass over ``alias_map`` is equivalent to the old
	# ``for dt in doctypes: for alias ...`` double loop (every alias's
	# doctype is in ``doctypes``), and lets the child branch resolve the
	# scoping parent from THIS alias's join/where signals.
	engine = _make_permission_engine(
		q, [table for (_, table) in alias_map.values()], canonical_doctype(spec["from"])
	)
	for alias, (resolved_dt, table) in alias_map.items():
		q = _weave_record_gate(q, engine, alias, resolved_dt, table, spec, alias_map)
	return q, alias_map


# ---- Spec validation ------------------------------------------------


def _validate_spec_shape(spec: dict) -> None:
	"""Top-of-pipe shape check. Catches obvious mistakes early so the
	translator below can assume its inputs are well-formed."""
	allowed_keys = {
		"from",
		"alias",
		"joins",
		"select",
		"where",
		"group_by",
		"having",
		"order_by",
		"limit",
		"offset",
		"distinct",
	}
	unknown = set(spec) - allowed_keys
	if unknown:
		raise InvalidArgumentError(
			f"unknown query spec keys: {', '.join(sorted(str(key) for key in unknown))}. "
			"Use select for columns and aggregates, and where for filters. "
			f"Allowed keys: {', '.join(sorted(allowed_keys))}"
		)
	if "from" not in spec or not isinstance(spec["from"], str):
		raise InvalidArgumentError("spec.from must be a DocType name (string)")

	# v0.2 top-level fields.
	if "distinct" in spec and not isinstance(spec["distinct"], bool):
		raise InvalidArgumentError("spec.distinct must be true or false")
	if "offset" in spec and not isinstance(spec["offset"], int):
		raise InvalidArgumentError("spec.offset must be an integer")

	# ``select`` must be a list, not a string. A bare string passes the
	# truthy check and then ``for item in 'name'`` yields per-character
	# refs which the resolver silently turns into invalid SQL. Catch it
	# here. Also reject ``limit`` as a non-int (mirrors offset's check;
	# Python's ``int(10.5)`` would otherwise silently truncate to 10).
	if "select" in spec and not isinstance(spec["select"], list):
		raise InvalidArgumentError("spec.select must be a list")
	# Note: ``isinstance(True, int)`` is True in Python, so we explicitly
	# reject bools here - a stray ``limit: true`` would otherwise pass.
	if "limit" in spec:
		if isinstance(spec["limit"], bool) or not isinstance(spec["limit"], int):
			raise InvalidArgumentError("spec.limit must be an integer")

	if "joins" in spec:
		if not isinstance(spec["joins"], list):
			raise InvalidArgumentError("spec.joins must be a list")
		seen_aliases = {spec.get("alias") or spec["from"]}
		for i, j in enumerate(spec["joins"]):
			if not isinstance(j, dict):
				raise InvalidArgumentError(f"spec.joins[{i}] must be a dict")
			for k in ("doctype", "alias", "on"):
				if k not in j:
					raise InvalidArgumentError(f"spec.joins[{i}] missing required field: {k}")
			if j["alias"] in seen_aliases:
				raise InvalidArgumentError(
					f"spec.joins[{i}] alias {j['alias']!r} collides with another table in this query"
				)
			seen_aliases.add(j["alias"])
			if j.get("type", "inner") not in _JOIN_METHODS:
				raise InvalidArgumentError(f"spec.joins[{i}].type must be one of: {sorted(_JOIN_METHODS)}")

	for clause in ("where", "having"):
		if clause not in spec:
			continue
		if not isinstance(spec[clause], list):
			raise InvalidArgumentError(f"spec.{clause} must be a list")
		for i, p in enumerate(spec[clause]):
			if not isinstance(p, dict) or "op" not in p:
				raise InvalidArgumentError(f"spec.{clause}[{i}] must be a dict with 'op'")
			if not isinstance(p["op"], str) or p["op"] not in _OPERATORS:
				raise InvalidArgumentError(
					f"spec.{clause}[{i}].op {p['op']!r} not allowed; must be one of {sorted(_OPERATORS)}"
				)
			if clause == "where" and "agg" in p:
				# SQL filters rows before it groups them, so WHERE SUM(...) > 0 is refused
				# by the database (MariaDB 1111). Say so here, with the fix.
				raise InvalidArgumentError(
					f"spec.where[{i}] filters on an aggregate ({p['agg']!r}); totals such as sum "
					"or count can only be filtered in 'having', together with group_by."
				)


def _load_doctype_allowlist() -> set[str] | None:
	"""Read the per-site DocType allowlist from Jarvis Settings.

	Returns ``None`` when the field is unset or empty (default; means
	"no extra restriction beyond Frappe permissions"). Returns a
	normalised set of DocType names when configured. Accepts comma OR
	newline separation so operators can paste from either a CSV row or
	a one-DocType-per-line list.

	Whitespace is trimmed; empty entries are dropped. Names are NOT
	case-normalised (Frappe DocType names are case-sensitive) so a
	typo in the allowlist silently doesn't match — that's the right
	failure mode (closed by default).

	Reads via ``frappe.get_cached_doc`` to use Frappe's Single-doc
	cache (one in-memory dict per process) instead of an SQL round-
	trip on every call. The cached path also doesn't get fooled by
	callers who have ``patch('frappe.db.sql')`` in scope.

	Note: the underlying Jarvis Settings field is named
	``run_query_doctype_allowlist`` for historical reasons (it was
	introduced before this tool replaced the old SQL tool). The
	field name stays as-is to avoid a migration; one operator knob
	gates everything.
	"""
	try:
		settings = frappe.get_cached_doc("Jarvis Settings")
	except Exception:
		# Bench misconfig / migration in flight / similar. Failing
		# open is safe: the caller's ``has_permission`` gate already
		# ran on every referenced DocType.
		return None
	raw = (settings.get("run_query_doctype_allowlist") or "").strip()
	if not raw:
		return None
	parts = re.split(r"[,\n]", raw)
	cleaned = {p.strip() for p in parts if p.strip()}
	return cleaned if cleaned else None


def _collect_doctypes(spec: dict) -> list[str]:
	"""Return the list of DocTypes the spec references — FROM + joins,
	plus any EXISTS / NOT EXISTS sub-spec FROM + joins recursively.

	De-duplicated while preserving first-seen order so error messages
	read naturally to the operator.

	The recursion into sub-specs is what closes the side-channel: the
	caller iterates this list for both the role gate
	(``has_permission``) and the per-site allowlist gate, so every
	doctype touched anywhere in the spec — outer or nested — is
	subjected to both checks. The ``Engine.get_permission_conditions``
	weave for record-level User Permissions happens separately, at
	the outer level for FROM + joins (in ``query()``) and at each
	sub-query level (in ``_build_exists_criterion``)."""
	out: list[str] = []

	def _walk(node: dict) -> None:
		if not isinstance(node, dict):
			return
		from_dt = canonical_doctype(node.get("from"))
		if isinstance(from_dt, str) and from_dt not in out:
			out.append(from_dt)
		for j in node.get("joins") or []:
			dt = canonical_doctype(j.get("doctype"))
			if isinstance(dt, str) and dt not in out:
				out.append(dt)
		for predicate_list_key in ("where", "having"):
			for p in node.get(predicate_list_key) or []:
				if not isinstance(p, dict):
					continue
				if p.get("op") in ("exists", "not exists"):
					sub = p.get("value")
					if isinstance(sub, dict):
						_walk(sub)

	_walk(spec)
	return out


# ---- Identifier validation (SEC-003) --------------------------------


# Field names and aliases must be bare SQL identifiers. pypika quotes
# identifiers with backticks but does NOT escape a backtick/quote
# embedded inside the identifier, so a crafted field/alias such as
# ``foo`) UNION SELECT ... -- `` would break out of the quoting and
# inject SQL that runs with the site's FULL DB privilege
# (``frappe.set_user`` changes only the application user, not the DB
# user — an injected UNION can read ``__Auth`` and bypass the tool's own
# permission weave). Restrict every field/alias identifier to this
# character class before it reaches pypika. DocType names are validated
# separately — they legitimately contain spaces — via an existence check.
_IDENTIFIER_RE = re.compile(r"^[a-zA-Z0-9_]+$")


def _validate_identifier(value: Any, kind: str) -> None:
	"""Reject a field/alias identifier that isn't a bare
	``[A-Za-z0-9_]+`` token. Blocks backticks, quotes, spaces, parens,
	semicolons, and injection payloads such as ``) UNION SELECT`` before
	the value reaches pypika's identifier quoting."""
	if not isinstance(value, str) or not _IDENTIFIER_RE.match(value):
		raise InvalidArgumentError(
			f"invalid {kind}: only letters, digits, and underscores are allowed (got {value!r})"
		)


def _validate_doctype(dt: Any) -> None:
	"""Confirm ``dt`` is a real DocType. Real DocType names never carry
	backticks or quotes (Frappe forbids them), so an existence check is
	the injection guard for the table-name sink (``frappe.qb.DocType``)
	while still permitting the spaces legitimate DocType names contain
	(e.g. ``Sales Invoice``)."""
	if not isinstance(dt, str) or not dt.strip():
		raise InvalidArgumentError("DocType name must be a non-empty string")
	try:
		frappe.get_meta(dt)
	except Exception:
		raise InvalidArgumentError(f"unknown DocType: {dt!r}")


def _from_doctype(alias_map: dict) -> str:
	"""Return the FROM/base doctype of a query scope.

	``_build_from_and_aliases`` seeds ``alias_map`` with the FROM entry
	before any join is appended, so the first-inserted value is always the
	base doctype. Used to mirror ``db_query``'s field-level ACL parenttype
	handling: the base table is the "main" table, and every other
	referenced doctype is a joined table whose field permissions are
	governed by the base doctype (``parenttype``)."""
	return next(iter(alias_map.values()))[0]


_ACL_MEMO_ATTR = "_jarvis_query_permitted_fields_memo"


def _acl_memo_enabled() -> bool:
	"""Kill switch for the per-call permitted-field memo. Set
	``jarvis_disable_query_acl_memo: true`` in site_config (then restart the
	workers) to bypass it and recompute the field ACL fresh on every column
	reference. An emergency escape hatch: there is no runtime signal that would
	catch a memo bug in prod, so operators must be able to turn it off live
	without a code redeploy."""
	return not frappe.conf.get("jarvis_disable_query_acl_memo")


def _reset_acl_memo() -> None:
	"""Start a FRESH memo for one ``query()`` call (or disable it under the kill
	switch). Called once at the top of ``query()``. Deliberately per-CALL, not
	per-request: a permission mutation earlier in the same request (share_doc,
	update_doc) must not let a later query() read a stale ACL. Resetting at entry
	means each call starts clean and nothing else ever reads this attribute.

	(This is why ``frappe.request_cache`` is NOT used: it lives for the whole
	request and would serve that stale ACL to a later query() in the same request;
	it also keys on args only, so a user-in-key would be needed regardless. The
	hand-rolled per-call reset keeps this behaviour-identical to get_list, which
	recomputes the field ACL uncached every call.)"""
	setattr(frappe.local, _ACL_MEMO_ATTR, {} if _acl_memo_enabled() else None)


def _permitted_read_fields(dt: str, base_doctype: str | None) -> frozenset[str]:
	"""Fields on ``dt`` the current user may READ (the field-level permlevel ACL),
	memoized for the lifetime of one ``query()`` call.

	The underlying ``get_permitted_fields`` is NOT cached by Frappe and is called
	once per concrete column reference (select/where/having/group-by/order-by/
	join-on/EXISTS), so a wide query recomputed the identical ACL set — plus, in
	the no-permlevel-0 branch, a ``get_shared`` DB query — many times. Memoize on
	``(user, dt, base_doctype)``:
	  - ``user`` — belt-and-suspenders so the set can never be read across an
	    identity switch (the memo is per-call and one call is one user, but the
	    key makes a cross-user read structurally impossible).
	  - ``base_doctype`` — load-bearing: an EXISTS sub-FROM resolves the same
	    ``dt`` under a different base, which legitimately yields a DIFFERENT
	    permitted set (parenttype None vs the base).
	The result is a ``frozenset`` so a caller can never mutate the cached value.
	"""
	memo = getattr(frappe.local, _ACL_MEMO_ATTR, None)
	key = (frappe.session.user, dt, base_doctype)
	# ``key in memo``, not truthiness: an empty permitted set (e.g. a child-as-FROM
	# with zero readable parents) is a real, cacheable answer, not a miss.
	if memo is not None and key in memo:
		return memo[key]
	result = _compute_permitted_read_fields(dt, base_doctype)
	if memo is not None:
		memo[key] = result
	return result


def _compute_permitted_read_fields(dt: str, base_doctype: str | None) -> frozenset[str]:
	"""The uncached ACL computation behind ``_permitted_read_fields``.

	A child (istable) DocType carries no permissions of its own, so
	``get_permitted_fieldnames`` short-circuits to an EMPTY list for
	``parenttype=None`` (``frappe/model/meta.py``: ``if self.istable and not
	parenttype: return []``). That would reject EVERY field regardless of its
	real permlevel — the customer-reported bug when a child table is the
	FROM/base doctype (``dt == base_doctype``, so the plain resolution below
	yields ``parenttype=None``). Resolve the child's owning parent(s) instead —
	the same ``_child_table_parents`` derivation step 3 uses for the
	record-level gate — and permit a field if it is readable under ANY owning
	parent the caller can read the child through. A child JOINed under a parent
	that OWNS it carries that parent as ``base_doctype``, so use it directly. A
	``base_doctype`` that does not own the child (no Table field pointing at it)
	is NOT trusted: its DocPerms say nothing about the child, so the child's
	real readable parents are used instead. Non-child DocTypes keep the plain
	``parenttype`` resolution.
	"""
	if not frappe.get_meta(dt).istable:
		parenttype = None if (base_doctype is None or dt == base_doctype) else base_doctype
		return frozenset(
			get_permitted_fields(
				doctype=dt,
				parenttype=parenttype,
				permission_type="read",
				ignore_virtual=True,
			)
		)
	# Child table: evaluate its field ACL against the owning parent(s).
	from jarvis.tools.get_list import _child_table_parents, _readable_child_parents

	if (
		base_doctype
		and base_doctype != dt
		and not frappe.get_meta(base_doctype).istable
		and base_doctype in _child_table_parents(dt)
	):
		# The FROM/base genuinely OWNS this child (a Table field points at it), so
		# its DocPerms govern the child's fields: the usual parent -> child join,
		# and an EXISTS sub-FROM scoped to one owning parent.
		parents = [base_doctype]
	else:
		# Child as FROM, or JOINed under a DocType that does NOT own it. The FROM's
		# DocPerms say nothing about this child: trusting them let a caller read,
		# say, Delivery Note Item rates through their Sales Order permlevel by
		# joining the two on any ON condition. Use only the child's real parents
		# the caller can read it THROUGH - mirrors step 3's record-level gate.
		# Without that filter, an owning parent with zero DocPerm rows would make
		# get_permitted_fieldnames fall through to its "no permissions defined ->
		# all fields" branch (frappe/model/meta.py) and leak a permlevel-restricted
		# child field to a caller whose only real access path is a different, more
		# restrictive parent.
		parents = _readable_child_parents(dt)
	permitted: set[str] = set()
	for parent in parents:
		permitted |= set(
			get_permitted_fields(
				doctype=dt,
				parenttype=parent,
				permission_type="read",
				ignore_virtual=True,
			)
		)
	return frozenset(permitted)


def _validate_column(dt: str, field: str, base_doctype: str | None = None) -> None:
	"""Validate ``field`` is a real, READABLE column of DocType ``dt``.

	Two gates, in order:

	1. **Existence.** The identifier-syntax check first (rejects malicious
	   characters), then column existence via ``get_valid_columns()`` —
	   which includes the standard fields (name / owner / creation /
	   modified / modified_by / idx / docstatus) and, for child tables,
	   parent / parentfield / parenttype. ``get_valid_columns()`` omits the
	   optional meta columns (_assign / _comments / _liked_by / _user_tags /
	   _seen), which are nonetheless real, queryable columns on standard
	   doctypes — permit them too so a legitimate query (e.g. filtering on
	   ``_assign``) is not over-blocked.

	2. **Field-level (permlevel) read ACL.** ``get_valid_columns()`` proves
	   the column EXISTS but says nothing about whether the caller may READ
	   it. Frappe's ``get_list`` strips permlevel>0 fields the caller's
	   roles don't cover via ``apply_fieldlevel_read_permissions``
	   (``frappe/model/db_query.py``); this tool re-implements field
	   resolution from scratch, so it must mirror that gate or a caller with
	   plain doctype read (but no elevated-permlevel role) could
	   select / filter / order / group-by / having / join-on / EXISTS any
	   permlevel>0 field. We defer to ``frappe.model.get_permitted_fields``
	   — the exact helper ``apply_fieldlevel_read_permissions`` uses — which
	   already handles CORE_DOCTYPES (no field ACL), the always-allowed
	   standard / OPTIONAL fields, and child-table ``parenttype`` resolution.

	``base_doctype`` is the query scope's FROM doctype. Mirroring
	``apply_fieldlevel_read_permissions``, the base table is the "main"
	table (``parenttype=None``, i.e. ``self.parent_doctype``) and every
	OTHER referenced doctype is a joined table whose field ACL is governed
	by the base doctype's permissions (``parenttype=base_doctype``, i.e.
	``self.doctype``). When ``base_doctype`` is None (defensive default) or
	equals ``dt``, ``dt`` is treated as its own base.
	"""
	_validate_identifier(field, "field")
	try:
		valid_columns = frappe.get_meta(dt).get_valid_columns()
	except Exception:
		raise InvalidArgumentError(f"unknown DocType: {dt!r}")
	if field not in valid_columns and field not in _OPTIONAL_FIELDS:
		raise InvalidArgumentError(f"unknown column {field!r} on DocType {dt!r}")
	# Field-level (permlevel) read ACL — mirror get_list's
	# apply_fieldlevel_read_permissions. ``ignore_virtual=True`` matches
	# db_query (a virtual field carries no real column, so it never reaches
	# here anyway — its name fails the existence check above).
	# Standard framework columns (name/owner/creation/.../parent) carry no
	# permlevel restriction and are always readable - skip the permitted-
	# fields lookup for them: it is needless DB work in production for these
	# columns, and it lets a broadly-Engine-mocked query test resolve
	# standard-field references without recursing through the patched Engine.
	if field in _OPTIONAL_FIELDS or field in _DEFAULT_FIELDS or field in _CHILD_FIELDS:
		return
	# Credentials never leave through a column, whatever role the caller holds. This
	# covers select, where, having, join on, group_by, order_by and aggregate arguments:
	# all resolve their column here.
	refuse_secret_fields(dt, [field])
	if (
		isinstance(dt, str)
		and dt.casefold() == "deleted document"
		and isinstance(field, str)
		and field.casefold() == "data"
	):
		# The whole deleted record, credential records included. get_list reads it under
		# a deleted_doctype filter it can verify; a query spec has no such scope.
		raise PermissionDeniedError(
			"Deleted Document.data is not readable in a query. Use get_list with a filter on deleted_doctype."
		)
	if isinstance(dt, str) and dt.casefold() == "version" and field.casefold() == "data":
		# Recorded field values, credential fields included. get_list removes those.
		raise PermissionDeniedError(
			"Version.data is not readable in a query. Use get_list with plain fields."
		)
	# Field-level ACL — permlevel-aware AND child-table-aware. A child (istable)
	# DocType queried as the FROM/base doctype (dt == base_doctype) has no
	# standalone permissions, so resolving it with parenttype=None blackholes
	# every field; _permitted_read_fields resolves child fields against the
	# owning parent(s) instead. See its docstring.
	permitted = _permitted_read_fields(dt, base_doctype)
	# OPTIONAL_FIELDS are always readable (mirrors
	# apply_fieldlevel_read_permissions' explicit ``column in
	# OPTIONAL_FIELDS`` allowance) even when absent from the permitted set.
	if field not in permitted and field not in _OPTIONAL_FIELDS:
		if frappe.get_meta(dt).istable:
			# A child field's permission level is defined on its owning
			# parent(s); point the caller there instead of at the child, which
			# carries no permissions of its own.
			from jarvis.tools.get_list import _readable_child_parents

			parents = ", ".join(_readable_child_parents(dt))
			raise PermissionDeniedError(
				f"no read permission on field {field!r} of DocType {dt!r} "
				f"(restricted by permission level; for child-table fields the "
				f"permission level is granted on the parent DocType: {parents})"
			)
		raise PermissionDeniedError(
			f"no read permission on field {field!r} of DocType {dt!r} (restricted by permission level)"
		)


# ---- Record-level permission weave (per-alias record gate) ----------


def _make_permission_engine(query_builder, tables: list, doctype: str):
	"""Instantiate a bare ``frappe.database.query.Engine`` wired with the few
	attributes its permission-condition helpers read.

	``Engine`` is normally bootstrapped through ``get_query()``; the query tool
	builds its own qb query, so we set the attributes directly:

	- ``user`` / ``ignore_user_permissions`` / ``ignore_permissions`` — the
	  permission flags every helper branches on;
	- ``query`` — shared (read-only) so hooks that introspect the join graph
	  see the full query;
	- ``tables`` — some ``permission_query_conditions`` hooks consult it;
	- ``doctype`` — hooks format the main table name as ``f"tab{self.doctype}"``,
	  so an unset value crashes the first such hook with AttributeError.
	- ``reference_doctype``: v16 reads it for every User Permission row with
	  ``applicable_for`` set, so an unset value raises AttributeError. Frappe 15's
	  Engine never reads it; the attribute is inert there.

	Factored from the three call sites: the outer step-6 weave, the EXISTS
	sub-query weave, and the child-scope subquery build.
	"""
	from frappe.database.query import Engine

	engine = Engine()
	engine.user = frappe.session.user
	engine.ignore_user_permissions = False
	engine.ignore_permissions = False
	engine.query = query_builder
	engine.tables = list(tables)
	engine.doctype = doctype
	engine.reference_doctype = doctype
	return engine


def _weave_record_gate(q, engine, alias: str, resolved_dt: str, table, node_spec: dict, alias_map: dict):
	"""AND this alias's record-level permission predicate into ``q``; return ``q``.

	Non-child DocType: the framework ``Engine.get_permission_conditions`` as
	before, but a raised ``frappe.PermissionError`` (raw HTML) is normalised to
	a clean ``PermissionDeniedError``.

	Child (istable) DocType: NEVER call ``get_permission_conditions`` on the
	child — it carries no permissions of its own, so the framework raises the
	raw ``Insufficient Permission`` error. Administrator is unrestricted
	(framework ``allow_everything`` parity, preserving the admin FROM-child
	path). A non-admin child is scoped to a single owning parent the caller can
	read — resolved from THIS alias's join/where signals — mirroring
	``get_list(child, parent_doctype=P)``.
	"""
	if frappe.get_meta(resolved_dt).istable:
		if frappe.session.user == "Administrator":
			return q
		parent_dt = _child_scoping_parent(resolved_dt, alias, node_spec, alias_map)
		# Read on the parent covers permlevel 0 only; the parent's Table field
		# holding this child can sit at a higher permlevel.
		from jarvis.tools.get_list import assert_child_table_field_readable

		assert_child_table_field_readable(resolved_dt, parent_dt)
		cond = _child_record_scope(table, resolved_dt, parent_dt)
		if cond is not None:
			q = q.where(cond)
		return q
	# One engine serves every alias; User Permission ``applicable_for`` rows are
	# matched against the DocType whose table is being gated.
	engine.reference_doctype = resolved_dt
	try:
		cond = compat.permission_conditions(engine, resolved_dt, table)
	except frappe.PermissionError:
		raise PermissionDeniedError(f"no read permission on DocType {resolved_dt!r}")
	if cond is not None:
		q = q.where(cond)
	return q


def _child_scoping_parent(child_dt: str, child_alias: str, node_spec: dict, alias_map: dict) -> str:
	"""Resolve the ONE parent DocType a child alias's rows are scoped to, or
	raise a clean ``PermissionDeniedError``.

	Structural resolution only (no SQL parsing — reads the same dicts the
	builder consumes). ``node_spec`` is the outer ``spec`` at the outer weave
	site, the ``sub_spec`` at the EXISTS site.

	1. Explicit signals (join ``parent``/``name`` link or ``parenttype``
	   literal) → exactly 1 distinct owning parent: use it IF the caller can
	   read the child through it, else DENY; >1 (conflicting) → DENY ambiguous.
	2. Signals that name only DocTypes which do not own the child (a Sales Team
	   joined to a Quotation, which has no Sales Team table) → InvalidArgumentError
	   naming the real parents: the query is wrong, not the caller's access.
	3. No signals → the parents the caller can read the child through: 0 → DENY
	   (defensive; step 3 already gates this), 1 → use it, >1 → DENY ambiguous.
	"""
	from jarvis.tools.get_list import _child_table_parents, _readable_child_parents

	owning_parents = _child_table_parents(child_dt)
	owning = set(owning_parents)
	signals = _collect_scoping_signals(child_dt, child_alias, node_spec, alias_map, owning)
	if not signals:
		named = _collect_scoping_signals(child_dt, child_alias, node_spec, alias_map, None)
		if named:
			raise InvalidArgumentError(
				_not_a_parent_message(child_dt, child_alias, sorted(named), owning_parents)
			)
	if signals:
		if len(signals) > 1:
			raise PermissionDeniedError(_ambiguous_scope_message(child_dt, child_alias, sorted(signals)))
		(pinned,) = tuple(signals)
		if frappe.has_permission(child_dt, ptype="read", parent_doctype=pinned):
			return pinned
		raise PermissionDeniedError(
			f"no read permission on child DocType '{child_dt}' through parent "
			f"'{pinned}'; you can read it through: {', '.join(_readable_child_parents(child_dt))}"
		)
	readable = _readable_child_parents(child_dt)
	if not readable:
		# Defensive: step 3's DocType gate already denies a child with no
		# readable parents. Kept parent-oriented in case a path reaches here.
		raise PermissionDeniedError(
			f"no read permission on child DocType '{child_dt}': child tables are "
			f"readable only through a parent DocType, and you cannot read any of "
			f"its parents ({', '.join(owning_parents)})"
		)
	if len(readable) > 1:
		raise PermissionDeniedError(_ambiguous_scope_message(child_dt, child_alias, readable))
	return readable[0]


def _ambiguous_scope_message(child_dt: str, child_alias: str, parents: list) -> str:
	"""Denial when a child alias could be scoped to more than one readable
	parent (no disambiguating signal, or conflicting signals)."""
	return (
		f"cannot scope record-level permissions for child DocType '{child_dt}': "
		f"you can read it through multiple parent DocTypes ({', '.join(parents)}); "
		f"join {child_alias}.parent to <parent_alias>.name of ONE of these "
		f"parents, or filter {child_alias}.parenttype = '<Parent>', so rows can "
		f"be scoped to a single parent"
	)


def _not_a_parent_message(child_dt: str, child_alias: str, named: list, owning_parents: list) -> str:
	"""A child alias tied to DocTypes that have no Table field for it: no row can
	ever match, so say which DocTypes do own it instead of a permission denial."""
	return (
		f"{' / '.join(repr(dt) for dt in named)} has no '{child_dt}' table, so "
		f"{child_alias}.parent never matches it: '{child_dt}' rows belong only to "
		f"{', '.join(owning_parents) or 'no DocType'}. Join {child_alias}.parent to the name "
		f"of one of those, or read the answer from a field of {named[0]!r} itself"
	)


def _literal_owning_parent(ref, alias_map: dict, owning: set | None) -> str | None:
	"""``ref`` is a ``parenttype`` comparand. Mirror ``_build_on_criterion``'s
	literal detection: a string is a field reference only when it is
	``alias.field`` with a KNOWN alias — otherwise it is a literal. Return the
	literal when it names an owning parent (any literal when ``owning`` is None)."""
	if not isinstance(ref, str):
		return None
	is_field_ref = "." in ref and ref.split(".", 1)[0] in alias_map
	if is_field_ref:
		return None
	return ref if owning is None or ref in owning else None


def _collect_scoping_signals(
	child_dt: str, child_alias: str, node_spec: dict, alias_map: dict, owning: set | None
) -> set:
	"""Explicit scoping signals for THIS child alias, read structurally from
	``node_spec``'s join ON dicts and TOP-LEVEL where equalities only:

	- ``<child_alias>.parent == <other_alias>.name`` where ``<other_alias>``'s
	  doctype is an owning parent (both orientations; in a sub-spec also the
	  correlated ``{"$field": "<outer_alias>.name"}`` form);
	- ``<child_alias>.parenttype == <string literal>`` naming an owning parent.

	Returns the set of distinct owning-parent doctypes signalled. With ``owning``
	None, every DocType so named is returned, owning or not.
	"""
	parent_ref = f"{child_alias}.parent"
	parenttype_ref = f"{child_alias}.parenttype"
	signals: set = set()

	def _owning_of_name_ref(ref) -> str | None:
		# "<alias>.name" whose alias resolves to an owning-parent doctype.
		if isinstance(ref, str) and ref.count(".") == 1:
			other_alias, col = ref.split(".", 1)
			if (
				col == "name"
				and other_alias in alias_map
				and (owning is None or alias_map[other_alias][0] in owning)
			):
				return alias_map[other_alias][0]
		return None

	# JOIN ON equalities (dict of lhs -> rhs).
	for j in node_spec.get("joins") or []:
		on = j.get("on")
		if not isinstance(on, dict):
			continue
		for lhs, rhs in on.items():
			# parent <-> name link (either orientation).
			link = None
			if lhs == parent_ref:
				link = _owning_of_name_ref(rhs)
			elif rhs == parent_ref:
				link = _owning_of_name_ref(lhs)
			if link:
				signals.add(link)
			# parenttype = literal (either orientation).
			pt = None
			if lhs == parenttype_ref:
				pt = _literal_owning_parent(rhs, alias_map, owning)
			elif rhs == parenttype_ref:
				pt = _literal_owning_parent(lhs, alias_map, owning)
			if pt:
				signals.add(pt)

	# TOP-LEVEL where equalities.
	for w in node_spec.get("where") or []:
		if not isinstance(w, dict) or w.get("op") != "=":
			continue
		field = w.get("field")
		value = w.get("value")
		if field == parenttype_ref and isinstance(value, str) and (owning is None or value in owning):
			signals.add(value)
		elif field == parent_ref and isinstance(value, dict) and "$field" in value:
			# Correlated sub-spec form: c.parent = {"$field": "outer.name"}.
			link = _owning_of_name_ref(value["$field"])
			if link:
				signals.add(link)
	return signals


def _child_record_scope(child_table, child_dt: str, parent_dt: str):
	"""Record-level scope predicate for a child alias, pinned to ``parent_dt``.

	For a Single parent the parent SUBQUERY is skipped (a Single has no
	per-record rows and no real ``tab<Single>`` table), but the ``parenttype``
	conjunct is STILL applied — dropping it (H1) would let a user who can read a
	Single that shares this child table with a transactional parent read every
	OTHER parent's child rows too. Shape::

	    child.name IS NULL
	    OR ( child.parenttype = 'Parent'
	         AND child.parent IN (SELECT name FROM `tabParent` WHERE <cond>) )

	``<cond>`` is the PARENT's own record-level permission condition, evaluated
	on an UNALIASED parent table inside the subquery so raw-SQL
	``permission_query_conditions`` hooks that reference ``\\`tabParent\\``
	resolve. The ``isin`` conjunct is emitted only when the parent is restricted
	(``cond is not None``). The ``name IS NULL`` guard preserves a LEFT-joined
	child's null-extended row (NULL name, carries no data, cannot leak) under a
	single predicate shape for every join type.
	"""
	scoped = child_table.parenttype == parent_dt
	if not frappe.get_meta(parent_dt).issingle:
		parent_table = frappe.qb.DocType(parent_dt)
		sub_q = frappe.qb.from_(parent_table).select(parent_table.name)
		engine = _make_permission_engine(sub_q, [parent_table], parent_dt)
		cond = compat.permission_conditions(engine, parent_dt, parent_table)
		if cond is not None:
			sub_q = sub_q.where(cond)
			scoped = scoped & child_table.parent.isin(sub_q)
	return child_table.name.isnull() | scoped


# ---- Translation: spec → qb expressions -----------------------------


def _build_from_and_aliases(spec: dict) -> tuple[Any, dict]:
	"""Build the FROM table and seed the alias_map with the FROM entry.
	The alias_map maps spec-alias → (doctype, pypika.Table) so later
	stages can resolve ``"alias.field"`` references."""
	from_dt = canonical_doctype(spec["from"])
	# SEC-003: validate the table-name sink and any explicit alias before
	# they reach pypika. The doctype-name fallback (below) is guarded by
	# the existence check; an explicitly-supplied alias flows into
	# ``.as_()`` and must be a bare identifier.
	_validate_doctype(from_dt)
	alias = spec.get("alias") or spec["from"]  # as the spec's own references spell it
	if spec.get("alias"):
		_validate_identifier(spec["alias"], "alias")
	# ``frappe.qb.DocType("Name")`` returns a pypika Table; ``.as_(alias)``
	# applies the alias. When the spec doesn't supply an alias we still
	# call ``.as_()`` so the doctype name + alias_map stay symmetric.
	table = frappe.qb.DocType(from_dt).as_(alias)
	alias_map = {alias: (from_dt, table)}
	return table, alias_map


def _bare_name_is_column(name: str, alias_map: dict) -> bool:
	"""True when ``name`` is a real column of any table in scope, i.e. one MariaDB
	could resolve an unqualified reference to. MariaDB column names are
	case-insensitive, so ``Rate`` collides with the ``rate`` column."""
	folded = name.casefold()
	return any(
		folded in {column.casefold() for column in frappe.get_meta(dt).get_valid_columns()}
		for dt, _table in alias_map.values()
	)


def _resolve_field(
	field_ref: str,
	alias_map: dict,
	allow_alias: bool = False,
	select_aliases: frozenset = frozenset(),
	group_by: bool = False,
):
	"""Resolve a ``"alias.field"`` reference to a pypika Field.

	When ``allow_alias=True`` (ORDER BY / GROUP BY), a bare name (no dot) that
	is a declared SELECT output alias (``select_aliases``, e.g. ``total_qty``) is
	returned as an unqualified pypika ``Field``. Any OTHER bare name is a real
	column and is resolved - and permlevel-checked - like any column: emitting it
	unqualified would let MariaDB resolve it to the physical column and order or
	group by a field the caller cannot read, leaking its ranking / distribution.

	GROUP BY additionally refuses the alias shortcut when the alias shares its
	name with a real column in scope: MariaDB resolves an unqualified GROUP BY
	name against the FROM tables BEFORE the SELECT aliases (ORDER BY is the
	reverse, so a colliding ORDER BY alias is safe), so ``group_by: ["rate"]``
	with an innocuous ``... as rate`` would still group by the hidden column."""
	# Reject empty / non-string / dot-only refs. Without this, callers
	# producing accidental empty strings (e.g. GROUP BY with an empty
	# entry, ORDER BY with an unset field) would silently produce
	# ``table[""]`` which generates invalid SQL with an empty column
	# reference.
	if not isinstance(field_ref, str) or not field_ref.strip():
		raise InvalidArgumentError(f"field reference must be a non-empty string, got {field_ref!r}")
	if "." not in field_ref:
		if (
			allow_alias
			and field_ref in select_aliases
			and not (group_by and _bare_name_is_column(field_ref, alias_map))
		):
			# A declared SELECT output alias rather than a physical column: column
			# existence isn't knowable for it, so only SEC-003 identifier syntax
			# applies. The aliased expression was itself ACL-checked in SELECT.
			_validate_identifier(field_ref, "field")
			from pypika import Field

			return Field(field_ref)
		# A bare reference like "name" is ambiguous in a join; require
		# the alias prefix for clarity.
		if len(alias_map) == 1:
			# Single-doctype query — the alias is unambiguous; resolve
			# against the only table.
			((dt, table),) = list(alias_map.values())
			# SEC-003: validate the column identifier + existence, and the
			# field-level (permlevel) read ACL. Single-table query, so ``dt``
			# is its own base doctype (parenttype resolves to None).
			_validate_column(dt, field_ref, _from_doctype(alias_map))
			return table[field_ref]
		raise InvalidArgumentError(
			f"field reference {field_ref!r} is ambiguous in a multi-table "
			f"query; prefix with the alias (e.g. 'si.name')"
		)
	alias, field = field_ref.split(".", 1)
	# Both halves of an alias.field reference must be non-empty.
	# ``"si."`` would otherwise produce ``table[""]`` and ``".name"``
	# would look up an empty alias - both generate invalid SQL.
	if not alias or not field:
		raise InvalidArgumentError(
			f"field reference {field_ref!r} must be of the form 'alias.field' with both halves non-empty"
		)
	if alias not in alias_map:
		raise InvalidArgumentError(
			f"field reference {field_ref!r} uses unknown alias {alias!r}; known aliases: {sorted(alias_map)}"
		)
	dt, table = alias_map[alias]
	# SEC-003: validate the column identifier + existence against the
	# resolved DocType before it reaches pypika's ``table[field]`` sink,
	# plus the field-level (permlevel) read ACL. ``dt`` may be a joined /
	# child table, so its field permissions are governed by the FROM/base
	# doctype (parenttype) — mirrors apply_fieldlevel_read_permissions.
	_validate_column(dt, field, _from_doctype(alias_map))
	return table[field]


def _build_on_criterion(on_spec: dict, alias_map: dict) -> Criterion:
	"""Build the JOIN ON criterion from a dict of column-equalities.

	The ``on`` shape is ``{"sii.parent": "si.name"}`` — left key is a
	field reference, right value is either another field reference (for
	column-equality, the common case) or a literal value (for static
	conditions). We auto-detect: if the value resolves as a known
	alias.field, treat it as column-equality; otherwise as a literal.
	"""
	# Empty ``on`` dict produces no equality terms; ``terms[0]`` below
	# would IndexError. Surface a clear error instead.
	if not isinstance(on_spec, dict) or not on_spec:
		raise InvalidArgumentError(
			"join.on must be a non-empty dict mapping lhs to rhs field "
			"references (e.g. {'sii.parent': 'si.name'})"
		)
	terms = []
	for lhs_ref, rhs_ref in on_spec.items():
		lhs = _resolve_field(lhs_ref, alias_map)
		# Treat as column-equality if rhs looks like alias.field with a
		# known alias. Otherwise it's a literal value.
		if isinstance(rhs_ref, str) and "." in rhs_ref and rhs_ref.split(".", 1)[0] in alias_map:
			rhs = _resolve_field(rhs_ref, alias_map)
		else:
			rhs = rhs_ref
		terms.append(lhs == rhs)
	# Multiple ON conditions get AND-combined.
	out: Criterion = terms[0]
	for t in terms[1:]:
		out = out & t
	return out


def _build_select(select_spec: list, alias_map: dict) -> list:
	"""Translate the select list. Entries can be:
	- bare string ``"si.customer"`` → resolved field
	- dict ``{"agg": "sum", "field": "sii.qty", "as": "total_qty"}`` →
	  aggregate function wrapping the field, with ``.as_()`` aliased.
	- dict with ``"distinct": True`` (v0.2) → ``COUNT(DISTINCT field)``
	  etc. Applies to all aggregates uniformly; qb rejects semantically
	  invalid combos (e.g. ``MIN(DISTINCT x)``) at SQL-build time.
	- dict ``{"expr": <tree>, "as": "alias"}`` (v0.3) → expression DSL
	  translated via ``_expr.build_expr``. The expression may itself be
	  a function call, field reference, or literal. Aliasing is
	  mandatory for expression entries (otherwise the column name is
	  whatever pypika emits from the expression, which is brittle)."""
	out = []
	for item in select_spec:
		if isinstance(item, str):
			out.append(_resolve_field(item, alias_map))
		elif isinstance(item, dict):
			# SEC-003: the ``as`` output alias flows into pypika's
			# ``.as_()``; validate it before it is used below.
			if "as" in item:
				_validate_identifier(item["as"], "alias")
			if "expr" in item and "agg" not in item:
				# Plain expression projection: {"expr": ..., "as": ...}
				if "as" not in item:
					raise InvalidArgumentError("select expression entries must carry an 'as' alias")
				_expr.validate_expr(item["expr"])
				built = _expr.build_expr(
					item["expr"],
					lambda ref: _resolve_field(ref, alias_map),
					lambda pr: _build_predicate(pr, alias_map),
				)
				out.append(built.as_(item["as"]))
			else:
				expr = _build_aggregate(item, alias_map)
				if "as" in item:
					expr = expr.as_(item["as"])
				out.append(expr)
		else:
			raise InvalidArgumentError(f"select entry must be a string or dict; got {type(item).__name__}")
	return out


def _build_aggregate(spec: dict, alias_map: dict):
	"""Build a single aggregate expression from a spec entry. Shared
	between ``_build_select`` and ``_build_predicate`` so the DISTINCT
	modifier (v0.2) lands in one place.

	pypika's aggregate classes accept a ``Field`` (or string for the
	``COUNT(*)`` special case). For DISTINCT support, the canonical
	pypika idiom is ``Count(field).distinct()`` - the aggregate gets
	wrapped, then ``.distinct()`` toggles the inner column to a
	DISTINCT projection. Same shape works across the aggregate family.
	"""
	agg_name = spec.get("agg")
	if agg_name not in _AGGREGATES:
		raise InvalidArgumentError(
			f"aggregate {agg_name!r} not allowed; must be one of {sorted(_AGGREGATES)}"
		)
	field_ref = spec.get("field")
	# v0.3: aggregates can wrap an expression instead of a bare field.
	# ``{"agg": "sum", "expr": <tree>, ...}`` produces ``SUM(<expr>)``.
	# Mutually exclusive with ``field``.
	agg_expr = spec.get("expr")
	if agg_expr is not None and field_ref is not None:
		raise InvalidArgumentError(f"aggregate {agg_name!r} cannot have both 'field' and 'expr'")
	if agg_name == "count" and field_ref == "*":
		# COUNT(*) and COUNT(DISTINCT *) - the latter is pointless but
		# pypika accepts it; we don't gate semantics, only shapes.
		expr = fn.Count("*")
	elif field_ref:
		expr = _AGGREGATES[agg_name](_resolve_field(field_ref, alias_map))
	elif agg_expr is not None:
		_expr.validate_expr(agg_expr)
		inner = _expr.build_expr(
			agg_expr,
			lambda ref: _resolve_field(ref, alias_map),
			lambda pr: _build_predicate(pr, alias_map),
		)
		expr = _AGGREGATES[agg_name](inner)
	else:
		raise InvalidArgumentError(f"aggregate {agg_name!r} missing 'field' or 'expr' (use '*' for COUNT(*))")
	if spec.get("distinct"):
		# Toggle DISTINCT on the inner column. pypika's
		# AggregateFunction.distinct() is the canonical entry point.
		expr = expr.distinct()
	return expr


def _build_predicate(p: dict, alias_map: dict, depth: int = 1) -> Criterion:
	"""Translate a WHERE/HAVING predicate dict to a pypika Criterion.

	Predicate shapes:

	- Plain field predicate::

	    {"field": "si.status", "op": "=", "value": "Submitted"}

	- Aggregate predicate (HAVING)::

	    {"agg": "sum", "field": "sii.qty", "op": ">", "value": 100}

	- Set-existence (v0.2)::

	    {"op": "not exists", "value": <stripped sub-spec>}

	The aggregate variant wraps the field in the agg function; we
	support both shapes in WHERE and HAVING uniformly so the agent
	doesn't have to remember which clause permits which.

	``depth`` tracks subquery nesting for the EXISTS recursion cap
	(default 1 = outer query; each EXISTS nesting increments).

	A predicate missing its ``op``, or the ``value`` its operator compares with,
	is the caller's to fix: an ``InvalidArgumentError``, never a KeyError (an HTTP
	500 the model cannot act on). ``where`` / ``having`` are shape-checked up
	front, but a CASE ``when`` predicate reaches this function unchecked.
	"""
	if not isinstance(p, dict):
		raise InvalidArgumentError(
			"a predicate must be a dict, e.g. {'field': 'status', 'op': '=', 'value': 'Paid'}"
		)
	op = p.get("op")
	if not op:
		raise InvalidArgumentError(
			"predicate missing 'op', e.g. {'field': 'status', 'op': '=', 'value': 'Paid'}"
		)
	if not isinstance(op, str):
		raise InvalidArgumentError(f"predicate 'op' must be a string such as '='; got {type(op).__name__}")
	if op in _VALUE_OPERATORS and "value" not in p:
		raise InvalidArgumentError(f"predicate with op {op!r} needs a 'value'")

	# v0.2: EXISTS / NOT EXISTS take a sub-spec as ``value`` rather
	# than a literal. Handle these BEFORE the lhs/rhs path since
	# they don't have a ``field`` or ``agg`` lhs.
	if op in ("exists", "not exists"):
		sub_spec = p.get("value")
		if not isinstance(sub_spec, dict):
			raise InvalidArgumentError(f"{op!r} requires a sub-spec dict as 'value'")
		return _build_exists_criterion(
			sub_spec,
			alias_map,
			depth,
			negate=(op == "not exists"),
		)

	# Resolve the left side: bare field, aggregate, or v0.3 expression.
	if "agg" in p:
		lhs = _build_aggregate(p, alias_map)
	elif "expr" in p:
		# v0.3: WHERE / HAVING can predicate against an expression.
		_expr.validate_expr(p["expr"])
		lhs = _expr.build_expr(
			p["expr"],
			lambda ref: _resolve_field(ref, alias_map),
			lambda pr: _build_predicate(pr, alias_map),
		)
	else:
		field_ref = p.get("field")
		if not field_ref:
			raise InvalidArgumentError("predicate missing 'field', 'agg', or 'expr'")
		lhs = _resolve_field(field_ref, alias_map)

	# Apply the operator. Each branch produces a Criterion.
	if op == "=":
		return lhs == p["value"]
	if op == "!=":
		return lhs != p["value"]
	if op == "<":
		return lhs < p["value"]
	if op == "<=":
		return lhs <= p["value"]
	if op == ">":
		return lhs > p["value"]
	if op == ">=":
		return lhs >= p["value"]
	if op == "in":
		values = p.get("value")
		if not isinstance(values, list):
			raise InvalidArgumentError(f"'in' operator requires a list value; got {type(values).__name__}")
		return lhs.isin(values)
	if op == "not in":
		values = p.get("value")
		if not isinstance(values, list):
			raise InvalidArgumentError("'not in' operator requires a list value")
		return lhs.notin(values)
	if op == "like":
		return lhs.like(p["value"])
	if op == "not like":
		return lhs.not_like(p["value"])
	if op == "is null":
		return lhs.isnull()
	if op == "is not null":
		return lhs.isnotnull()
	if op == "between":
		values = p.get("value")
		if not isinstance(values, list) or len(values) != 2:
			raise InvalidArgumentError("'between' operator requires a 2-element list value")
		return lhs[slice(*values)]
	# Unreachable - _validate_spec_shape already restricts op to _OPERATORS.
	raise InvalidArgumentError(f"unsupported operator: {op}")


# ---- v0.2: EXISTS / NOT EXISTS sub-specs ----------------------------


# Fields the stripped sub-spec is NOT allowed to carry. Subqueries
# inside EXISTS don't need aggregates / ordering / paging - the engine
# just checks if any row matches, so SELECT / GROUP BY / HAVING /
# ORDER BY / LIMIT / OFFSET / DISTINCT are all noise. Reject up front
# so the agent gets a clear error rather than building a spec the
# qb side silently ignores.


def _build_exists_criterion(sub_spec: dict, outer_alias_map: dict, depth: int, *, negate: bool) -> Criterion:
	"""Build an EXISTS or NOT EXISTS criterion from a stripped sub-spec.

	The sub-spec carries only ``from``, ``alias``, ``joins``, ``where``.
	The outer ``alias_map`` is needed so the sub-spec's WHERE can
	reference outer-query columns via the ``{"$field": "alias.col"}``
	correlated-reference marker.

	Depth-counted to cap recursion at ``_MAX_SUBSPEC_DEPTH``. The outer
	query is depth=1; the first nested EXISTS is depth=2; depth=3
	raises - one level of nesting is the realistic ceiling and deeper
	specs are usually agent confusion or runaway payloads.

	Returns a pypika Criterion suitable for ``.where(...)``. NOT EXISTS
	is built via pypika's ``~`` negation on the EXISTS criterion (a
	standard pypika Term operator), avoiding a separate code path.
	"""
	if depth + 1 > _MAX_SUBSPEC_DEPTH:
		raise InvalidArgumentError(
			f"EXISTS / NOT EXISTS sub-spec nesting exceeds the {_MAX_SUBSPEC_DEPTH}-"
			f"level cap. Restructure the query to flatten the membership "
			f"check (e.g. a LEFT JOIN at the outer level)."
		)

	# Validate shape: only the four allowed fields are present.
	if not isinstance(sub_spec, dict):
		raise InvalidArgumentError("EXISTS sub-spec must be a dict")
	if "from" not in sub_spec or not isinstance(sub_spec["from"], str):
		raise InvalidArgumentError("EXISTS sub-spec.from must be a DocType name (string)")
	unknown = set(sub_spec) - {"from", "alias", "joins", "where"}
	if unknown:
		raise InvalidArgumentError(
			f"EXISTS sub-spec must not include {', '.join(repr(key) for key in sorted(unknown, key=str))}; "
			"subqueries only carry from + alias + joins + where. Use where for filters."
		)

	# Build the inner alias_map. The OUTER aliases stay reachable for
	# correlated references via the ``$field`` marker; they're folded
	# into the inner map under their original keys. If the sub-spec
	# accidentally re-uses an outer alias, that's a real collision -
	# refuse with a clean error.
	sub_from_table, sub_alias_map = _build_from_and_aliases(sub_spec)
	for outer_alias in outer_alias_map:
		if outer_alias in sub_alias_map:
			raise InvalidArgumentError(
				f"EXISTS sub-spec alias {outer_alias!r} collides with "
				f"the outer query's alias of the same name"
			)
		# Outer aliases are visible-but-not-redefinable inside the
		# subquery. We add them so $field markers resolve, but we also
		# track that they are outer-scope so the subquery doesn't
		# accidentally pull them into its FROM (handled because we
		# only consult these for resolving $field markers, not for
		# the qb.from_() chain).
		sub_alias_map[outer_alias] = outer_alias_map[outer_alias]

	# Sub-spec joins land in the inner alias_map as usual.
	sub_q = frappe.qb.from_(sub_from_table)
	for j in sub_spec.get("joins") or []:
		if j.get("type", "inner") not in _JOIN_METHODS:
			raise InvalidArgumentError(
				f"EXISTS sub-spec.joins[*].type must be one of: {sorted(_JOIN_METHODS)}"
			)
		for k in ("doctype", "alias", "on"):
			if k not in j:
				raise InvalidArgumentError(f"EXISTS sub-spec.joins[*] missing required field: {k}")
		if j["alias"] in sub_alias_map:
			raise InvalidArgumentError(f"EXISTS sub-spec alias {j['alias']!r} collides")
		# SEC-003: validate the sub-spec join's table-name + alias sinks.
		join_dt = canonical_doctype(j["doctype"])
		_validate_doctype(join_dt)
		_validate_identifier(j["alias"], "alias")
		joined_table = frappe.qb.DocType(join_dt).as_(j["alias"])
		sub_alias_map[j["alias"]] = (join_dt, joined_table)
		on_criterion = _build_on_criterion(j["on"], sub_alias_map)
		join_method_name = _JOIN_METHODS[j.get("type", "inner")]
		sub_q = getattr(sub_q, join_method_name)(joined_table).on(on_criterion)

	# Sub-spec WHERE. Predicates may carry ``$field`` markers for
	# correlated references; resolve those before handing to the
	# regular predicate builder. Skip correlated-ref resolution for
	# nested EXISTS / NOT EXISTS predicates - their ``value`` is a
	# deeper sub-spec that gets its own recursive call through
	# ``_build_exists_criterion``, and any ``$field`` markers inside
	# that deeper level resolve against the deeper alias_map, not
	# this one.
	for w in sub_spec.get("where") or []:
		if w.get("op") in ("exists", "not exists"):
			resolved = w
		else:
			resolved = _resolve_correlated_refs(w, sub_alias_map)
		sub_q = sub_q.where(_build_predicate(resolved, sub_alias_map, depth=depth + 1))

	# Record-level permission weave for the sub-query. Without this
	# the EXISTS / NOT EXISTS form becomes a side-channel: a caller
	# with role-read on the sub-spec's DocType but a User Permission
	# restricting which records they can see would otherwise leak
	# existence over the full table. Mirror the outer query's
	# pipeline — instantiate an Engine, share the sub-query, and AND
	# each sub-spec doctype's get_permission_conditions() into the
	# sub-query WHERE. Outer aliases that we folded into
	# sub_alias_map for $field resolution are skipped — they were
	# already perm-gated at the outer level (and weaving them again
	# here would double-filter).
	# Only the sub-spec's own tables, not the outer-scoped aliases.
	sub_local_aliases = {
		a: (dt, table) for a, (dt, table) in sub_alias_map.items() if a not in outer_alias_map
	}
	sub_engine = _make_permission_engine(
		sub_q, [table for (_, table) in sub_local_aliases.values()], canonical_doctype(sub_spec["from"])
	)
	# Apply the record gate to every alias's table object. Earlier code
	# de-duplicated by doctype on the assumption that the returned criterion
	# was scoped to a canonical table; that's wrong — the predicate is built
	# against the specific table object it's handed, so a self-join under two
	# aliases needs the gate applied twice (once per alias) or the second
	# alias bypasses User Permissions / DocShare entirely. The child branch is
	# resolved from the SUB-spec's own signals (``sub_spec``), correlated
	# ``$field`` markers resolving through ``sub_alias_map`` (which carries the
	# folded-in outer aliases). THIS SITE MUST match the outer weave, or an
	# EXISTS over a child table becomes the same raw-HTML / leak side-channel.
	for alias, (resolved_dt, table) in sub_local_aliases.items():
		sub_q = _weave_record_gate(sub_q, sub_engine, alias, resolved_dt, table, sub_spec, sub_alias_map)

	# The SELECT projection of an EXISTS subquery is semantically
	# irrelevant; we select the literal 1 (cheapest non-empty
	# projection). Matches the SQL convention ``EXISTS (SELECT 1
	# FROM ...)`` so resolved SQL reads naturally.
	sub_q = sub_q.select(1)

	# pypika's ``QueryBuilder`` exposes the EXISTS-ness via being
	# usable as a Criterion when wrapped. The canonical idiom across
	# pypika versions is ``ExistsCriterion(sub_q)``; some versions
	# also have ``sub_q.exists()`` as a shorthand. Use the explicit
	# wrapper for stability across versions Frappe pins.
	try:
		# Newer pypika (>=0.49) exposes ExistsCriterion via terms.
		from pypika.terms import ExistsCriterion

		crit = ExistsCriterion(sub_q)
	except ImportError:
		# Fallback: some versions expose ``.exists()`` on QueryBuilder.
		# If neither path works we raise with a clear message rather
		# than silently mis-building.
		if hasattr(sub_q, "exists"):
			crit = sub_q.exists()
		else:
			raise InvalidArgumentError(
				"This Frappe version's pypika does not expose EXISTS "
				"subquery support; restructure the spec to a LEFT JOIN "
				"+ IS NULL form."
			)

	# NOT EXISTS via pypika's ``~`` term-negation.
	if negate:
		crit = crit.negate() if hasattr(crit, "negate") else (~crit)
	return crit


def _resolve_correlated_refs(predicate: dict, alias_map: dict) -> dict:
	"""Walk a predicate dict and convert any ``{"$field": "alias.col"}``
	values into resolved pypika ``Field`` references against the
	(combined inner+outer) alias_map.

	The agent writes correlated subqueries like::

	    {"field": "t.employee", "op": "=", "value": {"$field": "e.name"}}

	without the marker, pypika would treat ``"$field": "e.name"`` as a
	literal string and the EXISTS would compare ``t.employee`` to the
	literal text ``"e.name"`` instead of the outer table's column. The
	marker disambiguates: any time the value is a dict with the single
	key ``$field``, treat as a column reference.

	Returns a shallow-copy of the predicate with the value resolved.
	Idempotent on predicates that don't carry the marker.
	"""
	value = predicate.get("value")
	if isinstance(value, dict) and "$field" in value:
		resolved = _resolve_field(value["$field"], alias_map, allow_alias=False)
		return {**predicate, "value": resolved}
	# Lists may contain $field markers too (e.g. ``in [{$field: ...}]``,
	# though uncommon). Walk and resolve element-by-element.
	if isinstance(value, list):
		new_value = []
		for v in value:
			if isinstance(v, dict) and "$field" in v:
				new_value.append(_resolve_field(v["$field"], alias_map, allow_alias=False))
			else:
				# Reject unresolved $field markers buried inside nested
				# structures - those would otherwise reach pypika as raw
				# dicts and either fail opaquely or stringify into broken
				# SQL. The supported shapes are a top-level marker or a
				# direct list element; anything deeper is malformed.
				_assert_no_unresolved_field_marker(v)
				new_value.append(v)
		return {**predicate, "value": new_value}
	# Top-level value is neither a marker dict nor a list, but may still
	# carry a buried marker (e.g. a dict literal the agent constructed
	# by accident). Reject those too.
	_assert_no_unresolved_field_marker(value)
	return predicate


def _assert_no_unresolved_field_marker(node) -> None:
	"""Walk ``node`` recursively and raise if any nested dict still
	carries the ``$field`` marker. Resolution only handles top-level
	marker dicts and direct list elements; anywhere else means the
	agent built a malformed value and pypika would receive a raw dict.
	"""
	if isinstance(node, dict):
		if "$field" in node:
			raise InvalidArgumentError(
				"{'$field': ...} markers are only supported as a "
				"predicate's top-level value or as a direct list element "
				"in an 'in'/'not in' value; nested $field markers are "
				"not resolved"
			)
		for v in node.values():
			_assert_no_unresolved_field_marker(v)
	elif isinstance(node, list):
		for v in node:
			_assert_no_unresolved_field_marker(v)
