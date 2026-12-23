"""One card, many records: a ``create_doc(docs=[...])`` card is created row by row.

The agent drafts every record in ONE card (``MAX_CARD_RECORDS``). The card stays
``Pending`` while the person works through it; each row is created on its own call
(``create_rows``), under the same checks as today's confirm (owner, row lock, close
fences, ``_dispatch`` as ``exec_user`` through ``dispatch_confirmed``), and no model call
runs between rows. The state of every row lives in ``row_state`` (a row with no entry is
waiting), written in the SAME transaction as the insert it records, so a double click or a
crash can neither create a row twice nor lose a created one.

The card ends exactly once, when no row can act any more: every row is created or left
out (auto), the person chooses "Leave them" (``finish_rows``), or another route retires
it (a newer proposal, Stop, archive: ``partial_settlement`` turns that into an Executed
card with the receipt of what was created). ``settle`` then delivers one receipt chip and
ONE continuation for the whole card, shaped like today's batch result (``created`` names)
plus ``failed`` and ``requested``.

A card is "rowwise" only when its sealed card says so (``card["rowwise"]``, stamped at park
while the column exists); older cards keep the all-or-nothing confirm."""

from __future__ import annotations

import json
import time
from contextlib import nullcontext

import frappe

from jarvis import agent_audit
from jarvis.chat.pending_actions import _seal
from jarvis.chat.pending_actions._execute import (
	_BUSY,
	_NOT_FOUND,
	_agents_paused,
	_cancel_unrun_safety_update,
	_discard_failed_dispatch,
	_dispatch,
	_fail_unrun,
	_preflight,
	_refusal,
	_result_ref,
	_write_agent,
	authorize,
	handled,
	outcome_of,
)
from jarvis.chat.pending_actions._settle import settle
from jarvis.chat.pending_actions._store import (
	DISCARDED,
	EXECUTED,
	FAILED,
	PA,
	PENDING,
	TERMINAL,
	_terminal_update,
	get_row,
	rowcount,
)
from jarvis.permissions import refuse_in_tool_dispatch
from jarvis.tools import _write_risk

COLUMN = "row_state"
CREATED, FAILED_ROW, REMOVED = "created", "failed", "removed"
_ERROR_CAP = 240
_ROW_CRASHED = "This record could not be created."
_NOT_ROWWISE = ("not_rowwise", "This card does not create its records one by one.")
_BAD_ROWS = ("bad_rows", "Those rows are not on this card.")
_PAUSED_CODE = "busy"


def ready() -> bool:
	"""The ``row_state`` column exists (False between a deploy and its migrate: a card then
	parks as before, all or nothing). Cached per request."""
	hit = getattr(frappe.local, "jarvis_pa_rows_ready", None)
	if hit is None:
		try:
			hit = bool(frappe.db.has_column(PA, COLUMN))
		except Exception:
			hit = False
		frappe.local.jarvis_pa_rows_ready = hit
	return hit


def _json(value, default=None):
	if isinstance(value, (dict, list)):
		return value
	if not value:
		return default
	try:
		return json.loads(value)
	except (TypeError, ValueError):
		return default


def card_of(row) -> dict:
	card = _json(row.get("card"), {})
	return card if isinstance(card, dict) else {}


def is_rowwise(row) -> bool:
	"""A chat ``create_doc`` card whose sealed card was stamped rowwise at park."""
	if not row or row.get("kind") != "chat" or row.get("tool") != "create_doc" or not ready():
		return False
	card = card_of(row)
	return card.get("kind") == "batch_create" and card.get("rowwise") is True


def load(row) -> dict:
	"""``{"rows": {"<index>": {...}}, "run": {...} | None}``: a row with no entry is waiting;
	``run`` is the card's background "Create all" (``_rows_run``), kept through every save so a
	row's write never drops it."""
	state = _json(row.get(COLUMN), {})
	rows = state.get("rows") if isinstance(state, dict) else None
	run = state.get("run") if isinstance(state, dict) else None
	cont = state.get("cont") if isinstance(state, dict) else None
	return {
		"rows": rows if isinstance(rows, dict) else {},
		"run": run if isinstance(run, dict) else None,
		"cont": cont if isinstance(cont, dict) else None,
	}


