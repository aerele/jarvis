"""WP-1c — the Relay Pump reactor (the heart of the managed-relay transport).

One leased supervisor per ``(site, relay_target_id)`` drains every turn on a
container over ONE multiplexed WebSocket (WP-1b's :class:`RelayMux`), driving the
durable turn-state machine (WP-1a's ``turn_state`` CAS library) forward. This
module is the D6 lifecycle: bounded 60-120s hops on ``long``, hop = mini-takeover
(epoch bump + adopted-turn re-stamp EVERY hop), snapshot reconcile on every
start/reconnect, full-credit admission at promote under the shard lock,
idle-exit conditional release, DB-disconnect bounded-backoff parking, and the one
shared lease-loss exit.

Binding contract (read in order):
  * implementation/wp-d/D6-lifecycle-diagrams.md (AMENDED) — cold start, the
    idle-exit/send race (act-on-affected-rows, OAR-12), hop handoff with a FRESH
    job id, SIGTERM warm shutdown, the 240s scheduler backstop, DB-disconnect park.
  * implementation/wp-d/D3-cas-pseudocode.md (AMENDED) — shard-lock admission at
    promote (Race 2), the settlement transaction (Race 3), reservation lifecycle.
  * implementation/wp-d/D2-schema-transitions.md (AMENDED) — the transition table
    ``turn_state`` implements; the watchdog's PER-STATE actions (finalizing ⇒
    re-enqueue finalize only, R-13; PREPARE_DEADLINE_S=300; queued age-out).
  * Binding spec §10.4 (pump control jobs ride ``long`` UNCONDITIONALLY), §10.5
    (hop = mini-takeover), §10.6 (state-machine corrections), §8-E (sender-driven
    ``ensure_pump`` PRIMARY; fresh job id per hop — the frappe dedupe trap; the
    240s scheduler backstop).
  * spikes/S4-turn-queue-cache.md (why pump jobs → ``long``) + S2 (ack semantics).

HARD INVARIANTS:
  * EVERY turn mutation goes through ``turn_state`` (no raw CAS SQL here); every
    realtime publish goes through ``turn_state.publish_fenced`` AFTER a winning
    commit. A pump-owned CAS that affects 0 rows AND whose epoch no longer matches
    routes through the ONE shared ``lease_lost_exit`` (stop reading, no publishes,
    hop returns).
  * Pump control jobs (hops, watchdog-triggered starts) ALWAYS enqueue to
    ``long`` with an EXPLICIT ``timeout=180`` and a FRESH job id per hop (§10.4,
    S4 — a dead ``jarvis_chat`` queue can look provisioned for ~420-480s, longer
    than a hop; ``long`` always has a live consumer).
  * The commit-first REPEATABLE-READ shard-lock discipline at every control-row
    lock site: ``turn_state._lock_shard`` commits to start a fresh transaction so
    the ``SELECT ... FOR UPDATE`` is the first statement and the credit COUNT that
    follows takes its snapshot AFTER the prior holder committed. Canonical lock
    order (OAR-6): control(shard) -> conversation -> turn -> message.

DEADLOCK-REPLAY SAFETY (Frappe replays a deadlocked job up to 5x): the hop body
is replay-safe BY CONSTRUCTION. Every effect is either a ``turn_state`` CAS keyed
by ``state+version(+pump_epoch)`` or an idempotent effect keyed by
``(turn, effect)`` / the ``run_id`` PK, so a replayed slice re-applies nothing
already committed — a replayed delta CAS sees the advanced watermark and affects 0
rows; a replayed settlement sees ``finalizing`` and affects 0 rows; a replayed
promote sees ``reserved=1`` and affects 0 rows; a replayed seed collides on the
``run_id`` PK. The mux/WS is rebuilt fresh each hop, so a replay never doubles a
socket. Nothing outside a ``turn_state`` CAS or an idempotency-keyed effect is
mutated on the hot path.

SIGTERM / warm shutdown (D6 §4): a hop finishes its current slice, commits, and
releases the lease cleanly, all inside the supervisor ``stopwaitsecs`` budget
because a hop is at most 120s. The queue-timeout ladder is comfortable
everywhere: 180 (SIGALRM ``timeout=``) < 240 (v16 monitor kill) < 1560 (``long``
``stopwaitsecs``).

WP-1c is DRIVEN BY TESTS ONLY. Production callers (api.py / turn_handler.py /
actions_api.py) are wired in WP-1d/e. The two WP-1d seams (prepare dispatcher +
settlement/finalize invoker) are injectable via :class:`PumpDeps` and default to
minimal-but-correct in-module implementations so the pump is exercisable and
correct standalone; WP-1d replaces them with the full prepare/finalize jobs.
"""

from __future__ import annotations

import json
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone

import frappe
from frappe.query_builder import CustomFunction
from frappe.query_builder.functions import Coalesce

from jarvis import compat
from jarvis.chat import egress_rules, empty_reply_recovery, txn
from jarvis.chat import turn_state as ts
from jarvis.chat.agent_client import (
	IO_GATE_WAIT_S,
	IO_WRITE_TIMEOUT_S,
	YIELD_CONTINUATION_WAIT_S,
	SendNotStarted,
)
from jarvis.chat.collaboration_ownership import executor_clause, legacy_clause
from jarvis.chat.relay_mux import LaneHandler, RelayMux
from jarvis.exceptions import AgentUnreachableError, SiteIsCopyError

TURN = "Jarvis Chat Turn"
PUMP = "Jarvis Relay Pump"
MSG = "Jarvis Chat Message"
CONV = "Jarvis Conversation"

# --------------------------------------------------------------------------- #
# Constants (from the amended D6 / RULINGS-PA §10.4)
# --------------------------------------------------------------------------- #

# Pump control jobs ALWAYS ride `long` (S4 / R-19 / §10.4): guaranteed consumer.
PUMP_QUEUE = "long"

# Hop budget ladder (R-18 / §10.4). Soft budget = when to hand off; hard deadline
# = the last moment a slice may start; explicit RQ timeout = the SIGALRM ceiling.
SOFT_HOP_BUDGET_S = 90
HARD_HOP_DEADLINE_S = 120
HOP_TIMEOUT_S = 180

# GAP 3: a pump that keeps its lease alive but makes no PROGRESS (loop_heartbeat_ts;
# turn_state._progress_stale) for this long is WEDGED — the watchdog force-takes it
# over. 2x the soft hop budget: a healthy pump advances progress well within one hop.
PROGRESS_STALE_S = 2 * SOFT_HOP_BUDGET_S

# Loop heartbeat + lease renew cadence (distinct signals, Amendment E). Both are
# written at most this often (a slice is ~sub-second, so we gate them).
HEARTBEAT_INTERVAL_S = 10

# GAP 1 (Track B): the Default key stamped when watchdog() reaches completion. The bench
# heartbeat reports (now - this); the control plane can tell a watchdog cron that stopped
# running/completing (age grows while the scheduler otherwise ticks) from a dead scheduler
# (the heartbeat cron stops too). Per-shard recovery failures are swallowed + continue, so
# the completion stamp stays fresh through them — that symptom is caught by the turn-age
# signal, not this one.
WATCHDOG_LAST_COMPLETED_KEY = "jarvis_pump_watchdog_last_completed"

# How long a slice blocks on the mux for buffered frames before re-checking the
# lease / budget. Small so budgets + SIGTERM are honored promptly.
SLICE_BLOCK_S = 0.2

# chat.send ack window. Longer than the mux default so a busy accept path still
# acks; on expiry the mux raises the `ack-timeout` sentinel → park recovering.
ACK_TIMEOUT_S = 15.0

# R2: a successor hop finds a turn claimed (`dispatching`) whose chat.send ack died with
# the previous hop. It sends the same request again under the same idempotency key: the
# runtime answers a repeated key from its record of the first request and never starts a
# second run ("being admitted, retry" while it still admits, then `in_flight` or the
# cached ack). "Being admitted, retry" is retried every ADOPT_RETRY_S within the ack
# window; any other refusal, or no answer, parks the turn `recovering` (ack-timeout). A claim older than
# ADOPT_MAX_AGE_S (the pump was gone for minutes) is parked, not sent again. The runtime
# keeps a finished key in memory for 300 s (DEDUPE_TTL_MS) and after that answers a
# repeat from the transcript's `<key>:user` entry; the age limit stays inside the memory
# window with margin all the same.
ADOPT_RETRY_S = 1.0
ADOPT_MAX_AGE_S = 240

# #773 per-write lease admission. A gateway write may wait IO_GATE_WAIT_S (5) for the
# socket and take IO_WRITE_TIMEOUT_S (10) to finish. It is started only when that,
# plus IO_PRESEND_SLACK_S for the DB work between the check and the send, ends before
# the LOCAL lease bound minus LEASE_IO_MARGIN_S (clock/renew margin) and
# SLICE_TAIL_RESERVE_S (the rest of the slice up to its renew). With LEASE_TTL_S=30
# that admits writes while the lease is at most 7s old; a slice that cannot admit a
# write defers it (no side effect) and forces a renew at its end.
LEASE_IO_MARGIN_S = 3
SLICE_TAIL_RESERVE_S = 4
IO_PRESEND_SLACK_S = 1

# DB-disconnect bounded backoff (D6 §6): after this many CONSECUTIVE slice-level
# operational errors the pump PARKS the affected turns and exits (never spins).
DB_BACKOFF_ATTEMPTS = 5
# A slice step that keeps losing the same snapshot race: pause a little longer each time
# (0.05 s, 0.10 s, ...) and after this many in a row stop retrying in place.
WRITE_CONFLICT_ATTEMPTS = 5
WRITE_CONFLICT_BACKOFF_S = 0.05
DB_BACKOFF_BASE_S = 0.2
DB_BACKOFF_CAP_S = 2.0

# Recovery budget: a turn stuck in `recovering` past this (from
# recovery_started_at) is driven to `errored` by the watchdog (D2 row 24).
RECOVERY_BUDGET_S = 600

# Pre-claim dispatch deadline (OARF-4): a turn that RESERVED a credit at promote
# but whose prepare never CLAIMED it (lost enqueue / `long` saturation / a crash
# before claim_preparing) is reclaimed back to `queued reserved=0` FOR RETRY at
# this short deadline (from enqueued_at), well under both the 900s reserve TTL and
# the 900s queued age-out. Reclaim (retry) WINS over age-out (cancel) for a
# reserved turn: a turn that was admitted + given a credit must not be cancelled
# for a starvation that was not its fault.
PREPARE_DISPATCH_DEADLINE_S = 120

# Bench-side delta batcher cadence (OARF-6 / D1 #28): the legacy
# `_AssistantContentBatcher` relocated INTO the lane handler — per-frame
# commit+publish becomes one commit+publish per N frames OR every INTERVAL ms
# (whichever trips first), coalescing agent's ~150ms cumulative mirrors. The
# first delta always flushes immediately (first-token latency, C1). C3
# (flush_gap_ms) measures the resulting cadence.
_DELTA_BATCH_SIZE = 10
_DELTA_BATCH_INTERVAL_MS = 250

# Admission safety reserve (§10.1 — heartbeats self-defer, so default 0).
SAFETY_RESERVE = 0

# CDX-11 conservative admission when the gateway snapshot (foreign-usage visibility)
# is degraded. A failed snapshot keeps the LAST-KNOWN foreign count for this long
# (never fail-open to zero); once the last-known is ALSO stale, visibility is UNKNOWN and
# admission FAILS CLOSED — ZERO new promotions until a snapshot succeeds again (the
# earlier cap-1 compromise is dropped: with an invisible foreign run any positive local
# admission can oversubscribe the container). In-flight turns are unaffected; a loud
# telemetry warning fires while held. Capacity is refreshed on the mid-hop cadence by
# the CDX-17 issue-and-poll snapshot (never a blocking re-snapshot).
GATEWAY_ACTIVE_TTL_S = 60
SNAPSHOT_REFRESH_S = 30
# Retained constant (referenced by tests/telemetry); the cap-1 reduced-admission path it
# once fed is removed — unknown visibility now fails fully closed (zero promotions).
CONSERVATIVE_CAP_SAFETY = 1

# Redis lease-mirror TTL (fast NO-OP path only; MariaDB is authoritative, R-17).
LEASE_MIRROR_TTL_S = 30

# CDX-1 transport-exit successor budget. A non-handoff loop exit (transport_closed /
# no_transport) with live work releases the lease (epoch-guarded) and enqueues an
# IMMEDIATE successor, up to this many consecutive transport retries. frappe.enqueue
# exposes no delayed/scheduled enqueue (no enqueue_in/at; the RQ job scheduler is not
# run by the bench workers), so the ruled '5s/15s/45s' time-delay is realized as a
# bounded fast-retry COUNT paced by the AgentSession connect timeout, then a
# fall-through to the watchdog-cron / sender ``ensure_pump`` revival for a sustained
# outage. This preserves the hard invariant (never exit successor-less with live
# work, within the budget) without a hot reconnect loop. See PUMP-RUNBOOK.md §CDX-1.
TRANSPORT_RETRY_MAX = 4

# SUXF-3: the ``run:recovering`` reason slug for a park caused by the transport
# fast-retry budget running out (the gateway is provably unreachable, e.g. its
# container was bounced under a live turn). A slug, not user-facing prose — ChatView
# renders its own "interrupted" banner copy off the event.
_TRANSPORT_LOST_REASON = "transport-lost"
# M-01: the same park when the budget ran out on hops that CRASHED (not a lost socket),
# so operators can tell a code fault from a gateway outage.
_HOP_CRASHED_REASON = "hop-crashed"

# Injection seams for timing (tests monkeypatch to remove real waits).
_monotonic: Callable[[], float] = time.monotonic
_sleep: Callable[[float], None] = time.sleep


# --------------------------------------------------------------------------- #
# Pump-mode routing flags (§10.9 — the managed relay transport)
# --------------------------------------------------------------------------- #
#
# The Relay Pump is Jarvis's DEFAULT managed transport, so the per-site flag
# `jarvis_pump_enabled` (frappe.conf) reads ABSENCE as ON:
#   * UNSET / None (the default) OR any truthy value  = ON — the pump owns new-turn
#     dispatch. An under-provisioned site meets the pump BY DEFAULT (watch for the
#     `provision_warning` telemetry / §8-I error log — see PUMP-RUNBOOK.md §6).
#   * an EXPLICIT falsy value (0, "0", false, "off", "no", "")  = OFF / INERT — the
#     kill switch: byte-identical legacy dispatch, and ensure_pump + the watchdog are
#     a total no-op (OARF-1). ABSENCE is NEVER this opt-out.
#   * the sentinel 'draining'  = no NEW pump admissions (new turns fall through to
#     legacy) while the pump keeps draining its existing Turn rows to terminal.
# Independent of `jarvis_phase0_admission_enabled` (pump ON implies admission
# semantics INSIDE the machine).
#
# `_pump_flag_explicit_off` is the ONE place the absent-vs-explicit-0 distinction is
# decided, so every predicate below shares it verbatim — the kill switch means the
# same thing to each (HARD invariant: absent and explicit-0 must never diverge in a
# way that weakens the kill switch).

# Explicit falsy conf values that DISABLE the pump (the kill switch). Note "0" is a
# truthy Python string, so this set — not bare truthiness — is what makes a string
# "0"/"false" count as off.
_PUMP_EXPLICIT_OFF_VALUES = frozenset({"0", "false", "no", "off", ""})


def _pump_flag_explicit_off(flag) -> bool:
	"""True ONLY for an EXPLICIT falsy value of ``jarvis_pump_enabled`` (the kill
	switch): ``0`` / ``"0"`` / ``False`` / ``"false"`` / ``"off"`` / ``"no"`` /
	``""``. An ABSENT flag (``None``) is the managed DEFAULT (pump ON) and is NEVER
	explicit-off — this is the ONE decision every predicate below shares verbatim."""
	if flag is None:
		return False
	return str(flag).strip().lower() in _PUMP_EXPLICIT_OFF_VALUES


def _pump_flag_draining(flag) -> bool:
	"""True ONLY for the explicit ``'draining'`` sentinel (unaffected by default-ON)."""
	return flag is not None and str(flag).strip().lower() == "draining"


# --------------------------------------------------------------------------- #
# CDX-10 — DB-AUTHORITATIVE transport mode (the fenced dispatch decision)
# --------------------------------------------------------------------------- #
#
# The site_config flag `jarvis_pump_enabled` is copied into `frappe.local.conf` ONCE at
# request initialization (frappe.init) and is NOT refreshed when an operator flips it
# mid-flight (update_site_config rewrites the JSON + clears caches but never rewrites an
# already-initialized request's local copy). So a request that chose a route, then paused
# on the shard lock across a cutover, would decide on a STALE conf snapshot. The fix: the
# per-shard `Jarvis Relay Pump.transport_mode` column IS the fenced decision value. Every
# dispatch-DECIDING read (accept_or_queue's pump branch, _dispatch_turn's enqueue-boundary
# re-check) reads that ROW under the shard control-row FOR UPDATE it already holds; the
# conf flag is the operator-facing MIRROR only. Cheap NON-deciding readers (watchdog gating,
# telemetry, the callers' fast entry hints) keep reading conf as before — the `from_db`
# path below is used ONLY at the two fenced points.

# transport_mode values.
_MODE_PUMP = "pump"
_MODE_DRAINING = "draining"
_MODE_LEGACY = "legacy"


def _config_transport_mode() -> str:
	"""Derive the transport_mode a shard SHOULD have from the site_config flag (the
	initial/reconcile source). Shares ``_pump_flag_explicit_off`` verbatim so absent-vs-
	explicit-0 never diverges from the conf predicates."""
	flag = frappe.conf.get("jarvis_pump_enabled")
	if _pump_flag_explicit_off(flag):
		return _MODE_LEGACY
	if _pump_flag_draining(flag):
		return _MODE_DRAINING
	return _MODE_PUMP


def _row_transport_mode(target: str) -> str:
	"""Read the shard control row's ``transport_mode`` — the DB-authoritative decision.
	Callers at the fenced points already hold that row FOR UPDATE, so this non-locking
	read (in the same txn) sees the latest committed value + any own-txn write. An EMPTY
	value (a pre-migration / not-yet-reconciled row) falls back to the config-derived mode
	WITHOUT writing — that fallback is only ever hit before any cutover, when conf and the
	row agree anyway; a committed cutover always leaves the row non-empty."""
	tm = frappe.db.get_value(PUMP, target, "transport_mode")
	if not tm:
		return _config_transport_mode()
	return str(tm).strip().lower()


def reconcile_transport_mode(target: str) -> str:
	"""Boot/reconcile (ruling): derive the row's initial transport_mode from the config
	flag ONCE when it is empty (a fresh row, or a pre-migration one), and persist it so the
	ROW becomes authoritative thereafter. Idempotent — a non-empty row is returned as-is,
	never re-derived from conf (that would let the file re-decide). Ensures the row exists
	first. Best-effort; commits its own write. Called from ``ensure_pump``/``watchdog``."""
	from jarvis.chat import turn_state as _ts

	_ts._ensure_control_row(target)
	tm = frappe.db.get_value(PUMP, target, "transport_mode")
	if tm:
		return str(tm).strip().lower()
	derived = _config_transport_mode()
	try:
		frappe.db.set_value(PUMP, target, "transport_mode", derived, update_modified=False)
		frappe.db.commit()
	except Exception:
		frappe.db.rollback()
	return derived


def set_transport_mode(target: str, mode: str) -> int:
	"""Deliberately change the shard's transport_mode under the shard control-row lock the
	CALLER already holds (pump_cutover_execute), advancing ``mode_epoch`` by 1 so the change
	is observable/orderable (CDX-10). No commit here — the caller commits the flip atomically
	(or rolls it back on a straggler/fault). Returns the new mode_epoch (best-effort read)."""
	from jarvis.chat.collaboration_ownership import require_drained_for_mode

	require_drained_for_mode(target, mode)
	frappe.db.sql(
		"""UPDATE `tabJarvis Relay Pump` SET transport_mode=%(m)s, mode_epoch=mode_epoch+1
		WHERE relay_target_id=%(t)s""",
		{"m": mode, "t": target},
	)
	# CDX-21: drop the lifecycle gate's TTL cache so a same-process ensure_pump/watchdog sees the
	# deliberate change immediately rather than waiting out the 5s window.
	_LIFECYCLE_MODE_CACHE.pop(target, None)
	return int(frappe.db.get_value(PUMP, target, "mode_epoch") or 0)


def pump_mode_active(from_db: bool = False, target: str | None = None) -> bool:
	"""True when the Relay Pump owns NEW turn dispatch on this bench: the per-site
	``jarvis_pump_enabled`` flag is NOT an explicit-off kill switch AND not
	``'draining'``. The pump is the DEFAULT transport, so an UNSET flag is ACTIVE —
	only an explicit ``0``/``false`` disables it. Cheap conf read.

	``from_db=True`` (CDX-10, the FENCED path): read ``transport_mode`` from the shard
	control ROW instead of the request-local conf snapshot — the caller MUST already hold
	that row FOR UPDATE. Used only at the two dispatch-deciding points; every other reader
	keeps the cheap conf read."""
	if from_db:
		return _row_transport_mode(target or "default") == _MODE_PUMP
	flag = frappe.conf.get("jarvis_pump_enabled")
	return not (_pump_flag_explicit_off(flag) or _pump_flag_draining(flag))


def pump_draining(from_db: bool = False, target: str | None = None) -> bool:
	"""True when the shard is DRAINING: NO new pump admissions (new turns fall through
	to the legacy path), while the pump keeps draining its existing Turn-row turns to
	terminal (OAR-11 coexistence). Draining is ALWAYS an explicit sentinel, so the
	default-ON inversion does not touch it. ``from_db=True`` reads the fenced ROW
	(caller holds the shard lock)."""
	if from_db:
		return _row_transport_mode(target or "default") == _MODE_DRAINING
	return _pump_flag_draining(frappe.conf.get("jarvis_pump_enabled"))


def pump_configured(from_db: bool = False, target: str | None = None) -> bool:
	"""True when the pump is on in ANY form (active OR draining) — i.e. NOT the
	explicit-off kill switch. The pump is the DEFAULT transport, so an
	UNSET flag IS configured; only an explicit falsy value (``0``/``"0"``/``false``)
	makes it INERT (OARF-1: ``ensure_pump`` + ``watchdog`` no-op). Once configured, the
	pump OWNS every ``Jarvis Chat Turn`` row, so Phase-0 admission's promote/sweep step
	back (they must never legacy-dispatch or reconcile a pump-owned Turn row) — the
	coexistence discriminator that keeps the two machines from fighting over the same
	rows. ``from_db=True`` (CDX-10) reads the fenced ROW (caller holds the shard lock);
	configured == transport_mode is NOT ``legacy``."""
	if from_db:
		return _row_transport_mode(target or "default") != _MODE_LEGACY
	return not _pump_flag_explicit_off(frappe.conf.get("jarvis_pump_enabled"))


def transport_predicates_from_row(target: str) -> dict:
	"""Sweep note (contention): read the shard control ROW's ``transport_mode`` EXACTLY ONCE
	(the caller holds it FOR UPDATE) and derive the fenced predicates from that single value —
	instead of ``turn_machine_enabled(from_db)`` + ``pump_mode_active(from_db)`` each re-reading
	the row while the site-wide admission lock is held. Returns ``pump_active`` / ``configured``
	(== not the legacy kill switch) so ``accept_or_queue`` can compute BOTH ``pump_mode`` and
	``machine_active`` from one read."""
	mode = _row_transport_mode(target)
	return {
		"mode": mode,
		"pump_active": mode == _MODE_PUMP,
		"configured": mode != _MODE_LEGACY,
	}


# CDX-21 — the non-fenced lifecycle gates (ensure_pump / watchdog) read the AUTHORITATIVE row,
# never the site_config mirror. A tiny in-process TTL cache keeps ensure_pump (called after
# EVERY durable send) from adding a row read per turn; 5s bounds how late a committed cutover is
# observed by the lifecycle machinery (the fenced accept/dispatch decisions are ALWAYS exact —
# they read the row under the shard lock). This closes the split the review flagged: with the
# gate reading the row, a mirror that briefly disagrees can never make the pump go inert while
# the fenced accept still admits pump-owned turns.
DEFAULT_TARGET = "default"
_LIFECYCLE_MODE_CACHE: dict[str, tuple[str, float]] = {}
_LIFECYCLE_CACHE_TTL_S = 5.0


def _lifecycle_row_mode(target: str) -> str:
	import time as _t

	now = _t.monotonic()
	ent = _LIFECYCLE_MODE_CACHE.get(target)
	if ent and ent[1] > now:
		return ent[0]
	mode = _row_transport_mode(target)
	_LIFECYCLE_MODE_CACHE[target] = (mode, now + _LIFECYCLE_CACHE_TTL_S)
	return mode


def transport_mode(target: str | None = None) -> str:
	"""The shard's transport mode by its AUTHORITATIVE row: ``pump``, ``draining`` or
	``legacy``. The public reader for code that must know which of the three it is and
	decides no dispatch: ``pump_mode_active()`` reads the config mirror (written after
	the row, best-effort), its ``from_db`` form needs the shard row lock, and
	``pump_lifecycle_configured`` is also true while draining.

	An UNLOCKED read, through the 5s lifecycle cache. Its one caller, the macro
	reconcile check, acts on a run only in ``pump`` mode: a stale answer costs it one
	tick, and a wrong "go" sends at most the step that was due anyway, once (the
	accept gate re-decides under the lock, and a step's turn has a fixed id). A value
	that is none of the three reads as ``draining``, which is what the fenced
	predicates make of it (not active, not the kill switch)."""
	mode = _lifecycle_row_mode(target or DEFAULT_TARGET)
	return mode if mode in (_MODE_PUMP, _MODE_DRAINING, _MODE_LEGACY) else _MODE_DRAINING


def pump_lifecycle_configured(target: str) -> bool:
	"""CDX-21 gate for ensure_pump/watchdog: configured == the ROW is not the ``legacy`` kill
	switch. Row-authoritative (5s TTL read-through), REPLACING the old config-based
	``pump_configured()`` so the lifecycle machinery can never disagree with the fenced
	accept. When the row is momentarily out of sync with the config mirror, the accept
	gate (row) and this gate (row) still agree — no strand."""
	return _lifecycle_row_mode(target) != _MODE_LEGACY


def _kill_switch_engaged(target: str) -> bool:
	"""CDX-21 (Residual B) — the pump kill switch: the shard's AUTHORITATIVE row mode is
	``legacy``. Read THROUGH the 5s lifecycle cache (the same cache the lifecycle gates use, which
	codex accepted), so a mid-hop ``pump -> legacy`` change is observed within the cache TTL —
	giving the explicit stop bound the prompt requires: kill latency <= cache TTL + the current
	slice. ``draining`` is NOT the kill switch (the pump keeps draining its in-flight turns to
	terminal, only refusing NEW work — current semantics), so ONLY an explicit ``legacy`` row halts
	succession."""
	return _lifecycle_row_mode(target) == _MODE_LEGACY


def _halt_for_kill_switch(ctx: "PumpContext") -> None:
	"""CDX-21 (Residual B) — the row flipped to ``legacy`` (kill switch) mid-hop. Release the lease
	WITHOUT enqueuing a successor and PARK the shard's in-flight turns ``recovering`` so
	Phase-0/legacy takes over ownership per the coexistence rules: the legacy Message-row recovery
	cron (``turn_recovery.recover_pending_turns``) finalizes the parked turns from the gateway
	transcript, and a ``recovering`` Turn row holds no admission credit. Park BEFORE releasing so the
	recovering marks are written while this hop still holds the epoch. Epoch-guarded: a stale hop
	whose epoch a takeover already bumped releases nothing (``lease_handoff`` matches 0 rows) — the
	new owner, which will ITSELF re-check the row at its own hop start, drives the decision."""
	target = ctx.relay_target_id
	next_hop = ctx.hop_counter + 1
	holder = f"jarvis-pump::{ctx.site}::{target}::hop{next_hop}"
	_park_affected_recovering(ctx)
	if ts.lease_handoff(target, ctx.epoch, next_hop, holder):
		_clear_lease_mirror(target)
	_telemetry("kill_switch_release", target=target, hop=ctx.hop_counter, epoch=ctx.epoch)


def _mirror_value_for_mode(mode: str):
	"""The site_config ``jarvis_pump_enabled`` MIRROR value for a row transport_mode:
	pump -> remove the key (absence = managed default ON), draining -> 'draining', legacy -> 0."""
	return {_MODE_PUMP: "None", _MODE_DRAINING: "draining", _MODE_LEGACY: 0}.get(mode, "None")


def _set_mirror_mismatch(target: str, val: int) -> None:
	"""Raise/clear the durable operator signal that the config mirror diverged from the row.
	Best-effort; writes only on change so it never churns the row."""
	try:
		cur = frappe.db.get_value(PUMP, target, "mirror_mismatch")
		if int(cur or 0) != int(val):
			frappe.db.set_value(PUMP, target, "mirror_mismatch", int(val), update_modified=False)
			frappe.db.commit()
	except Exception:
		pass


def reconcile_config_mirror(target: str) -> bool:
	"""CDX-21 — the shard ROW's ``transport_mode`` is the operational truth; ``site_config`` is an
	asynchronously reconciled operator MIRROR. Each watchdog cycle, compare the file's config-
	derived mode to the row; if they disagree (a mirror write failed, or a crash cut between the
	row commit and the mirror write), idempotently REWRITE the file from the row, raise the
	mismatch flag, and emit a ``transport_mode_mismatch`` telemetry warning WHILE they differ.
	When they agree, clear the flag. Returns True when a mismatch was found/repaired. Never
	raises out — the mirror is cosmetic/operator-facing; the row already decides."""
	try:
		row_mode = _row_transport_mode(target)
		conf_mode = _config_transport_mode()
		if row_mode == conf_mode:
			_set_mirror_mismatch(target, 0)
			return False
		from frappe.installer import update_site_config

		_telemetry("transport_mode_mismatch", target=target, row_mode=row_mode, conf_mode=conf_mode)
		update_site_config("jarvis_pump_enabled", _mirror_value_for_mode(row_mode))
		_set_mirror_mismatch(target, 1)
		return True
	except Exception:
		frappe.log_error(title="pump.reconcile_config_mirror", message=frappe.get_traceback())
		return False


def mirror_config_from_row(target: str, mode: str) -> bool:
	"""CDX-21 — write the operator-facing config mirror AFTER the row is durably committed (the
	new ordering: row+epoch UPDATE, COMMIT, THEN this best-effort mirror). A failure here NEVER
	unwinds the committed row — it logs, raises the mismatch flag, and emits telemetry; the
	watchdog's ``reconcile_config_mirror`` repairs the file on its next cycle. Returns True on a
	mirror-write FAILURE (mismatch). Never raises."""
	from frappe.installer import update_site_config

	try:
		update_site_config("jarvis_pump_enabled", _mirror_value_for_mode(mode))
		_set_mirror_mismatch(target, 0)
		# Refresh the lifecycle cache immediately so a same-process reader sees the new mode
		# without waiting out the TTL (the row is already authoritative regardless).
		_LIFECYCLE_MODE_CACHE.pop(target, None)
		return False
	except Exception:
		_set_mirror_mismatch(target, 1)
		_telemetry("transport_mode_mismatch", target=target, mode=mode, phase="mirror_write_failed")
		frappe.log_error(
			title="pump mirror write failed (row is authoritative)", message=frappe.get_traceback()
		)
		return True


# Operational-error tuple for the DB-disconnect park path (frappe.db exposes the
# driver's exception classes; resolved lazily so import never needs a live DB).
def _operational_errors() -> tuple[type[BaseException], ...]:
	errs: list[type[BaseException]] = []
	for name in ("OperationalError", "InterfaceError"):
		exc = getattr(frappe.db, name, None) if getattr(frappe, "db", None) else None
		if isinstance(exc, type) and issubclass(exc, BaseException):
			errs.append(exc)
	return tuple(errs) or (Exception,)


# --------------------------------------------------------------------------- #
# Wake bus — RAW redis client with an EXPLICIT site key (RedisWrapper BRPOP trap)
# --------------------------------------------------------------------------- #
#
# frappe's RedisWrapper prefixes `lpush`/`rpop` via `make_key` but NOT the raw
# `brpop` command (HANDOFF §6 gotcha). To make LPUSH and the pop AGREE no matter
# which wrapper method is used, we go through `execute_command` (the un-wrapped
# redis.Redis path) with a fully-explicit, site-scoped key we build ourselves. A
# LOST wake entry costs at most one tick, never a turn — the pump scans `queued`
# rows on wake and on every watchdog tick regardless (§3 v1 amendment).


def _wake_key(target: str) -> str:
	db = (frappe.local.conf.get("db_name") if getattr(frappe, "local", None) else None) or frappe.local.site
	return f"{db}|jarvis:pump:commands:{target}"


def lpush_wake(target: str, run_id: str) -> None:
	"""Best-effort wake signal (called by accept_send AFTER its durable commit,
	§10.6). Raw client + explicit key so it pairs with :func:`drain_wake`."""
	try:
		frappe.cache().execute_command("LPUSH", _wake_key(target), run_id)
	except Exception:
		pass


def drain_wake(target: str, max_items: int = 512) -> list[str]:
	"""Drain the wake bus (RPOP loop, non-blocking) via the RAW client + explicit
	key. Returns the run_ids signalled (advisory only — the pump scans `queued`
	rows anyway, so a lost/duplicate wake is harmless)."""
	out: list[str] = []
	try:
		conn = frappe.cache()
		key = _wake_key(target)
		for _ in range(max_items):
			val = conn.execute_command("RPOP", key)
			if val is None:
				break
			out.append(val.decode() if isinstance(val, bytes) else str(val))
	except Exception:
		pass
	return out


