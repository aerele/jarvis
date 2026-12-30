"""Assemble creation context for the agent to DECIDE field values from.

When about to create a record, the agent calls this with the target doctype and
whatever it already knows (the party, a category, a type - a ``context`` dict of
field hints). It returns the doctype's writable field map (what's mandatory,
what Frappe auto-fills, what's read-only) plus the existing records MOST SIMILAR
to the one being created, so the agent reads real examples and decides the
values itself. It retrieves and structures context; it never picks a value.

Similarity is context-driven, not party-only: the party (customer/supplier/
employee) is simply the strongest hint when present. Semantic kinship (a *table*
resembles a *desk*, not a *chicken*) is bridged by the model - it supplies the
category hint (``item_group=Furniture``); this tool retrieves structurally on
it. See jarvis-persona AGENTS.md for the create flow.
"""

import frappe

from jarvis import _failure_kind
from jarvis.exceptions import InvalidArgumentError, PermissionDeniedError
from jarvis.tools._secret_guard import refuse_secret_doctype, secret_fields, strip_secret_fields

# Layout / no-value fieldtypes - never in the field map or record values.
_LAYOUT_FIELDTYPES = {
	"Section Break",
	"Column Break",
	"Tab Break",
	"HTML",
	"Heading",
	"Button",
	"Fold",
	"Image",
}
# Scalar header fieldtypes worth echoing as a similar record's values. Long
# text / code / attachments / child tables are excluded as noise (the full
# ``example`` still carries child rows).
_VALUE_FIELDTYPES = {
	"Data",
	"Link",
	"Dynamic Link",
	"Select",
	"Autocomplete",
	"Check",
	"Int",
	"Float",
	"Currency",
	"Percent",
	"Date",
	"Datetime",
	"Time",
	"Small Text",
	"Rating",
	"Duration",
}
# Fieldtypes we can filter on to locate "similar" records.
_FILTERABLE_FIELDTYPES = {"Link", "Dynamic Link", "Select", "Data", "Check"}
# Fieldname hints that mark a "classifier" field, for facet suggestions.
_CLASSIFIER_HINTS = ("group", "category", "type", "class", "status", "nature")
# Link targets treated as the strongest similarity anchor (kept longest during
# relaxation). Not exhaustive - any Link still ranks above Select/Data hints.
_PARTY_DOCTYPES = {
	"Customer",
	"Supplier",
	"Employee",
	"Lead",
	"Contact",
	"Student",
	"Member",
}

_MAX_LIMIT = 20
_DEFAULT_LIMIT = 5
_MAX_VALUE_FIELDS = 40  # cap header fields echoed per similar record