# A background run is live while its job beats: a worker that died or a job that was killed
# stops beating, and the card then reads as not running (Create all starts it again, and no
# row is made twice: a row is made under the card's lock and recorded with it).
RUN_STALE_S = 120
QUEUED_GRACE_S = 30
QUEUED_MAX_S = 1800


def job_id(name: str) -> str:
	return f"jarvis-rows-{name}"


def _job_queued(name: str) -> bool:
	try:
		from frappe.utils.background_jobs import is_job_enqueued

		return bool(is_job_enqueued(job_id(name)))
	except Exception:
		return False


def run_of(row, state: dict | None = None) -> dict | None:
	"""The card's background run while it is live, else None (no run, a card that is no longer
	Pending, or a run whose job stopped beating: see ``RUN_STALE_S``)."""
	run = (state or load(row)).get("run")
	if row.status != PENDING or not isinstance(run, dict):
		return None
	age = time.time() - float(run.get("hb") or 0)
	if run.get("state") == "running":
		return run if age <= RUN_STALE_S else None
	if age <= QUEUED_GRACE_S:
		return run
	return run if age <= QUEUED_MAX_S and _job_queued(row.name) else None


def run_view(row, state: dict | None = None) -> dict | None:
	"""``{"state": "queued" | "running" | "stopping", "total", "done", "failed"}`` or None."""
	run = run_of(row, state)
	if not run:
		return None
	return {
		"state": "stopping" if run.get("stop") else run.get("state") or "queued",
		"total": int(run.get("total") or 0),
		"done": int(run.get("done") or 0),
		"failed": int(run.get("failed") or 0),
	}


def total_of(row) -> int:
	count = card_of(row).get("count")
	return count if isinstance(count, int) and count > 0 else 0


def counts_of(row, state: dict | None = None) -> dict:
	state = state or load(row)
	total = total_of(row)
	made = [s for s in state["rows"].values() if s.get("s") == CREATED]
	failed = [s for s in state["rows"].values() if s.get("s") == FAILED_ROW]
	removed = [s for s in state["rows"].values() if s.get("s") == REMOVED]
	return {
		"total": total,
		"created": len(made),
		"failed": len(failed),
		"removed": len(removed),
		"waiting": max(0, total - len(made) - len(failed) - len(removed)),
	}


def _view(row, state: dict | None = None) -> dict:
	state = state or load(row)
	return {
		"rows": state["rows"],
		"counts": counts_of(row, state),
		"status": row.status,
		"run": run_view(row, state),
	}


def _save(name: str, state: dict) -> bool:
	"""Write the row states (the card's row is locked by the caller), only while Pending."""
	stored = {"rows": state["rows"]}
	if state.get("run"):
		stored["run"] = state["run"]
	if state.get("cont"):
		stored["cont"] = state["cont"]
	frappe.db.sql(
		"UPDATE `tabJarvis Pending Action` SET row_state=%(s)s, modified=%(now)s"
		" WHERE name=%(n)s AND status='Pending'",
		{"n": name, "s": _seal.canonical(stored), "now": frappe.utils.now_datetime()},
	)
	return rowcount() == 1


def _locked(name: str, *, wait: bool = False):
	"""The row under ``FOR UPDATE NOWAIT`` (None: someone else holds it); ``wait`` queues
	for the lock instead (a stop must reach a card whose job holds the lock between rows)."""
	try:
		return get_row(name, lock="update" if wait else "nowait"), True
	except (frappe.QueryTimeoutError, frappe.QueryDeadlockError):
		frappe.db.rollback()
		return None, False


def _error_text(result, crashed: bool) -> str:
	if crashed:
		return _ROW_CRASHED
	err = result.get("error") if isinstance(result, dict) else None
	message = str((err or {}).get("message") or "").strip() if isinstance(err, dict) else ""
	message = " ".join(message.split())
	return (message or _ROW_CRASHED)[:_ERROR_CAP]


def _end_run(row) -> None:
	"""A row that failed ends an approved skill run behind this card, as a failed card does
	(``_claim_and_run``)."""
	if row.kind == "chat" and not row.get("collaboration_binding"):
		from jarvis.chat import turn_message_binding

		turn_message_binding.end_skill_autorun_if_open(row.conversation, "card_failed")