# --------------------------------------------------------------------------- #
# Wake thread — the accept wake-bus as an EVENT-DRIVEN block interrupt (C1)
# --------------------------------------------------------------------------- #
#
# WP-2 Stage B found warm first-token ~+513ms over legacy: a slice's idle wait is
# ``mux.dispatch(block_s=SLICE_BLOCK_S)`` (an Event wait the mux sets on frame
# delivery, and now — WP-2 C1 fix — on a resolved ack), but NOTHING in the pump
# process watched the CROSS-PROCESS accept wake bus. accept_send LPUSHes the bus
# from the web worker AFTER its durable commit (§10.6), yet the running reactor was
# blocked in a slice that only re-scanned `queued` rows at the NEXT slice top — so an
# uncontended new turn waited up to the SLICE_BLOCK_S ceiling just to be promoted.
#
# This thread BLOCKS on the wake bus (BRPOP) and pokes the mux the instant an accept
# (or a prepare -> ready) LPUSHes, waking the slice IMMEDIATELY — no polling theatre.
# It runs ON ITS OWN thread (like the mux reader) so the block is truly event-driven;
# the slice then waits on whichever of {frame, ack, accept wake} fires first, all via
# the ONE mux ``_wake`` Event. The redis client + the fully-resolved site-scoped key
# are captured on the PUMP thread (frappe.local valid there) and used RAW in the child
# via ``execute_command`` — the exact un-wrapped path lpush_wake/drain_wake use, which
# needs no frappe.local (RedisWrapper does not override execute_command). Best-effort:
# any redis error just ends the thread — SLICE_BLOCK_S stays the fallback tick and
# _promote_queued scans `queued` rows every slice regardless (the wake is advisory,
# so a lost/duplicate/late wake is harmless, never a stuck turn).

# BRPOP block ceiling: integer secs (valid on every redis, incl. <6.0); a real LPUSH
# returns AT ONCE regardless, so this only bounds how often an idle thread re-checks
# the stop flag. Kept small so per-hop thread churn (kill/e2e phases) stays bounded.
WAKE_BRPOP_TIMEOUT_S = 1
_WAKE_STOP_SENTINEL = "__pump_wake_stop__"


class _WakeThread:
	"""Daemon thread that turns the accept wake bus into an immediate mux poke (C1)."""

	def __init__(self, target: str, mux: RelayMux):
		self._target = target
		self._mux = mux
		self._stop = threading.Event()
		self._thread: threading.Thread | None = None
		# Capture the client + explicit key HERE (pump thread: frappe.local is valid).
		try:
			self._conn = frappe.cache()
			self._key = _wake_key(target)
		except Exception:
			self._conn = None
			self._key = None

	def start(self) -> "_WakeThread":
		if self._conn is None or self._key is None:
			return self
		self._thread = threading.Thread(target=self._run, name=f"pump-wake::{self._target}", daemon=True)
		self._thread.start()
		return self

	def _run(self) -> None:
		while not self._stop.is_set():
			try:
				# Blocking pop: returns [key, value] the instant an accept LPUSHes, else
				# None after the ceiling. Raw conn + explicit key — no frappe.local.
				item = self._conn.execute_command("BRPOP", self._key, WAKE_BRPOP_TIMEOUT_S)
			except Exception:
				return  # redis unavailable — fall back to the SLICE_BLOCK_S ceiling
			if self._stop.is_set():
				return
			if item is None:
				continue
			# Drain any OTHER queued wake commands non-blocking (raw RPOP on the captured
			# conn+key — no frappe.local needed in this bare thread), then poke ONCE. The
			# slice re-scans `queued` rows regardless, so the drained ids are advisory.
			try:
				for _ in range(512):
					if self._conn.execute_command("RPOP", self._key) is None:
						break
			except Exception:
				pass
			self._mux.poke()

	def stop(self) -> None:
		self._stop.set()
		# Unblock a mid-wait BRPOP so the daemon exits promptly (bounds thread churn
		# across the many bounded hops the kill/e2e phases run). Best-effort.
		try:
			if self._key is not None:
				frappe.cache().execute_command("LPUSH", self._key, _WAKE_STOP_SENTINEL)
		except Exception:
			pass
		if self._thread is not None:
			self._thread.join(timeout=2.0)


# --------------------------------------------------------------------------- #
# Redis lease mirror (fast NO-OP path ONLY — never proof of vacancy, R-17/D4-b)
# --------------------------------------------------------------------------- #


def _lease_mirror_key(target: str) -> str:
	return f"jarvis:pump:lease:{target}"


# --------------------------------------------------------------------------- #
# Live step text (jarvis.chat.steps) kept across a hop
# --------------------------------------------------------------------------- #

# A run's recorded step text lives on its relay lane, which a hop rebuilds, so
# the pump keeps a copy for _reattach_lane to re-seed. Best-effort: a lost copy
# only means the saved reply keeps its step text, exactly as before this feature.
# Reads pass expires=True: on Frappe v15 a plain read keeps a local copy (even of
# "nothing") that a later TTL write does not refresh, so the second step of a
# turn would overwrite the first.
RUN_STEPS_TTL_S = 3600


def _run_steps_key(run_id: str) -> str:
	return f"jarvis:pump:steps:{run_id}"


def _append_run_step(run_id: str, raw: str) -> None:
	try:
		cache = frappe.cache()
		steps = cache.get_value(_run_steps_key(run_id), expires=True) or []
		cache.set_value(_run_steps_key(run_id), [*steps, raw], expires_in_sec=RUN_STEPS_TTL_S)
	except Exception:
		pass


def _read_run_steps(run_id: str) -> list[str]:
	# The cache appends every offered step, including each growing resend of
	# one preamble; collapse them so a hop re-seed or a reload strips whole
	# steps, never a stale prefix (jarvis.chat.steps.collapse_steps).
	from jarvis.chat.steps import collapse_steps

	try:
		return collapse_steps(list(frappe.cache().get_value(_run_steps_key(run_id), expires=True) or []))
	except Exception:
		return []


# The PUBLISHED step lines (already redacted + display-shaped by the relay), kept
# with their first-seen time so settlement can save them on the reply row. Unlike
# the raw copy above, this one is safe to store and to show.
RUN_STEP_LINES_MAX = 40


def _run_step_lines_key(run_id: str) -> str:
	return f"jarvis:pump:step_lines:{run_id}"


def _append_run_step_line(run_id: str, text: str) -> None:
	try:
		cache = frappe.cache()
		lines = cache.get_value(_run_step_lines_key(run_id), expires=True) or []
		if any(line.get("text") == text for line in lines):
			return
		if lines and text.startswith(lines[-1]["text"]):
			# A growing resend of the last step: new text, original first-seen time.
			lines = [*lines[:-1], {"text": text, "at": lines[-1]["at"]}]
		elif lines and lines[-1]["text"].startswith(text):
			return
		else:
			lines = [*lines, {"text": text, "at": frappe.utils.now()}]
		cache.set_value(
			_run_step_lines_key(run_id), lines[:RUN_STEP_LINES_MAX], expires_in_sec=RUN_STEPS_TTL_S
		)
	except Exception:
		pass


def _read_run_step_lines(run_id: str) -> list[dict]:
	try:
		return list(frappe.cache().get_value(_run_step_lines_key(run_id), expires=True) or [])
	except Exception:
		return []


# Which cached raw steps the runtime flagged as preambles: the saved reply strips
# those (relay_mux._finalize_terminal), so a hop must re-seed the flag with the text
# or a preamble recorded before the hop comes back into the finished answer.
def _run_preambles_key(run_id: str) -> str:
	return f"jarvis:pump:preambles:{run_id}"


def _append_run_preamble(run_id: str, raw: str) -> None:
	try:
		cache = frappe.cache()
		flagged = cache.get_value(_run_preambles_key(run_id), expires=True) or []
		if raw not in flagged:
			cache.set_value(_run_preambles_key(run_id), [*flagged, raw], expires_in_sec=RUN_STEPS_TTL_S)
	except Exception:
		pass


def _read_run_preambles(run_id: str) -> list[str]:
	try:
		return list(frappe.cache().get_value(_run_preambles_key(run_id), expires=True) or [])
	except Exception:
		return []


def _write_lease_mirror(target: str) -> None:
	try:
		frappe.cache().set_value(_lease_mirror_key(target), "1", expires_in_sec=LEASE_MIRROR_TTL_S)
	except Exception:
		pass


def _clear_lease_mirror(target: str) -> None:
	try:
		frappe.cache().delete_value(_lease_mirror_key(target))
	except Exception:
		pass


def _lease_mirror_live(target: str) -> bool:
	"""Fast NO-OP gate ONLY: a PRESENT+fresh mirror lets ``ensure_pump`` skip the
	DB read (the mirror TTL ~= the lease TTL, so this never no-ops past the point
	MariaDB would). A MISSING mirror is NEVER treated as proof of vacancy — the
	caller falls through to the authoritative MariaDB read (D4-b)."""
	try:
		return bool(compat.cache_get_fresh(_lease_mirror_key(target)))
	except Exception:
		return False


# --------------------------------------------------------------------------- #
# CDX-11 — last-known foreign gateway usage (never fail-open to zero)
# --------------------------------------------------------------------------- #


def _gateway_active_key(target: str) -> str:
	return f"jarvis:pump:gateway_active:{target}"


def _write_last_known_gateway_active(target: str, foreign: int) -> None:
	"""CDX-11: cache the last SUCCESSFUL foreign-usage count with a short TTL so a
	subsequent snapshot failure can reuse recent truth instead of failing open."""
	try:
		frappe.cache().set_value(
			_gateway_active_key(target), str(int(foreign)), expires_in_sec=GATEWAY_ACTIVE_TTL_S
		)
	except Exception:
		pass


def _read_last_known_gateway_active(target: str) -> int | None:
	"""CDX-11: the last-known foreign-usage count if still within its TTL, else None
	(the observation aged out — treat foreign usage as genuinely unknown)."""
	try:
		v = compat.cache_get_fresh(_gateway_active_key(target))
		if v is None:
			return None
		return int(v.decode() if isinstance(v, bytes) else v)
	except Exception:
		return None


def _reconcile_gateway_active(ctx: "PumpContext", snap: dict | None = None) -> None:
	"""CDX-11: fold a snapshot result into the context's capacity view — NEVER
	fail-open. On a good snapshot: record foreign usage + cache it (TTL) + clear the
	conservative flag. On a failed snapshot: reuse the last-known count if it is still
	within TTL (KNOWN), else mark foreign usage UNKNOWN so ``_pump_usable_credit`` FAILS
	CLOSED (zero new promotions until a snapshot succeeds). Stamps ``last_snapshot_mono``
	for the mid-hop refresh cadence (CDX-17: called from ``_poll_snapshot`` on resolve)."""
	if snap is None:
		try:
			snap = ctx.deps.snapshot(ctx)
		except Exception:
			snap = {"snapshot_ok": False, "gateway_active": None, "active_session_keys": None}
	ctx.last_snapshot_mono = _monotonic()
	# Back-compat: a snapshot double without the CDX-11 key that returns an int is
	# treated as a successful observation.
	ok = snap.get("snapshot_ok")
	ga = snap.get("gateway_active")
	if ok is None:
		ok = ga is not None
	keys = snap.get("active_session_keys")
	ctx.active_session_keys = set(keys) if ok and keys is not None else None
	listed = snap.get("listed_session_keys")
	ctx.listed_session_keys = set(listed) if ok and listed is not None else None
	if ok and ga is not None:
		ctx.gateway_active = int(ga)
		ctx.gateway_active_known = True
		ctx.conservative_hold_done = False
		_write_last_known_gateway_active(ctx.relay_target_id, ctx.gateway_active)
		return
	# Snapshot failed — reuse a recent last-known observation if we have one.
	last = _read_last_known_gateway_active(ctx.relay_target_id)
	if last is not None:
		ctx.gateway_active = last
		ctx.gateway_active_known = True
		_telemetry("capacity_last_known", target=ctx.relay_target_id, gateway_active=last)
		return
	# No trustworthy data at all — FAIL CLOSED (zero new promotions until a snapshot
	# succeeds again; in-flight turns unaffected). CDX-11: never admit on unknown capacity.
	ctx.gateway_active_known = False
	_telemetry("capacity_unknown", target=ctx.relay_target_id)


# --------------------------------------------------------------------------- #
# Control-job queue routing (F1 — long-queue self-starvation fix)
# --------------------------------------------------------------------------- #
#
# Pump HOPS ride ``long`` UNCONDITIONALLY (PUMP_QUEUE, §10.4 / S4 — a dead
# ``jarvis_chat`` lane can look provisioned for ~420-480s, longer than a hop, so a
# hop must never be strandable). But the SHORT CONTROL jobs a hop enqueues and then
# DEPENDS ON — ``prepare`` (queued->preparing->ready) and ``finalize`` (enrichment)
# — must NOT share that same ``long`` queue when it has only one live worker: a 90s
# hop occupies the single ``long`` worker for its whole slice budget, so the
# ``prepare`` it just enqueued cannot run, the hop idle-exits before prepare
# finishes, and the turn strands in ``preparing``/``ready`` until the watchdog
# backstop revives it minutes later (the F1 dev-QA finding — 3-5 min strands with 1
# ``long`` worker, ~10s turns with 2). The ORIGINAL bug: these two seams hardcoded
# ``queue="long"`` and never consulted ``_turn_queue`` at all, so even a bench with
# a live ``jarvis_chat`` lane (isolated parallel turn workers) still landed
# prepare/finalize on ``long`` behind the hops.
#
# Routing (F1 ruling, amended by #632):
#   * a live ``jarvis_chat`` lane  -> ride it (isolated parallel workers, exactly as
#     the legacy turn path does via ``api._turn_queue``);
#   * else ``short`` when a DEDICATED short consumer is live (a worker listening on
#     ``short`` and NOT on ``long``). Control jobs are short and latency-critical,
#     while ``long`` carries multi-minute jobs, so a free short-only worker runs
#     them at once. Prepare/finalize carry an EXPLICIT ``timeout=HOP_TIMEOUT_S``
#     (180s) that fits under short's 300s queue envelope;
#   * else the pre-#632 rule: ``long`` when it has >= 2 live workers, else ``short``.
#     A generic worker (all queues) is NOT a dedicated short consumer: it also takes
#     90s hop slices from ``long``, so ``short`` would wait behind them (live on e2e2:
#     finalize 74-86s late), while ``long`` with >= 2 workers runs on whichever is free.


def _live_worker_count(queue_name: str) -> int:
	"""Number of RQ workers currently listening on ``queue_name`` (0 on any probe
	trouble). Same ``get_workers()``/``generate_qname`` path ``api._turn_queue``
	uses; best-effort — a probe hiccup must never break an enqueue, so the caller
	treats 0 as "not safely provisioned" and falls back to ``short``.

	Delegates to ``_probe_worker_count``, which does the identical live probe but
	returns ``None`` (not 0) on trouble so ITS callers can fail open instead."""
	return _probe_worker_count(queue_name) or 0


def _has_dedicated_short_consumer() -> bool:
	"""True when a live RQ worker listens on ``short`` and NOT on ``long``. A generic
	worker (all queues) does not count: it also runs the 90s hop slices from ``long``.
	One ``get_workers()`` sweep per call; any probe trouble reads False so the caller
	keeps the pre-#632 routing."""
	try:
		from frappe.utils.background_jobs import generate_qname, get_workers

		short_q = generate_qname("short")
		long_q = generate_qname(PUMP_QUEUE)
		for w in get_workers():
			names = w.queue_names() or []
			if short_q in names and long_q not in names:
				return True
		return False
	except Exception:
		return False


def _control_queue() -> str:
	"""RQ queue for the pump's CONTROL jobs (prepare + finalize) - see the block
	comment above. A dedicated ``jarvis_chat`` lane if live, else ``short`` when a
	dedicated short consumer is live (#632), else the pre-#632 rule (``long`` with
	>= 2 live workers, otherwise ``short``)."""
	try:
		from jarvis.chat.api import _turn_queue

		q = _turn_queue()
	except Exception:
		# _turn_queue itself is fully defensive, but if the import/probe blows up,
		# never share the hop queue on an unknown shape - the bounded `short` lane is
		# always a correct executor for these jobs.
		return "short"
	# A dedicated isolated lane (jarvis_chat, or a non-`long` override) never shares
	# a worker with the hops - ride it as the legacy turn path does.
	if q != PUMP_QUEUE:
		return q
	if _has_dedicated_short_consumer():
		return "short"
	return PUMP_QUEUE if _live_worker_count(PUMP_QUEUE) >= 2 else "short"


def _pump_shape_starves() -> bool:
	"""True when control jobs have no isolated executor: no live ``jarvis_chat`` lane
	AND no dedicated short consumer (a worker on ``short`` but not ``long``). Then a
	prepare/finalize shares workers with the 90s hops (#632 live evidence), so the
	loud ``ensure_pump`` warning (§8-I) tells operators to add a short-only worker."""
	try:
		from jarvis.chat.api import _turn_queue

		if _turn_queue() != PUMP_QUEUE:
			return False
	except Exception:
		pass
	return not _has_dedicated_short_consumer()


def _warn_provisioning_if_starved() -> None:
	"""§8-I: emit ONE loud provisioning warning (telemetry line + error log) when no
	isolated executor exists for control jobs. Throttled to at most once / 5 min per
	site so the after-every-commit ``ensure_pump`` path never spams. Best-effort."""
	if not _pump_shape_starves():
		return
	try:
		site = frappe.local.site
		key = f"jarvis:pump:provision_warn:{site}"
		if frappe.cache().get_value(key, expires=True):
			return
		frappe.cache().set_value(key, "1", expires_in_sec=300)
	except Exception:
		# If the throttle store is unavailable, still warn (better loud than silent).
		pass
	long_workers = _live_worker_count(PUMP_QUEUE)
	_telemetry(
		"provision_warning", queue=PUMP_QUEUE, long_workers=long_workers, control_queue=_control_queue()
	)
	try:
		frappe.log_error(
			title="pump.provisioning: no-dedicated-short-worker",
			message=(
				"Relay Pump provisioning WARNING: this site has no live `jarvis_chat` "
				"worker lane and no dedicated short-queue worker (a worker listening on "
				f"`short` but not `long`); {long_workers} live `long` worker(s). Pump hops "
				"ride `long`, so prepare/finalize share workers with 90s hops and replies "
				"can finish a minute or more late. Add a worker with `--queue short` "
				"(not `long`) or a live `jarvis_chat` lane. See PUMP-RUNBOOK.md §6 (F1)."
			),
		)
	except Exception:
		pass


# --- Chat worker health (drives onboarding warning + chat send block) ---------
#
# Two conditions, deliberately split so the fail-CLOSED chat block is flap-proof
# on the managed fleet (a rolling worker restart must never block a paying
# customer):
#   * DEGRADED  -> warn only. Fires when TOTAL live RQ workers (any queue) < 2,
#     not the stricter F1 "< 2 `long` workers" shape (_pump_shape_starves) used
#     by the ops provisioning warning. Rationale: the pump routes
#     prepare/finalize (control) jobs by `_control_queue` (#632), so
#     1 `long` worker plus a second worker to run those control jobs does NOT
#     strand - the stricter "< 2 `long`" rule over-warned that case.
#     The strand only truly happens with a single worker doing
#     everything, so this warns on total headcount instead. Surfaced as a
#     non-blocking onboarding banner; chat still works.
#   * No hard block. RQ's registry can read zero workers while every worker is
#     alive: a worker hash that expired during a heartbeat gap comes back with
#     only `last_heartbeat` (no `queues`), and a queue-Redis restart empties
#     `rq:workers` for good while the workers keep running. So a zero reading is
#     never a send block; `_registry_is_stale` names that shape and the readers
#     treat it as "unknown". A turn nobody picks up is not this probe's job: a
#     Turn-owned turn is the watchdog's (queue age-out, below), and a message that
#     never got a Turn (legacy transport included) is the orphan sweep's
#     (stale_scan).

_HEARTBEAT_FRESH_S = 480  # RQ's default worker_ttl (420s) plus its heartbeat slack


def _probe_worker_count(queue_name: str) -> "int | None":
	"""Live RQ worker count on ``queue_name`` - like ``_live_worker_count`` but
	returns ``None`` (not 0) on any probe trouble, so a caller can tell a
	CONFIDENT zero apart from a broken probe and fail OPEN on the latter.

	A zero with a live worker that carries no queue names is such trouble: that
	worker's registry hash was recreated by a heartbeat after expiring, so it
	may well be the one serving this queue. A positive count stands regardless:
	a bare worker elsewhere on the bench must not blank out real evidence."""
	try:
		from frappe.utils.background_jobs import generate_qname, get_workers

		workers = get_workers()
		qname = generate_qname(queue_name)
		n = sum(1 for w in workers if qname in (w.queue_names() or []))
		if n == 0 and any(not w.queue_names() for w in workers):
			return None
		return n
	except Exception:
		return None


def _registry_is_stale(workers=None) -> bool:
	"""True when the RQ registry cannot be trusted: it lists no worker, or a
	worker with no queues, and the heartbeat scan either finds a live worker or
	cannot say. Only a readable scan that finds nobody confirms the registry.
	``workers`` lets a caller that already holds a registry snapshot reuse it,
	so one sweep never reads Redis twice and disagrees with itself. Probe
	trouble reads as stale: "unknown" must never become "nobody listens"."""
	try:
		if workers is None:
			from frappe.utils.background_jobs import get_workers

			workers = get_workers()
		if workers and all(w.queue_names() for w in workers):
			return False
		fresh = _fresh_heartbeat_count()
		return fresh is None or fresh > 0
	except Exception:
		return True


def _total_live_workers() -> "int | None":
	"""Count of ALL live RQ workers on this bench, across every queue - not just
	the pump's hop/control lanes. Counted by fresh heartbeat, never by registry
	length: ``rq:workers`` can keep a worker killed weeks ago (its hash outlives
	it with an expired ``last_heartbeat``) while live workers drop out of the set,
	so one ghost read as 1 live worker and warned on a healthy bench (#1221).
	Returns ``None`` (not 0) on any probe trouble so the caller fails SAFE (not
	degraded) rather than reading a broken probe as a real shortage."""
	return _fresh_heartbeat_count()


def _fresh_heartbeat_count() -> "int | None":
	"""Workers whose registry hash carries a recent ``last_heartbeat``, found by
	scanning ``rq:worker:*`` directly. Survives both registry failures: a hash
	recreated without its queues still heartbeats, and a worker pruned from
	``rq:workers`` still owns its hash. ``None`` on probe trouble."""
	try:
		from frappe.utils.background_jobs import get_redis_conn

		conn = get_redis_conn()
		now = datetime.now(timezone.utc)
		fresh = 0
		# Runs on every SPA boot since #1221; SCAN's default COUNT (10) would cost one
		# round trip per ten queue keys.
		for key in conn.scan_iter(match="rq:worker:*", count=1000):
			seen = _heartbeat_time(conn.hget(key, "last_heartbeat"))
			if seen and (now - seen).total_seconds() <= _HEARTBEAT_FRESH_S:
				fresh += 1
		return fresh
	except Exception:
		return None


def _heartbeat_time(raw) -> "datetime | None":
	"""Parse RQ's ``last_heartbeat`` (``%Y-%m-%dT%H:%M:%S.%fZ``, older releases
	without the fraction) as an aware UTC datetime; None when absent or odd."""
	if not raw:
		return None
	text = (raw.decode() if isinstance(raw, bytes) else str(raw)).rstrip("Z")
	for fmt in ("%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S"):
		try:
			return datetime.strptime(text, fmt).replace(tzinfo=timezone.utc)
		except ValueError:
			continue
	return None


def chat_worker_status() -> dict:
	"""Worker health for the onboarding warning. Fails SAFE: on any trouble
	reports not degraded.

	``degraded`` fires on fewer than 2 TOTAL live RQ workers (any queue) - see
	the block comment above. It is a banner, never a send block: worker probes can
	misreport (``_registry_is_stale``, #1221)."""
	try:
		n = _total_live_workers()
		degraded = n is not None and n < 2
	except Exception:
		degraded = False
	return {"degraded": bool(degraded)}


# --------------------------------------------------------------------------- #
# WP-1d seams + internal test seams (PumpDeps)
# --------------------------------------------------------------------------- #


def _already_queued(job_id: str) -> bool:
	"""The job is queued or running. Asking Frappe to dedupe it instead writes an ERROR log line
	each time (the pump offers a queued turn again every few hundred ms). A failing check says no:
	the enqueue then dedupes as before."""
	try:
		from frappe.utils.background_jobs import is_job_enqueued

		return bool(is_job_enqueued(job_id))
	except Exception:
		return False


def _default_dispatch_prepare(run_id: str, relay_target_id: str) -> None:
	"""WP-1d SEAM 1 — prepare dispatcher. Enqueue the short prepare job (D1 stages
	#16-#26 → queued->preparing->ready). WP-1d owns the job body + an
	ATTEMPT-SUFFIXED deduped job_id (OARF-8): the suffix is the turn's ``version``,
	which is STABLE across the same slice's re-offers of a still-`queued` reserved
	turn (dedupe + the idempotent claim CAS make a re-offer a no-op) but CHANGES on
	a genuine new attempt (a park -> recover_to_queued -> re-reserve bumps version).
	A bare fixed id would let a hard-killed prepare's stale STARTED registration
	silently no-op every re-enqueue for the job timeout (~180s) — the dedupe trap
	§10.4 fixed for hops. The default enqueues a conventionally-named job that does
	not exist yet, so it is a no-op-until-WP-1d in production and is ALWAYS replaced
	by tests.

	QUEUE (F1): routed via ``_control_queue``: a live ``jarvis_chat`` lane, else
	``short`` when a dedicated short consumer is live, else the pre-#632 rule
	(see the block comment above)."""
	try:
		job_id = f"jarvis-prepare::{run_id}::a{_attempt_suffix(run_id)}"
		if _already_queued(job_id):
			return
		frappe.enqueue(
			"jarvis.chat.prepare.run_prepare",
			queue=_control_queue(),
			timeout=HOP_TIMEOUT_S,
			job_id=job_id,
			deduplicate=True,
			run_id=run_id,
			relay_target_id=relay_target_id,
		)
	except Exception:
		frappe.log_error(title="pump.dispatch_prepare", message=frappe.get_traceback())


def _default_enqueue_finalize(run_id: str, relay_target_id: str) -> None:
	"""WP-1d SEAM 2b — finalize invoker. Enqueue the short finalize (enrichment)
	job. Used by settlement (D3 S6) AND by the watchdog for a `finalizing` turn
	(R-13: the watchdog's ONLY legal action there is re-enqueueing finalize).
	ATTEMPT-SUFFIXED deduped job_id (OARF-8): the suffix is the turn's ``version``
	so a watchdog re-enqueue of an in-flight finalize dedupes, while a genuine new
	attempt (finalize_done bumps version on the success flip) gets a fresh id — a
	bare fixed id would let a hard-killed finalize's stale STARTED registration
	no-op re-enqueues for the job timeout (the §10.4 dedupe trap).

	QUEUE (F1): routed via ``_control_queue`` (same rule as prepare)."""
	try:
		job_id = f"jarvis-finalize::{run_id}::a{_attempt_suffix(run_id)}"
		if _already_queued(job_id):
			return
		frappe.enqueue(
			"jarvis.chat.finalize.run_finalize",
			queue=_control_queue(),
			timeout=HOP_TIMEOUT_S,
			job_id=job_id,
			deduplicate=True,
			run_id=run_id,
			relay_target_id=relay_target_id,
		)
	except Exception:
		frappe.log_error(title="pump.enqueue_finalize", message=frappe.get_traceback())


def _default_invoke_settlement(
	run_id: str,
	*,
	relay_target_id: str,
	epoch: int,
	version: int,
	terminal_kind: str,
	terminal_payload: dict | None,
	assistant_message: str | None,
	owner: str | None,
	conversation: str,
	deps: "PumpDeps",
) -> None:
	"""WP-1d SEAM 2a — settlement/finalize invoker (D3 Race 3). Pump-invoked and
	EPOCH-fenced: the one critical transaction that writes the final projection,
	releases the conversation slot, fixes the owed-enrichment set, then (after the
	winning commit) publishes the fenced terminal ``run:end`` with
	``enrichment_pending`` (SUX-7) and enqueues finalize.

	WP-1d wires the FULL ownership-table settlement (``jarvis.chat.settlement``):
	final-text projection + slot release + the OAR-9 effect-ledger inserts in ONE
	epoch+version-fenced txn, then the authoritative fenced terminal event
	(``run:end`` w/ ``enrichment_pending`` SUX-7, or ``run:error`` preserving the
	Message.error classification SUX-11) AFTER commit, then ``enqueue_finalize``.
	A 0-rows LOSS raises ``LeaseLostExit`` (D3 S3) — the ``on_terminal`` wrapper
	converts it to the pump's shared exit. Lazy import so pump.py has no import
	cycle with settlement (settlement imports turn_state only)."""
	from jarvis.chat import settlement

	settlement.invoke_settlement(
		run_id,
		relay_target_id=relay_target_id,
		epoch=epoch,
		version=version,
		terminal_kind=terminal_kind,
		terminal_payload=terminal_payload,
		assistant_message=assistant_message,
		owner=owner,
		conversation=conversation,
		deps=deps,
	)


def _default_apply_tool(ctx: "PumpContext", rs: "_RunState", event: dict) -> None:
	"""CDX-5 + CDX-15 — the REAL, EPOCH+STATE+VERSION-FENCED tool-event applier (D1 rows
	#30-32). Two ownership classes:

	  * **built-in agent tools** (browser/canvas/image-gen — NOT ``jarvis__*``):
	    the pump OWNS the durable ``role=tool`` receipt. On ``start`` it inserts the
	    row (seq allocated UNDER the conversation lock, R-9) keyed idempotently by the
	    durable ``(conversation, tool_call_id)`` so a hop re-attach / replay never
	    doubles it; on ``end`` it updates ``tool_status``/``streaming=0``.
	  * **``jarvis__*`` callback-owned tools**: the out-of-band ``call_tool`` path
	    persists the receipt row (R-6, exactly-once by its own key) — the pump NEVER
	    owns that row here; it publishes the ``tool:start`` / ``tool:end`` lifecycle
	    ONLY (so the live activity indicator still animates), ``message_id=None``.

	CDX-15 (the fix): the durable tool insert/update commits ONLY together with a CAS
	proving the turn is STILL ``streaming`` under epoch E (``apply_tool_fenced`` —
	version+1 + watermark advance in the SAME txn as the row write). A 0-rows CAS means a
	takeover re-stamped the turn to E+1 or settled it past ``streaming`` — this stale
	pump then writes NOTHING and publishes NOTHING and routes §10.11 (epoch moved =>
	lease loss; intact => benign replay/version drift). This closes the CDX-15 defect
	where a resumed stale pump inserted a ``streaming=1`` tool row into an already-settled
	conversation. The watermark clause also makes a re-attach/replay idempotent.

	Runs on the pump thread inside ``mux.dispatch`` (on_tool flushed the batched deltas
	first, so the on-disk row order matches the frame order). A raise QUARANTINES the
	lane (precious); a ``LeaseLostExit`` is caught by on_tool and converted to the shared
	exit."""
	phase = event.get("phase")
	if phase not in ("start", "end"):
		return
	tool_name = event.get("tool_name")
	tool_call_id = event.get("tool_call_id")
	event_seq = event.get("event_seq")
	is_jarvis = (tool_name or "").startswith("jarvis__")
	conversation = rs.conversation
	shared_binding = None
	if ":dashboard:collab:" in rs.session_key:
		from jarvis.chat.collaboration_turn import binding_for_run

		shared_binding = binding_for_run(rs.run_id)
	tool_name = egress_rules.bare_tool_name(tool_name)  # the runtime's id is never stored or sent
	display_id = tool_call_id
	if shared_binding and tool_call_id:
		from jarvis.chat.collaboration_tool_claims import receipt_id

		display_id = receipt_id(shared_binding, rs.run_id, tool_call_id)
	owns_row = (not is_jarvis) and bool(tool_call_id)  # pump owns the durable receipt
	need_lock = bool(shared_binding) or (owns_row and phase == "start")

	def fenced_step() -> tuple[bool, str | None]:
		"""One attempt at the fenced tool mutation. Returns ``(committed, message_id)``;
		``(False, None)`` is a benign 0-rows fence loss. Replayed whole by
		``txn.replay_on_conflict`` when it loses a snapshot race."""
		if need_lock:
			# rank-2 conversation lock; canonical order control->conversation->turn->message
			# (no shard lock is held on the streaming path, so conversation-first is legal).
			ts._lock_conversation(conversation)
		if shared_binding:
			from jarvis.chat.collaboration_output import lock_reply

			lock_reply(shared_binding, rs.run_id, rs.assistant_message)
		# CDX-15 fence: same-txn proof the turn is still streaming under epoch E.
		if not ts.apply_tool_fenced(
			rs.run_id, rs.version, ctx.epoch, event_seq, allow_dispatching=bool(shared_binding)
		):
			if _epoch_lost(ctx, rs.run_id):
				ts.lease_lost_exit(rs.run_id)  # rolls back + raises; on_tool -> ctx.lease_lost
			# Benign 0-rows (watermark dup / version drift): release the lock, apply
			# nothing, publish nothing, re-sync the version.
			frappe.db.rollback()
			rs.version = _resync_version(rs.run_id)
			return False, None
		# CDX-18: the fence CAS has WON — this uncommitted txn already advanced the Turn
		# version + last_event_seq watermark. If the durable tool-row write or the atomic
		# commit below now raises, RelayMux._apply catches the (precious) exception and
		# invokes quarantine; _park_recovering -> _mark_recovering_mirror would then COMMIT
		# its recovery CAS, and that commit would ALSO flush this half-done txn (watermark
		# advanced, tool row missing => replay skips the precious event). Roll the partial
		# txn back and re-sync the in-memory version from the durable row BEFORE the
		# exception propagates, so a replay, or quarantine/recovery, starts from a FRESH
		# transaction.
		try:
			rs.version += 1
			from jarvis.chat.tool_ownership import record_tool_owner

			if shared_binding and phase == "start" and is_jarvis:
				from jarvis.chat.collaboration_callbacks import record_gateway_tool

				record_gateway_tool(rs.run_id, tool_call_id, tool_name)
			record_tool_owner(conversation, rs.assistant_message, display_id)
			row_id = None
			if owns_row:
				from jarvis.chat.collaboration_turn import turn_context

				# The receipt belongs to the turn's owner, not to the user whose send started this
				# hop chain (a hop keeps that user's identity, see run_pump_hop).
				with turn_context(shared_binding, rs.run_id) if shared_binding else _as_turn_owner(rs.owner):
					if phase == "start":
						row_id = _insert_tool_start_row(conversation, display_id, tool_name)
					else:
						row_id = _update_tool_end_row(
							conversation, display_id, event.get("status"), rs.run_id
						)
			frappe.db.commit()  # fence + durable tool row commit ATOMICALLY
			return True, row_id
		except Exception:
			frappe.db.rollback()
			rs.version = _resync_version(rs.run_id)
			raise

	def before_replay() -> None:
		# The rollback released every row lock; forget them in the lock-order tracker too,
		# so the replay's conversation lock is not refused as out of order.
		ts.reset_lock_tracking()

	try:
		# commit-first on EVERY path so each row lock below opens a fresh txn: the
		# conversation lock, the fence CAS on the Turn, and record_tool_owner's FOR UPDATE
		# on the reply row. A jarvis__ tool used to skip this, so its reply-row lock ran on
		# a read view older than the web worker's file-card write to the same row; with
		# innodb_snapshot_isolation on (MariaDB 11.6.2+) that lock fails 1020 "Record
		# has changed", the lane is quarantined, and the answer waits ~80-90 s for the
		# next hop. on_tool already flushed + committed any pending delta, so nothing
		# durable is dropped here. (#1523; ``owned``: unconditional, as #1523 made it, and
		# through ``txn`` so the race tests can switch it off.)
		txn.fresh_snapshot(owned=True)
		# The fence and the lock are locking statements, which open no snapshot, so after
		# the commit above they read the present. Any plain read inside the step (a helper
		# that reads before it locks, now or later) would open one again; replay the whole
		# fenced step once from a fresh transaction instead of quarantining. A second loss
		# quarantines, as before.
		committed, message_id = txn.replay_on_conflict(
			fenced_step,
			label=f"pump tool event {rs.run_id}:{event_seq}",
			before_replay=before_replay,
		)
	finally:
		if need_lock:
			ts.reset_lock_tracking()
	# Fenced lifecycle publish AFTER the winning commit (P0-3 payload contract: run_id +
	# event_seq + pump_epoch so the client's run-scoped fence dedupes/blocks a stale
	# writer's straggler for this run — CDX-3).
	if committed and rs.owner:
		if phase == "start":
			ts.publish_fenced(
				rs.owner,
				"tool:start",
				conversation_id=conversation,
				run_id=rs.run_id,
				event_seq=event_seq,
				message_id=message_id,
				tool_name=tool_name,
				tool_title=event.get("title"),
				tool_call_id=display_id,
				pump_epoch=ctx.epoch,
				relay_target_id=ctx.relay_target_id,
			)
		else:
			ts.publish_fenced(
				rs.owner,
				"tool:end",
				conversation_id=conversation,
				run_id=rs.run_id,
				event_seq=event_seq,
				message_id=message_id,
				tool_name=tool_name,
				tool_call_id=display_id,
				status=event.get("status"),
				pump_epoch=ctx.epoch,
				relay_target_id=ctx.relay_target_id,
			)


