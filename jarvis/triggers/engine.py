"""Jarvis Triggers dispatch engine.

One wildcard ``doc_events`` handler (:func:`dispatch`, registered in hooks.py
for the eight :data:`SUPPORTED_EVENTS`) fires user-defined ``Jarvis Trigger``
rows. Two action kinds:

  * Script — the trigger's managed (always-disabled) Server Script runs
    SYNCHRONOUSLY inside the transaction via ``execute_doc``. A
    ``frappe.ValidationError`` raised by the script blocks the save (that is
    the feature); any other exception is fail-open. Three are not, on any
    event: a lost transaction (a write conflict or a deadlock, also one the
    script caught: the save stops with ``QueryDeadlockError``, because going on
    would save only a part of it), a failure of that check itself, and a job
    deadline. Core's server-script map skips the managed script
    (``disabled = 1``), so the engine is the only dispatcher and it fires
    exactly once.
  * LLM — queued per-request and flushed on ``frappe.db.after_commit`` into a
    background job (``jarvis.triggers.llm_action.run_llm_action``), mirroring
    frappe's webhook ``_add_webhook_to_queue`` / flush pattern including the
    keep-only-the-LAST-instance dedupe per (trigger, docname).

Everything logs to ``Jarvis Trigger Activity`` via :func:`_insert_activity`,
which must NEVER break a dispatch.

HOT-PATH PROPERTY: :func:`dispatch` runs on every doc event of every doctype,
so when the saved doctype has no triggers it must return after one cached-map
read (Redis on first touch, ``frappe.local.cache`` after) + a dict lookup —
no DB query, no imports.
"""

from __future__ import annotations

import contextlib
import re
import time
from collections.abc import Iterator

import frappe
from frappe.utils import cint
from rq.timeouts import JobTimeoutException

from jarvis import compat
from jarvis.chat import txn
from jarvis.tools._sandbox_attrs import runtime_hint

TRIGGER = "Jarvis Trigger"
ACTIVITY = "Jarvis Trigger Activity"

# Registry cache key (frappe.cache() get_value/set_value — v15-safe; NOT
# frappe.client_cache, which older benches lack).
_CACHE_KEY = "jarvis:triggers_map"

# All doc events a trigger can attach to (order = UI order).
SUPPORTED_EVENTS = (
	"validate",
	"before_submit",
	"after_insert",
	"on_update",
	"on_submit",
	"on_cancel",
	"on_trash",
	"on_update_after_submit",
)

# LLM actions run after commit in a background job, so they only make sense on
# post-events — a validate/before_submit LLM action could never block the save
# it rides on (the reply lands after the transaction is gone).
LLM_EVENTS = frozenset(
	{
		"after_insert",
		"on_update",
		"on_submit",
		"on_cancel",
		"on_trash",
		"on_update_after_submit",
	}
)


def split_events(value) -> list[str]:
	"""The event names in a ``doc_events`` value, as written: one per line (the
	stored form), or a list, or comma/space separated. Duplicates dropped, order
	kept, nothing validated (the controller does that)."""
	if isinstance(value, (list, tuple, set)):
		tokens = [str(v) for v in value]
	else:
		tokens = re.split(r"[\s,]+", str(value or ""))
	out: list[str] = []
	for t in tokens:
		t = t.strip()
		if t and t not in out:
			out.append(t)
	return out


def trigger_events(doc_events, doc_event: str | None = None) -> list[str]:
	"""Every supported event a trigger runs on (#825), in UI order. A row saved
	before ``doc_events`` existed has it blank, so it falls back to ``doc_event``."""
	picked = set(split_events(doc_events)) or {doc_event}
	return [e for e in SUPPORTED_EVENTS if e in picked]


# Only these events are meant to BLOCK a save when a Script action throws. On
# every other (post-)event a raised ``frappe.ValidationError`` — including the
# incidental subclasses like DoesNotExistError/MandatoryError that a buggy
# script can raise — is treated as fail-open, so a latent script bug can never
# roll back a user's committed-intent save.
BLOCKABLE_EVENTS = frozenset({"validate", "before_submit"})

