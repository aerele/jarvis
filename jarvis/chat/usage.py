"""Real per-turn token-usage accounting for managed (gateway) chat.

The agent gateway's ``sessions.list`` rows carry per-session
``inputTokens`` / ``outputTokens`` that are **last-completed-run** numbers
(not cumulative), ``totalTokens`` (context size), and ``totalTokensFresh``
(validity marker). Accurate accounting therefore records a *delta at each
turn end* while the turn handler still holds the pooled gateway connection —
see ``jarvis.chat.turn_handler`` and the design at
``docs/superpowers/specs/2026-07-10-user-settings-usage-design.md``.

Three entry points:
  * ``get_or_create_user_settings(user)`` — race-safe lazy row creation with an
    explicit ``owner`` so the ``if_owner`` grant holds when an admin triggers it.
  * ``record_turn_usage(session_key, row, run_id=None, reply_chars=None)`` - atomic SQL increments
    on both the per-user ``Jarvis User Settings`` (month-rollover aware) and the
    cumulative ``Jarvis Chat Session`` fields, plus a best-effort per-turn
    ``Jarvis Turn Usage`` row (usage-dashboard Part A, task U1) carrying the
    session's role-profile fields, the resolved model, and a tool-call count.
    Never raises into the turn.
  * ``refresh_session_snapshots(rows)`` — the admin "sync from agent" sweep;
    refreshes per-session snapshot fields WITHOUT accumulating counters.
"""

from __future__ import annotations

import contextlib
import contextvars
import hashlib
import json
import math
import time
from datetime import datetime, timedelta

import frappe
from frappe.query_builder.functions import Coalesce

from jarvis.chat import pricing, token_accounting, txn
from jarvis.chat.gateway_ids import provider_from_gateway
from jarvis.chat.provider_capabilities import (
	canonical_provider,
	get_provider_capability,
	is_numbered_pool_api_provider,
)
from jarvis.chat.runtime_notices import is_runtime_notice

# The pool-mode "Auto" sentinel model id. turn_handler._session_model_for
# resets an unpinned BIFROST-fronted pool conversation's agent SESSION to the
# container's default, the pool route, so the gateway's sessions.list row
# reports this value as `model` for a turn Bifrost served - see
# record_turn_usage below for what that means for
# attribution. Imported (not hardcoded) so this module and turn_handler can't
# drift on what the sentinel is; re-exported here as a module-level constant
# so callers that only care about "is this the pool auto-routed bucket" don't
# need to import turn_handler themselves. turn_handler does NOT import this
# module at module level (only lazily, inside handle_chat_send), so this
# import doesn't introduce a cycle.
from jarvis.chat.turn_handler import POOL_VIRTUAL_MODEL

_AUXILIARY_CONTEXT: contextvars.ContextVar[dict | None] = contextvars.ContextVar(
	"jarvis_auxiliary_usage_context", default=None
)


@contextlib.contextmanager
def auxiliary_context(*, user: str = "", conversation: str = "", attribution_scope: str = ""):
	"""Bind verified initiating user / conversation / attribution scope for nested
	one-shot gateway helpers without altering their mockable call signatures."""
	prev = _AUXILIARY_CONTEXT.get()
	merged = {
		**(prev or {}),
		**({"user": user} if user else {}),
		**({"conversation": conversation} if conversation else {}),
		**({"attribution_scope": attribution_scope} if attribution_scope else {}),
	}
	token = _AUXILIARY_CONTEXT.set(merged)
	try:
		yield
	finally:
		_AUXILIARY_CONTEXT.reset(token)


USER_SETTINGS = "Jarvis User Settings"
CHAT_SESSION = "Jarvis Chat Session"
MODEL_USAGE = "Jarvis User Model Usage"
MODEL_USAGE_FIELD = "user_model_usage"
TURN_USAGE = "Jarvis Turn Usage"
CHAT_TURN = "Jarvis Chat Turn"
CHAT_MESSAGE = "Jarvis Chat Message"
TURN_USAGE_RETENTION_DAYS = 90
TURN_USAGE_PRUNE_BATCH = 2000
TURN_USAGE_PRUNE_MAX_SECONDS = 60


def current_month_key() -> str:
	"""The current usage bucket as ``"YYYY-MM"`` (site timezone, matching the
	``now_datetime()`` stamps used for ``last_usage_at``)."""
	return frappe.utils.now_datetime().strftime("%Y-%m")


# Windows the per-user token cap can apply to (``Jarvis User Settings.limit_period``).
# All time compares the cap with ``total_tokens`` counted from the last admin reset
# (``all_time_tokens_counted``); the rest with ``period_tokens``,
# a counter that restarts lazily when its ``period_key`` goes stale - same trick as
# the month buckets, no scheduler involved.
LIMIT_PERIOD_ALL_TIME = "All time"
LIMIT_PERIODS = (LIMIT_PERIOD_ALL_TIME, "Daily", "Weekly", "Monthly")


def current_period_key(period: str | None, now: datetime | None = None) -> str:
	"""Bucket key ``period_tokens`` accumulates into for ``period`` (site
	timezone, like ``current_month_key``). Weekly buckets start on Sunday 00:00,
	the Frappe scheduler's weekly boundary. Prefixed so a Daily key can never
	equal a Weekly one on a Sunday. All time (or unknown) has no bucket: ``""``."""
	now = now or frappe.utils.now_datetime()
	if period == "Daily":
		return "D:" + now.strftime("%Y-%m-%d")
	if period == "Weekly":
		sunday = now.date() - timedelta(days=(now.weekday() + 1) % 7)
		return "W:" + sunday.isoformat()
	if period == "Monthly":
		return "M:" + now.strftime("%Y-%m")
	return ""


PERIOD_FIELDS = ("limit_period", "period_key", "period_tokens")
# ``total_tokens`` as it stood at the last admin reset (0 = never reset).
RESET_FIELD = "total_tokens_at_reset"


def _has_settings_column(column: str) -> bool:
	try:
		return bool(frappe.db.has_column(USER_SETTINGS, column))
	except Exception:
		return False


def period_select_fields() -> list[str]:
	"""The window columns to add to a settings read, or ``[]`` while the app
	runs ahead of ``bench migrate`` (dev-server reload, a worker restarted
	early): selecting a column that is not there yet would 500 the panes and
	the gate, where the old all-time reading is the right fallback. Frappe
	caches the table's column list, so this is not a per-call DESCRIBE.
	``RESET_FIELD`` came later than the rest, so it is checked by itself."""
	fields = list(PERIOD_FIELDS) if _has_settings_column("limit_period") else []
	return [*fields, RESET_FIELD] if _has_settings_column(RESET_FIELD) else fields


def all_time_tokens_counted(total_tokens, total_tokens_at_reset) -> int:
	"""Tokens that count against an All-time cap: everything since the last admin
	reset, or since the start when there has been none."""
	return max(0, int(total_tokens or 0) - int(total_tokens_at_reset or 0))


def period_tokens_effective(limit_period: str | None, period_key: str | None, period_tokens) -> int:
	"""Tokens used in the CURRENT window. 0 for an All-time cap (it reads
	``total_tokens``) and for a stale key (the window restarts on the next
	send, so nothing counts against it now)."""
	expected = current_period_key(limit_period)
	if not expected or period_key != expected:
		return 0
	return int(period_tokens or 0)


def tenant_wide_per_model_tokens(month: str) -> list[dict]:
	"""Tenant-wide (ALL users, not just the caller) per-model token totals for
	``month``, one row per model: ``[{model, in_, out_}, ...]``.

	Deliberately no ``parent IN (...)`` / session-user filter (contrast
	``jarvis.chat.usage_push._per_model_totals``, which sums per named user for
	the admin rollup push): a bench site IS one tenant, and the direct-tenant
	cost figure (``jarvis.account._direct_llm_usage``) is a tenant-wide $/token
	total, not a per-user one."""
	return frappe.db.sql(
		"""
		SELECT model, SUM(month_input_tokens) AS in_, SUM(month_output_tokens) AS out_
		FROM `tabJarvis User Model Usage`
		WHERE parenttype = %(ptype)s AND parentfield = %(pfield)s AND month_key = %(month)s
		GROUP BY model
		""",
		{"ptype": USER_SETTINGS, "pfield": MODEL_USAGE_FIELD, "month": month},
		as_dict=True,
	)


def user_settings_name(user: str) -> str:
	"""The name of ``user``'s settings row, created if absent, without loading the whole
	document: callers that only write a field or two by name (``suggestions.store`` /
	``touch``) need nothing more. The create path is ``get_or_create_user_settings``'s
	own, race handling included."""
	return frappe.db.exists(USER_SETTINGS, {"user": user}) or get_or_create_user_settings(user).name


def get_or_create_user_settings(user: str):
	"""Return the ``Jarvis User Settings`` doc for ``user``, creating it if
	absent. Insert is ``ignore_permissions`` with an explicit ``owner=user`` so
	the ``if_owner`` permlevel-0 grant holds even when an admin (not the owner)
	triggered creation.

	The unit is ``exists() + insert() (+ the owner fix-up)`` as ONE thing inside
	``txn.replay_on_conflict``: a concurrent creator that commits between our
	``exists()`` and ``insert()`` can make the INSERT fail with the engine's 1020
	(a stale-snapshot write conflict, not the unique-key ``DuplicateEntryError``
	the ``except`` below expects) instead of landing cleanly or raising the
	duplicate. When replay is safe (nothing else written in this transaction yet)
	the rollback drops the stale snapshot and the rerun's own ``exists()`` finds
	the winner's row - no exception reaches the caller. When it is NOT safe (a
	caller already wrote earlier in this transaction, e.g. a finalize effect),
	``replay_on_conflict`` re-raises to that caller, which is correct: replaying
	just this insert here would publish it while the caller's own now-aborted
	write stays lost.

	The same race on a server without snapshot isolation is a ``DuplicateEntryError``
	(1062) on the unique ``user`` key; see the ``except`` below for how it is read."""
	# Decided once, before the first attempt, exactly as ``replay_on_conflict`` does.
	replay_safe = txn.replay_is_safe()
	attempts = []

	def unit():
		attempts.append(1)
		existing = frappe.db.exists(USER_SETTINGS, {"user": user})
		if existing:
			return frappe.get_doc(USER_SETTINGS, existing)
		try:
			doc = frappe.get_doc(
				{
					"doctype": USER_SETTINGS,
					"user": user,
					"owner": user,
				}
			)
			doc.insert(ignore_permissions=True)
			# Frappe stamps ``owner`` from the session user at insert; force it back
			# to the settings owner so ``if_owner`` holds after an admin-triggered
			# create. update_modified=False keeps the audit stamp meaningful.
			if frappe.db.get_value(USER_SETTINGS, doc.name, "owner") != user:
				frappe.db.set_value(USER_SETTINGS, doc.name, "owner", user, update_modified=False)
			return frappe.get_doc(USER_SETTINGS, doc.name)
		except frappe.DuplicateEntryError:
			# A racing turn/request created the row between our exists() and insert,
			# and the unique constraint on ``user`` (the field:user autoname) caught
			# it as an ordinary duplicate (the 1020 case above is the same race on a
			# server with snapshot isolation). The unique check sees the committed
			# row, but a plain read stays on this transaction's snapshot, taken
			# before the winner committed, and finds nothing ("not found").
			#
			# Common path: nothing else is in this transaction, so hand the duplicate
			# to ``replay_on_conflict`` (``also`` below). It rolls back and reruns the
			# unit on a fresh snapshot, whose exists() finds the winner. No lock taken.
			if replay_safe and len(attempts) == 1:
				raise
			# The caller already wrote in this transaction (feedback, greeting, usage,
			# payment calendar preferences can be mid-transaction), so a rollback would
			# lose its work. Read the winner's row with a locking read instead, which
			# sees the latest commit. Cost: an exclusive lock on the caller's own
			# settings row (primary key and ``user`` index) until the caller commits;
			# plain reads do not wait on it. Accepted risk: the failed duplicate INSERT
			# leaves a shared lock on that index record, so two simultaneous losers on
			# this path can both ask to upgrade it and one gets a deadlock (1213),
			# which ``replay_on_conflict`` re-raises here (replay is not safe). That is
			# no worse than the "not found" it replaces. ``get_doc`` has no shared
			# locking mode, and a plain read after it would hit the old snapshot.
			name = frappe.db.get_value(USER_SETTINGS, {"user": user}, "name", for_update=True)
			return frappe.get_doc(USER_SETTINGS, name or user, for_update=True)

	return txn.replay_on_conflict(
		unit, label="usage.get_or_create_user_settings", also=(frappe.DuplicateEntryError,)
	)


