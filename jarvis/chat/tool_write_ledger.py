"""Write ledger: every tracked agent write ends ``done`` or ``failed``, never "unknown".

The plugin stops waiting for ``call_tool`` after 30 s, but the bench request keeps
running the write. One ``Jarvis Tool Write`` row per tracked call lets the plugin ask
how the call ended (``jarvis.api.tool_call_status``) and lets the next write on the
chat be refused while an orphaned one still runs, instead of being saved twice.

The writer and a poller race on ONE fenced UPDATE (``... WHERE name = %s AND status =
'running'``): exactly one wins. The writer's ``running -> done`` runs in the same
transaction as the tool's own write, before anything commits it, so a poller that
already declared the call failed makes the writer roll its write back.

A call that commits while it runs cannot be rolled back like that. ``Entry`` watches
the run's commits (a ``before_commit`` callback): the first one marks the row
``committed_mid_run`` in the same commit, and nobody force-fails such a row. A commit
that finds the row already failed is refused (``WriteFenceLost``), so it cannot save a
write a poll has reported as rolled back.

A full rollback inside the run clears ``before_commit``; rollback callbacks arm the
watch again, so a commit after it is still seen.

``api`` calls ``tracks``, ``begin``, ``finish``, ``abort`` and ``status`` only.
"""

from __future__ import annotations

import hashlib
import json

import frappe
from frappe.utils import add_days, get_datetime, now_datetime

from jarvis._responses import err

DOCTYPE = "Jarvis Tool Write"

# A running row younger than this does not block the next write: the plugin waits 30 s
# for each call, so the model's parallel writes in one reply are all still awaited.
ORPHAN_S = 35
LIMIT_KEY = "jarvis_agent_write_limit_s"
LIMIT_DEFAULT_S = 100
# A row nobody may force-fail (below) is closed as WriteOutcomeUnknown after stale_s(),
# so a dead worker cannot block its chat for ever. Every tool on that list runs inside
# the web request, and the web server stops a request at http_timeout; past that plus
# STALE_MARGIN_S the request is gone. run_import and export_query hand the long part to
# a background job: their row closes when the request returns, and the job reports on
# its own (the import announcement, the export job row), not through this ledger.
STALE_MARGIN_S = 60
# Frappe's own fallback for an unset http_timeout (database.get_query_execution_timeout).
HTTP_TIMEOUT_DEFAULT_S = 300
RESULT_MAX_BYTES = 256 * 1024
RETENTION_DAYS = 7
PURGE_BATCH = 500
PURGE_MAX_BATCHES = 200
MAX_CALL_ID = 512  # the length of the tool_call_id field

# Tools that commit inside their own run (``frappe.db.commit`` under jarvis/tools and in
# the helpers they call), so a rollback at close cannot undo them. A commit by any other
# tool is caught at run time by ``Entry``; this list also covers the commits made under
# ``frappe.flags.in_test``-guarded code, which a test never sees.
EARLY_COMMIT_TOOLS = frozenset(
	{
		"run_import",  # commits the Data Import before the import job is enqueued
		"export_query",  # _export.jobs.enqueue commits the export job row
		"record_agent_run",  # agent_runs.record_delegate_run commits the run
		"run_stock_variance_evaluation",  # its terminal writeback commits
		"finish_app_learning_run",  # commits the run teardown
		"save_agent_dashboard",  # commits so the run worker sees the dashboard
		"send_whatsapp",  # commits its Queued audit row before the send
	}
)
# Tools whose effect leaves the database (a message sent, a call to another system). A
# rollback does not take it back, so "nothing was saved, safe to send again" would be
# false for them.
OUTSIDE_EFFECT_TOOLS = frozenset({"call_connector", "run_method", "send_whatsapp"})
NEVER_FORCE_FAIL = EARLY_COMMIT_TOOLS | OUTSIDE_EFFECT_TOOLS

_ROW_FIELDS = (
	"name",
	"tool",
	"args_hash",
	"status",
	"rolled_back",
	"committed_mid_run",
	"started_at",
	"result_json",
)


class WriteFenceLost(Exception):
	"""A commit inside a write found its ledger row already failed: a poll has told the
	plugin this write was rolled back, so the commit must not save it."""


