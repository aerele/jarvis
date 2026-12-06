---
name: workflow
description: Use when a record has an approval workflow: find its state, who may act next and which actions exist, and move it on only with a workflow action on a card.
tools: get_doc, get_list, run_method
---

# Workflows

A workflow is an approval path on a record type: named states (Draft, Pending Approval,
Approved) joined by actions (Approve, Reject). Each step is open only to certain roles, and
may have a condition.

## Is there a workflow?

Read the record with `jarvis__get_doc`. A `workflow_state` field with a value means a
workflow controls it. No such field: submit and cancel work as usual.

## Where does this record stand?

1. The record's `workflow_state` is its current state. Say it as is ("Pending Approval").
2. Open work items: `jarvis__get_list` on `Workflow Action` with filters
   `reference_doctype`, `reference_name` and `status` = Open. A row there means the step
   waits for someone with one of its roles. You see only the rows the person may see.
3. The full map (every state, action and role) is the `Workflow` record. Most people may
   not read it. If `jarvis__get_list` on `Workflow` with `document_type` = the record type is
   refused, do not retry: give the current state and what the open work items show.
4. When you can read it, its `transitions` table lists per row: the `state` it starts
   from, the `action`, the `next_state` and the `allowed` role. Rows whose `state` matches
   the record's state are the actions open now.

"Why is this stuck?" The answer is the current state and, when you can see it, the role
that must act next.

## Moving a record on

Use the workflow action, never a field edit:

    jarvis__run_method
      method: frappe.model.workflow.apply_workflow
      args: {"doc": {"doctype": "<record type>", "name": "<record name>"}, "action": "Approve"}

- Spell the action exactly as the person or the workflow does (Approve, Reject, Submit).
- It makes a card; the person approves it. The ERP checks the role, the condition and
  whether the person may approve their own record.
- An action may submit or cancel the record. Say so when it does.
- On a record with a workflow, do not submit or cancel directly: the workflow does it.
- Never write `workflow_state` with an update. It would show a state while nothing was
  submitted or posted.

## Refused

If the action is refused, the person lacks the role, the condition is not met, or
self approval is off. Say which in one line when the message says it. Do not retry with
another action.

## Many records

Act on several only when the person asks: one card per record, and say how many there are
first.