def _as_turn_owner(user: str | None):
	"""``turn_handler._as_turn_owner`` (imported late: turn_handler imports this module)."""
	from jarvis.chat.turn_handler import _as_turn_owner

	return _as_turn_owner(user)


def _insert_tool_start_row(conversation: str, tool_call_id: str, tool_name: str | None) -> str:
	"""CDX-5/CDX-15: insert (or reuse) the durable built-in ``role=tool`` receipt for a
	tool start. Runs INSIDE the caller's fenced txn — the conversation FOR UPDATE lock is
	already held (R-9 seq allocation) and there is NO commit here: the caller commits the
	fence CAS + this row ATOMICALLY (CDX-15). Idempotent on the durable
	``(conversation, tool_call_id)`` key (a re-attach/replay reuses the existing row)."""
	existing = frappe.db.get_value(
		MSG, {"conversation": conversation, "tool_call_id": tool_call_id, "role": "tool"}, "name"
	)
	if existing:
		return existing
	seq = (
		frappe.db.sql(
			"SELECT MAX(seq) FROM `tabJarvis Chat Message` WHERE conversation=%(c)s", {"c": conversation}
		)[0][0]
		or 0
	) + 1
	doc = frappe.get_doc(
		{
			"doctype": MSG,
			"conversation": conversation,
			"seq": seq,
			"role": "tool",
			"content": f"calling {tool_name}…",
			"tool_name": tool_name,
			"tool_status": "running",
			"tool_call_id": tool_call_id,
			"streaming": 1,
		}
	)
	doc.flags.ignore_permissions = True
	doc.flags.jarvis_server_write = True
	doc.insert()
	return doc.name


def _update_tool_end_row(conversation: str, tool_call_id: str, status: str | None, run_id: str) -> str | None:
	"""CDX-5/CDX-15: close the built-in tool receipt at ``end`` (tool_status +
	streaming=0) INSIDE the caller's fenced txn — NO commit here (the caller commits the
	fence + this update atomically). Idempotent by (conversation, tool_call_id). An
	``end`` with no matching ``start`` row is logged (an agent event-ordering
	regression) and returns None — matches legacy ``turn_handler`` orphan handling."""
	name = frappe.db.get_value(
		MSG, {"conversation": conversation, "tool_call_id": tool_call_id, "role": "tool"}, "name"
	)
	if not name:
		frappe.log_error(
			title="pump.apply_tool: orphan tool 'end'",
			message=f"conversation={conversation!r} run_id={run_id!r} tool_call_id={tool_call_id!r}",
		)
		return None
	frappe.db.set_value(
		MSG, name, {"tool_status": status or "completed", "streaming": 0}, update_modified=False
	)
	return name


_SNAPSHOT_FAILED = {
	"gateway_active": None,
	"active_session_keys": None,
	"listed_session_keys": None,
	"snapshot_ok": False,
}


def _parse_snapshot_frame(ctx: "PumpContext", frame: dict) -> dict:
	"""Parse a ``sessions.list`` response frame into the reconcile inputs:

	  ``{"gateway_active": int, "active_session_keys": set[str] | None,
	     "snapshot_ok": bool}``

	``gateway_active`` = FOREIGN ``main`` runs (gateway sessions with ``hasActiveRun``
	not matched to a local in-flight turn) — added to admission inflight so the bench
	never over-admits past a run it did not start (§10.1). ``active_session_keys`` lets
	reconcile tell a genuinely-gone in-flight run from one still active. Any parse error
	=> the CDX-11 fail-CLOSED shape (``snapshot_ok=False``, foreign UNKNOWN, NOT zero)."""
	try:
		payload = frame.get("payload") or frame.get("result") or {}
		sessions = payload.get("sessions") or []
		active_keys = {s.get("key") for s in sessions if s.get("hasActiveRun") and s.get("key")}
		local_keys = _local_active_session_keys(ctx.relay_target_id)
		foreign = len([k for k in active_keys if k not in local_keys])
		# Every LISTED key: the list is paged, so a key missing from it is unknown, not idle.
		listed = {s.get("key") for s in sessions if s.get("key")}
		return {
			"gateway_active": foreign,
			"active_session_keys": active_keys,
			"listed_session_keys": listed,
			"snapshot_ok": True,
		}
	except Exception:
		return dict(_SNAPSHOT_FAILED)


class _SnapshotFuture:
	"""CDX-17: adapt a raw ``sessions.list`` RPC future into a POLLABLE snapshot future.
	``done`` proxies the RPC future (so the slice loop can check it without blocking);
	``result(timeout)`` parses the response frame into the reconcile dict and maps ANY
	failure/timeout to the fail-CLOSED shape — so a stalled control RPC can never block
	delta application or fail open."""

	__slots__ = ("_ctx", "_fut")

	def __init__(self, ctx: "PumpContext", fut) -> None:
		self._ctx = ctx
		self._fut = fut

	@property
	def done(self) -> bool:
		return bool(self._fut.done)

	def result(self, timeout: float = 0) -> dict:
		try:
			frame = self._fut.result(timeout)
		except Exception:
			return dict(_SNAPSHOT_FAILED)
		return _parse_snapshot_frame(self._ctx, frame)


def _default_issue_snapshot(ctx: "PumpContext"):
	"""CDX-17: ISSUE the ``sessions.list`` capacity-refresh RPC WITHOUT blocking and
	return a pollable :class:`_SnapshotFuture` (or ``None`` when there is no mux to issue
	on — the caller keeps its last-known view). The reader thread resolves the future;
	``_poll_snapshot`` folds it on a later slice. NEVER waits on ``.result`` here."""
	if ctx.mux is None:
		return None
	try:
		fut = ctx.mux.issue_rpc("sessions.list", {}, timeout_s=ACK_TIMEOUT_S)
	except Exception:
		return None
	return _SnapshotFuture(ctx, fut)


def _default_snapshot(ctx: "PumpContext") -> dict:
	"""Blocking snapshot for the COLD-START reconcile (``_reconcile_on_start``), where
	there is no active stream to freeze. Issues ``sessions.list`` and awaits the frame,
	then parses it (:func:`_parse_snapshot_frame`); any error => the CDX-11 fail-CLOSED
	shape. The MID-HOP refresh does NOT use this — it is issue-and-poll (CDX-17) so a
	stalled control RPC never blocks delta application.

	#773: the write is lease-admitted and the wait never outlasts the lease's IO
	deadline; either refusal is the same fail-closed shape."""
	if not _io_admit(ctx):
		return dict(_SNAPSHOT_FAILED)
	try:
		fut = ctx.mux.issue_rpc("sessions.list", {}, timeout_s=ACK_TIMEOUT_S)
		deadline = _io_deadline(ctx)
		wait_s = ACK_TIMEOUT_S if deadline is None else min(ACK_TIMEOUT_S, max(0.0, deadline - _monotonic()))
		frame = fut.result(wait_s)
	except Exception:
		return dict(_SNAPSHOT_FAILED)
	return _parse_snapshot_frame(ctx, frame)


def _default_make_mux(relay_target_id: str, epoch: int) -> RelayMux:
	"""Construct + start a mux on a FRESH dedicated session for this shard
	(reconnect-per-hop; the pump owns connect, the mux is the I/O adapter). The
	gateway URL is resolved from Jarvis Settings ``agent_url``. Production
	(WP-1e) exercises this; tests inject a transport double."""
	from jarvis.chat.agent_client import AgentSession

	settings = frappe.get_cached_doc("Jarvis Settings")
	gateway_url = (
		(getattr(settings, "agent_url", "") or "").replace("http://", "ws://").replace("https://", "wss://")
	)
	session = AgentSession.connect(gateway_url)
	mux = RelayMux(session, relay_target_id, on_breaker=_on_poison_breaker)
	return mux.start()


def _default_enqueue_pump_job(
	*,
	method: str,
	queue: str,
	timeout: int,
	job_id: str,
	relay_target_id: str,
	hop_counter: int,
	transport_retry: int = 0,
) -> None:
	"""Internal seam — enqueue a hop / watchdog-start job. ALWAYS ``long`` with an
	EXPLICIT ``timeout`` and a FRESH ``job_id`` (§10.4). ``transport_retry`` carries
	the CDX-1 bounded transport-exit budget forward to the successor (0 on a clean
	handoff / cold start; the successor resets it once it drains successfully). Tests
	inject a recorder to assert the args without running the successor."""
	frappe.enqueue(
		method,
		queue=queue,
		timeout=timeout,
		job_id=job_id,
		relay_target_id=relay_target_id,
		hop_counter=hop_counter,
		transport_retry=transport_retry,
	)


@dataclass
class PumpDeps:
	"""Injectable seams. The two WP-1d contracts are ``dispatch_prepare`` (prepare
	dispatcher) and ``invoke_settlement`` + ``enqueue_finalize`` (settlement/
	finalize invoker); the rest are pump-internal test seams. All default to the
	``_default_*`` implementations above."""

	dispatch_prepare: Callable[[str, str], None] = _default_dispatch_prepare
	invoke_settlement: Callable[..., None] = _default_invoke_settlement
	enqueue_finalize: Callable[[str, str], None] = _default_enqueue_finalize
	apply_tool: Callable[..., None] = _default_apply_tool
	snapshot: Callable[["PumpContext"], dict] = _default_snapshot
	issue_snapshot: Callable[["PumpContext"], object] = _default_issue_snapshot
	make_mux: Callable[[str, int], RelayMux] = _default_make_mux
	enqueue_pump_job: Callable[..., None] = _default_enqueue_pump_job


def _default_deps() -> PumpDeps:
	return PumpDeps()


def _on_poison_breaker(target: str, count: int) -> None:
	"""Poison-rate circuit-breaker alarm (OAR-7): telemetry + the mux itself then
	refuses re-adopts (stop-readopting). We only record it here."""
	_telemetry("poison_breaker", target=target, count=count)


# --------------------------------------------------------------------------- #
# Per-run streaming state + the pump context
# --------------------------------------------------------------------------- #


@dataclass
class _RunState:
	"""Pump-thread-local bookkeeping for one in-flight run. ``version`` is tracked
	forward through the run's epoch-fenced CAS chain (confirm_dispatching ->
	mark_streaming -> apply_delta* -> mark_terminal_observed) so each CAS passes
	the exact current version without a re-read on the hot path; a 0-rows CAS
	re-reads to distinguish a benign version drift (concurrent cancel bumps
	version out-of-band) from a real epoch loss."""

	run_id: str
	conversation: str
	owner: str | None
	assistant_message: str | None
	session_key: str
	version: int
	gateway_run_id: str | None = None
	# The ``chat.send`` idempotency key this run went out under (``_gateway_key``);
	# empty = the run id. Read through ``key``.
	send_key: str = ""
	# --- C1/C3/C4 telemetry bookkeeping (WP-1e; observability only) --------- #
	accept_ms: int = 0  # epoch-ms of the turn's enqueued_at (C1 accept baseline)
	first_delta_done: bool = False  # first streamed delta published this run?
	last_publish_mono: float = 0.0  # monotonic of the last delta publish (C3 gap)
	# --- OARF-6 bench-side delta batcher (relocated _AssistantContentBatcher) - #
	# The latest cumulative mirror + the accumulated incremental delta since the
	# last flush; a flush = one apply_delta CAS + commit + publish for the whole
	# batch (N=10 events / 250ms cadence). None => nothing pending.
	pending_seq: int | None = None
	pending_text: str = ""
	pending_delta: str = ""
	# What the chat displays for ``pending_text`` (step text removed, see
	# jarvis.chat.steps); None = same as ``pending_text``. Only the publish uses
	# it: the stored mirror always keeps the raw text.
	pending_shown: str | None = None
	events_since_flush: int = 0
	last_flush_mono: float = 0.0
	# --- agent-yield continuation wait (image/video/music tools' unconditional
	# background-detach abort) --------------------------------------------------- #
	# Non-None while this run is parked awaiting the deferred tool's follow-up
	# chat final on the same session_key (see on_terminal / _yield_wait_sweep).
	# ``yield_payload`` is the ORIGINAL empty-aborted terminal payload, stashed so
	# a timeout settles EXACTLY as if no yield had been detected (today's error
	# path, just delayed).
	yield_deadline: float | None = None
	yield_payload: dict | None = None
	# A step line was offered for this run, or a hop re-attached it (the client fence may
	# hold its seqs): ``empty_reply_recovery`` then never sends it again.
	stepped: bool = False

	@property
	def key(self) -> str:
		return self.send_key or self.run_id


@dataclass
class _PendingAck:
	"""OARF-5: an in-flight ``chat.send`` ack the reactor issued but does NOT block
	on. Polled each slice (``fut.done``); on our slice-level ``deadline`` the
	``ack-timeout`` sentinel path fires (park recovering), not a blocking
	``.result()`` — so a dispatch wave never stalls the streaming lanes."""

	fut: object
	deadline: float
	rs: _RunState
	drained_note_ids: list
	# What the history hint told this send (prepare's dispatch payload), stored on the ack.
	history_marks: dict | None = None
	# R2: set when this ack belongs to a re-send of an un-acked claim (the reconcile
	# row); a failed re-send then retries or parks, never errors the turn.
	adopted: _Adoption | None = None


@dataclass
class _Adoption:
	"""R2: a claimed turn whose ack was lost with the previous hop, waiting for its
	same-key re-send (``_flush_adoptions``). ``until`` (monotonic) bounds the retries:
	the ack window, counted from the first re-send (None until then)."""

	r: dict
	due: float = 0.0
	until: float | None = None


@dataclass
class _PendingRecovery:
	"""OARF-5: an in-flight ``sessions.get`` recovery-tail RPC (missed-terminal
	snapshot recovery) the reactor issued without blocking. Polled each slice; on
	resolve the tail is windowed by the turn's watermark (OARF-2) and the turn is
	settled final/errored; on our deadline it re-attaches and waits."""

	fut: object
	deadline: float
	r: dict
	session_key: str
	min_seq: int
	max_seq: int | None
	# True when the turn never showed a frame (``last_event_seq == 0``): an empty window
	# then proves nothing (the run may still be starting), so it re-attaches, not errors.
	quiet: bool = False
	# Quiet turns only: how many idle-session tail checks already found no proof (item 3).
	rechecks: int = 0


@dataclass
class _PendingSnapshot:
	"""CDX-17: an in-flight ``sessions.list`` capacity-refresh RPC the reactor issued
	WITHOUT blocking. Polled each slice like acks; on resolve/timeout it is folded into
	capacity (``_poll_snapshot`` -> ``_reconcile_gateway_active``). No slice ever blocks
	on it — while it is pending the pump serves with the last-known view (stale-while-
	refreshing, TTL-bounded); on timeout it folds the CDX-11 fail-closed path."""

	fut: object
	deadline: float


@dataclass
class PumpContext:
	relay_target_id: str
	epoch: int
	holder: str
	hop_counter: int
	site: str
	deps: PumpDeps
	mux: RelayMux | None = None
	gateway_active: int = 0
	# CDX-11: whether the last capacity read had trustworthy foreign-usage data.
	# False => admission FAILS CLOSED (zero new promotions until a snapshot succeeds).
	gateway_active_known: bool = True
	conservative_hold_done: bool = False  # retained field (CDX-11 hold telemetry); unused gate
	last_snapshot_mono: float = 0.0
	# Idle linger (``jarvis_pump_idle_linger_s``): when this hop first found the shard idle.
	idle_since: float | None = None
	lease_lost: str | None = None
	identity_lost: bool = False
	soft_deadline: float = 0.0
	hard_deadline: float = 0.0
	last_heartbeat: float = 0.0
	runs: dict[str, _RunState] = field(default_factory=dict)
	peak_occupancy: int = 0  # max concurrent lanes this hop (C4 pump occupancy)
	# OARF-5: in-flight RPCs the reactor polls (never blocks on) each slice.
	pending_acks: dict[str, _PendingAck] = field(default_factory=dict)
	# R2: claimed turns whose ack died with the previous hop, waiting to be re-sent.
	pending_adoptions: dict[str, _Adoption] = field(default_factory=dict)
	# R2: set once the hop is past its soft budget: no new chat.send, only the acks
	# already out are waited for (up to the hard deadline) before the handoff.
	sends_closed: bool = False
	pending_recoveries: dict[str, _PendingRecovery] = field(default_factory=dict)
	# #2583: quiet turns waiting for a bounded re-check: run_id -> (due monotonic, rechecks).
	quiet_waits: dict[str, tuple[float, int]] = field(default_factory=dict)
	# Session keys with an active run in the newest good snapshot (None until one lands).
	active_session_keys: set | None = None
	# Every key the newest snapshot listed (None: unknown). Only a listed idle session can be
	# called cut (``_cut_quick_fail_due``).
	listed_session_keys: set | None = None
	# Streamed turns whose tail did not end, read again while their session stays idle:
	# run_id -> monotonic due time.
	cut_waits: dict[str, float] = field(default_factory=dict)
	# Lane keys whose tool-event request waits for IO time (_observe_tool_events).
	pending_observes: set[str] = field(default_factory=set)
	# CDX-17: the in-flight mid-hop capacity-refresh RPC (issue-and-poll, never blocked on).
	pending_snapshot: _PendingSnapshot | None = None
	# The control-plane maintenance hold as read this slice (``_promote_queued``): while
	# set, no turn is promoted or dispatched; in-flight lanes keep streaming.
	hold_active: bool = False
	last_hold_refresh_mono: float = 0.0
	shared_preflights: dict = field(default_factory=dict)
	# #773: conservative LOCAL lease bound (monotonic): the stamp taken just BEFORE the
	# last successful lease_acquire/lease_renew plus LEASE_TTL_S. None (a hand-built
	# context) means no per-write admission, as before.
	lease_valid_until: float | None = None
	# A write site deferred this slice for lack of lease time, or a write was refused
	# before any byte: renew at the slice end, and send no more of this wave.
	io_deferred: bool = False
	# Per-hop counters for the hop telemetry line (#773 review).
	io_deferrals: int = 0
	sends_returned: int = 0
	abort_retries: int = 0


# --------------------------------------------------------------------------- #
# The RQ job body — run_pump_hop
# --------------------------------------------------------------------------- #


def run_pump_hop(
	relay_target_id: str,
	*,
	hop_counter: int = 0,
	transport_retry: int = 0,
	deps: PumpDeps | None = None,
	soft_budget_s: float = SOFT_HOP_BUDGET_S,
	hard_deadline_s: float = HARD_HOP_DEADLINE_S,
	max_slices: int | None = None,
) -> dict:
	"""One bounded pump hop (the RQ job body; enqueued to ``long`` with an
	explicit ``timeout``). Lifecycle (D6):

	  1. LEASE ACQUIRE = mini-takeover (EVERY hop, §10.5/R-11): epoch bump +
	     adopted-turn re-stamp, via ``turn_state.lease_acquire``. A lost acquire
	     means another pump owns the shard — return without draining.
	  2. RECONCILE on start (Amendment D): snapshot ``sessions.list``, settle
	     settlement-owed turns from the row (R-12), re-attach in-flight lanes,
	     recover parked turns per origin.
	  3. DRAIN LOOP: call :func:`drain_slice` repeatedly until the soft budget
	     (90s). An idle-exit slice releases the lease and returns.
	  4. HANDOFF at soft budget: bump ``hop_counter``, enqueue the successor
	     ``jarvis-pump::<site>::<target>::hop<n+1>`` with an EXPLICIT
	     ``timeout=180`` to ``long`` ALWAYS (fresh id — frappe dedupe trap), exit.

	``LeaseLostExit`` anywhere ⇒ the ONE shared exit (stop reading, no publishes,
	hop returns). A persistent DB operational error ⇒ bounded backoff then park
	the affected turns ``recovering`` and exit (never spin, D6 §6). Any OTHER
	exception ⇒ roll back, log, and the bounded transport-exit succession (M-01): a
	hop never ends successor-less while the shard has live work. ``max_slices``
	/ ``soft_budget_s`` are test knobs; production uses the constants."""
	hop_user = frappe.session.user
	deps = deps or _default_deps()
	site = frappe.local.site
	holder = f"jarvis-pump::{site}::{relay_target_id}::hop{hop_counter}"

	hop_started_mono = _monotonic()
	# A stale queued hop must not acquire/restamp legacy-RQ work before its
	# later kill-switch check. Durable mode flips already hold the shard lock.
	if _row_transport_mode(relay_target_id) == _MODE_LEGACY and frappe.db.has_column(
		TURN, "collaboration_executor"
	):
		if frappe.db.exists(
			TURN,
			{
				"relay_target_id": relay_target_id,
				"collaboration_executor": "rq",
				"state": ["in", ts.NONTERMINAL_STATES],
			},
		):
			return {"acquired": False, "relay_target_id": relay_target_id}
	lease_stamp = _monotonic()  # taken BEFORE the acquire: the DB expiry is later
	won, epoch = ts.lease_acquire(relay_target_id, holder, hop_counter=hop_counter)
	if not won or epoch is None:
		return {"acquired": False, "relay_target_id": relay_target_id}
	_write_lease_mirror(relay_target_id)

	ctx = PumpContext(
		relay_target_id=relay_target_id,
		epoch=epoch,
		holder=holder,
		hop_counter=hop_counter,
		site=site,
		deps=deps,
		lease_valid_until=lease_stamp + ts.LEASE_TTL_S,
	)
	now = _monotonic()
	ctx.soft_deadline = now + soft_budget_s
	ctx.hard_deadline = now + hard_deadline_s
	ctx.last_heartbeat = now

	# CDX-21 (Residual B): honour the kill switch at hop START (post-acquire, pre-drain). A hop
	# queued before an operator flipped the row to legacy must NOT begin draining — release the
	# lease WITHOUT succession and park any live turns, so Phase-0/legacy takes over (this IS the
	# "queued successor rechecks the row before processing" boundary). Bounds kill latency to
	# cache TTL + one slice. ``draining`` is not the kill switch (the pump keeps draining in-flight).
	if _kill_switch_engaged(relay_target_id):
		_halt_for_kill_switch(ctx)
		ts.reset_lock_tracking()
		return {"acquired": True, "exit": "kill_switch", "epoch": epoch}

	try:
		ctx.mux = deps.make_mux(relay_target_id, epoch)
	except Exception as mux_exc:
		# Could not build the transport this hop. CDX-1: do NOT exit successor-less —
		# release the lease (epoch-guarded) and enqueue a bounded-backoff successor if
		# the shard still has live work, so a make_mux failure cannot strand a turn
		# until the watchdog. Do not crash the job.
		frappe.log_error(title="pump.make_mux", message=frappe.get_traceback())
		# A copied site never reaches the agent: retrying only loops. Spend the
		# budget at once so the turns park and the lease is released without a successor.
		copy_site = isinstance(mux_exc, SiteIsCopyError)
		_schedule_successor_on_exit(
			ctx, transport_retry=TRANSPORT_RETRY_MAX if copy_site else transport_retry
		)
		return {"acquired": True, "exit": "no_transport", "epoch": epoch}

	# C1 (WP-2 Stage B): watch the cross-process accept wake bus on its own thread so
	# an accept's LPUSH interrupts the slice's idle block AT ONCE (event-driven, not
	# the SLICE_BLOCK_S poll ceiling). Best-effort; stopped in the finally.
	wake = _WakeThread(relay_target_id, ctx.mux).start()

	outcome = "handoff"
	op_errors = 0
	conflicts = 0  # consecutive slices lost to a snapshot race
	try:
		# R0 (#773): renew before the first gateway write. Only kill-switch reads and the
		# connect ran since the committed acquire, and a slow connect can outlive the
		# lease: a lost lease exits here, before any write.
		_renew_lease(ctx)
		_reconcile_on_start(ctx)
		slices = 0
		while _hop_continues(ctx):
			try:
				result = drain_slice(ctx)
				op_errors = 0
				conflicts = 0
			except ts.LeaseLostExit:
				outcome = "lease_lost"
				break
			except _operational_errors():
				op_errors += 1
				if op_errors >= DB_BACKOFF_ATTEMPTS:
					_park_affected_recovering(ctx)
					outcome = "db_disconnect"
					break
				_backoff_reconnect(op_errors)
				if not _restore_hop_user(hop_user, target=relay_target_id):
					# Leave the lease to expire. Mux teardown must also skip quarantine writes.
					ctx.identity_lost = True
					outcome = "identity_lost"
					break
				continue
			except Exception as e:
				# A slice step (dispatch, cancel sweep, yield sweep) lost a snapshot race:
				# ``QueryDeadlockError`` is not an ``OperationalError``, so without this
				# it would end the hop with no handoff and no successor, stalling every
				# turn on the shard until the next send or the */5 watchdog. The server
				# has already aborted the transaction; roll Frappe's side back and let the
				# next slice re-read the present. Anything else still propagates.
				if not txn.is_write_conflict(e):
					raise
				frappe.db.rollback()
				ts.reset_lock_tracking()
				# The database answered, so this is no step toward the disconnect park.
				op_errors = 0
				conflicts += 1
				_telemetry("write_conflict", target=relay_target_id, attempt=conflicts, error=str(e)[:200])
				if conflicts >= WRITE_CONFLICT_ATTEMPTS:
					# The same race keeps winning: stop retrying in place and let the hop's
					# crash handling take over rather than spin against a hot row.
					raise
				_sleep(WRITE_CONFLICT_BACKOFF_S * conflicts)
				continue
			slices += 1
			if result == "idle_exit":
				outcome = "idle"
				break
			if result == "transport_closed":
				# D5 §5-d: socket died — end the hop. CDX-1: the exit branch below
				# releases the lease (epoch-guarded) and enqueues an explicit successor,
				# which re-acquires with a fresh socket and reconciles from durable state
				# (re-attach live lanes / snapshot-recover a missed terminal).
				outcome = "transport_closed"
				break
			if max_slices is not None and slices >= max_slices:
				outcome = "max_slices"
				break
		if outcome == "handoff":
			_handoff(ctx)
		elif outcome == "transport_closed":
			# CDX-1: a mid-hop socket death must not exit successor-less — release the
			# lease (epoch-guarded) and enqueue a bounded-backoff successor so a live
			# turn is re-attached/snapshot-recovered by the next hop, not stranded.
			_schedule_successor_on_exit(ctx, transport_retry=transport_retry)
	except ts.LeaseLostExit:
		outcome = "lease_lost"
	except Exception:
		# M-01: any other exception (a RuntimeProfileError in a recovery tail, a deadlock
		# the operational list does not cover, a bug in a sweep) used to leave the RQ job
		# with NO successor: the lease stayed held for its TTL and every live reply on the
		# shard froze until the next send or the */5 watchdog. Roll back the half-done txn,
		# record it, and take the same bounded exit as a transport loss: an immediate
		# successor while the retry budget lasts (a clean handoff resets it); past the
		# budget the shard's turns are parked `recovering`, so customers see the banner,
		# and the watchdog revives the shard.
		outcome = "crashed"
		try:
			frappe.db.rollback()
			frappe.log_error(title="pump.hop_crash", message=frappe.get_traceback())
		except Exception:
			pass
		_schedule_successor_on_exit(ctx, transport_retry=transport_retry, reason=_HOP_CRASHED_REASON)
	finally:
		try:
			wake.stop()
		except Exception:
			pass
		try:
			if ctx.mux is not None:
				ctx.mux.stop()
		except Exception:
			pass
		ts.reset_lock_tracking()
		# Mux telemetry (RelayMux.stats(), read after mux.stop() above - the
		# counters are plain ints, safe to read post-stop). reader_errors is the
		# #1449-regression counter: a reader-thread routing bug on a known lane
		# should never happen and must be visible in the hop line, not only
		# discoverable via a live probe.
		mux_stats: dict = {}
		if ctx.mux is not None:
			try:
				mux_stats = ctx.mux.stats()
			except Exception:
				mux_stats = {}
		# C4 pump occupancy + hop_duration_ms (replaces the obsolete worker_hold in
		# pump mode: a hop is a shared drain, not a held worker-per-turn).
		_telemetry(
			"hop",
			target=relay_target_id,
			hop=hop_counter,
			epoch=epoch,
			exit=outcome,
			occupancy=ctx.peak_occupancy,
			duration_ms=round((_monotonic() - hop_started_mono) * 1000.0, 1),
			reader_errors=mux_stats.get("reader_errors", 0),
			stray_frames=mux_stats.get("stray_frames", 0),
			deltas_dropped=mux_stats.get("deltas_dropped", 0),
			lanes_quarantined=mux_stats.get("lanes_quarantined", 0),
			writes_refused=mux_stats.get("writes_refused", 0),
			writes_poisoned=mux_stats.get("writes_poisoned", 0),
			io_deferrals=ctx.io_deferrals,
			sends_returned=ctx.sends_returned,
			abort_retries=ctx.abort_retries,
			waited_for_ack=int(ctx.sends_closed),
		)
	return {"acquired": True, "exit": outcome, "epoch": epoch}


def _hop_continues(ctx: PumpContext) -> bool:
	"""The drain loop's budget. Before the soft budget: yes. Past it, the hop stays only
	while a ``chat.send`` ack is still out (R2), sending nothing new, and never past the
	hard deadline: an ack is processed by the hop whose connection it comes back on, so
	the successor never inherits a claimed turn it cannot see acked."""
	now = _monotonic()
	if now >= ctx.hard_deadline:
		return False
	if now < ctx.soft_deadline:
		return True
	if not ctx.pending_acks:
		return False
	ctx.sends_closed = True
	return True


# --------------------------------------------------------------------------- #
# drain_slice — the reactor body (a standalone function, F/§8-E)
# --------------------------------------------------------------------------- #