class SameCall(dict):
	"""A refusal or a replay for a call id that already has a ledger row. The first
	call owns the chat receipt for that id, so the caller must not write another."""


class Entry:
	"""One open ledger row and the commit watch armed for the length of its run."""

	def __init__(self, name: str, tool: str):
		self.name = name
		self.tool = tool
		self.committed = False  # the run committed and the row says so
		self.lost = False  # a commit found the row already failed
		self.rolled_back = False  # finish() lost the fence and rolled the write back
		self.watch_lost = False  # the watch was found gone: a commit may have gone unseen
		self._armed = False

	def arm(self) -> None:
		frappe.db.before_commit.add(self._on_commit)
		frappe.db.before_rollback.add(self._on_rollback)
		self._armed = True

	def disarm(self) -> None:
		"""Stop watching. Sets ``watch_lost`` when the watch was gone before this, so a
		commit could have gone unseen (``_on_rollback`` normally keeps it in place)."""
		if not self._armed:
			return
		self._armed = False
		gone = self._on_commit not in frappe.db.before_commit._functions
		for queue, callback in (
			(frappe.db.before_commit, self._on_commit),
			(frappe.db.before_rollback, self._on_rollback),
			(frappe.db.after_rollback, self._after_rollback),
		):
			while callback in queue._functions:
				queue._functions.remove(callback)
		self.watch_lost = gone and not self.committed

	def may_have_committed(self) -> bool:
		return self.committed or self.watch_lost or self.tool in NEVER_FORCE_FAIL

	def _on_commit(self) -> None:
		if not self._armed or self.committed:
			return
		if _mark_committed(self.name):
			self.committed = True
			return
		self.lost = True
		# Armed again so that every later commit in this run is refused too, until the
		# close takes it off. This commit already cleared the rollback queues.
		frappe.db.before_commit.add(self._on_commit)
		frappe.db.before_rollback.add(self._on_rollback)
		raise WriteFenceLost(f"{self.tool} was already declared failed; its commit was refused")

	# A full rollback inside the run clears ``before_commit`` and then runs
	# ``before_rollback`` and ``after_rollback``. Without these two, a commit after it
	# would go unseen and a poll could report saved work as rolled back. Each one adds
	# the other, never itself: ``CallbackManager.run`` loops until its queue is empty.
	def _on_rollback(self) -> None:
		if not self._armed or self.committed:
			return
		frappe.db.before_commit.add(self._on_commit)
		frappe.db.after_rollback.add(self._after_rollback)

	def _after_rollback(self) -> None:
		if self._armed and not self.committed:
			frappe.db.before_rollback.add(self._on_rollback)


def tracks(
	*, is_write: bool, conversation: str | None, tool_call_id: str | None, preview: bool, private: bool
) -> bool:
	"""Whether a call gets a ledger row. Anything else runs exactly as before."""
	return bool(
		is_write
		and conversation
		and tool_call_id
		and len(tool_call_id) <= MAX_CALL_ID
		and not preview
		and not private
		and frappe.db.table_exists(DOCTYPE)
	)


def begin(conversation: str, tool_call_id: str, tool: str, args) -> Entry | dict | None:
	"""Before the tool runs: a refusal envelope, an open ``Entry``, or None (run the
	tool untracked: the call id already names another call, or the ledger itself
	failed; a write never fails for that). ``args`` are the parsed args the tool runs with."""
	digest = args_hash(args)
	reused = False
	try:
		refusal, reused = _preflight(conversation, tool_call_id, tool, digest)
	except Exception:
		frappe.log_error(title="jarvis.tool_write_ledger: gate failed", message=frappe.get_traceback())
		refusal = None
	if refusal is not None:
		return refusal
	if reused:
		return None
	return _open(conversation, tool_call_id, tool, digest)


def finish(entry: Entry, result: dict) -> dict:
	"""After the tool returned, BEFORE anything commits: close the row in the tool's
	own transaction. Returns what the caller must answer with."""
	entry.disarm()
	# A failed call ("not ok"): _dispatch_and_wrap has already rolled it back to its
	# savepoint, and the envelope is the tool's own error (rolled_back stays 0).
	ok = isinstance(result, dict) and result.get("ok") is True
	if _close(entry.name, "done" if ok else "failed", result):
		return result
	if entry.may_have_committed():
		frappe.log_error(
			title="jarvis.tool_write_ledger: write ended after it was declared failed",
			message=f"{entry.tool} {entry.name}: part of it was committed, so it was kept",
		)
		return result
	# A poll already told the plugin this write was rolled back: make that true.
	_rollback_request()
	entry.rolled_back = True
	return timed_out_error(entry.tool)