def fetch_fresh_session_row(sess, session_key: str, attempts: int = 3, delay_s: float = 1.5) -> dict | None:
	"""Poll the gateway's ``sessions.list`` (via the already-checked-out ``sess``)
	for a FRESH row for ``session_key``, retrying up to ``attempts`` times.

	Live-reproduced gap: a session's FIRST completed run can still read back
	``totalTokensFresh=False`` (or null token fields) at the exact moment the
	turn handler checks, and since snapshots overwrite rather than accumulate,
	that turn's usage is then lost forever — not just delayed. Retrying a
	bounded number of times inside the same checkout closes that window
	without holding the pooled connection indefinitely.

	jarvis#1170: a SECOND, narrower gap on the same row — a session pinned to
	a model that has never run a turn in THIS container before can go fresh
	(``totalTokensFresh``, real ``inputTokens``/``outputTokens``) before the
	gateway has resolved that model's ``contextTokens`` (its context-window
	capacity) into the row. Verified live on the agent runtime (2026.9.2): a freshly
	pinned session's row read ``contextTokens: null`` right after its first
	completed turn, while OTHER sessions already using that same model in the
	same container read ``272000`` — the value arrives late, not never, and a
	later turn on the SAME session does pick it up (there is no separate
	catalog RPC needed). So freshness alone no longer ends the poll: once the
	row is fresh, keep retrying (same attempts/delay budget) until it also
	carries a capacity, falling back to the last fresh row when the budget
	runs out.

	Returns the first row that is both fresh (non-null ``inputTokens`` or
	``outputTokens``) AND carries a capacity, when the budget allows it.
	If no attempt ever produces a fresh row, returns the LAST row seen anyway
	(``record_turn_usage``'s own freshness gate will just no-op it, same as
	before this retry existed) and logs once so the miss is visible instead of
	silently dropped. If the row went fresh but capacity never arrived within
	the budget, returns the last FRESH row (so the real usage still gets
	recorded) and logs a warning, not an error - the ring is hidden for this
	one reply and self-heals on the session's next turn.
	"""
	row: dict | None = None
	last_fresh_row: dict | None = None
	for attempt in range(attempts):
		rows = sess.list_sessions()
		row = next((r for r in rows if r.get("key") == session_key), None)
		fresh = bool(
			row
			and row.get("totalTokensFresh")
			and (row.get("inputTokens") is not None or row.get("outputTokens") is not None)
		)
		if fresh:
			last_fresh_row = row
			if int(row.get("contextTokens") or 0) > 0:
				return row
		if attempt < attempts - 1:
			time.sleep(delay_s)
	if last_fresh_row is not None:
		frappe.logger().warning(
			"jarvis usage: fresh row missing context capacity (ring hidden this turn, "
			f"self-heals on next turn): session_key={session_key!r} row={last_fresh_row!r}"
		)
		return last_fresh_row
	frappe.log_error(
		title="jarvis usage: session row never went fresh (turn usage lost)",
		message=f"session_key={session_key!r} last row={row!r}",
	)
	return row


# CDX-6: record_turn_usage's explicit outcome, so the finalize usage effect can
# tell an ACTUAL record (commit the guard) from a transient no-data read (roll the
# guard back and retry) — the naked None-return silently marked usage recorded when
# nothing was persisted, undercounting the soft cap forever.
USAGE_RECORDED = "recorded"  # a real token delta was accrued (committed)
USAGE_VALID_ZERO = "valid_zero"  # a fresh row that legitimately reports no usage
USAGE_RETRY = "retry"  # stale/missing/no-fresh data — do NOT mark recorded, retry


def resolved_model_identity(row: dict | None) -> tuple[str, str]:
	"""``(model, provider)`` the gateway attributes to this session's LAST
	COMPLETED run, read off a ``sessions.list`` row.

	This is the ONE place the wire names are decoded, so the per-model usage
	bucket below and the per-message attribution stamped by
	``finalize._stamp_reply_model`` (jarvis#560) can never disagree about which
	model a turn is charged to and which model the transcript credits.

	Wire shape, verified against the shipped bundle of
	gateway image version 2026.6.8 (``buildGatewaySessionRow``): the row
	carries ``model`` + ``modelProvider``, resolved as the session's SELECTED
	override when it has one, else the RUNTIME identity persisted on the session
	entry after the run (``entry.model`` / ``entry.modelProvider``). The runtime
	half is why an unpinned conversation reports the model that actually answered
	rather than the chain's primary: the agent only keeps its ``model.fallbacks``
	chain live for a session with no override (see
	``turn_handler._session_model_for``), and a failover rewrites the entry.

	No live event carries this. The terminal ``chat`` frame's projected message is
	built fresh as ``{role, content, timestamp}`` by BOTH live emitters
	(``emitChatFinal`` in ``dist/embedded-backend-*.js`` and
	``dist/server-chat-*.js``), and the lifecycle ``end``/``error`` frame carries
	only ``phase`` + terminal metadata - the runtime logs
	``model=... provider=...`` at agent end from ``lastAssistant``, but never puts
	it on the wire. So the durable session row is the earliest honest source, and
	reading it costs nothing extra: finalize already polls it for usage."""
	if not isinstance(row, dict):
		return "", ""
	# Runtime 2026.11: ``model`` / ``modelProvider`` are the SELECTED model (a pinned conversation's
	# override), also when that candidate failed and the gateway fell back to another member. While a
	# fallback is active the row carries who really answers in ``activeModel`` (the model id) and
	# ``activeModelProvider`` (verified in the 2026.11.7 session-row builder; absent on older runtimes,
	# on a run the selected model answered, and once a recovered model's notice is cleared). The
	# transcript and the usage bucket must name the model that answered, never the one that was asked.
	# Best source: the transcript entry of the run's own final answer (``answeredModel`` /
	# ``answeredModelProvider``, laid over the row by ``with_run_identity``). Live 2026-11-25: the
	# session row names the SELECTED model after the run (``activeModel`` is gone by then), while each
	# assistant transcript entry carries the ``model`` / ``provider`` that really produced it.
	answered = row.get("answeredModel")
	answered_provider = row.get("answeredModelProvider")
	if isinstance(answered, str) and answered.strip() and isinstance(answered_provider, str):
		if answered_provider.strip():
			return answered.strip(), provider_from_gateway(answered_provider.strip())
	active_model = row.get("activeModel")
	active_provider = row.get("activeModelProvider")
	if isinstance(active_model, str) and active_model.strip() and isinstance(active_provider, str):
		if active_provider.strip():
			return active_model.strip(), provider_from_gateway(active_provider.strip())
	# The gateway names a few providers differently on agent runtime 2026.11 (moonshot_api);
	# the rest of the app, and admin, know the plain id.
	return (row.get("model") or "").strip(), provider_from_gateway((row.get("modelProvider") or "").strip())


def _context_capacity_and_pct(row: dict | None, used_tokens: int) -> tuple[int, float]:
	"""``(context_capacity, context_pct)`` from a ``sessions.list`` row.

	``contextTokens`` is the model's context-WINDOW CAPACITY (verified live,
	2026-09-04: 200000), distinct from ``totalTokens`` (context tokens actually
	USED, already read as ``context_tokens`` by every caller here). ``pct`` is
	``100 * used_tokens / capacity`` rounded to 1 decimal, or ``0`` when the row
	never reported a capacity (``contextTokens`` missing/zero)."""
	capacity = int((row or {}).get("contextTokens") or 0)
	if capacity <= 0:
		return 0, 0.0
	return capacity, round(100 * used_tokens / capacity, 1)


def budget_fields_from_row(row: dict | None) -> tuple[str, int, int]:
	"""``(budget_route, reserve_tokens, compaction_count)`` from a sessions row.

	``contextBudgetStatus`` is an OBJECT on the runtime row (pre-prompt
	estimate; ``route`` is one of fits / compact_only /
	truncate_tool_results_only / compact_then_truncate). Absent or malformed
	values read as empty/zero so a missing field never breaks a turn."""
	row = row or {}
	status = row.get("contextBudgetStatus")
	if not isinstance(status, dict):
		status = {}
	route = str(status.get("route") or "")[:40]
	try:
		reserve = int(status.get("reserveTokens") or 0)
	except (TypeError, ValueError):
		reserve = 0
	try:
		count = int(row.get("compactionCheckpointCount") or 0)
	except (TypeError, ValueError):
		count = 0
	return route, max(reserve, 0), max(count, 0)


def _write_budget_fields(session_key: str, row: dict | None) -> None:
	"""UPDATE the budget snapshot columns. Same no-commit contract as
	``_refresh_session_context_snapshot``. ``compaction_count`` only moves
	forward (the row is authoritative when it reports one).

	Compaction amendment (context-meter task 4): the runtime CLEARS
	``contextBudgetStatus`` on a compaction turn, so a row with no status is
	not "route/reserve are now empty" - it is "this row didn't report a
	budget this time". Blanking ``budget_route``/``reserve_tokens`` on such a
	row would erase a good reserve right after a compaction, so when the
	status is absent this only advances ``compaction_count`` and leaves the
	other two columns untouched. A row that DOES carry a status still writes
	all three, same as before."""
	route, reserve, count = budget_fields_from_row(row)
	if not isinstance((row or {}).get("contextBudgetStatus"), dict):
		frappe.db.sql(
			"""
			UPDATE `tabJarvis Chat Session`
			SET compaction_count = GREATEST(IFNULL(compaction_count, 0), %(count)s)
			WHERE session_key = %(session_key)s
			""",
			{"count": count, "session_key": session_key},
		)
		return
	frappe.db.sql(
		"""
		UPDATE `tabJarvis Chat Session`
		SET budget_route = %(route)s,
			reserve_tokens = %(reserve)s,
			compaction_count = GREATEST(IFNULL(compaction_count, 0), %(count)s)
		WHERE session_key = %(session_key)s
		""",
		{"route": route, "reserve": reserve, "count": count, "session_key": session_key},
	)


def _refresh_session_context_snapshot(
	session_key: str, context_tokens: int, context_capacity: int, context_pct: float
) -> None:
	"""Snapshot-only UPDATE (no token/run-count accrual) of a Chat Session's
	context fields - used on ``record_turn_usage``'s VALID_ZERO path, where
	there is no token delta to accrue but the row's context snapshot can
	still have moved.

	Mirrors ``refresh_session_snapshots``'s capacity guard: ``context_capacity``
	/ ``context_pct`` are only written when THIS row actually reported a
	capacity (``context_capacity > 0``) - a row that carries none must never
	clobber a previously known capacity with 0. Uncommitted, matching the
	VALID_ZERO/RETRY paths' no-commit contract (see ``record_turn_usage``'s
	docstring) - the caller's outer commit (RECORDED) or the finalize effect's
	own commit covers it."""
	session = frappe.qb.DocType(CHAT_SESSION)
	query = frappe.qb.update(session).set(session.last_total_tokens, context_tokens)
	if context_capacity > 0:
		query = query.set(session.context_capacity, context_capacity).set(session.context_pct, context_pct)
	(
		query.set(session.last_usage_at, frappe.utils.now_datetime())
		.where(session.session_key == session_key)
		.run()
	)


# Characters per token for the claude-cli output estimate. Rough on purpose: the real
# `result` totals never leave the agent process (jarvis-admin-v2#631).
_CHARS_PER_TOKEN = 4


def is_claude_cli_row(row: dict | None) -> bool:
	"""True when the gateway row says this reply ran through the ``claude-cli`` runtime,
	which saves a partial streamed usage (see ``record_turn_usage``). Primary marker is
	``agentRuntime.id`` (the only one ``sessions.list`` carries as of agent image 2026.9.3);
	``cliSessionIds`` / ``claudeCliSessionId`` are a fallback for rows that ever carry them.
	Never inferred from the model name: a Claude model can also run on another runtime."""
	if not isinstance(row, dict):
		return False
	runtime = row.get("agentRuntime")
	if isinstance(runtime, dict):
		runtime = runtime.get("id")
	if runtime == "claude-cli":
		return True
	cli_ids = row.get("cliSessionIds")
	return bool(row.get("claudeCliSessionId") or (isinstance(cli_ids, dict) and cli_ids.get("claude-cli")))


def reply_char_count(run_id: str | None) -> int | None:
	"""Character length of the reply text of the turn named ``run_id``, or ``None`` when it
	cannot be read (no run, no assistant message, or any lookup failure). Never raises:
	it feeds ``record_turn_usage``'s optional output estimate, which must not be able to
	break usage accounting. Two ``get_value`` reads, so the caller runs it BEFORE the
	guard/write unit, not inside the commit window."""
	if not run_id:
		return None
	try:
		message = frappe.db.get_value(CHAT_TURN, run_id, "assistant_message")
		if not message:
			return None
		content = frappe.db.get_value(CHAT_MESSAGE, message, "content")
		return len(content or "")
	except Exception:
		frappe.logger("jarvis.usage").warning(f"could not read reply length for {run_id}", exc_info=True)
		return None


def _estimated_output_tokens(row: dict, output_tokens: int, reply_chars: int | None) -> tuple[int, bool]:
	"""``(output_tokens, estimated)`` for one turn.

	The ``claude-cli`` agent runtime saves the LAST streamed assistant event's partial
	usage (output 1-8) and keeps the real ``result`` totals in memory only, so the row's
	``outputTokens`` badly undercounts a Claude-plan reply (jarvis-admin-v2#631). For such a
	row, with a reply length passed in, the output is ``max(row value, ceil(chars / 4))``
	and ``estimated`` is True only when the estimate won. Thinking tokens are not in the
	reply text, so this still undercounts them. Every other case returns the row value."""
	if reply_chars is None or not is_claude_cli_row(row):
		return output_tokens, False
	estimate = math.ceil(max(int(reply_chars), 0) / _CHARS_PER_TOKEN)
	if estimate > output_tokens:
		return estimate, True
	return output_tokens, False


_RUN_CACHE_TAIL_LIMIT = 100


def _run_seq_window(run_id: str | None) -> tuple[int, int | None] | None:
	"""(min_seq, max_seq) of the run's slice of the gateway transcript, or None when it
	cannot be bounded. Same fence turn recovery uses: ``agent_seq_watermark`` is the
	transcript seq captured before the turn's chat.send, and the next turn's watermark
	closes the window. A zero watermark is the empty transcript on a chat's first turn;
	on any later turn it means "not stamped", so no guess."""
	if not run_id:
		return None
	from jarvis.chat.seq_watermark import wm_term
	from jarvis.chat.turn_recovery import _next_turn_watermark

	turn = frappe.db.get_value(CHAT_TURN, run_id, ["conversation", "assistant_message"], as_dict=True)
	if not turn or not turn.assistant_message:
		return None
	m = frappe.qb.DocType(CHAT_MESSAGE)
	rows = (
		frappe.qb.from_(m)
		.select(m.seq, wm_term(m).as_("wm"))
		.where(m.name == turn.assistant_message)
		.run(as_dict=True)
	)
	if not rows:
		return None
	wm, seq = int(rows[0]["wm"] or 0), rows[0]["seq"]
	if not wm and _has_earlier_reply(turn.conversation, seq):
		return None
	return wm, _next_turn_watermark(turn.conversation, seq)