def _create_one(row, call: dict, index: int, state: dict) -> dict:
	"""Create row ``index`` as ``exec_user`` and record the outcome. The row's lock is held
	on entry; a created row commits with its state. Returns the row's state entry."""
	current = state["rows"].get(str(index))
	if current and current.get("s") in (CREATED, REMOVED):
		return current  # idempotent: a double click never creates a record twice
	docs = (call.get("args") or {}).get("docs")
	item = docs[index] if isinstance(docs, list) and 0 <= index < len(docs) else None
	if not isinstance(item, dict) or not isinstance(item.get("values"), dict):
		entry = {"s": FAILED_ROW, "error": _ROW_CRASHED}
		state["rows"][str(index)] = entry
		_save(row.name, state)
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- persist the row's state
		return entry
	args = {"doctype": item.get("doctype"), "values": item["values"]}
	# A card that was only partly dry-run (``checked``) never showed these rows to the sandbox,
	# which is what refuses a save that runs DDL: so each row runs behind the same no-commit
	# fence an uncarded write gets (the per-row commit below is outside it).
	fence = _write_risk.no_commit_fence() if card_of(row).get("checked") else nullcontext()
	with agent_audit.agent_scope(_write_agent(row)), fence:
		result, _interfered, crash_tb = _dispatch(row, args)
	from jarvis import api

	ok = not crash_tb and api.envelope_ok("create_doc", result)
	if ok:
		doctype, name = _result_ref(args, result)
		entry = {"s": CREATED, "doctype": doctype or args["doctype"], "name": name}
		state["rows"][str(index)] = entry
		_save(row.name, state)
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- the record and its state land together
		return entry
	_discard_failed_dispatch(row, args, crash_tb, result=result)
	_end_run(row)
	entry = {"s": FAILED_ROW, "error": _error_text(result, bool(crash_tb))}
	# The rollback let go of the lock: take it again to write the failed row's state.
	fresh = get_row(row.name, lock="update")
	if fresh and fresh.status == PENDING:
		merged = load(fresh)
		merged["rows"][str(index)] = entry
		_save(row.name, merged)
		state["rows"] = merged["rows"]
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- persist the failed row's state
	return entry


def _open_row(name: str, approver: str, conversation: str | None, arm=None, *, wait: bool = False):
	"""Steps every row call shares. Returns ``(row, adopt, None)`` with the row LOCKED, or
	``(None, None, refusal)``. The lock is released by the caller's commit."""
	name = str(name or "").strip()
	allowed, adopt = authorize(get_row(name) if name else None, approver, "chat", conversation)
	if not allowed:
		return None, None, _refusal(*_NOT_FOUND)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- end the snapshot before the lock
	row, got = _locked(name, wait=wait)
	if not got:
		return None, None, _refusal(*_BUSY)
	if not row:
		return None, None, _refusal(*_NOT_FOUND)
	if row.status != PENDING:
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- persist before settle
		if row.status in TERMINAL and not row.settled:
			settle(name)
		return None, None, handled(row)
	if not is_rowwise(row):
		frappe.db.rollback()
		return None, None, _refusal(*_NOT_ROWWISE)
	refusal = _still_allowed(row, approver, arm)
	if refusal:
		return None, None, refusal
	return row, adopt, None


def _still_allowed(row, approver: str, arm=None) -> dict | None:
	"""The checks a row call makes under the card's lock, before anything is made: the close
	fences, the preflight (an armed run, the identity) and the agents-paused switch. Repeated
	for every later row of one call, so a close, a pause or a disabled user that lands between
	two rows stops the rest (they stay waiting). A refusal has released the lock, except a
	closed card, which is ended with what it made."""
	from jarvis.chat.agent_closure import confirmation_is_current

	if not confirmation_is_current(row, lock=True):
		return _cancel_unrun_safety_update(row, approver)
	refused = _preflight(row, approver, arm)
	if refused:
		frappe.db.rollback()
		return refused
	if _write_agent(row) and _agents_paused():
		frappe.db.rollback()
		return _refusal(
			_PAUSED_CODE,
			"All agents are paused on this site. Ask your Jarvis admin to turn them back on, then try again.",
		)
	return None


def _indexes(row, rows) -> list[int] | None:
	"""``rows`` as sorted, distinct row numbers on this card, or None when one is not."""
	total = total_of(row)
	out = set()
	for value in rows if isinstance(rows, list) else []:
		if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value < total:
			return None
		out.add(value)
	return sorted(out)