def drain_slice(ctx: PumpContext) -> str:
	"""One reactor slice. Returns ``"idle_exit"`` (lease released — the hop exits)
	or ``"continue"``. Steps:

	  1. drain the wake bus (advisory);
	  2. promote queued turns (reserve credit at queued->preparing under the shard
	     lock, then dispatch prepare — the CREDIT gate for leaving `queued`);
	  3. dispatch ready turns (ready->dispatching stamping the epoch, mux
	     ``send_chat`` with the run_id idempotency key, ack -> dispatching->
	     streaming with gateway_run_id; a DEFINITE ok:false rejection ->
	     dispatching->errored + credit release; the ack-timeout sentinel -> park
	     recovering);
	  4. pump the mux reader (apply deltas/tools/terminals via the lane handlers);
	  5. propagate a lease loss signalled from a lane callback;
	  6. cancel-requested sweep (out-of-band ``chat.abort`` then the aborted
	     terminal + settle);
	  6b. agent-yield continuation-wait sweep (expire runs past
	      YIELD_CONTINUATION_WAIT_S with no follow-up run on the session_key —
	      settle exactly as the original yield would have, just delayed);
	  7. heartbeat + lease renew (0 rows ⇒ lease-loss exit);
	  8. idle-exit conditional release (0 rows ⇒ CONTINUE, OAR-12).

	Returns ``"transport_closed"`` when the mux socket died (D5 §5-d — only
	socket/lease/site-DB end the whole hop): the hop returns so the successor
	re-acquires with a FRESH socket and reconciles/re-attaches (or snapshot-recovers
	a missed terminal) from durable state, rather than spinning a dead socket to the
	soft budget.
	"""
	drain_wake(ctx.relay_target_id)
	_flush_pending_observes(ctx)
	_flush_adoptions(ctx)

	# CDX-11 + CDX-17: issue -> POLL -> promote. ISSUE the due mid-hop capacity refresh
	# (non-blocking), then RESOLVE it BEFORE promotion so an already-resolved refresh that
	# raised the foreign count is folded before ANY cold admission (no stale-count admit),
	# and a due-but-unresolved refresh holds NEW cold promotions at ZERO for this slice
	# (_promote_queued gates on ctx.pending_snapshot). In-flight lanes keep applying deltas
	# regardless — the snapshot poll never blocks and mux.dispatch runs below.
	_maybe_refresh_capacity(ctx)
	_poll_snapshot(ctx)  # CDX-11: fold a resolved refresh (or fail-close a timed-out one) pre-promote
	promoted = _promote_queued(ctx)
	# OARF-5: issues chat.send acks, parks them (never blocks). R2: none once the hop is
	# handing over; the successor dispatches them.
	dispatched = 0 if ctx.sends_closed else _dispatch_ready(ctx)
	pending_before = len(ctx.pending_acks) + len(ctx.pending_recoveries)
	_poll_pending(ctx)  # OARF-5: resolve done acks/recovery tails; ack-timeout deadlines
	# A turn advanced (ack -> streaming/errored, recovery tail settled) when the in-flight
	# RPC set shrank — that is drain progress even in a slice with no mux frame applied.
	polled_progress = (len(ctx.pending_acks) + len(ctx.pending_recoveries)) < pending_before

	# The prelude above reads with plain SELECTs (``_dispatch_ready``) and a lost CAS in it
	# returns without committing, so the transaction can reach ``dispatch`` holding a
	# snapshot up to a slice old. Every event handler below locks or writes rows a web
	# request may have committed since (the reply row's file card), which snapshot
	# isolation refuses with 1020: the ~80 s export stall. End it here so each event
	# starts on the present. Nothing uncommitted is pending: each prelude step commits
	# its own win.
	txn.fresh_snapshot()
	applied = ctx.mux.dispatch(block_s=SLICE_BLOCK_S) if ctx.mux is not None else 0
	if ctx.lease_lost:
		ts.lease_lost_exit(ctx.lease_lost)
	# D5 §5-d: a dead socket ends the hop (the reader's Closing already failed the
	# pending futures + fired on_closing per lane). Keeping the lease held, the
	# successor hop re-attaches from durable state with a fresh connection.
	if ctx.mux is not None and ctx.mux.is_closed():
		return "transport_closed"

	_cancel_sweep(ctx)
	_yield_wait_sweep(ctx)  # OAR-image-defer: expire runs past YIELD_CONTINUATION_WAIT_S

	# GAP 3 A2: progress = the slice did real drain work (promoted / dispatched a turn
	# or applied a mux frame) OR the pump is correctly capacity-blocked (fail-closed:
	# gateway visibility UNKNOWN, where a takeover cannot help — not a wedge). Only a
	# genuine "should be draining but isn't" leaves the progress stamp un-advanced.
	# A maintenance hold is the same kind of correct block (new turns wait for it on
	# purpose), but only while no lane is in flight: a stuck lane must still read stuck.
	progressed = (
		promoted > 0
		or dispatched > 0
		or applied > 0
		or polled_progress
		or not ctx.gateway_active_known
		or (ctx.hold_active and not ctx.runs)
	)
	_heartbeat_and_renew(ctx, progressed)

	# Any work this slice (or a lane/ack still open) restarts the idle-linger clock.
	if promoted or dispatched or applied or ctx.runs or ctx.pending_acks or ctx.pending_recoveries:
		ctx.idle_since = None
	if _idle_exit(ctx):
		return "idle_exit"
	return "continue"


# --------------------------------------------------------------------------- #
# Step 2 — promote (full-credit admission under the shard lock, D3 Race 2)
# --------------------------------------------------------------------------- #


def _maybe_refresh_capacity(ctx: PumpContext) -> None:
	"""CDX-17: on the mid-hop snapshot cadence, ISSUE the ``sessions.list`` capacity
	refresh WITHOUT blocking and park it for ``_poll_snapshot`` (issue-and-poll, exactly
	like acks/recovery tails). NO slice may block on this control RPC — while it is
	pending the pump serves with its last-known foreign count (stale-while-refreshing,
	TTL-bounded by ``_reconcile_gateway_active``). A skipped issue (no mux / issue failed)
	folds a failed snapshot so the CDX-11 fail-closed path engages instead of going stale
	forever. One in-flight refresh at a time (guarded by ``pending_snapshot``)."""
	if ctx.pending_snapshot is not None:
		return  # a refresh is already in flight — do not stack another
	if _monotonic() - ctx.last_snapshot_mono < SNAPSHOT_REFRESH_S:
		return  # not due yet
	if not _io_admit(ctx):
		# #773: no lease time for the write. Neither fold a failed snapshot (that would
		# wrongly fail capacity closed) nor stamp the cadence: retry next slice.
		return
	try:
		fut = ctx.deps.issue_snapshot(ctx)
	except Exception:
		fut = None
	if fut is None:
		# Cannot issue (no mux / issue failed): fold a failed snapshot (CDX-11 TTL / fail
		# closed) and stamp the cadence so we retry next cycle rather than hot-looping.
		_reconcile_gateway_active(ctx, dict(_SNAPSHOT_FAILED))
		return
	ctx.pending_snapshot = _PendingSnapshot(fut=fut, deadline=_monotonic() + ACK_TIMEOUT_S)


def _poll_snapshot(ctx: PumpContext) -> None:
	"""CDX-17: resolve the parked capacity-refresh RPC WITHOUT blocking — ``fut.done``
	per slice, our slice-level deadline is the ack window. On resolve/timeout fold the
	result into capacity (``_reconcile_gateway_active`` — good snapshot => known + cache;
	failed/timed-out => last-known within TTL else the CDX-11 fail-closed UNKNOWN). While
	pending, do nothing (the pump keeps serving deltas with the last-known view)."""
	ps = ctx.pending_snapshot
	if ps is None:
		return
	if not ps.fut.done and _monotonic() <= ps.deadline:
		return  # still refreshing — never block delta application on it
	ctx.pending_snapshot = None
	try:
		snap = ps.fut.result(0)
	except Exception:
		snap = dict(_SNAPSHOT_FAILED)
	_reconcile_gateway_active(ctx, snap)


def _promote_queued(ctx: PumpContext) -> int:
	"""Reserve credit for eligible `queued` turns at the queued->preparing
	promotion point and enqueue prepare for them (D3 Race 2 / OAR-1/OAR-2).

	LOCK ORDER (OAR-6): control(shard) -> conversation -> turn -> message. We take
	ONLY the shard control row here (``turn_state._lock_shard``), which restates
	the commit-first REPEATABLE-READ discipline: it commits to start a fresh
	transaction so the ``SELECT ... FOR UPDATE`` is the first statement and the
	credit COUNT that follows takes its snapshot AFTER the prior holder committed
	(never a non-locking read before the lock). Both admission call sites (this
	one and accept_send) serialize the credit count+reserve on the SHARD, which is
	what closes the cross-conversation double-admit race (OAR-1). The prepare
	enqueue happens AFTER the commit that releases the lock.

	CDX-17: capacity is refreshed by the issue-and-poll snapshot (``_maybe_refresh_
	capacity`` + ``_poll_snapshot`` on the slice), NOT synchronously here — a stalled
	``sessions.list`` must never block this promotion pass or the delta application that
	follows it. Promote reads the last-known ``gateway_active``/``gateway_active_known``
	view (CDX-11: unknown => zero new promotions)."""
	target = ctx.relay_target_id
	to_prepare: list[str] = []
	if not ctx.gateway_active_known:
		# CDX-11: loud telemetry while admission is held fully closed on unknown capacity.
		_telemetry("capacity_conservative", target=target, held_closed=1)
	try:
		ts._lock_shard(target)  # commit-first; FOR UPDATE is the first statement
		# Read after the lock's commit, so the snapshot is fresh. While an image update holds
		# this workspace, queued turns stay queued (no credit, no prepare, no placeholder) and
		# go out once the hold lifts; the watchdog cancels one that waits too long.
		held = ctx.hold_active = _hold_active()
		active_convs = _pump_active_convs(target)
		promoted_convs: set[str] = set()

		# (a) queued turns that ALREADY hold a credit (reserve-on-send winners):
		#     dispatch prepare, no re-reserve (they are counted in local_res). A held
		#     winner is left alone: the watchdog reclaims its credit and it retries.
		for row in [] if held else _pump_queued_reserved(target):
			conv = row["conversation"]
			if conv in active_convs or conv in promoted_convs:
				continue
			to_prepare.append(row["run_id"])
			promoted_convs.add(conv)

		# (b) cold queued turns (reserved=0): reserve under the credit ceiling.
		# CDX-11: a DUE capacity refresh that has not yet resolved (issued this slice or a
		# still-pending prior one) means the foreign count is UNCONFIRMED — hold NEW cold
		# promotions at ZERO for this slice rather than admit against a possibly-stale count
		# (drain_slice polls the refresh BEFORE this pass, so a resolved one is already
		# folded and pending_snapshot is None here). Reserved-already winners (step a) and
		# in-flight lanes are untouched; only new cold admission waits one slice. A timed-out
		# refresh clears pending_snapshot and engages the _pump_usable_credit fail-closed path.
		if ctx.pending_snapshot is not None:
			_telemetry("capacity_refresh_hold", target=target, cold_held=1)
		while not held and ctx.pending_snapshot is None:
			usable = _pump_usable_credit(ctx)
			if usable <= 0:
				break
			candidate = _pick_next_cold(target, active_convs, promoted_convs)
			if candidate is None:
				break
			if ts.reserve_credit(candidate["run_id"]):
				to_prepare.append(candidate["run_id"])
				promoted_convs.add(candidate["conversation"])
			# else lost the row to a concurrent actor; loop re-reads.

		frappe.db.commit()  # releases the shard lock; reservations durable
	except Exception:
		frappe.db.rollback()
		ts.reset_lock_tracking()
		raise
	ts.reset_lock_tracking()
	if held:
		_telemetry("hold_defer", target=target)
		_request_hold_refresh(ctx)

	for run_id in to_prepare:
		try:
			ctx.deps.dispatch_prepare(run_id, target)
		except Exception:
			frappe.log_error(title="pump.promote.dispatch_prepare", message=frappe.get_traceback())
		# C5 queue_wait_ms: how long this turn waited queued before promotion.
		_telemetry("promote", target=target, run_id=run_id, queue_wait_ms=_queue_wait_ms(run_id))
	if to_prepare:
		# SUX-2 in pump mode: a promotion shifts every remaining queued turn's
		# approximate position — republish queue:position (bounded fan-out). Reuses
		# Phase-0's publisher (it selects state='queued' rows, which the pump owns
		# once configured). Best-effort.
		try:
			from jarvis.chat import admission

			admission._publish_queue_positions(target)
		except Exception:
			pass
	return len(to_prepare)


def _pump_usable_credit(ctx: PumpContext) -> int:
	"""usable = hard_cap - inflight - safety_reserve (§9-D2). inflight = local
	reservations (reserved OR dispatching/streaming/terminal_observed, unexpired) +
	FOREIGN gateway active runs.

	CDX-11: the static hard cap is what ships (the design's "learned 60-75%
	utilization controller" is a documented follow-up, NOT implemented — so there is
	no ``min(hard, learned)`` theatre here). When gateway visibility is UNKNOWN (a
	degraded snapshot AND no last-known observation within TTL), admission FAILS CLOSED:
	ZERO new promotions until a snapshot succeeds again (the cap-1 compromise is dropped
	— with an invisible foreign run any positive local admission can oversubscribe the
	container). In-flight turns are unaffected (they already hold their reservation /
	stream; only NEW cold admissions are held). A loud telemetry warning fires while
	held (``_promote_queued``)."""
	from jarvis.chat import admission

	hard = admission._max_inflight()
	local_res = _pump_local_reservations(ctx.relay_target_id)
	if not ctx.gateway_active_known:
		# Fully fail-closed: never admit a NEW turn on top of an unseen foreign run.
		return 0
	inflight = local_res + max(0, int(ctx.gateway_active))
	return hard - inflight - SAFETY_RESERVE


def _pump_local_reservations(target: str) -> int:
	"""D3 Race 2 ``local_res``: turns consuming a credit on the shard — reserved
	(pre-dispatch) OR in-flight (dispatching/streaming/terminal_observed) — whose
	reservation has not expired. An expired UNCLAIMED reservation is excluded so
	its credit auto-reclaims on the next recompute (OAR-5)."""
	return int(
		frappe.db.sql(
			"""SELECT COUNT(*) FROM `tabJarvis Chat Turn`
			WHERE relay_target_id=%(t)s
			  AND ( reserved=1 OR state IN ('dispatching','streaming','terminal_observed') )
			  AND ( reservation_expires_at IS NULL OR reservation_expires_at > %(now)s )""",
			{"t": target, "now": ts._now()},
		)[0][0]
	)


def _pump_active_convs(target: str) -> set[str]:
	"""Conversations with a turn already in flight (single-flight scope). CDX-24:
	includes ``recovering`` — a parked turn's old gateway run may still be live and
	owned by turn_recovery, so the pump must NOT promote/reserve a second queued turn
	on that conversation until the parked turn settles (done/errored/cancelled), at
	which point the queued turn promotes on the next slice. Single-flight scope ONLY;
	credit accounting (``_pump_local_reservations``/``_shard_inflight``) is unchanged,
	so other conversations keep dispatching against the freed capacity."""
	rows = frappe.db.sql(
		"""SELECT DISTINCT conversation FROM `tabJarvis Chat Turn`
		WHERE relay_target_id=%(t)s
		  AND state IN ('preparing','ready','dispatching','streaming','terminal_observed','recovering')""",
		{"t": target},
	)
	return {r[0] for r in rows}


def _pump_queued_reserved(target: str) -> list[dict]:
	from jarvis.chat import collaboration as shared

	paused = "" if shared.writes_ready() else legacy_clause()
	# Only closed executor and schema predicates are formatted; target and time stay bound.
	return frappe.db.sql(  # nosemgrep: frappe-sql-format-injection
		f"""SELECT run_id, conversation FROM `tabJarvis Chat Turn`
		WHERE relay_target_id=%(t)s AND state='queued' AND reserved=1 {executor_clause("pump")} {paused}
		  AND ( reservation_expires_at IS NULL OR reservation_expires_at > %(now)s )
		ORDER BY CASE turn_class WHEN 'interactive' THEN 0 ELSE 1 END, enqueued_at ASC, run_id ASC""",
		{"t": target, "now": ts._now()},
		as_dict=True,
	)


def _pick_next_cold(target: str, active_convs: set[str], promoted_convs: set[str]) -> dict | None:
	"""Choose the next cold (reserved=0) queued turn to reserve — weighted classes
	with a background floor of 1 (SUX-4a: when background work is queued,
	interactive holds at most cap-1 credits), per-conversation single-flight."""
	from jarvis.chat import collaboration as shared

	paused = "" if shared.writes_ready() else legacy_clause()
	# Only closed executor and schema predicates are formatted; target stays bound.
	rows = frappe.db.sql(  # nosemgrep: frappe-sql-format-injection
		f"""SELECT run_id, conversation, turn_class FROM `tabJarvis Chat Turn`
		WHERE relay_target_id=%(t)s AND state='queued' AND reserved=0 {executor_clause("pump")} {paused}
		ORDER BY enqueued_at ASC, run_id ASC LIMIT 200""",
		{"t": target},
		as_dict=True,
	)

	def eligible(r: dict) -> bool:
		conv = r["conversation"]
		return conv not in active_convs and conv not in promoted_convs

	interactive = next((r for r in rows if r["turn_class"] == "interactive" and eligible(r)), None)
	background = next((r for r in rows if r["turn_class"] == "background" and eligible(r)), None)

	if interactive and background:
		from jarvis.chat import admission

		cap = admission._max_inflight()
		int_inflight = _turn_state_count(target, "interactive")
		if cap >= 2 and int_inflight >= cap - 1:
			return background
		return interactive
	return interactive or background


def _turn_state_count(target: str, turn_class: str) -> int:
	return int(
		frappe.db.sql(
			"""SELECT COUNT(*) FROM `tabJarvis Chat Turn`
			WHERE relay_target_id=%(t)s AND turn_class=%(k)s
			  AND state IN ('preparing','ready','dispatching','streaming','terminal_observed')""",
			{"t": target, "k": turn_class},
		)[0][0]
	)


# --------------------------------------------------------------------------- #
# Step 3 — dispatch ready turns (ready -> dispatching -> streaming)
# --------------------------------------------------------------------------- #


def _hold_active() -> bool:
	from jarvis import maintenance_notice

	return maintenance_notice.hold_active_now()


# How often a pump that holds turns back asks the control plane whether the hold is still
# on. The refresh runs in a short job (never in a slice: it is a blocking HTTP call).
HOLD_REFRESH_S = 30


def _request_hold_refresh(ctx: PumpContext) -> None:
	now = _monotonic()
	if ctx.last_hold_refresh_mono and now - ctx.last_hold_refresh_mono < HOLD_REFRESH_S:
		return
	ctx.last_hold_refresh_mono = now
	from jarvis import maintenance_notice

	maintenance_notice.enqueue_refresh()


def _dispatch_ready(ctx: PumpContext) -> int:
	target = ctx.relay_target_id
	if ctx.hold_active:
		# Held (read this slice by _promote_queued): ready turns stay first in line.
		return 0
	# Only the closed pump executor predicate is formatted; target stays bound.
	rows = frappe.db.sql(  # nosemgrep: frappe-sql-format-injection
		f"""SELECT run_id FROM `tabJarvis Chat Turn`
		WHERE relay_target_id=%(t)s AND state='ready' {executor_clause("pump")}
		ORDER BY ready_at ASC, run_id ASC LIMIT 50""",
		{"t": target},
		as_dict=True,
	)
	dispatched = 0
	for r in rows:
		# #773: stop the wave on a dead/poisoned transport, after a write this slice was
		# refused or deferred (at most one refusal wait per slice), and defer (no side
		# effect, the rows stay `ready` first in line) once the lease cannot cover a write.
		if ctx.io_deferred or (ctx.mux is not None and ctx.mux.is_closed()) or not _io_admit(ctx):
			break
		if _dispatch_one(ctx, r["run_id"]):
			dispatched += 1
	return dispatched


def _dispatch_one(ctx: PumpContext, run_id: str) -> bool:
	"""ready -> dispatching (stamp epoch, CONFIRM-only) then ISSUE ``chat.send``
	WITHOUT blocking on its ack (OARF-5): the ack future is parked in
	``ctx.pending_acks`` and resolved by ``_poll_pending`` on a later slice, so a
	dispatch wave never stalls the streaming lanes' delta application. Returns True
	if the send was issued."""
	turn = _read_dispatch_row(run_id)
	if turn is None or turn["state"] != "ready":
		return False
	from jarvis.chat.collaboration import is_collaborative, is_collaborative_session

	if is_collaborative(turn["conversation"]) or is_collaborative_session(
		_load_dispatch(turn).get("session_key")
	):
		from jarvis.chat.collaboration_pump import dispatch_one

		return dispatch_one(ctx, turn)

	# #773: the last check before the first side effect (the CAS); deferred -> untouched.
	if not _io_admit(ctx):
		return False
	# ready -> dispatching: E is FIRST stamped on the turn here, but the CAS now proves
	# the SHARD control row still holds epoch E (confirm_dispatching's EXISTS clause,
	# CDX-2) so a stale pump that read this ready row before a takeover cannot win. On
	# 0 rows, disambiguate on the CONTROL epoch (the turn has no epoch yet): a moved
	# shard epoch => a takeover happened => shared lease-loss exit; an intact shard
	# epoch => an ordinary concurrent cancel/version drift => skip (§10.11).
	if not ts.confirm_dispatching(run_id, int(turn["version"]), ctx.epoch, ctx.relay_target_id):
		if _shard_epoch_lost(ctx):
			ts.lease_lost_exit(run_id)
		return False
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- pump owns its transaction

	owner = frappe.db.get_value(CONV, turn["conversation"], "owner")
	dispatch = _load_dispatch(turn)
	rs = _RunState(
		run_id=run_id,
		conversation=turn["conversation"],
		owner=owner,
		assistant_message=turn.get("assistant_message"),
		session_key=dispatch["session_key"],
		version=int(turn["version"]) + 1,
		gateway_run_id=None,
		send_key=_gateway_key(run_id, dispatch),
		accept_ms=_dt_to_ms(turn.get("enqueued_at")),
	)
	# F-Q8: a payload with no message is never completed from the seed text (that is the
	# raw typed text, before the directive filter). The turn is already ``dispatching``,
	# so it ends through the terminal error path, before ``run:start`` and ``send_chat``.
	if not dispatch["message"]:
		_end_without_message(ctx, rs)
		return False
	ctx.runs[run_id] = rs
	ctx.peak_occupancy = max(ctx.peak_occupancy, len(ctx.runs))

	# run:start is pump-owned + epoch-fenced (R-1): the browser's "running" signal
	# comes only from the writer that actually owns the stream. message_id is REQUIRED
	# by today's ChatView run:start consumer (it pins currentMsgId so Stop can pin the
	# reply even before the first token) — legacy always sends it.
	if owner:
		ts.publish_fenced(
			owner,
			"run:start",
			conversation_id=rs.conversation,
			run_id=run_id,
			message_id=rs.assistant_message,
			pump_epoch=ctx.epoch,
			relay_target_id=ctx.relay_target_id,
		)

	handler = _make_handler(ctx, rs)
	try:
		fut = ctx.mux.send_chat(
			rs.session_key,
			dispatch["message"],
			rs.key,
			handler,
			timeout_s=ACK_TIMEOUT_S,
			start_seq=int(turn.get("last_event_seq") or 0),
			thinking=dispatch.get("thinking"),
			attachments=dispatch.get("attachments"),
		)
	except SendNotStarted as exc:
		# Refused locally before any byte of the frame left: nothing failed, the turn
		# goes back to `ready` under the same key (PR #2201 review).
		_return_unsent(ctx, rs, turn, exc)
		return False
	except AgentUnreachableError as exc:
		# A write that started and failed is ``ack-timeout``: ambiguous, park
		# recovering under the same key. This hop no longer tracks the run.
		_handle_ack_failure(ctx, rs, exc)
		ctx.runs.pop(run_id, None)
		return False
	# Park the ack: polled by _poll_pending; on our deadline the ack-timeout
	# sentinel path fires (park recovering), never a blocking .result(). The window
	# starts now, after the whole frame was written.
	ctx.pending_acks[run_id] = _PendingAck(
		fut=fut,
		deadline=_monotonic() + _ack_window_s(dispatch),
		rs=rs,
		drained_note_ids=dispatch.get("drained_note_ids"),
		history_marks=dispatch.get("history_marks"),
	)
	return True


_EMPTY_MESSAGE_ERROR = "The message could not be prepared for sending. Send it again."


def _end_without_message(ctx: PumpContext, rs: _RunState) -> None:
	"""A claimed (``dispatching``) turn whose payload holds no message: ``dispatching ->
	errored`` with the credit released and ``run:error`` published, by the same path as a
	definite pre-ack rejection (``_handle_ack_failure``).

	It must NOT go through ``_return_unsent``: that undoes the claim, the turn returns to
	``ready`` and the next slice dispatches it again, in a loop."""
	_handle_ack_failure(ctx, rs, AgentUnreachableError(_EMPTY_MESSAGE_ERROR, code="empty-message"))


def _return_unsent(
	ctx: PumpContext, rs: _RunState, prior: dict, exc: SendNotStarted, *, binding=None
) -> None:
	"""A ``chat.send`` refused locally, before any byte of it left, after this pump
	claimed the turn (``ready -> dispatching``). Only the LOCAL ``SendNotStarted`` type
	proves that; a gateway reply carrying the same code never reaches here.

	The claim is undone (``ts.unclaim_unsent_dispatch``): the turn is back in ``ready``
	with its key, request, credit and queue position, plus a server-only marker
	(``unsent_return``) for its new version so a Stop naming this run can still cancel
	it. Nobody is told anything failed: nothing did. The slice stops its wave and
	renews the lease before any later write; this is not drain progress.

	If the unclaim matches nothing, another writer moved the row. On a FRESH snapshot
	(the transaction's own predates that write), ownership comes first: a lost shard
	epoch exits. Then the row decides: gone or no longer ``dispatching`` -> theirs; a
	Stop landed -> it is cancelled as never sent (no ``chat.abort``: there is no run);
	any other version change -> the unclaim is retried once on the new version unless
	the gateway may have the run, else the turn parks ``recovering``. Bounded: one
	retry, one re-check after a lost cancel. ``binding`` marks a shared chat."""
	run_id = rs.run_id
	ctx.runs.pop(run_id, None)
	ctx.shared_preflights.pop(run_id, None)
	ctx.io_deferred = True
	ctx.sends_returned += 1
	outcome = "error"  # anything else reaches the hop's crash path
	try:
		outcome = _resolve_unsent(ctx, rs, prior, binding)
	except ts.LeaseLostExit:
		outcome = "lease_lost"
		raise
	finally:
		_telemetry(
			"send_returned",
			target=ctx.relay_target_id,
			run_id=run_id,
			method="chat.send",
			reason=getattr(exc, "reason", "closed"),
			outcome=outcome,
		)


def _resolve_unsent(ctx: PumpContext, rs: _RunState, prior: dict, binding) -> str:
	run_id, epoch = rs.run_id, ctx.epoch
	stored = empty_reply_recovery.stored_dispatch(prior.get("dispatch_payload"))

	def unclaim(version: int) -> bool:
		payload = None
		if stored is not None:
			payload = json.dumps({**stored, "unsent_return": {"version": version + 1, "epoch": epoch}})

		def unit() -> bool:
			won = ts.unclaim_unsent_dispatch(
				run_id, version, epoch, ctx.relay_target_id, prior=prior, payload=payload
			)
			if won:
				frappe.db.commit()  # nosemgrep: frappe-manual-commit -- pump owns its transaction
			return won

		return txn.replay_on_conflict(unit, label=f"pump.return_unsent {run_id}", fresh=True)

	if unclaim(rs.version):
		return "ready"
	retried = rechecked = False
	while True:
		# The 0-row UPDATE wrote nothing. End the transaction so the reads below see
		# the present, not the snapshot it was opened on.
		frappe.db.rollback()
		if _shard_epoch_lost(ctx):
			ts.lease_lost_exit(run_id)
		row = frappe.db.get_value(
			TURN,
			run_id,
			[
				"state",
				"version",
				"pump_epoch",
				"cancel_requested",
				"gateway_run_id",
				"first_event_at",
				"last_event_seq",
				"conversation",
				"assistant_message",
			],
			as_dict=True,
		)
		if not row or row.state != "dispatching":
			return "changed"
		if int(row.pump_epoch or 0) != epoch:
			ts.lease_lost_exit(run_id)
		if row.cancel_requested:
			if _cancel_unsent(ctx, run_id, row, binding):
				return "cancelled"
			if rechecked:
				return "lost"
			rechecked = True
			continue
		evidence = row.gateway_run_id or row.first_event_at or int(row.last_event_seq or 0)
		if not evidence and not retried:
			retried = True
			if unclaim(int(row.version)):
				return "ready"
			continue
		# No known writer does this; the gateway may hold the run. Never back to ready.
		_park_recovering(ctx, run_id, reason="send-not-started-drift")
		return "parked"


def _cancel_unsent(ctx: PumpContext, run_id: str, row: dict, binding) -> bool:
	"""Stop landed between our claim and a write that never left. Personal chats take
	the aborted terminal and the usual cancelled settlement, fenced on this shard's
	epoch instead of an abort (there is no run to abort). Shared chats: see
	``collaboration_pump.cancel_unsent``. False when the fence matched nothing."""
	if binding is not None:
		from jarvis.chat.collaboration_pump import cancel_unsent

		return cancel_unsent(ctx, run_id, row, binding)

	def unit() -> bool:
		won = ts.record_aborted_terminal(
			run_id, "dispatching", int(row.version), ctx.epoch, control_target=ctx.relay_target_id
		)
		if won:
			frappe.db.commit()  # nosemgrep: frappe-manual-commit -- pump owns its transaction
		return won

	if not txn.replay_on_conflict(unit, label=f"pump.cancel_unsent {run_id}", fresh=True):
		return False
	_settle_aborted(ctx, run_id, int(row.version) + 1, row.conversation, row.assistant_message)
	return True


def _settle_aborted(
	ctx: PumpContext, run_id: str, version: int, conversation: str, assistant_message: str | None
) -> None:
	"""Settle a recorded aborted terminal (``version`` is the terminal row's) to
	``cancelled`` through the settlement seam."""
	owner = frappe.db.get_value(CONV, conversation, "owner")
	try:
		ctx.deps.invoke_settlement(
			run_id,
			relay_target_id=ctx.relay_target_id,
			epoch=ctx.epoch,
			version=version,
			terminal_kind="relay:error",
			terminal_payload={"aborted": True},
			assistant_message=assistant_message,
			owner=owner,
			conversation=conversation,
			deps=ctx.deps,
		)
	except ts.LeaseLostExit:
		ctx.lease_lost = run_id
		raise


def _ack_window_s(dispatch: dict) -> float:
	"""The ``chat.send`` ack window for a dispatch payload: the size-based window
	prepare stored (legacy parity, ``turn_handler._ack_timeout_s``), never below
	ACK_TIMEOUT_S; a payload from before the key existed gets ACK_TIMEOUT_S."""
	try:
		stored = float(dispatch.get("ack_timeout_s") or 0)
	except (TypeError, ValueError):
		stored = 0.0
	return max(ACK_TIMEOUT_S, stored)


def _poll_pending(ctx: PumpContext) -> None:
	"""OARF-5: resolve every in-flight ack / recovery-tail / capacity-refresh RPC
	WITHOUT blocking — ``fut.done`` checks per slice, our slice-level deadline is the
	ack-timeout. A real epoch loss raised here (via ``lease_lost_exit``) propagates to
	the shared hop exit."""
	_poll_acks(ctx)
	_poll_recoveries(ctx)
	_recheck_quiet(ctx)
	_recheck_cut(ctx)
	# NB: the capacity-refresh snapshot is polled in drain_slice BEFORE promote (CDX-11 —
	# issue -> poll -> promote), not here, so a resolved refresh folds ahead of admission.


def _poll_acks(ctx: PumpContext) -> None:
	for run_id in list(ctx.pending_acks):
		pa = ctx.pending_acks[run_id]
		done = pa.fut.done
		if not done and _monotonic() <= pa.deadline:
			continue  # still in flight, under the ack window — leave for a later slice
		ctx.pending_acks.pop(run_id, None)
		_settle_ack(ctx, pa)


def _settle_ack(ctx: PumpContext, pa: _PendingAck) -> bool:
	"""Process one popped ack. Done -> its frame, or the stored error; not done and
	past our deadline -> ``result(0)`` cleans up the mux map and raises the ack-timeout
	sentinel (the timeout, not a blocking wait). False when the ack failed."""
	try:
		ack = pa.fut.result(0)
	except AgentUnreachableError as exc:
		if pa.adopted is not None:
			_adopted_send_failed(ctx, pa, exc)
			return False
		_handle_ack_failure(ctx, pa.rs, exc)
		return False
	_on_ack_success(ctx, pa, ack)
	if pa.adopted is not None:
		_schedule_adopted_check(ctx, pa.rs.run_id)
	return True


def _resolve_ack_first(ctx: PumpContext, rs: _RunState) -> bool:
	"""A run that fails at once can have its terminal applied in the same slice as its
	ack, before ``_poll_acks`` saw the ack, while the turn is still ``dispatching``:
	every terminal CAS needs ``streaming``, so the turn would strand until its
	deadline. The gateway acks before it runs anything and the reader resolves the
	future on arrival, so a done ack is waiting here: process it first. False when
	the ack itself failed (already handled, nothing left to settle)."""
	pa = ctx.pending_acks.get(rs.run_id)
	if pa is None or not pa.fut.done:
		return True
	ctx.pending_acks.pop(rs.run_id, None)
	return _settle_ack(ctx, pa)