def _has_earlier_reply(conversation: str, seq: int) -> bool:
	return bool(
		frappe.db.exists(CHAT_MESSAGE, {"conversation": conversation, "role": "assistant", "seq": ["<", seq]})
	)


def sum_run_cache(messages: list, min_seq: int, max_seq: int | None = None) -> dict | None:
	"""Sum ``cacheRead`` / ``cacheWrite`` over the assistant messages with transcript seq in
	(min_seq, max_seq]. A tool-calling turn is several model calls, one ``usage`` each.
	Messages without a ``usage`` dict are skipped. None when no message in the window
	carried either key (nothing reported)."""
	summary = sum_run_transcript_usage(messages, min_seq, max_seq)
	if not summary:
		return None
	if "cacheRead" not in summary and "cacheWrite" not in summary:
		return None
	out: dict[str, int] = {"cacheRead": 0, "cacheWrite": 0}
	if "cacheRead" in summary:
		out["cacheRead"] = int(summary["cacheRead"])
	if "cacheWrite" in summary:
		out["cacheWrite"] = int(summary["cacheWrite"])
	return out


def sum_run_transcript_usage(messages: list, min_seq: int, max_seq: int | None = None) -> dict | None:
	"""Sum cache, reasoning, and provider-cost usage metadata over authoritative assistant
	messages in ``(min_seq, max_seq]``.

	Preserves per-event reasoning inclusion semantics (included vs additional) so
	mixed-reasoning transcripts never double-count included reasoning or lose
	separately billed reasoning. Skips delivery mirrors and duplicate transcript entries.
	Never invents missing fields and never reads reasoning text."""
	from jarvis.chat.runtime_profile import get_profile

	meta_key = get_profile().message_metadata_key
	cache_read = 0
	cache_write = 0
	has_cache_read = False
	has_cache_write = False
	included_reasoning = 0
	additional_reasoning = 0
	has_reasoning = False
	saw_included = False
	saw_additional = False
	reasoning_ambiguous = False
	cost_total = None
	service_tiers: set[str] = set()
	cache_ttls: set[str] = set()
	seen_seqs: set[int] = set()
	seen_event_ids: set[str] = set()

	for m in messages or []:
		if not isinstance(m, dict) or (m.get("role") or "").lower() != "assistant":
			continue
		if _is_delivery_mirror(m):
			continue
		seq = _msg_seq(m, meta_key)
		if seq is None or seq <= min_seq or (max_seq is not None and seq > max_seq):
			continue
		if seq in seen_seqs:
			continue
		u = m.get("usage")
		if not isinstance(u, dict):
			continue
		if u.get("isCumulative") or u.get("cumulative"):
			continue
		ev_id = str(
			m.get("id") or m.get("messageId") or m.get("responseId") or u.get("requestId") or ""
		).strip()
		if ev_id:
			if ev_id in seen_event_ids:
				continue
			seen_event_ids.add(ev_id)
		seen_seqs.add(seq)

		cr = _token_count(u.get("cacheRead"))
		if cr is not None:
			cache_read += cr
			has_cache_read = True
		cw = _token_count(u.get("cacheWrite"))
		if cw is not None:
			cache_write += cw
			has_cache_write = True

		rt, r_inc, r_inc_tok, r_add_tok, r_invalid = token_accounting._extract_reasoning_details(u)
		if not r_invalid and rt is not None:
			has_reasoning = True
			if r_inc_tok is not None and r_add_tok is not None:
				included_reasoning += int(r_inc_tok)
				additional_reasoning += int(r_add_tok)
				if r_inc_tok > 0 or r_inc is True:
					saw_included = True
				if r_add_tok > 0 or r_inc is False:
					saw_additional = True
				if r_inc is None and r_inc_tok == 0 and r_add_tok == 0:
					reasoning_ambiguous = True
			elif r_inc is False:
				additional_reasoning += rt
				saw_additional = True
			elif r_inc is True:
				included_reasoning += rt
				saw_included = True
			else:
				reasoning_ambiguous = True

		ev_provider = str(m.get("provider") or u.get("provider") or "").strip()
		pc = token_accounting.extract_provider_cost_usd(u, provider=ev_provider)
		if pc is not None:
			cost_total = pc if cost_total is None else (cost_total + pc)

		st = str(u.get("serviceTier") or u.get("service_tier") or "").strip()[:32]
		if st:
			service_tiers.add(st)
		cttl = str(u.get("cacheTtl") or u.get("cache_ttl") or "").strip()[:16]
		if cttl:
			cache_ttls.add(cttl)

	if not (
		has_cache_read
		or has_cache_write
		or has_reasoning
		or cost_total is not None
		or service_tiers
		or cache_ttls
	):
		return None

	out: dict = {}
	if has_cache_read:
		out["cacheRead"] = cache_read
	if has_cache_write:
		out["cacheWrite"] = cache_write
	if has_reasoning:
		total_reasoning = included_reasoning + additional_reasoning
		out["reasoningTokens"] = total_reasoning
		if not reasoning_ambiguous:
			out["includedReasoningTokens"] = included_reasoning
			out["additionalReasoningTokens"] = additional_reasoning
		if reasoning_ambiguous or (saw_included and saw_additional):
			out["reasoningIncludedInOutput"] = None
		elif saw_additional:
			out["reasoningIncludedInOutput"] = False
		else:
			out["reasoningIncludedInOutput"] = True
	if cost_total is not None:
		out["costUsd"] = str(cost_total)
	if len(service_tiers) == 1:
		out["serviceTier"] = next(iter(service_tiers))
	if len(cache_ttls) == 1:
		out["cacheTtl"] = next(iter(cache_ttls))
	return out


def _message_text(message: dict) -> str:
	"""The joined text blocks of one transcript message ("" when it has none)."""
	c = message.get("content")
	if isinstance(c, str):
		return c
	if isinstance(c, list):
		return "\n".join(
			b["text"]
			for b in c
			if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)
		)
	return ""


def _is_delivery_mirror(message: dict) -> bool:
	"""The runtime's own transcript copy of a delivered reply (model ``delivery-mirror``, and a
	truthy ``<prefix>DeliveryMirror`` flag): not a model answer."""
	return bool(
		any(k.endswith("DeliveryMirror") and v for k, v in message.items())
		or (message.get("model") or "") == "delivery-mirror"
		or is_runtime_notice(_message_text(message))
	)


def run_answering_identity(messages: list, min_seq: int, max_seq: int | None = None) -> dict | None:
	"""``{"answeredModel", "answeredModelProvider"}`` of the LAST real assistant message with
	transcript seq in (min_seq, max_seq]: the model that produced this run's final answer, also
	when a fallback member answered a turn that asked for another (tool-calling turns are several
	model calls; the last one is the reply). None when no such message names both."""
	from jarvis.chat.runtime_profile import get_profile

	meta_key = get_profile().message_metadata_key
	found = None
	for m in messages or []:
		if not isinstance(m, dict) or (m.get("role") or "").lower() != "assistant":
			continue
		seq = _msg_seq(m, meta_key)
		if seq is None or seq <= min_seq or (max_seq is not None and seq > max_seq):
			continue
		if _is_delivery_mirror(m):
			continue
		model, provider = m.get("model"), m.get("provider")
		if isinstance(model, str) and model.strip() and isinstance(provider, str) and provider.strip():
			found = {"answeredModel": model.strip(), "answeredModelProvider": provider.strip()}
			text = _message_text(m).strip()
			if text:
				found["answerText"] = text  # the real reply, for a final frame that carried a notice
	return found


def with_run_identity(row: dict | None, identity: dict | None) -> dict | None:
	"""``row`` with the run's answering model laid over it; the row itself when there is none."""
	if not row or not identity:
		return row
	return {**row, **identity}


def fetch_run_transcript(sess, session_key: str, run_id: str | None) -> tuple[dict | None, dict | None]:
	"""``(transcript_usage, identity)`` for this run from ONE transcript-tail read: the summed
	cache/reasoning/provider-cost usage (``sum_run_transcript_usage``) and the answering model
	(``run_answering_identity``). Same bounds and best-effort contract as ``fetch_run_cache``:
	``(None, None)`` when the run cannot be bounded or the tail is cut."""
	try:
		window = _run_seq_window(run_id)
		if not window:
			return None, None
		min_seq, max_seq = window
		messages = sess.get_session_messages(session_key, limit=_RUN_CACHE_TAIL_LIMIT)
		if len(messages) >= _RUN_CACHE_TAIL_LIMIT and _tail_starts_after(messages, min_seq):
			return None, None
		return (
			sum_run_transcript_usage(messages, min_seq, max_seq),
			run_answering_identity(messages, min_seq, max_seq),
		)
	except Exception as e:
		if txn.is_write_conflict(e):
			raise
		frappe.logger("jarvis.usage").warning("run transcript read failed for %s", session_key, exc_info=True)
		return None, None


def fetch_run_cache(sess, session_key: str, run_id: str | None) -> dict | None:
	"""This run's summed cache usage from the transcript tail (``sessions.get``), via the
	already-checked-out ``sess``; ``{"cacheRead", "cacheWrite"}`` or None. Best-effort:
	any failure, an unbounded run, or a tail too short to reach the run's start returns
	None so the caller keeps the ``sessions.list`` values."""
	try:
		window = _run_seq_window(run_id)
		if not window:
			return None
		min_seq, max_seq = window
		messages = sess.get_session_messages(session_key, limit=_RUN_CACHE_TAIL_LIMIT)
		if len(messages) >= _RUN_CACHE_TAIL_LIMIT and _tail_starts_after(messages, min_seq):
			return None  # truncated: a partial sum would be a wrong number
		return sum_run_cache(messages, min_seq, max_seq)
	except Exception as e:
		if txn.is_write_conflict(e):
			raise
		# Best-effort and per turn: a log line, not an Error Log row on every finalize.
		frappe.logger("jarvis.usage").warning("run cache read failed for %s", session_key, exc_info=True)
		return None


def _tail_starts_after(messages: list, min_seq: int) -> bool:
	"""The tail begins after the run's first message, so a sum would be partial. Messages
	without a seq cannot place the tail; with none at all, assume it is cut."""
	from jarvis.chat.runtime_profile import get_profile

	meta_key = get_profile().message_metadata_key
	seqs = [s for s in (_msg_seq(m, meta_key) for m in messages) if s is not None]
	return not seqs or min(seqs) > min_seq + 1


def _msg_seq(message: dict | None, meta_key: str) -> int | None:
	"""The gateway transcript seq of one message, or None when absent or not a number."""
	seq = ((message or {}).get(meta_key) or {}).get("seq")
	return _token_count(seq) or None


def _token_count(value) -> int | None:
	"""A non-negative integer count, or None for a missing, negative, boolean, or malformed value."""
	return token_accounting.valid_token_count(value)


def with_run_cache(row: dict | None, cache: dict | None) -> dict | None:
	"""``row`` with the run's cache totals laid over its (absent) ``cacheRead`` /
	``cacheWrite``; the row itself when there are none."""
	if not row or not cache:
		return row
	return {**row, **cache}


def record_turn_usage(
	session_key: str, row: dict | None, run_id: str | None = None, reply_chars: int | None = None
) -> str:
	"""Record one completed turn's token delta from a ``sessions.list`` row.

	``row`` is the gateway row for THIS session (matched by ``key`` upstream).
	``inputTokens``/``outputTokens`` are last-run values, so the turn delta is
	their sum; ``totalTokens`` is the context size (snapshot only). A row with
	``totalTokensFresh`` false/missing, or null token fields, is do-not-record.

	``reply_chars`` is the reply text length finalize looked up before this call. Only a
	``claude-cli`` row uses it (output estimate, flagged on the Turn Usage row; see
	``_estimated_output_tokens``); ``None`` leaves every provider's numbers as the row says.

	``run_id`` (task U1, usage-dashboard Part A) is the ``Jarvis Chat Turn.name``
	finalize's usage effect calls this with, threaded through ONLY to attribute
	the best-effort ``Jarvis Turn Usage`` row and to seq-bound its tool-call
	count. Optional and defaulted to ``None`` so the standalone-caller contract
	(tests, and any future non-finalize caller) is unchanged: without it the row
	still gets written on the RECORDED/VALID_ZERO paths, just with
	``tool_calls=0`` and a blank ``run_id``.

	CDX-6 — returns an EXPLICIT outcome so a caller (finalize's usage effect) can
	distinguish a real accrual from a transient no-data read instead of treating a
	silent no-op as success:
	  * ``USAGE_RECORDED``   — a positive delta was accrued AND committed here.
	  * ``USAGE_VALID_ZERO`` — an ATTRIBUTED zero delta (a fresh row that legitimately
	                           reports no usage): nothing to record and retrying will not
	                           change that (mark done).
	  * ``USAGE_RETRY``      — stale / missing / not-fresh data, OR a fresh POSITIVE
	                           delta with no user mapping (unattributed real usage,
	                           CDX-6): the caller must NOT mark usage recorded; leave the
	                           effect pending to retry (force-done budget logs the loss).
	Commits internally ONLY on the ``USAGE_RECORDED`` path (the standalone-caller
	contract the usage tests rely on); the zero/retry paths do NOT commit, so a
	finalize caller can roll back an uncommitted guard on retry. Never raises, with one
	exception: a snapshot-isolation write conflict (``txn.is_write_conflict``) is
	re-raised, because it has already aborted the caller's whole transaction and only
	the caller can replay it (finalize's usage effect replays its guard + this call as
	one unit). Any other usage-accounting bug still must not break chat."""
	from jarvis.chat.collaboration import is_collaborative_session

	if is_collaborative_session(session_key):
		from jarvis.chat.collaboration_usage import record

		return record(session_key, row, run_id, reply_chars=reply_chars)
	return _record_turn_usage(session_key, row, run_id, reply_chars)