# UI labels for the event picker (served by triggers_api.get_triggers_caps).
EVENT_LABELS = {
	"validate": "Before Save (blockable)",
	"before_submit": "Before Submit (blockable)",
	"after_insert": "After Insert",
	"on_update": "After Save",
	"on_submit": "After Submit",
	"on_cancel": "After Cancel",
	"on_trash": "Before Delete",
	"on_update_after_submit": "After Save (Submitted)",
}

# Our event name -> the managed Server Script's ``doctype_event`` value (the
# controller materializes with this mapping; core's EVENT_MAP is the inverse).
SCRIPT_EVENT_MAP = {
	"validate": "Before Save",
	"before_submit": "Before Submit",
	"after_insert": "After Insert",
	"on_update": "After Save",
	"on_submit": "After Submit",
	"on_cancel": "After Cancel",
	"on_trash": "Before Delete",
	"on_update_after_submit": "After Save (Submitted Document)",
}

# Recursion guard: a Script action that writes a doc fires doc events, which
# dispatch again. Depth 3 allows legitimate short chains but stops storms.
_MAX_TRIGGER_DEPTH = 3

_SNAPSHOT_CHAR_CAP = 12000
_SUMMARY_CHAR_CAP = 200
_DETAIL_CHAR_CAP = 20000

# Mirrors the message of frappe/utils/safe_exec.py ``_validate_attribute_read``
# (``f"{name} is an unsafe attribute"``). If Frappe rewords it this must change too;
# test_real_sandbox_error_gets_the_hint runs the real sandbox to catch that.
_UNSAFE_ATTR_RE = re.compile(r"(\w+) is an unsafe attribute")


def _error_summary(prefix: str, e: BaseException) -> str:
	"""Activity summary for a Failed row: the exception CLASS only.

	The summary is readable and LIKE-searchable by non-managers who can read the
	target doc, and raw exception text can carry record values (e.g.
	``KeyError(<value>)``). The text goes to ``detail`` (managers only). One
	fixed hint is added for the sandbox's blocked ``.format`` / ``.format_map``
	(#818); it is built from a constant, never from the exception text.

	"save not blocked" holds only for an error that kept the transaction. A lost
	transaction has its own row (``_report_stopped_save``)."""
	hint = ""
	if isinstance(e, SyntaxError):
		m = _UNSAFE_ATTR_RE.fullmatch(str(e))
		if m:
			hint = runtime_hint(m.group(1)) or ""
	return f"{prefix}: {type(e).__name__}{hint} (save not blocked)"[:_SUMMARY_CHAR_CAP]


# The safe ``frappe.utils`` namespace exposed to conditions is a stateless bag
# of function refs (SAFE_DATA_UTILS); build it once per process rather than
# reconstructing the full safe-globals on every condition eval (~126 us saved
# per firing on a hot doctype).
_SAFE_UTILS = None


def eval_context(doc) -> dict:
	"""Condition-eval locals — exactly frappe's ``webhook.get_context`` shape
	({"doc": doc, "utils": <safe utils>}), so trigger conditions have webhook
	semantics. Imported lazily (the no-trigger hot path never needs safe_exec)
	and the utils namespace is process-cached."""
	global _SAFE_UTILS
	if _SAFE_UTILS is None:
		from frappe.utils.safe_exec import get_safe_globals

		_SAFE_UTILS = get_safe_globals().get("frappe").get("utils")
	return {"doc": doc, "utils": _SAFE_UTILS}


