"""SPA endpoint: Behavioural Learning fills for a draft card.

The draft card asks which empty fields Behavioural Learning can fill for the
document being drafted; the logic lives in ``jarvis.learning.draft_fills``.
Gated like every chat endpoint (Jarvis access); every fill is further limited
to what this user may read and create.
"""

from __future__ import annotations

import json

import frappe

from jarvis.permissions import require_jarvis_user


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def get_draft_fills(doctype: str, values: str | dict | None = None, fields: str | list | None = None) -> dict:
	"""→ ``{"fills": [{field, label, value, mode, pattern, evidence, strong,
	can_save_default, master}, ...]}`` for the empty fields of the draft.

	``values`` is ``{fieldname: value}``; ``fields`` is the in-chat draft's
	``[{label, value, fieldname?}]`` list, mapped to fieldnames by the doctype's
	meta (fieldname first, else a case-insensitive label match)."""
	from jarvis.learning import draft_fills

	values = _parse(values, {})
	fields = _parse(fields, [])
	if not isinstance(values, dict) or not isinstance(doctype, str):
		return {"fills": []}
	if isinstance(fields, list) and fields:
		values = {**_fields_to_values(doctype, fields), **values}
	return {"fills": draft_fills.compute_fills(doctype, values, frappe.session.user)}


def _parse(raw, default):
	if isinstance(raw, str):
		try:
			return json.loads(raw or "null") or default
		except ValueError:
			return default
	return raw if raw is not None else default


def _fields_to_values(doctype: str, fields: list) -> dict:
	try:
		meta = frappe.get_meta(doctype)
	except Exception:
		return {}
	by_label = {(df.label or "").strip().casefold(): df.fieldname for df in meta.fields if df.label}
	out = {}
	for f in fields:
		if not isinstance(f, dict):
			continue
		name = f.get("fieldname")
		if not (isinstance(name, str) and meta.get_field(name)):
			name = by_label.get(str(f.get("label") or "").strip().casefold())
		if name and not isinstance(f.get("value"), (dict, list)):
			out[name] = f.get("value")
	return out


@frappe.whitelist(methods=["POST"])
@require_jarvis_user
def save_pattern_default(pattern: str) -> dict:
	"""The "Save as default" button on a "From pattern" value: write the
	finding's value into its ERP master default (e.g. Customer > Payment Terms)
	as the caller. The server re-derives the record, field and value from the
	finding and refuses if a default is already set."""
	from jarvis.learning import draft_fills

	out = draft_fills.save_default(pattern, frappe.session.user)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- user-initiated write
	return out