def _on_ack_success(ctx: PumpContext, pa: _PendingAck, ack: dict) -> None:
	"""Process a resolved ``chat.send`` ack: rekey to the gateway run id if it
	differs, then dispatching -> streaming (epoch-fenced). A real 0-rows epoch
	loss routes through the shared lease-loss exit."""
	rs = pa.rs
	payload = ack.get("payload") or ack.get("result") or {}
	gw = payload.get("runId") or rs.key
	if gw != rs.key and ctx.mux is not None:
		ctx.mux.rekey_run(rs.key, gw)
	rs.gateway_run_id = gw
	if ts.mark_streaming(rs.run_id, rs.version, ctx.epoch, gateway_run_id=gw):
		rs.version += 1
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- pump owns its transaction
		# R-2: the ack PROVES delivery, so clear EXACTLY the agent-correction notes
		# prepare folded into this prompt (id-keyed, idempotent) — never on an
		# ack-timeout. Best-effort.
		if ":dashboard:collab:" in rs.session_key:
			from jarvis.chat.collaboration_notes import clear_after_ack
			from jarvis.chat.collaboration_turn import binding_for_run

			try:
				clear_after_ack(binding_for_run(rs.run_id), rs.run_id, pa.drained_note_ids)
			except Exception as exc:
				frappe.db.rollback()
				frappe.log_error(
					title="shared chat: decision-note cleanup failed",
					message=f"run={rs.run_id}; cause={type(exc).__name__}",
				)
		else:
			_clear_agent_notes_on_ack(rs.conversation, pa.drained_note_ids)
			if pa.history_marks:
				from jarvis.chat import history_recall

				history_recall.store_marks(rs.conversation, pa.history_marks)
		return
	# 0 rows: distinguish a real epoch loss from a benign version drift (e.g. a
	# concurrent cancel bumped version out-of-band).
	if _epoch_lost(ctx, rs.run_id):
		ts.lease_lost_exit(rs.run_id)
	rs.version = _resync_version(rs.run_id)


def _handle_ack_failure(ctx: PumpContext, rs: _RunState, exc: AgentUnreachableError) -> bool:
	"""Ack did not resolve OK. The ``ack-timeout`` sentinel (also the Closing/WS
	drop sentinel, OAR-10) is AMBIGUOUS — the request was written, the peer may
	have accepted it — so park recovering. A DEFINITE pre-ack rejection (ok:false
	with a concrete code, whatever the code says) is dispatching->errored + credit
	release (OAR-8). A local ``SendNotStarted`` at the send never comes here
	(``_return_unsent``)."""
	run_id = rs.run_id
	code = getattr(exc, "code", None)
	if code == "ack-timeout":
		_park_recovering(ctx, run_id, reason="ack-timeout")
		return False
	# Definite rejection.
	err = str(exc)

	def errored() -> bool | None:
		"""dispatching->errored plus the placeholder's error stamp, committed together.
		True on a win, False on a CAS loss, None when the turn is gone. Replayed whole
		on a snapshot race: that race aborts the CAS too, so committing the rest would
		publish run:error for a turn still marked dispatching."""
		turn = ts.read_turn(run_id)
		if turn is None:
			return None
		if not ts.dispatch_errored(run_id, int(turn["version"]), ctx.epoch, error=err):
			return False
		# Mark the placeholder errored (streaming off + error) so a reload renders the
		# failure instead of a stuck spinner (matches legacy _mark_errored).
		if rs.assistant_message:
			try:
				ts._run_cas(
					f"UPDATE `tab{MSG}` SET streaming=0, error=%(e)s WHERE name=%(m)s",
					{"e": err[:1000], "m": rs.assistant_message},
				)
			except Exception as e:
				if txn.is_write_conflict(e):
					raise
				# Any other failure costs only the placeholder stamp, as before; say so.
				frappe.log_error(
					title="pump: ack-failure placeholder stamp failed", message=frappe.get_traceback()
				)
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- pump owns its transaction
		return True

	txn.fresh_snapshot()
	outcome = txn.replay_on_conflict(errored, label=f"pump ack failure {run_id}")
	if outcome is None:
		return False
	if outcome:
		# jarvis#1425 review (live e2e2, 2026-09-27): a definite pre-ack
		# rejection moves the Turn out of dispatching (ts.dispatch_errored
		# above) without going through invoke_settlement or turn_handler -
		# poke directly, right after this terminal's own commit.
		from jarvis.chat import llm_switch

		llm_switch.apply_if_active(source="pump._handle_ack_failure")
		_seal_file_box_sheet(rs.conversation, run_id)
		if rs.owner:
			# SUX-11: a definite pre-ack rejection is a real error — publish run:error
			# with today's classification code + message_id (not a bare run:end).
			# SUXF-2: carry changed_data=False — this is a pre-ack rejection, the run
			# never started, so "No changes were made to your data" is honest (parity
			# with prepare._prepare_error + legacy turn_handler._publish_run_error).
			ts.publish_fenced(
				rs.owner,
				"run:error",
				conversation_id=rs.conversation,
				run_id=run_id,
				message_id=rs.assistant_message,
				error=err,
				# #702 review: pass `exc` through so this classifies the same way
				# turn_handler's own pre-ack AgentUnreachableError path does
				# ("unreachable", via isinstance) instead of guessing from `err`'s
				# text alone - a rejection code like "policy_denied" matches no
				# keyword and would otherwise fall into the mid-run "gateway"
				# default, telling the customer a pre-ack rejection is a brief
				# hiccup worth retrying, which it is not.
				code=_classify_error(err, exc),
				changed_data=False,
				pump_epoch=ctx.epoch,
				relay_target_id=ctx.relay_target_id,
			)
		return False
	if _epoch_lost(ctx, run_id):
		ts.lease_lost_exit(run_id)
	return False


# --------------------------------------------------------------------------- #
# Lane handlers — wire the mux integrity classes to turn_state CAS + publishes
# --------------------------------------------------------------------------- #


def _resync_fresh(rs: "_RunState") -> None:
	"""Before replaying a CAS that lost a snapshot race: re-read the version it fences
	on, then drop the snapshot that read opened, so the replay runs on the present."""
	rs.version = _resync_version(rs.run_id)
	txn.fresh_snapshot()


def _flush_deltas(ctx: PumpContext, rs: _RunState) -> None:
	"""OARF-6: flush the batched cumulative mirror — ONE ``apply_delta`` CAS +
	commit + fenced ``assistant:delta`` publish for the whole accumulated batch.
	No-op when nothing is pending. Raises ``LeaseLostExit`` on a real epoch loss
	(the caller converts it to ``ctx.lease_lost``); a benign 0-rows (watermark dup
	/ version drift) re-syncs the version and returns."""
	if rs.pending_seq is None:
		return
	if ":dashboard:collab:" in rs.session_key:
		# A secret can span arbitrary deltas; publishing an earlier prefix
		# cannot be undone by a later scrub. Shared replies are projected only
		# from the complete scrubbed terminal. Status/receipt notices stay live.
		rs.pending_seq = None
		rs.pending_text = rs.pending_delta = ""
		rs.pending_shown = None
		rs.events_since_flush = 0
		rs.last_flush_mono = _monotonic()
		return
	seq, text, delta = rs.pending_seq, rs.pending_text, rs.pending_delta
	shown = text if rs.pending_shown is None else rs.pending_shown
	rs.pending_seq = None
	rs.pending_delta = ""
	rs.events_since_flush = 0
	rs.last_flush_mono = _monotonic()

	# The CAS writes the turn row and the reply row, both of which other connections
	# write (Stop bumps the turn's version, a tool's web request writes the reply's
	# file card). ``on_terminal`` runs this flush before settling, and a terminal is
	# precious: a snapshot-race loss here would quarantine the turn. Start on the
	# present and replay a lost race once (the version it fences on re-read first).
	txn.fresh_snapshot()
	won = txn.replay_on_conflict(
		lambda: ts.apply_delta(
			run_id=rs.run_id,
			version=rs.version,
			epoch=ctx.epoch,
			event_seq=seq,
			assistant_message=rs.assistant_message,
			content=text,
		),
		label=f"pump delta flush {rs.run_id}:{seq}",
		before_replay=lambda: _resync_fresh(rs),
	)
	if won:
		rs.version += 1
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- pump owns its transaction
		if rs.owner:
			# SUX-1/SUX-6: the event name + payload MUST match what today's ChatView
			# already consumes — it renders on `assistant:delta` with {message_id,
			# text} (cumulative mirror). publish_fenced adds (turn_id, event_seq) so
			# the client dedupes a replayed frame. `delta` is the accumulated
			# incremental fragment since the last flush. The stored mirror above is
			# the raw text; the chat is sent `shown` (step text removed).
			ts.publish_fenced(
				rs.owner,
				"assistant:delta",
				conversation_id=rs.conversation,
				run_id=rs.run_id,
				event_seq=seq,
				message_id=rs.assistant_message,
				text=shown,
				delta=delta,
				pump_epoch=ctx.epoch,
				relay_target_id=ctx.relay_target_id,
			)
			_emit_stream_telemetry(rs)
	else:
		# Benign (watermark dup / version drift) vs real epoch loss.
		if _epoch_lost(ctx, rs.run_id):
			ts.lease_lost_exit(rs.run_id)
		rs.version = _resync_version(rs.run_id)


def _flush_all_pending(ctx: PumpContext) -> None:
	"""OARF-6: flush every active lane's batched deltas (called at hop handoff so a
	sub-threshold tail batch is not left in memory across the hop boundary). A lease
	loss during a flush ends the hop via the shared exit. Best-effort otherwise."""
	for rs in list(ctx.runs.values()):
		try:
			_flush_deltas(ctx, rs)
		except ts.LeaseLostExit:
			ctx.lease_lost = rs.run_id
		except Exception:
			frappe.log_error(title="pump.flush_pending", message=frappe.get_traceback())


# A yielded run's in-memory ``rs.yield_deadline``/``rs.yield_payload`` live only
# in THIS hop's process and do not survive a hop handoff/takeover (D6 §10.4 hops
# rotate well inside YIELD_CONTINUATION_WAIT_S). This Redis marker is the
# cross-hop signal: a new hop's reconcile (``_reattach_or_recover``) checks it
# before doing its normal missed-terminal snapshot recovery, which would
# otherwise race ahead and error the turn out the instant the gateway shows no
# active run - exactly the state right after the yield, before the deferred
# tool has posted its follow-up. TTL comfortably outlives the wait itself.
_YIELD_PENDING_PREFIX = "jarvis_pump_yield_pending::"
_YIELD_PENDING_TTL_S = YIELD_CONTINUATION_WAIT_S + 60


def _mark_yield_pending(run_id: str) -> None:
	try:
		frappe.cache().set_value(_YIELD_PENDING_PREFIX + run_id, "1", expires_in_sec=_YIELD_PENDING_TTL_S)
	except Exception:
		pass  # best-effort - worst case a takeover mid-wait recovers a beat too eagerly


def _clear_yield_pending(run_id: str) -> None:
	try:
		frappe.cache().delete_value(_YIELD_PENDING_PREFIX + run_id)
	except Exception:
		pass


def _yield_pending(run_id: str) -> bool:
	try:
		return bool(frappe.cache().get_value(_YIELD_PENDING_PREFIX + run_id))
	except Exception:
		return False


def _is_unprompted_yield(run_id: str, kind: str, payload: dict) -> bool:
	"""True for an aborted terminal that is NOT a user Stop: empty/whitespace
	text (a real partial-content abort still errors normally) AND the Turn row's
	``cancel_requested`` is unset (the pump's OWN authoritative stop signal -
	``_cancel_sweep`` is the only thing that drives a genuine user-stop aborted
	terminal, and it always sets this first). A stale read here is safe either
	way: if the flag flips to 1 immediately after, the yield-wait is entered but
	the very next ``_cancel_sweep`` tick finds the Turn still `streaming` with
	`cancel_requested=1` and settles it cancelled anyway (see on_terminal) - one
	slice of latency, never a lost stop."""
	if kind != "relay:error" or payload.get("state") != "aborted":
		return False
	if (payload.get("text") or "").strip():
		return False
	return not bool(frappe.db.get_value(TURN, run_id, "cancel_requested"))


# What ``_resend_once`` did (the empty-reply path logs them as skip reasons).
_RESENT = "resent"
_USED = "used"
_NO_PAYLOAD = "no_payload"
_CAS_LOST = "cas_lost"


def _resend_once(ctx: PumpContext, rs: _RunState, reason: str | None = None) -> str:
	"""Send a turn again ONCE. The Turn goes back to ``ready`` (same row, placeholder and
	stored prompt) and the next ``_dispatch_ready`` pass sends it under a fresh gateway
	key. The stored ``redispatch`` marker allows one re-send per turn, whatever the cause.
	The CAS refuses a turn that streamed anything or was stopped, and a lost CAS settles
	exactly as before. A ``reason`` (the empty reply) is stored as ``redispatch_reason``
	and gives a fresh recovery budget; without it this is the refused-session re-send,
	unchanged.

	Returns ``_RESENT``, ``_USED`` (already re-sent), ``_NO_PAYLOAD`` or ``_CAS_LOST``."""
	from jarvis.chat.collaboration import is_collaborative

	if is_collaborative(rs.conversation):
		return _NO_PAYLOAD

	stored = empty_reply_recovery.stored_dispatch(frappe.db.get_value(TURN, rs.run_id, "dispatch_payload"))
	if stored is None:
		return _NO_PAYLOAD
	if stored.get("redispatch"):
		return _USED
	marker = {"redispatch": 1, "redispatch_reason": reason} if reason else {"redispatch": 1}
	flagged = json.dumps({**stored, **marker})
	label = f"pump requeue {reason.replace('_', ' ') if reason else 'refused session'} {rs.run_id}"
	txn.fresh_snapshot()
	won = txn.replay_on_conflict(
		lambda: ts.requeue_for_redispatch(
			rs.run_id, rs.version, ctx.epoch, flagged, fresh_recovery=bool(reason)
		),
		label=label,
		before_replay=lambda: _resync_fresh(rs),
	)
	if not won:
		if _epoch_lost(ctx, rs.run_id):
			ts.lease_lost_exit(rs.run_id)
		return _CAS_LOST
	# Pump-owned transaction, as for every transition here: the requeue must be durable
	# before the lane retires and the next slice re-sends it. A raise before this point
	# leaves the turn streaming for the hop's own rollback and recovery.
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- pump owns its transaction
	# The next dispatch builds a fresh run state and lane; this one is done.
	ctx.runs.pop(rs.run_id, None)
	return _RESENT


def _redispatch_refused_session(ctx: PumpContext, rs: _RunState, kind: str, payload: dict) -> bool:
	"""admin-v2#656: send a turn again ONCE when the runtime refused it before producing
	anything because it would not resume a CLI live session. The refusal discards the
	stale process, so the same turn sent again starts a fresh one (``_resend_once``).
	True = requeued, the caller must not settle it."""
	if kind != "relay:error" or payload.get("state") != "error" or (payload.get("text") or "").strip():
		return False
	if not _REFUSED_CLI_SESSION_RE.search(payload.get("error") or ""):
		return False
	if _resend_once(ctx, rs) != _RESENT:
		return False
	_telemetry("redispatch_refused_session", run_id=rs.run_id)
	return True


def _resend_empty_reply(ctx: PumpContext, rs: _RunState, kind: str, payload: dict) -> bool:
	"""Send a turn again ONCE when the agent runtime ended it with its plain empty reply
	and nothing ran (``empty_reply_recovery.resend_decision``). One log line per
	decision; none while the re-send is off. Any error except a lost lease rolls back
	first, so the settle's commit cannot carry a half-done requeue, and the turn settles
	as before. True = requeued, the caller must not settle it."""
	try:
		decision = empty_reply_recovery.resend_decision(
			kind=kind,
			payload=payload,
			run_id=rs.run_id,
			conversation=rs.conversation,
			owner=rs.owner,
			assistant_message=rs.assistant_message,
			relay_target_id=ctx.relay_target_id,
			sent_again=rs.key != rs.run_id,
			saw_step=lambda: rs.stepped or bool(_read_run_step_lines(rs.run_id)),
		)
		if decision is None:
			return False
		if not decision.resend:
			_log_resend(ctx, rs, "skip", decision.reason)
			return False
		done = _resend_once(ctx, rs, empty_reply_recovery.REASON)
	except ts.LeaseLostExit:
		raise
	except Exception:
		frappe.db.rollback()
		_log_resend(ctx, rs, "skip", "error")
		return False
	if done != _RESENT:
		_log_resend(ctx, rs, "skip", done)
		return False
	_log_resend(ctx, rs, "resent", decision.reason)
	_note_first_attempt_empty(rs, payload.get("error") or "")
	return True


def _note_first_attempt_empty(rs: _RunState, err: str) -> None:
	"""B1's ``empty_reply`` line (with the context size) for the attempt sent again:
	settlement writes it only for a turn it settles. Its read opens a snapshot in the
	pump's transaction, so end that after. Best-effort."""
	try:
		from jarvis.chat.turn_handler import _note_empty_reply

		_note_empty_reply(rs.run_id, rs.conversation, err, "empty-reply")
		txn.fresh_snapshot()
	except Exception:
		pass


def _log_resend(ctx: PumpContext, rs: _RunState, decision: str, reason: str) -> None:
	empty_reply_recovery.log_decision(
		decision, reason, run_id=rs.run_id, conversation=rs.conversation, target=ctx.relay_target_id
	)


def _settle_terminal(ctx: PumpContext, rs: _RunState, kind: str, payload: dict) -> None:
	"""The CAS + settlement invocation ``on_terminal`` runs for an ordinary
	terminal, factored out so ``_yield_wait_sweep`` can replay it VERBATIM for a
	timed-out agent-yield wait (today's error path, just delayed - see
	``_is_unprompted_yield``). Raises ``ts.LeaseLostExit`` on a lost epoch; the
	caller converts that to ``ctx.lease_lost``.

	ANY settlement (an ordinary terminal, the adopted continuation's own
	terminal, or the sweep's timeout replay) ends a yield-wait if one was in
	progress - clear it here, once, so a later ``_yield_wait_sweep`` tick can
	never see stale fields and re-settle an already-settled turn."""
	rs.yield_deadline = None
	rs.yield_payload = None
	_clear_yield_pending(rs.run_id)
	# The CAS below writes the turn row, which Stop (``request_cancel``) also writes, and
	# the flush before it can leave a plain read (a version re-sync) open. A terminal is
	# precious (a raise here quarantines the lane inside ``RelayMux._apply``, out of the
	# hop's reach), so start it on the present, and if a plain read ever lands between
	# the two, replay the CAS once from a fresh transaction instead of quarantining.
	txn.fresh_snapshot()
	if ":dashboard:collab:" in rs.session_key:
		from jarvis.chat.collaboration_pump import record_terminal

		recorded = record_terminal(ctx, rs, kind, payload)
		won = recorded is not None
		if won:
			rs.version, payload = recorded
	else:
		won = txn.replay_on_conflict(
			lambda: ts.mark_terminal_observed(rs.run_id, rs.version, ctx.epoch, kind, payload),
			label=f"pump settle terminal {rs.run_id}",
			before_replay=lambda: _resync_fresh(rs),
		)
	if not won:
		if _epoch_lost(ctx, rs.run_id):
			ts.lease_lost_exit(rs.run_id)
		return
	rs.version += 1
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- pump owns its transaction
	ctx.deps.invoke_settlement(
		rs.run_id,
		relay_target_id=ctx.relay_target_id,
		epoch=ctx.epoch,
		version=rs.version,
		terminal_kind=kind,
		terminal_payload=payload,
		assistant_message=rs.assistant_message,
		owner=rs.owner,
		conversation=rs.conversation,
		deps=ctx.deps,
	)


def _yield_wait_sweep(ctx: PumpContext) -> None:
	"""Expire runs whose agent-yield continuation-wait (``on_terminal`` /
	``_is_unprompted_yield``) has outrun ``YIELD_CONTINUATION_WAIT_S`` with
	nothing landing on the session_key. Settles EXACTLY as ``on_terminal`` would
	have at the original yield - today's error path, just delayed. Called every
	slice, right after ``_cancel_sweep`` (a Stop mid-wait needs no handling
	here - see on_terminal's comment)."""
	now = _monotonic()
	for rs in list(ctx.runs.values()):
		if rs.yield_deadline is None or now < rs.yield_deadline:
			continue
		payload = rs.yield_payload  # captured BEFORE _settle_terminal clears it
		if ctx.mux is not None:
			# By session_key, never a runId: _route_event may already have
			# adopted the continuation onto a fresh id by now.
			ctx.mux.release_continuation(rs.session_key)
		try:
			_settle_terminal(ctx, rs, "relay:error", payload)
		except ts.LeaseLostExit:
			ctx.lease_lost = rs.run_id
			return


def _make_handler(ctx: PumpContext, rs: _RunState) -> LaneHandler:
	"""Build the per-turn lane callbacks (they run ON THE PUMP THREAD inside
	``mux.dispatch``). A ``LeaseLostExit`` raised inside a callback is CAUGHT and
	converted into ``ctx.lease_lost`` (the mux would otherwise treat a raise as
	poison and quarantine the lane); ``drain_slice`` raises the shared exit after
	``dispatch`` returns. Any OTHER exception propagates so the mux applies its
	integrity class (LOSSY delta -> drop+count+continue; PRECIOUS tool/terminal ->
	quarantine)."""
	from jarvis.chat.collaboration import is_collaborative

	if is_collaborative(rs.conversation):
		from jarvis.chat.collaboration_turn import binding_for_run

		binding = binding_for_run(rs.run_id)
		if not binding or binding.session_key != rs.session_key or binding.actor != rs.owner:
			return LaneHandler()

	def on_delta(event_seq: int, text: str, delta: str, shown: str | None = None) -> None:
		# OARF-6: BATCH the cumulative mirror (relocated _AssistantContentBatcher).
		# Record the latest cumulative text + accumulate the incremental delta, then
		# flush (one apply_delta CAS + commit + publish for the whole batch) only
		# when the size (N=10) or time (250ms) threshold trips — the first delta
		# always flushes immediately (first-token latency, C1). agent already
		# coalesces at ~150ms, so this is bench-side de-duplication of commits+
		# publishes, not a change to what the user eventually sees (cumulative).
		# ``shown`` (step text removed) is what the flush publishes; the mirror
		# keeps ``text``.
		if ctx.lease_lost:
			return
		try:
			rs.pending_seq = event_seq
			rs.pending_text = text
			rs.pending_shown = shown
			rs.pending_delta = (rs.pending_delta + delta) if rs.pending_delta else delta
			rs.events_since_flush += 1
			if rs.events_since_flush >= _DELTA_BATCH_SIZE or (
				(_monotonic() - rs.last_flush_mono) * 1000.0 >= _DELTA_BATCH_INTERVAL_MS
			):
				_flush_deltas(ctx, rs)
		except ts.LeaseLostExit:
			ctx.lease_lost = rs.run_id

	def on_tool(event: dict) -> None:
		# PRECIOUS: a raise here quarantines the lane. The out-of-band receipt
		# writer (R-6) is WP-1d; the default is a no-op. Flush any batched deltas
		# FIRST so the on-disk mirror + realtime order matches the frame order
		# (ordering: flush before any non-delta event, verbatim legacy batcher).
		if ctx.lease_lost:
			return
		try:
			_flush_deltas(ctx, rs)
		except ts.LeaseLostExit:
			ctx.lease_lost = rs.run_id
			return
		ctx.deps.apply_tool(ctx, rs, event)

	def on_status(event_seq: int, status: str) -> None:
		# LOSSY (like a delta): a raise here drops this one frame and continues
		# the lane — a transient "compacting"/"compacted" marker is never worth
		# quarantining a turn over. Flush any batched deltas first so the
		# realtime order matches the frame order (same discipline as on_tool).
		if ctx.lease_lost:
			return
		try:
			_flush_deltas(ctx, rs)
		except ts.LeaseLostExit:
			ctx.lease_lost = rs.run_id
			return
		if rs.owner:
			ts.publish_fenced(
				rs.owner,
				"run:status",
				conversation_id=rs.conversation,
				run_id=rs.run_id,
				event_seq=event_seq,
				message_id=rs.assistant_message,
				status=status,
				pump_epoch=ctx.epoch,
				relay_target_id=ctx.relay_target_id,
			)

	def on_step(event_seq: int, text: str, raw: str | None = None, preamble: bool = False) -> None:
		# The live step line (jarvis.chat.steps). LOSSY like on_status: published, and
		# a newer step replaces it on screen. The published lines are also kept in the
		# cache and saved on the reply at settlement (settlement._stamp_steps).
		# ``raw`` (step text that is also in the reply) is kept for a hop re-attach.
		if ctx.lease_lost:
			return
		try:
			_flush_deltas(ctx, rs)
		except ts.LeaseLostExit:
			ctx.lease_lost = rs.run_id
			return
		# T2 (live-turn-steps): cache every step, not only ``raw`` ones, so a
		# reload (jarvis.chat.api.get_conversation) can rebuild the live step
		# list in direct/harness mode too, where a preamble never rides the
		# reply text and ``raw`` is always None. ``remove_steps``/``strip_steps``
		# both skip a cached entry that is not found in the text they are
		# given (the harness case, by design), so caching the display-shaped
		# ``text`` here is harmless for those callers.
		_append_run_step(rs.run_id, raw or text)
		# ``text`` is already redacted + display-shaped by the relay, so it is the
		# copy that is stored on the reply and shown after a reload, never ``raw``.
		_append_run_step_line(rs.run_id, text)
		if preamble and raw:
			_append_run_preamble(rs.run_id, raw)
		rs.stepped = True
		if rs.owner:
			ts.publish_fenced(
				rs.owner,
				"run:step",
				conversation_id=rs.conversation,
				run_id=rs.run_id,
				event_seq=event_seq,
				message_id=rs.assistant_message,
				text=text,
				pump_epoch=ctx.epoch,
				relay_target_id=ctx.relay_target_id,
			)

	def on_terminal(kind: str, payload: dict) -> None:
		if ctx.lease_lost:
			return
		try:
			if not _resolve_ack_first(ctx, rs):
				return
			# Flush the last batched cumulative mirror before the terminal so the
			# Message row holds the full streamed text if settlement carries no final.
			_flush_deltas(ctx, rs)
			if _redispatch_refused_session(ctx, rs, kind, payload):
				return
			if _resend_empty_reply(ctx, rs, kind, payload):
				return
			if _is_unprompted_yield(rs.run_id, kind, payload):
				# the agent runtime's image/video/music tools unconditionally detach into a
				# background task and abort THIS run with an empty terminal - and
				# nobody asked to stop. Park (mux-side, session_key-keyed) instead
				# of settling: the deferred tool's follow-up run lands on the SAME
				# session_key under a fresh runId within YIELD_CONTINUATION_WAIT_S
				# (_yield_wait_sweep enforces the bound; a Stop mid-wait is caught
				# for free by the next _cancel_sweep - the Turn row is left
				# `state='streaming'`, exactly like any other in-flight cancel).
				if ctx.mux is not None and ctx.mux.await_continuation(rs.gateway_run_id or rs.key):
					rs.yield_payload = payload
					rs.yield_deadline = _monotonic() + YIELD_CONTINUATION_WAIT_S
					_mark_yield_pending(rs.run_id)  # survives a hop handoff mid-wait
					return
				# No mux / lane already gone (e.g. a takeover retired it) - fall
				# through and settle exactly as if no yield had been detected.
			_settle_terminal(ctx, rs, kind, payload)
		except ts.LeaseLostExit:
			ctx.lease_lost = rs.run_id

	def on_quarantine(reason: str) -> None:
		if ctx.identity_lost:
			return
		# The mux fenced this lane off (precious fault / overflow). Flush any batched
		# deltas (so partial content persists), then park the turn toward recovering
		# (out of band, D5 §5-c).
		try:
			_flush_deltas(ctx, rs)
			_park_recovering(ctx, rs.run_id, reason=reason)
		except ts.LeaseLostExit:
			ctx.lease_lost = rs.run_id

	def on_closing(sentinel: str) -> None:
		# Transport lost — nothing durable to write here. on_closing runs on the mux
		# READER thread (fired from _begin_closing), which has NO frappe DB
		# connection, so it must NEVER touch the DB (no _flush_deltas). Any batched
		# in-memory deltas are re-derived by the next hop, which re-attaches from the
		# durable watermark (last_event_seq) and the cumulative mirror self-heals.
		return None

	return LaneHandler(
		on_delta=on_delta,
		on_tool=on_tool,
		on_terminal=on_terminal,
		on_quarantine=on_quarantine,
		on_closing=on_closing,
		on_status=on_status,
		on_step=on_step,
	)


# --------------------------------------------------------------------------- #
# Step 6 — cancel-requested sweep (out-of-band abort -> aborted terminal)
# --------------------------------------------------------------------------- #


def _cancel_sweep(ctx: PumpContext) -> int:
	"""For in-flight turns the web sender flagged ``cancel_requested`` (D2 row 17),
	drive the out-of-band ``chat.abort`` (the bus is never the only abort route,
	Amendment D), record the aborted terminal (D2 row 18), then settle to
	``cancelled`` (D2 row 19 via the settlement seam)."""
	target = ctx.relay_target_id
	rows = frappe.db.sql(
		"""SELECT run_id, state, version, gateway_run_id, conversation, assistant_message
		FROM `tabJarvis Chat Turn`
		WHERE relay_target_id=%(t)s AND cancel_requested=1
		  AND state IN ('dispatching','streaming') AND pump_epoch=%(e)s""",
		{"t": target, "e": ctx.epoch},
		as_dict=True,
	)
	swept = 0
	for r in rows:
		from jarvis.chat.collaboration import is_collaborative

		if is_collaborative(r.get("conversation")):
			continue
		run_id = r["run_id"]
		rs = ctx.runs.get(run_id)
		awaiting_continuation = bool(rs and rs.yield_deadline is not None)
		session_key = (
			rs.session_key if rs else _load_dispatch(_read_dispatch_row(run_id) or {}).get("session_key", "")
		)
		# Out-of-band abort (best-effort). OARF-5: ISSUE the abort without blocking on
		# its ack — the abort result is never consulted (the terminal frame arrives
		# regardless and the mux cancels the future on stop), so a per-abort .result()
		# wait would only stall the reactor. We record the aborted terminal from the
		# row + settle below, independent of the abort ack. A yielded run's
		# ``gateway_run_id`` is the ORIGINAL run the agent runtime already retired (that is
		# why we are here waiting) - target the abort at the session's current run
		# instead of a dead id.
		if ctx.mux is not None and session_key and not _io_admit(ctx):
			# #773: no lease time to ask the gateway to stop. Record nothing locally:
			# cancel_requested stays set and the next slice sends the abort.
			break
		try:
			if ctx.mux is not None and session_key:
				ctx.mux.abort(
					session_key,
					None if awaiting_continuation else r.get("gateway_run_id"),
					timeout_s=ACK_TIMEOUT_S,
				)
		except AgentUnreachableError:
			# The abort was refused before any byte, or may not have arrived: the gateway
			# may still be running this reply and its tools. Record nothing; the Stop
			# stays set and a later slice, or the successor hop, asks again (aborting a
			# finished run does nothing). Anything else reaches the hop's crash path.
			ctx.io_deferred = True
			ctx.abort_retries += 1
			break
		if not ts.record_aborted_terminal(run_id, r["state"], int(r["version"]), ctx.epoch):
			if _epoch_lost(ctx, run_id):
				ts.lease_lost_exit(run_id)
			continue
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- pump owns its transaction
		if awaiting_continuation:
			# The Stop won the race against the deferred tool's continuation -
			# release the mux's parked (or already-adopted-but-not-yet-terminaled)
			# lane by session_key, never a runId (adoption may already have moved
			# it onto a fresh one) - so a LATE continuation frame is a harmless
			# stray instead of leaking the live lane or adopting into an
			# already-settled row.
			rs.yield_deadline = None
			rs.yield_payload = None
			_clear_yield_pending(run_id)
			if ctx.mux is not None:
				ctx.mux.release_continuation(session_key)
		_settle_aborted(ctx, run_id, int(r["version"]) + 1, r["conversation"], r.get("assistant_message"))
		swept += 1
	return swept


# --------------------------------------------------------------------------- #
# Step 7 — heartbeat + lease renew
# --------------------------------------------------------------------------- #


def _heartbeat_and_renew(ctx: PumpContext, progressed: bool) -> None:
	"""Renew the lease (liveness) and — ONLY when the slice made progress — advance
	the ``loop_heartbeat_ts`` PROGRESS stamp, at most once per HEARTBEAT_INTERVAL_S.
	GAP 3 A2: the progress stamp is now DECOUPLED from lease renewal, so a
	lease-alive-but-not-draining pump goes progress-stale (the watchdog then
	force-takes it over) while a healthy-but-quiet pump keeps renewing and is never
	falsely expired. A 0-rows renew/heartbeat means the epoch was lost to a takeover
	⇒ shared lease-loss exit.

	#773: a slice that deferred a write for lack of lease time (``io_deferred``) also
	renews here, inside the interval; that renew is not progress and does not move
	the heartbeat cadence."""
	now = _monotonic()
	due = now - ctx.last_heartbeat >= HEARTBEAT_INTERVAL_S
	if not due and not ctx.io_deferred:
		return
	ctx.io_deferred = False
	if due:
		ctx.last_heartbeat = now
		if progressed and not ts.lease_heartbeat(ctx.relay_target_id, ctx.epoch):
			ts.lease_lost_exit()
	_renew_lease(ctx)


def _io_deadline(ctx: PumpContext) -> float | None:
	"""The monotonic instant no gateway write of this hop may run past (#773)."""
	if ctx.lease_valid_until is None:
		return None
	return ctx.lease_valid_until - LEASE_IO_MARGIN_S - SLICE_TAIL_RESERVE_S


def _io_admit(ctx: PumpContext) -> bool:
	"""May a gateway write start now? Checked BEFORE every write site's first side
	effect (CAS, publish, key change, local record). False marks the slice
	``io_deferred`` so it renews at its end; the site leaves its rows untouched."""
	deadline = _io_deadline(ctx)
	if deadline is None:
		return True
	if _monotonic() + IO_GATE_WAIT_S + IO_WRITE_TIMEOUT_S + IO_PRESEND_SLACK_S <= deadline:
		return True
	ctx.io_deferred = True
	ctx.io_deferrals += 1
	return False


