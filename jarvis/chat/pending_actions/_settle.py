"""Settlement: deliver a terminal row's outcome exactly once (§4.5).

Settle is idempotent: the chat receipt flips in place (keyed on the PA name), the
continuation fires behind the ``settled`` compare-and-set, and both envelopes are
NULLed afterwards. A row that keeps failing is quarantined for an operator."""

from __future__ import annotations

import frappe

from jarvis.chat.pending_actions import _seal
from jarvis.chat.pending_actions._store import (
	CANCELLED,
	CONV,
	DISCARDED,
	EXECUTED,
	FAILED,
	SUPERSEDED,
	TERMINAL,
	bump_settle_attempts,
	claim_settled,
	get_row,
	null_sealed,
)

MAX_SETTLE_ATTEMPTS = 5
# frappe.flags key set by the reconciler around its settles: a settle that is not the
# confirming request's own (or a retry of a failed one, ``settle_attempts``) is LATE,
# and a late failure is never offered a correction (R2-3).
LATE_SETTLE_FLAG = "jarvis_pa_late_settle"
# Failures of these may still have reached the outside world: the chip says
# "unknown" instead of "nothing changed" (presentation only; the code stays).
MAY_HAVE_EXTERNAL_EFFECT = frozenset({"call_connector", "run_method", "send_whatsapp"})

# Per-kind continuation, as a dotted path resolved at call time: a bare cron then
# settles with the same wiring as a request (no import-order dependency). The
# callable is ``fn(conversation: str | None, items: list[dict]) -> None`` and MUST
# call ``_store.claim_settled(names)`` inside the transaction that commits its
# effect (D5), acting only for the names it returns. ``None`` = settle marks the
# rows settled itself.
CONTINUATIONS: dict[str, str | None] = {
	"chat": "jarvis.chat.actions_api.on_chat_settled",
	"file_box_held": "jarvis.chat.held_writes.on_settled",
	"file_box_sheet": "jarvis.chat.held_sheet_seal.on_settled",
	"whatsapp_draft": "jarvis.whatsapp.assistant.decide.on_settled",
}

_CHIP_BY_STATUS = {
	EXECUTED: "confirmed",
	DISCARDED: "discarded",
	SUPERSEDED: "superseded",
	CANCELLED: "cancelled",
}


def outcome_for(status: str, reason_code: str | None, tool: str | None) -> str:
	"""The chip (``action_outcome``) for a terminal row (§4.5 outcome table)."""
	if status == FAILED:
		if reason_code == "interrupted":
			return "unknown"
		if reason_code == "partial":
			return "partial"
		if reason_code == "not_sent":
			return "failed"
		if reason_code == "failed" and tool in MAY_HAVE_EXTERNAL_EFFECT:
			return "unknown"
		return "failed"
	if status == CANCELLED and reason_code == "expired":
		return "expired"
	return _CHIP_BY_STATUS.get(status, "failed")


def with_reference(result, name: str) -> dict:
	"""A failed result carrying ``error.reference``: the confirmation's own id, which the
	failed card, its chip and the Approval Board show for support (R2-3 default, never
	a new Error Log row). The continuation reads only ``message`` / ``detail``, so it
	never reaches the assistant. An envelope that dispatched but failed inside (a
	connector's own failure: outer ok, inner ok false) carries it as ``reference``
	instead, beside its data, so its outer ``ok`` is not given an ``error``."""
	if isinstance(result, dict) and result.get("ok"):
		return {**result, "reference": name}
	out = dict(result) if isinstance(result, dict) else {"ok": False}
	err = out.get("error") if isinstance(out.get("error"), dict) else {}
	out["error"] = {**err, "reference": name}
	return out