# --------------------------------------------------------------------------- #
# Registry cache
# --------------------------------------------------------------------------- #
def _build_triggers_map() -> dict:
	"""{doctype: {event: [row dicts]}} over all ENABLED Jarvis Trigger rows. A
	trigger with several events (#825) sits under each of them."""
	rows = frappe.get_all(
		TRIGGER,
		# Intake rows run from uploads, never from doc events.
		filters={"enabled": 1, "action_type": ["!=", "Intake"]},
		fields=[
			"name",
			"trigger_name",
			"owner",
			"target_doctype",
			"doc_event",
			"doc_events",
			"condition",
			"action_type",
			"server_script",
			"llm_instruction",
			"llm_daily_cap",
		],
	)
	out: dict = {}
	for r in rows:
		by_event = out.setdefault(r.target_doctype, {})
		for event in trigger_events(r.doc_events, r.doc_event):
			by_event.setdefault(event, []).append(dict(r))
	return out


# A short TTL backstops the map so a bust that races a concurrent rebuild
# (see clear_cache) can never leave a stale map cached indefinitely.
_CACHE_TTL_S = 300


def _triggers_map() -> dict:
	"""The cached registry ({} when there are no triggers). get_value keeps a
	per-request local copy, so repeated dispatches in one request cost a dict
	lookup, not a Redis round-trip.

	FAIL SAFE when the Jarvis Trigger doctype itself is unreachable (app code
	deployed but the site not yet migrated, or a DB restored to a pre-triggers
	state): the wildcard hook runs on EVERY doc event — login included — so a
	raise here would take down every request on the site. Triggers simply stay
	inert until migrate runs; the empty map is NOT cached in Redis so recovery
	is immediate after migration."""
	cached = compat.cache_get_memoized(_CACHE_KEY)
	if cached is None:
		try:
			cached = _build_triggers_map()
		except Exception:
			return {}
		frappe.cache().set_value(_CACHE_KEY, cached, expires_in_sec=_CACHE_TTL_S)
	return cached


def _delete_cache_key() -> None:
	frappe.cache().delete_value(_CACHE_KEY)


def clear_cache() -> None:
	"""Bust the registry (trigger created/changed/deleted).

	Deletes now AND again on commit. A change lands via ``db_set`` +
	``clear_cache`` before the enclosing transaction commits, so a concurrent
	request in that window could rebuild the map from the still-OLD committed
	row and re-cache it. The after-commit delete forces the next rebuild to
	read the new committed state; the TTL on ``set_value`` is the final
	backstop. (after_commit is best-effort — outside a request/txn, e.g. a
	console call, the immediate delete alone suffices.)"""
	_delete_cache_key()
	try:
		frappe.db.after_commit.add(_delete_cache_key)
	except Exception:
		pass


# --------------------------------------------------------------------------- #
# Dispatch
# --------------------------------------------------------------------------- #
def dispatch(doc, method: str | None = None) -> None:
	"""``doc_events "*"`` entry point — frappe calls handler(doc, method).

	Guards (in order): bulk/system flags, unsupported event, no triggers for
	the doctype (the cheap early return), recursion depth. Then per matching
	trigger: evaluate the condition (eval errors are FAIL-OPEN — a broken
	condition writes a Failed activity and never breaks the user's save), and
	run/queue the action."""
	flags = frappe.local.flags
	if flags.in_install or flags.in_patch or flags.in_migrate or flags.in_import or flags.in_setup_wizard:
		return
	if method not in SUPPORTED_EVENTS:
		return
	by_event = _triggers_map().get(doc.doctype)
	if not by_event:
		return
	rows = by_event.get(method)
	if not rows:
		return
	depth = cint(flags.get("_jarvis_trigger_depth"))
	if depth >= _MAX_TRIGGER_DEPTH:
		return

	for row in rows:
		condition = row.get("condition")
		if condition:
			try:
				if not frappe.safe_eval(condition, eval_locals=eval_context(doc)):
					continue
			except Exception as e:
				_record_activity(
					_base_fields(row, doc, method),
					status="Failed",
					summary=_error_summary("condition error", e),
					detail=frappe.get_traceback(),
				)
				continue
		if row.get("action_type") == "Script":
			_run_script_action(row, doc, method, depth)
		elif row.get("action_type") == "LLM" and method in LLM_EVENTS:
			_queue_llm_action(row, doc, method)


