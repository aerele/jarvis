"""WP-1d — the finalize (enrichment) runner off the effect ledger (Relay Pump).

Short RQ job enqueued by settlement (D3 S6) and re-enqueued by the pump watchdog
for a ``finalizing`` turn (R-13). It drives the turn's owed ``Jarvis Turn Effect``
rows — the closed set settlement fixed atomically (OAR-9) — to ``done``, then flips
``finalizing -> done``. jarvis#737: ``message:enriched`` (SUX-7) no longer waits on
that flip; it publishes as soon as the VISIBLE effects are done, so a stalled
invisible effect (usage, telemetry) never holds the "Finishing..." affordance up
while everything the user can perceive already landed (turn_state.VISIBLE_EFFECT_NAMES,
claim_enrichment_publish for the exactly-once guarantee across the two publish sites).

Every effect is idempotent per ``(turn, effect_name)`` (the ledger's composite PK)
and best-effort: a failing effect is retried on the next finalize cycle and
FORCE-DONE after ``FINALIZE_MAX_ATTEMPTS=3`` (turn_state.claim_effect), so a
permanently-broken enrichment can NEVER strand a settled turn — the turn ALWAYS
reaches ``done`` (D2 §1a). Finalize NEVER errors a settled turn (row 13 is the
explicit NEVER transition): an errored/cancelled terminal runs only its
sheet-seal + macro-advance + telemetry hooks and stays terminal (no finalize_done).

Ownership (WP-D / D1 Stage 4): canvas/rich outputs (#43/#44), chat-ask
materialize (#45), the File Box sheet seal, macro advance + app-learning
(#46/#47), auto-title (#50), wiki nudge (#51), USAGE (#42, R-4: the ≤4.5s gateway
poll runs HERE off the critical path, with a (turn_id) idempotency guard so a
replay can't double-count the soft cap), and telemetry (#49). ``run:end`` is
settlement's (S5); this publishes ``message:enriched`` once the visible subset of
the above is done (jarvis#737).

Wired as the pump's ``enqueue_finalize`` seam target
(``jarvis.chat.finalize.run_finalize``); tests drive it in-process.
"""

from __future__ import annotations

import json
import time

import frappe

from jarvis.chat import empty_reply_recovery, txn
from jarvis.chat import turn_state as ts
from jarvis.chat.error_taxonomy import classify_error_text

TURN = "Jarvis Chat Turn"
MSG = "Jarvis Chat Message"
CONV = "Jarvis Conversation"

# Canonical run order = the ONE canonical vocabulary, in its declared order (never a
# local literal — ``turn_state.EFFECT_NAMES`` is the single authority, and _RUNNERS
# below must cover it exactly). Effects NOT in a turn's required set claim as "done"
# (no ledger row) and are skipped — so a single ordered pass covers both the
# relay:final full set and the errored/cancelled minimal set. terminal_publish
# (CDX-12) is FIRST in the canon so a lost/failed settlement terminal publish is
# re-delivered before the slower enrichment effects.
_EFFECT_ORDER = ts.EFFECT_NAMES


class _UsageRetry(Exception):
	"""CDX-6: raised by the usage effect on a transient no-fresh-data read so the
	finalize runner rolls back the usage guard and releases the effect to pending
	(never a silent permanent 'recorded' with nothing accrued)."""


def run_finalize(run_id: str, relay_target_id: str | None = None, deps=None) -> dict:
	"""Run every pending enrichment effect for ``run_id`` (idempotent, force-done at
	3), then finalize the turn to ``done`` (success path). Safe to re-run: a done turn
	runs no effects and only RE-DELIVERS ``message:enriched`` (jarvis#681, see below);
	a partially-failed run leaves the rest pending for the next cycle. Never raises out
	(best-effort)."""
	turn = frappe.db.get_value(
		TURN,
		run_id,
		[
			"state",
			"conversation",
			"assistant_message",
			"seed_message",
			"dispatch_payload",
			"enqueued_at",
			"dispatching_at",
			"terminal_observed_at",
		],
		as_dict=True,
	)
	if not turn:
		return {"ok": False, "reason": "no turn"}
	state = turn["state"]
	conversation = turn["conversation"]
	from jarvis.chat.collaboration import is_collaborative

	shared_binding = None
	if is_collaborative(conversation):
		from jarvis.chat.collaboration_turn import binding_for_run

		shared_binding = binding_for_run(run_id)
		if not shared_binding or shared_binding.conversation != conversation:
			return {"ok": False, "reason": "invalid_shared_identity"}
	if state == "done":
		# jarvis#681: the enrichment terminal's CDX-12 backstop. ``run:end`` carried
		# ``enrichment_pending``, which is the SPA's instruction to hold the subtle
		# "Finishing..." line until ``message:enriched`` lands. That made the line depend
		# on ONE best-effort push, so losing it (socket blip, a client on another route,
		# a hidden tab) left a permanent "Finishing..." on a reply that was already
		# complete. Any finalize that arrives after the turn is done now re-delivers the
		# same event from durable truth; the client clears on set membership, so a
		# duplicate is inert. This heals only when finalize runs again, which is why the
		# SPA bounds the affordance on its own side too.
		return {
			"ok": True,
			"already_done": True,
			"republished": _publish_enriched(
				run_id,
				conversation,
				shared_binding.actor if shared_binding else _conversation_owner(conversation),
				turn.get("assistant_message"),
			),
		}
	# Only settled turns own an effect ledger. A turn still pre-terminal (queued/
	# preparing/.../streaming/terminal_observed) has nothing to enrich yet.
	if state not in ("finalizing", "errored", "cancelled"):
		return {"ok": False, "reason": f"not settled ({state})"}

	owner = shared_binding.actor if shared_binding else _conversation_owner(conversation)
	errored = state in ("errored", "cancelled")
	ctx = _Ctx(
		run_id=run_id,
		turn=turn,
		conversation=conversation,
		owner=owner,
		errored=errored,
		payload=_load_payload(turn),
		shared_binding=shared_binding,
	)

	# Every write of this finalize (effect rows, Turn Usage, the file box seal, the approval
	# board, finalize_done) belongs to the turn's owner, not to the user whose pump hop enqueued
	# this job: Frappe stamps a job with the enqueuing user and the hop chain keeps the identity
	# of the send that started it.
	from jarvis.chat.turn_handler import _as_turn_owner

	with _as_turn_owner(owner):
		return _finalize_settled(ctx, state, shared_binding)