def get_creation_context(
	doctype: str,
	context: dict | str | None = None,
	limit: int | None = None,
) -> dict:
	"""Field map + the most similar existing records, to decide a create from.

	``limit`` (similar records) defaults to 5. While Behavioural Learning auto-fill
	is on for a doctype it fills (``jarvis.learning.draft_fills``), it defaults to
	1: the newest similar record, in full, is enough to learn the shape, auto-fill
	fills the values it has learned, and replaces a value the agent only copied
	from that record when a live finding differs. The result's ``note`` then says
	so, and that ``limit`` asks for more.

	``context`` is what the agent already knows about the record - keyed by
	fieldname where possible (``{"customer": "Acme"}``, ``{"item_group":
	"Furniture"}``); a loose ``{"party": "Acme"}`` is resolved to the matching
	Link field. Similar records are found by filtering on those hints
	(progressively relaxed, strongest hint kept longest), else recent records of
	the type. Returns ``{doctype, fields, mandatory, similar, example,
	match_note, facets, note}``. Decides no values - the agent reads and decides.
	"""
	if not doctype:
		raise InvalidArgumentError("doctype is required")
	if not frappe.db.exists("DocType", doctype):
		raise InvalidArgumentError(f"unknown doctype: {doctype}")
	meta = frappe.get_meta(doctype)
	if meta.istable:
		raise InvalidArgumentError(f"{doctype} is a child table; create its parent instead")
	if meta.issingle:
		raise InvalidArgumentError(f"{doctype} is a Single (settings) doctype; not created via this flow")
	if not frappe.has_permission(doctype, ptype="create"):
		raise PermissionDeniedError(f"no create permission on {doctype}")
	# The records below are read like any other: what get_doc hides is hidden here too.
	refuse_secret_doctype(doctype)
	secret = secret_fields(doctype)
	narrowed = False
	if limit is None:
		narrowed = _autofill_narrows(doctype)
		limit = 1 if narrowed else _DEFAULT_LIMIT
	limit = frappe.utils.cint(limit)
	if limit <= 0 or limit > _MAX_LIMIT:
		raise InvalidArgumentError(f"limit must be between 1 and {_MAX_LIMIT}")

	if isinstance(context, str):
		try:
			context = frappe.parse_json(context)
		except Exception:
			raise InvalidArgumentError('context must be a dict / JSON object, e.g. {"customer": "Acme"}')
	if not isinstance(context, dict):
		context = {}

	full_fields = _field_map(meta)
	mandatory = [f["fieldname"] for f in full_fields if f["mandatory"]]
	fields, auto_fields, readonly_fields = _split_fields(full_fields)
	field_lists = {"auto_fields": auto_fields, "readonly_fields": readonly_fields}
	child_fields = _child_fields(meta)
	if child_fields:
		field_lists["child_fields"] = child_fields
		field_lists["child_doctypes"] = {name: meta.get_field(name).options for name in child_fields}

	# Derived record? The agent already tells us the source - it passes
	# {"sales_order": "SAL-ORD-2026-00002"} as a hint - so if the ERP has a
	# mapper from that doc to this doctype, hand back ITS answer instead of
	# lookalikes to infer from. Authoritative beats similar, so this REPLACES
	# the similar/example blocks rather than adding to them (a mapped invoice
	# and five lookalike invoices in one payload is the worst of both).
	mapped, mapped_from, mapped_note = _mapped_from_context(doctype, context)
	if isinstance(mapped, dict):
		mapped = strip_secret_fields(doctype, mapped)

	similar: list = []
	example = None
	facets: dict = {}
	if mapped is not None:
		match_note = (
			f"Mapped by the ERP from {mapped_from['source_doctype']} "
			f"{mapped_from['source_name']}. These values are authoritative - "
			"similar records are omitted because you do not need to infer."
		)
		return _result(
			doctype,
			fields,
			mandatory,
			similar,
			example,
			match_note,
			facets,
			mapped=mapped,
			mapped_from=mapped_from,
			mapped_note=mapped_note,
			field_lists=field_lists,
		)

	# A filter on a hidden field would say whether a guessed value is right.
	filters, matched = _resolve_context_filters(meta, {k: v for k, v in context.items() if k not in secret})
	value_fields = [
		f["fieldname"]
		for f in full_fields
		if f["fieldtype"] in _VALUE_FIELDTYPES and f["fieldname"] not in secret
	][:_MAX_VALUE_FIELDS]
	similar, match_note = _similar_records(doctype, filters, value_fields, limit)

	if similar:
		# One FULL example (incl. child rows) so the agent can learn the row
		# shape when mapping a document. get_list already proved row-level
		# read; strip fields above the user's permlevel and drop framework
		# bookkeeping so no hidden field leaks and the payload stays lean.
		name = similar[0]["name"]
		if frappe.has_permission(doctype, ptype="read", doc=name):
			doc = frappe.get_doc(doctype, name)
			doc.apply_fieldlevel_read_permissions()
			example = _prune_empty(strip_secret_fields(doctype, doc.as_dict(no_default_fields=True)))

	if not matched and frappe.has_permission(doctype, ptype="read"):
		facets = _facets(doctype, meta)

	out = _result(
		doctype,
		fields,
		mandatory,
		similar,
		example,
		match_note,
		facets,
		mapped_note=mapped_note,
		field_lists=field_lists,
	)
	if narrowed:
		out["note"] += (
			" Only the newest similar record is shown: Jarvis auto-fills the values it has"
			" learned for this document type. If you need more examples (e.g. to infer"
			f" taxes or UOM), call again with `limit` (up to {_MAX_LIMIT})."
		)
	return out