def _record_turn_usage(session_key, row, run_id=None, reply_chars=None):
	"""Legacy accrual body; shared callers must first win their bound usage claim."""
	try:
		# No fresh snapshot here, on purpose: this must not commit before its own commit
		# below, or the retry paths would commit finalize's uncommitted guard CAS and a
		# RETRY could never be rolled back (a permanently lost turn). finalize's usage
		# effect takes the fresh snapshot BEFORE its guard and replays guard + this call
		# as one unit (``_effect_usage``).
		if not row or not row.get("totalTokensFresh"):
			return USAGE_RETRY
		raw_in = row.get("inputTokens")
		raw_out = row.get("outputTokens")
		if raw_in is None and raw_out is None:
			return USAGE_RETRY
		_model, _raw_prov = resolved_model_identity(row)
		norm = token_accounting.normalize_usage_payload(
			row,
			provider=_raw_prov or None,
			cached_included_in_input=row.get("cacheReadIncludedInInput")
			if isinstance(row.get("cacheReadIncludedInInput"), bool)
			else None,
			estimated_output=False,
			source="gateway",
		)
		if norm.missing_usage or norm.inconsistent:
			return USAGE_RETRY
		input_tokens = int(norm.uncached_input_tokens or 0)
		output_tokens, output_estimated = _estimated_output_tokens(
			row, int(norm.output_tokens or 0), reply_chars
		)
		delta = input_tokens + output_tokens
		# CDX-review: ONE session fetch (user + profile_agent_id + profile_tier)
		# covers both branches below - the RECORDED path used to fetch only
		# `user` here and `_write_turn_usage_row` re-queried the same row for
		# the two profile fields; VALID_ZERO relied on that same internal
		# re-query. Widened + threaded through instead (review finding #3).
		session = (
			frappe.db.get_value(
				CHAT_SESSION,
				{"session_key": session_key},
				["user", "profile_agent_id", "profile_tier"],
				as_dict=True,
			)
			or {}
		)
		user = session.get("user") or ""
		context_tokens = int(row.get("totalTokens") or 0)
		context_capacity, context_pct = _context_capacity_and_pct(row, context_tokens)
		# A claude-cli row saved as 0/0 with a non-empty reply now has delta > 0 via the estimate and
		# RECORDs (or RETRYs without a user mapping); that is intended.
		if delta <= 0:
			# Task U1: attribution is still worth recording even though there is
			# no token delta - the turn happened and this is the only record of
			# WHO it happened for. Isolated; raises only a write conflict (see the docstring).
			_write_turn_usage_row(
				session_key,
				row,
				run_id,
				input_tokens,
				output_tokens,
				session,
				output_estimated,
				norm=norm,
			)
			# C1 review: a zero-delta turn is still a real turn - the session's
			# context snapshot (and, when this row reports one, its capacity)
			# can have moved even though no tokens were spent this turn. Same
			# no-commit contract as the rest of this branch (see docstring).
			_refresh_session_context_snapshot(session_key, context_tokens, context_capacity, context_pct)
			_write_budget_fields(session_key, row)
			return USAGE_VALID_ZERO

		if not user:
			# CDX-6: a FRESH POSITIVE token delta with no `Jarvis Chat Session` user
			# mapping is unattributed real usage, NOT legitimate zero — it must NOT be
			# permanently marked recorded. RETRY so the finalize effect leaves its guard
			# rolled back and re-attempts (the mapping may materialize on a later cycle);
			# the bounded force-done budget logs the undercount loudly if it never does.
			return USAGE_RETRY

		# Ensure the per-user row exists (in this same transaction) before the
		# atomic UPDATE targets it.
		us_doc = get_or_create_user_settings(user)

		now = frappe.utils.now_datetime()
		month = current_month_key()
		rec_period_key = current_period_key(getattr(us_doc, "limit_period", None), now) or "ALL"
		params = {
			"in": input_tokens,
			"out": output_tokens,
			"delta": delta,
			"ctx": context_tokens,
			"ctx_cap": context_capacity,
			"ctx_pct": context_pct,
			"month": month,
			"day_key": current_period_key("Daily", now),
			"week_key": current_period_key("Weekly", now),
			"month_period_key": current_period_key("Monthly", now),
			"now": now,
			"user": user,
			"session_key": session_key,
		}

		# Month rollover done inside SQL so the read-modify-write is atomic:
		# when usage_month already matches, add; otherwise reset the month
		# buckets to this delta. total_tokens is all-time and never resets.
		# The limit window (period_tokens) rolls the same way against the key
		# for THIS row's limit_period; assignments run left to right, so the
		# counter is updated before its key is overwritten.
		#
		# Wrapped alone in replay_on_conflict: get_or_create_user_settings just
		# above already resolves its OWN race, but this row can still have moved
		# again (another turn on the same user, another session) between that
		# call returning and this UPDATE running. The UPDATE is self-contained
		# (its CASE arms read the row's CURRENT state, not a value fetched
		# earlier), so a rollback-and-rerun after a lost race applies this
		# delta exactly once, never zero and never twice: on the first attempt
		# either the statement commits (done) or the engine aborts the whole
		# transaction before anything lands (rerun starts clean).
		def _accrue_settings():
			frappe.db.sql(
				"""
				UPDATE `tabJarvis User Settings`
				SET
					month_input_tokens = CASE WHEN usage_month = %(month)s
						THEN month_input_tokens + %(in)s ELSE %(in)s END,
					month_output_tokens = CASE WHEN usage_month = %(month)s
						THEN month_output_tokens + %(out)s ELSE %(out)s END,
					month_tokens = CASE WHEN usage_month = %(month)s
						THEN month_tokens + %(delta)s ELSE %(delta)s END,
					total_tokens = total_tokens + %(delta)s,
					usage_month = %(month)s,
					period_tokens = CASE
						WHEN CASE limit_period
							WHEN 'Daily' THEN %(day_key)s
							WHEN 'Weekly' THEN %(week_key)s
							WHEN 'Monthly' THEN %(month_period_key)s
							ELSE '' END = '' THEN 0
						WHEN period_key = CASE limit_period
							WHEN 'Daily' THEN %(day_key)s
							WHEN 'Weekly' THEN %(week_key)s
							WHEN 'Monthly' THEN %(month_period_key)s
							ELSE '' END THEN period_tokens + %(delta)s
						ELSE %(delta)s END,
					period_key = CASE limit_period
						WHEN 'Daily' THEN %(day_key)s
						WHEN 'Weekly' THEN %(week_key)s
						WHEN 'Monthly' THEN %(month_period_key)s
						ELSE '' END,
					last_usage_at = %(now)s,
					modified = %(now)s
				WHERE user = %(user)s
				""",
				params,
			)

		txn.replay_on_conflict(_accrue_settings, label="usage.record_turn_usage")
		frappe.db.sql(
			"""
			UPDATE `tabJarvis Chat Session`
			SET
				input_tokens = input_tokens + %(in)s,
				output_tokens = output_tokens + %(out)s,
				run_count = run_count + 1,
				last_total_tokens = %(ctx)s,
				context_capacity = %(ctx_cap)s,
				context_pct = %(ctx_pct)s,
				last_usage_at = %(now)s
			WHERE session_key = %(session_key)s
			""",
			params,
		)
		_write_budget_fields(session_key, row)
		# Per-model attribution (fleet spec §7): the gateway sessions row
		# carries whatever model the SESSION resolved to for this turn
		# (turn_handler._session_model_for). For a pinned model that's the
		# real model. For an unpinned BIFROST pool the session is reset to the
		# container's default, the pool route, whose model the gateway reports as
		# POOL_VIRTUAL_MODEL, so the turn lands in the sentinel bucket (a turn a
		# native API-key fallback answered reports that real model instead) -
		# Bifrost picks the actual per-request model server-side and that
		# choice never comes back to the bench. That's an intentionally
		# honest bucket ("pool auto-routed"), not a bug: those tenants get
		# true per-model data from Bifrost logs on the admin side. An
		# unpinned agent-DIRECT pool resets the session the same way (that is
		# what keeps the container's failover
		# chain live), so its row reports whatever the gateway attributes to
		# an unoverridden session - the resolved agent default, or the
		# fallback that actually ran. That is strictly more accurate than the
		# primary's id the bench used to guess, and if the gateway reports no
		# model for such a row the guard below simply records the aggregate.
		# Missing/blank model → aggregate only, no per-model row.
		#
		# Isolated in its OWN try/except: this call sits between the
		# aggregate UPDATEs above and the commit below. If it raises and is
		# left to the outer except, the function returns without committing
		# - losing the aggregate deltas that already executed in this same
		# transaction, which is worse than a missing per-model row. A bare
		# rollback here would be equally wrong (it would deterministically
		# discard the aggregate delta), so this just logs and continues,
		# letting the aggregate updates reach the commit below regardless of
		# what happened here.
		model, _provider = resolved_model_identity(row)
		if model:
			try:
				_upsert_model_usage(user, model, month, input_tokens, output_tokens, now)
			except Exception as e:
				# A write conflict has already aborted the WHOLE transaction (the aggregate
				# delta above included): logging and carrying on would commit nothing and
				# report RECORDED. Let it reach the caller's replay instead.
				if txn.is_write_conflict(e):
					raise
				frappe.log_error(
					title="jarvis usage: per-model write failed",
					message=frappe.get_traceback(),
				)
		# Task U1: the per-turn usage row, same isolation as the per-model
		# write just above - a failure here must not lose the aggregate delta
		# already applied in this transaction, so it only logs and continues.
		_write_turn_usage_row(
			session_key,
			row,
			run_id,
			input_tokens,
			output_tokens,
			session,
			output_estimated,
			norm=norm,
			recorded_period_key=rec_period_key,
		)
		frappe.db.commit()
		return USAGE_RECORDED
	except Exception as e:
		# A write conflict is re-raised, not turned into a RETRY: finalize's usage effect
		# replays its guard + this call as one unit from a fresh transaction.
		if txn.is_write_conflict(e):
			raise
		frappe.log_error(
			title="jarvis usage: record_turn_usage failed",
			message=frappe.get_traceback(),
		)
		# A partial write is possible; treat a hard failure as retriable so the
		# finalize usage effect leaves its guard rolled back and re-attempts.
		return USAGE_RETRY


def _tu_has_column(column: str) -> bool:
	try:
		return bool(frappe.db.has_column(TURN_USAGE, column))
	except Exception:
		return False


def _resolve_recorded_provider(model: str, raw_provider: str) -> str:
	norm = canonical_provider(raw_provider)
	if norm and norm != "other":
		return norm
	if not model or model == POOL_VIRTUAL_MODEL:
		return "pool" if model == POOL_VIRTUAL_MODEL else ""
	try:
		from jarvis.chat.provider_capabilities import settings_model_providers

		settings_providers, _ = settings_model_providers()
		if model in settings_providers:
			sp = canonical_provider(settings_providers[model])
			if sp != "other":
				return sp
	except Exception:
		pass
	return ""


_SUBSCRIPTION_WIRE_PROVIDERS: frozenset[str] = frozenset(
	{"anthropic_cli", "claude-cli", "openai-codex", "cliproxy-subs"}
)


def _normalize_auth_mode(raw) -> str:
	val = str(raw or "").strip().lower()
	if val == "api_key":
		return "api_key"
	if val in ("subscription", "oauth"):
		return "subscription"
	if val == "local":
		return "local"
	return ""


def _model_id_matches(configured: str, executed: str) -> bool:
	c = (configured or "").strip()
	e = (executed or "").strip()
	if not c or not e:
		return False
	if c == e:
		return True
	return c.rsplit("/", 1)[-1] == e.rsplit("/", 1)[-1]