def _finalize_settled(ctx: "_Ctx", state: str, shared_binding) -> dict:
	"""The effect loop and the ``finalizing -> done`` flip, run as the turn owner."""
	run_id, conversation, owner, errored = ctx.run_id, ctx.conversation, ctx.owner, ctx.errored
	turn = ctx.turn
	_ask_settled(conversation, errored, turn.get("assistant_message"))
	if not errored:
		_routine_done(conversation)
	_agent_task_ended(conversation, run_id, errored)

	ran = 0
	published = False
	assistant_message = turn.get("assistant_message")
	t_final = time.monotonic()
	# The visible effects run first, then ``message:enriched`` goes out, THEN the invisible
	# ones (reply suggestions, usage, telemetry). ``usage`` polls the gateway
	# (sessions.list + transcript, 2 s or more) and used to run before the publish, so the
	# "Finishing..." line stayed up for that whole poll.
	for group in (ts.VISIBLE_EFFECT_NAMES, ts.INVISIBLE_EFFECT_NAMES):
		for name in (n for n in _EFFECT_ORDER if n in group):
			ran += _run_effect_once(ctx, name, shared_binding)
		if group is ts.VISIBLE_EFFECT_NAMES:
			# jarvis#737: release the VISIBLE "Finishing..." affordance as soon as the
			# perceivable effects are done. Does NOT flip the turn's state; 'finalizing' ->
			# 'done' below still requires EVERY required effect.
			# claim_enrichment_publish is the single exactly-once gate shared with the
			# finalize_done branch below.
			if (
				state == "finalizing"
				and owner
				and assistant_message
				and ts.visible_effects_done(run_id)
				and ts.claim_enrichment_publish(run_id)
			):
				frappe.db.commit()  # nosemgrep: frappe-manual-commit -- persist claim before publish
				published = _publish_enriched(run_id, conversation, owner, assistant_message)
				_log_finalize_timing(run_id, "enriched_published", t_final)
	_log_finalize_timing(run_id, "all_effects", t_final)

	# Success path only: flip finalizing -> done once every required effect is done
	# (force-done counts as done, including usage/telemetry). An errored/cancelled
	# turn is already terminal; no finalize_done, no un-settling.
	done = False
	if state == "finalizing" and ts.all_required_effects_done(run_id):
		# The version read and the CAS are one unit: another finalizer or the watchdog
		# can move the turn row after our snapshot opened, and the CAS then fails with a
		# write conflict (production: QueryDeadlockError out of this job). Nothing is
		# uncommitted here, so a replay from a fresh snapshot is safe. If it still
		# loses, the turn stays 'finalizing' and the watchdog requeues finalize, as for
		# any lost CAS: answer instead of raising, as the docstring promises.
		def flip_done() -> bool:
			v = int(frappe.db.get_value(TURN, run_id, "version") or 0)
			return ts.finalize_done(run_id, v)

		try:
			won = txn.replay_on_conflict(flip_done, label=f"finalize.done {run_id}", fresh=True)
		except Exception as e:
			txn.report_lost_race(e, title="finalize.done lost a write race")
			return {
				"ok": True,
				"ran": ran,
				"done": False,
				"published": published,
				"state": state,
				"retry": "write_conflict",
			}
		if won:
			frappe.db.commit()  # nosemgrep: frappe-manual-commit -- persist before publish
			done = True
			if not published and ts.claim_enrichment_publish(run_id):
				frappe.db.commit()  # nosemgrep: frappe-manual-commit -- persist claim before publish
				published = _publish_enriched(run_id, conversation, owner, assistant_message)
	if done or errored:
		_ask_session_drop(conversation)
	return {"ok": True, "ran": ran, "done": done, "published": published, "state": state}


