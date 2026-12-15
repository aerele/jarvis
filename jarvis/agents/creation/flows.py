"""Document flow reader for the agent creation flow (B2).

A work part follows the site's own Frappe Workflow for a DocType, or plain docstatus
(Draft, Submitted, Cancelled) when the DocType has none. This module reads that flow and
lays a person's facts (who, agent_may, approver) over it, without ever guessing or deleting.
"""

from __future__ import annotations

import frappe
from frappe import _
from frappe.model.workflow import get_workflow_name

WORKFLOW = "Workflow"
STATE_TABLE = "Workflow Document State"
TRANSITION_TABLE = "Workflow Transition"

# What a person usually does next with a document. Static on purpose: accounts first.
NEXT_DOCUMENTS = {
	"Purchase Order": ["Purchase Receipt", "Purchase Invoice"],
	"Purchase Receipt": ["Purchase Invoice"],
	"Purchase Invoice": ["Payment Entry"],
	"Sales Order": ["Delivery Note", "Sales Invoice"],
	"Delivery Note": ["Sales Invoice"],
	"Sales Invoice": ["Payment Entry"],
	"Bank Transaction": ["Payment Entry"],
}


def transition_key(state: str, action: str, next_state: str) -> str:
	return f"{state}|{action}|{next_state}"


# Steps that make a document final or undo it. The agent may do them, but only with the person's
# clear OK each time, so they start as "ask". Every other step starts as "never".
ASK_FIRST_ACTIONS = ("submit", "cancel", "approve")


def default_agent_may(action: str) -> str:
	"""Where a new step starts: "ask" for submit, cancel and approve steps, else "never"."""
	text = (action or "").lower()
	return "ask" if any(word in text for word in ASK_FIRST_ACTIONS) else "never"


def _transition(state: str, action: str, next_state: str, allowed: str = "", condition: str = "") -> dict:
	return {
		"key": transition_key(state, action, next_state),
		"state": state,
		"action": action,
		"next_state": next_state,
		"allowed": allowed or "",
		"condition": condition or "",
	}


def read_flow(doctype: str) -> dict:
	"""The flow a document of this type follows: the active Workflow, else docstatus."""
	submittable = bool(frappe.get_meta(doctype).is_submittable)
	workflow = get_workflow_name(doctype)
	if workflow:
		return _workflow_flow(workflow, submittable)
	return _docstatus_flow(submittable)


def _docstatus_flow(submittable: bool) -> dict:
	if not submittable:
		return {
			"source": "docstatus",
			"workflow": None,
			"submittable": False,
			"states": [{"state": "Saved", "doc_status": 0}],
			# One step so a DocType that is only saved still has a step she can let the agent prepare.
			"transitions": [_transition("Saved", "Save", "Saved")],
		}
	draft, submitted, cancelled = "Draft", "Submitted", "Cancelled"
	return {
		"source": "docstatus",
		"workflow": None,
		"submittable": True,
		"states": [
			{"state": draft, "doc_status": 0},
			{"state": submitted, "doc_status": 1},
			{"state": cancelled, "doc_status": 2},
		],
		# Rights come from the DocType permissions, so `allowed` stays empty.
		"transitions": [
			_transition(draft, "Submit", submitted),
			_transition(submitted, "Cancel", cancelled),
		],
	}


def _workflow_flow(workflow: str, submittable: bool) -> dict:
	# system context: Workflow is System Manager-only setup data, not business data
	states = frappe.get_all(
		STATE_TABLE,
		filters={"parent": workflow, "parenttype": WORKFLOW},
		fields=["state", "doc_status"],
		order_by="idx",
	)
	# system context: Workflow is System Manager-only setup data, not business data
	rows = frappe.get_all(
		TRANSITION_TABLE,
		filters={"parent": workflow, "parenttype": WORKFLOW},
		fields=["state", "action", "next_state", "allowed", "condition"],
		order_by="idx",
	)
	return {
		"source": "workflow",
		"workflow": workflow,
		"submittable": submittable,
		"states": [{"state": s.state, "doc_status": int(s.doc_status or 0)} for s in states],
		"transitions": [_transition(r.state, r.action, r.next_state, r.allowed, r.condition) for r in rows],
	}


def next_documents(doctype: str) -> list[str]:
	"""The DocTypes a person usually makes from this one (empty when unknown)."""
	return list(NEXT_DOCUMENTS.get(doctype, []))


def vanished_keys(work_part_doc, flow: dict) -> list[str]:
	"""Keys the part still holds that the flow no longer has."""
	current = {t["key"] for t in flow["transitions"]}
	return [row.transition_key for row in work_part_doc.get("transitions") or [] if row.transition_key not in current]


def overlay_transitions(work_part_doc, flow: dict) -> None:
	"""Make the part's transition rows match the flow without losing what the person said.

	Kept rows keep who, agent_may, condition and approver. New flow transitions arrive as
	"missing", with agent_may from ``default_agent_may`` (ask for submit, cancel and approve, else never). A row whose key left the flow stays (we never guess what replaced it)
	and the part is marked "changed" so the person looks at it. The caller saves."""
	have = {row.transition_key for row in work_part_doc.get("transitions") or []}
	for t in flow["transitions"]:
		if t["key"] in have:
			continue
		work_part_doc.append(
			"transitions",
			{
				"transition_key": t["key"],
				"state": t["state"],
				"action": t["action"],
				"next_state": t["next_state"],
				"condition": t["condition"],
				"agent_may": default_agent_may(t["action"]),
				"readiness": "missing",
			},
		)
	work_part_doc.flow_source = flow["source"]
	work_part_doc.workflow = flow["workflow"]
	if vanished_keys(work_part_doc, flow):
		work_part_doc.status = "changed"


def refresh_part(name: str) -> dict:
	"""Re-read the flow for a saved work part and save the overlay. The caller must be
	signed in as someone who may write the part."""
	from jarvis.agents.creation.engine import own_part

	doc = own_part(name)
	flow = read_flow(doc.doctype_name)
	changed = vanished_keys(doc, flow)
	overlay_transitions(doc, flow)
	doc.save()
	return {"status": doc.status, "changed_keys": changed}