def _autofill_narrows(doctype: str) -> bool:
	"""Does Behavioural Learning auto-fill (on for this site) fill ``doctype``?
	Then one similar record is the default. Never raises: False on a fault."""
	try:
		from jarvis.learning import draft_fills

		return draft_fills.enabled() and draft_fills.supports(doctype)
	except Exception:
		return False


def _result(
	doctype,
	fields,
	mandatory,
	similar,
	example,
	match_note,
	facets,
	*,
	mapped=None,
	mapped_from=None,
	mapped_note=None,
	field_lists=None,
) -> dict:
	"""Assemble the response. ``mapped`` (when present) is the ERP's own mapper
	output and carries a different instruction from the similar-records case:
	copy it, don't re-derive it."""
	out = {
		"doctype": doctype,
		"fields": fields,
		"mandatory": mandatory,
		"similar": similar,
		"example": example,
		"match_note": match_note,
		"facets": facets,
		"note": (
			"Reference only - decide each field yourself from these examples "
			"and the user's input; never copy blindly. `auto_fields` and "
			"`readonly_fields` are names only: Frappe fills them, skip them. "
			"`child_fields` lists the settable columns of each mandatory child "
			"table (e.g. `items`), so no get_schema call is needed. A field with a `default` is NOT "
			"auto - Frappe applies the default silently, so decide it "
			"yourself: leave it out to accept the default, set it when the "
			"default is wrong for this record; a symbolic default (`Today`, "
			"`:Company`) is resolved by Frappe - never copy the token as a "
			"value. Set every remaining `mandatory` field before create_doc. "
			"Ask the user only about mandatory fields you cannot determine. "
			"For a missing header or child-row field, use a jarvis-ask field question with "
			'"doctype" and "fieldname" (for a child-row field, use "doctype" from '
			'child_doctypes, "parent" set to this document type and "parentfield" set '
			"to the table field). For example: "
			'{"q":"Customer","type":"field","doctype":"Sales Order","fieldname":"customer"} or '
			'{"q":"Item","type":"field","doctype":"Sales Invoice Item",'
			'"fieldname":"item_code","parent":"Sales Invoice","parentfield":"items"}. '
			"This keeps the field's record eligibility filters; a bare link picker is a generic lookup."
		),
	}
	out.update(field_lists or {})
	if mapped is not None:
		out["mapped"] = mapped
		out["mapped_from"] = mapped_from
		out["note"] = (
			"`mapped` is this document built by the ERP's OWN mapper from "
			f"{mapped_from['source_doctype']} {mapped_from['source_name']} - not "
			"a guess, and not persisted. Draft from these values: they carry the "
			"source row links (e.g. `so_detail`) that keep the source's billed / "
			"delivered status correct, and taxes and rates as the ERP computes "
			"them. Change only what the user asked to change; do not re-derive "
			"the rest. Still set any `mandatory` field it left empty."
		)
	if mapped_note:
		# The ERP declined to map (draft source, nothing left to bill, ...).
		# Surfaced, not swallowed: it usually says exactly what to fix.
		out["mapped_note"] = mapped_note
	return out


def _doctype_for_key(key: str) -> str | None:
	"""``"sales_order"`` -> ``"Sales Order"`` when that DocType exists, else None.

	Deliberately keyed off the CONTEXT KEY, not the target's meta: the link that
	matters usually is not a header field on the target at all (a Sales Invoice
	carries `sales_order` per ITEM row, not on the header), so resolving through
	``_resolve_context_filters`` would never find it."""
	if not key or not isinstance(key, str):
		return None
	guess = key.replace("_", " ").title()
	# On MariaDB DocType lookup is case-insensitive; use the stored spelling for its table
	# and mapper ("Bill of Entry", "BOM"), not the title-cased context key.
	return frappe.db.exists("DocType", guess) or None


