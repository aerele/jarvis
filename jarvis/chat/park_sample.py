"""A big one-card create is dry-run in part at park.

``create_doc(docs=[...])`` of up to ``MAX_CARD_RECORDS`` records parks ONE card whose rows are created one by
one (``pending_actions._rows``). The dry run at park saves every doc in one sandbox
transaction: 200 invoices took 36 s, past the plugin's 30 s tool timeout, and the series lock
blocked other users' saves the whole time. So the dry run covers the first
``DRY_RUN_RECORDS`` docs; each later row is checked when it is created, and the card says how
many were checked.

What still runs on EVERY doc before the card parks (by the caller):

* the cheap per-doc argument checks and the create permission (``create_doc.validate_batch``);
* the write-risk decision and the money cap, which read the arguments of every doc
(``_write_risk.check``, ``chat_money_cap.lines``).

What only the dry run shows is a refusal the ORM guard raises while saving (and a hook's own
failure). For that, one doc of every doctype the sample did not cover is tried too, on its own
(``probe``): a refusal found there stops the park, any other failure of that one doc is left
to its row (it may link to a doc the sample did not create)."""

from __future__ import annotations

import frappe

from jarvis.tools._bulk import DRY_RUN_RECORDS


def sample_size(args, conversation: str | None, shared) -> int | None:
	"""How many docs to dry-run for this park, or None for the full dry run: only a card that
	will be confirmed row by row (a pending-action card of an ordinary chat) is sampled; a
	legacy token, a Telegram session, a shared chat and a database without the ``row_state``
	column confirm all or nothing, so their dry run stays whole."""
	docs = args.get("docs") if isinstance(args, dict) else None
	if not isinstance(docs, list) or len(docs) <= DRY_RUN_RECORDS or shared:
		return None
	from jarvis.agents import telegram_cards
	from jarvis.chat import pending_confirm
	from jarvis.chat.pending_actions import _rows

	if not (conversation and _rows.ready() and pending_confirm.pa_minting(conversation)):
		return None
	if telegram_cards.session_parts() is not None:
		return None
	return DRY_RUN_RECORDS


def probe_indexes(docs: list, sampled: int) -> list[int]:
	"""The first doc of every doctype that is not among the first ``sampled`` docs."""
	seen = {d.get("doctype") for d in docs[:sampled] if isinstance(d, dict)}
	out = []
	for index in range(sampled, len(docs)):
		doctype = docs[index].get("doctype") if isinstance(docs[index], dict) else None
		if doctype not in seen:
			seen.add(doctype)
			out.append(index)
	return out


def probe(docs: list, sampled: int, run_preview) -> None:
	"""Try one doc of each doctype the sample missed, in its own sandbox. A write refusal (or
	a lost sandbox) is raised, as the full dry run would have raised it; any other failure of a
	probed doc is dropped (it is judged again, with its own values and links, when its row is
	created)."""
	from jarvis.exceptions import JarvisError, PreviewSandboxLost, WriteRefusedError
	from jarvis.tools import _write_risk

	for index in probe_indexes(docs, sampled):
		item = docs[index]
		try:
			run_preview("create_doc", {"doctype": item["doctype"], "values": item["values"]})
		except (WriteRefusedError, PreviewSandboxLost):
			raise
		except (
			JarvisError,
			frappe.PermissionError,
			frappe.ValidationError,
			frappe.DuplicateEntryError,
		) as e:
			if _write_risk.is_implicit_commit(e):
				# The probed save reached DDL: a structure change must never park, as in the
				# full dry run (``_preview_error`` maps it the same way).
				raise _write_risk.structure_refusal(item.get("doctype") or "") from e
			frappe.clear_messages()


def mark(preview: dict, checked: int, total: int) -> dict:
	"""Say on the dry run's result that only ``checked`` of ``total`` docs were tried: in
	``would`` (the card reads it) and in the note the agent reads, which must not claim more."""
	would = preview.get("would")
	if isinstance(would, dict):
		would["checked"] = checked
		would["requested"] = total
	preview["checked"] = checked
	preview["note"] = (
		f"Trial run of the first {checked} of {total} records: those were checked and every database "
		f"write was rolled back. The other {total - checked} were NOT trial-run; each is checked when "
		"it is created, so some may still fail and the person decides what to do with those. "
		"Nothing is saved until the person confirms."
	)
	return preview