def _base_fields(row: dict, doc, method: str) -> dict:
	"""Shared activity fields for one (trigger, doc, event) firing."""
	return {
		"trigger": row.get("name") or "",
		"trigger_label": row.get("trigger_name") or "",
		"target_doctype": doc.doctype,
		"target_docname": str(doc.name or ""),
		"doc_event": method or "",
		"action_type": row.get("action_type") or "",
		"event_user": frappe.session.user,
		"trigger_owner": row.get("owner") or "",
	}


def _run_script_action(row: dict, doc, method: str, depth: int) -> None:
	"""Run the managed Server Script synchronously, inside the transaction.

	On a BLOCKABLE event (validate/before_submit) a ``frappe.ValidationError``
	BLOCKS the save: the Blocked activity is enqueued IMMEDIATELY (the Redis
	push is not transactional, so it survives the rollback the re-raise causes)
	and the error re-raises to the caller with an identifying ``[Automation: …]``
	prefix. On any other event, or for any non-ValidationError exception, the
	action is FAIL-OPEN — a Failed activity is recorded and the user's save
	proceeds.

	Three errors are never fail-open, on any event: a lost database transaction
	(see ``txn.raise_if_transaction_lost``), a failure of that check itself (a
	lost connection), and a job deadline (the job must end).

	Success/Failed activity is recorded via ``_record_activity``, which defers
	the DB insert + realtime publish to after the save COMMITS
	(``enqueue_after_commit``), keeping the user's save transaction lean and
	never publishing a firing that later rolls back."""
	flags = frappe.local.flags
	base = _base_fields(row, doc, method)
	# Pre-guard the managed script itself: a missing row must FAIL OPEN, but
	# frappe.DoesNotExistError subclasses ValidationError, so an unguarded
	# get_doc would land in the Blocked branch and block every matching save.
	script_name = row.get("server_script")
	if not script_name or not frappe.db.exists("Server Script", script_name):
		_record_activity(
			base,
			status="Failed",
			summary="managed server script missing (save not blocked)",
			detail=f"Server Script {script_name!r} not found for this trigger.",
		)
		return
	t0 = time.monotonic()
	flags._jarvis_trigger_depth = depth + 1
	try:
		script = frappe.get_doc("Server Script", script_name)
		with txn.raise_if_transaction_lost():
			script.execute_doc(doc)
	except JobTimeoutException:
		raise
	except frappe.ValidationError as e:
		duration_ms = int((time.monotonic() - t0) * 1000)
		if method in BLOCKABLE_EVENTS:
			# Intentional block. Enqueue Blocked IMMEDIATELY (survives the
			# rollback the re-raise triggers), then re-raise with an
			# identifying prefix so the blocked user knows which automation
			# stopped them (and an admin can find it).
			frappe.enqueue(
				"jarvis.triggers.engine.write_activity",
				queue="default",
				**base,
				status="Blocked",
				summary=str(e) or "blocked by trigger",
				detail=frappe.get_traceback(),
				duration_ms=duration_ms,
			)
			label = row.get("trigger_name") or "Trigger"
			if e.args and isinstance(e.args[0], str) and not e.args[0].startswith("[Automation:"):
				e.args = (f"[Automation: {label}] {e.args[0]}",) + e.args[1:]
			raise
		# Non-blockable event: a ValidationError here (often an incidental
		# subclass from a script bug) must NOT roll back the user's save.
		_record_activity(
			base,
			status="Failed",
			summary=_error_summary("script error", e),
			detail=frappe.get_traceback(),
			duration_ms=duration_ms,
		)
	except Exception as e:
		if txn.is_transaction_lost(e):
			_report_stopped_save(base, doc, e, int((time.monotonic() - t0) * 1000))
			raise
		if txn.is_check_failure(e):
			raise
		_record_activity(
			base,
			status="Failed",
			summary=_error_summary("script error", e),
			detail=frappe.get_traceback(),
			duration_ms=int((time.monotonic() - t0) * 1000),
		)
		frappe.log_error(
			title="Jarvis Trigger: script action failed",
			message=frappe.get_traceback(),
		)
	else:
		_record_activity(
			base,
			status="Success",
			summary="script ran",
			duration_ms=int((time.monotonic() - t0) * 1000),
		)
	finally:
		flags._jarvis_trigger_depth = depth


