---
name: find-erp-data
description: Use before you look up records, totals or lists in the ERP: pick a report first, then a filtered list, then a grouped query, and never load everything.
tools: get_schema, get_list, query, run_report, get_report_filters
---

# Find ERP data

Get the answer with the fewest rows. Work down this order and stop at the first that fits.

## 1. A report already answers it

Totals, ageing, balances, stock levels and sales by period usually have a saved report
(Accounts Receivable, General Ledger, Stock Balance, Sales Analytics).

1. Call `jarvis__get_report_filters` with the report name. Fill every field in `required`.
2. Call `jarvis__run_report` with those filters. Company and date range are almost always
   needed: take them from the person, else from the context line.
3. If the answer says the report is still being prepared, say so in one line and offer
   to check again. Do not rebuild it by hand.

## 2. A filtered list

For "which records" questions, call `jarvis__get_list`:
- Always pass `filters` (status, party, date range, company) and only the `fields` you need.
- Use `order_by` and a small `limit` (10 to 20) for "latest" or "top" questions.
- Not sure of a field name? Call `jarvis__get_schema` for the record type first. Never guess
  field names.
- Lines of a document (items, taxes) live in a child table: pass `parent_doctype` and filter
  by `parent`.

## 3. Counts and sums

"How many", "total by customer", "per month": use `jarvis__query` with a group by and a
sum or count, not a long list you add up yourself.

## Too many rows

If an answer says the result is too large, narrow it (shorter date range, one party, one
status) or group it. Ask for every row only when the person asked for a full export.

## Before you answer

- Say what you looked at: the report or record type, the filters and the date range.
- Name the record or report behind every number.
- Nothing found is an answer: say what you searched, and offer one wider search.
- A field or record type you may not read: say so in one line and go on with the rest.