def _reply(row, state: dict, **extra) -> dict:
	return {"ok": True, "data": {**_view(row, state), **extra}}


def create_rows(
	name: str,
	rows,
	*,
	conversation: str | None = None,
	finish: str = "auto",
	defer: bool = False,
	batch_id: str | None = None,
	arm=None,
) -> dict:
	"""Create each listed row (``None``: every row still waiting or failed) as its own
	transaction. ``finish``: ``auto`` ends the card when no row is left waiting or failed,
	``always`` ends it after this call (the whole-card confirm of the typed and
	approve-and-run paths)."""
	from jarvis._session import authenticated_user

	refuse_in_tool_dispatch()
	approver = authenticated_user()
	if not approver or approver == "Guest":
		raise frappe.PermissionError("authentication required")
	row, adopt, refusal = _open_row(name, approver, conversation, arm)
	if refusal:
		return refusal
	call = None
	try:
		call = _seal.unseal_call(row)
	except _seal.SealError as e:
		return _fail_unrun(row, approver, e.reason_code, e.binding, batch_id=batch_id, defer=defer)
	if rows is None:
		state = load(row)
		wanted = [
			i
			for i in range(total_of(row))
			if state["rows"].get(str(i), {}).get("s") not in (CREATED, REMOVED)
		]
	else:
		wanted = _indexes(row, rows)
		if wanted is None:
			frappe.db.rollback()
			return _refusal(*_BAD_ROWS)
	touched = {}
	for position, index in enumerate(wanted):
		if position:
			# The previous row's commit let go of the lock: take it again, and stop if the card
			# moved on (another route ended it) while this call was working.
			row, got = _locked(name)
			if not got or not row or row.status != PENDING:
				break
			# a close, a pause or a disabled user between two rows: the rest stay waiting
			refusal = _still_allowed(row, approver, arm)
			if refusal:
				fresh = get_row(name) or row
				out = {**refusal, **_view(fresh)}
				if fresh.status != PENDING:
					# a close ended the card with what it made: say what it is now, not "Cancelled"
					out["pa_status"] = fresh.status
				return out
		state = load(row)
		touched[index] = _create_one(row, call, index, state)
	row = get_row(name) or row
	if row.status == PENDING:
		row, got = _locked(name)
		if not got or not row:
			return _refusal(*_BUSY)
	state = load(row)
	counts = counts_of(row, state)
	finished = row.status == PENDING and (
		finish == "always" or (counts["waiting"] == 0 and counts["failed"] == 0)
	)
	if finished:
		out = _finish(row, approver, state, adopt=adopt, defer=defer, batch_id=batch_id)
		data = out.get("data") or {}
		clean = out.get("pa_status") == EXECUTED and not data.get("failed") and not data.get("not_created")
		if arm and clean:
			# "Approve & run" opens the run only for a card that made every row it was asked to
			# make; a failed row or one left uncreated ends the run, as a failed card does.
			try:
				arm.apply(row)
			except Exception:
				frappe.db.rollback()
				frappe.log_error(title="jarvis.pending_action.arm_failed", message=frappe.get_traceback())
				frappe.db.commit()  # nosemgrep: frappe-manual-commit -- keep the error log
		return out
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- release the row lock
	return _reply(row, state, touched={str(i): e for i, e in touched.items()})


def mark_rows(name: str, rows, state_to: str, *, conversation: str | None = None) -> dict:
	"""Leave rows out (``removed``) or take them back (``waiting``). A created row stays."""
	from jarvis._session import authenticated_user

	refuse_in_tool_dispatch()
	approver = authenticated_user()
	if not approver or approver == "Guest":
		raise frappe.PermissionError("authentication required")
	if state_to not in (REMOVED, "waiting"):
		return _refusal(*_BAD_ROWS)
	row, adopt, refusal = _open_row(name, approver, conversation)
	if refusal:
		return refusal
	wanted = _indexes(row, rows)
	if wanted is None:
		frappe.db.rollback()
		return _refusal(*_BAD_ROWS)
	state = load(row)
	for index in wanted:
		current = state["rows"].get(str(index), {}).get("s")
		if current == CREATED:
			continue
		if state_to == REMOVED:
			state["rows"][str(index)] = {"s": REMOVED}
		elif current == REMOVED:
			state["rows"].pop(str(index), None)
	_save(name, state)
	counts = counts_of(row, state)
	if counts["waiting"] == 0 and counts["failed"] == 0 and counts["total"]:
		# Nothing is left to do: leaving the last waiting row out ends the card.
		return _finish(row, approver, state, adopt=adopt)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- persist the states
	return _reply(row, state)