def _mapped_from_context(target_doctype: str, context: dict) -> tuple:
	"""``(mapped_values, mapped_from, note)`` when a context hint names a source
	document the ERP can map into ``target_doctype``.

	The agent already passes the source - the production transcript shows
	``{"customer": ..., "sales_order": "SAL-ORD-2026-00002", "company": ...}`` -
	it just was not being read as one. Non-source hints cost nothing: "Customer"
	and "Company" are real DocTypes but have no mapper to a Sales Invoice, so
	they resolve to None (cached) and fall through.
	"""
	from jarvis.tools._source_mapper import mapped_values, resolve_mapper

	first_note = None
	for key, value in (context or {}).items():
		if not value or not isinstance(value, str):
			continue
		source_doctype = _doctype_for_key(key)
		if not source_doctype or source_doctype == target_doctype:
			continue
		if not resolve_mapper(source_doctype, target_doctype):
			continue
		if not frappe.db.exists(source_doctype, value):
			continue
		values, note = mapped_values(source_doctype, value, target_doctype)
		if values:
			return (
				values,
				{
					"source_doctype": source_doctype,
					"source_name": value,
				},
				None,
			)
		# Keep the first refusal ("Sales Order is not submitted") but keep
		# looking: another hint may still map.
		first_note = first_note or note
	return None, None, first_note


def _field_map(meta) -> list[dict]:
	out = []
	for df in meta.fields:
		if df.fieldtype in _LAYOUT_FIELDTYPES or not df.fieldname:
			continue
		rec = {
			"fieldname": df.fieldname,
			"label": df.label,
			"fieldtype": df.fieldtype,
			"options": df.options,
			"mandatory": bool(df.reqd),
			# `auto` means Frappe COMPUTES this (fetch_from) - skipping it is safe.
			# A field with a DEFAULT is different: Frappe GUESSES it, and the guess is
			# a decision the human never sees unless it reaches the draft. Surface the
			# default value and let the model decide, rather than hiding both. A
			# fetch_if_empty field only fills a blank, so a value the user gives wins:
			# it is settable, not auto.
			"auto": bool(df.fetch_from) and not df.fetch_if_empty,
			"readonly": bool(df.read_only),
		}
		if df.default not in (None, ""):
			rec["default"] = df.default
		cond = getattr(df, "mandatory_depends_on", None)
		if cond:
			rec["mandatory_if"] = cond
		if df.fetch_from:
			rec["fetch_from"] = df.fetch_from
		out.append(rec)
	return out


def _compact(rec: dict) -> dict:
	"""Drop keys whose value is False, None or empty: absent means off. A zero
	stays (``0 == False`` would drop it under an ``in`` test)."""
	return {k: v for k, v in rec.items() if v is not None and v is not False and v != ""}


def _split_fields(full_fields: list[dict]) -> tuple[list[dict], list[str], list[str]]:
	"""``(fields, auto_fields, readonly_fields)``.

	A field stays in full only when the model can set it (neither fetch_from nor
	read-only) or must (mandatory). The rest are listed by name, so the model
	still knows they exist and get filled, without paying for their metadata."""
	fields, auto_fields, readonly_fields = [], [], []
	for rec in full_fields:
		if rec["mandatory"] or not (rec["auto"] or rec["readonly"]):
			fields.append(_compact(rec))
		elif rec["auto"]:
			auto_fields.append(rec["fieldname"])
		else:
			readonly_fields.append(rec["fieldname"])
	return fields, auto_fields, readonly_fields


def _child_fields(meta) -> dict[str, list[dict]]:
	"""``{table_fieldname: [settable or mandatory child fields]}`` for each
	MANDATORY Table field, so the model need not fetch the child schema separately."""
	out = {}
	for df in meta.get_table_fields():
		if not df.reqd or not df.options:
			continue
		child_meta = frappe.get_meta(df.options)
		# Layout fields are already skipped by _field_map; a hidden field is
		# kept only when mandatory.
		hidden = {c.fieldname for c in child_meta.fields if c.hidden and not c.reqd}
		out[df.fieldname] = [
			_compact(rec)
			for rec in _field_map(child_meta)
			if rec["mandatory"] or not (rec["auto"] or rec["readonly"] or rec["fieldname"] in hidden)
		]
	return out


def _prune_empty(value):
	"""Recursively drop dict keys holding None, "", [] or {} (zeros and False
	stay: they are values). Child rows are pruned too."""
	if isinstance(value, dict):
		pruned = {k: _prune_empty(v) for k, v in value.items()}
		return {k: v for k, v in pruned.items() if v is not None and v not in ("", [], {})}
	if isinstance(value, list):
		return [_prune_empty(v) for v in value]
	return value


