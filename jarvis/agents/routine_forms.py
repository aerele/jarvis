"""What the routine page's step forms may offer (routine builder UI, 2026-12-23): the fields of a
record type, the calculations, the other agents and the app actions, each with a plain name.

Only shapes and names, never a value of any record. These lists help the person pick; they are no
gate. ``step_registry.check_steps`` still decides at every save."""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import cint

from jarvis.agents import calculations, start_controls, step_registry
from jarvis.agents.steps import agent_ask, agent_task, app_act, plan

NO_TYPE = "You cannot use that kind of record in a routine."
MAX_FIELDS = 300
# Field types whose value a step can read. Tables, passwords, files and layout are left out.
_TEXT_TYPES = ("Small Text", "Long Text", "Text", "Text Editor", "Phone", "Time", "Dynamic Link", "Read Only")
# Short names for the screen. The words a calculation explains itself with stay in ``calculations``.
CALCULATION_LABELS = {
	"group_sum": "Total for each group",
	"total_per": "Total for each group, no count",
	"ageing_buckets": "Amounts by age",
	"days_overdue": "Days overdue",
	"percent_change": "Change in percent",
	"credit_check": "Credit limit check",
	"join_rows": "Compare two lists",
	"reorder_qty": "How much to order",
	"round_up_to_pack": "Round up to full packs",
	"match_customer": "Find the Customer in a text",
	"match_supplier": "Find the Supplier in a text",
	"match_rows_to_items": "Find the Item of each line",
	"match_items_by_code": "Find the Item by its code",
	"match_purchase_order": "Find the Purchase Order in a text",
	"match_sales_invoice": "Find the Sales Invoice in a text",
	"match_purchase_invoice": "Find the Purchase Invoice in a text",
	"match_project": "Find the Project in a text",
	"match_user": "Find the User in a text",
}


def lists_for(agent: str, user: str) -> dict:
	"""The lists that do not depend on a record type. Runs as the session user, who must be ``user``."""
	return {
		"steps": step_registry.describe(),
		"calculations": [
			{**c, "label": _(CALCULATION_LABELS.get(c["name"]) or c["name"].replace("_", " ").capitalize())}
			for c in calculations.describe()
		],
		"agents": _agents(agent, user),
		"apps": _apps(agent, user),
		"operators": start_controls.operators(),
		"max_steps": step_registry.MAX_STEPS,
	}


def record_fields(doctype, user: str) -> dict:
	"""``{doctype, label, submittable, read, write, conditions}``. ``read`` and ``write``:
	``[{fieldname, label, kind, options?, link_doctype?, reqd?}]`` the person may read or change;
	``conditions``: what a condition row may test, as the start screen shows it."""
	try:
		meta = start_controls.readable_meta(doctype, user)
	except frappe.PermissionError:
		frappe.clear_last_message()
		frappe.throw(_(NO_TYPE), frappe.PermissionError)
	may_read = set(meta.get_permitted_fieldnames(user=user))
	may_write = set(meta.get_permitted_fieldnames(user=user, permission_type="write"))
	read, write = [{"fieldname": "name", "label": _("ID"), "kind": "text"}], []
	for df in meta.fields:
		item = _field(df)
		if item is None:
			continue
		if df.fieldname in may_read:
			read.append(item)
		if df.fieldname in may_write and not _is_fixed(df):
			# a series, or a field with a default of its own, fills itself
			own = df.default or df.fieldname == "naming_series"
			write.append({**item, "reqd": int(bool(df.reqd and not own))})
	return {
		"doctype": meta.name,
		"label": _(meta.name),
		"submittable": cint(meta.is_submittable),
		"read": read[:MAX_FIELDS],
		"write": sorted(write, key=lambda f: not f["reqd"])[:MAX_FIELDS],
		"conditions": start_controls.fields_view(meta.name, user),
	}


def _field(df) -> dict | None:
	kind = start_controls._TYPE_KINDS.get(df.fieldtype) or ("text" if df.fieldtype in _TEXT_TYPES else None)
	if not kind or not df.fieldname:
		return None
	item = {"fieldname": df.fieldname, "label": _(df.label or df.fieldname), "kind": kind}
	if kind == "choice":
		item["options"] = start_controls._select_options(df.options)
	if kind == "link":
		item["link_doctype"] = df.options
	return item


def _is_fixed(df) -> bool:
	return bool(cint(df.read_only) or cint(df.hidden) or plan.is_system_field(df.fieldname))


def _agents(agent: str, user: str) -> list[dict]:
	"""The person's agents, this one too: a routine may give its own agent a task. ``ask`` and
	``task`` hold the plain reason one cannot be used in that step, else None, so the form can show it
	switched off instead of leaving it out."""
	rows = frappe.get_list(
		"Jarvis User Agent",
		filters={"owner": user},
		fields=["name", "agent_name"],
		order_by="agent_name asc",
		limit=100,
	)
	return [
		{
			"name": r.name,
			"label": r.agent_name,
			"ask": _("An agent cannot ask itself. Give it a task instead.")
			if r.name == agent
			else agent_ask.refusal({"agent": r.name}, user, asker=agent),
			"task": agent_task.refusal({"agent": r.name}, user, asker=agent),
		}
		for r in rows
	]


def _apps(agent: str, user: str) -> list[dict]:
	"""The agent's apps the person has connected: ``{key, label, reads, changes}``."""
	from jarvis.agents import agent_apps

	reads = {a["key"]: a["actions"] for a in start_controls.apps_view(agent, user)["apps"]}
	ready = {a["key"]: a for a in agent_apps.connected_apps()} if frappe.session.user == user else {}
	listed = [ready[key] for key in agent_apps.keys(agent) if key in ready]
	rows = start_controls._connector_rows([a["connector"] for a in listed])
	return [
		{
			"key": a["key"],
			"label": a["label"],
			"reads": reads.get(a["key"], []),
			"changes": _change_actions(rows.get(a["connector"]) or {}),
		}
		for a in listed
	]


def _change_actions(row: dict) -> list[dict]:
	"""The allowed actions that change the app and delete nothing (the rule of
	``app_act._check_connection``), each argument marked when it holds an address or a target
	(``target``: never written by the model)."""
	schemas = start_controls._schemas_of(row.get("tools_cache"))
	out = []
	for child in row.get("allowed_actions") or []:
		action = child.get("action")
		if not action or not child.get("allowed") or child.get("read_only") or child.get("destructive"):
			continue
		schema = schemas.get(action)
		args = start_controls.args_of(schema) if isinstance(schema, dict) else None
		if not args:
			continue
		out.append(
			{
				"id": action,
				"label": action.replace("_", " ").replace("-", " ").strip().capitalize(),
				"description": child.get("description") or "",
				"args": [{**a, "target": app_act.is_target(a["name"])} for a in args],
			}
		)
	return out[: start_controls.MAX_ACTIONS]
