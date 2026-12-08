"""Copy and change an Aerele stack into a site stack (STK-9; M-127 (3), design 2e, 2h).

The copy holds the same skills, rules, ready routines, tools, needs and install questions as
text the person can change, with ``forked_from`` = ``<id>@<version>``. Test cases are not
copied; ready calculations stay by name (M-125). The card later shows "Aerele has 1.3.0"
(``upstream_version``); nothing merges by itself.

The Aerele stack always comes from what the site holds (``aerele_stack``), never from content a
client sent with a ``forked_from`` claim.
"""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import escape_html

from jarvis.agents.stacks import model, semver, store


def aerele_stack(stack_id: str) -> dict | None:
	"""The newest Aerele stack ``stack_id`` this site has, in the model shape, or None.
	Nothing delivers Aerele stacks to a site yet (STK-4, the signed ``agent-stacks``
	bundle); that item points this at the unpacked bundle. Never content a client sent."""
	return None


def fork(user: str, stack_id: str, *, source: dict | None = None):
	"""A site stack copied from the Aerele stack ``stack_id``: the same skills, rules, routines,
	tools, needs and install questions as text the person can change, ``forked_from`` set to
	``<id>@<version>``. Test cases are not copied; ready calculations stay by name (M-125).
	``source`` is for tests only; the API never passes one."""
	stack = source if source is not None else aerele_stack(stack_id)
	card = model.card_of(stack) if stack else {}
	parts = model.split_id(card.get("id"))
	if (
		not parts
		or parts[0] != model.AERELE
		or card.get("id") != stack_id
		or not semver.is_version(card.get("version"))
	):
		frappe.throw(_("There is no Aerele stack {0} on this site.").format(escape_html(str(stack_id))))
	if not frappe.has_permission(store.STACK, "create", user=user):
		frappe.throw(_("You cannot make stacks on this site."), frappe.PermissionError)
	first_name = frappe.db.get_value("User", user, "first_name") or user.split("@", 1)[0]
	doc = frappe.new_doc(store.STACK)
	store.apply_values(
		doc,
		{
			"stack_name": f"{card.get('name') or parts[1]} ({first_name})"[: model.MAX_NAME],
			"description": card.get("description") or "",
			"principles": model.principles_of(stack),
			"tools": card.get("tools") or [],
			"needs": card.get("needs") or {},
			"settings": card.get("settings") or [],
			"skills": [
				{"name": s["name"], "description": s["description"], "body": s["body"]}
				for s in model.skills_of(stack)
			],
			"playbooks": [book for _path, book in model.playbooks_of(stack) if book],
		},
	)
	doc.forked_from = f"{card['id']}@{card['version']}"
	doc.flags.from_stack_store = True
	doc.insert()
	return doc


def upstream_version(forked_from) -> str | None:
	"""The newer Aerele version of the stack a site stack was copied from ("Aerele has 1.3.0"),
	or None. Nothing merges by itself (M-127)."""
	if not isinstance(forked_from, str) or "@" not in forked_from:
		return None
	stack_id, copied = forked_from.rsplit("@", 1)
	latest = model.card_of(aerele_stack(stack_id) or {}).get("version")
	newer = semver.parse(latest) and semver.parse(copied) and semver.parse(latest) > semver.parse(copied)
	return latest if newer else None