def _ask_settled(conversation: str, errored: bool, message: str | None) -> None:
	"""The turn of a chat an agent answers another agent's question in (teamwork) ended: record the
	answer. One indexed read for any other chat; never raises."""
	try:
		from jarvis.agents import teamwork

		if teamwork.is_answering(conversation):
			teamwork.settled(conversation, errored, message)
	except Exception:
		frappe.log_error(title="finalize.ask_settled")


def _ask_session_drop(conversation: str) -> None:
	"""The turn is terminal: an answering chat's runtime session goes now, not before (``usage`` still
	reads it while the turn finalizes). One indexed read for any other chat; never raises."""
	try:
		from jarvis.agents import teamwork

		if teamwork.is_answering(conversation):
			teamwork.drop_session(conversation)
	except Exception:
		frappe.log_error(title="finalize.ask_session_drop")


def _routine_done(conversation: str) -> None:
	"""A settled turn ends the scheduled run it belongs to (best-effort, never blocks finalize)."""
	try:
		from jarvis.agents import computer_routine

		computer_routine.turn_finished(conversation)
	except Exception:
		frappe.log_error(title="finalize.routine_done")


def _agent_task_ended(conversation: str, run_id: str, errored: bool) -> None:
	"""A settled turn may be the answer of a routine's agent task (best-effort, never blocks finalize)."""
	try:
		from jarvis.agents import agent_wait

		agent_wait.turn_ended(conversation, run_id, errored)
	except Exception:
		frappe.log_error(title="finalize.agent_task_ended")


def _run_effect_once(ctx: "_Ctx", name: str, shared_binding) -> int:
	"""Claim and run one effect; returns 1 when it ran to done, else 0. Never raises."""
	run_id = ctx.run_id
	outcome, token = ts.claim_effect(run_id, name)
	# Persist the EXCLUSIVE claim (status='running' + attempt increment) so a
	# crash mid-effect still counts toward the force-done budget AND another
	# finalizer sees the live claim (never runs the same effect twice, CDX-4).
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- persist claim before effect
	if shared_binding and name == "usage" and outcome in {"done", "force_done"}:
		from jarvis.chat.collaboration_usage import mark_unavailable

		# Repair a crash after force-done committed but before the
		# explicit accounting disposition was recorded.
		mark_unavailable(shared_binding, run_id)
	# 'done' (not required / already applied), 'busy' (another finalizer holds a
	# live claim), or 'force_done' (budget spent) - skip.
	if outcome != "attempt":
		return 0
	started = time.monotonic()
	try:
		if shared_binding:
			from jarvis.chat.collaboration_finalize import run_effect

			run_effect(name, ctx)
		else:
			_RUNNERS[name](ctx)
		ts.complete_effect(run_id, name, token)
		frappe.db.commit()
		_log_finalize_timing(run_id, f"effect_{name}", started)
		return 1
	except Exception as exc:
		# Roll back this effect's uncommitted work, then RELEASE the claim back to
		# pending (CDX-4) so the next cycle retries it; claim_effect force-dones it
		# after 3 attempts. NEVER errors the turn.
		try:
			frappe.db.rollback()
		except Exception:
			pass
		try:
			ts.release_effect(run_id, name, token)
			frappe.db.commit()
		except Exception:
			pass
		frappe.log_error(
			title=f"finalize.{name}",
			message=f"run={run_id} cause={type(exc).__name__}" if shared_binding else frappe.get_traceback(),
		)
		return 0


def _log_finalize_timing(run_id: str, what: str, since: float) -> None:
	"""Latency line ``finalize <what> run_id=.. ms=..``; best-effort."""
	try:
		from jarvis.chat.latency import get_logger

		get_logger().info("finalize %s run_id=%s ms=%d", what, run_id, int((time.monotonic() - since) * 1000))
	except Exception:
		pass


def _conversation_owner(conversation: str) -> str | None:
	"""Who the turn's realtime events are addressed to. Looked up per branch rather
	than once up front so the pre-terminal early return below costs no extra read."""
	return frappe.db.get_value(CONV, conversation, "owner")


def _publish_enriched(
	run_id: str, conversation: str, owner: str | None, assistant_message: str | None
) -> bool:
	"""SUX-7: tell the client the owed enrichment for this reply is finished, so it
	drops the "Finishing..." affordance and pulls the late attachments/canvas/title in.

	One publish site for both callers: the finalize that flips ``finalizing -> done``,
	and the jarvis#681 re-delivery for a turn that was ALREADY done when this finalize
	ran. Returns whether anything was published (a turn with no assistant row, e.g. a
	turn that errored before prepare inserted one, has no message to enrich)."""
	if not (owner and assistant_message):
		return False
	ts.publish_fenced(
		owner,
		"message:enriched",
		conversation_id=conversation,
		run_id=run_id,
		message_id=assistant_message,
	)
	return True


class _Ctx:
	__slots__ = (
		"conversation",
		"errored",
		"final_reply",
		"owner",
		"payload",
		"run_id",
		"shared_binding",
		"turn",
	)

	def __init__(self, *, run_id, turn, conversation, owner, errored, payload, shared_binding=None):
		self.run_id = run_id
		self.turn = turn
		self.conversation = conversation
		self.owner = owner
		self.errored = errored
		self.payload = payload
		self.shared_binding = shared_binding
		self.final_reply = None  # the assistant row's content/error, read at most once per finalize


