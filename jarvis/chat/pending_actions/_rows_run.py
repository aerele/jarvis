"""One card, many records: "Create all" as one background job.

A card of more rows than ``BACKGROUND_ROWS_OVER`` is not created inside the click's request
(200 invoices take about 0.5 s each: far past a web timeout). ``start_rows`` checks the card
as ``create_rows`` does, records the run on the card's own ``row_state`` (``run``) and queues
ONE job on the ``long`` queue; the job then creates the rows one at a time through
``_rows.create_rows`` itself, so every row gets the checks, the lock, the savepoint and the
commit-with-state of a click on one row. There is no second copy of the create logic.

* Identity: the approver is stored in the run. The job switches to that user itself and does not
  trust whoever the queue stamped on it (a worker's session user is not the approver).
* One job per card: a live run answers a second click with the card as it is. A run is live
  while its job beats (``_rows.run_of``); a dead one reads as not running and Create all can
  start it again. The old job, if it wakes, finds another run's id on the card and stops.
* Stop: ``stop_rows`` sets a flag the job reads between rows; the rest stay waiting.
* The card ends exactly as after clicks: when no row is left waiting or failed, ``_finish``
  settles it, and ``settle`` delivers the one receipt and the one continuation (a settle needs
  no HTTP reply: ``on_chat_settled`` queues the agent's turn as the card's owner)."""

from __future__ import annotations

import time

import frappe

from jarvis.chat.pending_actions import _rows
from jarvis.chat.pending_actions._execute import (
	_BUSY,
	_NOT_FOUND,
	_refusal,
	authorize,
	handled,
)
from jarvis.chat.pending_actions._store import PENDING, TERMINAL, get_row
from jarvis.permissions import refuse_in_tool_dispatch

JOB = "jarvis.chat.pending_actions._rows_run.run_job"
QUEUE = "long"
# 200 heavy records at up to ~10 s each, with room to spare (measured: about 0.5 s a record).
JOB_TIMEOUT_S = 2400
_UNAVAILABLE = (
	"unavailable",
	"The records could not be started. Nothing was created; try again in a moment.",
)
_BUSY_TRIES = 20
_BUSY_WAIT_S = 0.5


def _approver() -> str:
	from jarvis._session import authenticated_user

	refuse_in_tool_dispatch()
	approver = authenticated_user()
	if not approver or approver == "Guest":
		raise frappe.PermissionError("authentication required")
	return approver


def _todo(row, state: dict, rows) -> list[int] | None:
	"""The rows a run covers: ``rows`` (None: every row), less those already made or left out.
	None when ``rows`` names a row that is not on the card."""
	if rows is None:
		wanted = list(range(_rows.total_of(row)))
	else:
		wanted = _rows._indexes(row, rows)
		if wanted is None:
			return None
	return [i for i in wanted if state["rows"].get(str(i), {}).get("s") not in (_rows.CREATED, _rows.REMOVED)]


def start_rows(name: str, rows, *, conversation: str | None = None) -> dict:
	"""Start the background run (``rows`` None: every row still waiting or failed). A live run
	answers with the card as it is: a second click starts nothing."""
	approver = _approver()
	row, _adopt, refusal = _rows._open_row(name, approver, conversation)
	if refusal:
		return refusal
	state = _rows.load(row)
	if _rows.run_of(row, state):
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- release the row lock
		return _rows._reply(row, state)
	todo = _todo(row, state, rows)
	if todo is None:
		frappe.db.rollback()
		return _refusal(*_rows._BAD_ROWS)
	if not todo:
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- release the row lock
		return _rows._reply(row, state)
	nonce = frappe.generate_hash(length=16)
	state["run"] = {
		"nonce": nonce,
		"by": approver,
		"conv": (conversation or "").strip() or None,
		"state": "queued",
		"todo": todo,
		"total": len(todo),
		"done": 0,
		"failed": 0,
		"hb": time.time(),
	}
	if not _rows._save(row.name, state):
		frappe.db.rollback()
		return _refusal(*_BUSY)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- the run is on the card before the job can read it
	if not _enqueue(row.name, nonce):
		_drop_run(row.name, nonce)
		return _refusal(*_UNAVAILABLE)
	return _rows._reply(row, state)


def _enqueue(name: str, nonce: str) -> bool:
	"""Queue the card's one job. A job of this card that still reads queued or started is
	deduplicated away; when the run was dead that is a job the queue has not cleaned up yet, so
	it is forgotten once and the job queued again."""
	options = {
		"queue": QUEUE,
		"timeout": JOB_TIMEOUT_S,
		"job_id": _rows.job_id(name),
		"deduplicate": True,
		"name": name,
		"nonce": nonce,
	}
	try:
		if frappe.enqueue(JOB, **options) is not None:
			return True
		_forget_job(name)
		return frappe.enqueue(JOB, **options) is not None
	except Exception:
		frappe.log_error(title="jarvis.pending_action.rows_enqueue_failed", message=frappe.get_traceback())
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- keep the error log
		return False


def _forget_job(name: str) -> None:
	try:
		from frappe.utils.background_jobs import get_job

		job = get_job(_rows.job_id(name))
		if job:
			job.delete()
	except Exception:
		pass  # the second enqueue says whether it worked


def _drop_run(name: str, nonce: str) -> None:
	"""Take this run off the card (never a newer one)."""
	row = get_row(name, lock="update")
	if row and row.status == PENDING:
		state = _rows.load(row)
		if (state.get("run") or {}).get("nonce") == nonce:
			state["run"] = None
			_rows._save(name, state)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- release the row lock


