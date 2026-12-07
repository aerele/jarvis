"""The outcome table of a test run (SLC-RC2): one row per item the run planned or set aside.

Built from what the run already keeps: the plan (``steps.plan`` snapshot, the items a write step
would make) and the run's exceptions (the items a step set aside or refused). Nothing is read from
a record, so the table is only as private as the run itself (``api_routines`` shows a run to its
run person only). Every word is made here, the screen only draws them.
"""

from __future__ import annotations

from frappe import _

from jarvis.agents import step_registry
from jarvis.agents.steps import STEPS_KEY, plan

MAX_ROWS = 50
MAX_REASON = 300
WOULD_DO, SET_ASIDE, REFUSED = "would_do", "set_aside", "refused"
# An item the model or the owner's rights stopped is refused; every other reason (a check, a missing
# value, a record that is not there) sets the item aside.
REFUSED_CODES = frozenset({"differs", "permission_denied"})
NEW = "new"


def build(state: dict, exceptions: list) -> dict:
	"""``{rows, total}``: at most ``MAX_ROWS`` rows ``{step, item, record, name, action, outcome,
	status, reason, uses}``. ``item`` is the item's number (from 1); ``status`` is the outcome as a
	code (``would_do``, ``set_aside``, ``refused``) for the badge colour; ``uses`` is "" or a
	sentence naming the earlier change whose record this one uses."""
	state = state if isinstance(state, dict) else {}
	steps = _steps(state)
	write_steps = {no for no, r in steps.items() if r.get("step") in plan.WRITE_TOOLS}
	chains = _chain_outs(steps)
	_no, snap = plan.snapshot(state)
	rows = [_planned(e, steps, chains) for e in (snap or {}).get("items") or [] if isinstance(e, dict)]
	rows += [_set_aside(x, steps) for x in exceptions or [] if _is_item(x)]
	rows.sort(key=lambda r: (r["step"], r["item"]))
	if any(r["uses"] for r in rows):
		# An item's chain reads together. Only write rows share an item list: a check or think
		# step's item number counts in its own list, so those rows stay in step order, first.
		writes = [r for r in rows if r["step"] in write_steps]
		rows = [r for r in rows if r["step"] not in write_steps] + sorted(
			writes, key=lambda r: (r["item"], r["step"])
		)
	return {"rows": rows[:MAX_ROWS], "total": len(rows)}


def _steps(state: dict) -> dict:
	"""``{step_no: row}`` of the steps the run was started with."""
	out = {}
	for row in state.get(STEPS_KEY) or []:
		if isinstance(row, dict):
			out[_int(row.get("step_no"))] = row
	return out


def _chain_outs(steps: dict) -> dict:
	"""``{out: (step_no, doctype)}`` of the write steps a later write may use."""
	out = {}
	for no, row in steps.items():
		name = (row.get("out") or "").strip()
		if name and row.get("step") in plan.CHAIN_STEPS:
			out[name] = (no, (step_registry.params_of(row) or {}).get("doctype") or _("record"))
	return out


def _planned(entry: dict, steps: dict, chains: dict) -> dict:
	no = _int(entry.get("step"))
	args = entry.get("args") if isinstance(entry.get("args"), dict) else {}
	action = entry.get("action") or {
		"create_doc": "create",
		"update_doc": "update",
		"send_email": "send",
	}.get(entry.get("tool"), "update")
	name = NEW if action == "create" else _record_name(args.get("name"), chains)
	return {
		"step": no,
		"item": _int(entry.get("i")) + 1,
		"record": args.get("doctype") or "",
		"name": name,
		"action": _action_words(action),
		"outcome": _("Would do"),
		"status": WOULD_DO,
		"reason": "",
		"uses": _uses(steps.get(no), chains),
	}


def _set_aside(exception: dict, steps: dict) -> dict:
	no = _int(exception.get("step_no"))
	row = steps.get(no) or {}
	params = step_registry.params_of(row) or {}
	status = REFUSED if exception.get("code") in REFUSED_CODES else SET_ASIDE
	errors = [e for e in exception.get("errors") or [] if isinstance(e, str) and e.strip()]
	return {
		"step": no,
		"item": _int(exception.get("item")) + 1,
		"record": params.get("doctype") or "",
		"name": _failed_name(row, params, exception),
		"action": _action_words("skip"),
		"outcome": _("Refused") if status == REFUSED else _("Set aside"),
		"status": status,
		"reason": " ".join((errors[0] if errors else "").split())[:MAX_REASON],
		"uses": "",
	}


def _failed_name(row: dict, params: dict, exception: dict) -> str:
	"""The record an item set aside was about: "new" for a record it would have made, the fixed or
	item's own name for one it would have changed, else nothing."""
	if row.get("step") in ("erp.create_draft", "erp.upsert"):
		return NEW
	if row.get("step") in ("erp.update", "erp.send_email"):
		name = params.get("name")
		if not name and isinstance(exception.get("input"), dict):
			name = exception["input"].get(params.get("name_from"))
		return name if isinstance(name, str) else ""
	return ""


def _uses(row: dict | None, chains: dict) -> str:
	""" "Uses the Customer made in step 1." for a write that follows an earlier write's record."""
	params = step_registry.params_of(row or {}) or {}
	refs = [*(params.get("from_write") or {}).values()]
	if isinstance(params.get("name_from"), str) and "." in params["name_from"]:
		refs.append(params["name_from"])
	found = []
	for ref in refs:
		made = chains.get(str(ref).partition(".")[0])
		if made:
			found.append(_("the {0} made in step {1}").format(made[1], made[0]))
	return _("Uses {0}.").format(", ".join(dict.fromkeys(found))) if found else ""


def _record_name(value, chains: dict) -> str:
	if isinstance(value, str):
		return value
	if isinstance(value, dict):
		out = str(value.get(plan.SLOT) or "").partition(".")[0]
		return _("the new {0}").format((chains.get(out) or (0, _("record")))[1])
	return ""


def _action_words(action: str) -> str:
	return {
		"create": _("Create"),
		"update": _("Update"),
		"send": _("Send email"),
		"use": _("Skip, use as it is"),
		"skip": _("Skip"),
	}.get(action, _("Update"))


def _is_item(exception) -> bool:
	return isinstance(exception, dict) and isinstance(exception.get("item"), int)


def _int(value) -> int:
	try:
		return int(value)
	except (TypeError, ValueError):
		return 0
