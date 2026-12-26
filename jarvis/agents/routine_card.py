"""What the one approval card of a routine run shows (the Approval Board, the agent's chat, the run
view): every change in full with why, what is ticked or done, where it was sent, when it ends.

Built from the stored question (``routine_ask``): the run's own plan, or the changes an agent left in
its step (``task_changes``). Read only, and only for the run person, who is the one that may answer.
"""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import cint

from jarvis.agents import routine_ask, runner, task_changes
from jarvis.agents import steps as S
from jarvis.agents.steps import plan

RUN = "Jarvis Routine Run"
RUN_FIELDS = [
	"name",
	"routine",
	"run_user",
	"status",
	"state_json",
	"exceptions_json",
	"started_at",
	"error",
	"trigger",
]
LIVE = ("queued", "running", "waiting_agent", "waiting_approval")


def of_request(request: str) -> dict | None:
	"""The card of a Routine request for the session user, else None (not a routine's, not theirs)."""
	row = frappe.db.get_value(
		routine_ask.APPROVAL,
		request,
		[
			"name",
			"status",
			"decision",
			"decided_at",
			"creation",
			"routine_run",
			"apply_status",
			"apply_reason",
		],
		as_dict=True,
	)
	run = (
		frappe.db.get_value(RUN, row.routine_run, RUN_FIELDS, as_dict=True)
		if row and row.routine_run
		else None
	)
	if not run or run.run_user != frappe.session.user:
		return None
	state = runner._loads(run.state_json) or {}
	gate = routine_ask._gate(state, request)
	return _card(row, run, state, gate) if gate else None


def of_chat(conversation: str) -> dict | None:
	"""The card that belongs in this chat: the newest question about the changes made in it."""
	run = frappe.db.get_value(
		task_changes.TASK, {"conversation": conversation, "kind": "task"}, ["run", "step_no"], as_dict=True
	)
	if not run:
		return None
	state = runner._loads(frappe.db.get_value(RUN, run.run, "state_json")) or {}
	gate = (state.get(S.TASK_GATE_KEY) or {}).get(str(run.step_no))
	return of_request(gate["request"]) if gate and gate.get("request") else None


def _card(row, run, state: dict, gate: dict) -> dict:
	routine = frappe.db.get_value(routine_ask.ROUTINE, run.routine, ["title", "agent"], as_dict=True) or {}
	agent = gate.get("agent") or routine.get("agent")
	who = (
		frappe.db.get_value(
			"Jarvis User Agent", agent, ["agent_name", "avatar_shape", "avatar_color"], as_dict=True
		)
		or {}
	)
	items = gate.get("items") or []
	task = gate.get("kind") == "task"
	states = task_changes.results(gate) if task else _plan_states(run, row, state, gate)
	labels = plan.entry_labels(items)
	needs = [[] for _e in items] if task else plan.parents(state, items)
	# Every change is listed, never a first part: Approve runs all that is ticked.
	rows = [_change(k, e, labels, needs[k], states[k], _why(state, e)) for k, e in enumerate(items)]
	done = sum(1 for s in states if s["state"] == "made")
	return {
		"request": row.name,
		"run": run.name,
		"run_status": run.status,
		"routine": run.routine,
		"title": routine.get("title") or "",
		"agent": agent,
		"agent_name": who.get("agent_name") or "",
		"avatar": {"shape": who.get("avatar_shape") or "circle", "color": who.get("avatar_color") or ""},
		"chat": _chat_of(run.name) if task else "",
		"started_at": str(run.started_at or ""),
		"scheduled": int(run.trigger == "schedule"),
		"noun": "email" if items and all(e.get("tool") == "send_email" for e in items) else "change",
		"status": row.status,
		# Pending and the run waits: the one state in which it can be answered.
		"open": int(row.status == "Pending" and run.status == "waiting_approval"),
		"busy": int(row.status == "Approved" and run.status in LIVE and not row.apply_status),
		**_where(items),
		"changes": rows,
		"total": len(items),
		"approved": len([s for s in states if s["state"] != "left_out"]),
		"done": done,
		"will": [] if task else [w for w in gate.get("will") or [] if w != _(runner.NO_MAIL_ACCOUNT)],
		"blocked": _blocked(row, items),
		"decided_at": str(row.decided_at or ""),
		"answered_on": _answered_on(run.name, row),
		"also_on": _also_on(run.name),
		"ends_at": str(routine_ask._expires_at(row.name)),
		"ended": row.decision if row.status == "Dismissed" else "",
	}


