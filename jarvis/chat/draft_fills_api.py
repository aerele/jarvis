"""SPA endpoint: Behavioural Learning fills for a draft card.

The draft card asks which empty fields Behavioural Learning can fill for the
document being drafted; the logic lives in ``jarvis.learning.draft_fills``.
Gated like every chat endpoint (Jarvis access); every fill is further limited
to what this user may read and create.
"""

from __future__ import annotations

import json
import re

import frappe

from jarvis.chat.collaboration import is_collaborative
from jarvis.permissions import require_jarvis_user


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def get_draft_fills(
	doctype: str,
	values: str | dict | None = None,
	fields: str | list | None = None,
	tables: str | list | None = None,
	conversation: str | None = None,
) -> dict:
	"""→ ``{"fills": [{field, label, value, mode, pattern, evidence, strong,
	can_save_default, master, replaces?}, ...]}`` for the draft.

	``values`` is ``{fieldname: value}``; ``fields`` is the in-chat draft's
	``[{label, value, fieldname?}]`` list, mapped to fieldnames by the doctype's
	meta (fieldname first, else a case-insensitive label match); ``tables`` is its
	``[{fieldname, rows}]`` list (item rows). ``conversation`` is the chat the
	draft is in: a value the user named there is kept (used only when the user
	owns the chat)."""
	from jarvis.learning import draft_fills

	values = _parse(values, {})
	fields = _parse(fields, [])
	tables = _parse(tables, [])
	if not isinstance(values, dict) or not isinstance(doctype, str):
		return {"fills": []}
	if isinstance(fields, list) and fields:
		values = {**_fields_to_values(doctype, fields), **values}
	if isinstance(tables, list):
		for t in tables:
			if (
				isinstance(t, dict)
				and isinstance(t.get("fieldname"), str)
				and isinstance(t.get("rows"), list)
			):
				values.setdefault(t["fieldname"], [r for r in t["rows"] if isinstance(r, dict)])
	if not isinstance(conversation, str) or not conversation:
		conversation = None
	if conversation and is_collaborative(conversation):
		return {"fills": []}  # a shared chat: the drafter and the confirmer can differ
	user = frappe.session.user
	fills = draft_fills.compute_fills(doctype, values, user, conversation)
	copied = draft_fills.copied_note(doctype, values, conversation, user, fills)
	return {"fills": fills, "copied": copied} if copied else {"fills": fills}


def _parse(raw, default):
	if isinstance(raw, str):
		try:
			parsed = json.loads(raw or "null")
		except ValueError:
			return default
		return parsed if parsed is not None else default
	return raw if raw is not None else default


def _fields_to_values(doctype: str, fields: list) -> dict:
	try:
		candidates = _panel_fields(doctype)
	except frappe.DoesNotExistError:
		return {}  # no such doctype: nothing to map labels against
	by_name = {df.fieldname: df for df in candidates}
	by_fill_label = _fill_labels(doctype, by_name)
	out = {}
	for f in fields:
		if not isinstance(f, dict) or isinstance(f.get("value"), (dict, list)):
			continue
		df = (
			by_name.get(f.get("fieldname"))
			or _resolve_label(candidates, f.get("label"))
			or by_fill_label.get(_norm(f.get("label")))
		)
		if df and df.fieldtype != "Table":
			out[df.fieldname] = f.get("value")
	return out


def _panel_fields(doctype: str) -> list:
	"""The fields the draft panel matches labels against: the same list
	``actions_api.get_doctype_form_meta`` sends it (readable fields that hold a
	value, plus the Table fields)."""
	from jarvis.chat.actions_api import _NON_EDIT_FIELDTYPES, _can_read_field, _readable_permlevels

	levels = _readable_permlevels(doctype)
	return [
		df
		for df in frappe.get_meta(doctype).fields
		if df.fieldname
		and _can_read_field(df, levels)
		and ((df.fieldtype == "Table" and df.options) or df.fieldtype not in _NON_EDIT_FIELDTYPES)
	]


def _fill_labels(doctype: str, by_name: dict) -> dict:
	"""``{normalized fill label: field}``, for a label the doctype's own labels
	miss ("Payment Terms" -> payment_terms_template). Readable fields only."""
	from jarvis.learning import draft_fills

	try:
		labels = draft_fills.header_labels(doctype)
	except frappe.DoesNotExistError:
		return {}  # no such doctype
	return {_norm(label): by_name[field] for label, field in labels.items() if field in by_name}


def _norm(text) -> str:
	return re.sub(r"[^a-z0-9]", "", str(text or "").lower())


def _resolve_label(candidates: list, label):
	"""The same match the draft panel uses (frontend lib/draftModel ``actField``),
	so a value the panel sends on Create is also seen here. First an exact
	normalized match, where a label beats a fieldname ("Due Date" -> due_date,
	whose label is "Payment Due Date"). Else the only field that contains it, or
	the only required one among several."""
	key = _norm(label)
	if not key:
		return None
	exact = {}
	for df in candidates:
		exact.setdefault(_norm(df.fieldname), df)
		exact[_norm(df.label or df.fieldname)] = df
	if key in exact:
		return exact[key]
	hits = [df for df in candidates if key in _norm(df.label or df.fieldname) or key in _norm(df.fieldname)]
	if len(hits) == 1:
		return hits[0]
	required = [df for df in hits if df.reqd]
	return required[0] if len(required) == 1 else None


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def save_pattern_default(pattern: str) -> dict:
	"""The "Save as default" button on a value filled from a pattern: write the
	finding's value into its ERP master default (e.g. Customer > Payment Terms)
	as the caller. The server re-derives the record, field and value from the
	finding and refuses if a default is already set."""
	from jarvis.learning import draft_fills

	return draft_fills.save_default(pattern, frappe.session.user)