def _resolve_execution_identity(
	row: dict | None,
	*,
	model: str = "",
	raw_provider: str = "",
	explicit_auth_mode: str = "",
) -> tuple[str, str]:
	"""Resolve ``(recorded_provider, recorded_auth_mode)`` from actual execution credentials.

	Precedence:
	1. Explicit caller / payload credential markers.
	2. Trusted provider-reported USD billing cost (API-key execution).
	3. Authoritative gateway runtime / wire provider markers (``claude-cli``,
	   ``anthropic_cli``, ``openai-codex``, ``cliproxy-subs``, or numbered pool
	   API-key lanes ``<provider>-<index>``).
	4. Structurally API-key-only providers.
	5. Active execution credentials configured in ``Jarvis Settings`` at execution
	   time (snapshotted immediately so later settings edits never alter history).
	"""
	raw_prov_clean = (raw_provider or "").strip()
	raw_prov_low = raw_prov_clean.lower()
	recorded_provider = _resolve_recorded_provider(model, raw_prov_clean)

	auth = _normalize_auth_mode(explicit_auth_mode)
	if auth:
		return recorded_provider, auth

	if isinstance(row, dict):
		for key in (
			"credentialType",
			"credential_type",
			"authMode",
			"auth_mode",
			"executionAuthMode",
			"execution_auth_mode",
		):
			auth = _normalize_auth_mode(row.get(key))
			if auth:
				return recorded_provider, auth

	if (
		isinstance(row, dict)
		and token_accounting.extract_provider_cost_usd(row, provider=recorded_provider or raw_prov_clean)
		is not None
	):
		return recorded_provider, "api_key"

	is_cli = is_claude_cli_row(row)
	if is_cli or raw_prov_low in ("anthropic_cli", "claude-cli"):
		return recorded_provider or "anthropic", "subscription"
	if raw_prov_low in ("openai-codex", "cliproxy-subs"):
		fallback_prov = "openai" if raw_prov_low == "openai-codex" else ""
		return recorded_provider or fallback_prov, "subscription"
	if is_numbered_pool_api_provider(raw_prov_clean):
		return recorded_provider, "api_key"

	eff_prov = canonical_provider(recorded_provider or raw_prov_clean)
	if eff_prov not in ("other", "pool", "openai_compat", "ollama", "vllm"):
		cap = get_provider_capability(eff_prov)
		if cap.supported_credential_types == ("api_key",):
			return recorded_provider or eff_prov, "api_key"

	try:
		settings = frappe.get_cached_doc("Jarvis Settings")
	except Exception:
		settings = None

	if settings is not None:
		try:
			from jarvis.jarvis.pool_serialize import (
				_credential_type,
				_enabled_models,
				_field,
				_fleet_sort_key,
				_subscription_upstream,
				accepts_any_model,
				normalize_provider,
			)

			enabled = sorted(_enabled_models(settings), key=_fleet_sort_key)
		except Exception:
			enabled = []

		if enabled:
			entries: list[tuple[str, str, str, object]] = []
			for m in enabled:
				cred = _normalize_auth_mode(_credential_type(m)) or "api_key"
				m_model = (_field(m, "model") or "").strip()
				if cred == "subscription":
					m_prov = canonical_provider(_subscription_upstream(m))
				else:
					m_prov = canonical_provider(normalize_provider(_field(m, "provider")))
				entries.append((m_prov, cred, m_model, m))

			# Bifrost proxy door ("openai_compat") can front either an openai_compat
			# API-key row OR proxy-backed subscription / API-key rows.
			if raw_prov_low == "openai_compat":
				compat_exact = [
					e for e in entries if e[0] == "openai_compat" and _model_id_matches(e[2], model)
				]
				if compat_exact:
					return recorded_provider or "openai_compat", compat_exact[0][1]
				door_exact = [e for e in entries if e[0] != "anthropic" and _model_id_matches(e[2], model)]
				if door_exact:
					chosen = door_exact[0]
					return (chosen[0] if chosen[0] != "other" else recorded_provider), chosen[1]

			if eff_prov != "other":
				prov_rows = [e for e in entries if e[0] == eff_prov]
				if prov_rows:
					exact = [e for e in prov_rows if _model_id_matches(e[2], model)]
					if exact:
						if eff_prov == "anthropic" and not is_cli:
							api_exact = [e for e in exact if e[1] == "api_key"]
							if api_exact:
								return recorded_provider, "api_key"
						return recorded_provider, exact[0][1]
					creds = {e[1] for e in prov_rows}
					if len(creds) == 1:
						return recorded_provider, next(iter(creds))
					# Unpinned catalog model when both subscription and api_key rows exist:
					# only api_key rows accept arbitrary catalog models.
					if any(accepts_any_model(e[3]) for e in prov_rows):
						return recorded_provider, "api_key"
			else:
				model_rows = [e for e in entries if _model_id_matches(e[2], model)]
				if model_rows:
					creds = {e[1] for e in model_rows}
					provs = {e[0] for e in model_rows if e[0] != "other"}
					if len(creds) == 1:
						out_prov = next(iter(provs)) if len(provs) == 1 else recorded_provider
						return out_prov, next(iter(creds))
				if len(entries) == 1:
					only = entries[0]
					out_prov = (
						only[0] if (only[0] != "other" and not recorded_provider) else recorded_provider
					)
					return out_prov, only[1]
		else:
			auth_mode = _normalize_auth_mode(getattr(settings, "llm_auth_mode", ""))
			llm_prov = canonical_provider(getattr(settings, "llm_provider", ""))
			if auth_mode == "subscription" and (eff_prov in ("other", llm_prov) or llm_prov == "other"):
				out_prov = recorded_provider or (llm_prov if llm_prov != "other" else "")
				return out_prov, "subscription"
			if auth_mode == "api_key" and (llm_prov != "other" or eff_prov != "other"):
				out_prov = recorded_provider or (llm_prov if llm_prov != "other" else "")
				return out_prov, "api_key"

	return recorded_provider, ""


def _snapshot_pricing_fields(
	model: str,
	recorded_provider: str,
	*,
	service_tier: str = "",
	cache_ttl: str = "",
	total_input_tokens: int = 0,
) -> dict:
	"""Build schema-guarded historical pricing snapshot fields using local catalog only."""
	out: dict = {}
	if not _tu_has_column("pricing_recorded"):
		return out
	rates = pricing.resolve_model_pricing(
		model,
		provider=recorded_provider or None,
		service_tier=service_tier,
		cache_ttl=cache_ttl,
		input_tokens=total_input_tokens,
	)
	if rates.is_priced and rates.source in ("catalog", "gateway", "custom", "free"):
		out["pricing_recorded"] = 1
		if _tu_has_column("price_source"):
			out["price_source"] = rates.source[:32]
		if _tu_has_column("price_currency"):
			out["price_currency"] = (rates.currency or "USD")[:12]
		if _tu_has_column("has_input_price"):
			out["has_input_price"] = 1 if rates.input_per_1m is not None else 0
		if _tu_has_column("input_price_per_1m") and rates.input_per_1m is not None:
			out["input_price_per_1m"] = float(rates.input_per_1m)
		if _tu_has_column("has_output_price"):
			out["has_output_price"] = 1 if rates.output_per_1m is not None else 0
		if _tu_has_column("output_price_per_1m") and rates.output_per_1m is not None:
			out["output_price_per_1m"] = float(rates.output_per_1m)
		if _tu_has_column("has_cache_read_price"):
			out["has_cache_read_price"] = 1 if rates.cache_read_per_1m is not None else 0
		if _tu_has_column("cache_read_price_per_1m") and rates.cache_read_per_1m is not None:
			out["cache_read_price_per_1m"] = float(rates.cache_read_per_1m)
		if _tu_has_column("has_cache_write_price"):
			out["has_cache_write_price"] = 1 if rates.cache_write_per_1m is not None else 0
		if _tu_has_column("cache_write_price_per_1m") and rates.cache_write_per_1m is not None:
			out["cache_write_price_per_1m"] = float(rates.cache_write_per_1m)
		if _tu_has_column("has_reasoning_price"):
			out["has_reasoning_price"] = 1 if rates.reasoning_per_1m is not None else 0
		if _tu_has_column("reasoning_price_per_1m") and rates.reasoning_per_1m is not None:
			out["reasoning_price_per_1m"] = float(rates.reasoning_per_1m)
		if _tu_has_column("long_context_applied"):
			out["long_context_applied"] = (
				1
				if (rates.long_context_threshold > 0 and total_input_tokens > rates.long_context_threshold)
				else 0
			)
		if _tu_has_column("service_tier_priced"):
			out["service_tier_priced"] = 0 if rates.service_tier_unpriced else 1
	else:
		out["pricing_recorded"] = 0
		if _tu_has_column("price_source"):
			out["price_source"] = "unpriced"
		if _tu_has_column("service_tier_priced"):
			out["service_tier_priced"] = 0 if rates.service_tier_unpriced else 1
	return out


def _reasoning_storage_fields(norm: token_accounting.NormalizedUsage) -> dict:
	"""Build schema-guarded reasoning columns preserving included vs additional split."""
	out: dict = {}
	if not norm.reasoning_reported:
		if _tu_has_column("reasoning_tokens"):
			out["reasoning_tokens"] = 0
		if _tu_has_column("additional_reasoning_tokens"):
			out["additional_reasoning_tokens"] = 0
		if _tu_has_column("reasoning_reported"):
			out["reasoning_reported"] = 0
		if _tu_has_column("reasoning_included_in_output"):
			out["reasoning_included_in_output"] = 1
		if _tu_has_column("reasoning_inclusion_mode"):
			out["reasoning_inclusion_mode"] = ""
		return out

	total_r = int(norm.reasoning_tokens or 0)
	inc_r = norm.included_reasoning_tokens
	add_r = norm.additional_reasoning_tokens
	r_inc = norm.reasoning_included_in_output

	if inc_r is not None and add_r is not None:
		add_val = int(add_r)
		if int(inc_r) > 0 and add_val > 0:
			mode = "mixed"
			r_inc_flag = 0
		elif add_val > 0:
			mode = "additional"
			r_inc_flag = 0
		elif r_inc is False:
			mode = "additional"
			r_inc_flag = 0
			add_val = total_r
		else:
			mode = "included"
			r_inc_flag = 1
	elif r_inc is None:
		mode = "ambiguous"
		r_inc_flag = 1
		add_val = 0
	elif r_inc is False:
		mode = "additional"
		r_inc_flag = 0
		add_val = total_r
	else:
		mode = "included"
		r_inc_flag = 1
		add_val = 0

	if _tu_has_column("reasoning_tokens"):
		out["reasoning_tokens"] = total_r
	if _tu_has_column("additional_reasoning_tokens"):
		out["additional_reasoning_tokens"] = add_val
	if _tu_has_column("reasoning_reported"):
		out["reasoning_reported"] = 1
	if _tu_has_column("reasoning_included_in_output"):
		out["reasoning_included_in_output"] = r_inc_flag
	if _tu_has_column("reasoning_inclusion_mode"):
		out["reasoning_inclusion_mode"] = mode
	return out


def _write_turn_usage_row(
	session_key: str,
	row: dict | None,
	run_id: str | None,
	tokens_in: int,
	tokens_out: int,
	session: dict,
	tokens_out_estimated: bool = False,
	*,
	norm: token_accounting.NormalizedUsage | None = None,
	recorded_period_key: str = "",
) -> None:
	"""Best-effort ``Jarvis Turn Usage`` row (task U1, usage-dashboard Part A, extended
	in Phase 3 with recorded provider, reasoning tokens, measurement status, and
	authoritative historical pricing snapshots).

	``session`` is the ``Jarvis Chat Session`` row (``user`` /
	``profile_agent_id`` / ``profile_tier``) the caller already fetched ONCE.
	May be ``{}`` when the session mapping is missing (blank-user attribution row).

	Wrapped end-to-end so a failure here cannot change ``record_turn_usage``'s
	returned outcome or raise into the turn (except write conflicts, which are
	re-raised for caller replay). Never makes external catalog network calls."""
	try:
		model, raw_provider = resolved_model_identity(row)
		recorded_provider, recorded_auth_mode = _resolve_execution_identity(
			row, model=model, raw_provider=raw_provider
		)
		if norm is None:
			norm = token_accounting.normalize_usage_payload(
				row,
				provider=recorded_provider or raw_provider or None,
				cached_included_in_input=row.get("cacheReadIncludedInInput")
				if isinstance(row, dict) and isinstance(row.get("cacheReadIncludedInInput"), bool)
				else None,
				estimated_output=tokens_out_estimated,
				source="gateway",
			)
		cache_reported = bool(norm.cache_reported)
		cache_read = int(norm.cache_read_tokens or 0) if cache_reported else 0
		cache_write = int(norm.cache_write_tokens or 0) if cache_reported else 0
		t_in = int(tokens_in or 0)
		t_out = int(tokens_out or 0)
		row_user = session.get("user") or ""

		fields = {
			"run_id": run_id or "",
			"session_key": session_key,
			"user": row_user,
			"profile_agent_id": session.get("profile_agent_id") or "",
			"profile_tier": session.get("profile_tier") or "full",
			"model": model,
			"tokens_in": t_in,
			"tokens_out": t_out,
			"tokens_out_estimated": 1 if tokens_out_estimated else 0,
			"cache_read": cache_read,
			"cache_write": cache_write,
			"cache_reported": 1 if cache_reported else 0,
			"tool_calls": _turn_tool_call_count(run_id),
			"day": frappe.utils.today(),
		}

		if _tu_has_column("usage_kind"):
			fields["usage_kind"] = "interactive" if row_user else "unattributed"
		if _tu_has_column("attribution_scope"):
			fields["attribution_scope"] = "user" if row_user else "unattributed"
		if recorded_period_key and _tu_has_column("recorded_period_key"):
			fields["recorded_period_key"] = recorded_period_key[:32]
		if _tu_has_column("recorded_provider"):
			fields["recorded_provider"] = recorded_provider[:140]
		if _tu_has_column("recorded_auth_mode"):
			fields["recorded_auth_mode"] = recorded_auth_mode[:32]

		fields.update(_reasoning_storage_fields(norm))

		service_tier = norm.service_tier[:32]
		if _tu_has_column("service_tier"):
			fields["service_tier"] = service_tier

		cache_ttl = norm.cache_ttl[:16]
		if _tu_has_column("cache_ttl"):
			fields["cache_ttl"] = cache_ttl

		if _tu_has_column("measurement_status"):
			if tokens_out_estimated:
				m_status = "estimated_output"
			elif norm.missing_usage:
				m_status = "invalid" if norm.inconsistent else "missing"
			elif norm.measurement_status in ("partial", "inconsistent"):
				m_status = norm.measurement_status
			elif t_in == 0 and t_out == 0:
				m_status = (
					"cache_only" if (cache_reported and (cache_read > 0 or cache_write > 0)) else "valid_zero"
				)
			else:
				m_status = "complete"
			fields["measurement_status"] = m_status

		provider_cost = token_accounting.extract_provider_cost_usd(
			row, provider=recorded_provider or raw_provider
		)
		if _tu_has_column("provider_cost_reported"):
			fields["provider_cost_reported"] = 1 if provider_cost is not None else 0
		if _tu_has_column("provider_cost_usd") and provider_cost is not None:
			fields["provider_cost_usd"] = float(provider_cost)

		if recorded_auth_mode in ("subscription", "local"):
			if _tu_has_column("pricing_recorded"):
				fields["pricing_recorded"] = 0
			if _tu_has_column("price_source"):
				fields["price_source"] = "unpriced"
		else:
			fields.update(
				_snapshot_pricing_fields(
					model,
					recorded_provider,
					service_tier=service_tier,
					cache_ttl=cache_ttl,
					total_input_tokens=t_in + cache_read + cache_write,
				)
			)

		_insert_turn_usage_row(fields)
	except Exception as e:
		# Same as the per-model write: a write conflict aborted the whole transaction,
		# so it must reach the caller's replay, not be logged as a lost row.
		if txn.is_write_conflict(e):
			raise
		frappe.log_error(
			title="jarvis usage: turn usage row write failed",
			message=frappe.get_traceback(),
		)


