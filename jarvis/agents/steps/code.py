"""The ``code.method`` step: one ready calculation (``jarvis.agents.calculations``, M-125).

A calculation reads and computes; it never writes. It runs as the run person (the runner opens
``impersonate``), and a lookup reads only through ``ctx.read`` (their permissions). The step
keeps the lineage of its items: a per-item calculation gives back the same items with one more
key, so a write after it still knows each item's record. A lookup (``records_of``) also notes,
per item, the records it found (``ctx.out_read``), so a write may link to them.
"""

from __future__ import annotations

from frappe import _

from jarvis.agents import calculations
from jarvis.agents.steps import StepContext, StepError, plan

LOOKUP_PAGE = 200
TOO_MANY = "There are too many {0} records with these codes. Narrow the items first."


def code_method(ctx: StepContext, params: dict):
	calc = calculations.get(params["method"])
	if calc is None:
		raise StepError("invalid_input", _("This routine uses a calculation Jarvis does not have."))
	ref = params["input_from"]
	inputs = params["inputs"]
	keep = params["keep"]
	items = ctx.items(ref)
	if not calc.per_item:
		return calculations.total_per(items, inputs["key"], inputs["value"], keep)
	if calc.name == "match_items_by_code":
		return _match_items(ctx, ref, items, inputs["code"], keep)
	settings = settings_of(calc, params)
	out, kept = [], []
	for i, item in enumerate(items):
		try:
			if not isinstance(item, dict):
				raise calculations.Unanswerable(_("The item is not a record."))
			values = {name: item.get(key) for name, key in inputs.items()}
			result = calculations.answer(calc.name, values, settings)
		except calculations.Unanswerable as e:
			ctx.exceptions.append(
				{"step_no": ctx.step_no, "item": i, "input": plan._trimmed(item), "errors": [str(e)]}
			)
			continue
		out.append({**item, keep: result})
		kept.append(i)
	_keep_lineage(ctx, ref, kept)
	return out


def settings_of(calc: calculations.Calculation, params: dict) -> dict:
	"""The step's number settings, with the calculation's defaults for the ones it leaves out."""
	given = params.get("settings") or {}
	return {
		name: given.get(name, rule.get("default"))
		for name, rule in calc.settings.items()
		if name in given or "default" in rule
	}


def _match_items(ctx: StepContext, ref: str, items: list, code_key: str, keep: str) -> list:
	"""Each item's code to the Item with that ``item_code``, as the run person. An item with
	no code, or a code no Item has, goes to the exceptions."""
	codes = sorted(
		{
			str(item[code_key])
			for item in items
			if isinstance(item, dict) and item.get(code_key) not in (None, "")
		}
	)
	found = _items_by_code(ctx, codes) if codes else {}
	out, kept, read = [], [], []
	for i, item in enumerate(items):
		code = item.get(code_key) if isinstance(item, dict) else None
		name = found.get(str(code)) if code not in (None, "") else None
		if not name:
			reason = (
				_("No Item has the code {0}.").format(code)
				if code not in (None, "")
				else _("The item has no {0}.").format(code_key)
			)
			ctx.exceptions.append(
				{"step_no": ctx.step_no, "item": i, "input": plan._trimmed(item), "errors": [reason]}
			)
			continue
		out.append({**item, keep: name})
		kept.append(i)
		read.append({"Item": [name]})
	ctx.out_sources[""] = plan.pick(plan.sources(ctx, ref), kept)
	prior = plan.pick(plan.read_names(ctx, ref), kept)
	ctx.out_read = [plan.merge_read(before, mine) for before, mine in zip(prior, read, strict=True)]
	return out


def _items_by_code(ctx: StepContext, codes: list[str]) -> dict:
	data = ctx.read(
		"get_list",
		{
			"doctype": "Item",
			"fields": ["name", "item_code"],
			"filters": [["item_code", "in", codes]],
			"limit": LOOKUP_PAGE,
			"list_mode": "list-page-v1",
		},
	)
	coverage = data.get("coverage") if isinstance(data, dict) else None
	if not isinstance(coverage, dict) or coverage.get("has_more"):
		raise StepError("too_much_data", _(TOO_MANY).format("Item"))
	by_code: dict = {}
	for row in data.get("rows") or []:
		if isinstance(row, dict) and row.get("item_code") is not None:
			by_code.setdefault(str(row["item_code"]), row.get("name"))
	return by_code


def _keep_lineage(ctx: StepContext, ref: str, kept: list[int]) -> None:
	"""The items that came back are the same records as before (one more key each)."""
	ctx.out_sources[""] = plan.pick(plan.sources(ctx, ref), kept)
	plan.keep_read(ctx, ref, kept)
