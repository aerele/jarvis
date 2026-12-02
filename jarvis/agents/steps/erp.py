"""ERP steps: read with the person's permissions, write exactly what the saved step says.

Every call goes through an existing tool (``get_list``, ``get_doc``, ``create_doc``,
``update_doc``, ``send_email``), never a direct DocType write, so the tool's own
permission checks, the write-risk guard and the audit rows apply. A write step never
reads the items: it replays the calls the run prepared from its saved params
(``steps.plan.planned``), each checked against the saved step once more in ``commit``."""

from __future__ import annotations

from frappe.utils import cint

from jarvis.agents.steps import StepContext, StepError, plan


def erp_list(ctx: StepContext, params: dict) -> list:
	limit = min(cint(params.get("limit")) or ctx.max_items, ctx.max_items)
	args = {
		"doctype": params["doctype"],
		"fields": params["fields"],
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
	return ctx.read("get_doc", {"doctype": params["doctype"], "name": name, "fields": params["fields"]})


def create_draft(ctx: StepContext, params: dict) -> list:
	return _replay(ctx, "erp.create_draft")


def update(ctx: StepContext, params: dict) -> list:
	return _replay(ctx, "erp.update")


def send_email(ctx: StepContext, params: dict) -> list:
	return _replay(ctx, "erp.send_email")


def _replay(ctx: StepContext, step: str) -> list:
	row = next(
		r for r in plan.write_rows(ctx.state, ctx.step_no) if int(r.get("step_no") or 0) == ctx.step_no
	)
	return [ctx.commit(entry["i"], entry, row) for entry in plan.planned(ctx, step)]