def stop_rows(name: str, *, conversation: str | None = None) -> dict:
	"""Ask the live run to stop after the row it is making. The rest stay waiting."""
	approver = _approver()
	name = str(name or "").strip()
	row = get_row(name) if name else None
	allowed, _adopt = authorize(row, approver, "chat", conversation)
	if not allowed or not row or not _rows.is_rowwise(row):
		return _refusal(*_NOT_FOUND)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- end the snapshot before the lock
	# Waits for the lock: the job holds it for the length of one row, and a stop must land.
	row, got = _rows._locked(name, wait=True)
	if not got or not row:
		return _refusal(*_BUSY)
	if row.status != PENDING:
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- release the row lock
		return handled(row) if row.status in TERMINAL else _refusal(*_NOT_FOUND)
	state = _rows.load(row)
	run = state.get("run")
	if isinstance(run, dict):
		# The STORED run, whatever the liveness check says: a run that reads as not running
		# (a stale beat, a long wait in the queue) may still be picked up later, and must not
		# make records after a Stop. A live job sees the flag and ends; a run nobody is
		# beating is taken off the card, so its nonce can never match again.
		if _rows.run_of(row, state):
			run["stop"] = True
		else:
			state["run"] = None
		_rows._save(name, state)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- release the row lock
	return _rows._reply(row, state)


# --------------------------------------------------------------------------- #
# The job
# --------------------------------------------------------------------------- #
def _become(approver: str) -> None:
	"""Run as the approver, whoever the queue stamped on the job. A worker has no browser
	session to protect, so a plain switch is safe here; the marker ``authenticated_user`` reads
	is cleared so it answers with the approver too."""
	from jarvis import _session

	frappe.set_user(approver)  # nosemgrep: frappe-setuser -- a background job, no cookie session
	setattr(frappe.local, _session._AUTH_USER_ATTR, None)


def _mine(name: str, nonce: str, *, lock: bool = False):
	"""``(row, state, run)`` while the card is Pending and this job's run is still the card's
	run, else ``(None, None, None)``."""
	row = get_row(name, lock="update" if lock else None)
	if not row or row.status != PENDING:
		return None, None, None
	state = _rows.load(row)
	run = state.get("run")
	if not isinstance(run, dict) or run.get("nonce") != nonce:
		return None, None, None
	return row, state, run


def run_job(name: str, nonce: str) -> None:
	"""The background Create all (RQ ``long``, ``job_id`` = the card's). Creates the run's rows
	one at a time, then clears the run; a crash is logged and clears it too."""
	row, state, run = _mine(name, nonce, lock=True)
	if not run:
		frappe.db.rollback()
		return  # a newer run took over, or the card was closed
	if time.time() - float(run.get("hb") or 0) > _rows.QUEUED_MAX_S:
		# Queued so long ago that the card reads as not running: it must not start now.
		state["run"] = None
		_rows._save(name, state)
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- take the expired run off the card
		return
	run["state"], run["hb"] = "running", time.time()
	_rows._save(name, state)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- the run reads as running before the first row
	try:
		_become(run["by"])
		_work(name, nonce, run["by"], run.get("conv"))
	except Exception:
		frappe.db.rollback()
		frappe.log_error(title="jarvis.pending_action.rows_run_crashed", message=frappe.get_traceback())
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- keep the error log
	finally:
		_drop_run(name, nonce)


def _work(name: str, nonce: str, approver: str, conversation: str | None) -> None:
	while True:
		_row, _state, run = _mine(name, nonce)
		if not run or run.get("stop") or run["done"] >= len(run["todo"]):
			return
		if not frappe.db.get_value("User", approver, "enabled"):
			return  # a disabled approver makes nothing more; the rest wait
		index = run["todo"][run["done"]]
		entry = _create(name, index, conversation)
		if entry is None:
			return
		_tick(name, nonce, entry)


def _create(name: str, index: int, conversation: str | None) -> dict | None:
	"""Make one row through ``create_rows`` (the checks of a click). Returns the row's state
	entry, or None when the run must stop: a refusal (the card closed, agents paused, the
	identity changed) or a card that stayed locked."""
	for _ in range(_BUSY_TRIES):
		out = _rows.create_rows(name, [index], conversation=conversation, finish="auto")
		if out.get("ok"):
			if out.get("pa_status"):
				# This row ended the card: its continuation was queued inside this job, so the
				# chip details live here only. Keep them for the poll that finds the card ended.
				from jarvis.chat.actions_api import _take_continuation

				_rows.remember_continuation(name, _take_continuation(name))
			data = out.get("data") or {}
			return (data.get("touched") or {}).get(str(index)) or (out.get("rows") or {}).get(str(index))
		if out.get("reason_code") == _BUSY[0] and (out.get("error") or {}).get("message") == _BUSY[1]:
			time.sleep(_BUSY_WAIT_S)  # a click holds the card for one row
			continue
		return None
	return None


def _tick(name: str, nonce: str, entry: dict) -> None:
	"""Count the row and beat. Nothing is written once the run is no longer this job's."""
	_row, state, run = _mine(name, nonce, lock=True)
	if not run:
		frappe.db.rollback()
		return
	run["done"] = int(run.get("done") or 0) + 1
	if entry.get("s") == _rows.FAILED_ROW:
		run["failed"] = int(run.get("failed") or 0) + 1
	run["hb"] = time.time()
	_rows._save(name, state)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- the beat and the count land together