# --------------------------------------------------------------------------- #
# LLM action queue — mirrors frappe webhook's _add_webhook_to_queue / flush
# (after-commit flush; dedupe keeps only the LAST instance per key).
# --------------------------------------------------------------------------- #
def _snapshot_json(doc) -> str:
	"""The doc AT EVENT TIME as JSON: top-level keys starting with "_" are
	dropped, output clipped to the snapshot cap (LLM context, not archival).

	Fields above permlevel 0 are dropped too, child rows included: the LLM's
	summary is shown to everyone who can read the record, and some of them
	can't see those fields (e.g. a permlevel-2 rate)."""
	try:
		data = _permlevel_0(doc.as_dict(convert_dates_to_str=True), doc.doctype)
		data = {k: v for k, v in data.items() if not str(k).startswith("_")}
		return frappe.as_json(data)[:_SNAPSHOT_CHAR_CAP]
	except Exception:
		return "{}"


def _permlevel_0(values: dict, doctype: str) -> dict:
	"""``values`` without its fields above permlevel 0, recursing into tables."""
	meta = frappe.get_meta(doctype)
	out = {}
	for key, value in values.items():
		df = meta.get_field(key)
		if df and df.permlevel:
			continue
		if df and df.fieldtype in frappe.model.table_fields and isinstance(value, list):
			value = [_permlevel_0(row, df.options) if isinstance(row, dict) else row for row in value]
		out[key] = value
	return out


def _drop_llm_queue() -> None:
	"""after_rollback cleanup: a rollback resets frappe's after_commit
	callbacks, so a lingering local queue would (a) hold stale jobs and
	(b) stop the next transaction from re-registering the flush."""
	if getattr(frappe.local, "_jarvis_trigger_llm_queue", None) is not None:
		del frappe.local._jarvis_trigger_llm_queue


def _llm_cap_reached(row: dict) -> bool:
	"""Cheap peek at today's per-trigger LLM counter so an over-cap trigger on
	a high-churn doctype stops paying the snapshot + enqueue cost on every save
	(the authoritative incr + the single Skipped marker still live in the job).
	Returns True only once the counter is STRICTLY over cap — i.e. after the
	job has already logged the cap+1 Skipped marker — so we never suppress that
	one marker. Also True once today's queue budget (cap + 1 queued, #1563) is
	used up, so a bulk insert stops paying the snapshot cost. Never raises."""
	try:
		from jarvis.triggers.llm_action import DEFAULT_DAILY_CAP, daily_count, queued_count

		cap = _llm_cap(row, DEFAULT_DAILY_CAP)
		return daily_count(row.get("name")) > cap or queued_count(row.get("name")) > cap
	except Exception:
		return False


def _llm_cap(row: dict, default: int) -> int:
	return cint(row.get("llm_daily_cap")) or default


def _queue_llm_action(row: dict, doc, method: str) -> None:
	if _llm_cap_reached(row):
		return
	from jarvis.triggers.llm_action import DEFAULT_DAILY_CAP

	if getattr(frappe.local, "_jarvis_trigger_llm_queue", None) is None:
		frappe.local._jarvis_trigger_llm_queue = []
		frappe.db.after_commit.add(_flush_llm_queue)
		frappe.db.after_rollback.add(_drop_llm_queue)
	frappe.local._jarvis_trigger_llm_queue.append(
		frappe._dict(
			trigger=row.get("name"),
			doctype=doc.doctype,
			docname=str(doc.name or ""),
			event=method,
			snapshot_json=_snapshot_json(doc),
			fired_by=frappe.session.user,
			cap=_llm_cap(row, DEFAULT_DAILY_CAP),
		)
	)


