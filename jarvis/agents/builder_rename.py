"""The person's own name for a NEW agent, on the builder's confirmation card (w71).

The model proposes a name, but it is only a suggestion: the card for a new agent shows it in an
editable field. ``rename_agent_card`` is what the field calls. It changes ONLY ``agent_name`` of
the waiting ``save_agent`` call: the sealed call is opened and checked, the call is built again
with the new name through the same checks a proposal passes (``builder.precheck``: the name
rules, a clash with another of the person's agents), every other key must equal the sealed one,
and the row is sealed again over the new card, preview and summary. A bad name is a plain answer
and the row stays as it was. Confirm (the button, a typed yes, Telegram) then runs the call that
is sealed, so what is saved is the name the card shows.
"""

from __future__ import annotations

import frappe
from frappe import _

NOT_OPEN = "This card is no longer open."
ONLY_NEW = "Only the name of a new agent can be changed on this card."
CHANGED = "This card changed. Open it again."

# Keys of the final call that may differ from the sealed one.
_MAY_DIFFER = ("agent_name",)


def rename(token: str, name, user: str) -> dict:
	"""The new ``card`` (and ``name``) after ``user`` named the agent of waiting card ``token``.
	Raises ``frappe.ValidationError`` with a plain sentence for a bad name and
	``frappe.PermissionError`` when the card is not the person's own waiting save_agent create."""
	from jarvis.agents import builder, builder_template_use, builder_templates
	from jarvis.chat import confirm_card
	from jarvis.chat.pending_actions import _seal, _store
	from jarvis.jarvis.doctype.jarvis_pending_action.jarvis_pending_action import SUMMARY_MAX, plain_text

	if not isinstance(token, str) or not token:
		frappe.throw(_(NOT_OPEN), frappe.PermissionError)
	frappe.db.sql("SELECT name FROM `tabJarvis Pending Action` WHERE name=%(n)s FOR UPDATE", {"n": token})
	row = _store.get_row(token)
	if not _own_waiting_create(row, user):
		frappe.throw(_(NOT_OPEN), frappe.PermissionError)
	try:
		sealed = _seal.unseal_call(row)
	except _seal.SealError:
		frappe.throw(_(NOT_OPEN), frappe.PermissionError)
	args = sealed.get("args") or {}
	if args.get("agent") or builder_template_use.wanted(args) or builder_templates.wanted(args):
		frappe.throw(_(ONLY_NEW), frappe.PermissionError)
	if not isinstance(name, str):
		frappe.throw(_("Give the agent a name."))
	if len(" ".join(name.split())) > builder.MAX_NAME:
		frappe.throw(_("The agent name can be at most {0} characters.").format(builder.MAX_NAME))
	call = builder.precheck("save_agent", {**args, "agent_name": name})
	if _other_keys(call) != _other_keys(args):
		frappe.throw(_(CHANGED))
	preview = _seal._parsed(row.get("preview"))
	if isinstance(preview, dict) and "summary" in preview:
		preview = {**preview, "summary": builder.describe_save("save_agent", call)}
	old_card = _seal._parsed(row.get("card")) or {}
	card = {**old_card, **confirm_card.build_card("save_agent", call, preview or {})}
	summary = plain_text(builder.describe_save("save_agent", call))[:SUMMARY_MAX]
	if not _store.reseal_agent_name(
		row, args=call, targets=sealed.get("targets"), card=card, preview=preview, summary=summary
	):
		frappe.throw(_(NOT_OPEN), frappe.PermissionError)
	return {"card": card, "name": call["agent_name"]}


def _own_waiting_create(row, user: str) -> bool:
	return bool(
		row
		and row.status == "Pending"
		and row.tool == "save_agent"
		and row.kind == "chat"
		and row.owner_user == user
		and row.exec_user == user
	)


def _other_keys(call: dict) -> dict:
	return {k: v for k, v in call.items() if k not in _MAY_DIFFER}