def _is_authoritative_reconcile_source(row: dict, *, authoritative: bool = False) -> bool:
	"""True only when ``row`` carries authoritative final usage rather than a partial
	streaming / ``claude-cli`` session snapshot."""
	if authoritative or row.get("usageAuthoritative") is True or row.get("outputAuthoritative") is True:
		return True
	usage_src = str(row.get("usageSource") or row.get("usage_source") or "").strip().lower()
	if usage_src in ("result", "final", "provider", "authoritative", "transcript_result"):
		return True
	if is_claude_cli_row(row):
		return False
	return True


def reconcile_estimated_turn_usage(
	run_id: str,
	row: dict | None,
	*,
	authoritative: bool = False,
	commit: bool | None = None,
) -> str:
	"""Idempotently replace an estimated ``claude-cli`` turn usage record once
	authoritative provider usage arrives, adjusting lifetime, monthly,
	periodic-limit (using the original turn's period), per-model, and session
	counters strictly by the delta ``(actual - estimated)``.

	Never commits or triggers ``fresh_snapshot()`` inside a caller-owned
	transaction that already holds pending uncommitted writes."""
	if not isinstance(run_id, str) or not run_id.strip() or not isinstance(row, dict):
		return USAGE_RETRY
	run_id = run_id.strip()
	if not authoritative and not row.get("totalTokensFresh"):
		return USAGE_RETRY
	if row.get("hasActiveRun") is True:
		return USAGE_RETRY

	# Require explicit execution identity matching `run_id`, and reject conflicting run IDs.
	row_run_ids = [
		str(row.get(k)).strip()
		for k in ("lastRunId", "runId", "run_id")
		if isinstance(row.get(k), str) and row.get(k).strip()
	]
	if len(set(row_run_ids)) > 1:
		return USAGE_RETRY
	row_run_id = row_run_ids[0] if row_run_ids else ""
	if not row_run_id and not authoritative:
		return USAGE_RETRY
	if row_run_id and row_run_id != run_id:
		return USAGE_RETRY

	explicit_auth = _is_authoritative_reconcile_source(row, authoritative=authoritative)
	if not explicit_auth:
		return USAGE_RETRY

	_row_model, _raw_prov = resolved_model_identity(row)
	norm = token_accounting.normalize_usage_payload(
		row,
		provider=_raw_prov or None,
		cached_included_in_input=row.get("cacheReadIncludedInInput")
		if isinstance(row.get("cacheReadIncludedInInput"), bool)
		else None,
		estimated_output=False,
		authoritative=True if authoritative else None,
		source="gateway_reconcile",
	)
	if norm.missing_usage or norm.inconsistent:
		return USAGE_RETRY
	# Output MUST be explicitly reported and authoritative; missing output never becomes 0.
	if not norm.output_authoritative or norm.output_tokens is None:
		return USAGE_RETRY

	# Input must either be authoritative, or explicitly deferred to original recorded input
	# ONLY when output itself carries independent authoritative evidence.
	output_only_auth = bool(
		authoritative
		or row.get("outputAuthoritative") is True
		or row.get("usageAuthoritative") is True
		or str(row.get("usageSource") or row.get("usage_source") or "").strip().lower()
		in ("result", "final", "provider", "authoritative", "transcript_result")
	)
	if not norm.input_authoritative:
		if norm.input_reported or not output_only_auth:
			return USAGE_RETRY

	replay_safe = txn.replay_is_safe()
	should_commit = replay_safe and (txn.owns_transaction() if commit is None else commit)

	tu_fields = [
		"name",
		"user",
		"session_key",
		"model",
		"day",
		"creation",
		"tokens_in",
		"tokens_out",
		"tokens_out_estimated",
		"cache_read",
		"cache_write",
		"cache_reported",
	]
	for opt_col in (
		"recorded_provider",
		"recorded_auth_mode",
		"service_tier",
		"cache_ttl",
		"pricing_recorded",
		"recorded_period_key",
		"long_context_applied",
	):
		if _tu_has_column(opt_col):
			tu_fields.append(opt_col)

	def unit():
		tu = frappe.db.get_value(
			TURN_USAGE,
			{"run_id": run_id},
			tu_fields,
			as_dict=True,
			for_update=True,
		)
		if not tu:
			return USAGE_RETRY
		if not tu.tokens_out_estimated:
			return USAGE_VALID_ZERO

		# Validate session identity if provided on the incoming payload.
		row_session = str(row.get("key") or row.get("sessionKey") or row.get("session_key") or "").strip()
		if row_session and tu.session_key and row_session != tu.session_key:
			return USAGE_RETRY

		# Validate model/provider identity when both original and incoming carry metadata.
		tu_model = (tu.model or "").strip()
		if _row_model and tu_model:
			row_m_bare = _row_model.split("/", 1)[-1] if "/" in _row_model else _row_model
			tu_m_bare = tu_model.split("/", 1)[-1] if "/" in tu_model else tu_model
			if _row_model != tu_model and row_m_bare != tu_m_bare:
				return USAGE_RETRY

		eff_model = tu_model or _row_model
		row_rec_prov = _resolve_recorded_provider(eff_model, _raw_prov) if _raw_prov else ""
		tu_rec_prov = (tu.get("recorded_provider") or "").strip()
		if row_rec_prov and tu_rec_prov and row_rec_prov != tu_rec_prov:
			return USAGE_RETRY
		recorded_provider = tu_rec_prov or row_rec_prov or _resolve_recorded_provider(eff_model, "")

		actual_in = (
			int(norm.uncached_input_tokens)
			if norm.input_authoritative and norm.uncached_input_tokens is not None
			else int(tu.tokens_in or 0)
		)
		actual_out = int(norm.output_tokens)

		diff_in = actual_in - int(tu.tokens_in or 0)
		diff_out = actual_out - int(tu.tokens_out or 0)
		diff_total = diff_in + diff_out

		updates: dict = {
			"tokens_in": actual_in,
			"tokens_out": actual_out,
			"tokens_out_estimated": 0,
		}
		if _tu_has_column("measurement_status"):
			updates["measurement_status"] = "recovered"
		# A final measurement may supply just one side of the prompt cache.
		if norm.cache_read_tokens is not None:
			updates["cache_read"] = norm.cache_read_tokens
		if norm.cache_write_tokens is not None:
			updates["cache_write"] = norm.cache_write_tokens
		if norm.cache_reported:
			updates["cache_reported"] = 1
		if norm.reasoning_reported:
			updates.update(_reasoning_storage_fields(norm))

		eff_service_tier = norm.service_tier or (tu.get("service_tier") or "")
		if norm.service_tier and _tu_has_column("service_tier"):
			updates["service_tier"] = norm.service_tier[:32]
		eff_cache_ttl = norm.cache_ttl or (tu.get("cache_ttl") or "")
		if norm.cache_ttl and _tu_has_column("cache_ttl"):
			updates["cache_ttl"] = norm.cache_ttl[:16]

		if norm.provider_cost_reported and norm.provider_cost_usd is not None:
			if _tu_has_column("provider_cost_reported"):
				updates["provider_cost_reported"] = 1
			if _tu_has_column("provider_cost_usd"):
				updates["provider_cost_usd"] = float(norm.provider_cost_usd)
			if _tu_has_column("recorded_auth_mode"):
				updates["recorded_auth_mode"] = "api_key"
		elif _tu_has_column("recorded_auth_mode") and not (tu.get("recorded_auth_mode") or "").strip():
			_, rec_auth = _resolve_execution_identity(
				row, model=eff_model, raw_provider=_raw_prov or recorded_provider
			)
			if rec_auth:
				updates["recorded_auth_mode"] = rec_auth[:32]

		eff_cr = int(updates["cache_read"]) if "cache_read" in updates else int(tu.cache_read or 0)
		eff_cw = int(updates["cache_write"]) if "cache_write" in updates else int(tu.cache_write or 0)
		total_in_for_pricing = actual_in + eff_cr + eff_cw

		# The catalog only contains current rates. Keep the original snapshot for
		# audit, but stop using it if the corrected request has a different price.
		if tu.get("pricing_recorded"):
			original_input = int(tu.tokens_in or 0) + int(tu.cache_read or 0) + int(tu.cache_write or 0)
			changed = eff_service_tier != (tu.get("service_tier") or "") or eff_cache_ttl != (
				tu.get("cache_ttl") or ""
			)
			if original_input != total_in_for_pricing and not changed:
				rates = pricing.resolve_model_pricing(
					eff_model,
					provider=recorded_provider or None,
					service_tier=eff_service_tier,
					cache_ttl=eff_cache_ttl,
					input_tokens=total_in_for_pricing,
				)
				changed = bool(tu.get("long_context_applied")) != (
					rates.has_long_context_tier and total_in_for_pricing > rates.long_context_threshold
				)
			if changed:
				updates["pricing_recorded"] = 0
		# Unsnapshotted rows use the dashboard's current-rate estimates. Never
		# stamp a late catalog lookup as an original historical price.

		frappe.db.set_value(TURN_USAGE, tu.name, updates, update_modified=False)

		if tu.user and (diff_in != 0 or diff_out != 0):
			orig_date = (
				frappe.utils.getdate(tu.day)
				if tu.day
				else frappe.utils.get_datetime(tu.creation or frappe.utils.now_datetime()).date()
			)
			orig_dt = datetime.combine(orig_date, datetime.min.time())
			orig_month = orig_date.strftime("%Y-%m")
			orig_day_key = current_period_key("Daily", orig_dt)
			orig_week_key = current_period_key("Weekly", orig_dt)
			orig_month_period_key = current_period_key("Monthly", orig_dt)

			now = frappe.utils.now_datetime()
			cur_month = now.strftime("%Y-%m")
			cur_day_key = current_period_key("Daily", now)
			cur_week_key = current_period_key("Weekly", now)
			cur_month_period_key = current_period_key("Monthly", now)
			rec_period_key = str(tu.get("recorded_period_key") or "").strip()
			frappe.db.sql(
				"""
				UPDATE `tabJarvis User Settings`
				SET
					month_input_tokens = CASE
						WHEN usage_month = %(orig_month)s AND %(orig_month)s = %(cur_month)s
						THEN GREATEST(0, month_input_tokens + %(din)s)
						ELSE month_input_tokens END,
					month_output_tokens = CASE
						WHEN usage_month = %(orig_month)s AND %(orig_month)s = %(cur_month)s
						THEN GREATEST(0, month_output_tokens + %(dout)s)
						ELSE month_output_tokens END,
					month_tokens = CASE
						WHEN usage_month = %(orig_month)s AND %(orig_month)s = %(cur_month)s
						THEN GREATEST(0, month_tokens + %(dtot)s)
						ELSE month_tokens END,
					total_tokens = GREATEST(0, total_tokens + %(dtot)s),
					period_tokens = CASE
						WHEN limit_period IN ('Daily', 'Weekly', 'Monthly')
						 AND period_key = CASE limit_period
							WHEN 'Daily' THEN %(cur_day_key)s
							WHEN 'Weekly' THEN %(cur_week_key)s
							WHEN 'Monthly' THEN %(cur_month_period_key)s
							ELSE '' END
						 AND period_key = CASE limit_period
							WHEN 'Daily' THEN %(orig_day_key)s
							WHEN 'Weekly' THEN %(orig_week_key)s
							WHEN 'Monthly' THEN %(orig_month_period_key)s
							ELSE '' END
						 AND (%(rec_period_key)s = '' OR period_key = %(rec_period_key)s)
						THEN GREATEST(0, period_tokens + %(dtot)s)
						ELSE period_tokens END,
					modified = %(now)s
				WHERE user = %(user)s
				""",
				{
					"din": diff_in,
					"dout": diff_out,
					"dtot": diff_total,
					"orig_month": orig_month,
					"cur_month": cur_month,
					"cur_day_key": cur_day_key,
					"cur_week_key": cur_week_key,
					"cur_month_period_key": cur_month_period_key,
					"orig_day_key": orig_day_key,
					"orig_week_key": orig_week_key,
					"orig_month_period_key": orig_month_period_key,
					"rec_period_key": rec_period_key,
					"now": now,
					"user": tu.user,
				},
			)
			if _has_settings_column(RESET_FIELD):
				# A correction can take the total below the mark the last reset left. Lower the
				# mark with it, or the gap would be free tokens under an All-time cap.
				us = frappe.qb.DocType(USER_SETTINGS)
				(
					frappe.qb.update(us)
					.set(us[RESET_FIELD], us.total_tokens)
					.where((us.user == tu.user) & (us[RESET_FIELD] > us.total_tokens))
				).run()
			if tu_model:
				frappe.db.sql(
					"""
					UPDATE `tabJarvis User Model Usage`
					SET
						month_input_tokens = GREATEST(0, month_input_tokens + %(din)s),
						month_output_tokens = GREATEST(0, month_output_tokens + %(dout)s),
						modified = %(now)s
					WHERE parent = %(user)s AND parenttype = %(ptype)s
					  AND parentfield = %(pfield)s AND model = %(model)s
					  AND month_key = %(orig_month)s
					""",
					{
						"din": diff_in,
						"dout": diff_out,
						"now": now,
						"user": tu.user,
						"ptype": USER_SETTINGS,
						"pfield": MODEL_USAGE_FIELD,
						"model": tu_model,
						"orig_month": orig_month,
					},
				)

			if tu.session_key:
				frappe.db.sql(
					"""
					UPDATE `tabJarvis Chat Session`
					SET
						input_tokens = GREATEST(0, input_tokens + %(din)s),
						output_tokens = GREATEST(0, output_tokens + %(dout)s)
					WHERE session_key = %(session_key)s
					""",
					{"din": diff_in, "dout": diff_out, "session_key": tu.session_key},
				)

		return USAGE_RECORDED

	def atomic_attempt():
		# A caller may catch the error and continue writing. In that case the
		# estimate flag and every counter must still agree at its eventual commit.
		point = "usage_" + frappe.generate_hash(length=16)
		frappe.db.savepoint(point)
		try:
			result = unit()
		except Exception as exc:
			# MariaDB destroys all savepoints when it aborts the transaction.
			if not txn.is_write_conflict(exc):
				frappe.db.rollback(save_point=point)
				frappe.db.release_savepoint(point)
			raise
		frappe.db.release_savepoint(point)
		if should_commit:
			# The job or snapshot sweep owns this unit and entered with no pending writes.
			frappe.db.commit()  # nosemgrep: frappe-manual-commit -- publish this independently replayable unit
		return result

	if should_commit:
		return txn.replay_on_conflict(
			atomic_attempt, label="usage.reconcile_estimated_turn_usage", fresh=False
		)
	return atomic_attempt()


