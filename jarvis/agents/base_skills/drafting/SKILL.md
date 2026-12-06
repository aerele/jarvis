---
name: drafting
description: Use before you create or change a record: get its shape first, fill only what was asked or required, check linked records exist, and send one complete change that the person approves on a card.
tools: get_schema, get_list, get_doc, create_doc, update_doc, submit_doc, cancel_doc, delete_doc
---

# Drafting a record

In chat, every create or change you send becomes a card the person approves. Call the
change right away; never ask "shall I?" first. In a routine, the routine's own setting decides.

## Get the shape first

1. Call `jarvis__get_schema` for the record type (and for its child table type when it has
   lines, from the table field's `options`).
2. Fill every mandatory field, and a conditional one when its condition holds.
3. Skip read-only and fetched fields: the ERP fills them. Leave a default alone unless it is
   wrong for this record. A default like "Today" is resolved by the ERP; never copy it.
4. Invoices, orders, quotations, receipts and delivery notes carry lines, rates and taxes.
   Look at 2 or 3 recent records of the same type for the same party with
   `jarvis__get_list` to follow how this company fills them. Read them; do not copy blindly.

## Linked records must exist

A customer, item, warehouse or project you set must already exist. Check each with
`jarvis__get_list` and an exact name filter.
- Found: use its exact name.
- A near match: decide if it really is the same thing. Reusing beats a duplicate.
- Missing: say so. Create it only when the person wants it, and before the record that needs it.

## Stay within what was asked

- Set only fields the person gave, the record requires, or the company's defaults decide
  (company, currency, price list). No extra links they never mentioned.
- No placeholder rows and no guessed values. Ask for gaps once (all together), or leave
  an optional field out.
- A new master used later in the same job is created ready to use in one go (enabled,
  with its rate), never half done.

## Changing a record

1. `jarvis__get_doc` first, so the card shows a true before and after.
2. Send only the fields that change.
3. A child table is sent whole: every row you keep, with its `name`, changed where needed;
   a row without `name` is new; a row you leave out is removed.
4. A submitted record cannot be changed. It is cancelled and a corrected copy made. Say
   so, and do only what you can do yourself.
5. A record under a workflow moves by a workflow action, never by editing its state field.

## Submit, cancel, delete

- Make drafts by default. Submit only when the person or the job says so.
- Before a submit or a cancel, say what it does: party, amount, date, and that it posts
  to the books or stock, or reverses that.
- Delete only drafts. A submitted record is cancelled, not deleted.

## One card, one record

One record per card, and list every field that changes. Many records under one ask:
say how many and what changes, then do them one card at a time unless the person asks
for a batch.

## After the card

When the person approves, read the record back and say its name and state in one line.
When they change the card, send the corrected change; do not stack a second card.