def _load_payload(turn: dict) -> dict:
	raw = turn.get("dispatch_payload")
	if not raw:
		return {}
	try:
		parsed = json.loads(raw)
		return parsed if isinstance(parsed, dict) else {}
	except Exception:
		return {}


def _turn_start_ms(ctx: _Ctx) -> int:
	"""Epoch-ms baseline for scoping this turn's generated-image files (#44).
	prepare stashes it; fall back to the turn's dispatching_at, then now-ish."""
	ms = ctx.payload.get("turn_start_ms")
	if ms:
		try:
			return int(ms)
		except (TypeError, ValueError):
			pass
	dt = frappe.db.get_value(TURN, ctx.run_id, "dispatching_at")
	if dt:
		try:
			return int(frappe.utils.get_datetime(dt).timestamp() * 1000)
		except Exception:
			pass
	return int(time.time() * 1000)


# --------------------------------------------------------------------------- #
# Effect runners (D1 Stage 4). Each is best-effort + idempotent by construction.
# --------------------------------------------------------------------------- #


def _effect_rich_outputs(ctx: _Ctx) -> None:
	am = ctx.turn.get("assistant_message")
	if not am:
		return
	from jarvis.chat import settlement, turn_handler

	# Pump finalization reads gateway block candidates and the marker flag from
	# the stored terminal. Old terminals can also carry media_rels for logging.
	payload = settlement._coerce_payload(frappe.db.get_value(TURN, ctx.run_id, "terminal_payload"))
	payload = payload or {}
	turn_handler.persist_rich_outputs(
		am,
		ctx.conversation,
		ctx.owner,
		ctx.run_id,
		_turn_start_ms(ctx),
		media_rels=payload.get("media_rels") or None,
		media_urls=payload.get("media_urls") or None,
		yield_continuation=bool(payload.get("yield_continuation")),
		marker_stripped=bool(payload.get("marker_stripped")),
		marker_count=payload.get("marker_count"),
		harvest_history=bool(payload.get("harvest_history")),
	)


def _effect_enrich_cards(ctx: _Ctx) -> None:
	# Fill any id-only ``jarvis-cards`` in the final reply with the record's own
	# schema fields (B), so a browse-cards block can never render as a bare id even
	# when the agent emitted an empty ``fields`` array. Skipped on an errored/
	# cancelled turn (a partial reply has no real cards). Idempotent + best-effort;
	# the ``message:enriched`` publish after all effects refreshes the client with
	# the filled content.
	if ctx.errored:
		return
	am = ctx.turn.get("assistant_message")
	if not am:
		return
	from jarvis.chat import cards_enrich

	# Read as the turn's SENDER (chat_user), not the conversation owner: the whole turn
	# pipeline scopes permission reads to the sender (prepare.py, _effect_wiki_nudge),
	# and in a shared conversation the owner may see fields the sender must not.
	read_as = ctx.payload.get("chat_user") or ctx.owner
	cards_enrich.enrich_message(am, owner=read_as)


def _effect_chat_asks(ctx: _Ctx) -> None:
	# A final reply carrying a ```jarvis-ask fence surfaces on the Approval Board.
	# Skipped for an errored/cancelled turn (a partial fence is not a real ask).
	if ctx.errored:
		return
	final = _final_reply(ctx)
	if final is None or final.get("error"):
		return
	from jarvis.chat import chat_asks

	chat_asks.materialize_from_turn(ctx.conversation, final.get("content") or "")


def _effect_file_box_sheet_seal(ctx: _Ctx) -> None:
	# A File Box run's approval sheet goes on the board once ITS turn ends - errored
	# or system-cancelled too (the proposals stay valid); a user Stop discards it.
	# Only the sheet this turn opened; a no-op read for every other conversation.
	# A completed reply's jarvis-action card goes through the File Box policy first,
	# so a master it holds lands on this turn's sheet before the seal.
	from jarvis.chat import filebox_cards, held_sheet_seal

	try:
		if not ctx.errored:
			filebox_cards.park_from_turn(ctx.conversation, ctx.turn.get("assistant_message"))
	finally:
		held_sheet_seal.seal_turn(ctx.conversation, ctx.run_id)


def _effect_macro_advance(ctx: _Ctx) -> None:
	# End an approved skill run at this terminal unless it is paused on a parked card
	# (skill "Approve & run", design §3.4). THIS is the DEFAULT pump path (the Relay
	# Pump does NOT go through turn_handler), so the clear MUST land here too
	# (correctness-C1). on_terminal_turn is internally best-effort (never raises), so
	# it is run FIRST, before its siblings below: it is self-contained and cannot
	# perturb them, whereas a sibling that deterministically raises (and the effect
	# runner then force-dones this effect) would otherwise skip the clear entirely -
	# ending it here first means that ordering accident can never strand the flag.
	from jarvis.chat import turn_message_binding

	turn_message_binding.on_terminal_turn(ctx.conversation)

	# Macro chaining + app-learning turn hook (D1 #46/#47). Runs on BOTH success and
	# error/cancel (the macro must advance/abort either way — matches legacy
	# _advance_macro). Each has its own per-run redis lock (idempotent).
	from jarvis.chat import macros

	macros.advance_after_turn(ctx.conversation, errored=ctx.errored, run_id=ctx.run_id)
	from jarvis.learning import app_analysis

	app_analysis.on_turn_end(ctx.conversation, errored=ctx.errored)


