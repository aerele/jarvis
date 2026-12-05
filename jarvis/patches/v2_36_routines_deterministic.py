"""Routines are deterministic and the approval step is a per-routine setting (M-102, M-104,
Amendments 35).

For every routine, whoever owns it:

1. A routine that held an approval step (``gate.approval``) loses that step and gets "Ask me
   first" (``ask_first`` = 1), so nothing starts writing unasked after the upgrade. Every other
   step is kept as saved.
2. A routine whose steps fail the new checks (a vague write step: no target, a target or an
   address from the model's text, no fields; a read after a write) is switched off and keeps a
   plain note for its owner (``needs_fix``): the routine view and the chat listing show it until
   the routine is saved again with clear steps.
3. A run that still waits at, or is queued for, an old approval step ends with nothing more
   written: its old steps can no longer run.

Idempotent: a second run finds no approval step and sets the same note again. The agent's tool
list is not checked here (a routine whose agent lost a tool is not "vague"). No commit: the
migrate commits.
"""

import frappe

ROUTINE = "Jarvis Routine"
ROUTINE_STEP = "Jarvis Routine Step"
RUN = "Jarvis Routine Run"
RUN_STEP = "Jarvis Routine Run Step"
APPROVAL = "Jarvis Approval Request"
GATE = "gate.approval"
ACTIVE = ("queued", "running", "waiting_approval")
UPDATED = "Jarvis was updated and this run's approval step no longer exists. Nothing more was written. Run the routine again."


def execute():
	frappe.reload_doc("jarvis", "doctype", "jarvis_routine")
	frappe.reload_doc("jarvis", "doctype", "jarvis_channel_card")
	_routines()
	_old_runs()
	frappe.clear_messages()


def _routines() -> None:
	# system context (patch): every person's routines and their step rows
	steps: dict[str, list] = {}
	for row in frappe.get_all(
		ROUTINE_STEP,
		filters={"parenttype": ROUTINE, "parentfield": "steps"},
		fields=["name", "parent", "step_no", "step", "params_json", "out", "label", "idx"],
		order_by="idx asc",
	):
		steps.setdefault(row.parent, []).append(row)
	for name in frappe.get_all(ROUTINE, pluck="name"):
		rows = steps.get(name, [])
		gates = [r.name for r in rows if r.step == GATE]
		if gates:
			frappe.db.delete(ROUTINE_STEP, {"name": ["in", gates]})
			frappe.db.set_value(ROUTINE, name, "ask_first", 1, update_modified=False)
		kept = [_row(r) for r in rows if r.step != GATE]
		problem = _problem(kept)
		if problem:
			frappe.db.set_value(ROUTINE, name, {"enabled": 0, "needs_fix": problem}, update_modified=False)


def _row(r) -> dict:
	return {
		"step_no": r.step_no,
		"step": r.step,
		"params_json": r.params_json,
		"out": r.out or "",
		"label": r.label or "",
		"idx": r.idx,
	}


def _problem(rows: list) -> str | None:
	"""The first plain sentence the new checks give for these steps, else None."""
	from jarvis.agents import step_registry

	try:
		step_registry.check_shape(rows)
	except step_registry.VagueSteps as e:
		return e.asks[0]["ask"][:500]
	except frappe.ValidationError as e:
		return frappe.utils.strip_html(str(e))[:500] or "A step is not clear."
	return None


def _old_runs() -> None:
	"""Runs still active whose frozen steps hold an approval step: they end, nothing written."""
	# system context (patch): every person's active runs
	for run in frappe.get_all(
		RUN,
		filters={"status": ["in", list(ACTIVE)]},
		fields=["name", "state_json", "approval_request"],
	):
		if GATE not in str(run.state_json or ""):
			continue
		if run.approval_request:
			frappe.db.set_value(
				APPROVAL,
				{"name": run.approval_request, "status": "Pending"},
				{"status": "Dismissed", "decision": UPDATED[:140], "decided_at": frappe.utils.now_datetime()},
			)
		frappe.db.set_value(RUN_STEP, {"run": run.name, "status": "waiting"}, "status", "skipped")
		frappe.db.set_value(
			RUN,
			run.name,
			{"status": "stopped", "finished_at": frappe.utils.now_datetime(), "error": UPDATED},
		)