def finish_rows(name: str, *, conversation: str | None = None) -> dict:
	""" "Leave them": end the card with what was created (the rest, failed or waiting, is not
	made). One receipt and one continuation for the whole card."""
	from jarvis._session import authenticated_user

	refuse_in_tool_dispatch()
	approver = authenticated_user()
	if not approver or approver == "Guest":
		raise frappe.PermissionError("authentication required")
	row, adopt, refusal = _open_row(name, approver, conversation)
	if refusal:
		return refusal
	return _finish(row, approver, load(row), adopt=adopt)


def rows_view(name: str, *, conversation: str | None = None) -> dict:
	"""The states of a card's rows, for a reload (read only)."""
	from jarvis._session import authenticated_user

	refuse_in_tool_dispatch()
	approver = authenticated_user()
	if not approver or approver == "Guest":
		raise frappe.PermissionError("authentication required")
	name = str(name or "").strip()
	row = get_row(name) if name else None
	allowed, _adopt = authorize(row, approver, "chat", conversation)
	if not allowed or not row or not is_rowwise(row):
		return _refusal(*_NOT_FOUND)
	if row.status in TERMINAL:
		return ended_reply(row)
	return _reply(row, load(row))


def rows_preview(name: str, rows, *, conversation: str | None = None) -> dict:
	"""What the asked rows will be once saved (``_rows_preview``), under the same check as
	``rows_view``. Read only: every trial is rolled back."""
	from jarvis._session import authenticated_user
	from jarvis.chat.pending_actions import _rows_preview

	refuse_in_tool_dispatch()
	approver = authenticated_user()
	if not approver or approver == "Guest":
		raise frappe.PermissionError("authentication required")
	name = str(name or "").strip()
	row = get_row(name) if name else None
	allowed, _adopt = authorize(row, approver, "chat", conversation)
	if not allowed or not row or not is_rowwise(row):
		return _refusal(*_NOT_FOUND)
	try:
		views = _rows_preview.preview(row, rows, approver)
	except _seal.SealError:
		return _refusal(*_NOT_FOUND)
	return _refusal(*_BAD_ROWS) if views is None else {"ok": True, "data": {"previews": views}}


def remember_continuation(name: str, cont: dict | None) -> None:
	"""Keep the queued-chip details of the continuation a background run's last row sent, on the
	ended card, so the poll that finds the card ended can hand them to the page as a confirm's
	reply would. The one write to a card that is no longer Pending."""
	if not cont or not cont.get("queued"):
		return
	row = get_row(name)
	if not row or not row.get(COLUMN):
		return
	state = load(row)
	state["cont"] = {
		k: cont.get(k) for k in ("queued", "queued_position", "run_id", "message_id") if k in cont
	}
	frappe.db.sql(
		"UPDATE `tabJarvis Pending Action` SET row_state=%(s)s WHERE name=%(n)s",
		{"n": name, "s": _seal.canonical({"rows": state["rows"], "cont": state["cont"]})},
	)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- persist the chip details after the card ended


def ended_reply(row) -> dict:
	"""What the reply that ended the card said, rebuilt from the card's stored row states: the
	receipt data, ``pa_status`` / ``outcome`` / ``reason_code``, the rows and counts, and the
	queued continuation's chip details. A background run ends the card with no reply to carry
	this, so ``rows_state`` answers with it for as long as the owner asks (a reload, another tab)."""
	state = load(row)
	result, _status, _code = _result_of(row, state)
	out = dict(result)
	out.update(
		reason_code=row.reason_code or None,
		pa_status=row.status,
		outcome=outcome_of(row.status, row.reason_code, "create_doc"),
		rows=state["rows"],
		counts=counts_of(row, state),
		run=None,
	)
	cont = state.get("cont")
	if cont and out.get("ok"):
		out.update(
			queued=True,
			queued_position=cont.get("queued_position"),
			run_id=cont.get("run_id"),
			message_id=cont.get("message_id"),
		)
	return out