def _effect_auto_title(ctx: _Ctx) -> None:
	# Job re-gates on title=="New chat".
	from jarvis.agents import teamwork
	from jarvis.chat import title as title_mod

	if teamwork.is_answering(ctx.conversation):
		return  # an answering chat keeps its fixed title
	title_mod.enqueue_autotitle(ctx.conversation, ctx.owner)


def _effect_wiki_nudge(ctx: _Ctx) -> None:
	"""Post-turn cards: the wiki nudge, and the in-chat preference suggestion
	(which rides this effect rather than adding a new name to the
	turn_state.EFFECT_NAMES ledger). Both are fire-and-forget short-queue jobs
	that re-check every gate themselves and share one card slot per turn."""
	from jarvis.agents import teamwork
	from jarvis.chat import wiki as wiki_mod

	if teamwork.is_answering(ctx.conversation):
		return  # no nudge or preference card in a chat nobody reads
	# Nudge goes to the turn's actual sender (chat_user), not conv.owner — they
	# diverge in shared conversations. prepare stashes chat_user; fall back to owner.
	chat_user = ctx.payload.get("chat_user") or ctx.owner
	from jarvis.learning import preference_suggest

	preference_suggest.enqueue_offer(ctx.conversation, chat_user, ctx.run_id)
	if not ctx.errored:
		from jarvis.agents import routine_offer

		routine_offer.enqueue(ctx.conversation, chat_user, ctx.turn.get("assistant_message"))
	if not wiki_mod.wiki_enabled():
		return
	frappe.enqueue(
		"jarvis.chat.wiki.maybe_nudge",
		queue="short",
		conversation_id=ctx.conversation,
		user=chat_user,
		run_id=ctx.run_id,
	)


def _effect_suggest_replies(ctx: _Ctx) -> None:
	# The user's likely next messages under the reply (jarvis.chat.suggest_replies): this
	# only enqueues the short-queue job; it re-checks every gate itself. An errored /
	# cancelled turn owes no such effect (settlement's TERMINAL_EFFECTS), nor does a shared
	# chat (SHARED_FINAL_EFFECTS); the errored check is a belt for a replayed ledger.
	if ctx.errored:
		return
	from jarvis.agents import teamwork
	from jarvis.chat import suggest_replies

	if teamwork.is_answering(ctx.conversation):
		return  # no reply suggestions in a chat nobody reads

	suggest_replies.enqueue(ctx.conversation, ctx.turn.get("assistant_message"), ctx.owner)


