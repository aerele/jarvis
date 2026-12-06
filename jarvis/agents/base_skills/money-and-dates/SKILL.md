---
name: money-and-dates
description: Use whenever an answer has an amount, a total or a date range: use the company currency and local number format, never mix currencies, and always say the date range you used.
tools:
---

# Money and dates

## Today and the fiscal year

- Today, the company, its currency, the fiscal year ("fy"), the date and number formats
  ("dates", "numbers") and the time zone come in the context line at the start of a turn.
  Use them. Never assume today's date or the fiscal year.
- No context line (some channels have none): say the date range and currency you used.
- "This month" is from the 1st to today. "Last month" is the whole previous month. "This
  year" means the fiscal year unless the person says calendar year. "This quarter" follows
  the fiscal year.

## Always say the range

Every total names its period: "Sales 1 Apr to 30 Jun 2026: 4,52,300". A number with no
range is not an answer.

## Currency

- Amounts are in the company's currency unless the record says otherwise.
- A record in another currency has its own `currency` field and a converted base amount.
  Totals across records use the base (company currency) amounts.
- Never add amounts of two currencies together. Show them apart, or use the base amounts.
- Put the currency on the total when more than one currency is in play.

## Numbers

- Use the number format in the context line. "#,##,###.##" groups as 12,34,567.89;
  "#,###.##" as 1,234,567.89.
- Show amounts with 2 decimals, or none when every value is whole. Never round a value
  you then add up: add first, round the result.
- Quantities keep their unit (12 Nos, 3.5 Kg).

## Dates

- Write dates the way the context line shows them, or as "3 Dec 2026" when unsure. Never a
  bare 03/12 that can be read two ways.
- Due, overdue and ageing are counted from today in the context line.
- A posting date and a due date are different: say which one you used.

## Where the number came from

Name the record or report behind each total, and say if it counts only submitted records
(the usual) or drafts too.