def record_auxiliary_usage(
	usage_payload: dict | None,
	*,
	feature: str,
	model: str = "",
	provider: str = "",
	user: str = "",
	session_key: str = "",
	run_id: str = "",
	conversation: str = "",
	attribution_scope: str = "",
	usage_kind: str = "",
	auth_mode: str = "",
) -> None:
	"""Best-effort historical usage recording for auxiliary AI operations (titles,
	suggested replies, polish, wiki lint, compaction, voice STT) without inflating
	interactive chat message counts, accruing interactive monthly caps, or failing
	the parent operation. Callers must supply the gateway execution ID or the provider
	response ID so retries can be deduplicated.

	Never raises, except for a write conflict that took the caller's own uncommitted writes
	with it: only the caller can redo those. With nothing of the caller's at stake the row is
	written again, and dropped with an Error Log if it loses twice."""
	if not isinstance(usage_payload, dict) or not feature:
		return
	nothing_at_stake = False
	try:
		clean_run_id = (run_id or "").strip()
		if not clean_run_id:
			return

		eff_model = (model or usage_payload.get("model") or "").strip()
		raw_prov = (provider or usage_payload.get("provider") or "").strip()
		recorded_provider, recorded_auth_mode = _resolve_execution_identity(
			usage_payload,
			model=eff_model,
			raw_provider=raw_prov,
			explicit_auth_mode=auth_mode,
		)
		norm = token_accounting.normalize_usage_payload(
			usage_payload,
			provider=recorded_provider or raw_prov or None,
			source=f"aux:{feature}",
		)
		if norm.missing_usage or norm.inconsistent:
			return
		t_in = int(norm.uncached_input_tokens or 0)
		t_out = int(norm.output_tokens or 0)
		c_read = int(norm.cache_read_tokens or 0) if norm.cache_reported else 0
		c_write = int(norm.cache_write_tokens or 0) if norm.cache_reported else 0

		ctx = _AUXILIARY_CONTEXT.get() or {}
		clean_user = (user or ctx.get("user") or "").strip()
		clean_scope = (attribution_scope or ctx.get("attribution_scope") or "").strip().lower()
		clean_kind = (usage_kind or "").strip().lower()
		conversation = (conversation or ctx.get("conversation") or "").strip()
		if clean_scope == "workspace" or clean_kind == "auxiliary_workspace":
			eff_user = ""
			eff_scope = "workspace"
			eff_kind = "auxiliary_workspace"
		elif clean_user and clean_user != "Guest":
			eff_user = clean_user
			eff_scope = "user"
			eff_kind = "auxiliary_user"
		else:
			eff_user = ""
			eff_scope = "unattributed"
			eff_kind = "unattributed"

		aux_session = session_key or f"aux:{feature}:{eff_user or eff_scope}"
		# Honor rows written before auxiliary executions used deterministic names.
		legacy_identity = {
			"run_id": clean_run_id[:140],
			"session_key": aux_session[:140],
			"profile_agent_id": f"aux:{feature}"[:140],
			"name": ["not like", "aux-%"],
		}
		if not session_key and _tu_has_column("recorded_provider"):
			legacy_identity["recorded_provider"] = recorded_provider[:140]
		if frappe.db.exists(TURN_USAGE, legacy_identity):
			return

		# Gateway execution IDs are scoped to the gateway session. Direct provider
		# response IDs are scoped to the provider.
		execution_namespace = ("gateway", session_key) if session_key else ("provider", recorded_provider)
		identity = json.dumps([execution_namespace, feature, clean_run_id], separators=(",", ":"))
		row_name = "aux-" + hashlib.sha256(identity.encode()).hexdigest()

		fields: dict = {
			"name": row_name,
			"run_id": clean_run_id[:140],
			"session_key": aux_session[:140],
			"user": eff_user[:140],
			"profile_agent_id": f"aux:{feature}"[:140],
			"profile_tier": "auxiliary",
			"model": eff_model[:140],
			"tokens_in": t_in,
			"tokens_out": t_out,
			"tokens_out_estimated": 0,
			"cache_read": c_read,
			"cache_write": c_write,
			"cache_reported": 1 if norm.cache_reported else 0,
			"tool_calls": 0,
			"day": frappe.utils.today(),
		}
		if _tu_has_column("conversation") and conversation:
			fields["conversation"] = str(conversation).strip()[:140]
		if _tu_has_column("usage_kind"):
			fields["usage_kind"] = eff_kind[:32]
		if _tu_has_column("attribution_scope"):
			fields["attribution_scope"] = eff_scope[:32]
		if _tu_has_column("auxiliary_feature"):
			fields["auxiliary_feature"] = str(feature).strip()[:64]
		if _tu_has_column("recorded_provider"):
			fields["recorded_provider"] = recorded_provider[:140]
		if _tu_has_column("recorded_auth_mode"):
			fields["recorded_auth_mode"] = recorded_auth_mode[:32]
		fields.update(_reasoning_storage_fields(norm))
		if _tu_has_column("service_tier"):
			fields["service_tier"] = norm.service_tier[:32]
		if _tu_has_column("cache_ttl"):
			fields["cache_ttl"] = norm.cache_ttl[:16]
		if _tu_has_column("measurement_status"):
			fields["measurement_status"] = norm.measurement_status[:32]
		p_cost = token_accounting.extract_provider_cost_usd(
			usage_payload, provider=recorded_provider or raw_prov
		)
		if _tu_has_column("provider_cost_reported"):
			fields["provider_cost_reported"] = 1 if p_cost is not None else 0
		if _tu_has_column("provider_cost_usd") and p_cost is not None:
			fields["provider_cost_usd"] = float(p_cost)
		if recorded_auth_mode in ("subscription", "local"):
			if _tu_has_column("pricing_recorded"):
				fields["pricing_recorded"] = 0
			if _tu_has_column("price_source"):
				fields["price_source"] = "unpriced"
		else:
			fields.update(
				_snapshot_pricing_fields(
					eff_model,
					recorded_provider,
					service_tier=norm.service_tier,
					cache_ttl=norm.cache_ttl,
					total_input_tokens=t_in + c_read + c_write,
				)
			)
		nothing_at_stake = txn.replay_is_safe()
		txn.replay_on_conflict(
			lambda: _insert_turn_usage_row(fields),
			label=f"auxiliary usage {feature}",
			fresh=nothing_at_stake,
		)
	except Exception as e:
		if txn.is_write_conflict(e):
			if not nothing_at_stake:
				raise
			txn.report_lost_race(e, title="jarvis usage: auxiliary usage lost a write race")
			return
		frappe.logger("jarvis.usage").warning(
			"auxiliary usage recording failed for %s", feature, exc_info=True
		)


def record_gateway_throwaway_usage(
	sess,
	session_key: str,
	*,
	feature: str,
	model: str = "",
	provider: str = "",
	user: str = "",
	run_id: str = "",
	conversation: str = "",
	attribution_scope: str = "",
) -> None:
	"""Capture gateway session row usage right before a throwaway session is reclaimed.

	Raises only what ``record_auxiliary_usage`` raises, so call it where the session is still
	reclaimed afterwards (inside the ``try`` whose ``finally`` reclaims it)."""
	if not sess or not session_key:
		return
	try:
		rows = [
			r for r in (sess.list_sessions() or []) if isinstance(r, dict) and r.get("key") == session_key
		]
		if not rows:
			return
		row = rows[0]
		if row.get("inputTokens") is None and row.get("outputTokens") is None:
			return
		resolved_m, resolved_p = resolved_model_identity(row)
		eff_run_id = (run_id or str(row.get("lastRunId") or "")).strip()
		record_auxiliary_usage(
			row,
			feature=feature,
			model=resolved_m or model,
			provider=resolved_p or provider,
			user=user,
			session_key=session_key,
			run_id=eff_run_id,
			conversation=conversation,
			attribution_scope=attribution_scope,
		)
	except Exception as e:
		if txn.is_write_conflict(e):
			raise
		frappe.logger("jarvis.usage").warning("throwaway usage peek failed for %s", feature, exc_info=True)


def _insert_turn_usage_row(fields: dict) -> None:
	"""Insert one interactive row or atomically deduplicate an auxiliary execution."""
	if fields.get("profile_tier") != "auxiliary" or "name" not in fields:
		frappe.get_doc({"doctype": TURN_USAGE, **fields}).insert(ignore_permissions=True)
		return

	# A fixed primary key makes retries safe across workers. The DocType's normal
	# hash autoname path regenerates names on collision, so use an atomic upsert.
	now = frappe.utils.now_datetime()
	owner = frappe.session.user or "Administrator"
	record = {**fields, "owner": owner, "modified_by": owner, "creation": now, "modified": now}
	turn_usage = frappe.qb.DocType(TURN_USAGE)
	(
		frappe.qb.into(turn_usage)
		.columns(*record)
		.insert(*record.values())
		.on_duplicate_key_update(turn_usage.name, turn_usage.name)
		.run()
	)


def _turn_tool_call_count(run_id: str | None) -> int:
	"""Count of ``role=tool`` ``Jarvis Chat Message`` rows belonging to the turn
	named ``run_id``, or 0 when ``run_id`` is absent or unresolvable.

	``Jarvis Chat Message`` carries no direct run/turn link, so this MIRRORS
	(does not call - the filter shapes differ: this needs both a seq LOWER and
	UPPER bound and no ``ref_doctype`` requirement, see the sibling comment on
	``jarvis.chat.entities.entities_for_turn``) the same seq-bounded idiom that
	function applies for the same reason: tool rows strictly after the turn's
	``seed_message`` and at-or-before its ``assistant_message`` (by ``seq``,
	within the same conversation) belong to this turn and no other."""
	if not run_id:
		return 0
	turn = frappe.db.get_value(
		CHAT_TURN,
		run_id,
		["conversation", "seed_message", "assistant_message", "actor", "collaboration_binding"],
		as_dict=True,
	)
	if turn and turn.collaboration_binding:
		return frappe.db.count(
			CHAT_MESSAGE,
			{
				"conversation": turn.conversation,
				"actor": turn.actor,
				"collaboration_binding": turn.collaboration_binding,
				"collaboration_run_id": run_id,
				"role": "tool",
			},
		)
	if (
		not turn
		or not turn.get("conversation")
		or not turn.get("seed_message")
		or not turn.get("assistant_message")
	):
		return 0
	seqs = frappe.db.get_all(
		CHAT_MESSAGE,
		filters={"name": ["in", [turn["seed_message"], turn["assistant_message"]]]},
		fields=["name", "seq"],
	)
	seq_by_name = {r["name"]: r["seq"] for r in seqs}
	seed_seq = seq_by_name.get(turn["seed_message"])
	asst_seq = seq_by_name.get(turn["assistant_message"])
	if seed_seq is None or asst_seq is None:
		return 0
	return frappe.db.count(
		CHAT_MESSAGE,
		filters=[
			["conversation", "=", turn["conversation"]],
			["role", "=", "tool"],
			["seq", ">", seed_seq],
			["seq", "<=", asst_seq],
		],
	)


def prune_turn_usage() -> int:
	"""Daily scheduler job (``hooks.py``) - delete ``Jarvis Turn Usage`` rows
	older than ``TURN_USAGE_RETENTION_DAYS``, in batches until none are left or
	``TURN_USAGE_PRUNE_MAX_SECONDS`` has passed (the rest go on the next days).

	``frappe.db.delete``, not ``delete_doc``: that one adds a permanent "Deleted"
	Comment and queues a cleanup job for every row. These rows have no delete
	hooks, children or files. Best-effort; never raises out of the scheduler: a failed
	batch rolls back, is recorded in the Error Log and is tried again the next day."""
	cutoff = frappe.utils.add_days(frappe.utils.today(), -TURN_USAGE_RETENTION_DAYS)
	deadline = time.monotonic() + TURN_USAGE_PRUNE_MAX_SECONDS
	deleted = 0
	try:
		while time.monotonic() < deadline:
			# get_all: scheduler context, no user to check permissions for.
			names = frappe.get_all(
				TURN_USAGE,
				filters={"day": ["<", cutoff]},
				order_by="day asc",  # follow the ``day`` index
				limit=TURN_USAGE_PRUNE_BATCH,
				pluck="name",
			)
			if not names:
				break
			frappe.db.delete(TURN_USAGE, {"name": ("in", names)})
			frappe.db.commit()  # nosemgrep: frappe-manual-commit -- batch repair: free locks per batch
			deleted += len(names)
	except Exception:
		trace = frappe.get_traceback()
		frappe.db.rollback()
		# An Error Log row, not a logger warning: the job still ends as Complete, and a
		# warning is below the production log level, so a nightly failure would be unseen.
		frappe.log_error(title="usage.prune_turn_usage", message=trace)
	return deleted