def _change(k: int, entry: dict, labels: dict, needs: list, state: dict, why: str) -> dict:
	shown = dict(entry.get("shown") or {})
	return {
		"index": k,
		"change": str(shown.pop("change", "") or ""),
		"why": why,
		"fields": [
			{"label": labels.get(key) or key, "value": routine_ask._plain(value)}
			for key, value in shown.items()
		],
		"needs": needs,  # leaving one of these out leaves this one out too
		**state,
	}


def _why(state: dict, entry: dict) -> str:
	if entry.get("why"):
		return entry["why"]
	for row in state.get(S.STEPS_KEY) or []:
		if cint(row.get("step_no")) == cint(entry.get("step")) and not entry.get("card"):
			return row.get("label") or ""
	return ""


def _plan_states(run, request, state: dict, gate: dict) -> list[dict]:
	"""``made`` / ``failed`` / ``left_out`` / ``waiting`` per planned change, by the key the write steps
	keep. The reason of a failed one is its own exception line, when it has one."""
	committed = set(state.get(S.COMMITTED_KEY) or [])
	left, over = set(gate.get("left_out") or []), run.status not in LIVE
	reasons = {}
	for x in runner._loads(run.exceptions_json) or []:
		if isinstance(x, dict) and x.get("errors"):
			reasons[(cint(x.get("step_no")), x.get("i", x.get("item")))] = " ".join(map(str, x["errors"]))
	out = []
	for k, e in enumerate(gate.get("items") or []):
		if k in left:
			out.append({"state": "left_out"})
		elif f"{e.get('step')}:{e.get('i')}" in committed:
			out.append({"state": "made"})
		elif over and request.status == "Approved":
			reason = reasons.get((cint(e.get("step")), e.get("i"))) or run.error or task_changes.NOT_RUN
			out.append({"state": "failed", "reason": S.plain(reason)})
		else:
			out.append({"state": "waiting"})
	return out


def _where(items: list) -> dict:
	"""The app and the target all changes share ("GitHub", "aerele/jarvis"), else empty words."""
	apps = {(e.get("where") or {}).get("app") or _app(e) for e in items}
	targets = {(e.get("where") or {}).get("target") or "" for e in items}
	return {
		"app": apps.pop() if len(apps) == 1 else "",
		"target": targets.pop() if len(targets) == 1 else "",
	}


def _app(entry: dict) -> str:
	if entry.get("tool") == "call_connector":
		return str((entry.get("args") or {}).get("connector") or "")
	return "" if entry.get("tool") == "send_email" else "ERPNext"


def _blocked(row, items: list) -> str:
	if row.status == "Pending" and runner.mail_blocked(items):
		return _(routine_ask.NO_MAIL)
	return ""


def _chat_of(run: str) -> str:
	conversation = frappe.db.get_value(task_changes.TASK, {"run": run, "kind": "task"}, "conversation")
	return f"/jarvis/c/{conversation}" if conversation else ""


def _also_on(run: str) -> list[str]:
	sent = frappe.db.exists(routine_ask.CARD, {"routine_run": run, "message_id": ["is", "set"]})
	return ["Telegram"] if sent else []


def _answered_on(run: str, row) -> str:
	if row.status not in ("Approved", "Rejected"):
		return ""
	# A card answered in Telegram keeps its own receipt; one answered elsewhere says so (``close_card``).
	receipt = frappe.db.get_value(
		routine_ask.CARD, {"routine_run": run, "status": ["in", ["Approved", "Rejected"]]}, "receipt"
	)
	there = receipt in (_(routine_ask.APPROVED_TG), _(routine_ask.REJECTED))
	return "Telegram" if there else "Jarvis"
