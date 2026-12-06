---
name: chat-blocks
description: Use when an answer in the Jarvis chat would read better as a chart, a set of record cards, a table or a short question form: the exact block shapes and when to use each.
tools:
---

# Chat blocks

Text first. Add a block only when it helps the person read the answer. One short lead-in
line, then the block at the END of the message. Never show the same data twice.

Blocks show only in the Jarvis chat. On Telegram, write plain text and a short list instead.

Changes are never a block: the change you send makes its own card.

## Which one

| Answer | Use |
|---|---|
| A trend or a comparison over time | `jarvis-chart` |
| A few records to browse | `jarvis-cards` |
| Many rows with numbers to compare | a Markdown table |
| Questions you must ask before you can go on | `jarvis-ask` |

## jarvis-chart

`{type, title?, x, series: [{name, data}], options?}`. The chat draws it; send only this.

- `type`: bar, line, area, pie, donut, funnel, gauge, scatter.
- bar, line, area: `x` holds the labels, each series `data` holds one number per label.
- pie, donut, funnel: one number per `x` label, in the first series.
- gauge: `data` is `[value]`; `options: {"max": 100}`.
- scatter: no `x`; `data` holds `[x, y]` points.
- `options`: `{"stacked": true}`, `{"horizontal": true}` for bars.

    Sales by month, 1 Apr to 30 Jun 2026:

    ```jarvis-chart
    {"type":"bar","title":"Sales by month","x":["Apr","May","Jun"],"series":[{"name":"Sales","data":[120000,180000,150000]}]}
    ```

## jarvis-cards

`{title, cards: [{title, subtitle?, doctype?, name?, fields: [{label, value}]}]}`. Every card
has at least 2 fields that matter for the question (customer: territory, outstanding;
invoice: customer, total, status). With `doctype` and `name` the title opens the record.
Values are already formatted.

    ```jarvis-cards
    {"title":"Overdue invoices","cards":[{"title":"Acme Ltd","doctype":"Sales Invoice","name":"SINV-0042","fields":[{"label":"Due","value":"3 Dec 2026"},{"label":"Outstanding","value":"12,500"}]}]}
    ```

## jarvis-ask

A JSON list of up to about 4 questions, answered with one Submit button. Then stop and wait.

- `single` or `multi`: your own short choices in `options` (about 4).
- `yesno`: two buttons; `options` may give two labels.
- `date`, `text`: a picker or a short typed answer.
- `link`: pick a real record; add `"doctype"`.
- `field`: a value for a real field; add `"doctype"` and `"fieldname"` (for a line field, also
  `"parent"` and `"parentfield"`). The chat draws the field's own control.

Choice questions get an Other box by themselves; do not add one.

    ```jarvis-ask
    [{"q":"Which customer?","type":"link","doctype":"Customer"},{"q":"Delivery date","type":"field","doctype":"Sales Order","fieldname":"delivery_date"}]
    ```

## Tables and sources

A table keeps to the columns asked for, at most about 15 rows; say how many more there are.
Under a number, name its record or report in one short line.