def abort(entry: Entry, exc: BaseException) -> None:
	"""The call raised past its envelope (a 500 follows): in the tool, or in the receipt
	after ``finish``. Record ``failed`` and commit it on its own, because the request's
	rollback would take the row back to running. A row already closed is left as it is."""
	entry.disarm()
	_rollback_request()
	if entry.lost or isinstance(exc, WriteFenceLost):
		return  # a poll already closed the row
	message = "The call stopped with an internal error on the site. " + (
		"Part of its work may have been saved; check before you send it again."
		if entry.may_have_committed()
		else "Nothing was saved."
	)
	try:
		if _close(entry.name, "failed", err("WriteFailedError", message)):
			frappe.db.commit()  # nosemgrep: frappe-manual-commit -- the 500 that follows rolls the request back
	except Exception:
		# Never mask the tool's own error. The row stays running; a poll past the limit
		# then reports it rolled back, which the 500's rollback makes true.
		frappe.db.rollback()
		frappe.log_error(title="jarvis.tool_write_ledger: close failed", message=frappe.get_traceback())


def status(conversation: str | None, tool_call_id: str | None) -> dict:
	"""The wire answer of ``tool_call_status``. Keyed by the caller's own conversation,
	so another chat's call id finds no row. A running row past its limit is declared
	failed here; the request's own commit saves that before the answer is sent."""
	if not conversation or not tool_call_id or len(tool_call_id) > MAX_CALL_ID:
		return {"state": "unknown"}
	if not frappe.db.table_exists(DOCTYPE):
		return {"state": "unknown"}
	row = _settle(row_name(conversation, tool_call_id))
	return _state(row) if row else {"state": "unknown"}


def purge() -> None:
	"""Daily scheduler job (hooks.py): delete ledger rows older than RETENTION_DAYS, in
	small batches so one long delete never holds locks the gate and the polls wait on."""
	cutoff = add_days(now_datetime(), -RETENTION_DAYS)
	for _ in range(PURGE_MAX_BATCHES):
		# get_all: scheduler (system) context, no user permissions apply.
		names = frappe.get_all(DOCTYPE, filters={"creation": ("<", cutoff)}, pluck="name", limit=PURGE_BATCH)
		if not names:
			return
		try:
			frappe.db.delete(DOCTYPE, {"name": ("in", names)})
			frappe.db.commit()  # nosemgrep: frappe-manual-commit -- release each batch's locks
		except Exception:
			frappe.db.rollback()
			frappe.log_error(title="jarvis.tool_write_ledger: purge failed", message=frappe.get_traceback())
			return


def row_name(conversation: str, tool_call_id: str) -> str:
	"""One name per (conversation, call id): the same id collides instead of running twice."""
	return hashlib.sha256(f"{conversation}\n{tool_call_id}".encode()).hexdigest()


def args_hash(args) -> str:
	"""A stable digest of the args a call runs with: a replay needs the same tool AND
	the same args, so a call id reused for another call never replays an old result."""
	text = json.dumps(args, sort_keys=True, default=str, separators=(",", ":"))
	return hashlib.sha256(text.encode()).hexdigest()


def write_limit_s() -> int:
	"""Seconds after which a running write may be declared failed and rolled back."""
	limit = frappe.utils.cint(frappe.conf.get(LIMIT_KEY))
	return limit if limit > ORPHAN_S else LIMIT_DEFAULT_S


def stale_s() -> int:
	"""Seconds after which a row nobody may force-fail is closed as outcome unknown:
	the web request that ran it has been stopped by then (site config ``http_timeout``,
	and ``jarvis_agent_write_limit_s`` when that is longer)."""
	http_timeout = frappe.utils.cint(frappe.conf.get("http_timeout")) or HTTP_TIMEOUT_DEFAULT_S
	return max(write_limit_s(), http_timeout) + STALE_MARGIN_S