def _result_of(row, state: dict) -> tuple[dict, str, str | None]:
	"""``(result, status, reason_code)`` for ending the card now, shaped like a batch
	create's result (``data.created``) plus what a person needs about the rest."""
	rows = state["rows"]
	docs = card_of(row).get("records")
	created, failed, left_out = [], [], []
	for key in sorted(rows, key=int):
		entry = rows[key]
		label = ""
		if isinstance(docs, list) and int(key) < len(docs) and isinstance(docs[int(key)], dict):
			label = str(docs[int(key)].get("title") or "")
		if entry.get("s") == CREATED:
			created.append({"doctype": entry.get("doctype"), "name": entry.get("name")})
		elif entry.get("s") == REMOVED:
			left_out.append(label or f"row {int(key) + 1}")
		elif entry.get("s") == FAILED_ROW:
			failed.append({"index": int(key), "title": label, "error": entry.get("error") or ""})
	requested = max(0, total_of(row) - len(left_out))
	if created:
		data = {
			"created": created,
			"notes": [],
			"count": len(created),
			"requested": requested,
			"failed": failed,
			"left_out": left_out,
			"not_created": max(0, requested - len(created) - len(failed)),
		}
		return {"ok": True, "data": data}, EXECUTED, None
	if failed:
		message = f"none of the {requested} records were created"
		error = {"type": "InvalidArgumentError", "message": message, "detail": failed[0]["error"]}
		return {"ok": False, "error": error}, FAILED, "failed"
	return {"ok": True}, DISCARDED, "discarded"


def _finish(row, approver: str, state: dict, *, adopt=None, defer: bool = False, batch_id=None) -> dict:
	"""End the (locked, Pending) card exactly once, then settle it."""
	name = row.name
	result, status, code = _result_of(row, state)
	outcome = None
	cols = {"decided_by": approver}
	if batch_id:
		cols["batch_id"] = batch_id
	if adopt:
		cols["adopted_conversation"] = adopt
	if status != DISCARDED:
		from jarvis.chat.pending_actions._settle import outcome_for

		outcome = outcome_for(status, code, "create_doc")
		made = (result.get("data") or {}).get("created") or []
		if made:
			cols["result_doctype"] = made[0].get("doctype") or ""
			cols["result_name"] = made[0].get("name") or ""
		if status == FAILED:
			result = api_failure(result, name)
		cols["sealed_settlement"] = _seal.seal_settlement(name, {"result": result, "outcome": outcome})
	state["run"] = None  # the card ends: nothing is running behind it any more
	_save(name, state)
	if status == FAILED or (result.get("data") or {}).get("failed"):
		_end_run(row)
	done = _terminal_update(name, [PENDING], status, reason_code=code, **cols)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- persist before settle
	if done and not defer:
		settle(name)
	final = get_row(name)
	response = dict(result)
	response.update(
		reason_code=(final.reason_code if final else code) or None,
		pa_status=final.status if final else status,
		outcome=outcome_of(final.status, final.reason_code, "create_doc") if final else outcome,
		rows=state["rows"],
		counts=counts_of(row, state),
		run=None,
	)
	return response


def api_failure(result: dict, name: str) -> dict:
	from jarvis.chat.pending_actions._settle import with_reference

	return with_reference(result, name)


def partial_settlement(name: str) -> dict | None:
	"""For ``_terminal_update``: a card another route is retiring (a newer proposal, Stop,
	archive, a discard) that already made records ends Executed, with the receipt of what
	was made, instead of a status that says nothing was done. None when it made none."""
	if not ready():
		return None
	row = get_row(name)
	if not row or not row.get(COLUMN) or not is_rowwise(row):
		return None
	result, status, _code = _result_of(row, load(row))
	if status != EXECUTED:
		return None
	made = result["data"]["created"]
	from jarvis.chat.pending_actions._settle import outcome_for

	return {
		"result_doctype": made[0].get("doctype") or "",
		"result_name": made[0].get("name") or "",
		"sealed_settlement": _seal.seal_settlement(
			name, {"result": result, "outcome": outcome_for(EXECUTED, None, "create_doc")}
		),
	}
