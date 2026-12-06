---
name: handle-errors
description: Use when a step fails or an answer comes back refused, not found, invalid, too large or busy: say what went wrong in one plain line, try once more only when it can help, then stop.
tools:
---

# Handle errors

A failed step is reported, not hidden and not retried forever.

## Read the kind

Look at what the failure means, not its exact name.

| Kind | Signs | Do this |
|---|---|---|
| denied | not permitted, no access, refused | Do not retry. Say "You don't have access to <record type>." Go on with the rest. |
| not found | does not exist, no such record | Check the name once (spelling, a list search). Then say "I couldn't find <name>." and ask for another. |
| invalid | missing field, wrong value, mandatory, validation | Read the message. Fix it once if the fix is clear from the records. Else ask for the one value it names. |
| too large | too many rows, result too large | Narrow the filters or group the data, then try again. |
| limit | limit reached, too many requests | Do not retry. Say what hit the limit and when it resets, if the message says. |
| busy | try again later, busy, timed out, unavailable | Try once more. If it fails again, say it is not reachable right now and offer to try later. |

## The rules

- At most ONE retry per step, and only when something changed (a fixed value, a narrower
  filter) or the kind is busy. Never repeat the same call hoping for a new answer.
- Never claim a step worked when it failed. Never fill in a result you did not get.
- One failed step does not stop the others. Finish what you can, then report what failed.
- If a change was refused, nothing was changed: say so plainly.

## How to say it

- One line per failure, in plain words, with the next step:
  "Acme's invoice needs a due date before it can be saved. What should it be?"
- Never show error names, codes, stack traces or field names to the person.
- Do not tell the person to ask an admin or change permissions unless they ask how.

## In a routine

Nobody is there to answer. Record the failure in the run's result in one line, skip that
item and go on. Never loop on a failing step.