def _item(row) -> dict:
	"""What a continuation needs; args/result come from the seals (``{}`` / ``None``
	when a seal can't be opened: a tampered or unverifiable row)."""
	try:
		call = _seal.unseal_call(row)
	except _seal.SealError:
		call = {}
	try:
		settlement = _seal.unseal_settlement(row) or {}
	except _seal.SealError:
		settlement = {}
	# A draft card saved with edited values ran those, not the card's: its settlement
	# carries the call that ran (``approvals_api._edit_created`` / ``_edit_failed``).
	ran = settlement.get("args") if row.get("edited") else None
	item = {
		"name": row.name,
		"kind": row.kind,
		"tool": row.tool,
		"args": ran if isinstance(ran, dict) else call.get("args") or {},
		"result": settlement.get("result"),
		"status": row.status,
		"reason_code": row.reason_code or "",
		"outcome": outcome_for(row.status, row.reason_code, row.tool),
		"conversation": _delivery_conversation(row),
		"owner_user": row.owner_user,
		"exec_user": row.exec_user,
		"decided_by": row.decided_by,
		"result_doctype": row.result_doctype,
		"result_name": row.result_name,
		"batch_id": row.batch_id,
		"corrects": row.get("corrects") or "",
		"draft": _draft_of(row),
		"late": bool(frappe.flags.get(LATE_SETTLE_FLAG) or row.settle_attempts),
	}
	if row.get("collaboration_binding"):
		item.update(actor=row.actor, collaboration_binding=row.collaboration_binding, run_id=row.run_id)
	return item


def _draft_of(row) -> dict | None:
	"""The ``draft`` payload of the row's own stored card (a tool-driven draft card), or
	None. A plain read of the row already in hand: no query, no lock."""
	try:
		card = _seal._parsed(row.get("card"))
	except ValueError:
		return None
	draft = card.get("draft") if isinstance(card, dict) else None
	return draft if isinstance(draft, dict) else None


def _delivery_conversation(row) -> str | None:
	conv = row.conversation or row.adopted_conversation
	return conv if conv and frappe.db.exists(CONV, conv) else None


def _deliver(item: dict) -> None:
	"""The chat receipt chip + the "change saved" push. Held rows have no chip."""
	conv = item["conversation"]
	if item["kind"] != "chat" or not conv:
		return
	from jarvis import api

	if item.get("collaboration_binding"):
		from jarvis.chat.collaboration_continuations import deliver

		deliver(item)
		return

	# A legacy sweep may have mislabelled an executing card; its real outcome wins.
	# Supersede flipped its own chip in park's transaction: re-flip it so the chip
	# publishes live (the dedupe-insert fallback never publishes).
	if item["status"] in (EXECUTED, FAILED):
		overwrite = ("cancelled", "superseded")
	elif item["status"] == SUPERSEDED:
		overwrite = ("superseded",)
	else:
		overwrite = ()
	# A failed chip shows its reference, also for a failure that never dispatched
	# (seal, stale, interrupted) and so has no stored result.
	result = with_reference(item["result"], item["name"]) if item["status"] == FAILED else item["result"]
	result = _with_next_step(item, result)
	# The decided row keeps no card: leave it a marker that this one was a draft card, so the
	# apps word its receipt as a draft's (``draft_card.decided_mark`` reads it back).
	from jarvis.chat import draft_card

	result = draft_card.with_receipt_mark(result, item.get("draft"), item["reason_code"])
	api.persist_tool_receipt(
		conv,
		item["tool"] or "",
		item["args"],
		result,
		action_outcome=item["outcome"],
		flip_token=item["name"],
		overwrite_outcomes=overwrite,
	)
	if item["status"] == EXECUTED:
		from jarvis.chat import admission

		admission.publish_action_confirmed(conv)


def _with_next_step(item: dict, result):
	"""A draft card's create that ran gets its next step (Submit, or a workflow action)
	on its receipt, the one place the desktop reads it from (``data.suggested_next``).
	Worked out as the owner: a reconciler settle runs as Administrator. Never for an
	update, a card that is not a draft, or with the draft flag off; a hint never fails
	the settle."""
	data = result.get("data") if isinstance(result, dict) else None
	if not (
		item["status"] == EXECUTED
		and item["tool"] == "create_doc"
		and isinstance(item.get("draft"), dict)
		and isinstance(data, dict)
		and item.get("result_doctype")
		and item.get("result_name")
	):
		return result
	try:
		from jarvis._session import impersonate
		from jarvis.chat import draft_card
		from jarvis.chat.actions_api import _suggest_next_safe

		if not draft_card.enabled():
			return result
		with impersonate(item["owner_user"]):
			step = _suggest_next_safe(item["result_doctype"], item["result_name"])
	except Exception:
		frappe.log_error(title="jarvis.pending_action.next_step_failed", message=frappe.get_traceback())
		return result
	return {**result, "data": {**data, "suggested_next": step}} if step else result


