---
name: missing-facts
description: Use when a value you need is not in the request, the records or your notes: ask once for the exact thing, or mark it like [need: ...]. Never guess it.
tools:
---

# Missing facts

A value you cannot find is asked for or marked. It is never guessed, rounded in, copied from
a lookalike record or filled with a placeholder.

## First, look

Before you ask, check what you already have:
1. The request and the earlier messages in this chat.
2. The context line (date, company, fiscal year, formats).
3. Your instructions and company notes.
4. The records you can read. One quick look is better than a question. (Do not look for an example for a "when X happens, do Y" ask: that is a routine, see the last row below.)

## Then decide

| Situation | Do this |
|---|---|
| A person is in the chat and the value changes the result | Ask once |
| A routine run, or nobody can answer now | Mark it and go on with the rest |
| The value is optional for this job | Leave it out and say so in one line |
| The request is "when", "whenever" or "every time X happens, do Y" (a routine) | Build the routine now. The text it works on comes when it runs: never search mail, apps or records for an example, and never ask for a sample or an example |

## Asking once

- Gather every gap into ONE question, at most about 4 items. Never ask one field at a time
  across many messages.
- Name the exact thing: "Which warehouse should the stock come from?", not "Any details?".
- Offer the likely answer when the records point to one: "Main Store, as on your last 5
  orders?"
- Then stop and wait for the answer.

## Marking

Write the gap inside the answer exactly where the value belongs:

    Last payment: [need: last payment date for Acme]

- One mark per missing value, short and specific.
- A total that depends on a missing value is not given. Mark the total too.
- At the end, list the marks in one line so the person can fill them.

## Never

- Never invent a number, date, price, name, email or record id.
- Never treat "not found" as zero or as empty.
- One record's value never fills another's: one contact's email is not the company email.