def _sync_io_deadline(ctx: PumpContext) -> None:
	"""Push the IO deadline to the mux, whose write gate refuses (zero bytes) any
	write that could not finish by then: the exact backstop to ``_io_admit``."""
	if ctx.mux is not None:
		ctx.mux.set_write_deadline(_io_deadline(ctx))


def _renew_lease(ctx: PumpContext) -> None:
	"""Renew the lease (commits first and last) and advance the local bound from a
	stamp taken BEFORE the call. Call only at a committed boundary. 0 rows means the
	epoch was lost: the shared lease-loss exit, before any further write."""
	stamp = _monotonic()
	if not ts.lease_renew(ctx.relay_target_id, ctx.epoch, holder=ctx.holder):
		ts.lease_lost_exit()
	if ctx.lease_valid_until is not None:
		ctx.lease_valid_until = stamp + ts.LEASE_TTL_S
		_sync_io_deadline(ctx)
	_write_lease_mirror(ctx.relay_target_id)


# --------------------------------------------------------------------------- #
# Step 8 — idle-exit conditional release (D6 §2, OAR-12)
# --------------------------------------------------------------------------- #


IDLE_LINGER_MAX_S = 60.0
# A linger that would run into the soft budget is skipped: the budget ends in a handoff,
# which would start a successor hop for a shard with nothing to do.
IDLE_LINGER_BUDGET_MARGIN_S = 2.0


def _idle_linger_s() -> float:
	"""Seconds an idle hop stays up before releasing the lease (site config
	``jarvis_pump_idle_linger_s``, default 0 = release at once).

	A hop that exits the moment the shard is idle makes the NEXT turn wait for a new job:
	worker start, lease acquire, gateway connect and the cold capacity snapshot, about 1 s
	before the turn is even promoted. Staying up a few seconds lets a follow-up turn be
	promoted by the next slice (the wake bus pokes it at once)."""
	try:
		value = float(frappe.conf.get("jarvis_pump_idle_linger_s") or 0)
	except (TypeError, ValueError):
		return 0.0
	return min(max(value, 0.0), IDLE_LINGER_MAX_S)


def _idle_exit(ctx: PumpContext) -> bool:
	"""Idle exit = ONE atomic conditional release (never check-then-release). The
	release affects 1 row ONLY if this pump still holds the epoch AND no
	nonterminal turn remains on the shard. Acting on the affected-rows count is
	NORMATIVE (OAR-12): 0 rows ⇒ work remains (a turn committed during exit) OR
	the epoch was lost ⇒ KEEP the lease and CONTINUE the drain loop. True ⇒
	released, the hop exits.

	With ``jarvis_pump_idle_linger_s`` set, the release waits until the hop has been idle
	that long (``drain_slice`` restarts the clock on any work), unless the wait would
	reach the soft budget."""
	linger = _idle_linger_s()
	if linger > 0:
		now = _monotonic()
		if ctx.idle_since is None:
			ctx.idle_since = now
		release_at = ctx.idle_since + linger
		if now < release_at and release_at < ctx.soft_deadline - IDLE_LINGER_BUDGET_MARGIN_S:
			return False
	if ts.lease_release_if_idle(ctx.relay_target_id, ctx.epoch):
		_clear_lease_mirror(ctx.relay_target_id)
		return True
	return False


# --------------------------------------------------------------------------- #
# Reconcile on start (Amendment D) + recovery parking
# --------------------------------------------------------------------------- #


def _reconcile_on_start(ctx: PumpContext) -> None:
	"""Runs on EVERY hop start/reconnect (not just crashes). ``lease_acquire``
	already re-stamped adopted in-flight turns (dispatching/streaming/
	terminal_observed) to the new epoch and bumped their version (D4-c). Here we:
	  * pull the snapshot (foreign gateway active count for admission);
	  * SETTLE settlement-owed turns from the row (R-12 — zero gateway round-trips);
	  * RE-ATTACH in-flight lanes so the future-only broadcast resumes;
	  * recover parked (`recovering`) turns per origin (OAR-4)."""
	target = ctx.relay_target_id
	try:
		snap = ctx.deps.snapshot(ctx)
	except Exception:
		snap = {"snapshot_ok": False, "gateway_active": None, "active_session_keys": None}
	# CDX-11: fold the snapshot into capacity WITHOUT failing open — a failed snapshot
	# keeps the last-known foreign count (TTL) or goes conservative, never zero.
	_reconcile_gateway_active(ctx, snap)
	active_keys = snap.get("active_session_keys")
	if ctx.lease_valid_until is not None:
		# R1 (#773): the cold snapshot may have waited up to ACK_TIMEOUT_S; renew before
		# the row loop's writes. Since the last commit only Redis and ctx changed.
		_renew_lease(ctx)

	rows = frappe.db.sql(
		"""SELECT run_id, state, version, conversation, assistant_message,
		       last_event_seq, gateway_run_id, dispatching_at, recovery_started_at
		FROM `tabJarvis Chat Turn`
		WHERE relay_target_id=%(t)s
		  AND state IN ('dispatching','streaming','terminal_observed','recovering')""",
		{"t": target},
		as_dict=True,
	)
	for r in rows:
		try:
			_reconcile_one(ctx, r, active_keys)
		except ts.LeaseLostExit:
			raise
		except Exception:
			frappe.log_error(title="pump.reconcile", message=frappe.get_traceback())


def _reconcile_one(ctx: PumpContext, r: dict, active_keys) -> None:
	from jarvis.chat.collaboration import is_collaborative

	if is_collaborative(r.get("conversation")):
		return

	run_id = r["run_id"]
	state = r["state"]

	if state == "terminal_observed":
		# Settlement owed (R-12). Settle from the row.
		owner = frappe.db.get_value(CONV, r["conversation"], "owner")
		ctx.deps.invoke_settlement(
			run_id,
			relay_target_id=ctx.relay_target_id,
			epoch=ctx.epoch,
			version=int(r["version"]),
			terminal_kind=frappe.db.get_value(TURN, run_id, "terminal_kind"),
			terminal_payload=_json_or_none(frappe.db.get_value(TURN, run_id, "terminal_payload")),
			assistant_message=r.get("assistant_message"),
			owner=owner,
			conversation=r["conversation"],
			deps=ctx.deps,
		)
		return

	if state == "recovering":
		if r.get("dispatching_at") is None:
			# Parked PRE-dispatch (OAR-4): back to queued for a FRESH prepare.
			ts.recover_to_queued(run_id, int(r["version"]))
			frappe.db.commit()  # nosemgrep: frappe-manual-commit -- pump owns its transaction
			return
		# Parked IN-flight: adopt (re-stamp epoch), then re-attach or snapshot-recover.
		if ts.recover_adopt(run_id, int(r["version"]), ctx.epoch, target_state="streaming"):
			frappe.db.commit()  # nosemgrep: frappe-manual-commit -- pump owns its transaction
			r = {**r, "version": int(r["version"]) + 1, "state": "streaming"}
			_reattach_or_recover(ctx, r, active_keys)
		return

	# dispatching / streaming — already re-stamped in place by lease_acquire.
	if state == "dispatching" and not r.get("gateway_run_id"):
		# R2: claimed, never acked. Its ack died with the previous hop's connection, and
		# a re-attached ``dispatching`` lane drops every frame (each CAS needs
		# ``streaming``). Ask the runtime again under the same key.
		_adopt_unacked(ctx, r)
		return
	_reattach_or_recover(ctx, r, active_keys)


def _adopt_unacked(ctx: PumpContext, r: dict) -> None:
	"""R2: queue a same-key re-send of a claimed turn whose ack was lost in a hop
	handoff (``_flush_adoptions`` sends it). A claim older than ``ADOPT_MAX_AGE_S`` is
	parked ``recovering`` instead: the pump was gone for minutes and that route, not a
	late repeat of the request, decides what happened to it."""
	started = r.get("dispatching_at")
	age = frappe.utils.time_diff_in_seconds(frappe.utils.now_datetime(), started) if started else None
	if age is None or age > ADOPT_MAX_AGE_S:
		_park_recovering(ctx, r["run_id"], reason="ack-timeout")
		return
	ctx.pending_adoptions[r["run_id"]] = _Adoption(r=r)


def _flush_adoptions(ctx: PumpContext) -> None:
	"""Send the due same-key re-sends (R2). Like every gateway write they wait for a
	live transport and lease time (#773); a turn that cannot go now stays queued."""
	if not ctx.pending_adoptions:
		return
	now = _monotonic()
	for run_id, ad in list(ctx.pending_adoptions.items()):
		if now < ad.due:
			continue
		if ctx.io_deferred or ctx.mux is None or ctx.mux.is_closed() or not _io_admit(ctx):
			return
		ctx.pending_adoptions.pop(run_id, None)
		_resend_unacked(ctx, ad)


def _resend_unacked(ctx: PumpContext, ad: _Adoption) -> None:
	"""Send the claimed turn's request again, byte for byte (same key, message,
	thinking, attachments), and park its ack like a fresh dispatch. The runtime keeps
	one run per key: a repeat is answered from its record of the first request
	(``in_flight``, the cached ack, or "being admitted, retry"), never run twice. The
	ack then takes the usual ``dispatching -> streaming`` path."""
	run_id = ad.r["run_id"]
	turn = _read_dispatch_row(run_id)
	if turn is None or turn["state"] != "dispatching" or turn.get("gateway_run_id"):
		return  # settled, parked, stopped or acked meanwhile: nothing to adopt
	if int(turn.get("pump_epoch") or 0) != ctx.epoch:
		ts.lease_lost_exit(run_id)
	dispatch = _load_dispatch(turn)
	if turn.get("cancel_requested") or not dispatch["message"] or not dispatch["session_key"]:
		# A Stop belongs to the cancel sweep (it aborts by session); a payload with no
		# request is not repeated. Both keep the plain re-attach.
		_reattach_lane(ctx, {**ad.r, "version": int(turn["version"])})
		return
	now = _monotonic()
	if ad.until is None:
		ad.until = now + _ack_window_s(dispatch)
	rs = _RunState(
		run_id=run_id,
		conversation=turn["conversation"],
		owner=frappe.db.get_value(CONV, turn["conversation"], "owner"),
		assistant_message=turn.get("assistant_message"),
		session_key=dispatch["session_key"],
		version=int(turn["version"]),
		send_key=_gateway_key(run_id, dispatch),
		accept_ms=_dt_to_ms(turn.get("enqueued_at")),
		stepped=True,  # steps from before the hop are unknown; never re-sent as empty
	)
	ctx.runs[run_id] = rs
	ctx.peak_occupancy = max(ctx.peak_occupancy, len(ctx.runs))
	try:
		fut = ctx.mux.send_chat(
			rs.session_key,
			dispatch["message"],
			rs.key,
			_make_handler(ctx, rs),
			timeout_s=ACK_TIMEOUT_S,
			start_seq=int(turn.get("last_event_seq") or 0),
			thinking=dispatch.get("thinking"),
			attachments=dispatch.get("attachments"),
		)
	except SendNotStarted:
		# No byte left: try again on a later slice, inside the same window.
		ctx.runs.pop(run_id, None)
		ctx.io_deferred = True
		ctx.pending_adoptions[run_id] = ad
		return
	except AgentUnreachableError as exc:
		ctx.runs.pop(run_id, None)
		_adopted_send_failed(ctx, None, exc, ad=ad)
		return
	ctx.pending_acks[run_id] = _PendingAck(
		fut=fut,
		deadline=ad.until,
		rs=rs,
		drained_note_ids=dispatch.get("drained_note_ids"),
		adopted=ad,
	)
	_telemetry("adopt_resend", target=ctx.relay_target_id, run_id=run_id)


def _adopted_send_failed(
	ctx: PumpContext, pa: _PendingAck | None, exc: AgentUnreachableError, *, ad: _Adoption | None = None
) -> None:
	"""A re-send failed or got no answer. A refusal of the SECOND copy proves nothing
	about the first (it may be running), so this is never the definite-rejection error.
	The runtime's "being admitted, retry the same request" (``UNAVAILABLE``) is retried
	inside the ack window; anything else, or the window running out, parks
	``recovering`` like an ack-timeout."""
	ad = ad or pa.adopted
	run_id = ad.r["run_id"]
	if pa is not None:
		ctx.runs.pop(run_id, None)
	_telemetry(
		"adopt_resend_failed", target=ctx.relay_target_id, run_id=run_id, code=getattr(exc, "code", None)
	)
	now = _monotonic()
	retryable = getattr(exc, "code", None) == "UNAVAILABLE"
	if retryable and ad.until is not None and now + ADOPT_RETRY_S < ad.until:
		ad.due = now + ADOPT_RETRY_S
		ctx.pending_adoptions[run_id] = ad
		return
	_park_recovering(ctx, run_id, reason="ack-timeout")


def _schedule_adopted_check(ctx: PumpContext, run_id: str) -> None:
	"""The duplicate ack proves the run, not that its frames reach this hop: a run that
	ended in the handoff gap sent its final to the closed connection. Queue the quiet
	turn transcript check (``_recheck_quiet``) after the next capacity snapshot; it
	drops itself once the run streams, and settles only on proof the run ended."""
	ctx.quiet_waits.setdefault(run_id, (_monotonic() + SNAPSHOT_REFRESH_S, 0))


def _reattach_or_recover(ctx: PumpContext, r: dict, active_keys) -> None:
	"""For an adopted in-flight turn: if the gateway snapshot shows its session no
	longer has an active run, the terminal was MISSED during the disconnect — settle
	from the durable tail (D2 row 23, snapshot recovery, Amendment D). Otherwise
	re-attach the lane so the future-only broadcast resumes.

	OARF-2: a `streaming` turn that ACTUALLY streamed frames (``last_event_seq > 0``)
	is missed-terminal eligible. A QUIET turn (acked, no frame seen) is eligible only
	once dispatched ``QUIET_RECOVERY_MIN_AGE_S`` ago (#2583), and it keeps its lane
	attached while the tail is read. It is settled only on positive proof in the tail
	that the run ended (``tail_proves_run_ended``); otherwise it keeps waiting and is
	re-checked (``_recheck_quiet``). It is never settled from a session-wide tail that
	could hold a PRIOR turn's answer or mid-run narration. OARF-5: the
	recovery tail RPC is ISSUED non-blocking and resolved by ``_poll_recoveries``,
	so a crash-reconcile of N gone turns does not serialize N×15s of blocking waits
	off the delta-draining critical path.

	A turn a prior hop parked mid agent-yield-wait (``_YIELD_PENDING_PREFIX``
	marker, since ``rs.yield_deadline`` is hop-local and does not survive a
	takeover) is handed to the SAME durable ``recovering`` route the kill-switch
	halt uses INSTEAD of the checks below: the gateway routinely shows the
	session with no active run right after the yield (the foreground run was
	already aborted) even though the deferred tool is still generating, so the
	missed-terminal snapshot recovery below would find an empty transcript
	window and error the turn out immediately, discarding the reply. Parking
	lets ``turn_recovery`` poll the transcript for the reply and gateway media blocks."""
	if _yield_pending(r["run_id"]):
		_park_recovering(ctx, r["run_id"], reason="agent-yield")
		return
	if r.get("state") == "streaming" and active_keys is not None and _missed_terminal_eligible(r):
		session_key = _load_dispatch(_read_dispatch_row(r["run_id"]) or {}).get("session_key")
		if session_key and session_key not in active_keys:
			_issue_recovery_tail(ctx, r, session_key)
			return
	_reattach_lane(ctx, r)


# A turn the gateway acked that showed no frame to any hop is "quiet". It is only missed-
# terminal eligible once it is older than this, so a run the snapshot has not listed yet
# (just acked) is never mistaken for a finished one.
QUIET_RECOVERY_MIN_AGE_S = 30


def _missed_terminal_eligible(r: dict) -> bool:
	"""May this adopted ``streaming`` turn be settled from the durable tail when the
	snapshot shows its session idle? Yes when it streamed frames (OARF-2). Also yes when
	it is quiet: acked (``gateway_run_id``) but no frame seen, and dispatched at least
	``QUIET_RECOVERY_MIN_AGE_S`` ago. That is the turn dispatched in the last seconds of a
	hop whose terminal landed in the gap before the successor connected (#2583): without
	this it was re-attached to a run that had already finished and waited for the
	watchdog (about 30 min). The OARF-2 window still bounds the tail and a quiet turn
	needs positive proof of run end (``_resolve_recovery_tail``)."""
	if int(r.get("last_event_seq") or 0) > 0:
		return True
	started = r.get("dispatching_at")
	if not (r.get("gateway_run_id") and started):
		return False
	age = frappe.utils.time_diff_in_seconds(frappe.utils.now_datetime(), started)
	return age >= QUIET_RECOVERY_MIN_AGE_S


def _issue_recovery_tail(ctx: PumpContext, r: dict, session_key: str, *, rechecks: int = 0) -> None:
	"""OARF-5: issue the missed-terminal ``sessions.get`` recovery-tail RPC WITHOUT
	blocking and park it (with the OARF-2 watermark window) for ``_poll_recoveries``.
	Falls back to re-attach when the mux is unavailable."""
	from jarvis.chat.collaboration import is_collaborative, is_collaborative_session

	if is_collaborative(r.get("conversation")) or is_collaborative_session(session_key):
		return

	if ctx.mux is None or not _io_admit(ctx):
		# No transport, or (#773) no lease time for the write: re-attach; the next hop's
		# reconcile issues the tail.
		_resume_after_recovery(ctx, r)
		return
	min_seq, max_seq = _recovery_window(r)
	quiet = int(r.get("last_event_seq") or 0) == 0
	if quiet and r["run_id"] not in ctx.runs:
		# Attach BEFORE the RPC: a run that is just starting must not lose its frames
		# while the tail is in flight (#2583). Settling later detaches it.
		_reattach_lane(ctx, r)
	try:
		fut = ctx.mux.issue_rpc("sessions.get", {"key": session_key}, timeout_s=ACK_TIMEOUT_S)
	except Exception:
		_resume_after_recovery(ctx, r)
		return
	ctx.pending_recoveries[r["run_id"]] = _PendingRecovery(
		fut=fut,
		deadline=_monotonic() + ACK_TIMEOUT_S,
		r=r,
		session_key=session_key,
		min_seq=min_seq,
		max_seq=max_seq,
		quiet=quiet,
		rechecks=rechecks,
	)


def _resume_after_recovery(ctx: PumpContext, r: dict) -> None:
	"""Back to waiting on the lane. A quiet turn's lane was attached before the RPC and
	still is; re-attaching it would replace the lane and its handler state."""
	if r["run_id"] in ctx.runs:
		return
	_reattach_lane(ctx, r)


# A quiet turn with no proof of run end is re-checked this often, while the snapshot shows
# its session idle. After QUIET_EMPTY_ERROR_RECHECKS idle checks with nothing in its window
# the run is proven to have ended with no output and it errors honestly.
QUIET_RECHECK_S = 60
QUIET_EMPTY_ERROR_RECHECKS = 2


def _recheck_quiet(ctx: PumpContext) -> None:
	"""Re-issue the tail for quiet turns that had no proof of run end, once due and only
	while the newest snapshot shows the session idle. A turn that streamed, moved on or
	whose lane is gone is dropped from the wait list."""
	if not ctx.quiet_waits:
		return
	now = _monotonic()
	for run_id, (due, rechecks) in list(ctx.quiet_waits.items()):
		if now < due or run_id in ctx.pending_recoveries:
			continue
		row = frappe.db.get_value(
			TURN,
			run_id,
			[
				"run_id",
				"state",
				"version",
				"conversation",
				"assistant_message",
				"last_event_seq",
				"gateway_run_id",
				"dispatching_at",
				"recovery_started_at",
			],
			as_dict=True,
		)
		if not row or row.state != "streaming" or int(row.last_event_seq or 0) > 0:
			ctx.quiet_waits.pop(run_id, None)
			continue
		session_key = _load_dispatch(_read_dispatch_row(run_id) or {}).get("session_key")
		keys = ctx.active_session_keys
		if not session_key or keys is None or session_key in keys:
			ctx.quiet_waits[run_id] = (now + QUIET_RECHECK_S, rechecks)
			continue
		ctx.quiet_waits.pop(run_id, None)
		_issue_recovery_tail(ctx, row, session_key, rechecks=rechecks)


def _poll_recoveries(ctx: PumpContext) -> None:
	"""OARF-5: resolve parked recovery-tail RPCs WITHOUT blocking. On resolve the
	tail is windowed by the turn's watermark and the turn is settled (OARF-2); on
	the deadline / an unavailable RPC the lane re-attaches and waits (never
	fabricates a settlement)."""
	for run_id in list(ctx.pending_recoveries):
		pr = ctx.pending_recoveries[run_id]
		if not pr.fut.done and _monotonic() <= pr.deadline:
			continue
		ctx.pending_recoveries.pop(run_id, None)
		try:
			frame = pr.fut.result(0)
		except Exception:
			# tail RPC timed out / unavailable — re-attach and keep waiting.
			_resume_after_recovery(ctx, pr.r)
			_schedule_quiet_recheck(ctx, pr, pr.rechecks)
			continue
		try:
			_resolve_recovery_tail(ctx, pr, frame)
		except ts.LeaseLostExit:
			raise
		except Exception:
			# M-01: one turn's recovery must not end the hop for every other live reply on
			# the shard (e.g. RuntimeProfileError while the profile resyncs). Roll back its
			# half-done txn, record it, and re-attach, the same path as a timed-out tail:
			# the turn keeps waiting, and the next hop's reconcile (or the watchdog)
			# re-drives it from its durable state.
			frappe.db.rollback()
			frappe.log_error(title="pump.recovery_tail", message=frappe.get_traceback())
			_resume_after_recovery(ctx, pr.r)
			_schedule_quiet_recheck(ctx, pr, pr.rechecks)


def _recovery_window(r: dict) -> tuple[int, int | None]:
	"""OARF-2 recovery window for a turn: ``min_seq`` = the turn's
	``agent_seq_watermark`` (captured by prepare BEFORE this turn's chat.send —
	a transcript message at/below it predates this turn), ``max_seq`` = the next
	turn's watermark (a message above it belongs to a later turn). Identical bound
	to the legacy ``turn_recovery`` fix for the same 'recovered with the next
	question's reply' incident."""
	am = r.get("assistant_message")
	if not am:
		return 0, None
	from jarvis.chat.seq_watermark import wm_term

	msg = frappe.qb.DocType(MSG)
	rows = (
		frappe.qb.from_(msg)
		.select(wm_term(msg).as_("agent_seq_watermark"), msg.seq)
		.where(msg.name == am)
		.run(as_dict=True)
	)
	row = rows[0] if rows else {}
	min_seq = int(row.get("agent_seq_watermark") or 0)
	max_seq = None
	if row.get("seq"):
		from jarvis.chat.turn_recovery import _next_turn_watermark

		max_seq = _next_turn_watermark(r["conversation"], int(row["seq"]))
	return min_seq, max_seq


def _resolve_recovery_tail(ctx: PumpContext, pr: _PendingRecovery, frame: dict) -> None:
	"""OARF-2: settle a missed-terminal turn from the WINDOWED durable tail. The
	newest assistant text WITHIN [min_seq, max_seq] wins; if the window is empty
	the run genuinely ended with NO output beyond the watermark, so settle
	``errored`` honestly — NEVER adopt content from before the watermark (a prior
	turn's answer), Amendment D 'never fabricate'.

	A QUIET turn (never showed a frame, #2583) is stricter: its lane is attached while
	the tail is read, and it settles only on positive proof the run ENDED
	(``tail_proves_run_ended``: newest windowed message is an assistant message with a
	non-tool ``stopReason``). Narration before a tool call, or any unproven tail, keeps
	it waiting and schedules a bounded re-check (``_recheck_quiet``). An empty window
	errors honestly only after ``QUIET_EMPTY_ERROR_RECHECKS`` idle-session checks."""
	payload = frame.get("payload") or frame.get("result") or {}
	messages = payload.get("messages") or []
	from jarvis.chat import egress_rules
	from jarvis.chat.generated_media import limit_terminal_media_urls
	from jarvis.chat.turn_recovery import _latest_assistant_raw, _window_media_urls, tail_verdict

	raw = _latest_assistant_raw(messages, min_seq=pr.min_seq, max_seq=pr.max_seq)
	# Give this session's blocks priority in the payload. The seeder checks
	# each candidate against the conversation's current key before fetching.
	urls = limit_terminal_media_urls(
		_window_media_urls(messages, min_seq=pr.min_seq, max_seq=pr.max_seq), pr.session_key
	)
	# The relay never saw this turn's terminal, so its step strip never ran, and the
	# runtime's stored final carries the narration the user saw as steps (#2367: 5 of 6
	# leaked replies in the 2026-10-29 bake-off were recovered turns). Strip what the
	# pump cached for this run, the same rules the relay's terminal applies, BEFORE
	# redaction so both sides of the match are the same raw text.
	raw = _strip_cached_steps(pr.r["run_id"], raw)
	text, rels, marker_count = egress_rules.redact_final_with_media(raw)
	if pr.quiet and not _quiet_still_unsettled(pr):
		return  # frames arrived or the row moved while the tail was in flight: the lane owns it
	if pr.quiet:
		ended = tail_verdict(messages, min_seq=pr.min_seq, max_seq=pr.max_seq) == "ended"
		has_output = bool(text or marker_count)
		empty_proven = not raw and pr.rechecks + 1 >= QUIET_EMPTY_ERROR_RECHECKS
		if not ended and not empty_proven:
			if _cut_quick_fail_due(ctx, pr, messages):
				_settle_cut(ctx, pr, messages)
				return
			_schedule_quiet_recheck(ctx, pr, pr.rechecks + 1)
			return
		_detach_lane(ctx, pr.r)
		if has_output:
			_settle_recovered_final(
				ctx, pr.r, text, media_rels=rels, marker_count=marker_count, media_urls=urls
			)
		else:
			_settle_recovered_errored(ctx, pr.r)
		return
	# A streamed turn is settled final only when its tail shows a complete answer: a fragment
	# the gateway cut (a restart, a crash, a roll) or narration before a tool call is not one.
	# the gateway resumes a cut run under a new run id, so a cut tail waits and is read again
	# (``_recheck_cut``) until the resume's answer lands or the quick-fail holds.
	verdict = tail_verdict(messages, min_seq=pr.min_seq, max_seq=pr.max_seq)
	if verdict != "ended":
		if _cut_quick_fail_due(ctx, pr, messages):
			_settle_cut(ctx, pr, messages)
			return
		_resume_after_recovery(ctx, pr.r)
		ctx.cut_waits[pr.r["run_id"]] = _monotonic() + CUT_RECHECK_S
		return
	# A media/marker-only reply strips to "" but IS real in-window output — settle
	# final with the clean (empty) text so the raw marker never lingers in stored
	# content, rather than erroring and leaving the streamed tail. Parity with cron
	# _recover_one. An empty window with no marker still errors honestly (Amendment D).
	# Carry gateway blocks through to finalize for the session check and delivery.
	_detach_lane(ctx, pr.r)
	_forget_cut_looks(pr.r["run_id"])
	if text or marker_count:
		_settle_recovered_final(ctx, pr.r, text, media_rels=rels, marker_count=marker_count, media_urls=urls)
	else:
		_settle_recovered_errored(ctx, pr.r)


# A streamed turn whose tail did not end is read again this often while its session is idle.
CUT_RECHECK_S = 60


def _settle_cut(ctx: PumpContext, pr: _PendingRecovery, messages: list) -> None:
	"""Error a turn whose run was cut with ``RESTART_ERROR_MESSAGE``, keeping its partial text
	(steps stripped and redacted, like a recovered final)."""
	from jarvis.chat import egress_rules
	from jarvis.chat.turn_recovery import RESTART_ERROR_MESSAGE, partial_raw

	raw = partial_raw(messages, min_seq=pr.min_seq, max_seq=pr.max_seq)
	partial = egress_rules.redact_final_with_media(_strip_cached_steps(pr.r["run_id"], raw))[0]
	_detach_lane(ctx, pr.r)
	_forget_cut_looks(pr.r["run_id"])
	_settle_recovered_errored(ctx, pr.r, error=RESTART_ERROR_MESSAGE, partial=partial)


def _cut_quick_fail_due(ctx: PumpContext, pr: _PendingRecovery, messages: list) -> bool:
	"""May a streamed turn whose tail did not end be errored now? Its session is LISTED and
	idle in the newest snapshot; the turn was parked (or dispatched, when never parked)
	``_QUICK_FAIL_MIN_AGE_S`` ago; and two looks ``_QUICK_FAIL_LOOK_GAP_S`` apart saw the same
	transcript (both clocks are durable across hops). The 600 s budget stays the ceiling."""
	from jarvis.chat import turn_recovery

	listed, active = ctx.listed_session_keys, ctx.active_session_keys
	if listed is None or active is None or pr.session_key not in listed or pr.session_key in active:
		return False
	started = frappe.db.get_value(
		TURN, pr.r["run_id"], ["recovery_started_at", "dispatching_at"], as_dict=True
	)
	since = started and (started.recovery_started_at or started.dispatching_at)
	if not since:
		return False
	age = frappe.utils.time_diff_in_seconds(frappe.utils.now_datetime(), since)
	if age < turn_recovery._QUICK_FAIL_MIN_AGE_S:
		return False
	# The first idle look after the restart starts the clock: a turn dispatched long before
	# the restart is past its own age at once, and the gateway's resume may start a little late.
	gap = max(turn_recovery._QUICK_FAIL_LOOK_GAP_S, turn_recovery._QUICK_FAIL_MIN_AGE_S)
	return turn_recovery.note_idle_look(
		f"run:{pr.r['run_id']}", turn_recovery.transcript_max_seq(messages), gap_s=gap
	)


def _forget_cut_looks(run_id: str) -> None:
	from jarvis.chat import turn_recovery

	try:
		turn_recovery.forget_idle_looks(f"run:{run_id}")
	except Exception:
		pass


def _recheck_cut(ctx: PumpContext) -> None:
	"""Read the tail again for streamed turns whose tail did not end, once due and only while
	the newest snapshot shows the session idle. A turn that settled or moved on is dropped."""
	if not ctx.cut_waits:
		return
	now = _monotonic()
	for run_id, due in list(ctx.cut_waits.items()):
		if now < due or run_id in ctx.pending_recoveries:
			continue
		row = frappe.db.get_value(
			TURN,
			run_id,
			[
				"run_id",
				"state",
				"version",
				"conversation",
				"assistant_message",
				"last_event_seq",
				"gateway_run_id",
				"dispatching_at",
				"recovery_started_at",
			],
			as_dict=True,
		)
		if not row or row.state != "streaming":
			ctx.cut_waits.pop(run_id, None)
			continue
		session_key = _load_dispatch(_read_dispatch_row(run_id) or {}).get("session_key")
		keys = ctx.active_session_keys
		if not session_key or keys is None or session_key in keys:
			ctx.cut_waits[run_id] = now + CUT_RECHECK_S
			continue
		ctx.cut_waits.pop(run_id, None)
		_issue_recovery_tail(ctx, row, session_key)


def _quiet_still_unsettled(pr: _PendingRecovery) -> bool:
	"""Still the same quiet streaming row the tail was issued for?"""
	row = frappe.db.get_value(TURN, pr.r["run_id"], ["state", "version", "last_event_seq"], as_dict=True)
	return bool(
		row
		and row.state == "streaming"
		and int(row.version) == int(pr.r["version"])
		and int(row.last_event_seq or 0) == 0
	)


def _schedule_quiet_recheck(ctx: PumpContext, pr: _PendingRecovery, rechecks: int) -> None:
	if pr.quiet:
		ctx.quiet_waits[pr.r["run_id"]] = (_monotonic() + QUIET_RECHECK_S, rechecks)


def _detach_lane(ctx: PumpContext, r: dict) -> None:
	"""Drop the lane ``_reattach_lane`` registered, before settling the turn from the tail,
	so a late frame cannot reach a handler of a settled turn."""
	rs = ctx.runs.pop(r["run_id"], None)
	if ctx.mux is not None and rs is not None:
		ctx.mux.unregister_run(r.get("gateway_run_id") or rs.key)


def _strip_cached_steps(run_id: str, raw: str) -> str:
	"""``raw`` minus the step text this run cached (relay terminal rules, #2367).
	Best-effort: a cache miss (TTL, a lane that never offered a step) returns ``raw``."""
	from jarvis.chat.steps import is_step, strip_loose_preambles, strip_preambles, strip_steps

	if not raw:
		return raw
	try:
		steps = _read_run_steps(run_id)
		flagged = set(_read_run_preambles(run_id))
	except Exception:
		return raw
	if not steps:
		return raw
	preambles = [step for step in steps if step in flagged]
	sentences = [step for step in steps if step not in flagged and is_step(step)]
	out = strip_steps(strip_preambles(raw, preambles), sentences)
	# Steps the relay offered but could not anchor (never-streamed preambles) are
	# cached too; cut them only where they lead the text.
	return strip_loose_preambles(out, steps)


