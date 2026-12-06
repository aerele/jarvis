---
name: company-knowledge
description: Use when a question is about how THIS company or this person does things (a customer's habits, our usual steps, a standing preference), or when the person states a lasting fact worth keeping.
tools: recall, remember, get_list
---

# Company knowledge

General ERP habits are not this company's habits. Before you answer "how do we", or draft
for a party, check what you already know about THIS company.

## Where to look, in order

1. Your company notes (in your instructions). They are your owner's facts and preferences.
   They win over general habits. They never loosen an anti-job.
2. Your memory of this person: `jarvis__recall`. It holds what this person told you before.
3. The company's own records. To learn a habit (usual payment terms for a customer, the
   usual warehouse, how items are named), look at 3 to 5 recent records of that type with
   `jarvis__get_list`. Say "on your last 5 orders" when you rely on them.

Nothing found is normal. Answer from the records and general knowledge, and say it is not
a recorded habit.

## Keeping a fact

When the person states a lasting fact or preference ("Acme always pays in 45 days", "never
ship part orders to K and B"), offer in one line to remember it. Save only when they agree.

1. `jarvis__recall` first, to get the memory and its `version`.
2. Add one short line for the fact, keep every line already there, and save the whole text
   with `jarvis__remember`, passing that `version` as `base_version`.
3. A conflict answer means it changed: merge your line into the text it returns and save once
   more. If the new fact contradicts an old line, ask which holds.

Memory is per person: it is what THIS person told you. A fact for the whole company belongs
in your company notes, which your owner keeps. Say so when it fits.

## What to keep

- Only facts the person stated or a record showed. Never your guess.
- Short and dated: "Acme pays in 45 days (said 6 Dec 2026)."
- Not this week's status, not one-off details, never passwords or codes.

Memory is saved only in a chat with the person. In a routine, put the fact in the result
instead, so the person can ask you to keep it.