def _effect_usage(ctx: _Ctx) -> None:
	# R-4 / §10.7: the ≤4.5s gateway poll runs HERE (off the critical path), and the
	# accrual is (turn_id)-idempotent. The guard CAS lives in THIS uncommitted txn:
	#   * poll/record succeeds -> record_turn_usage commits the guard + counters
	#     together (at-most-once);
	#   * poll raises -> the caller rolls back, UNDOING the guard, so the effect
	#     retries next cycle (never a silent permanent loss on a transient hiccup);
	#   * a later finalize replay after a committed accrual sees usage_recorded=1
	#     and no-ops (never double-count the soft monthly cap).
	#
	# Snapshot isolation: the guard, the reply-model stamp and the accrual are ONE unit,
	# taken after the poll on a fresh snapshot and replayed whole if it loses a race (the
	# settings row it accrues into is written by other turns of the same user). The unit
	# never commits before record_turn_usage's own commit, so the retry contract above
	# holds: a RETRY returns uncommitted and the runner's rollback undoes the guard.
	guard_sql = f"UPDATE `tab{TURN}` SET usage_recorded=1 WHERE name=%(r)s AND usage_recorded=0"
	if ctx.errored:
		# An errored/cancelled turn accrues no usage; the guard commits with the
		# effect (record only on a real completed run). Leave counters untouched.
		ts._run_cas(guard_sql, {"r": ctx.run_id})
		return
	if frappe.db.get_value(TURN, ctx.run_id, "usage_recorded"):
		return  # already recorded (skip the poll); the guard CAS below re-checks atomically
	session_key = ctx.payload.get("session_key") or frappe.db.get_value(CONV, ctx.conversation, "session_key")
	if not session_key:
		# CDX-6: a SUCCESSFUL (non-errored) turn with no session key cannot be attributed
		# — that is missing data, NOT legitimate zero usage. RAISE so the runner rolls the
		# guard CAS back and RELEASES the effect to pending for the next cycle; the bounded
		# force-done budget logs the undercount loudly rather than silently marking it
		# recorded with nothing accrued (the original unmapped-data loss).
		raise _UsageRetry(f"no session key for {ctx.run_id} (conversation {ctx.conversation})")
	from jarvis.chat import agent_session_pool
	from jarvis.chat import usage as _usage

	settings = frappe.get_cached_doc("Jarvis Settings")
	gateway_url = (settings.agent_url or "").replace("http://", "ws://").replace("https://", "wss://")
	with agent_session_pool.checkout(gateway_url) as sess:
		row = _usage.fetch_fresh_session_row(sess, session_key)
		# sessions.list carries no cache numbers; the transcript's per-message usage does.
		# ... and its per-message model / provider, which names who really answered.
		cache, identity = _usage.fetch_run_transcript(sess, session_key, ctx.run_id)
	# Reply length for the claude-cli output estimate: read once, BEFORE the fresh snapshot (a
	# read after it would open a new snapshot right before the guard CAS on the same Turn row),
	# outside the replayed unit, and only for a row that can use it. None on any lookup failure.
	_repair_notice_reply(ctx, identity)
	row = _usage.with_run_identity(row, identity)
	reply_chars = _usage.reply_char_count(ctx.run_id) if _usage.is_claude_cli_row(row) else None
	# The poll held the job's transaction open for up to ~4.5 s; drop that snapshot so
	# the unit below starts on the present. Nothing is pending: the runner committed its
	# claim and this effect has only read so far.
	txn.fresh_snapshot()

	def unit():
		if ts._run_cas(guard_sql, {"r": ctx.run_id}) != 1:
			return None  # already recorded: never double-count
		# jarvis#560: attribute the reply BEFORE the freshness gate below. The row names
		# the model whether or not its token counters have gone fresh yet, and an audit
		# ("which model proposed this journal entry") must not be lost to a slow counter.
		_stamp_reply_model(ctx, row)
		return _usage.record_turn_usage(
			session_key, _usage.with_run_cache(row, cache), run_id=ctx.run_id, reply_chars=reply_chars
		)

	# CDX-6: honour record_turn_usage's EXPLICIT outcome. A `retry` (stale/missing/
	# no-fresh row) must NOT permanently mark usage recorded — RAISE so the runner
	# rolls back the guard CAS above and RELEASES the effect to pending for the next
	# cycle (subject to the bounded force-done budget, which logs the undercount at
	# the cap). `recorded` / `valid_zero` return normally: the guard commits with the
	# effect (done), never double-counting the soft monthly cap on a later replay.
	outcome = txn.replay_on_conflict(unit, label=f"finalize usage {ctx.run_id}")
	if outcome is None:
		return
	if outcome == _usage.USAGE_RETRY:
		raise _UsageRetry(f"usage not fresh for {ctx.run_id} (session {session_key})")
	# The unit above committed: this turn completed, which proves the sign-in it ran on works. Clears a
	# chat-detected expiry; the runner commits this effect's done mark right after. Never raises.
	from jarvis import subscription_health

	subscription_health.note_session_row(row)


def _repair_notice_reply(ctx: _Ctx, identity: dict | None) -> None:
	"""A reply stored as a runtime notice ("Model switched from ... to ...") is replaced by the real
	answer from the run's transcript entry, or emptied when that answer is not there (yet): the
	notice is never the assistant's reply. Reads and writes one message; never raises."""
	try:
		am = ctx.turn.get("assistant_message")
		if not am:
			return
		from jarvis.chat.runtime_notices import is_runtime_notice

		current = frappe.db.get_value(MSG, am, "content")
		if not is_runtime_notice(current):
			return
		answer = ((identity or {}).get("answerText") or "").strip()
		from jarvis.chat import egress_rules

		frappe.db.set_value(
			MSG, am, "content", egress_rules.redact(answer) if answer else "", update_modified=False
		)
	except Exception:
		frappe.logger("jarvis.chat").warning("notice reply repair failed", exc_info=True)


def _stamp_reply_model(ctx: _Ctx, row: dict | None) -> None:
	"""jarvis#560: record WHICH model produced this reply, on the reply itself.

	Jarvis writes to the customer's ERP, so "which model proposed this journal
	entry" is a question an auditor or an incident review will ask about ONE
	message. A session-level field cannot answer it: a thread can switch models
	mid-conversation, and an unpinned thread can fail over without the user ever
	choosing the substitute. So the stamp lands on the assistant ROW.

	The value is whatever ``sessions.list`` attributes to this turn's session -
	see ``usage.resolved_model_identity`` for the wire shape and for why no live
	relay frame can supply it. Reading it here, off the row the usage poll just
	fetched, costs no extra RPC and keeps the transcript's credit identical to the
	per-model usage bucket this same row is billed against.

	``role='assistant'`` is in the WHERE clause, not just implied by
	``turn.assistant_message``: the field is meaningless on a user or tool row and
	a mislinked turn must not be able to write one. A blank model (no row, or a
	session the gateway does not name a model for - an agent-direct pool that
	never resolved one) leaves the row untouched rather than writing "" over a
	value an earlier finalize cycle already got right.

	``modified`` is deliberately NOT bumped: ``ChatView.elapsedOf`` still falls
	back to the ``modified - creation`` span on rows with no ``reply_duration_ms``,
	and finalize runs well after settlement, so touching it would inflate the
	duration a legacy row reports.

	Bounded by the same claim/retry envelope as the usage effect it rides in: an
	exception rolls this back with the guard CAS and the next finalize cycle
	re-reads the row. A turn that force-dones the usage effect after three stale
	reads keeps a blank model - honest, and already logged loudly by
	``fetch_fresh_session_row`` as a lost turn."""
	am = ctx.turn.get("assistant_message")
	if not am:
		return
	from jarvis.chat import usage as _usage

	model, provider = _usage.resolved_model_identity(row)
	if not model:
		return
	ts._run_cas(
		f"UPDATE `tab{MSG}` SET model=%(model)s, provider=%(provider)s WHERE name=%(m)s AND role='assistant'",
		{"model": model[:140], "provider": provider[:140], "m": am},
	)