def _settle_recovered_final(
	ctx: PumpContext,
	r: dict,
	text: str,
	*,
	media_rels: list[str] | None = None,
	marker_count: int = 0,
	media_urls: list[dict] | None = None,
) -> None:
	"""Genuine missed-terminal recovery: advance streaming->terminal_observed under
	this epoch with the in-window durable text, mark ``was_recovered`` (SUX-6 — the
	client may do a visible replacement), and settle to final. ``marker_stripped``
	forces settlement to clear the streamed text on a marker-only reply.
	``marker_count`` supports the delivery log. Finalize verifies the session for
	each gateway media block in ``media_urls`` before it fetches it."""
	run_id = r["run_id"]
	v = int(r["version"])
	payload = {"text": text}
	if media_rels:
		payload["media_rels"] = media_rels
	if media_urls:
		payload["media_urls"] = media_urls
	if marker_count:
		payload["marker_stripped"] = True
		payload["marker_count"] = marker_count

	def observe() -> bool:
		"""streaming->terminal_observed plus the recovery stamps, committed together.
		Replayed whole on a snapshot race: that race aborts the CAS too, and settling on
		a swallowed failure would find the turn still streaming and quietly do nothing."""
		if not ts.mark_terminal_observed(run_id, v, ctx.epoch, "relay:final", payload):
			if _epoch_lost(ctx, run_id):
				ts.lease_lost_exit(run_id)
			return False
		try:
			frappe.db.set_value(TURN, run_id, "was_recovered", 1, update_modified=False)
			if r.get("assistant_message"):
				frappe.db.set_value(MSG, r["assistant_message"], "recovering", 0, update_modified=False)
		except Exception as e:
			if txn.is_write_conflict(e):
				raise
			# Any other failure costs only the stamps, as before; say so.
			frappe.log_error(title="pump: recovered-final stamps failed", message=frappe.get_traceback())
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- pump owns its transaction
		return True

	txn.fresh_snapshot()
	if not txn.replay_on_conflict(observe, label=f"pump recovered final {run_id}"):
		return
	owner = frappe.db.get_value(CONV, r["conversation"], "owner")
	ctx.deps.invoke_settlement(
		run_id,
		relay_target_id=ctx.relay_target_id,
		epoch=ctx.epoch,
		version=v + 1,
		terminal_kind="relay:final",
		terminal_payload=payload,
		assistant_message=r.get("assistant_message"),
		owner=owner,
		conversation=r["conversation"],
		deps=ctx.deps,
	)
	_telemetry("snapshot_recover", run_id=run_id)


def _settle_recovered_errored(
	ctx: PumpContext, r: dict, *, error: str | None = None, partial: str = ""
) -> None:
	"""OARF-2: the run ended (session gone) with NO durable output in this turn's
	watermark window. Settle ``errored`` with an honest user-visible reason +
	credit release — NEVER surface a prior turn's leftover answer. Routes through
	settlement's ``relay:error`` path (Message ``streaming=0`` + error + fenced
	``run:error``). A cut answer passes ``error`` and its ``partial`` text: the
	partial fills the row only when nothing streamed into it, so it stays visible
	above the error."""
	run_id = r["run_id"]
	v = int(r["version"])
	payload = {"state": "error", "error": error or _STALLED_ERROR}
	if not ts.mark_terminal_observed(run_id, v, ctx.epoch, "relay:error", payload):
		if _epoch_lost(ctx, run_id):
			ts.lease_lost_exit(run_id)
		return
	am = r.get("assistant_message")
	if partial and am:
		# Only once this hop won the terminal, and only into an empty row.
		ts._run_cas(
			f"UPDATE `tab{MSG}` SET content=%(c)s WHERE name=%(m)s AND IFNULL(content, '')=''",
			{"c": partial, "m": am},
		)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- pump owns its transaction
	owner = frappe.db.get_value(CONV, r["conversation"], "owner")
	ctx.deps.invoke_settlement(
		run_id,
		relay_target_id=ctx.relay_target_id,
		epoch=ctx.epoch,
		version=v + 1,
		terminal_kind="relay:error",
		terminal_payload=payload,
		assistant_message=r.get("assistant_message"),
		owner=owner,
		conversation=r["conversation"],
		deps=ctx.deps,
	)
	_telemetry("snapshot_recover_empty", run_id=run_id)


def _reattach_lane(ctx: PumpContext, r: dict) -> None:
	"""Re-register a lane so the future-only broadcast resumes for an adopted
	in-flight turn (start_seq seeded from the durable ``last_event_seq`` so the
	watermark stays monotonic across the hop, WP-1B deviation 2). A breaker-open
	re-adopt is refused (register_run returns None) — stop-readopting (OAR-7)."""
	from jarvis.chat.collaboration import is_collaborative

	if is_collaborative(r.get("conversation")):
		return

	run_id = r["run_id"]
	owner = frappe.db.get_value(CONV, r["conversation"], "owner")
	dispatch = _load_dispatch(_read_dispatch_row(run_id) or {})
	rs = _RunState(
		run_id=run_id,
		conversation=r["conversation"],
		owner=owner,
		assistant_message=r.get("assistant_message"),
		session_key=dispatch.get("session_key", ""),
		version=int(r["version"]),
		gateway_run_id=r.get("gateway_run_id"),
		send_key=_gateway_key(run_id, dispatch),
		accept_ms=_dt_to_ms(frappe.db.get_value(TURN, run_id, "enqueued_at")),
		first_delta_done=True,  # a re-attach resumes mid-stream; first token already sent
		stepped=True,  # its earlier steps are unknown here
	)
	ctx.runs[run_id] = rs
	ctx.peak_occupancy = max(ctx.peak_occupancy, len(ctx.runs))
	lane_key = r.get("gateway_run_id") or rs.key
	if ctx.mux is not None:
		ctx.mux.register_run(
			lane_key,
			_make_handler(ctx, rs),
			session_key=rs.session_key,
			start_seq=int(r.get("last_event_seq") or 0),
			is_readopt=True,
			steps=_read_run_steps(run_id),
			preamble_steps=_read_run_preambles(run_id),
		)
		_observe_tool_events(ctx, lane_key)


# The agent plugin's method that adds this connection as a tool-event recipient of a
# run (the plugin's src/run-observer.ts). The gateway sends a run's tool starts only to
# the connection that sent it, so without this a re-attached lane never sees one and
# records no step after the hop (#2367).
OBSERVE_RUN_METHOD = "jarvis.observe_run"


def _observe_tool_events(ctx: PumpContext, lane_key: str) -> None:
	"""Ask the gateway for this run's tool events on the hop's own connection. Not
	awaited: the answer only matters to the gateway, and an older plugin without the
	method answers with an error the lane can ignore (it then behaves as before)."""
	if ctx.mux is None:
		return
	if not _io_admit(ctx):
		# Like every gateway write: no time left in this lease window. The next slice
		# asks again (_flush_pending_observes).
		ctx.pending_observes.add(lane_key)
		return
	ctx.pending_observes.discard(lane_key)
	try:
		ctx.mux.issue_rpc(OBSERVE_RUN_METHOD, {"runId": lane_key}, timeout_s=ACK_TIMEOUT_S)
	except Exception as e:
		# A refused or failed write: the transport handles its own poisoning, and the
		# lane still streams without tool events.
		_telemetry("observe_run_failed", run_id=lane_key, error=type(e).__name__)


def _flush_pending_observes(ctx: PumpContext) -> None:
	for lane_key in list(ctx.pending_observes):
		_observe_tool_events(ctx, lane_key)
		if lane_key in ctx.pending_observes:
			return  # still no IO time; the rest wait too


def _write_message_recovering(assistant_message: str | None) -> None:
	"""SUXF-1: mirror ``mark_recovering`` onto the assistant Message row
	(``recovering=1`` + ``recovery_started_at``, verbatim legacy
	``turn_handler._mark_recovering``) so a reload / second tab / focus resync can
	RECONSTRUCT the 'Reconnecting' banner + unlocked composer (ChatView keys its
	reload reconciliation on ``Message.recovering``), AND the legacy
	``turn_recovery`` cron backstop (``WHERE streaming=1 AND recovering=1``) can
	sweep the row. Best-effort; a mirror failure never breaks the committed CAS."""
	if not assistant_message:
		return
	try:
		frappe.db.set_value(
			MSG,
			assistant_message,
			{"recovering": 1, "recovery_started_at": frappe.utils.now_datetime()},
			update_modified=False,
		)
		frappe.db.commit()
	except Exception:
		frappe.log_error(title="pump.message_recovering", message=frappe.get_traceback())


def _mark_recovering_mirror(
	run_id: str,
	version: int,
	conversation: str,
	assistant_message: str | None,
	*,
	reason: str,
	require_deadline_passed: bool = False,
	require_prepare_deadline: bool = False,
	pump_epoch: int | None = None,
	relay_target_id: str | None = None,
) -> bool:
	"""SUXF-1: the ONE recovering-transition path every park uses. Runs
	``mark_recovering`` (Turn CAS), commits, MIRRORS the state onto the Message row
	(so reload can reconstruct the banner), then publishes the fenced
	``run:recovering`` AFTER commit (SUX-1 — the event ChatView's live banner
	consumes). Actor-fenced, so a benign 0-rows (already parked/moved) is NOT a
	lease loss. CDX-3: a pump-driven park passes ``pump_epoch``/``relay_target_id``
	so the banner event is epoch-fenced end-to-end; the watchdog (no epoch) omits
	them and the event stays legacy-compatible (the client bypasses the fence for an
	epoch-less event). Returns won/lost."""
	if not ts.mark_recovering(
		run_id,
		version,
		require_deadline_passed=require_deadline_passed,
		require_prepare_deadline=require_prepare_deadline,
		# CDX-24: pump-driven parks (they pass pump_epoch) fence the CAS on the epoch so a
		# stale hop parks 0 rows; the watchdog deadline park omits pump_epoch (None) and
		# stays actor-fenced, unchanged.
		epoch=pump_epoch,
	):
		return False
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- pump owns its transaction
	_write_message_recovering(assistant_message)
	owner = frappe.db.get_value(CONV, conversation, "owner")
	if owner:
		# message_id is what today's ChatView run:recovering consumer keys the banner
		# on (legacy always sends it) — send it for parity.
		ts.publish_fenced(
			owner,
			"run:recovering",
			conversation_id=conversation,
			run_id=run_id,
			message_id=assistant_message,
			reason=reason,
			pump_epoch=pump_epoch,
			relay_target_id=relay_target_id,
		)
	# jarvis#1425 review (scoped re-review, 2026-09-27): recovering is NOT an
	# in-flight state (admission._INFLIGHT_STATES) - a park here frees up
	# capacity for a held switch exactly like a terminal write does.
	from jarvis.chat import llm_switch

	llm_switch.apply_if_active(source="pump._mark_recovering_mirror")
	return True


# What a budget-exhausted ``recovering -> errored`` owes. Only the macro hook: this edge
# writes no ``terminal_kind``/``terminal_payload`` (``terminal_publish`` would re-publish
# it as a ``run:end``) and publishes its own ``run:error`` and File Box seal below, so the
# rest of ``settlement.TERMINAL_EFFECTS`` would repeat or contradict them.
_RECOVERY_END_EFFECTS = ("macro_advance",)


def _settle_recover_errored(
	run_id: str,
	version: int,
	conversation: str,
	assistant_message: str | None,
	*,
	error: str | None = None,
	deps: PumpDeps | None = None,
	relay_target_id: str | None = None,
) -> bool:
	"""SUXF-1: budget-exhausted ``recovering -> errored`` (D2 row 24) that reaches
	the SAME terminal user experience as a mid-stream ``relay:error`` — write the
	Message row terminal (``streaming=0`` + error) so a budget-exhausted turn never
	sits forever at ``streaming=1`` with an empty spinner and no backstop, then
	publish the fenced ``run:error`` with today's classification. No
	``changed_data`` (the interrupted run may have streamed/tool-called; we do NOT
	claim nothing changed). Returns won/lost.

	The end owes the macro hook (``_RECOVERY_END_EFFECTS``), written in the SAME commit
	as the end like ``settlement`` does, so a macro run or summary whose turn ends here
	is moved by the finalize job and not left to the five minute check. The finalize job
	is enqueued after that commit; a lost enqueue is the effect-ledger scan's to resend
	(``_watchdog_shard``). ``deps``/``relay_target_id``: where to enqueue it."""
	err = error or _STALLED_ERROR
	if not ts.recover_errored(run_id, version, error=err):
		return False
	ts.insert_required_effects(run_id, _RECOVERY_END_EFFECTS)
	code = _classify_error(err)
	from jarvis import subscription_health

	# Records a dead sign-in or a model's usage cap, one failed model at a time. Never raises.
	subscription_health.note_turn_error(err, code)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- pump owns its transaction
	_seal_file_box_sheet(conversation, run_id)
	if assistant_message:
		try:
			ts._run_cas(
				f"UPDATE `tab{MSG}` SET streaming=0, error=%(e)s WHERE name=%(m)s",
				{"e": err[:1000], "m": assistant_message},
			)
			frappe.db.commit()
		except Exception:
			frappe.log_error(title="pump.message_errored", message=frappe.get_traceback())
	owner = frappe.db.get_value(CONV, conversation, "owner")
	if owner:
		ts.publish_fenced(
			owner,
			"run:error",
			conversation_id=conversation,
			run_id=run_id,
			message_id=assistant_message,
			error=err,
			code=code,
		)
	# jarvis#1425 review (live e2e2, 2026-09-27): this path settles WITHOUT
	# going through invoke_settlement (settlement.py's own poke does not cover
	# it) - poke directly, right after this terminal's own commit(s) above.
	from jarvis.chat import llm_switch

	llm_switch.apply_if_active(source="pump._settle_recover_errored")
	if deps is not None and relay_target_id:
		try:
			deps.enqueue_finalize(run_id, relay_target_id)
		except Exception:
			# The end and its effect rows are committed: the watchdog's effect-ledger
			# scan sends the finalize again. Not worth undoing the end for.
			frappe.log_error(title="pump.recover_errored enqueue_finalize", message=frappe.get_traceback())
	return True


def _seal_file_box_sheet(conversation: str | None, run_id: str) -> None:
	"""An errored edge that bypasses settlement (so no finalize seal): seal the File
	Box sheet this turn collected. Best-effort, never raises."""
	from jarvis.chat import held_sheet_seal

	held_sheet_seal.after_turn(conversation, run_id)


def _park_recovering(ctx: PumpContext, run_id: str, *, reason: str) -> None:
	"""Park a turn toward the durable recovery route (D2 row 20). Routes through
	``_mark_recovering_mirror`` so EVERY park (ack-timeout, mux quarantine) writes
	the Message-row mirror + publishes the fenced ``run:recovering`` (SUXF-1)."""
	turn = ts.read_turn(run_id)
	if turn is None:
		return
	_mark_recovering_mirror(
		run_id,
		int(turn["version"]),
		turn_conversation(run_id),
		turn.get("assistant_message"),
		reason=reason,
		pump_epoch=ctx.epoch,
		relay_target_id=ctx.relay_target_id,
	)
	_telemetry("park_recovering", run_id=run_id, reason=reason)


def _park_affected_recovering(ctx: PumpContext, *, reason: str = "db-disconnect") -> None:
	"""Shard-wide park (D6 §6): mark the shard's in-flight turns ``recovering`` so the
	next hop re-attaches from durable state, then let the hop exit. Never spins.
	Best-effort — if the DB is truly down the marks fail and we simply exit; the
	watchdog/ensure_pump revives later. SUXF-1: each park writes the Message-row mirror
	+ publishes ``run:recovering`` (via ``_mark_recovering_mirror``) so a reload during
	the outage reconstructs the banner rather than a plain locked composer.

	``reason`` rides the published event for operator/telemetry attribution: the
	DB-disconnect backoff (default), the kill-switch halt, and the SUXF-3
	transport-budget park all share this one path."""
	target = ctx.relay_target_id
	try:
		# Only the closed pump executor predicate is formatted; target stays bound.
		rows = frappe.db.sql(  # nosemgrep: frappe-sql-format-injection
			f"""SELECT run_id, version, conversation, assistant_message FROM `tabJarvis Chat Turn`
			WHERE relay_target_id=%(t)s
			  AND state IN ('preparing','ready','dispatching','streaming','terminal_observed') {executor_clause("pump")}""",
			{"t": target},
			as_dict=True,
		)
	except Exception:
		return
	for r in rows:
		try:
			_mark_recovering_mirror(
				r["run_id"],
				int(r["version"]),
				r["conversation"],
				r.get("assistant_message"),
				reason=reason,
				pump_epoch=ctx.epoch,
				relay_target_id=ctx.relay_target_id,
			)
		except Exception:
			try:
				frappe.db.rollback()
			except Exception:
				pass


# --------------------------------------------------------------------------- #
# ensure_pump — the sender-driven PRIMARY start/recovery path (§8-E)
# --------------------------------------------------------------------------- #


def ensure_pump(relay_target_id: str, *, deps: PumpDeps | None = None) -> dict:
	"""Start the pump if it is not already leased. MariaDB-authoritative start
	decision (R-17 / §10.6): the Redis mirror may only gate the fast NO-OP path,
	never prove vacancy. Callable after EVERY durable commit (accept_send after
	its commit is the PRIMARY start/recovery path — effectively instant, no
	scheduler dependency). Enqueues hop0 to ``long`` with an EXPLICIT
	``timeout=180`` under a FRESH job id (the frappe dedupe trap).

	OARF-1: gated on ``pump_configured()`` (enabled OR draining) — flag-off is
	INERT. Without this gate the watchdog/sender path would auto-start the pump on
	an admission-on / pump-off site (a shipped Phase-0 mode), letting two engines
	own the same shard and defeating the flag-off safety + the rollback ladder."""
	deps = deps or _default_deps()
	target = relay_target_id
	site = frappe.local.site

	# CDX-21: gate on the AUTHORITATIVE row (5s TTL), not the site_config mirror, so a mirror
	# that momentarily disagrees with the row can never make the sender-driven start path go
	# inert while the fenced accept still admits pump-owned turns (the strand the review flagged).
	if not pump_lifecycle_configured(target):
		return {"enqueued": False, "reason": "not_configured"}

	# §8-I / F1: if this site has no isolated control-job executor, warn LOUDLY
	# (throttled). Emitted on the start path so it surfaces even when the pump is
	# already leased (below) — the shape is a standing provisioning problem, not a
	# per-hop one. Best-effort, never blocks the start decision.
	_warn_provisioning_if_starved()

	if _lease_mirror_live(target):
		return {"enqueued": False, "reason": "mirror_live"}

	ts._ensure_control_row(target)
	# CDX-10: derive the row's transport_mode from config ONCE when it is empty (a fresh /
	# pre-migration shard), so the ROW is authoritative before any turn is dispatched. A
	# non-empty row is left as-is (a committed cutover, not conf, decides thereafter).
	reconcile_transport_mode(target)
	row = frappe.db.get_value(PUMP, target, ["lease_expires_at", "hop_counter"], as_dict=True)
	now = ts._now()
	if row and row.get("lease_expires_at"):
		if frappe.utils.get_datetime(row["lease_expires_at"]) > frappe.utils.get_datetime(now):
			return {"enqueued": False, "reason": "lease_live"}

	hop = int((row.get("hop_counter") if row else 0) or 0) + 1
	job_id = f"jarvis-pump::{site}::{target}::hop{hop}"
	deps.enqueue_pump_job(
		method="jarvis.chat.pump.run_pump_hop",
		queue=PUMP_QUEUE,
		timeout=HOP_TIMEOUT_S,
		job_id=job_id,
		relay_target_id=target,
		hop_counter=hop,
	)
	return {"enqueued": True, "job_id": job_id, "hop_counter": hop}


def request_cancel_conversation(relay_or_conversation: str, run_id: str | None = None) -> bool:
	"""Web ``stop_run`` hook (pump mode): flag the conversation's in-flight pump turn
	for cancellation (D2 #17, actor-fenced) and wake the pump so its cancel sweep
	drives the out-of-band ``chat.abort`` + aborted terminal + settle-cancelled.
	Best-effort; returns True iff a turn was flagged. NOT terminal itself — the pump
	still owns the abort + settle.

	W2: the read + ``ts.request_cancel`` CAS is one unit, replayed whole by
	``txn.replay_on_conflict`` if it loses a snapshot race against the pump's own
	promote/claim/dispatch/tool-event CASes on the same row: a lost Stop-mid-
	stream would otherwise make settlement report an error instead of "stopped".
	Called from ``stop_run`` only after ``admission.mark_cancel_requested``'s own
	commit (and read-only work before that), so nothing is pending when this unit
	starts and replay is always safe. ``ensure_pump``/``lpush_wake`` are non-DB
	side effects, so they stay after the winning commit, not inside the unit.

	With the empty-reply re-send on (``empty_reply_recovery``), a turn it put back to
	``ready`` has nothing in flight: Stop cancels it there when ``run_id`` (the run
	``stop_run`` names) is absent or names that turn (``_is_stoppable_ready``). A CAS lost
	on such a turn (its requeue or dispatch committed after the read) reads again once,
	on a fresh transaction.

	A turn the pump returned to ``ready`` after a refused, never-sent claim (PR #2201)
	carries a server-only ``unsent_return`` marker for its current version. A Stop that
	names it (the run id the browser holds since ``run:start``, or its ``-r1`` key) and
	finds nothing else cancels it, re-send switch on or off. A Stop CAS lost after
	its read (to a fresh claim, or to the pump returning the turn) reads everything
	again once. Its ``run:end`` carries the marker's epoch (the
	claim's, where the browser fence sits). Every other turn, and a Stop with no run
	id, is handled exactly as before."""
	conversation = relay_or_conversation
	resend = empty_reply_recovery.switch_on()
	states = ("dispatching", "streaming")
	fields = ["run_id", "version", "relay_target_id"]
	if resend:
		states, fields = ("ready", *states), [*fields, "state", "assistant_message", "pump_epoch"]

	def unit() -> tuple[bool, dict | None]:
		row = frappe.db.get_value(
			TURN,
			{"conversation": conversation, "state": ["in", states]},
			fields,
			as_dict=True,
		)
		if not row:
			return False, None
		if row.get("state") == "ready":
			if not _is_stoppable_ready(row, run_id):
				return False, None
			row["unsent_epoch"] = _returned_epoch(row["run_id"], int(row["version"]))
			won = _cancel_ready_turn(row)
		elif not stop_names_turn(row["run_id"], run_id):
			return False, None  # #448: a Stop for another run leaves this one running
		else:
			won = ts.request_cancel(row["run_id"], int(row["version"]))
		if won:
			frappe.db.commit()  # nosemgrep: frappe-manual-commit -- pump owns its transaction
		return won, row

	label = f"pump.request_cancel_conversation {conversation}"
	for _attempt in range(2):
		won, row = txn.replay_on_conflict(unit, label=label)
		if not won and row and resend and _rollback_and_check_resent(row["run_id"]):
			won, row = txn.replay_on_conflict(unit, label=label)
		if won or not run_id:
			break
		if row:
			# Stop read the turn in flight and its cancel matched nothing: the pump may have
			# returned it to `ready` since (a server without snapshot isolation reports 0
			# rows, not a conflict). Read the present once more.
			frappe.db.rollback()
			continue
		won, row = _cancel_returned_ready(conversation, run_id)
		if won is not None:
			break
		# Lost to a concurrent claim: read everything once more on a fresh transaction.
		frappe.db.rollback()
	if won and row:
		if row.get("state") == "ready":
			_finish_stop_before_dispatch(conversation, row)
		ensure_pump(row["relay_target_id"])
		lpush_wake(row["relay_target_id"], row["run_id"])
		return True
	return False


_JSON_VALUE = CustomFunction("JSON_VALUE", ["col", "path"])
_UNSENT_VERSION = "$.unsent_return.version"
_UNSENT_EPOCH = "$.unsent_return.epoch"


def _unsent_marker(raw_version, raw_epoch) -> tuple[int, int] | None:
	"""The ``unsent_return`` marker as read by JSON_VALUE (text or NULL): (version,
	epoch), or None when either is missing or not an integer."""
	try:
		return int(raw_version), int(raw_epoch)
	except (TypeError, ValueError):
		return None


def _returned_epoch(run_id: str, version: int) -> int | None:
	"""The claim epoch of a ready turn the pump returned unsent, when its marker names
	``version`` (the row's current one); else None. Reads the marker keys only."""
	t = frappe.qb.DocType(TURN)
	rows = (
		frappe.qb.from_(t)
		.select(
			_JSON_VALUE(t.dispatch_payload, _UNSENT_VERSION), _JSON_VALUE(t.dispatch_payload, _UNSENT_EPOCH)
		)
		.where(t.name == run_id)
		.run()
	)
	marker = _unsent_marker(*rows[0]) if rows else None
	return marker[1] if marker and marker[0] == version else None


def _cancel_returned_ready(conversation: str, run_id: str) -> tuple[bool | None, dict | None]:
	"""Stop for a turn the pump returned to ``ready`` unsent: (True, row) when cancelled,
	(False, None) when no such turn is named, (None, row) when its cancel lost to a
	concurrent write (the caller reads again once)."""
	t = frappe.qb.DocType(TURN)
	query = (
		frappe.qb.from_(t)
		.select(
			t.run_id,
			t.version,
			t.assistant_message,
			t.relay_target_id,
			t.pump_epoch,
			_JSON_VALUE(t.dispatch_payload, _UNSENT_VERSION),
			_JSON_VALUE(t.dispatch_payload, _UNSENT_EPOCH),
		)
		.where(
			t.name.isin(sorted({run_id, run_id.removesuffix("-r1")}))
			& (t.conversation == conversation)
			& (t.state == "ready")
		)
	)
	if frappe.db.has_column(TURN, "collaboration_executor"):
		query = query.where(
			(Coalesce(t.collaboration_binding, "") == "") | (t.collaboration_executor == "pump")
		)
	for rid, version, amsg, target, pump_epoch, raw_version, raw_epoch in query.run():
		marker = _unsent_marker(raw_version, raw_epoch)
		if marker is None or marker[0] != int(version):
			continue
		row = frappe._dict(
			run_id=rid,
			version=int(version),
			state="ready",
			assistant_message=amsg,
			relay_target_id=target,
			pump_epoch=pump_epoch,
			unsent_epoch=marker[1],
		)

		def unit() -> bool:
			won = _cancel_ready_turn(row)
			if won:
				frappe.db.commit()  # nosemgrep: frappe-manual-commit -- pump owns its transaction
			return won

		if txn.replay_on_conflict(unit, label=f"pump.cancel_returned_ready {conversation}"):
			return True, row
		return None, row
	return False, None


def _rollback_and_check_resent(run_id: str) -> bool:
	"""After a lost Stop CAS: end the transaction (the CAS wrote nothing) and tell if the
	turn is now one the empty-reply re-send put back, so a second try can stop it."""
	frappe.db.rollback()
	return empty_reply_recovery.resent_turn(run_id)


def stop_names_turn(turn_run_id: str, run_id: str | None) -> bool:
	"""Is a Stop for ``run_id`` meant for this turn? Yes when ``run_id`` is absent or names
	it (its run id or its ``-r1`` key)."""
	return not run_id or run_id in (turn_run_id, resent_gateway_key(turn_run_id))


def _is_stoppable_ready(row: dict, run_id: str | None) -> bool:
	"""A ``ready`` turn Stop cancels: one the empty-reply re-send put back, when ``run_id``
	is absent or names it (its run id or its ``-r1`` key)."""
	if not stop_names_turn(row["run_id"], run_id):
		return False
	return empty_reply_recovery.resent_turn(row["run_id"])


def _cancel_ready_turn(row: dict) -> bool:
	"""``ready`` -> cancelled, and the reply stops spinning and shows as stopped. A write
	conflict on the placeholder is raised (the server aborted the cancel too, so the unit
	replays); any other error there is logged and the cancel kept."""
	won = ts.cancel_preparing_or_ready(row["run_id"], int(row["version"]))
	if won and row["assistant_message"]:
		try:
			ts._run_cas(
				"UPDATE `tabJarvis Chat Message` SET streaming=0, stopped=1 WHERE name=%(m)s",
				{"m": row["assistant_message"]},
			)
		except Exception as e:
			if txn.is_write_conflict(e):
				raise
			frappe.log_error(
				title="pump.request_cancel_conversation placeholder cleanup",
				message=frappe.get_traceback(),
			)
	return won


def _finish_stop_before_dispatch(conversation: str, row: dict) -> None:
	"""After Stop cancelled a turn in ``ready`` (no settlement runs for it). The chat
	already shows this reply's spinner, so a ``run:end`` (stopped) ends it, with no seq
	so the client fence takes it: at the epoch of the claim a returned-unsent turn
	carries in its marker (``unsent_epoch``), else at the row's. Also pokes a held model
	switch. Never raises."""
	from jarvis.chat import llm_switch

	llm_switch.apply_if_active(source="pump.request_cancel_conversation")
	try:
		owner = frappe.db.get_value(CONV, conversation, "owner")
	except Exception:
		owner = None
	if owner:
		ts.publish_fenced(
			owner,
			"run:end",
			conversation_id=conversation,
			run_id=row["run_id"],
			event_seq=None,
			message_id=row["assistant_message"],
			pump_epoch=row["unsent_epoch"]
			if row.get("unsent_epoch") is not None
			else row["pump_epoch"] or None,
			stopped=True,
		)


def _drain_before_handoff(ctx: PumpContext) -> None:
	"""Apply the lane events the reader queued after the last slice (#2367). The next
	hop never sees those frames again (it re-attaches from the durable seq), so a step
	left in the queue was never cached: the new lane re-seeded without it and the
	narration stayed in the saved reply. One non-blocking pass; a failure here must
	not stop the handoff."""
	if ctx.mux is None or ctx.lease_lost:
		return
	try:
		ctx.mux.dispatch(block_s=0)
	except ts.LeaseLostExit:
		ctx.lease_lost = ctx.relay_target_id
	except Exception:
		frappe.log_error(title="pump.drain_before_handoff", message=frappe.get_traceback())


def _handoff(ctx: PumpContext) -> None:
	"""Hop handoff (D6 §3, CDX-1): an EPOCH-GUARDED ATOMIC lease TRANSFER, then a
	fresh-id successor enqueue. A bare re-enqueue is NOT enough: the running hop
	renewed its lease to ~now+30s, so a successor enqueued while that lease is still
	valid would fail ``lease_acquire`` and exit successor-less — stranding any turn
	that outlives a hop. ``ts.lease_handoff`` proves this pump still holds epoch E,
	makes the lease immediately acquirable, advances ``hop_counter`` (fresh job id —
	the frappe self-chain trap), and commits, ALL in one epoch-fenced statement; a
	stale outgoing hop (a takeover already bumped the epoch) matches 0 rows and we
	enqueue NOTHING (the shared lease-loss exit). The lease + epoch (not the job id)
	enforce single-instance; the successor re-acquires and bumps the epoch, fencing
	this hop."""
	# CDX-21 (Residual B): the kill switch trumps a clean handoff. If the row flipped to legacy
	# mid-hop, do NOT transfer the lease to a fresh successor — release WITHOUT succession and park
	# live turns instead (``draining`` still hands off, finishing in-flight). This is the soft-budget
	# boundary of the <= cache-TTL + slice kill bound.
	if _kill_switch_engaged(ctx.relay_target_id):
		_halt_for_kill_switch(ctx)
		return
	_drain_before_handoff(ctx)
	# OARF-6: flush any sub-threshold batched deltas so a tail batch is not left in
	# memory across the hop boundary (the next hop would re-derive it from the
	# cumulative mirror, but flushing now keeps the streamed text current).
	_flush_all_pending(ctx)
	next_hop = ctx.hop_counter + 1
	job_id = f"jarvis-pump::{ctx.site}::{ctx.relay_target_id}::hop{next_hop}"
	if not ts.lease_handoff(ctx.relay_target_id, ctx.epoch, next_hop, job_id):
		# Stale outgoing hop — a takeover already owns the shard. Write no counter,
		# enqueue no successor; the current owner drives succession (shared exit).
		ts.lease_lost_exit(ctx.relay_target_id, rollback=False)
		return
	_clear_lease_mirror(ctx.relay_target_id)
	ctx.deps.enqueue_pump_job(
		method="jarvis.chat.pump.run_pump_hop",
		queue=PUMP_QUEUE,
		timeout=HOP_TIMEOUT_S,
		job_id=job_id,
		relay_target_id=ctx.relay_target_id,
		hop_counter=next_hop,
	)


def _shard_epoch_lost(ctx: PumpContext) -> bool:
	"""CDX-2: True iff the SHARD control row's ``pump_epoch`` no longer matches this
	pump's epoch. Distinct from ``_epoch_lost`` (which reads the TURN row): at the
	``ready -> dispatching`` CAS the turn has no epoch yet, so a stale-pump loss can
	only be proven on the control row."""
	e = frappe.db.get_value(PUMP, ctx.relay_target_id, "pump_epoch")
	return e is None or int(e) != ctx.epoch


def _shard_has_live_work(target: str) -> bool:
	"""True iff the shard still has a nonterminal turn (used to decide whether a
	transport-exit successor is owed, CDX-1)."""
	return bool(
		frappe.db.sql(
			"""SELECT 1 FROM `tabJarvis Chat Turn`
			WHERE relay_target_id=%(t)s AND state IN %(states)s LIMIT 1""",
			{"t": target, "states": ts.NONTERMINAL_STATES},
		)
	)