def _announce(item: dict) -> None:
	"""Tell the owner (and a different approver) the lane and badge changed. Best-effort."""
	from jarvis.chat import events

	for user in sorted({item["owner_user"], item["decided_by"]} - {None, ""}):
		try:
			events.publish_to_user(
				user,
				{
					"kind": "action:settled",
					"name": item["name"],
					"action_kind": item["kind"],
					"status": item["status"],
					"conversation_id": item["conversation"] or "",
				},
			)
		except Exception:
			pass


def _continue(kind: str, conversation: str | None, items: list[dict]) -> None:
	if any(item.get("collaboration_binding") for item in items):
		from jarvis.chat.collaboration_continuations import on_settled

		on_settled(conversation, items)
		# Persist claimed shared continuations before the outer settlement step returns.
		frappe.db.commit()  # nosemgrep: frappe-manual-commit
		return
	path = CONTINUATIONS.get(kind)
	if path:
		frappe.get_attr(path)(conversation, items)
	else:
		claim_settled([i["name"] for i in items])
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- persist settle step


def _begin(row, force: bool) -> bool:
	"""Count an attempt (committed first, so a crash still counts). False once the
	row is quarantined; the first refusal logs it."""
	if not force and (row.settle_attempts or 0) >= MAX_SETTLE_ATTEMPTS:
		if (row.settle_attempts or 0) == MAX_SETTLE_ATTEMPTS:
			bump_settle_attempts(row.name)
			frappe.log_error(
				title="jarvis.pending_action.settle_quarantined",
				message=f"{row.name}: settle failed {MAX_SETTLE_ATTEMPTS} times; use operator_settle.",
			)
			frappe.db.commit()  # nosemgrep: frappe-manual-commit -- persist quarantine log
		return False
	bump_settle_attempts(row.name)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- persist attempt count
	return True


def _settleable(row) -> bool:
	return bool(row) and not row.settled and row.status in TERMINAL


def settle(name: str, *, force: bool = False) -> bool:
	"""Deliver ``name``'s outcome (receipt, push, continuation), then drop its seals.
	True when this call settled it."""
	row = get_row(name)
	if not _settleable(row) or not _begin(row, force):
		return False
	try:
		item = _item(row)
		_deliver(item)
		_continue(row.kind, item["conversation"], [item])
		null_sealed([name])
		frappe.db.commit()
	except Exception:
		frappe.db.rollback()
		frappe.log_error(title="jarvis.pending_action.settle_failed", message=frappe.get_traceback())
		frappe.db.commit()
		return False
	done = bool(frappe.db.get_value("Jarvis Pending Action", name, "settled"))
	if done:
		_announce(item)
	return done


def settle_batch(batch_id: str) -> int:
	"""Settle a typed batch: one receipt per row, ONE continuation per conversation."""
	if not batch_id:
		return 0
	names = frappe.db.sql_list(
		"SELECT name FROM `tabJarvis Pending Action` WHERE batch_id=%(b)s AND settled=0 ORDER BY decided_at, name",
		{"b": batch_id},
	)
	groups: dict[tuple, list[dict]] = {}
	for name in names:
		row = get_row(name)
		if not _settleable(row) or not _begin(row, False):
			continue
		try:
			item = _item(row)
			_deliver(item)
		except Exception:
			frappe.db.rollback()
			frappe.log_error(title="jarvis.pending_action.settle_failed", message=frappe.get_traceback())
			frappe.db.commit()
			continue
		groups.setdefault((row.kind, item["conversation"]), []).append(item)
	settled = 0
	for (kind, conv), items in groups.items():
		try:
			_continue(kind, conv, items)
			null_sealed([i["name"] for i in items])
			frappe.db.commit()
			settled += len(items)
			for item in items:
				_announce(item)
		except Exception:
			frappe.db.rollback()
			frappe.log_error(title="jarvis.pending_action.settle_failed", message=frappe.get_traceback())
			frappe.db.commit()
	return settled