def _effect_terminal_publish(ctx: _Ctx) -> None:
	# CDX-12 / R-5: the idempotent terminal RE-PUBLISH backstop. Settlement emits the
	# authoritative fenced terminal (run:end / run:error) immediately after its winning
	# commit (S5); if THAT one publish is lost while the socket stays nominally
	# connected, the client can keep a spinner despite durable terminal truth (no
	# reconnect/visibility event to resync). This effect re-emits the SAME terminal
	# from the durable Turn row — epoch-fenced, so the client dedupes a duplicate (it
	# already accepted a terminal at this turn's epoch) and clears the spinner on a
	# genuine miss. Runs FIRST in the effect order so the truth reconciles before the
	# slower enrichment effects.
	if not ctx.owner:
		return
	row = (
		frappe.db.get_value(
			TURN,
			ctx.run_id,
			[
				"terminal_kind",
				"terminal_payload",
				"pump_epoch",
				"last_event_seq",
				"cancel_requested",
				"was_recovered",
				"error",
				"relay_target_id",
				"assistant_message",
			],
			as_dict=True,
		)
		or {}
	)
	from jarvis.chat import settlement

	kind = row.get("terminal_kind")
	payload = settlement._coerce_payload(row.get("terminal_payload"))
	am = row.get("assistant_message") or ctx.turn.get("assistant_message")
	aborted = bool(row.get("cancel_requested")) and settlement._is_aborted_payload(kind, payload)
	if aborted:
		pub_kind, extra = "run:end", {"stopped": True}
	elif kind == "relay:error":
		err = settlement._error_text(payload) or row.get("error") or "The run ended with an error."
		pub_kind, extra = "run:error", {"error": err, "code": settlement._classify(err)}
	else:
		# relay:final success — mirror settlement's run:end (enrichment may still be
		# running; enrichment_pending=True keeps a re-delivered client waiting for the
		# eventual message:enriched instead of freezing).
		pub_kind, extra = (
			"run:end",
			{"enrichment_pending": True, "was_recovered": bool(row.get("was_recovered"))},
		)
	# C2: re-attach any live parked confirmation card on the terminal backstop too
	# (mirrors settlement), so a card missed on the live push still re-surfaces even
	# if it was the settlement publish itself that was lost.
	extra = settlement._extra_with_pending(extra, ctx.owner, ctx.conversation)
	# CDX-12: carry pump_epoch + the SAME stable terminal seq (the durable watermark)
	# settlement emitted, so the CLIENT one-shot fence recognises this as the identical
	# terminal at this run's epoch and dedupes it (no repeated announcement / reload),
	# yet still clears the spinner on a genuine settlement-publish miss. DELIBERATELY omit
	# relay_target_id so the server belt (a live-pump ownership check) is skipped: finalize
	# is not the pump, the shard may have hopped to a higher epoch since settlement, and
	# this re-publish is durable-truth of a SETTLED terminal, not a stale-writer race. The
	# client run-scoped epoch fence is the guard.
	ts.publish_fenced(
		ctx.owner,
		pub_kind,
		conversation_id=ctx.conversation,
		run_id=ctx.run_id,
		event_seq=int(row.get("last_event_seq") or 0),
		message_id=am,
		pump_epoch=row.get("pump_epoch"),
		**extra,
	)


def _effect_telemetry(ctx: _Ctx) -> None:
	# Latency summary + turn telemetry (customization discovery). Best-effort.
	reason = ctx.payload.get("redispatch_reason")
	try:
		from jarvis.chat.latency import get_logger

		fmt, args = "pump turn_finalized run_id=%s errored=%d", [ctx.run_id, int(ctx.errored)]
		if reason:
			fmt, args = fmt + " redispatch_reason=%s", [*args, reason]
		get_logger().info(fmt, *args)
	except Exception:
		pass
	if reason == empty_reply_recovery.REASON:
		_note_resend_outcome(ctx)
	try:
		from jarvis import telemetry

		# Pump-mode turns emit exactly this one line; the legacy path in turn_handler
		# emits its own line with handler wall time.
		timing = _turn_timing(ctx.turn, ctx.run_id)
		telemetry.emit_turn(
			ctx.conversation,
			ctx.run_id,
			timing["duration_ms"],
			queue_ms=timing["queue_ms"],
			approval_wait_ms=timing["approval_wait_ms"],
			active_ms=timing["active_ms"],
		)
	except Exception:
		pass
	_count_pc_handoff_goto(ctx)