def _flush_llm_queue() -> None:
	"""Enqueue all pending LLM evaluations (after commit).

	A trigger can fire multiple times on the same document in one transaction;
	the last queued snapshot is the document's final state for this DB
	transaction, so dedupe on (trigger, docname) keeping the LAST instance —
	exactly frappe's webhook flush."""
	if not getattr(frappe.local, "_jarvis_trigger_llm_queue", None):
		return

	uniq_keys = set()
	unique_last_instances = []

	# reverse
	frappe.local._jarvis_trigger_llm_queue.reverse()

	# deduplicate on (trigger, docname); the first hit in the reversed list is
	# the last queued instance
	for job in frappe.local._jarvis_trigger_llm_queue:
		key = (job.trigger, job.docname)
		if key not in uniq_keys:
			uniq_keys.add(key)
			unique_last_instances.append(job)

	# Clear the original queue so the next enqueue computation starts fresh.
	del frappe.local._jarvis_trigger_llm_queue

	# reverse again, to get back the original firing order
	unique_last_instances.reverse()

	from jarvis.triggers.llm_action import take_queue_slot

	for job in unique_last_instances:
		if not take_queue_slot(job.trigger, job.cap):
			continue  # #1563: today's queue budget for this trigger is used up
		# NB: the event kwarg is named doc_event because frappe.enqueue
		# reserves `event` for itself (it would be swallowed, never reaching
		# the job function).
		frappe.enqueue(
			"jarvis.triggers.llm_action.run_llm_action",
			queue="default",
			timeout=180,
			trigger=job.trigger,
			doctype=job.doctype,
			docname=job.docname,
			doc_event=job.event,
			snapshot_json=job.snapshot_json,
			fired_by=job.fired_by,
		)


# --------------------------------------------------------------------------- #
# Activity log
# --------------------------------------------------------------------------- #
def _insert_activity(**fields) -> None:
	"""Insert one Jarvis Trigger Activity row (ignore_permissions) and
	best-effort notify the trigger's owner. Fully self-contained try/except:
	logging must NEVER break a dispatch (or the save it rides on)."""
	try:
		owner = fields.pop("trigger_owner", "") or ""
		frappe.get_doc(
			{
				"doctype": ACTIVITY,
				"trigger": fields.get("trigger") or "",
				"trigger_label": fields.get("trigger_label") or "",
				"target_doctype": fields.get("target_doctype") or "",
				"target_docname": fields.get("target_docname") or "",
				"doc_event": fields.get("doc_event") or "",
				"action_type": fields.get("action_type") or "",
				"status": fields.get("status") or "",
				"summary": (fields.get("summary") or "")[:_SUMMARY_CHAR_CAP],
				"detail": (fields.get("detail") or "")[:_DETAIL_CHAR_CAP],
				"duration_ms": cint(fields.get("duration_ms")),
				"event_user": fields.get("event_user") or frappe.session.user,
			}
		).insert(ignore_permissions=True)
		if owner:
			from jarvis.chat.events import publish_to_user

			publish_to_user(
				owner,
				{
					"kind": "trigger:activity",
					"trigger": fields.get("trigger") or "",
					"trigger_label": fields.get("trigger_label") or "",
					"status": fields.get("status") or "",
					# action_type lets the client notifier decide what to surface
					# (LLM "Success" findings warn; Script "Success" is quiet noise).
					"action_type": fields.get("action_type") or "",
				},
			)
	except Exception:
		try:
			frappe.log_error(
				title="Jarvis Trigger: activity write failed",
				message=frappe.get_traceback(),
			)
		except Exception:
			pass


