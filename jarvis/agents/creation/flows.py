"""Document flow reader for the agent creation flow (B2).

A work part follows the site's own Frappe Workflow for a DocType, or plain docstatus
(Draft, Submitted, Cancelled) when the DocType has none. This module reads that flow and
lays a person's facts (who, agent_may, approver) over it, without ever guessing or deleting.
"""

from __future__ import annotations

import re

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


def _transition(
	state: str, action: str, next_state: str, allowed: str = "", condition: str = "", self_approval: int = 1
) -> dict:
	return {
		"self_approval": 1 if self_approval is None else int(self_approval),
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
		fields=["state", "action", "next_state", "allowed", "condition", "allow_self_approval"],
		order_by="idx",
	)
	return {
		"source": "workflow",
		"workflow": workflow,
		"submittable": submittable,
		"states": [{"state": s.state, "doc_status": int(s.doc_status or 0)} for s in states],
		"transitions": [
			_transition(r.state, r.action, r.next_state, r.allowed, r.condition, r.allow_self_approval)
			for r in rows
		],
	}


def next_documents(doctype: str) -> list[str]:
	"""The DocTypes a person usually makes from this one (empty when unknown)."""
	return list(NEXT_DOCUMENTS.get(doctype, []))


def vanished_keys(work_part_doc, flow: dict) -> list[str]:
	"""Keys the part still holds that the flow no longer has."""
	current = {t["key"] for t in flow["transitions"]}
	return [
		row.transition_key
		for row in work_part_doc.get("transitions") or []
		if row.transition_key not in current
	]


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


# -- Who does a step, in words (creation V3, "Your workflows") ------------------------------ #
_AMOUNT = r"(?:base_)?(?:grand_total|rounded_total|net_total|total|amount|paid_amount|outstanding_amount)"
_AMOUNT_RULE = re.compile(rf"^\(?\s*doc\.{_AMOUNT}\s*(>=|<=|>|<)\s*(\d+(?:\.\d+)?)\s*\)?$")
_MAKER_RULE = re.compile(r"^\(?\s*doc\.owner\s*!=\s*frappe\.session\.user\s*\)?$")
_AMOUNT_WORDS = {
	">": "Only over Rs {0}",
	">=": "Only Rs {0} or more",
	"<": "Only under Rs {0}",
	"<=": "Only Rs {0} or less",
}
NOT_THE_MAKER = "not the maker"
UNKNOWN_RULE = "Only when a set rule matches"


def indian_number(value: float) -> str:
	"""100000 -> "1,00,000" (Indian digit grouping); a fraction is kept."""
	whole, _dot, fraction = f"{float(value):.2f}".partition(".")
	head, tail = whole[:-3], whole[-3:]
	groups = []
	while len(head) > 2:
		groups.insert(0, head[-2:])
		head = head[:-2]
	if head:
		groups.insert(0, head)
	text = ",".join([*groups, tail])
	return text if fraction == "00" else f"{text}.{fraction}"


def condition_words(condition: str) -> str:
	"""A Workflow Transition condition in plain words. "" when there is none; a rule this reader
	does not know becomes "Only when a set rule matches" (never a guess)."""
	text = (condition or "").strip()
	if not text:
		return ""
	words = []
	for part in re.split(r"\s+and\s+", text):
		part = part.strip()
		amount, maker = _AMOUNT_RULE.match(part), _MAKER_RULE.match(part)
		if amount:
			words.append(_AMOUNT_WORDS[amount.group(1)].format(indian_number(float(amount.group(2)))))
		elif maker:
			words.append(NOT_THE_MAKER)
		else:
			return UNKNOWN_RULE
	return " \u00b7 ".join(words)


def _states_by_name(flow: dict) -> dict:
	return {s["state"]: (i, s["doc_status"]) for i, s in enumerate(flow["states"])}


def classify_steps(flow: dict, roles, can_submit: bool = False) -> dict:
	"""For each transition key: who does it, in the words the "Your workflows" step shows.

	``mine``: a Workflow step is mine when its allowed role is one of my ``roles`` and, for an
	approve step (one that leaves the first state) with self approval off, I am not the maker
	(the agent makes the document as me). A docstatus flow has no roles: Submit is mine when I may
	submit (``can_submit``), a plain Save is always mine. ``back``: leads to an earlier state.
	``hidden``: cancel and delete steps, which the agent never does and the step does not list.
	``revise``: a back step to an editable state that is mine. Output per key:
	``{mine, role, back, hidden, revise, words}``."""
	order = _states_by_name(flow)
	roles = set(roles or [])
	first = flow["states"][0]["state"] if flow["states"] else ""
	out = {}
	for t in flow["transitions"]:
		at, to = order.get(t["state"], (0, 0))[0], order.get(t["next_state"], (0, 0))
		back = to[0] < at
		hidden = "cancel" in t["action"].lower() or to[1] == 2 or "delete" in t["action"].lower()
		approve = t["state"] != first and not back
		self_blocked = approve and not t.get("self_approval", 1)
		if flow["source"] == "docstatus":
			mine = can_submit if t["action"] == "Submit" else True
		else:
			mine = bool(t["allowed"]) and t["allowed"] in roles and not self_blocked
		words = condition_words(t["condition"])
		if self_blocked and NOT_THE_MAKER not in words:
			words = NOT_THE_MAKER if not words else f"{words} \u00b7 {NOT_THE_MAKER}"
		out[t["key"]] = {
			"mine": mine,
			"role": t["allowed"],
			"back": back,
			"hidden": hidden,
			"revise": back and to[1] == 0 and mine and not hidden,
			"words": words,
		}
	return out