def in_progress_error(tool: str) -> dict:
	"""A DIFFERENT call refused while an earlier write on the chat still runs. It may be
	a separate, wanted change, so the model is told to send it again once that ends."""
	return err(
		"WriteInProgressError",
		f"An earlier {tool} call on this chat is still running. This call was not run. "
		"Wait for that call's result, then send this one again if it is still needed.",
	)


def same_call_running_error(tool: str) -> dict:
	"""The SAME call id again while its first run still runs: never a second run."""
	return err(
		"WriteInProgressError",
		f"This {tool} call is still running on the site. Nothing new was sent. "
		"Its result will follow; do not send this again.",
	)


def timed_out_error(tool: str) -> dict:
	return err(
		"WriteTimedOut",
		f"This {tool} call ran past the site's {write_limit_s()} s limit and was rolled back. "
		"Nothing was saved. It is safe to send it again.",
	)


def _outcome_unknown_error(tool: str) -> dict:
	return err(
		"WriteOutcomeUnknown",
		f"This {tool} call did not finish within {stale_s()} s. Whether it saved anything is "
		"unknown; check before you send it again.",
	)


def _preflight(conversation: str, tool_call_id: str, tool: str, digest: str) -> tuple[dict | None, bool]:
	"""``(refusal or replay, reused)``. ``reused``: the call id already names ANOTHER
	call (another tool or other args), so this one runs untracked, after the gate."""
	reused = False
	same = _settle(row_name(conversation, tool_call_id))
	if same:
		# An id is new for every model tool call. Another tool or other args under the
		# same id is not a retry: replaying the stored result would claim work never
		# done. A row without a hash cannot prove it is the same call, so it never replays.
		if same["tool"] != tool or not same["args_hash"] or same["args_hash"] != digest:
			frappe.logger("jarvis").warning("tool_write_ledger: call id reused by another call; untracked")
			reused = True
		elif same["status"] == "running":
			# The same call again (a transport retry): never run it a second time.
			return SameCall(same_call_running_error(same["tool"])), False
		else:
			return SameCall(_load(same["result_json"]) or _outcome_unknown_error(same["tool"])), False
	for name in _old_running(conversation):
		row = _settle(name)
		if row and row["status"] == "running":
			return in_progress_error(row["tool"]), reused
	return None, reused


def _open(conversation: str, tool_call_id: str, tool: str, digest: str) -> Entry | dict | None:
	name = row_name(conversation, tool_call_id)
	frappe.db.savepoint("jarvis_tool_write_open")
	try:
		doc = frappe.get_doc(
			{
				"doctype": DOCTYPE,
				"name": name,
				"conversation": conversation,
				"tool_call_id": tool_call_id,
				"tool": tool,
				"args_hash": digest,
				"status": "running",
				"started_at": now_datetime(),
			}
		)
		doc.insert(ignore_permissions=True)
	except frappe.DuplicateEntryError:
		# The same call id arrived twice at once and the other request inserted first.
		frappe.db.rollback(save_point="jarvis_tool_write_open")
		return SameCall(same_call_running_error(tool))
	except Exception:
		frappe.db.rollback(save_point="jarvis_tool_write_open")
		frappe.log_error(title="jarvis.tool_write_ledger: open failed", message=frappe.get_traceback())
		return None
	try:
		# Deliberate early commit: other requests (a poll, the next call's gate) must see
		# the running row before the tool runs. Nothing before this point in the request
		# has written anything that must stay uncommitted.
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- running row visible before the tool runs
	except Exception:
		frappe.db.rollback()
		frappe.log_error(title="jarvis.tool_write_ledger: open failed", message=frappe.get_traceback())
		return None
	entry = Entry(name, tool)
	entry.arm()
	return entry


def _old_running(conversation: str) -> list[str]:
	"""This chat's rows still running after ORPHAN_S. A plain read: each one is then
	locked by its name, never by a range (a range lock would deadlock parallel writes)."""
	table = frappe.qb.DocType(DOCTYPE)
	cutoff = frappe.utils.add_to_date(now_datetime(), seconds=-ORPHAN_S)
	return (
		frappe.qb.from_(table)
		.select(table.name)
		.where(table.conversation == conversation)
		.where(table.status == "running")
		.where(table.started_at <= cutoff)
		.orderby(table.name)
	).run(pluck=True)


