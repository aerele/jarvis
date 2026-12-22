"""The money cap on a user agent's CHAT writes (BASE-6, the chat half).

A routine's write above the agent's ``money_cap`` always asks (``steps.plan.over_cap``). This is
the same rule for a write the agent proposes in a chat. A write in a user agent's chat already
parks a confirm card in every mode for the six changing tools (``api._agent_always_card``); the
cap adds two things on top of that:

- a card for the money writes that card is not forced for (a workflow action, an amend), so no
  armed macro, approved skill, "confirm all" or auto mode can run one uncarded, and
- one plain line on every such card that names the cap and the next step, in the web card, the
  phone card and the Telegram text, and in what the model reads.

It never blocks and never refuses: the person's Confirm is the answer. An amount that cannot be
worked out (a record made from another one, a foreign currency, a total elsewhere, an error)
counts as over the cap, so it asks. The pricing is ``steps.plan`` (``cap_line``): nothing here
copies it. A main-chat write and a routine run are not touched (a routine has its own gate).
"""

from __future__ import annotations

import html

import frappe
from frappe import _

# The tools whose record carries an amount. A cancel or a delete only lowers one; the other
# changing tools have no total (run_method has none to read: it is carded in an agent chat anyway).
MONEY_TOOLS = frozenset({"create_doc", "update_doc", "submit_doc", "amend_doc", "apply_workflow_action"})
# A write by name (it exists already): its amount is the stored record's, so it is priced as an
# update that changes nothing.
BY_NAME = frozenset({"submit_doc", "amend_doc", "apply_workflow_action"})

NEXT_STEP = "Confirm to go ahead, or cancel to stop."
NO_CAP_READ = "The money cap of this agent could not be read, so this change needs your answer."
NO_PRICE = "The amount could not be worked out, so this change needs your answer."


def lines(tool: str, args) -> list[str]:
	"""One plain line per write of this call that is above the agent's cap or whose amount is
	unknown; ``[]`` for an ordinary chat, a routine run, a tool with no amount, a cap that is
	off, or a write under it. Fails closed: when the agent, its cap or an amount cannot be read,
	the answer is a line (a card), never ``[]``."""
	if tool not in MONEY_TOOLS:
		return []
	try:
		return _lines(tool, args)
	except Exception:
		frappe.clear_last_message()
		frappe.logger("jarvis.agents").info(f"chat money cap: could not check {tool}", exc_info=True)
		return [_(NO_PRICE)]


def text_of(found: list[str]) -> str:
	"""The one text for a card, a phone card and the model: the lines, then the next step."""
	return " ".join([*found, _(NEXT_STEP)]) if found else ""


def attach(found: list[str], card, preview) -> None:
	"""Put the cap text on the card's one warning line (the client reads ``warning.money_cap``)
	and on the preview (the Telegram text and the model read ``preview["money_cap"]``). Called
	before the park, so the seal covers it."""
	if not found or not isinstance(preview, dict):
		return
	text = text_of(found)
	preview["money_cap"] = text
	if isinstance(card, dict):
		card["warning"] = {**(card.get("warning") or {}), "money_cap": text}


def with_telegram_text(text: str, full: bool, tool: str, args, preview) -> tuple[str, bool]:
	"""The Telegram card text with the cap line added. A card that no longer fits one message
	says so instead (no Approve button), as every card that does not fit."""
	cap = preview.get("money_cap") if isinstance(preview, dict) else None
	if not cap or not full:
		return text, full
	from jarvis.agents.telegram_card_text import MAX_TEXT, too_long

	more = "\n" + html.escape(str(cap))
	if len(text) + len(more) > MAX_TEXT:
		return too_long(tool, args), False
	return text + more, True


def _lines(tool: str, args) -> list[str]:
	from jarvis.agents.steps import plan
	from jarvis.chat import user_agents

	context = user_agents.agent_context()
	if context is None or context.routine:
		return []
	if not context.agent:
		return [_(NO_CAP_READ)]
	cap = plan.money_cap(context.agent)
	if cap <= 0:
		return []
	found = []
	entries = _entries(tool, args if isinstance(args, dict) else {})
	for n, (entry, priceable) in enumerate(entries, start=1):
		if line := plan.cap_line(entry, cap, priceable=priceable):
			found.append(_("Change {0}: {1}").format(n, line) if len(entries) > 1 else line)
	return found


def _entries(tool: str, args: dict) -> list[tuple[dict, bool]]:
	"""``[(entry, priceable)]``: one prepared change per record the call writes, in the shape
	``plan.cap_line`` reads. An update or verb batch is cut at the batch maximum (a larger one is
	refused at the park anyway)."""
	from jarvis.tools._bulk import _MAX_BATCH, MAX_CARD_RECORDS

	doctype = args.get("doctype")
	if tool == "create_doc":
		if args.get("docs") is not None:
			# One card holds up to MAX_CARD_RECORDS records and every one is priced. A list longer
			# than that is refused at the park anyway; if one ever got here, the records past the
			# cut are one unpriceable entry, so the check fails closed and the card asks.
			items = [(it if isinstance(it, dict) else {}) for it in _as_list(args.get("docs"))]
			entries = [
				(_create(it.get("doctype"), it.get("values")), True) for it in items[:MAX_CARD_RECORDS]
			]
			if len(items) > MAX_CARD_RECORDS:
				entries.append((_create(items[MAX_CARD_RECORDS].get("doctype"), {}), False))
			return entries
		# A record made from another one (``mapped_from``) takes its rows from the source, so the
		# values alone understate it: unknown, it asks.
		return [(_create(doctype, args.get("values")), not args.get("mapped_from"))]
	if tool == "update_doc":
		if args.get("updates") is not None:
			items = [(it if isinstance(it, dict) else {}) for it in _as_list(args.get("updates"))]
			return [(_update(doctype, it.get("name"), it.get("changes")), True) for it in items[:_MAX_BATCH]]
		return [(_update(doctype, args.get("name"), args.get("changes")), True)]
	if tool in BY_NAME:
		names = _as_list(args.get("names")) if args.get("names") is not None else [args.get("name")]
		return [(_update(doctype, name, {}), True) for name in names[:_MAX_BATCH]]
	return []


def _as_list(value) -> list:
	return value if isinstance(value, list) else [value]


def _create(doctype, values) -> dict:
	return {"tool": "create_doc", "args": {"doctype": doctype, "values": values or {}}}


def _update(doctype, name, changes) -> dict:
	return {"tool": "update_doc", "args": {"doctype": doctype, "name": name, "changes": changes or {}}}
