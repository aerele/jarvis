"""ERP steps: read with the person's permissions, write exactly what the saved step says.

Every call goes through an existing tool (``get_list``, ``get_doc``, ``create_doc``,
``update_doc``, ``send_email``), never a direct DocType write, so the tool's own
permission checks, the write-risk guard and the audit rows apply. A write step never
reads the items: it replays the calls the run prepared from its saved params
(``steps.plan.planned``), each checked against the saved step once more in ``commit``."""

from __future__ import annotations

from frappe import _
from frappe.utils import cint

from jarvis.agents.steps import CHAIN_KEY, COMMITTED_KEY, StepContext, StepError, a_type, plan


def erp_list(ctx: StepContext, params: dict) -> list:
	limit = min(cint(params.get("limit")) or ctx.max_items, ctx.max_items)
	# At the run's own cap one record more is asked for, so "exactly full" and "cut" are told apart.
	# A smaller limit is the person's own choice ("the 5 largest") and cuts nothing by surprise.
	at_cap = limit == ctx.max_items
	args = {
		"doctype": params["doctype"],
		"fields": params["fields"],
		"filters": params.get("filters"),
		"limit": limit + 1 if at_cap else limit,
	}
	if params.get("order_by"):
		args["order_by"] = params["order_by"]
	data = ctx.read("get_list", args)
	rows = data if isinstance(data, list) else (data.get("rows") if isinstance(data, dict) else None)
	rows = list(rows or [])
	ctx.out_cut = at_cap and len(rows) > limit
	return rows[:limit]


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


def upsert(ctx: StepContext, params: dict) -> list:
	"""Find by key, update, else create (1i-4). Each prepared change is checked once more just
	before it runs: the key must still find what it found when the change was prepared (none
	for a create, the same one record for a use or an update), else the item is refused and
	nothing is written for it. Returns ``{doctype, name, made}`` per item it did (``made``: new,
	found or updated)."""
	row = _row(ctx)
	out = []
	for entry in plan.planned(ctx, "erp.upsert"):
		index = entry["i"]
		if f"{ctx.step_no}:{index}" in (ctx.state.get(COMMITTED_KEY) or []):
			continue
		if problem := _found_now_differs(ctx, entry):
			ctx.refuse(index, entry, problem)
			continue
		args = entry.get("args") or {}
		if entry.get("action") == "use":
			ctx.keep_found(index, row, args.get("doctype"), args.get("name"))
			out.append({"doctype": args.get("doctype"), "name": args.get("name"), "made": "found"})
			continue
		data = ctx.commit(index, entry, row)
		made = (ctx.state.get(CHAIN_KEY) or {}).get((row.get("out") or "").strip(), {}).get(str(index))
		if data is not None:
			out.append(
				made
				or {
					"doctype": args.get("doctype"),
					"name": data.get("name") if isinstance(data, dict) else args.get("name"),
					"made": "new" if entry.get("action") == "create" else "updated",
				}
			)
	return out


def _found_now_differs(ctx: StepContext, entry: dict) -> str | None:
	"""A plain reason when the key finds something else now than when the change was prepared."""
	args = entry.get("args") or {}
	doctype, key = args.get("doctype"), entry.get("key") or {}
	data = ctx.read(
		"get_list",
		{
			"doctype": doctype,
			"fields": ["name", "docstatus"],
			"filters": key,
			"limit": 3,
			"list_mode": "list-page-v1",
		},
	)
	rows = data.get("rows") if isinstance(data, dict) else None
	if not key or not isinstance(rows, list):
		# Never guess that nothing is there: that could create the record twice.
		return _("Step {0}: the {1} records could not be looked up, so nothing was done for it.").format(
			ctx.step_no, doctype
		)
	names = sorted(r.get("name") for r in rows if isinstance(r, dict))
	if entry.get("action") == "create":
		if names:
			return _("Step {0}: {1} with these values exists now, so nothing was created.").format(
				ctx.step_no, a_type(doctype)
			)
		return None
	if names != [args.get("name")]:
		return _("Step {0}: the {1} found for this item changed, so nothing was done for it.").format(
			ctx.step_no, doctype
		)
	if entry.get("action") == "update" and any(cint(r.get("docstatus")) for r in rows):
		return _("Step {0}: {1} {2} was submitted, so it was not changed.").format(
			ctx.step_no, doctype, args.get("name")
		)
	return None


def _row(ctx: StepContext) -> dict:
	return next(
		r for r in plan.write_rows(ctx.state, ctx.step_no) if int(r.get("step_no") or 0) == ctx.step_no
	)


def _replay(ctx: StepContext, step: str) -> list:
	row = _row(ctx)
	return [ctx.commit(entry["i"], entry, row) for entry in plan.planned(ctx, step)]
