"""Scheduler-driven recovery for managed chat turns that the bench abandoned.

A long turn can outrun the bench's WS cap, or its RQ worker can be hard-killed
(SIGTERM at the 720s job cap, OOM, crash, deploy). agent keeps running the
turn and persists the result regardless. So instead of falsely erroring, the
turn is left `streaming=1, recovering=1` and this job finalizes it from the
gateway's durable transcript.

Design notes (from the 2026-06-30 review):
- Content comes from the RAW transcript (sessions.get), never chat.history,
  which truncates assistant text at max_chars.
- Only the LATEST recovering row per conversation is snapshot-finalized, so the
  session-wide "newest assistant message" can never bleed onto an older row.
- There is an UNCONDITIONAL ceiling backstop: a row past the ceiling is errored
  even when the gateway is unreachable, so a managed turn can never be stranded
  at a perpetual spinner.
- Finalize/error are conditional (only act on a row still streaming=1 AND
  recovering=1), so overlapping cycles cannot double-deliver.
- is_run_active is read ONCE per cycle (sessions.list is expensive), not per row.
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from traceback import extract_tb

import frappe
from frappe.query_builder import Order
from frappe.query_builder.functions import Min

from jarvis.chat import egress_rules, txn
from jarvis.chat.agent_client import AgentSession
from jarvis.chat.events import publish_to_user
from jarvis.chat.runtime_profile import get_profile
from jarvis.chat.seq_watermark import wm_term

MSG = "Jarvis Chat Message"
CONV = "Jarvis Conversation"

# Absolute give-up: a row recovering longer than this is errored, gateway
# reachable or not. The unconditional backstop that replaces the old
# time-based stale_scan error path.
_RECOVERY_CEILING_MINUTES = 60

# Exact text stamped by the unconditional ceiling backstop below. Named so
# jarvis.diagnostics.chat_recovery_stats can count ceiling errors without
# duplicating (and risking drift from) the literal string.
CEILING_ERROR_MESSAGE = "Run did not finish within the recovery window."

# A turn whose run was cut (a gateway restart, a crash, a roll) and that will never finish:
# the session is idle and its transcript stopped moving. The partial text stays on the row.
# turn_error_rules.mjs matches this exact text (and the older "Jarvis was restarted..." rows). No product
# name: a site may rename its assistant.
RESTART_ERROR_MESSAGE = "Your assistant was restarted while answering, so this answer did not finish. Please send your message again."
# The quick-fail waits this long after the park, and needs two looks this far apart that both
# saw the session idle and the transcript unchanged: the gateway resumes a cut run after a restart,
# and the resume may start a little after boot.
_QUICK_FAIL_MIN_AGE_S = 240
_QUICK_FAIL_LOOK_GAP_S = 120
_LOOK_TTL_S = 2 * 60 * 60
_COMPACTING_TTL_S = 60 * 60

# Spike-alarm thresholds (recovery_rate_watch): a sustained high recovered
# rate over the last 24h means the never-error machinery is quietly
# compensating for a sick gateway. Both must hold - the count guard (>=5)
# keeps a quiet bench (e.g. 1 recovered out of 2 turns = 50%) from alarming
# on noise.
_RATE_WATCH_MIN_RECOVERED = 5
_RATE_WATCH_MIN_RATE = 0.2
# Dedupe window: a sustained problem alarms roughly once a day, not once an
# hour, even though this is hooked hourly.
_RATE_WATCH_DEDUPE_HOURS = 20


@contextlib.contextmanager
def _recovery_connection(gateway_url: str) -> Iterator[AgentSession]:
	"""A dedicated short-lived connection for recovery. NEVER the shared pool
	(agent_session_pool is single-turn-exclusive and not concurrency-safe)."""
	sess = AgentSession.connect(gateway_url)
	try:
		yield sess
	finally:
		sess.close()


def _age_minutes(dt) -> float:
	if not dt:
		return 0.0
	delta = frappe.utils.now_datetime() - frappe.utils.get_datetime(dt)
	return delta.total_seconds() / 60.0


def _latest_assistant_raw(messages: list, *, min_seq: int = 0, max_seq: int | None = None) -> str:
	"""Newest assistant message's RAW text from a raw transcript (no redaction, no
	MEDIA-marker strip). Handles a plain-string content and the {type:"text", text}
	block list. Sorted by the transcript seq so the latest turn wins. Every text
	source is type-guarded.

	``min_seq`` is the transcript-seq watermark captured before this turn's
	chat.send: a message whose seq is <= min_seq predates this turn (or is a
	previous turn's reply left over from a run that died server-side with
	zero output), so it is skipped even if it is the newest assistant message
	in the transcript. A message with no seq (0) is treated as predating the
	turn whenever a watermark is in force (min_seq > 0).

	``max_seq`` bounds the window from ABOVE: the next turn's watermark
	(captured before ITS chat.send) marks where this turn's transcript slice
	ends. Without it, recovering an older parked row after a NEWER turn
	completed in the same conversation would steal the newer turn's answer
	(observed live 2026-07-03: the parked row recovered with the next
	question's reply). Messages with seq > max_seq belong to a later turn."""

	metadata_key = get_profile().message_metadata_key

	def seq(m):
		return ((m or {}).get(metadata_key) or {}).get("seq", 0)

	for m in sorted(messages or [], key=seq, reverse=True):
		if min_seq > 0 and seq(m) <= min_seq:
			continue
		if max_seq is not None and seq(m) > max_seq:
			continue
		if (m.get("role") or "").lower() != "assistant":
			continue
		c = m.get("content")
		if isinstance(c, str) and c.strip():
			return c
		if isinstance(c, list):
			parts = [
				b.get("text", "")
				for b in c
				if isinstance(b, dict)
				and b.get("type") == "text"
				and isinstance(b.get("text"), str)
				and b.get("text")
			]
			joined = "\n".join(p for p in parts if p.strip())
			if joined.strip():
				return joined
		t = m.get("text")
		if isinstance(t, str) and t.strip():
			return t
	return ""


_TOOL_STOP_REASONS = {"tooluse", "tool_use", "tool_calls", "toolcalls"}
_TOOL_BLOCK_TYPES = {"toolcall", "tool_call", "tooluse", "tool_use"}
# A run the gateway stopped: the committed fragment is not an answer.
_CUT_STOP_REASONS = {"aborted", "error"}
# the gateway's own notices for a session it could not resume after a restart (2026.9.3 and
# 2026.11.10). Never delivered to the customer as the answer.
_RESTART_NOTICES = (
	"couldn't continue this session after a gateway restart",
	"gateway restarted, but this run could not resume",
)


def _is_restart_notice(m: dict) -> bool:
	text = _message_text(m).lower()
	return any(n in text for n in _RESTART_NOTICES)


def _message_text(m: dict) -> str:
	content = m.get("content")
	if isinstance(content, str):
		return content
	parts = []
	if isinstance(content, list):
		parts = [b.get("text") for b in content if isinstance(b, dict) and isinstance(b.get("text"), str)]
	if isinstance(m.get("text"), str):
		parts.append(m["text"])
	return "\n".join(parts)


def tail_verdict(messages: list, *, min_seq: int = 0, max_seq: int | None = None) -> str:
	"""How the windowed transcript ends: ``"ended"`` when the NEWEST message is an assistant reply
	with a normal stop (a ``stopReason`` that is not a tool-use one, not ``aborted`` or ``error``,
	and no tool-call block); ``"cut"`` when it is a fragment the gateway stopped (``aborted`` or
	``error``) or the gateway's could-not-resume notice; ``"running"`` for anything else (narration
	before a tool call, no ``stopReason``, a tool result or user message last, an empty window):
	the run may still be working. Only ``"ended"`` may be delivered as a complete answer."""
	metadata_key = get_profile().message_metadata_key

	def seq(m):
		return ((m or {}).get(metadata_key) or {}).get("seq", 0)

	window = [
		m
		for m in (messages or [])
		if isinstance(m, dict)
		and not (min_seq > 0 and seq(m) <= min_seq)
		and not (max_seq is not None and seq(m) > max_seq)
	]
	if not window:
		return "running"
	last = max(window, key=seq)
	if (last.get("role") or "").lower() != "assistant":
		return "running"
	if _is_restart_notice(last):
		return "cut"
	reason = str(last.get("stopReason") or "").strip().lower()
	if reason in _CUT_STOP_REASONS:
		return "cut"
	if not reason or reason in _TOOL_STOP_REASONS:
		return "running"
	content = last.get("content")
	if isinstance(content, list):
		for b in content:
			if isinstance(b, dict) and str(b.get("type") or "").lower() in _TOOL_BLOCK_TYPES:
				return "running"
	return "ended"


def tail_proves_run_ended(messages: list, *, min_seq: int = 0, max_seq: int | None = None) -> bool:
	"""Does the windowed transcript hold positive proof the run ENDED with a complete answer?
	``tail_verdict == "ended"``: a fragment the gateway aborted is not an end."""
	return tail_verdict(messages, min_seq=min_seq, max_seq=max_seq) == "ended"


def transcript_max_seq(messages: list) -> int:
	"""The newest seq in a transcript read (0 when there is none): a resume writes past it."""
	metadata_key = get_profile().message_metadata_key
	best = 0
	for m in messages or []:
		value = ((m or {}).get(metadata_key) or {}).get("seq", 0) if isinstance(m, dict) else 0
		if isinstance(value, int) and not isinstance(value, bool) and value > best:
			best = value
	return best


def note_idle_look(key: str, max_seq: int, now: float | None = None, *, gap_s: float | None = None) -> bool:
	"""Record one look that saw the session idle with the transcript at ``max_seq``. True when an
	earlier look, at least ``gap_s`` (default ``_QUICK_FAIL_LOOK_GAP_S``) ago, saw the same
	``max_seq``: the run is not coming back. A changed transcript starts the clock again. Kept
	in the cache, so it survives a pump hop or a cron cycle."""
	import json
	import time

	now = time.time() if now is None else now
	cache_key = f"jarvis:recovery_look:{key}"
	cache = frappe.cache()
	prior = None
	try:
		# expires=True: v15 keeps a miss in the request-local cache, so a later look in the
		# same process would never see the stamp written to Redis.
		raw = cache.get_value(cache_key, expires=True)
		prior = json.loads(raw) if isinstance(raw, str | bytes) else raw
	except Exception:
		prior = None
	if isinstance(prior, dict) and prior.get("seq") == max_seq and isinstance(prior.get("at"), int | float):
		return now - prior["at"] >= (_QUICK_FAIL_LOOK_GAP_S if gap_s is None else gap_s)
	cache.set_value(cache_key, json.dumps({"seq": max_seq, "at": now}), expires_in_sec=_LOOK_TTL_S)
	return False


def forget_idle_looks(key: str) -> None:
	frappe.cache().delete_value(f"jarvis:recovery_look:{key}")


def mark_compacting(message_name: str) -> None:
	"""The run is compacting its context and the gateway retries it: the session can read idle in
	between, so the quick-fail leaves this row to the ceiling."""
	frappe.cache().set_value(
		f"jarvis:recovery_compacting:{message_name}", 1, expires_in_sec=_COMPACTING_TTL_S
	)


def _is_compacting(message_name: str) -> bool:
	return bool(frappe.cache().get_value(f"jarvis:recovery_compacting:{message_name}", expires=True))


def _latest_assistant_text(messages: list, *, min_seq: int = 0, max_seq: int | None = None) -> str:
	"""Delivered form of :func:`_latest_assistant_raw`: the MEDIA: marker consumed
	(stripped) and the text run through the white-label egress redactor.

	SIDE EFFECT: on a redaction hit fires the once-per-turn tripwire (egress_rules).
	Call once per recovered turn — a second call would re-flag (harmlessly folded).
	Recovery collects gateway media blocks separately from this text."""
	return egress_rules.redact_final_with_media(
		_latest_assistant_raw(messages, min_seq=min_seq, max_seq=max_seq)
	)[0]


def _conditional_clear(name: str, fields: dict) -> bool:
	"""Apply `fields` to a row ONLY if it is still streaming=1 AND recovering=1.
	Returns True if this call won the row (so the caller publishes), False if
	another cycle already finalized it. Idempotency guard for #8."""
	msg = frappe.qb.DocType(MSG)
	query = frappe.qb.update(msg).where(msg.name == name).where(msg.streaming == 1).where(msg.recovering == 1)
	for field, value in fields.items():
		query = query.set(msg[field], value)
	query.run()
	# Read rowcount BEFORE commit (commit can reset the cursor).
	cursor = getattr(frappe.db, "_cursor", None)
	won = bool(cursor and cursor.rowcount)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- persist conditional clear
	return won


def _advance_macro(conversation_id: str, *, errored: bool, assistant_message: str | None = None) -> None:
	"""Chaining hook for the macro engine (mirrors turn_handler._advance_macro;
	not imported from there to avoid a cycle risk between chat.turn_handler
	and chat.turn_recovery). A macro chain that ends its turn via park-and-
	recover (any post-ack interruption under the relay model) must still
	step/terminate the macro, or the chain stalls forever. Best-effort: a
	macro bug must never affect the recovery outcome. It also seals the File Box
	sheet of the recovered turn (its Turn row is settled just before)."""
	from jarvis.chat import held_sheet_seal

	held_sheet_seal.after_turn(conversation_id, legacy=True)
	try:
		from jarvis.chat import macros

		# Recovery works from the assistant row; the engine finds the turn by it, and
		# advances a macro only when that turn was the macro's own step.
		macros.advance_after_turn(conversation_id, errored=errored, assistant_message=assistant_message)
	except Exception:
		frappe.log_error(
			title="turn_recovery: macro advance hook failed",
			message=frappe.get_traceback(),
		)
	try:
		from jarvis.learning import app_analysis

		app_analysis.on_turn_end(conversation_id, errored=errored)
	except Exception:
		frappe.log_error(
			title="turn_recovery: app-learning turn hook failed",
			message=frappe.get_traceback(),
		)
	# End an approved skill run at this park-and-recover terminal unless it is paused
	# on a parked card (skill "Approve & run", design §3.4). on_terminal_turn is
	# internally best-effort (never raises).
	from jarvis.chat import turn_message_binding

	turn_message_binding.on_terminal_turn(conversation_id)


def _finalize(
	row: dict,
	text: str,
	*,
	media_rels: list[str] | None = None,
	media_urls: list[dict] | None = None,
	marker_count: int = 0,
) -> None:
	"""Authoritative completion (conditional + idempotent): overwrite content
	from the raw snapshot, clear the flags, then publish for any live viewer.

	Pass the in-window media candidates and the marker flag to the same
	rich-output step that handles live turns."""
	if not _conditional_clear(
		row["name"],
		{
			"content": text,
			"streaming": 0,
			"recovering": 0,
			"error": "",
			"was_recovered": 1,
		},
	):
		return  # another cycle already finalized this row
	# jarvis#1425 review (scoped re-review, 2026-09-27): this leaves
	# streaming=1/recovering=1 (an in-flight-adjacent state) right after its
	# own commit above - poke a held switch forward.
	from jarvis.chat import llm_switch

	llm_switch.apply_if_active(source="turn_recovery._finalize")
	conv, owner, name = row["conversation"], row["owner"], row["name"]
	# Phase-0 admission: a recovered turn is a terminal settlement of the
	# conversation's dispatching Turn row - close it (done) + promote the next
	# queued turn. Flag-gated + best-effort inside admission (a flag-off bench is
	# unaffected). Keyed by conversation because recovery works off Message
	# rows and per-conversation single-flight makes the dispatching turn unique.
	_admission_settle_conv(conv, "done")
	publish_to_user(
		owner,
		{
			"kind": "assistant:delta",
			"conversation_id": conv,
			"message_id": name,
			"text": text,
			"run_id": "recovered",
		},
	)
	publish_to_user(
		owner,
		{
			"kind": "run:end",
			"conversation_id": conv,
			"message_id": name,
			"run_id": "recovered",
		},
	)
	_advance_macro(conv, errored=False, assistant_message=name)

	# Save rich outputs from recovered turns, as on the worker's clean exit.
	# The Codex imagegen pull is off (OD-7). Recovery gets images from the
	# turn's own media blocks (OD-10 A1). Import here to avoid an import cycle.
	try:
		from jarvis.chat import turn_handler

		turn_handler.persist_rich_outputs(
			name,
			conv,
			row["owner"],
			"recovered",
			int(frappe.utils.get_datetime(row["creation"]).timestamp() * 1000) if row.get("creation") else 0,
			media_rels=media_rels,
			media_urls=media_urls,
			marker_count=marker_count,
		)
	except Exception:
		frappe.log_error(
			title="turn_recovery: rich-output persist failed",
			message=frappe.get_traceback(),
		)

	# A recovered turn completed like any other, so it earns the same post-
	# turn wiki nudge as the worker's clean exit. Fire-and-forget: all gates
	# re-check inside the short-queue job; a failure never affects recovery.
	# Cheap pre-gate mirrors the clean-exit path so wiki-off deployments never
	# spawn the per-turn job (owner is the only sender identity a recovered turn
	# carries).
	try:
		from jarvis.chat import wiki

		if wiki.wiki_enabled():
			frappe.enqueue(
				"jarvis.chat.wiki.maybe_nudge",
				queue="short",
				conversation_id=conv,
				user=owner,
				run_id="recovered",
			)
	except Exception:
		frappe.log_error(
			title="turn_recovery: wiki nudge enqueue failed",
			message=frappe.get_traceback(),
		)
	# In-chat preference suggestion card (never raises; gates re-check in the job).
	from jarvis.learning import preference_suggest

	preference_suggest.enqueue_offer(conv, owner, "recovered")
	from jarvis.agents import routine_offer

	routine_offer.enqueue(conv, owner, name)


def _admission_settle_conv(conversation: str, state: str, error: str | None = None) -> None:
	"""Phase-0 admission recovery hook (flag-gated + best-effort)."""
	try:
		from jarvis.chat import admission

		admission.settle_conversation_dispatching(conversation, state, error=error)
	except Exception:
		frappe.log_error(title="admission recovery settle", message=frappe.get_traceback())


def _error_clear(row: dict, message: str) -> bool:
	"""The row's terminal-error write: the conditional CAS + its own commit.
	Returns True iff THIS call won the row (the caller's side effects should
	then run), False if another cycle already finalized it (idempotency guard).

	Split from the side effects below (P8, turn_recovery review) so the ceiling
	loop can replay JUST this unit on a snapshot-race loss: replaying BOTH
	together used to be wrong when the loss happened AFTER this write's own
	commit (inside the side effects) - a retry's fresh `_conditional_clear` call
	would then see the row already cleared, return False, and SKIP the side
	effects that never actually ran on the failed attempt."""
	fields = {
		"streaming": 0,
		"recovering": 0,
		"error": message,
		"was_recovered": 1,
	}
	return _conditional_clear(row["name"], fields)


def _error_side_effects(row: dict, message: str) -> None:
	"""Everything that follows a WON `_error_clear`. Run exactly once, never
	inside a replayed unit (see `_error_clear`'s docstring)."""
	# jarvis#1425 review (scoped re-review, 2026-09-27): poke a held switch
	# forward right after this terminal write's own commit above.
	from jarvis.chat import llm_switch

	llm_switch.apply_if_active(source="turn_recovery._error_side_effects")
	_admission_settle_conv(row["conversation"], "errored", message)
	publish_to_user(
		row["owner"],
		{
			"kind": "run:error",
			"conversation_id": row["conversation"],
			"message_id": row["name"],
			"run_id": "recovered",
			"error": message,
		},
	)
	_advance_macro(row["conversation"], errored=True, assistant_message=row["name"])


def _active_map(sess: AgentSession) -> dict:
	"""One sessions.list per cycle -> {session_key: active} for the LISTED sessions (a key that
	is missing is unknown: the list is paged). Replaces the per-row is_run_active call (#13).
	2026.9.3 leaves ``hasActiveRun`` out when it has no value: the row's own status decides."""
	res = sess._request("sessions.list", {}, timeout_s=10)
	out = {}
	for s in (res.get("payload") or {}).get("sessions") or []:
		if s.get("key"):
			if "hasActiveRun" in s:
				out[s["key"]] = bool(s.get("hasActiveRun"))
			else:
				out[s["key"]] = s.get("status") in ("running", "queued")
	return out


def recover_pending_turns(limit: int = 20) -> dict:
	"""Scheduler entry: finalize managed turns stuck in the recovering state."""
	# Query rows FIRST (so we never load Settings on an empty bench, #14).
	# Ordered conversation, seq DESC so the first row per conversation is the
	# latest (used for the no-bleed dedup, #2).
	m = frappe.qb.DocType(MSG)
	c = frappe.qb.DocType(CONV)
	rows = (
		frappe.qb.from_(m)
		.join(c)
		.on(c.name == m.conversation)
		.select(
			m.name,
			m.conversation,
			c.session_key,
			c.owner,
			m.recovery_started_at,
			m.seq,
			wm_term(m).as_("agent_seq_watermark"),
			m.creation,
		)
		.where((m.streaming == 1) & (m.recovering == 1))
		.where(c.session_key.isnotnull() & (c.session_key != ""))
		.orderby(m.conversation, order=Order.asc)
		.orderby(m.seq, order=Order.desc)
		.limit(limit)
		.run(as_dict=True)
	)
	if not rows:
		return {"checked": 0}

	counts = {"finalized": 0, "active": 0, "errored": 0, "waiting": 0}

	# UNCONDITIONAL backstop FIRST (#3/#5): error anything past the ceiling,
	# gateway reachable or not, so a row is never stranded at a spinner.
	live = []
	for r in rows:
		from jarvis.chat.collaboration import is_collaborative

		if is_collaborative(r.get("conversation")):
			continue
		if _age_minutes(r["recovery_started_at"]) > _RECOVERY_CEILING_MINUTES:
			# P8: same try/log shape as the eligible loop below (#13): a snapshot-race
			# loss on this row's terminal write must not crash the whole cycle and
			# strand every later row (including the eligible ones the loop below
			# feeds from `live`). Only `_error_clear` (the CAS + its own commit) is
			# replayed, NOT `_error_side_effects` (llm_switch, admission settle,
			# publish, macro advance): those run AFTER that commit, so replaying
			# them together with the CAS would re-run `_error_clear` on a fresh
			# snapshot after a side-effect-stage conflict, find the row it just
			# committed already cleared, and SILENTLY SKIP side effects that never
			# actually ran on the failed attempt. Side effects run exactly once
			# here, outside the replay, only when this attempt actually won the row.
			try:
				won = txn.replay_on_conflict(
					lambda r=r: _error_clear(r, CEILING_ERROR_MESSAGE),
					label=f"turn_recovery ceiling {r['name']}",
					fresh=True,
				)
			except Exception as e:
				try:
					# report_lost_race re-raises a non-conflict exception; this loop
					# must not crash the whole cycle for ANY reason (same "never stop
					# on one row" contract as the eligible loop below), so catch that
					# re-raise and log it too instead of letting it propagate.
					txn.report_lost_race(e, title="turn_recovery: ceiling row failed")
				except Exception:
					frappe.log_error(
						title="turn_recovery: ceiling row failed",
						message=frappe.get_traceback(),
					)
			else:
				if won:
					_error_side_effects(r, CEILING_ERROR_MESSAGE)
				counts["errored"] += 1
		else:
			live.append(r)
	if not live:
		return {"checked": len(rows), **counts}

	# Only the LATEST recovering row per conversation is eligible for snapshot
	# finalize (#2: never assign the session-wide newest answer to an older row).
	# Older recovering rows ride the ceiling backstop above.
	eligible = {}
	for r in live:  # seq DESC, so first seen per conversation is the latest
		eligible.setdefault(r["conversation"], r)
	eligible = list(eligible.values())

	settings = frappe.get_single("Jarvis Settings")
	gateway_url = (settings.agent_url or "").replace("http://", "ws://").replace("https://", "wss://")
	if not gateway_url:
		return {"checked": len(rows), **counts, "skipped": "no gateway"}

	try:
		with _recovery_connection(gateway_url) as sess:
			active = _active_map(sess)  # one sessions.list per cycle (#13)
			for r in eligible:
				try:
					counts[_recover_one(sess, r, active)] += 1
				except Exception:
					frappe.log_error(
						title="turn_recovery: row failed",
						message=frappe.get_traceback(),
					)
	except Exception:
		# Gateway unreachable this cycle. The ceiling backstop already ran, so
		# nothing is stranded; non-expired rows simply retry next cycle.
		frappe.log_error(
			title="turn_recovery: connect failed",
			message=frappe.get_traceback(),
		)
		return {"checked": len(rows), **counts, "connect_failed": True}
	return {"checked": len(rows), **counts}


def _window_media_urls(
	messages: list, *, min_seq: int = 0, max_seq: int | None = None, message_id: str | None = None
) -> list[dict]:
	"""Collect outgoing media candidates from the recovery window, oldest first.

	Use integer sequence numbers. Treat missing and invalid numbers as zero.
	Include assistant messages above a positive ``min_seq`` and at or below
	``max_seq`` when it is set. Without a positive lower bound, start after the
	last user message in the window. Start at the beginning if there is no
	user message. An unset ``max_seq`` leaves the window open. The user boundary
	and integer sequence check differ from text recovery and run-end detection
	to reduce carryover of older attachments. An internal follow-up with role
	``user`` can also cut off an earlier block. The seeder checks the session key
	and applies the fetch cap.

	A scan error skips that transcript message and logs one traceback per call.
	Errors from loading the runtime profile, including ``RuntimeProfileError``,
	propagate. A sequence bound that cannot be compared with an integer raises
	``TypeError``."""
	from jarvis.chat import agent_client

	metadata_key = get_profile().message_metadata_key

	def seq_of(m) -> int:
		meta = m.get(metadata_key) if isinstance(m, dict) else None
		value = meta.get("seq", 0) if isinstance(meta, dict) else 0
		return value if isinstance(value, int) and not isinstance(value, bool) else 0

	def role_of(m) -> str:
		role = m.get("role") if isinstance(m, dict) else None
		return role.lower() if isinstance(role, str) else ""

	ordered = sorted(
		((seq_of(m), i, m) for i, m in enumerate(messages if isinstance(messages, list) else [])),
		key=lambda t: (t[0], t[1]),
	)
	if max_seq is not None:
		ordered = [t for t in ordered if t[0] <= max_seq]
	if min_seq > 0:
		ordered = [t for t in ordered if t[0] > min_seq]
	else:
		users = [pos for pos, t in enumerate(ordered) if role_of(t[2]) == "user"]
		if users:
			ordered = ordered[users[-1] + 1 :]
	out: list[dict] = []
	failed = False
	for seq, _, m in ordered:
		if role_of(m) != "assistant":
			continue
		try:
			out.extend(agent_client._chat_final_media_urls({"message": m}))
		except Exception as exc:
			if failed:
				continue
			failed = True
			try:
				# Keep stack frames only. Exception values can contain URLs or keys.
				stack = "\n".join(f"{frame.name}:{frame.lineno}" for frame in extract_tb(exc.__traceback__))
				ref = f"message={message_id}" if message_id else f"transcript_seq={seq}"
				frappe.log_error(
					title="chat recovery: media block scan failed",
					message=f"{ref}\nTraceback ({type(exc).__name__}):\n{stack}",
					reference_doctype=MSG if message_id else None,
					reference_name=message_id,
				)
			except Exception:
				pass
	return out


def _recover_one(sess: AgentSession, row: dict, active: dict, *, quick_fail: bool = True) -> str:
	"""Drive one eligible (latest-per-conversation) recovering row. Returns
	'finalized' | 'active' | 'waiting' | 'errored'. The ceiling is handled by the caller.

	A complete answer (``tail_verdict == "ended"``) is finalized. A cut one is never delivered
	as complete: once the quick-fail holds (``_quick_fail_due``) it is errored with
	``RESTART_ERROR_MESSAGE``, its partial text kept; until then it waits."""
	from jarvis.chat.collaboration import is_collaborative

	if is_collaborative(row.get("conversation")):
		return "waiting"
	session_key = row["session_key"]
	if active.get(session_key, False):
		forget_idle_looks(row["name"])
		return "active"
	# Raw transcript (sessions.get), NOT chat.history -> no max_chars truncation (#1).
	messages = sess.get_session_messages(session_key, limit=50)
	min_seq = row.get("agent_seq_watermark") or 0
	max_seq = _next_turn_watermark(row["conversation"], row["seq"])
	verdict = tail_verdict(messages, min_seq=min_seq, max_seq=max_seq)
	if verdict == "ended":
		raw = _latest_assistant_raw(messages, min_seq=min_seq, max_seq=max_seq)
		text, rels, marker_count = egress_rules.redact_final_with_media(raw)
		# Finalize on real text OR when a MEDIA: marker was stripped to empty — a
		# media-only reply IS real output (not "no output yet"), so finalize with the
		# stripped text ("" when marker-only) to ensure the raw marker never lingers in
		# stored content. Finalize checks the window's gateway blocks before delivery.
		if text or marker_count:
			forget_idle_looks(row["name"])
			urls = _window_media_urls(messages, min_seq=min_seq, max_seq=max_seq, message_id=row["name"])
			_finalize(row, text, media_rels=rels, media_urls=urls, marker_count=marker_count)
			return "finalized"
		return "waiting"
	if not quick_fail or not _quick_fail_due(row, session_key in active, messages):
		return "waiting"
	partial = _partial_text(messages, min_seq=min_seq, max_seq=max_seq)
	if _error_clear(row, RESTART_ERROR_MESSAGE):
		forget_idle_looks(row["name"])
		if partial:
			# The cut answer stays visible above the error, only where nothing streamed into the row.
			msg = frappe.qb.DocType(MSG)
			(
				frappe.qb.update(msg)
				.set(msg.content, partial)
				.where(msg.name == row["name"])
				.where((msg.content.isnull()) | (msg.content == ""))
			).run()
			frappe.db.commit()  # nosemgrep: frappe-manual-commit -- before the publish below
		_error_side_effects(row, RESTART_ERROR_MESSAGE)
	return "errored"


def _quick_fail_due(row: dict, listed: bool, messages: list) -> bool:
	"""May a parked turn whose run did not end be errored now, before the 60-minute ceiling?
	All of: the session is LISTED and idle (a session missing from a paged ``sessions.list`` is
	unknown, not idle); the row was parked ``_QUICK_FAIL_MIN_AGE_S`` ago; two looks
	``_QUICK_FAIL_LOOK_GAP_S`` apart saw the same transcript (a restart resume writes past it);
	the park is not a context compaction (the gateway retries those); and no live Turn row owns
	the message (the relay pump settles its own turns)."""
	if not listed or _is_compacting(row["name"]):
		return False
	started = row.get("recovery_started_at")
	if not started or _age_minutes(started) * 60 < _QUICK_FAIL_MIN_AGE_S:
		return False
	if _pump_owns(row["name"]):
		return False
	return note_idle_look(row["name"], transcript_max_seq(messages))


def _pump_owns(message_name: str) -> bool:
	from jarvis.chat import turn_state

	return bool(
		frappe.db.exists(
			turn_state.TURN,
			{"assistant_message": message_name, "state": ("in", turn_state.NONTERMINAL_STATES)},
		)
	)


def partial_raw(messages: list, *, min_seq: int = 0, max_seq: int | None = None) -> str:
	"""The cut answer's RAW text: the newest windowed assistant text, leaving out the gateway's
	could-not-resume notice (it is not the customer's answer)."""
	kept = [m for m in messages or [] if not (isinstance(m, dict) and _is_restart_notice(m))]
	metadata_key = get_profile().message_metadata_key

	def seq(m):
		return ((m or {}).get(metadata_key) or {}).get("seq", 0)

	window = [
		m
		for m in kept
		if isinstance(m, dict)
		and (m.get("role") or "").lower() == "assistant"
		and not (min_seq > 0 and seq(m) <= min_seq)
		and not (max_seq is not None and seq(m) > max_seq)
	]
	if window:
		newest = max(window, key=seq)
		# Narration written before a tool call is a step, not the start of an answer.
		if str(newest.get("stopReason") or "").strip().lower() in _TOOL_STOP_REASONS:
			return ""
	return _latest_assistant_raw(kept, min_seq=min_seq, max_seq=max_seq)


def _partial_text(messages: list, *, min_seq: int = 0, max_seq: int | None = None) -> str:
	"""``partial_raw``, delivered form (redacted, MEDIA markers stripped): kept on the errored row."""
	return egress_rules.redact_final_with_media(partial_raw(messages, min_seq=min_seq, max_seq=max_seq))[0]


def _next_turn_watermark(conversation: str, seq: int) -> int | None:
	"""Upper bound for a parked row's transcript window: the smallest
	watermark among LATER assistant rows in the same conversation (each
	captured just before that turn's chat.send, so transcript messages
	past it belong to that later turn). None when there is no later turn
	(or none with a usable watermark) - then the window stays open-ended,
	which matches the common single-in-flight-turn case."""
	m = frappe.qb.DocType(MSG)
	wm = wm_term(m)
	val = (
		frappe.qb.from_(m)
		.select(Min(wm))
		.where((m.conversation == conversation) & (m.role == "assistant") & (m.seq > seq) & (wm > 0))
		.run()
	)[0][0]
	return int(val) if val else None


def recover_now(conversation_id: str) -> str:
	"""In-worker immediate recovery for one conversation's latest recovering
	row, so the common case (run already finished when the stream was lost)
	does not wait for the cron. Dedicated connection - the pooled WS may be
	the very thing that just died. Idempotent vs the cron via
	_conditional_clear inside _finalize/_error_clear."""
	from jarvis.chat.collaboration import is_collaborative

	if is_collaborative(conversation_id):
		return "waiting"
	m = frappe.qb.DocType(MSG)
	c = frappe.qb.DocType(CONV)
	rows = (
		frappe.qb.from_(m)
		.join(c)
		.on(c.name == m.conversation)
		.select(
			m.name,
			m.conversation,
			c.session_key,
			c.owner,
			m.recovery_started_at,
			m.seq,
			wm_term(m).as_("agent_seq_watermark"),
			m.creation,
		)
		.where((m.streaming == 1) & (m.recovering == 1))
		.where(m.conversation == conversation_id)
		.where(c.session_key.isnotnull() & (c.session_key != ""))
		.orderby(m.seq, order=Order.desc)
		.limit(1)
		.run(as_dict=True)
	)
	if not rows:
		return "skipped"
	row = rows[0]
	settings = frappe.get_single("Jarvis Settings")
	gateway_url = (settings.agent_url or "").replace("http://", "ws://").replace("https://", "wss://")
	if not gateway_url:
		return "skipped"
	try:
		with _recovery_connection(gateway_url) as sess:
			active = {row["session_key"]: sess.is_run_active(row["session_key"])}
			# One look, right after the park: never enough to call a run cut.
			return _recover_one(sess, row, active, quick_fail=False)
	except Exception:
		frappe.log_error(
			title="turn_recovery: recover_now failed",
			message=frappe.get_traceback(),
		)
		return "skipped"


def recovery_rate_watch() -> None:
	"""Hourly scheduler entry: spike alarm for the recovered-turn rate.

	Snapshot recovery is designed to be invisible to the user (never-error),
	which means a sick gateway that is forcing MOST turns through recovery
	would otherwise go unnoticed. If at least _RATE_WATCH_MIN_RECOVERED turns
	were recovered in the last 24h AND they are more than _RATE_WATCH_MIN_RATE
	of all assistant turns in that window, log an Error Log so operators see
	it - deduped against an existing Error Log with the same title in the
	last _RATE_WATCH_DEDUPE_HOURS hours, so a sustained problem alarms
	roughly once a day rather than every hour this cron fires."""
	since_24h = frappe.utils.add_to_date(frappe.utils.now_datetime(), hours=-24)
	row = frappe.db.sql(
		"""
		SELECT COUNT(*) AS total,
			   SUM(CASE WHEN was_recovered = 1 THEN 1 ELSE 0 END) AS recovered
		FROM `tabJarvis Chat Message`
		WHERE role = 'assistant' AND creation >= %(since)s
		""",
		{"since": since_24h},
		as_dict=True,
	)[0]
	total = row.total or 0
	recovered = row.recovered or 0
	rate = (recovered / total) if total else 0
	if recovered < _RATE_WATCH_MIN_RECOVERED or rate <= _RATE_WATCH_MIN_RATE:
		return

	title = "chat: high recovered-turn rate"
	since_dedupe = frappe.utils.add_to_date(frappe.utils.now_datetime(), hours=-_RATE_WATCH_DEDUPE_HOURS)
	existing = frappe.db.sql(
		"""
		SELECT name FROM `tabError Log`
		WHERE method = %(title)s AND creation >= %(since)s
		LIMIT 1
		""",
		{"title": title, "since": since_dedupe},
	)
	if existing:
		return
	frappe.log_error(
		title=title,
		message=(
			f"Recovered {recovered}/{total} assistant turns ({rate:.0%}) in "
			"the last 24h via snapshot recovery. The never-error machinery "
			"is compensating for turns that never completed live - check "
			"gateway health."
		),
	)