def _next_child_idx(user: str) -> int:
	"""Next 1-based idx for a new child row under ``user``'s settings. Child idx
	is ordering-only; correctness doesn't depend on it, but keep it monotone."""
	rows = frappe.db.sql(
		"""SELECT COALESCE(MAX(idx), 0) + 1
		   FROM `tabJarvis User Model Usage`
		   WHERE parent = %(user)s AND parenttype = %(ptype)s""",
		{"user": user, "ptype": USER_SETTINGS},
	)
	return int(rows[0][0]) if rows and rows[0] else 1


def _current_model_row_name(user: str, model: str, month: str) -> str | None:
	return frappe.db.get_value(
		MODEL_USAGE,
		{
			"parent": user,
			"parenttype": USER_SETTINGS,
			"parentfield": MODEL_USAGE_FIELD,
			"model": model,
			"month_key": month,
		},
		"name",
	)


def _prior_model_limit(user: str, model: str, month: str) -> int:
	"""Newest prior-month per-model cap for (user, model), so a configured cap
	survives the month rollover instead of resetting to 0. 0 when none exists."""
	rows = frappe.get_all(
		MODEL_USAGE,
		filters={
			"parent": user,
			"parenttype": USER_SETTINGS,
			"parentfield": MODEL_USAGE_FIELD,
			"model": model,
			"month_key": ["!=", month],
		},
		fields=["monthly_token_limit"],
		order_by="month_key desc",
		limit=1,
	)
	return int(rows[0].monthly_token_limit or 0) if rows else 0


def _model_row_insert_params(
	user: str, model: str, month: str, in_tokens: int, out_tokens: int, limit: int, now
) -> dict:
	"""Shared param dict for a fresh (parent, model, month) child-row INSERT.
	Used by both ``_insert_model_row`` (plain INSERT, ``set_model_limit``'s
	no-existing-row path) and ``_atomic_insert_or_merge_model_usage`` (INSERT
	... ON DUPLICATE KEY UPDATE, the turn-accounting race path) so the two
	SQL statements can't drift on column list or value shape. ``owner``/
	``modified_by`` are not permission-load-bearing for a child row
	(parent-row scoping governs child access), so ``Administrator`` is fine."""
	return {
		"name": frappe.generate_hash(length=10),
		"now": now,
		"admin": "Administrator",
		"idx": _next_child_idx(user),
		"user": user,
		"pfield": MODEL_USAGE_FIELD,
		"ptype": USER_SETTINGS,
		"model": model,
		"month": month,
		"in": int(in_tokens),
		"out": int(out_tokens),
		"limit": int(limit),
	}


def _insert_model_row(
	user: str,
	model: str,
	month: str,
	*,
	in_tokens: int,
	out_tokens: int,
	limit: int,
	now,
) -> None:
	"""Insert a fresh child row via raw SQL (the atomic idiom this module uses).
	Direct child-doc ORM insert is not used — Frappe routes child writes through
	the parent; a raw INSERT with an explicit hash name is the reliable path."""
	frappe.db.sql(
		"""
		INSERT INTO `tabJarvis User Model Usage`
			(name, creation, modified, modified_by, owner, docstatus, idx,
			 parent, parentfield, parenttype,
			 model, month_key, month_input_tokens, month_output_tokens, monthly_token_limit)
		VALUES
			(%(name)s, %(now)s, %(now)s, %(admin)s, %(admin)s, 0, %(idx)s,
			 %(user)s, %(pfield)s, %(ptype)s,
			 %(model)s, %(month)s, %(in)s, %(out)s, %(limit)s)
		""",
		_model_row_insert_params(user, model, month, in_tokens, out_tokens, limit, now),
	)


def _atomic_insert_or_merge_model_usage(
	user: str, model: str, month: str, in_tokens: int, out_tokens: int, limit: int, now
) -> bool:
	"""Insert a fresh (parent, model, month) child row, or - if a racing writer
	already created one since our caller's existence check (two turns on
	DIFFERENT conversations can both miss ``_current_model_row_name``'s SELECT
	for the same model's first use in a month, since the single-flight guard
	in ``jarvis.chat.api`` is only per-conversation) - merge this call's delta
	into theirs instead of creating a duplicate row.

	Atomic: backed by the unique index on (parent, parentfield, model,
	month_key) added by ``jarvis.patches.v2_02_unique_model_usage_row``, via
	``INSERT ... ON DUPLICATE KEY UPDATE``, so a racing writer's delta can
	never be lost OR duplicated. ``limit`` is only applied on the winning
	INSERT - the loser's write must not clobber a cap the winner (or an
	admin, via ``set_model_limit``) may have set concurrently.

	Returns True iff THIS call's row was the one that got inserted (vs.
	merging into an existing row) - the caller uses this to gate the
	once-per-month stale-row cleanup so it only runs on the actual insert."""
	frappe.db.sql(
		"""
		INSERT INTO `tabJarvis User Model Usage`
			(name, creation, modified, modified_by, owner, docstatus, idx,
			 parent, parentfield, parenttype,
			 model, month_key, month_input_tokens, month_output_tokens, monthly_token_limit)
		VALUES
			(%(name)s, %(now)s, %(now)s, %(admin)s, %(admin)s, 0, %(idx)s,
			 %(user)s, %(pfield)s, %(ptype)s,
			 %(model)s, %(month)s, %(in)s, %(out)s, %(limit)s)
		ON DUPLICATE KEY UPDATE
			month_input_tokens = month_input_tokens + VALUES(month_input_tokens),
			month_output_tokens = month_output_tokens + VALUES(month_output_tokens),
			modified = VALUES(modified)
		""",
		_model_row_insert_params(user, model, month, in_tokens, out_tokens, limit, now),
	)
	# Read rowcount BEFORE commit (commit can reset the cursor) - MariaDB
	# reports 1 for a plain INSERT and 2 when ON DUPLICATE KEY UPDATE fired.
	# Mirrors the rowcount idiom in jarvis.chat.turn_recovery._conditional_clear
	# and jarvis_admin_v2.fleet.pool's pool-claim race guard.
	cursor = getattr(frappe.db, "_cursor", None)
	return bool(cursor and cursor.rowcount == 1)


def _upsert_model_usage(user: str, model: str, month: str, in_tokens: int, out_tokens: int, now) -> None:
	"""Upsert the (user, model, current-month) child row with this turn's delta.

	Month-to-date only on the bench (admin owns history, fleet spec §3): on
	rollover we drop this model's stale rows and start a fresh current-month row,
	inheriting any configured cap so a per-model limit is never lost. We also
	opportunistically drop the user's OTHER stale rows that carry no cap (pure
	usage history the admin already persisted); stale rows that DO carry a cap
	linger until their own model records a turn (which carries the cap forward),
	so an admin-set cap is never silently dropped."""
	name = _current_model_row_name(user, model, month)
	if name:
		# A single UPDATE on a row known to exist is race-safe on its own -
		# MySQL serializes concurrent UPDATEs to the same row - so the fast,
		# common-case path skips the atomic insert-or-merge machinery below.
		frappe.db.sql(
			"""UPDATE `tabJarvis User Model Usage`
			   SET month_input_tokens = month_input_tokens + %(in)s,
				   month_output_tokens = month_output_tokens + %(out)s,
				   modified = %(now)s
			   WHERE name = %(name)s""",
			{"in": int(in_tokens), "out": int(out_tokens), "now": now, "name": name},
		)
	else:
		# Race-prone: two turns in DIFFERENT conversations can both reach here
		# for the same model's first use in a month (see
		# _atomic_insert_or_merge_model_usage's docstring). The unique index
		# makes the loser's write merge instead of duplicating.
		limit = _prior_model_limit(user, model, month)
		inserted = _atomic_insert_or_merge_model_usage(user, model, month, in_tokens, out_tokens, limit, now)
		if inserted:
			# This model's stale-month rows (cap already carried forward) go now.
			frappe.db.sql(
				"""DELETE FROM `tabJarvis User Model Usage`
				   WHERE parent = %(user)s AND parenttype = %(ptype)s
					 AND parentfield = %(pfield)s AND model = %(model)s
					 AND month_key != %(month)s""",
				{
					"user": user,
					"ptype": USER_SETTINGS,
					"pfield": MODEL_USAGE_FIELD,
					"model": model,
					"month": month,
				},
			)
		# else: a racing writer already inserted the current-month row for
		# this model and our delta merged into it above; that writer's own
		# call already ran (or will run) the stale-row cleanup.
	# Opportunistic: drop stale usage-only rows (no cap) for all this user's models.
	frappe.db.sql(
		"""DELETE FROM `tabJarvis User Model Usage`
		   WHERE parent = %(user)s AND parenttype = %(ptype)s
			 AND parentfield = %(pfield)s AND month_key != %(month)s
			 AND COALESCE(monthly_token_limit, 0) = 0""",
		{"user": user, "ptype": USER_SETTINGS, "pfield": MODEL_USAGE_FIELD, "month": month},
	)


def set_model_limit(user: str, model: str, limit: int, now=None) -> None:
	"""Upsert the per-model cap on the current-month child row, creating the row
	(zero usage) when the model has no usage yet this month. Admin-gated by the
	caller (jarvis.chat.user_settings_api.admin_set_user_model_limit)."""
	now = now or frappe.utils.now_datetime()
	month = current_month_key()
	limit = max(0, int(limit or 0))
	name = _current_model_row_name(user, model, month)
	if name:
		frappe.db.sql(
			"""UPDATE `tabJarvis User Model Usage`
			   SET monthly_token_limit = %(limit)s, modified = %(now)s
			   WHERE name = %(name)s""",
			{"limit": limit, "now": now, "name": name},
		)
	else:
		_insert_model_row(user, model, month, in_tokens=0, out_tokens=0, limit=limit, now=now)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- limit durable before reply


def refresh_session_snapshots(rows: list[dict]) -> dict:
	"""Refresh per-session snapshot fields from a ``sessions.list`` sweep,
	WITHOUT accumulating counters (the "sync from agent" endpoint).

	For every gateway row that maps to a known ``Jarvis Chat Session``, snapshot
	``last_total_tokens`` (= context size) and — when the row carries the
	gateway's ``updatedAt`` (ms epoch) — ``last_usage_at`` from THAT stamp, not
	sync time (an idle session must not look freshly active after a sweep).
	Stamps the owning user's ``Jarvis User Settings.last_synced_at``. Returns a
	per-user summary ``{user: {sessions, last_total_tokens}}`` for the admin UI.
	Best effort per row; a malformed row is skipped, never raised."""
	summary: dict[str, dict] = {}
	now = frappe.utils.now_datetime()
	touched_users: set[str] = set()
	reconcile_candidates: dict[str, dict] = {}
	for row in rows or []:
		try:
			if not isinstance(row, dict):
				continue
			session_key = row.get("key")
			if not session_key:
				continue
			user = frappe.db.get_value(CHAT_SESSION, {"session_key": session_key}, "user")
			if not user:
				continue
			context_tokens = int(row.get("totalTokens") or 0)
			context_capacity, context_pct = _context_capacity_and_pct(row, context_tokens)
			updated_ms = row.get("updatedAt")
			# Naive system-tz datetime, matching how Frappe stores Datetime.
			last_at = datetime.fromtimestamp(int(updated_ms) / 1000) if updated_ms else None
			session = frappe.qb.DocType(CHAT_SESSION)
			query = frappe.qb.update(session).set(session.last_total_tokens, context_tokens)
			if context_capacity > 0:
				query = query.set(session.context_capacity, context_capacity).set(
					session.context_pct, context_pct
				)
			(
				query.set(session.last_usage_at, Coalesce(last_at, session.last_usage_at))
				.set(session.modified, now)
				.where(session.session_key == session_key)
				.run()
			)
			_write_budget_fields(session_key, row)
			if (
				row.get("totalTokensFresh")
				and isinstance(row.get("lastRunId"), str)
				and row.get("lastRunId").strip()
				and row.get("hasActiveRun") is not True
				and _is_authoritative_reconcile_source(row)
			):
				reconcile_candidates[row["lastRunId"].strip()] = row
			touched_users.add(user)
			bucket = summary.setdefault(user, {"sessions": 0, "last_total_tokens": 0})
			bucket["sessions"] += 1
			bucket["last_total_tokens"] += context_tokens
		except Exception:
			frappe.log_error(
				title="jarvis usage: snapshot refresh row failed",
				message=frappe.get_traceback(),
			)
	if touched_users:
		# Batched: one query to find which touched users already have a
		# settings row (create only the missing ones), then a single UPDATE
		# for last_synced_at instead of a get_or_create + db.set_value pair
		# per touched user.
		try:
			existing = set(
				frappe.get_all(
					USER_SETTINGS,
					filters={"user": ["in", list(touched_users)]},
					pluck="user",
				)
			)
			for user in touched_users - existing:
				get_or_create_user_settings(user)
			frappe.db.sql(
				"""
				UPDATE `tabJarvis User Settings`
				SET last_synced_at = %(now)s
				WHERE user IN %(users)s
				""",
				{"now": now, "users": tuple(touched_users)},
			)
		except Exception:
			frappe.log_error(
				title="jarvis usage: last_synced_at stamp failed",
				message=frappe.get_traceback(),
			)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- GET request writes

	if reconcile_candidates:
		try:
			eligible_runs = frappe.get_all(
				TURN_USAGE,
				filters={
					"run_id": ["in", list(reconcile_candidates.keys())],
					"tokens_out_estimated": 1,
				},
				pluck="run_id",
			)
			for rid in eligible_runs:
				try:
					reconcile_estimated_turn_usage(rid, reconcile_candidates[rid], commit=True)
				except frappe.QueryDeadlockError:
					raise
				except Exception:
					frappe.log_error(
						title="jarvis usage: snapshot reconcile failed",
						message=frappe.get_traceback(),
					)
		except frappe.QueryDeadlockError:
			raise
		except Exception:
			frappe.log_error(
				title="jarvis usage: snapshot reconcile batch lookup failed",
				message=frappe.get_traceback(),
			)
	return summary
