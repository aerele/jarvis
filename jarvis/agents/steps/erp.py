"""ERP steps: read with the person's permissions, write only after the gate.

Every call goes through an existing tool (``get_list``, ``get_doc``, ``create_doc``,
``update_doc``, ``send_email``), never a direct DocType write, so the tool's own
permission checks, the write-risk guard and the audit rows apply."""

from __future__ import annotations

from frappe.utils import cint

from jarvis.agents.steps import StepContext, StepError

# Fields a routine never sets on a record.
_SYSTEM_FIELDS = frozenset(
	{"name", "owner", "docstatus", "creation", "modified", "modified_by", "idx", "doctype", "parent"}
)


def erp_list(ctx: StepContext, params: dict) -> list:
	limit = min(cint(params.get("limit")) or ctx.max_items, ctx.max_items)
	args = {
		"doctype": params["doctype"],
		"fields": params.get("fields") or ["name"],
		"filters": params.get("filters"),
		"limit": limit,
	}
	if params.get("order_by"):
		args["order_by"] = params["order_by"]
	data = ctx.read("get_list", args)
	rows = data if isinstance(data, list) else (data.get("rows") if isinstance(data, dict) else None)
	return list(rows or [])[:limit]


def erp_get(ctx: StepContext, params: dict) -> dict:
	name = params.get("name") or ctx.resolve(params.get("name_from") or "")
	if not isinstance(name, str) or not name:
		raise StepError("invalid_input", "The record to open has no name.")
	args = {"doctype": params["doctype"], "name": name}
	if params.get("fields"):
		args["fields"] = params["fields"]
	return ctx.read("get_doc", args)


def create_draft(ctx: StepContext, params: dict) -> list:
	out = []
	for i, item in enumerate(ctx.items(params["values_from"])):
		values = {**(params.get("defaults") or {}), **_values(item, params.get("fields"))}
		values.pop("docstatus", None)  # a draft, never submitted here
		out.append(ctx.commit(i, "create_doc", {"doctype": params["doctype"], "values": values}))
	return out


def update(ctx: StepContext, params: dict) -> list:
	key = params["name_from"]
	out = []
	for i, item in enumerate(ctx.items(params["values_from"])):
		name = item.get(key) if isinstance(item, dict) else None
		if not isinstance(name, str) or not name:
			raise StepError("invalid_input", f"Item {i + 1} has no record name in {key}.")
		changes = {k: v for k, v in _values(item, params.get("fields")).items() if k != key}
		changes.pop("docstatus", None)
		out.append(
			ctx.commit(i, "update_doc", {"doctype": params["doctype"], "name": name, "changes": changes})
		)
	return out


def send_email(ctx: StepContext, params: dict) -> list:
	out = []
	for i, item in enumerate(ctx.items(params["input_from"])):
		item = item if isinstance(item, dict) else {}
		to, subject, body, name = (
			item.get(params[k]) for k in ("to_from", "subject_from", "body_from", "name_from")
		)
		if not to or not subject or not body or not name:
			raise StepError("invalid_input", f"Item {i + 1} has no address, subject, text or record.")
		args = {
			"recipients": to,
			"subject": subject,
			"content": body,
			"doctype": params["doctype"],
			"name": name,
		}
		out.append(ctx.commit(i, "send_email", args))
	return out


def _values(item, fields) -> dict:
	if not isinstance(item, dict):
		raise StepError("invalid_input", "An item to write is not a record.")
	keys = fields or list(item)
	return {k: item[k] for k in keys if k in item and k not in _SYSTEM_FIELDS and not k.startswith("_")}