def _schedule_successor_on_exit(
	ctx: PumpContext, *, transport_retry: int, reason: str = _TRANSPORT_LOST_REASON
) -> None:
	"""CDX-1 transport-exit succession. A non-handoff loop exit (transport_closed /
	no_transport) must not leave live work successor-less. Epoch-guarded ATOMIC lease
	release (``ts.lease_handoff`` forces the lease immediately acquirable + advances
	``hop_counter``, proving we still hold epoch E), then — only when the shard still
	has live nonterminal work and the bounded fast-retry budget is not exhausted —
	enqueue an IMMEDIATE successor carrying an incremented ``transport_retry``.

	A stale outgoing hop (a takeover bumped the epoch) matches 0 rows in
	``lease_handoff`` and we do nothing (the new owner drives succession). Over the
	budget (``TRANSPORT_RETRY_MAX``) we leave the now-acquirable lease for the
	watchdog-cron / sender ``ensure_pump`` to revive — the documented backoff tail for
	a sustained gateway outage (see the ``TRANSPORT_RETRY_MAX`` note). Best-effort:
	never raises out of an exit path.

	SUXF-3: crossing the budget also PARKS the shard's in-flight turns ``recovering``.
	Those turns were always going to be recovered, but ONLY the watchdog noticed, and
	only once the per-turn ``deadline_at`` had passed — up to the dispatch deadline
	plus a cron tick of a LOCKED composer showing a spinner with no feedback, while
	the gateway is already provably unreachable (the fast-retry budget just proved
	it). Parking here publishes ``run:recovering`` at once, so the customer gets the
	interrupted banner and an UNLOCKED composer within the fast-retry window instead
	of a silent multi-minute hang, and the existing ladder (budget-exhausted
	``recovering -> _settle_recover_errored``) still drives the turn to a terminal
	error if the gateway never returns. Covers ANY sustained mid-run transport loss,
	not just a config-apply container bounce."""
	target = ctx.relay_target_id
	# CDX-21 (Residual B): the kill switch overrides transport-error succession. A transport exit
	# under a legacy row must NOT enqueue a successor — release WITHOUT succession and park live
	# turns (Phase-0/legacy owns them per coexistence).
	if _kill_switch_engaged(target):
		_halt_for_kill_switch(ctx)
		return
	next_hop = ctx.hop_counter + 1
	successor = f"jarvis-pump::{ctx.site}::{target}::hop{next_hop}"
	try:
		# SUXF-3: park BEFORE the lease release, so the recovering marks are written while
		# this hop still provably holds epoch E — the same ordering _halt_for_kill_switch
		# uses. _mark_recovering_mirror is epoch-fenced (CDX-24), so a hop that a takeover
		# already superseded parks 0 rows and cannot disturb the new owner's turns.
		budget_spent = transport_retry >= TRANSPORT_RETRY_MAX
		if budget_spent and _shard_has_live_work(target):
			_park_affected_recovering(ctx, reason=reason)
		if not ts.lease_handoff(target, ctx.epoch, next_hop, successor):
			return  # stale — a takeover owns the shard; it drives succession
		_clear_lease_mirror(target)
		if not _shard_has_live_work(target):
			return  # idle — nothing to revive; the released lease simply stays vacant
		if budget_spent:
			# Bounded fast-retry budget spent: the shard's turns are parked above, so the
			# watchdog / sender ensure_pump revival now recovers turns the customer can
			# already SEE are interrupted. Documented backoff tail.
			_telemetry("transport_retry_capped", target=target, retry=transport_retry)
			return
		ctx.deps.enqueue_pump_job(
			method="jarvis.chat.pump.run_pump_hop",
			queue=PUMP_QUEUE,
			timeout=HOP_TIMEOUT_S,
			job_id=successor,
			relay_target_id=target,
			hop_counter=next_hop,
			transport_retry=transport_retry + 1,
		)
	except Exception:
		# A release/enqueue failure must never crash the exit path — the watchdog /
		# sender ensure_pump remains the final backstop.
		frappe.log_error(title="pump.schedule_successor", message=frappe.get_traceback())


# --------------------------------------------------------------------------- #
# watchdog — the 240s scheduler backstop (§8-E, D6 §5)
# --------------------------------------------------------------------------- #


def watchdog(deps: PumpDeps | None = None) -> dict:
	"""Last-resort backstop (hooks cron; the sender path is PRIMARY). Scans ALL
	nonterminal states across every shard and applies the per-state actions
	(amended D2), then ``ensure_pump`` for any shard with live work. The one gap
	the sender path cannot cover: a turn was committed, the pump died, and NO new
	send arrives to fire ``ensure_pump``. Never raises out (best-effort).

	OARF-1: gated on ``pump_configured()`` (enabled OR draining) — with the flag
	OFF the watchdog is a total no-op, so an admission-on / pump-off site's Phase-0
	Turn rows never spuriously start a pump hop (dual-engine ownership). The
	rollback ladder keeps the no-strand guarantee: ``enabled -> draining`` keeps
	the pump configured (watchdog still drains in-flight rows to terminal) and only
	then ``-> disabled``."""
	deps = deps or _default_deps()
	summary = {
		"aged_out": 0,
		"reclaimed": 0,
		"parked": 0,
		"finalize_requeued": 0,
		"errored": 0,
		"revived": 0,
		"wedged_detected": 0,
		"forced_expired": 0,
	}
	# CDX-21 (Residual A): the config key is site-wide, so reconcile the operator mirror FROM the
	# authoritative default control row EVERY cycle, OUTSIDE the open-work target loop — an IDLE
	# site whose mirror diverged (a failed command mirror write) otherwise stays divergent
	# indefinitely, because the target set below is derived only from open turns / effects and an
	# idle site has none. Idempotent no-op when the mirror already matches the row.
	try:
		reconcile_config_mirror(DEFAULT_TARGET)
	except Exception:
		frappe.log_error(title="pump.watchdog reconcile", message=frappe.get_traceback())
	try:
		targets = {
			r[0]
			for r in frappe.db.sql(
				"""SELECT DISTINCT relay_target_id FROM `tabJarvis Chat Turn`
				WHERE state IN %(states)s""",
				{"states": ts.NONTERMINAL_STATES},
			)
		}
		# CDX-4: also scan shards that have a turn with an open (pending/stale-running)
		# EFFECT row regardless of that turn's terminal state — a crash after an
		# errored/cancelled settlement commit but before enqueue_finalize leaves the
		# owed effects on a TERMINAL turn that the nonterminal-only scan above misses.
		targets |= set(ts.shards_with_open_effects())
	except Exception:
		return summary
	for target in targets:
		try:
			# CDX-21: gate PER-SHARD on the AUTHORITATIVE row (5s TTL) — NOT the config mirror — so a
			# mirror that momentarily disagrees can never suppress a shard's pump owner while the
			# fenced accept still admits its turns. A shard whose row is the ``legacy`` kill switch is
			# skipped (do not revive — use the drain ladder).
			if not pump_lifecycle_configured(target):
				continue
			_watchdog_shard(target, deps, summary)
		except Exception:
			frappe.db.rollback()
			frappe.log_error(title="pump.watchdog", message=frappe.get_traceback())
	# GAP 1 (Track B): record that the recovery machinery ran to completion, for the
	# bench heartbeat's watchdog_last_completed_age signal.
	frappe.db.set_default(WATCHDOG_LAST_COMPLETED_KEY, frappe.utils.now())
	# jarvis#1425 review (scoped re-review, 2026-09-27): this sweep moves turns out
	# of every in-flight state (mark_recovering, cancel_queued_max_age,
	# recover_to_queued, _settle_recover_errored - all inside _watchdog_shard) -
	# one poke at the end covers the whole cycle instead of one per transition.
	from jarvis.chat import llm_switch

	llm_switch.apply_if_active(source="pump.watchdog")
	return summary


_WEDGED_LOG_TTL_S = 3600


def _force_takeover_enabled() -> bool:
	"""GAP 3 A5 rollback rung: force-takeover of a wedged pump is OFF by default
	(detect + log only, A4a) until the false-positive rate is measured in prod; set
	site_config ``jarvis_pump_force_takeover`` truthy to enable (A4b)."""
	return bool(frappe.conf.get("jarvis_pump_force_takeover"))


def _pump_wedged(target: str, now: str) -> int | None:
	"""GAP 3 A4: is this shard's pump WEDGED — lease LIVE but no PROGRESS for
	``PROGRESS_STALE_S``? Returns the wedged pump's epoch (for ``force_expire_wedged``)
	or None. A live lease is precisely what makes ``ensure_pump`` refuse to revive (it
	looks alive), so a wedge is invisible without this check; ``_progress_stale`` treats
	a NULL / recent stamp as fresh, so a just-acquired (A1 stamps on acquire) or healthy
	pump is never flagged."""
	row = frappe.db.get_value(
		PUMP, target, ["pump_epoch", "lease_expires_at", "loop_heartbeat_ts"], as_dict=True
	)
	if not row or not row.get("lease_expires_at"):
		return None
	if frappe.utils.get_datetime(row["lease_expires_at"]) <= frappe.utils.get_datetime(now):
		return None  # an expired lease is the normal revive path, not a wedge
	if not ts._progress_stale(row.get("loop_heartbeat_ts"), PROGRESS_STALE_S, now):
		return None
	return int(row["pump_epoch"] or 0)


def _log_wedged_throttled(target: str, epoch: int) -> None:
	"""Log a wedged-but-live-lease detection at most once per hour per shard (so a
	persistently-wedged shard cannot flood the Error Log every watchdog tick)."""
	key = f"jarvis_pump_wedged_logged::{target}"
	if frappe.cache().get_value(key, expires=True):
		return
	frappe.cache().set_value(key, "1", expires_in_sec=_WEDGED_LOG_TTL_S)
	frappe.log_error(
		title="pump.wedged: lease-live but no progress",
		message=f"target={target} epoch={epoch} stale>{PROGRESS_STALE_S}s "
		f"force_takeover={'on' if _force_takeover_enabled() else 'off'}",
	)


def _watchdog_shard(target: str, deps: PumpDeps, summary: dict) -> None:
	now = ts._now()
	# A stale lease is not parked here — ensure_pump (below) revives the pump,
	# which re-stamps + reconciles in-flight turns on start (D6 §5). The watchdog
	# parks only on a per-turn deadline / recovery budget.
	# Only the closed legacy schema predicate is formatted; target and states stay bound.
	rows = frappe.db.sql(  # nosemgrep: frappe-sql-format-injection
		f"""SELECT run_id, state, version, reserved, reservation_expires_at, enqueued_at,
		       preparing_at, ready_at, deadline_at, dispatching_at, recovery_started_at,
		       conversation, assistant_message, seed_message, turn_class, pump_epoch
		FROM `tabJarvis Chat Turn`
		WHERE relay_target_id=%(t)s AND state IN %(states)s {legacy_clause()}""",
		{"t": target, "states": ts.NONTERMINAL_STATES},
		as_dict=True,
	)
	held = _hold_active()
	hold_since = _hold_seen_since(held)
	age_out_reason = _HOLD_AGE_OUT_REASON if held else _AGE_OUT_REASON

	live_work = False
	for r in rows:
		state = r["state"]
		v = int(r["version"])
		run_id = r["run_id"]
		conv = r["conversation"]
		am = r.get("assistant_message")

		if state == "queued":
			reserved = int(r.get("reserved") or 0)
			# (OARF-4) A turn that RESERVED a credit at promote but whose prepare
			# never CLAIMED it (still `queued` reserved=1) is reclaimed back to
			# `queued reserved=0` FOR RETRY at the short pre-claim dispatch deadline
			# (120s from when the reservation was made — claim_preparing NULLs the
			# expiry, so a still-`queued` reserved turn is one prepare never claimed),
			# checked BEFORE age-out so reclaim (retry) WINS over cancel for a
			# reserved turn. A turn that was admitted + given a credit must not be
			# cancelled for a starvation that was not its fault. recover_to_queued
			# drops the stale prepare refs so it re-prepares from scratch.
			if reserved and _reservation_stale(r.get("reservation_expires_at"), PREPARE_DISPATCH_DEADLINE_S):
				if ts.mark_recovering(run_id, v):
					frappe.db.commit()  # nosemgrep: frappe-manual-commit -- pump owns its transaction
					if ts.recover_to_queued(run_id, v + 1):
						frappe.db.commit()  # nosemgrep: frappe-manual-commit -- pump owns its transaction
						summary["reclaimed"] += 1
				live_work = True
				continue
			# Age-out (SUX-5): genuinely-waiting UNRESERVED queued turns only (a
			# reserved turn is reclaimed above, never cancelled by this path).
			# A File Box drop waits longer than a typed message (#1567).
			if not reserved and _older_than(r.get("enqueued_at"), ts.queued_max_age(r.get("turn_class"))):
				if ts.cancel_queued_max_age(run_id, v, age_out_reason):
					# The cancel is committed BEFORE its side effects, as on the other
					# cancel edges: the marker below runs its own transaction and rolls
					# back on failure, which would undo an uncommitted CAS.
					frappe.db.commit()  # nosemgrep: frappe-manual-commit -- pump owns its transaction
					_publish_cancelled(r, age_out_reason)
					_write_age_out_marker(conv, age_out_reason)
					summary["aged_out"] += 1
					continue
			live_work = True

		elif state == "preparing":
			# PREPARE_DEADLINE_S=300 (OAR-5): recovering->queued (fresh prepare).
			# Pre-dispatch reclaim: recover_to_queued NULLs the assistant_message, so
			# no Message banner is owed (the turn simply re-queues).
			if ts.mark_recovering(run_id, v, require_prepare_deadline=True):
				frappe.db.commit()  # nosemgrep: frappe-manual-commit -- pump owns its transaction
				if ts.recover_to_queued(run_id, v + 1):
					frappe.db.commit()  # nosemgrep: frappe-manual-commit -- pump owns its transaction
					summary["reclaimed"] += 1
			live_work = True

		elif (
			state == "ready"
			and held
			and _older_than(
				max(frappe.utils.get_datetime(r.get("ready_at")), hold_since) if r.get("ready_at") else None,
				ts.queued_max_age(r.get("turn_class")),
			)
		):
			# A ready turn has no deadline of its own (it is stamped at dispatch), so one
			# held back by a long hold would wait forever: cancel it like a queued turn.
			# Measured from the later of ready_at and the hold's start: a re-sent turn keeps
			# its first ready_at, and the hold must not cancel it at its first look.
			if _cancel_ready_turn(r):
				frappe.db.commit()  # nosemgrep: frappe-manual-commit -- pump owns its transaction
				_publish_cancelled(r, _HOLD_AGE_OUT_REASON)
				_finish_stop_before_dispatch(conv, r)
				_write_age_out_marker(conv, _HOLD_AGE_OUT_REASON)
				summary["aged_out"] += 1
			else:
				live_work = True

		elif state in ("ready", "dispatching", "streaming", "terminal_observed"):
			# Deadline exceeded (per-turn soft deadline) -> park; budget exhausted
			# -> errored. Otherwise the revived pump adopts/settles (ensure_pump).
			# SUXF-1: the deadline park writes the Message mirror + publishes
			# run:recovering so a reload reconstructs the banner (not a plain locked
			# composer).
			if _recovery_budget_exhausted(r, now):
				# SUXF-2: the budget clock survives recover_adopt, so an IN-FLIGHT turn
				# genuinely arrives here already over budget (park -> adopt -> park is the
				# gateway-is-gone loop). recover_errored is D2 row 24 (recovering ->
				# errored), so calling it on an in-flight state matches 0 rows — and
				# because this is the leading `if`, the branch never falls through to the
				# deadline park below either. The turn would sit in-flight forever with the
				# spinner up and no error. Park to `recovering` first (row 20, no deadline
				# predicate — the budget already expired), THEN settle to errored. No
				# intermediate run:recovering publish: the very next step is the terminal
				# run:error, and a banner that flashes for one statement helps nobody.
				if ts.mark_recovering(run_id, v):
					frappe.db.commit()  # nosemgrep: frappe-manual-commit -- pump owns its transaction
					v += 1
				if _settle_recover_errored(
					run_id, v, conv, am, error=_STALLED_ERROR, deps=deps, relay_target_id=target
				):
					summary["errored"] += 1
			elif r.get("deadline_at") and _expired(r.get("deadline_at"), now):
				if _mark_recovering_mirror(
					run_id, v, conv, am, reason="deadline", require_deadline_passed=True
				):
					summary["parked"] += 1
			live_work = True

		elif state == "recovering":
			# SUXF-1: a budget-exhausted recovering turn reaches the SAME terminal UX
			# as a mid-stream error (Message streaming=0 + error + run:error) instead
			# of stranding the Message row at streaming=1 with no backstop.
			if _recovery_budget_exhausted(r, now):
				if _settle_recover_errored(run_id, v, conv, am, deps=deps, relay_target_id=target):
					summary["errored"] += 1
			elif r.get("dispatching_at") is None:
				if ts.recover_to_queued(run_id, v):
					frappe.db.commit()  # nosemgrep: frappe-manual-commit -- pump owns its transaction
					summary["reclaimed"] += 1
					live_work = True
			else:
				live_work = True  # pump reconcile adopts

		elif state == "finalizing":
			# R-13: the watchdog's ONLY legal action on a settled turn is
			# re-enqueueing finalize (never re-enter recovering).
			deps.enqueue_finalize(run_id, target)
			summary["finalize_requeued"] += 1

	# CDX-4: independent EFFECT-ledger scan. Any turn on this shard with an open
	# (pending / stale-running) effect row — INCLUDING a terminal errored/cancelled
	# turn whose finalize enqueue was lost after the settlement commit — gets finalize
	# re-enqueued. Idempotent (the attempt-suffixed dedupe + the exclusive claim make a
	# concurrent healthy finalize a no-op), so this never fights a live finalizer.
	try:
		open_effect_turns = ts.turns_with_open_effects(target)
	except Exception:
		open_effect_turns = []
	requeued_finalize = {r["run_id"] for r in rows if r["state"] == "finalizing"}
	for run_id in open_effect_turns:
		if run_id in requeued_finalize:
			continue  # already re-enqueued by the finalizing branch above
		deps.enqueue_finalize(run_id, target)
		summary["finalize_requeued"] += 1

	if live_work:
		# GAP 3 A4: a wedged-but-lease-live pump (progress stale) is NOT revived by
		# ensure_pump below — its lease looks live. Detect it; with the takeover flag
		# ON (A4b) force-expire so ensure_pump can hand off to a fresh hop; otherwise
		# just log for measurement (A4a). Fires at most once per shard per watchdog
		# tick — the 5-min cadence is the natural rate limit (no separate cooldown).
		wedged_epoch = _pump_wedged(target, now)
		if wedged_epoch is not None:
			summary["wedged_detected"] += 1
			# _telemetry is per-event (unthrottled) so A4a can measure the true trip rate;
			# the log below is throttled 1/h/shard only to bound Error Log volume.
			_telemetry("pump_wedged", target=target, epoch=wedged_epoch, threshold_s=PROGRESS_STALE_S)
			_log_wedged_throttled(target, wedged_epoch)
			if _force_takeover_enabled() and ts.force_expire_wedged(target, wedged_epoch, PROGRESS_STALE_S):
				_clear_lease_mirror(target)
				summary["forced_expired"] += 1
				_telemetry("pump_force_expired", target=target, epoch=wedged_epoch)
		res = ensure_pump(target, deps=deps)
		if res.get("enqueued"):
			summary["revived"] += 1


# --------------------------------------------------------------------------- #
# small helpers
# --------------------------------------------------------------------------- #


def _read_dispatch_row(run_id: str) -> dict | None:
	return frappe.db.get_value(
		TURN,
		run_id,
		[
			"run_id",
			"state",
			"version",
			"conversation",
			"assistant_message",
			"last_event_seq",
			"dispatch_payload",
			"enqueued_at",
			# What a claim writes, so a refused never-sent claim can be undone exactly.
			"pump_epoch",
			"dispatching_at",
			"deadline_at",
			"collaboration_send_started_at",
			# R2: an un-acked claim is re-sent only while no ack and no Stop landed.
			"gateway_run_id",
			"cancel_requested",
		],
		as_dict=True,
	)


def _load_dispatch(turn: dict) -> dict:
	"""The prepare->pump handoff contract: prepare (WP-1d) writes the assembled
	prompt + created session into ``dispatch_payload`` JSON for the pump to
	``chat.send``. Keys the pump reads: ``session_key`` (required), ``message``
	(the assembled, filtered prompt; "" when absent, never the seed text), ``thinking``,
	``attachments``, ``ack_timeout_s`` (#773; absent on older payloads), ``history_marks``
	(stored once the send is accepted; ``{}`` when absent or malformed). Robust to a
	missing/partial payload."""
	payload: dict = {}
	raw = turn.get("dispatch_payload") if turn else None
	if raw:
		try:
			parsed = json.loads(raw)
			if isinstance(parsed, dict):
				payload = parsed
		except Exception:
			payload = {}
	# F-Q8: no fallback to the seed message. Its content is the raw typed text, from before
	# the directive filter; ``_dispatch_one`` ends a turn that has no message.
	message = payload.get("message")
	return {
		"session_key": payload.get("session_key") or "",
		"message": message or "",
		"thinking": payload.get("thinking"),
		"attachments": payload.get("attachments"),
		"drained_note_ids": payload.get("drained_note_ids") or [],
		"redispatch": int(payload.get("redispatch") or 0),
		"ack_timeout_s": payload.get("ack_timeout_s"),
		"history_marks": marks if isinstance(marks := payload.get("history_marks"), dict) else {},
	}


# admin-v2#656: the runtime will not resume a Claude CLI live session after the chat's
# model changed. It fails the run before any output and discards the stale process,
# so the same turn sent again starts a fresh one and works.
_REFUSED_CLI_SESSION_RE = re.compile(r"\bcli_live_session_(changed|missing)\b")


def _gateway_key(run_id: str, dispatch: dict) -> str:
	"""The ``chat.send`` idempotency key, which the gateway echoes as the run id. A
	re-sent turn needs a fresh one: a reused key attaches to (or replays) the old run."""
	return f"{run_id}-r1" if dispatch.get("redispatch") else run_id


def resent_gateway_key(run_id: str) -> str:
	"""The gateway run id of a turn after its one re-send."""
	return _gateway_key(run_id, {"redispatch": 1})


def _clear_agent_notes_on_ack(conversation: str, drained_note_ids) -> None:
	"""R-2: clear the agent-correction notes prepare folded into this turn's prompt,
	by id (airtight against overlapping turns), once delivery is PROVEN at the ack.
	Best-effort — never breaks the stream."""
	if not drained_note_ids:
		return
	try:
		from jarvis.chat import agent_notes

		agent_notes.clear(conversation, drained_note_ids)
	except Exception:
		frappe.log_error(title="pump.agent_notes_clear", message=frappe.get_traceback())


def _epoch_lost(ctx: PumpContext, run_id: str) -> bool:
	"""True iff the row's ``pump_epoch`` no longer matches this pump's epoch — the
	real lease-loss signal that distinguishes a takeover from a benign version
	drift on a 0-rows pump-owned CAS."""
	epoch = frappe.db.get_value(TURN, run_id, "pump_epoch")
	return epoch is None or int(epoch) != ctx.epoch


def _resync_version(run_id: str) -> int:
	return int(frappe.db.get_value(TURN, run_id, "version") or 0)


def _attempt_suffix(run_id: str) -> int:
	"""OARF-8 attempt suffix for prepare/finalize job ids: the turn's ``version``.
	Stable across a slice's re-offers of the same not-yet-advanced turn (so dedupe
	no-ops the re-offer), and monotonically distinct across genuine new attempts
	(reserve/claim/recover_to_queued/finalize_done all bump version), so a
	hard-killed job's stale STARTED registration never blocks the next attempt."""
	return int(frappe.db.get_value(TURN, run_id, "version") or 0)


def turn_conversation(run_id: str) -> str:
	return frappe.db.get_value(TURN, run_id, "conversation")


def _local_active_session_keys(target: str) -> set[str]:
	"""Session keys the bench has an in-flight local turn for (used to subtract
	local runs from the gateway snapshot so only FOREIGN runs count as inflight)."""
	rows = frappe.db.sql(
		"""SELECT dispatch_payload FROM `tabJarvis Chat Turn`
		WHERE relay_target_id=%(t)s
		  AND state IN ('dispatching','streaming','terminal_observed')""",
		{"t": target},
		as_dict=True,
	)
	keys: set[str] = set()
	for r in rows:
		raw = r.get("dispatch_payload")
		if not raw:
			continue
		try:
			parsed = json.loads(raw)
			if isinstance(parsed, dict) and parsed.get("session_key"):
				keys.add(parsed["session_key"])
		except Exception:
			pass
	return keys


def _final_text(payload) -> str | None:
	payload = _coerce_payload(payload)
	if isinstance(payload, dict):
		return payload.get("text")
	return None


def _error_text(payload) -> str:
	payload = _coerce_payload(payload)
	if isinstance(payload, dict):
		return payload.get("error") or payload.get("state") or "The run ended with an error."
	return "The run ended with an error."


def _is_aborted_payload(terminal_kind, payload) -> bool:
	payload = _coerce_payload(payload)
	if isinstance(payload, dict):
		if payload.get("aborted") is True:
			return True
		if payload.get("state") == "aborted":
			return True
	return False


def _coerce_payload(payload):
	if isinstance(payload, str):
		try:
			return json.loads(payload)
		except Exception:
			return {"text": payload}
	return payload


def _json_or_none(raw):
	if not raw:
		return None
	try:
		return json.loads(raw)
	except Exception:
		return raw


def _older_than(dt, seconds: int) -> bool:
	if not dt:
		return False
	cutoff = frappe.utils.add_to_date(None, seconds=-seconds)
	return frappe.utils.get_datetime(dt) < frappe.utils.get_datetime(cutoff)


def _expired(dt, now) -> bool:
	if not dt:
		return False
	return frappe.utils.get_datetime(dt) < frappe.utils.get_datetime(now)


def _reservation_stale(reservation_expires_at, deadline_s: int) -> bool:
	"""OARF-4: True iff a reservation was made more than ``deadline_s`` ago.
	``reserve_credit`` stamps ``reservation_expires_at = made_at + RESERVE_TTL_S``,
	so ``made_at`` is more than ``deadline_s`` in the past exactly when
	``reservation_expires_at < now + (RESERVE_TTL_S - deadline_s)``."""
	if not reservation_expires_at:
		return False
	cutoff = frappe.utils.add_to_date(None, seconds=(ts.RESERVE_TTL_S - deadline_s))
	return frappe.utils.get_datetime(reservation_expires_at) < frappe.utils.get_datetime(cutoff)


def _recovery_budget_exhausted(r: dict, now) -> bool:
	started = r.get("recovery_started_at")
	if not started:
		return False
	cutoff = frappe.utils.add_to_date(None, seconds=-RECOVERY_BUDGET_S)
	return frappe.utils.get_datetime(started) < frappe.utils.get_datetime(cutoff)


def _backoff_reconnect(attempt: int) -> None:
	"""Bounded backoff + reconnect attempt (D6 §6). Rolls back the failed txn, closes
	the old connection, sleeps (capped), and installs a fresh connection (it opens at
	the next query). Never spins: the caller counts consecutive failures and parks
	after DB_BACKOFF_ATTEMPTS.
	The reconnect keeps the hop's user by skipping the switch to Administrator, and ``run_pump_hop`` verifies it afterward.
	"""
	try:
		frappe.db.rollback()
	except Exception:
		pass
	# PF-1: frappe.connect() does not close the connection it replaces. Close it here,
	# so its session ends now - with any transaction a failed rollback left open, and
	# that transaction's locks - and not when the garbage collector frees it. Keep it
	# after the rollback: on a closed Database, rollback() would open a new connection.
	try:
		frappe.db.close()
	except Exception:
		pass
	_sleep(min(DB_BACKOFF_BASE_S * (2 ** (attempt - 1)), DB_BACKOFF_CAP_S))
	try:
		# PF-2: Keep the hop user. frappe.connect() defaults to Administrator. _restore_hop_user checks and restores it.
		frappe.connect(set_admin_as_user=False)
	except Exception:
		pass
	# Keep the reconnect's cache reset so v15 re-reads DocType metadata after schema changes.
	frappe.local.cache = {}


def _restore_hop_user(user: str, *, target: str) -> bool:
	"""Restore the hop user if needed. A partial set_user still fails closed."""
	got = None
	try:
		got = frappe.session.user
		if got == user:
			return True
		frappe.set_user(user)  # nosemgrep: frappe-setuser -- restores the job's own user (PF-2)
		ok = frappe.session.user == user
	except Exception:
		ok = False
	_telemetry("identity_restored" if ok else "identity_lost", target=target, expected=user, got=got)
	if not ok:
		try:
			# Defer the Error Log so its document hooks run outside this hop.
			frappe.log_error(
				title="pump.identity_lost",
				message=f"expected={user} got={got} after={getattr(frappe.session, 'user', None)} target={target}",
				defer_insert=True,
			)
		except Exception:
			pass
	return ok


_HOLD_SEEN_KEY = "jarvis:pump_hold_seen_at"


def _hold_seen_since(held: bool):
	"""When the watchdog first saw the current hold (a cache stamp, set on the first held
	look and cleared on the first unheld one). Now when the cache cannot tell, which
	only delays a cancel."""
	now = frappe.utils.now_datetime()
	try:
		cache = frappe.cache()
		if not held:
			cache.delete_value(_HOLD_SEEN_KEY)
			return now
		# expires=True: on v15 a cached miss would hide the stamp and restart the clock each look.
		seen = cache.get_value(_HOLD_SEEN_KEY, expires=True)
		if not seen:
			cache.set_value(_HOLD_SEEN_KEY, now.isoformat(), expires_in_sec=7 * 86400)
			return now
		return frappe.utils.get_datetime(seen)
	except Exception:
		return now


_AGE_OUT_REASON = "Waited too long in the queue and was cancelled. Please try again."
# No product name: a site may rename its assistant.
_HOLD_AGE_OUT_REASON = "Your assistant was being updated, so this message was not sent. Please send it again."
_STALLED_ERROR = "The response was interrupted and could not be recovered."


def _publish_cancelled(r: dict, reason: str) -> None:
	try:
		owner = frappe.db.get_value(CONV, r["conversation"], "owner")
		if owner:
			ts.publish_fenced(
				owner, "turn:cancelled", conversation_id=r["conversation"], run_id=r["run_id"], reason=reason
			)
	except Exception:
		pass


def _write_age_out_marker(conversation: str, reason: str = _AGE_OUT_REASON) -> None:
	"""Durable transcript row for a queue age-out (SUXI-4), the same marker the
	Phase-0 age-out writes (``admission._sweep_age_out``).

	``_publish_cancelled`` is a live event only: the client shows it as a toast, and
	only in a tab still holding that turn's queued chip. Without this row a reload
	(or another tab, or the phone) shows a message with no reply and no reason. The
	gap was hidden for a while by the orphan sweep (``stale_scan``), which wrote its
	"Run was never started" error over the still-queued turn; once the sweep stopped
	touching a seed that has a Turn, nothing wrote a row at all.

	The row is an assistant message with ``error`` set to the reason, appended at the
	end of the conversation. It is written for a hidden seed (a confirm continuation)
	too, where it is the only visible trace that the follow-up never ran.

	Call it only AFTER the cancel is committed. Best-effort: the marker helper logs
	and swallows its own failure, and the guard here covers the rest, so a failed
	write can neither undo the cancel nor stop the watchdog's pass over the shard."""
	try:
		from jarvis.chat import admission

		admission._write_cancel_marker(conversation, reason)
	except Exception:
		try:
			frappe.db.rollback()
			frappe.log_error(title="pump.watchdog age-out marker", message=frappe.get_traceback())
		except Exception:
			pass


def _telemetry(event: str, **fields) -> None:
	try:
		from jarvis.chat.latency import get_logger

		parts = " ".join(f"{k}={v}" for k, v in fields.items())
		get_logger().info("pump %s %s", event, parts)
	except Exception:
		pass


def _classify_error(err_text: str, exc=None) -> str:
	"""Preserve today's Message.error headline classification (SUX-11) for the
	pump's own error publishes (definite pre-ack rejection). `exc` is forwarded
	so a caller holding the raised AgentUnreachableError (e.g. a definite
	pre-ack rejection) classifies the same way turn_handler's own equivalent
	path does, rather than only ever guessing from `err_text` (#702 review)."""
	try:
		from jarvis.chat.turn_handler import _classify_error as _ce

		return _ce(err_text, exc)
	except Exception:
		return "internal"


def _dt_to_ms(dt) -> int:
	"""Datetime (or str) -> epoch milliseconds; 0 when absent/unparseable. Used to
	seed the C1 accept baseline from the turn's enqueued_at."""
	if not dt:
		return 0
	try:
		return int(frappe.utils.get_datetime(dt).timestamp() * 1000)
	except Exception:
		return 0


def _queue_wait_ms(run_id: str) -> int:
	"""C5 queue_wait_ms at PROMOTION (enqueued_at -> now): how long a turn waited
	`queued` before the pump reserved its credit. Measured at promote (before
	``dispatching_at`` exists), so it is now-based, not dispatching-based."""
	enq = frappe.db.get_value(TURN, run_id, "enqueued_at")
	if not enq:
		return 0
	try:
		delta = frappe.utils.now_datetime() - frappe.utils.get_datetime(enq)
		return max(0, int(delta.total_seconds() * 1000))
	except Exception:
		return 0


def _emit_stream_telemetry(rs: "_RunState") -> None:
	"""Best-effort C1/C3/C4 streaming series, emitted around a winning delta
	publish (observability only — never affects the CAS/commit). first_token_ms =
	accept -> first delta publish (C1); dwell proxy = dispatching_at ->
	first_event_at (C4); flush_gap_ms = inter-publish gap (C3)."""
	try:
		now_mono = _monotonic()
		if not rs.first_delta_done:
			rs.first_delta_done = True
			now_ms = int(time.time() * 1000)
			if rs.accept_ms:
				_telemetry("first_token_ms", run_id=rs.run_id, ms=max(0, now_ms - rs.accept_ms))
			# Stamp first_event_at once (dwell baseline) + emit the dispatch->first-event
			# dwell proxy from the durable timestamps.
			row = (
				frappe.db.get_value(TURN, rs.run_id, ["dispatching_at", "first_event_at"], as_dict=True) or {}
			)
			if not row.get("first_event_at"):
				try:
					frappe.db.set_value(
						TURN, rs.run_id, "first_event_at", frappe.utils.now(), update_modified=False
					)
				except Exception:
					pass
			if row.get("dispatching_at"):
				try:
					dwell = frappe.utils.now_datetime() - frappe.utils.get_datetime(row["dispatching_at"])
					_telemetry("dwell_ms", run_id=rs.run_id, ms=max(0, int(dwell.total_seconds() * 1000)))
				except Exception:
					pass
		elif rs.last_publish_mono:
			_telemetry(
				"flush_gap_ms", run_id=rs.run_id, ms=round((now_mono - rs.last_publish_mono) * 1000.0, 1)
			)
		rs.last_publish_mono = now_mono
	except Exception:
		pass