def _final_reply(ctx: _Ctx) -> dict | None:
	"""The assistant row's ``content`` / ``error`` (one PK read, kept on ``ctx``), or None when
	the turn has no assistant message."""
	if ctx.final_reply is None:
		am = ctx.turn.get("assistant_message")
		if not am:
			return None
		ctx.final_reply = frappe.db.get_value(MSG, am, ["content", "error"], as_dict=True) or {}
	return ctx.final_reply


def _count_pc_handoff_goto(ctx: _Ctx) -> None:
	# Count-only telemetry: a finished reply that carries a Payment Calendar goto. Skipped
	# (no DB read at all) while the hand-off switch is off or for an errored/cancelled turn;
	# otherwise reuses the reply row an earlier effect already read. No reply text is logged.
	try:
		if ctx.errored:
			return
		from jarvis.chat.turn_handler import payment_calendar_handoff_enabled

		if not payment_calendar_handoff_enabled():
			return
		final = _final_reply(ctx)
		if final is not None and not final.get("error"):
			from jarvis import telemetry

			telemetry.record_pc_handoff_goto(final.get("content"), ctx.conversation, ctx.run_id)
	except Exception:
		pass


def _span_ms(start, end) -> int | None:
	"""Whole milliseconds from start to end, or None when either is missing or the
	span is negative (clock skew, a re-stamped start): unavailable, never a fake 0."""
	if not (start and end):
		return None
	ms = int(frappe.utils.time_diff_in_seconds(end, start) * 1000)
	return ms if ms >= 0 else None


def _approval_wait_ms(run_id: str, start, end) -> int | None:
	"""Human approval wait inside this run's window [start, end] (dispatching_at to
	terminal): each decided Pending Action's creation -> decided_at span is clamped to
	the window, and overlapping spans are merged so concurrent approvals are not double
	counted. 0 when none overlap; None when the window or a decided span is unusable."""
	if not (start and end):
		return None
	start, end = frappe.utils.get_datetime(start), frappe.utils.get_datetime(end)
	# System context (post-turn effect): no user session, so get_all is intended.
	rows = frappe.get_all(
		"Jarvis Pending Action",
		filters={"run_id": run_id, "decided_at": ["is", "set"]},
		fields=["creation", "decided_at"],
	)
	spans = []
	for r in rows:
		if _span_ms(r.creation, r.decided_at) is None:
			return None
		lo = max(frappe.utils.get_datetime(r.creation), start)
		hi = min(frappe.utils.get_datetime(r.decided_at), end)
		if hi > lo:
			spans.append((lo, hi))
	total, cur_lo, cur_hi = 0, None, None
	for lo, hi in sorted(spans):
		if cur_hi is None or lo > cur_hi:
			if cur_hi is not None:
				total += _span_ms(cur_lo, cur_hi)
			cur_lo, cur_hi = lo, hi
		else:
			cur_hi = max(cur_hi, hi)
	if cur_hi is not None:
		total += _span_ms(cur_lo, cur_hi)
	return total


def _turn_timing(turn: dict, run_id: str) -> dict:
	"""Measured spans from the turn's own stamps (read once by run_finalize).
	duration_ms is run:start (dispatching_at) to the terminal, the baseline
	reply_duration_ms uses, and INCLUDES human approval wait; approval_wait_ms is
	that wait and active_ms is duration_ms minus it. queue_ms is enqueue to dispatch;
	dispatching_at is kept/re-stamped on recovery re-dispatch, so queue_ms includes
	recovery time. A missing stamp gives None, never a fabricated zero."""
	duration_ms = _span_ms(turn.get("dispatching_at"), turn.get("terminal_observed_at"))
	approval_wait_ms = _approval_wait_ms(run_id, turn.get("dispatching_at"), turn.get("terminal_observed_at"))
	active_ms = None
	if duration_ms is not None and approval_wait_ms is not None and approval_wait_ms <= duration_ms:
		active_ms = duration_ms - approval_wait_ms
	return {
		"duration_ms": duration_ms,
		"queue_ms": _span_ms(turn.get("enqueued_at"), turn.get("dispatching_at")),
		"approval_wait_ms": approval_wait_ms,
		"active_ms": active_ms,
	}


def _note_resend_outcome(ctx: _Ctx) -> None:
	"""The outcome line of a turn sent again for an empty reply. Best-effort."""
	try:
		row = frappe.db.get_value(TURN, ctx.run_id, ["relay_target_id", "error"], as_dict=True) or {}
		state = ctx.turn.get("state")
		empty_reply_recovery.note_outcome(
			run_id=ctx.run_id,
			conversation=ctx.conversation,
			state=state,
			relay_target_id=row.get("relay_target_id"),
			code=classify_error_text(row.get("error")) if state == "errored" else "",
		)
	except Exception:
		pass


_RUNNERS = {
	"terminal_publish": _effect_terminal_publish,
	"rich_outputs": _effect_rich_outputs,
	"enrich_cards": _effect_enrich_cards,
	"chat_asks": _effect_chat_asks,
	"file_box_sheet_seal": _effect_file_box_sheet_seal,
	"macro_advance": _effect_macro_advance,
	"auto_title": _effect_auto_title,
	"wiki_nudge": _effect_wiki_nudge,
	"suggest_replies": _effect_suggest_replies,
	"usage": _effect_usage,
	"telemetry_flush": _effect_telemetry,
}
