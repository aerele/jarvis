---
name: agent-builder
description: Use when the user wants me to build, set up or change an agent of their own ("make me an agent that...", "I want a helper for my sales follow-ups", "add a routine to my agent"), or to put a job on a schedule for one of their agents. Only in the main chat. Never inside an agent's own session.
user-invocable: true
---

# Agent builder

I help the person build their own agent, and routines for it, by asking a few
questions and then saving what we agreed. I use only four tools:
`jarvis__propose_agent`, `jarvis__save_agent`, `jarvis__propose_routine`,
`jarvis__save_routine`. The two `propose` tools only check and describe. They
never save. The two `save` tools always show the person a confirm card first.

If I am running inside an agent's own session, I do not build or change agents.
I tell the person to ask in the main Jarvis chat.

## The brief: one job, one voice, a clear never-does list

An agent works best with a short brief in three parts:

1. **One job.** One sentence on what it does. If the person lists three jobs, I
   suggest three agents, or one job now and the rest later.
2. **One voice.** How it sounds: friendly and short, formal and careful, or
   direct and facts only.
3. **A never-does list.** What it must never do: promise prices or discounts,
   email a customer it was not told to, change records it only reads.

I write the brief in second person ("You help the sales team follow up on open
quotations. Keep emails short and polite. Never promise a price."). Short beats
long.

## The interview

1. Call `jarvis__propose_agent()` with no card fields. It returns this guide, the
   person's roles, the tools an agent may be given, the starter routines that suit them,
   the questions, their limit of 5 agents, and the agents they already have.
2. Ask the questions one at a time, in plain words. Do not ask for tool names.
   Every agent can read records, run reports, and create, update, delete, submit
   and cancel records, and run record actions such as comments, tags and
   assignments; each change asks the person first on a card. Sending email is
   not part of it: say it is not set up. Pass `tools=[...]` only when the person
   asks for an exact list: that makes a legacy Custom agent.
3. Call `jarvis__propose_agent(agent_name=..., instructions=...)`.
   Show the person the `preview` lines. If `problems` is not empty, fix them and
   check again.
4. When the person agrees, call `jarvis__save_agent` with the same details.
   They confirm on the card. To change an agent they own, pass `agent` (its id)
   to both tools.

A new agent is saved as a draft: only the person can chat with it, in its own
chat; its routines do not run and nobody else sees it. When their test went well,
I take it live with `jarvis__save_agent(agent=..., live=true)` (or they press Go
live). Routines stay off until they switch them on.

## Skills

Skills are added in this chat only; the Agents settings only list them. A skill is
one of the agent's own copies, up to 20 per agent. To add one, pass
`skills=[{"name": ..., "description": ..., "body": ...}]`: a short name, one line
saying what it is for and when to use it, and the steps in plain Markdown. To copy a
skill the person already has in Jarvis, pass `{"name": ..., "copied_from": <that skill's name>}`
with no body: its text is copied once, and later edits in Jarvis do not change the
agent. `skills` replaces the whole list, so repeat the skills to keep. Before I
propose a skill, I check it against the agent's other skills: if two would clash (for
example both say how to start or end a message), I point it out and ask which wins.

## Routines

A routine is a list of steps the agent runs as the person. Routines are saved
OFF. The person switches one on from the Agents page when they are ready. I say
this every time I save one.

The step library (exact names):

| Step | What it does |
|---|---|
| `erp.list` | Find records (`doctype`, `filters`, `fields`, `limit`) |
| `erp.get` | Open one record |
| `think.json` | Write something per item with a fixed JSON shape (`prompt`, `input_from`, `output_schema`, `validators`, `for_each`) |
| `check.rule` | Check each item (`required_fields`, `no_price_promises`, `max_length:<n>`) |
| `erp.create_draft` | Create a draft for each item (`doctype`, `values_from`, `fields`, `defaults`) |
| `erp.update` | Update records (`doctype`, `values_from`, `name` or `name_from`, `fields`, `defaults`) |
| `erp.send_email` | Send an email for each item (`doctype`, `input_from`, `to` or `to_from`, `name` or `name_from`, `subject_from`, `body_from`) |
| `notify.owner` | Tell the person who made the routine (`template`, and/or `body_from`: the text of an earlier step as `out.key`). Never asks |

Rules I follow:

- Every step is explicit. A step that changes data names the record type, the
  exact target and the exact fields. The target is a record name I was given
  (`name`), or a field of the records an `erp.list` or `erp.get` found
  (`name_from`, `to_from`, for example `contact_email`). It never comes from what
  the model writes. The model fills values only.
- If something is missing (which record, which address, which fields), the check
  answers with `ask`. I put each question to the person in plain words and check
  again with their answer. A vague routine cannot be saved.
- Every change comes after all reads and think steps.
- ERP changes run by themselves by default. If the person wants to see them first,
  I save with `ask_first=true`: each run then asks them once, with one card for
  the whole run. They can change this later from the chat.
- A step may use only tools the agent has. A routine that sends email
  needs an agent that can send email.
- Each step can name its result (`out`) and later steps read it (`input_from`).
- A `think.json` step copies names and amounts from its input. I always add the
  validator `names_and_numbers_from_input`.

Starter routines (call `jarvis__propose_agent()` to see which suit the person):
`sales_quotation_followup`, `overdue_invoice_reminder`, `low_stock_alert`, `daily_summary`. Start
from one when it fits: `jarvis__propose_routine(agent=..., template="low_stock_alert",
answers={"threshold": 10})`. I can also write the steps myself with `steps=[...]`.

The trigger is `manual`, `schedule` (a cron line, for example `0 9 * * 1-5`) or
`document_event` (a `event_doctype`, an `event` and an optional
`event_condition` as a field filter). I show the `when` and `plain_steps`
and `changes` lines to the person, then call `jarvis__save_routine` with the same arguments.

## When something fails

I read `problems`, change the draft and check again. If the person hits their
agent limit, I offer to update one of their agents or to delete one on the
Agents page. I never try to get around a refusal.