def _resolve_context_filters(meta, context: dict) -> tuple[list, list]:
	"""Turn context hints into ``[(field, value)]`` filters + matched fieldnames.

	A hint keyed by a real filterable fieldname is used directly. A loose hint
	(key not a field) is resolved to the Link field whose target holds a record
	named ``value`` - so ``{"party": "Acme"}`` finds ``customer``/``supplier``
	generically. Filters are sorted strongest-first (party Link > other Link >
	Select/Data) so relaxation keeps the anchor longest regardless of key order.
	"""
	field_by_name = {df.fieldname: df for df in meta.fields}
	filters: list = []
	matched: list = []
	for key, value in context.items():
		if value in (None, ""):
			continue
		df = field_by_name.get(key)
		if df and df.fieldtype in _FILTERABLE_FIELDTYPES:
			filters.append((key, value))
			matched.append(key)
			continue
		resolved = _resolve_link_field(meta, value)
		if resolved and resolved not in matched:
			filters.append((resolved, value))
			matched.append(resolved)

	def _strength(field: str) -> int:
		df = field_by_name.get(field)
		if not df:
			return 0
		if df.fieldtype in ("Link", "Dynamic Link"):
			return 3 if df.options in _PARTY_DOCTYPES else 2
		return 1

	filters.sort(key=lambda fv: _strength(fv[0]), reverse=True)  # stable: ties keep order
	return filters, matched


def _resolve_link_field(meta, value):
	if not isinstance(value, str):
		return None
	for df in meta.fields:
		if df.fieldtype == "Link" and df.options:
			# Only probe link targets the user may read - don't turn this into
			# an existence oracle over doctypes they have no access to.
			if not frappe.has_permission(df.options, ptype="read"):
				continue
			try:
				if frappe.db.exists(df.options, value):
					return df.fieldname
			except Exception as e:
				if _failure_kind.too_slow(e):
					raise  # cut at the time limit: not "no such record" (#707 B3)
				continue
	return None


def _similar_records(doctype, filters, fields, limit) -> tuple[list, str]:
	"""Fetch the most-similar records via progressive relaxation.

	Try all filters; if none match, drop the last (weakest, filters are sorted
	strongest-first) and retry; if nothing matches, return the most recent
	records of the type. Permission-safe - ``frappe.get_list`` only returns rows
	the acting user may read.
	"""
	read_fields = list(dict.fromkeys(["name", *fields]))
	active = list(filters)
	while active:
		rows = frappe.get_list(
			doctype,
			filters={f: v for f, v in active},
			fields=read_fields,
			order_by="creation desc",
			limit=limit,
		)
		if rows:
			note = "matched on " + ", ".join(f"{f}={v}" for f, v in active)
			if len(active) < len(filters):
				note += " (relaxed)"
			return rows, note
		active = active[:-1]
	rows = frappe.get_list(doctype, fields=read_fields, order_by="creation desc", limit=limit)
	if not rows:
		return [], "no existing records"
	return rows, "recent - no context matched"


def _facets(doctype, meta) -> dict:
	"""Distinct values of up to 2 classifier fields, so the agent can pick a
	hint (e.g. see that ``Furniture`` exists) and re-call with context."""
	picks = []
	for df in meta.fields:
		if len(picks) >= 2:
			break
		if df.fieldname == "naming_series":
			continue  # a naming series is noise, not a classifier
		if df.fieldtype == "Select" or (
			df.fieldtype == "Link" and any(h in (df.fieldname or "").lower() for h in _CLASSIFIER_HINTS)
		):
			picks.append(df.fieldname)
	out = {}
	for f in picks:
		try:
			# get_list (not get_all) so distinct values respect row-level perms.
			rows = frappe.get_list(doctype, fields=[f], group_by=f, order_by=f, limit=15)
			vals = [r.get(f) for r in rows if r.get(f) not in (None, "")]
			if vals:
				out[f] = vals
		except Exception as e:
			if _failure_kind.too_slow(e):
				raise  # cut at the time limit: not "no values" (#707 B3)
			continue
	return out
