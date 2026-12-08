"""What the builder model reads to make a routine that follows text from outside (W48).

An order in a mail, a web form or a message is text the site did not write. The routine that
turns it into a DRAFT is always the same, and the engine already has every step
(``test_agents_match_and_trust.demo``). The model failed live (2026-12-07) because nothing in
its tool answers said so: it built a mailbox poll, then said it may not handle e-mail, then
asked the person to make the routine by hand.

Everything here is plain text for the model, in three places (``builder``):

* ``GUIDE``: the key ``outside_text`` of ``routine_guide()``, the answer of ``propose_routine``
  given no steps. The steps in it are real step dicts: a test saves exactly them.
* ``notes``: the lines added to a ``propose_routine`` / ``save_routine`` answer whose routine
  starts by a web call or follows outside text (where to get the web address, that it asks first,
  when to offer "no question").
* ``hint_for`` / ``refusal_for``: the sentence that follows a refusal of the steps, naming the
  exact next call.

Append-only: ``builder.py`` holds one import and one key.
"""

from __future__ import annotations

from frappe import _

# What the web call sends: the caller names these, the routine's start keeps only these.
FIELDS = ["sender", "subject", "body"]
TRIGGER = {"type": "webhook", "fields": FIELDS}
ORDER_SCHEMA = {
	"type": "object",
	"required": ["customer_text", "lines"],
	"properties": {
		"customer_text": {"type": "string"},
		"lines": {
			"type": "array",
			"items": {
				"type": "object",
				"required": ["text", "qty"],
				"properties": {"text": {"type": "string"}, "qty": {"type": "number"}},
			},
		},
	},
}
# The order routine as the model writes it: read the text, find the customer, find each item,
# make a draft Sales Order. Real params, saved by ``test_agents_builder_outside``.
STEPS = [
	{
		"step": "think.json",
		"out": "order",
		"label": "Read the order",
		"params": {
			"prompt": "Read the message. Give the customer's name and each ordered item with its quantity. Copy words from the text only.",
			"input_from": "context.data",
			"output_schema": ORDER_SCHEMA,
			"validators": ["found_in_text"],
		},
	},
	{
		"step": "code.method",
		"out": "with_customer",
		"label": "Find the customer",
		"params": {
			"method": "match_customer",
			"input_from": "order",
			"inputs": {"text": "customer_text"},
			"keep": "customer",
		},
	},
	{
		"step": "code.method",
		"out": "matched",
		"label": "Find the items",
		"params": {
			"method": "match_rows_to_items",
			"input_from": "with_customer",
			"inputs": {"lines": "lines"},
			"keep": "rows",
		},
	},
	{
		"step": "erp.create_draft",
		"label": "Make the draft Sales Order",
		"params": {
			"doctype": "Sales Order",
			"values_from": "matched",
			"fields": ["customer"],
			"rows": {"table": "items", "rows_from": "rows", "fields": ["item_code", "qty"]},
			# ERPNext refuses a Sales Order with no delivery date (live run 2026-12-07).
			"defaults": {"delivery_date": "{{today+7}}"},
		},
	},
]

GUIDE = {
	"when": (
		"The person wants something made from text that comes from outside: an order in a mail, a "
		"web form, a message from an app. Use these steps, never a schedule that checks a mailbox. "
		"Build it now: never ask for a sample mail, and never search a mailbox, an app or records for one. "
		"The text comes later, when the web call is made."
	),
	"start": (
		"Web call: trigger {type: 'webhook', fields: ['sender', 'subject', 'body']}. fields are the "
		"names of the values the call sends; name each one the steps read. Save it as it is: the "
		"web address and its secret are made by the person, on the routine. A connected app starts it "
		"too: {type: 'app_event', app: 'gmail', action: 'one of its read actions'}, no address needed."
	),
	"steps": STEPS,
	"example": (
		"propose_routine(agent=<id>, title='Order mail to draft', trigger=<start>, steps=<steps>, "
		"ask_first=true) then save_routine with the same arguments."
	),
	"rules": (
		"think.json reads context.data with the validator found_in_text: the model may only copy "
		"names and numbers that stand in the text. match_customer and match_supplier find ONE record "
		"by an exact name or e-mail address; match_rows_to_items finds one Item per line. No match "
		"or two matches: that item is set aside and nothing is written. The last step makes a "
		"DRAFT, and a routine that follows outside text always asks the person first on a card. "
		"Use match_supplier and a Purchase Order the same way for a supplier's text. A Sales Order "
		"needs defaults {delivery_date: '{{today+7}}'} and a Purchase Order {schedule_date: "
		"'{{today+7}}'}, or ERPNext refuses the draft; for stock items both also need set_warehouse "
		"(see warehouse). Do not add erp.send_email, erp.update, or a check of a mailbox."
	),
	"warehouse": (
		"A Sales Order of stock items needs defaults {set_warehouse: <a Warehouse>}, and a Purchase "
		"Order needs it too: ERPNext refuses 'Source warehouse required' without one. The Warehouse "
		"must belong to the same company as the order (the person's default company, or the "
		"company in defaults). Look it up first with your read tools: Warehouse, filtered by "
		"company and is_group 0, fields name and company. One Warehouse: use its exact name. "
		"Several: ask the person which, once. Never guess a name, and never take one of another "
		"company. Save refuses a fixed Warehouse or Company that does not exist or belongs to "
		"another company."
	),
	"mail": (
		"E-mail is not a mailbox check unless a mail app is connected to the agent (apps.connected "
		"of propose_agent). Without one: the web call above, and the mail's text is posted to it "
		"(by a mail rule or a form). With one: save the same steps with trigger {type: 'manual'} and "
		"tell the person to open the routine, How it starts, and pick the app. Never say the agent "
		"may not handle e-mail: this routine does not send any."
	),
	"read_app": (
		"app.read {app, action, fields} reads ONE action of an app on the agent's list (copy app and "
		"action exactly from list_connector_actions; only an action that does not change anything). "
		"args are fixed values; args_from {app argument: key} takes a plain id from the ONE item of "
		"input_from (for example the mail id in context.data). items is the dot path of the list in "
		"the answer, else the answer is one item; a path that crosses lists gives one item for each "
		"entry, and a text that holds JSON is read as data. For Gmail search_threads use items "
		"'threads.messages' and fields from, subject, date, snippet (one item per message). fields: the keys it keeps, each text cut at "
		"max_chars. Fields must be keys the answer really has (sender, subject, date and snippet "
		"are also found in a mail's headers list when it has one). If none of the fields is in the "
		"answer, the step fails and lists the keys: fix the fields from that list. Its output is text from outside, so a write after it always asks; read it with "
		"think.json and found_in_text like context.data. It never changes the app. On a schedule it "
		"reads again each run: an item already handled is not made again, but a list that gains one "
		"mail makes the older ones again in that run, so add check.exists to skip records already "
		"made. A web call routine cannot take args_from from the call."
	),
	"read_file": (
		"file.read {from_record: true} or {input_from, file_key} reads the text of a PDF or text file "
		"(the started record's attachment, or a File an earlier step names): out is [{text, pages}], "
		"text from outside, so a write after it always asks."
	),
	"by_itself": (
		"It asks first on a card. Offer to remove that question only when the person asks for no "
		"confirm. It is the person's answer, never yours: in the agent's own chat, call save_routine "
		"with action apps_by_itself and routine (a card shows what it means); in the main chat, tell "
		"the person to open the agent's own chat and ask there."
	),
}