def _record_activity(
	base: dict, *, status: str, summary: str = "", detail: str = "", duration_ms: int = 0
) -> None:
	"""Record a Success/Failed activity WITHOUT touching the user's save
	transaction: the insert + realtime publish are deferred to a background job
	that runs only after the save COMMITS (``enqueue_after_commit``). This keeps
	the hot save path free of the ~3 ms activity insert and never publishes a
	firing that later rolls back. Best-effort: enqueue failures must never break
	the dispatch (or the save it rides on).

	Blocked activities do NOT use this path — they must survive the rollback the
	block causes, so they enqueue immediately (see _run_script_action). The same
	holds for a stopped save (``_report_stopped_save``)."""
	if frappe.flags.in_test:
		# Synchronous inline insert in tests: keeps the run deterministic and
		# preserves the test transaction (no enqueue worker, no commit).
		try:
			_insert_activity(**base, status=status, summary=summary, detail=detail, duration_ms=duration_ms)
		except Exception:
			pass
		return
	try:
		frappe.enqueue(
			"jarvis.triggers.engine.write_activity",
			queue="default",
			enqueue_after_commit=True,
			**base,
			status=status,
			summary=summary,
			detail=detail,
			duration_ms=duration_ms,
		)
	except Exception:
		# Last resort: log inline rather than lose the record entirely. Still
		# guarded so a logging failure can't break the save.
		try:
			_insert_activity(**base, status=status, summary=summary, detail=detail, duration_ms=duration_ms)
		except Exception:
			pass


def _report_stopped_save(base: dict, doc, error: Exception, duration_ms: int) -> None:
	"""Say that the save was stopped, in ways that outlive its rollback: an activity row
	pushed to Redis now (not after commit), one log line and a message to the user. The
	script's own error goes only to ``detail`` (managers only).

	A refused commit has already dropped the rollback callbacks (Frappe resets them as a
	commit starts). The LLM queue is cleared here; a limit: the other callbacks do not run
	(File cleanup, document unlock, cache clears)."""
	_drop_llm_queue()
	queued = False
	with _best_effort():
		frappe.enqueue(
			"jarvis.triggers.engine.write_activity",
			queue="default",
			**base,
			status="Failed",
			summary="database conflict (save stopped, try again)",
			detail=txn.hidden_error_trace(error),
			duration_ms=duration_ms,
		)
		queued = True
	with _best_effort():
		frappe.logger("jarvis.triggers").error(
			"save stopped, database transaction lost: trigger=%s doctype=%s name=%s event=%s activity_queued=%s",
			base["trigger"],
			base["target_doctype"],
			base["target_docname"],
			base["doc_event"],
			queued,
		)
	with _best_effort():
		# A nested automation is silent when the one around it stops too: that one names
		# the document the user saves. A new document has a name already, but it will not
		# exist. ``is_new()`` cannot tell: ``db_insert`` clears it before these events.
		if not txn.an_open_block_will_raise():
			inserting = base["doc_event"] == "after_insert" or doc.flags.in_insert
			txn.tell_user_not_saved(doc.doctype, None if inserting else doc.name)


@contextlib.contextmanager
def _best_effort() -> Iterator[None]:
	"""A report step can fail (Redis down): it must not replace the error that stops the
	save. A job deadline still ends the job."""
	try:
		yield
	except JobTimeoutException:
		raise
	except Exception:
		pass


def write_activity(
	trigger: str = "",
	trigger_label: str = "",
	target_doctype: str = "",
	target_docname: str = "",
	doc_event: str = "",
	action_type: str = "",
	status: str = "",
	summary: str = "",
	detail: str = "",
	duration_ms: int = 0,
	event_user: str = "",
	trigger_owner: str = "",
) -> None:
	"""Background-job target for all activity writes (the enqueue_after_commit
	Success/Failed path AND the immediate Blocked and stopped-save paths).
	Inserts the row + the realtime publish, then commits — it owns its own
	transaction."""
	_insert_activity(
		trigger=trigger,
		trigger_label=trigger_label,
		target_doctype=target_doctype,
		target_docname=target_docname,
		doc_event=doc_event,
		action_type=action_type,
		status=status,
		summary=summary,
		detail=detail,
		duration_ms=duration_ms,
		event_user=event_user,
		trigger_owner=trigger_owner,
	)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- persist activity log