def _settle(name: str) -> dict | None:
	"""The row's current state, after declaring it failed when it ran past its limit."""
	row = _read(name)
	if not row or row["status"] != "running":
		return row
	row = _read(name, lock=True)  # current, not this transaction's older snapshot
	if row and row["status"] == "running":
		_expire(row)
	return row


def _expire(row: dict) -> None:
	age = (now_datetime() - get_datetime(row["started_at"])).total_seconds()
	forceable = not row["committed_mid_run"] and row["tool"] not in NEVER_FORCE_FAIL
	if forceable and age > write_limit_s():
		envelope, rolled_back = timed_out_error(row["tool"]), 1
	elif not forceable and age > stale_s():
		envelope, rolled_back = _outcome_unknown_error(row["tool"]), 0
	else:
		return
	if _close(row["name"], "failed", envelope, rolled_back=rolled_back):
		row.update(status="failed", rolled_back=rolled_back, result_json=_bounded_json(envelope))


def _read(name: str, *, lock: bool = False) -> dict | None:
	table = frappe.qb.DocType(DOCTYPE)
	query = frappe.qb.from_(table).select(*(getattr(table, f) for f in _ROW_FIELDS)).where(table.name == name)
	rows = (query.for_update() if lock else query).run(as_dict=True)
	return rows[0] if rows else None


def _close(name: str, status: str, envelope: dict, *, rolled_back: int = 0) -> bool:
	"""The fenced update: ``running -> status``. True when this call won the row."""
	table = frappe.qb.DocType(DOCTYPE)
	now = now_datetime()
	(
		frappe.qb.update(table)
		.set(table.status, status)
		.set(table.rolled_back, rolled_back)
		.set(table.result_json, _bounded_json(envelope))
		.set(table.ended_at, now)
		.set(table.modified, now)
		.where(table.name == name)
		.where(table.status == "running")
	).run()
	return _changed_one_row()


def _mark_committed(name: str) -> bool:
	"""In the run's own commit: say it committed, unless a poll already failed the row."""
	table = frappe.qb.DocType(DOCTYPE)
	(
		frappe.qb.update(table)
		.set(table.committed_mid_run, 1)
		.where(table.name == name)
		.where(table.status == "running")
		.where(table.committed_mid_run == 0)
	).run()
	return _changed_one_row()


def _changed_one_row() -> bool:
	# Read before any commit: a commit can reset the cursor.
	cursor = getattr(frappe.db, "_cursor", None)
	return bool(cursor and cursor.rowcount == 1)


def _rollback_request() -> None:
	"""Undo everything since the running row was committed, realtime events included."""
	from frappe.realtime import clear_realtime_log

	frappe.db.rollback()
	clear_realtime_log()


def _state(row: dict) -> dict:
	if row["status"] == "running":
		return {"state": "running"}
	envelope = _load(row["result_json"])
	if envelope is None:
		return {"state": "unknown"}
	if row["status"] == "done":
		return {"state": "done", "result": envelope}
	if row["status"] == "failed" and row["rolled_back"]:
		return {"state": "failed", "rolled_back": True, "error": envelope.get("error") or {}}
	if row["status"] == "failed":
		return {"state": "failed", "rolled_back": False, "result": envelope}
	return {"state": "unknown"}


def _load(text: str | None) -> dict | None:
	try:
		value = json.loads(text or "")
	except ValueError:
		return None
	return value if isinstance(value, dict) else None


def _bounded_json(envelope: dict) -> str:
	text = frappe.as_json(envelope, indent=None, separators=(",", ":"))
	if len(text.encode()) <= RESULT_MAX_BYTES:
		return text
	return frappe.as_json(_stand_in(envelope), indent=None, separators=(",", ":"))


def _stand_in(envelope: dict) -> dict:
	"""A small envelope for one too large to store: whether it worked, and what it made."""
	data = envelope.get("data") if isinstance(envelope.get("data"), dict) else {}
	kept = {key: data[key] for key in ("name", "doctype") if isinstance(data.get(key), str)}
	out = {"ok": bool(envelope.get("ok")), "data": kept, "truncated": True}
	error = envelope.get("error")
	if isinstance(error, dict):
		out["error"] = {
			"code": str(error.get("code") or ""),
			"message": str(error.get("message") or "")[:2000],
		}
	return out