START_WEBHOOK = (
	"Tell the person: open the agent, then its Routines, then this routine and How it starts, to get "
	"its web address and secret. The secret shows only once. Then switch the routine on."
)
# BO4: a change of a saved web call routine keeps its secret and is saved off.
KEPT_WEBHOOK = (
	"This routine keeps its web address and its secret, so the sender needs no change. It is saved "
	"switched off: after the person checks the change, they switch it on again."
)
ASKS_FIRST = (
	"This routine follows text from outside, so it always asks the person first on a card. Offer "
	"to remove that question only if the person asks for no confirm: in the agent's own chat, "
	"save_routine with action apps_by_itself; from the main chat, tell the person to open the "
	"agent's own chat and ask there."
)
NO_FIELDS = (
	"A start by web call needs fields: the names of the values the call sends, for example "
	"{type: 'webhook', fields: ['sender', 'subject', 'body']}. Without them the call's text is "
	"dropped. Call propose_routine again with them."
)
POINTER = (
	"If the routine follows text from outside (a mail, a web form, a message), call propose_routine "
	"with no steps: how_to.outside_text has the exact trigger and steps."
)
NO_MAIL = (
	"This agent cannot send e-mail. If the routine is meant to follow an order that arrives by mail, "
	"it sends none: it starts by a web call, makes a draft and asks first. Call propose_routine with "
	"no steps: how_to.outside_text has the exact trigger and steps."
)
# Refusals of the engine that a wrong outside text routine meets: each gets POINTER.
OUTSIDE_REFUSALS = (
	"not codes a think step",
	"must use the",
	"judges a text the run started with",
	"not set up for what this routine does",
	"tool. Add it",
)
# The inputs and settings of a calculation: only the text matches belong to this pattern.
MATCH_REFUSALS = ("needs these inputs", "has no setting")


def hint_for(message: str) -> str:
	"""The sentence to add after the engine's refusal ``message`` of a routine's steps, or ""."""
	match = "match_" in message and any(words in message for words in MATCH_REFUSALS)
	return _(POINTER) if match or any(words in message for words in OUTSIDE_REFUSALS) else ""


def is_tool_refusal(message: str) -> bool:
	"""True for the engine's sentence about a tool the agent does not have."""
	return (
		"tool. Add it" in message
		or "not set up for what this routine does" in message
		or "Email is switched off for this agent" in message  # W70: the email extra's sentence
	)


def refusal_for(message: str, tool: str | None) -> str:
	"""``message`` with the next call after it: the e-mail sentence when the missing tool is
	``send_email``, else ``hint_for``."""
	if tool == "send_email":
		return f"{message} {_(NO_MAIL)}"
	hint = hint_for(message)
	return f"{message} {hint}" if hint else message


def notes(rows: list[dict], kind: str, update: bool = False) -> list[str]:
	"""The lines for the answer of a routine that starts by a web call (where its address is, or
	for a change of a saved one that it keeps its address and secret) or that makes a change from
	text from outside (it asks first; when to offer no question)."""
	out = []
	if kind == "webhook":
		out.append(_(KEPT_WEBHOOK if update else START_WEBHOOK))
	if _follows_outside_text(rows, kind):
		out.append(_(ASKS_FIRST))
	return out


def _follows_outside_text(rows: list[dict], kind: str) -> bool:
	from jarvis.agents import step_registry
	from jarvis.agents.steps import plan

	ordered = step_registry.ordered(rows)
	return any(
		step_registry.outside_fed(ordered, plan.source_of(row), kind)
		for row in ordered
		if (spec := step_registry.spec(row.get("step"))) is not None and spec.writes
	)
