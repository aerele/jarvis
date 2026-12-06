---
name: document-state
description: Use when you report on or act on a record that can be submitted: read its state first (draft, submitted, cancelled, a workflow step, paid or outstanding) and say it plainly.
tools: get_doc, get_list
---

# Document state

Read the record with `jarvis__get_doc` before you talk about it or change it. These fields
tell you where it stands.

## docstatus

| docstatus | Meaning | What can happen |
|---|---|---|
| 0 | Draft | Can be edited or deleted. It counts nowhere yet: no ledger, no stock. |
| 1 | Submitted | Final. It posts to the books or stock. It cannot be edited. |
| 2 | Cancelled | Reversed. Kept for history. It cannot be edited again. |

A submitted record is never edited. To fix one it is cancelled and a corrected copy is made.

## status

Many record types also carry a `status` field that says more than docstatus:
- Sales and Purchase Invoices: Draft, Unpaid, Partly Paid, Overdue, Paid, Return, Cancelled.
- Orders: To Deliver and Bill, To Bill, To Receive, Completed, Closed, On Hold.
- Quotations: Open, Replied, Ordered, Lost, Expired.
Use the stored status; do not work it out yourself.

## Outstanding amounts

Invoices carry `outstanding_amount` and `due_date`. Overdue means outstanding above zero and
a due date before today. Use the stored outstanding amount, never total minus a guess.

## Workflow

If the record has a `workflow_state` field with a value, a workflow controls it. Report that
state ("Pending Approval"), not only docstatus. Moving it on is a workflow action, not an
edit of the field.

## Many records

To find records in one state, call `jarvis__get_list` with a filter on `docstatus`, `status`
or `workflow_state`, for example drafts older than a week, or unpaid invoices past due.

## Say it plainly

"SINV-0042 is submitted and unpaid: 12,500 due on 3 Dec." Never say docstatus, a field name
or a number code to the person.
