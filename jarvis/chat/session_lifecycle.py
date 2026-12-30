"""Session lifecycle: idle-session reclaim + empty-chat + orphan sweeps.

This module is also the home for the other hourly chat crons (each with its own
section header below): ``reap_stranded_skill_autorun`` and
``reap_stranded_request_autorun`` (clear a stranded approval flag whose worker
died mid-run) and ``reconcile_action_cards`` (measure + alert on action-card
delivery health). See hooks.py ``scheduler_events["hourly"]`` for the schedule.

Every Jarvis Conversation maps to one agent session, created lazily on the
first turn. Without a sweep, state accumulates forever:

- Dormant conversation sessions: the user stopped chatting weeks ago but the
  session (and its growing working context) sits on the container.
- Empty conversations: opening "New Chat" and closing the tab leaves a
  0-message row cluttering history.
- Orphaned throwaway sessions: deleted conversations leave their sessions behind,
  and so do the three throwaway kinds (auto-title, pattern polish, prefix
  prewarm) whenever their own cleanup is missed. All three DO now reclaim their
  own through ``reclaim_throwaway_session`` below - title and polish in a
  finally, prewarm by reclaiming its predecessor on the next warm - so this
  sweep is their backstop, not their only collector. It used to be the only one,
  and could not keep up: a 4-minute warm cooldown alone minted up to ~350
  sessions/day against a sweep capped at 25/day.

The bench is the durable owner of chat history (Jarvis Chat Message rows); the
agent session is a cache of working context, not the record. Deleting one is
safe: the gateway archives the transcript first (sessions.delete
deleteTranscript=true default), canvas/media artifacts were pulled to ERP Files
at turn end, and the next message lazily creates a fresh session through the
existing ``_ensure_session_key`` path - same UX, empty working context.

The hourly ``rotate_dormant_sessions`` cron:

1. FREE IDLE SESSIONS: conversations idle past the configured retention window
   (Jarvis Settings.conversation_retention_days; 0 disables) that still hold a
   live agent session, with no in-flight rows -> free the session (delete the
   gateway session, clear ``conv.session_key``, drop ``Jarvis Chat Session``
   lookup rows). The conversation is LEFT ACTIVE AND VISIBLE - only the
   container-side working memory is reclaimed. Returning to the chat lazily
   mints a fresh session (full history, empty working context). Starred chats
   are freed too: starring pins a chat in the list, it does not hold a session
   hostage for a month of idleness.
2. REAP EMPTY CHATS: Active, non-starred conversations with ZERO messages, idle
   past ``EMPTY_GRACE_DAYS`` with nothing in-flight -> hard-delete the row. A
   0-message chat has no messages / approvals / runs / files to cascade, so the
   delete is trivial. This clears the "opened New Chat, closed the tab" ghost
   (empty chats are also hidden from the sidebar list; this reaps the row so it
   doesn't linger in the DB forever).
3. ORPHANS: gateway sessions in the chat namespace that no conversation
   references (throwaways, deleted conversations) and that have been inactive
   past their grace -> delete, plus any stale lookup rows. The grace is
   per-session (``_grace_ms``): a short ``THROWAWAY_GRACE_HOURS`` for the known
   throwaway labels, the conservative ``ORPHAN_GRACE_HOURS`` for everything
   else. Runs regardless of the retention setting - these are not user chats -
   and on its own ``ORPHAN_BATCH_MAX`` budget.

Parts 1 + 2 are the retention sweep, honour ``conversation_retention_days``
(0 => keep everything, do nothing), and share ``BATCH_MAX``. Part 3 is pure
gateway hygiene, always runs, and has its own budget so parts 1 + 2 cannot
starve it. Everything is best-effort on a dedicated connection (never the pool -
a sweep must not contend with live turns), batch-capped so a backlog drains over
a few runs instead of stampeding a gateway, and managed-mode only.

``reclaim_throwaway_session`` is the other half: the same "is this session
really finished" gate the sweep applies, exposed to the throwaway minters so
they can collect their own session immediately without racing the run that owns
it. Cron and minters therefore agree on one rule - never delete a session the
gateway still reports an active run for.
"""

from __future__ import annotations

import logging
import re
import time

import frappe

logger = logging.getLogger(__name__)

CONV = "Jarvis Conversation"
MSG = "Jarvis Chat Message"
CHAT_SESSION = "Jarvis Chat Session"

# Retention: a conversation idle this long has its agent session freed (its
# working memory reclaimed). The conversation itself stays Active and visible.
# Configurable per-tenant via Jarvis Settings.conversation_retention_days; these
# are the fallbacks a reader applies. DEFAULT is used when the Single field is
# unset (Single defaults are NOT backfilled on migrate, so None must read as 30,
# not 0 - 0 means "keep forever / never free"). MIN is a defensive floor
# mirroring the settings validator, so a value that slipped in below it can't
# mass-free on the very next cron.
DEFAULT_RETENTION_DAYS = 30
MIN_RETENTION_DAYS = 7

# An Active conversation with ZERO messages that has been idle this long is
# hard-deleted (the abandoned "New Chat" ghost). Comfortably longer than any
# realistic gap between opening a new chat and typing into it, so a chat the
# user is about to use is never reaped out from under an open tab.
EMPTY_GRACE_DAYS = 7


def _retention_days() -> int:
	"""Effective idle-retention window in days. 0 => disabled (keep forever).

	Read the RAW tabSingles value, not ``get_single_value``: the latter casts an
	unset Int Single field to 0, which is indistinguishable from an explicit 0
	(=disabled). The raw value is None when the field was never set (Single
	defaults are not backfilled on migrate) -> the 30-day default (on by
	default). An explicit '0' stays 0 (never)."""
	rows = frappe.db.sql(
		"SELECT value FROM `tabSingles` "
		"WHERE doctype = 'Jarvis Settings' AND field = 'conversation_retention_days'"
	)
	raw = rows[0][0] if rows else None
	if raw is None or raw == "":
		return DEFAULT_RETENTION_DAYS
	days = frappe.utils.cint(raw)
	if days <= 0:
		return 0
	return max(days, MIN_RETENTION_DAYS)


# An unreferenced gateway session younger than this is skipped: it may be
# an in-flight title/prewarm throwaway, or a conversation whose freshly
# created session_key has not committed yet.
ORPHAN_GRACE_HOURS = 24

# Per-run cap for the retention sweeps (parts 1 + 2), so a month of backlog
# drains over a few runs instead of hammering the gateway in one cron tick.
BATCH_MAX = 25

# Orphans (part 3) get their OWN, larger per-run cap instead of parts 1+2's
# leftovers. They are the only unbounded population in this sweep - every prefix
# warm, auto-title and pattern polish mints one - and unlike parts 1+2 they touch
# no user data, so a bigger batch is cheap. Sharing one 25-slot budget let a
# backlog of idle conversations starve the sweep that actually needed the slots.
ORPHAN_BATCH_MAX = 200

# The hourly job is killed at 300 s. A delete can take 8 s or more on a large agent
# session store, so the batch caps alone do not bound a run: no new delete starts past
# this point. One in-flight delete (10 s connect + SWEEP_DELETE_TIMEOUT_S) still fits.
SWEEP_DEADLINE_S = 240

# Wait for one sweep delete. The agent's own worst case is 10 s to connect plus 15 s
# for the request, so a shorter wait gives up on deletes that then finish anyway.
SWEEP_DELETE_TIMEOUT_S = 30


class _SweepStopped(Exception):
	"""Ends a sweep run early: out of time, or the agent cannot be reached."""


# Only sessions in the chat namespace are ever considered for the orphan
# sweep; the agent's main session is additionally refused server-side.
_CHAT_NAMESPACE_MARKER = ":dashboard:"

# Labels of every throwaway session kind the bench mints: prewarm.warm_prefix,
# title._generate_via_gateway, learning.polish._run_gateway_turn, and the
# onboarding preflight's live probe (jarvis#840). Each deletes or reclaims its
# own session, so these only turn up here when that cleanup was missed (a
# crash, a lost cache pointer, a gateway blip) or deliberately skipped (the
# preflight's abandoned-worker timeout path leaves its billed session for THIS
# sweep) - never as live state.
#
# A short grace is SAFE for these specifically because the labels are namespaced:
# a real conversation session is always "jarvis-chat-<user>-<ms>" (api.py
# _ensure_session_key), so a throwaway label can never be a conversation whose
# freshly-minted session_key has not committed yet. That race is exactly what
# ORPHAN_GRACE_HOURS protects, and it still gets the full 24h.
_THROWAWAY_LABEL_PREFIXES = (
	"jarvis-prewarm-",
	"jarvis-title-",
	"jarvis-polish-",
	"jarvis-preflight-",
	# new-chat suggestions (jarvis.chat.suggestions) and suggested replies
	# (jarvis.chat.suggest_replies): one-shots on throwaway sessions like titles
	"jarvis-suggest-",
	"jarvis-replies-",
	# daily chat habit mining (jarvis.learning.chat_mining): one-shot per batch
	"jarvis-habits-",
)
THROWAWAY_GRACE_HOURS = 1


def is_throwaway_label(label) -> bool:
	"""True for a session label one of the bench's throwaway minters uses."""
	return isinstance(label, str) and label.startswith(_THROWAWAY_LABEL_PREFIXES)


def rotate_dormant_sessions() -> dict:
	"""Hourly cron: free idle conversations' agent sessions, reap abandoned
	empty chats, and reap orphaned throwaway sessions. Returns a summary dict
	(also logged) so a manual ``bench execute`` run shows what happened. (Name
	kept for the scheduler entry in hooks.py.)"""
	settings = frappe.get_single("Jarvis Settings")
	gateway_url = (settings.agent_url or "").replace("http://", "ws://").replace("https://", "wss://")
	if not gateway_url:
		return {"skipped": "no agent_url"}

	from jarvis.chat.agent_client import AgentSession

	summary = {
		"sessions_freed": 0,
		"empty_reaped": 0,
		"orphans_reaped": 0,
		"skipped": 0,
		"errors": 0,
		"timeouts": 0,
		"busy": 0,
	}
	budget = BATCH_MAX
	deadline = time.monotonic() + SWEEP_DEADLINE_S
	try:
		sess = AgentSession.connect(gateway_url)
	except Exception:
		frappe.log_error(
			title="session_lifecycle: connect failed",
			message=frappe.get_traceback(),
		)
		return {"skipped": "connect failed"}
	try:
		# Parts 1 + 2 are the retention sweep (0 = disabled, keep everything).
		# Part 3 (orphans) is gateway hygiene and runs regardless.
		days = _retention_days()
		if days > 0:
			budget = _free_idle_sessions(sess, budget, summary, days, deadline)
			if budget > 0:
				_reap_empty(sess, budget, summary, deadline)
		# Part 3 runs on its own budget (see ORPHAN_BATCH_MAX), so a backlog in
		# parts 1+2 can no longer starve it, and it runs even when retention is
		# disabled - orphaned throwaways are gateway hygiene, not user chats.
		_reap_orphans(sess, ORPHAN_BATCH_MAX, summary, deadline)
	except _SweepStopped as e:
		summary["stopped"] = str(e)
	finally:
		try:
			sess.close()
		except Exception:
			pass
	_report_unanswered_deletes(summary)
	logger.info("session_lifecycle: %s", summary)
	return summary


def _report_unanswered_deletes(summary: dict) -> None:
	"""One Error Log when deletes timed out or were refused as busy and the run got
	nowhere: none succeeded, or the run hit its deadline (slow keys re-selected first
	every hour would starve it).

	A timed-out delete usually still finishes in the agent, and the next run confirms
	it as "not found"; a busy refusal ("changed before deletion") is retried by the next
	run. Neither is an Error Log per key. A busy key in a run where other deletes
	succeed is therefore not in this log; each busy refusal writes one info line to the
	``jarvis.session_lifecycle`` log instead (``_delete_gateway_session``)."""
	timeouts = summary["timeouts"]
	busy = summary.get("busy", 0)
	done = summary["sessions_freed"] + summary["empty_reaped"] + summary["orphans_reaped"]
	if (timeouts + busy) and (not done or summary.get("stopped") == "deadline"):
		frappe.log_error(
			# The title predates the busy count; ops filters match it, so it stays.
			title="session_lifecycle: sessions.delete timed out",
			message=(
				f"{timeouts} delete(s) timed out, {busy} refused as busy, {done} succeeded, "
				f"run stopped: {summary.get('stopped') or 'no'}."
			),
		)


def _free_idle_sessions(sess, budget: int, summary: dict, days: int, deadline: float) -> int:
	"""Part 1: conversations idle past the retention window that still hold an
	agent session -> free the session (delete gateway session, null
	``session_key``, drop the lookup rows). The conversation is left Active and
	visible; only the container-side working memory is reclaimed. Starred and
	status are irrelevant here - any idle chat with a live session qualifies.
	Returns leftover budget for the remaining sweeps."""
	cutoff = frappe.utils.add_to_date(frappe.utils.now_datetime(), days=-days)
	legacy = (
		" AND COALESCE(c.collaboration_active,0)=0"
		if frappe.db.has_column(CONV, "collaboration_active")
		else ""
	)
	rows = frappe.db.sql(
		"""
		SELECT c.name, c.session_key
		FROM `tabJarvis Conversation` c
		WHERE c.session_key IS NOT NULL AND c.session_key != ''
		  AND c.last_active_at IS NOT NULL AND c.last_active_at < %(cutoff)s
		  AND NOT EXISTS (
			SELECT 1 FROM `tabJarvis Chat Message` m
			WHERE m.conversation = c.name
			  AND (m.streaming = 1 OR m.recovering = 1)
		  )
		"""
		+ legacy
		+ """
		ORDER BY c.last_active_at ASC
		LIMIT %(limit)s
		""",
		{"cutoff": cutoff, "limit": budget},
		as_dict=True,
	)
	for row in rows:
		if budget <= 0:
			break  # defensive; the SQL LIMIT already bounds rows to budget
		budget -= 1
		# Per-row isolation (turn_recovery's loop pattern): one bad row must
		# never abort the batch, and a failure between the gateway delete and
		# the local commit must not strand the sweep - the idempotent not-found
		# handling in _delete_gateway_session lets the next run finish cleanup.
		try:
			# Free the agent session FIRST; only detach the bench side once
			# the gateway side is gone, else a crash would strand a live session
			# under a nulled key. A gateway-delete failure leaves the row intact
			# for the next run.
			# KNOWN LIMITATION: a row whose gateway delete PERMANENTLY fails is the
			# oldest, so ORDER BY last_active_at ASC re-selects it at the front every
			# run, consuming a batch slot; >= BATCH_MAX such corpses would starve the
			# empty-reap and orphan sweeps that run on the leftover budget. Planned
			# guard: a last_free_error_at cooldown column. (Inherited from the prior
			# rotate sweep.)
			if not _delete_gateway_session(sess, row.session_key, summary, deadline):
				continue
			# NULL, not "": session_key is UNIQUE and two "" rows collide. The
			# conversation write lands before the lookup-row delete so a per-row
			# failure at the primary write skips cleanly with no partial detach.
			frappe.db.set_value(CONV, row.name, {"session_key": None})
			frappe.db.delete(CHAT_SESSION, {"session_key": row.session_key})
			frappe.db.commit()
			summary["sessions_freed"] += 1
		except _SweepStopped:
			raise
		except Exception:
			# Discard any partial write from this row (e.g. the conversation
			# update landed but the lookup-row delete then failed) so it can't
			# ride to the NEXT row's commit; the idempotent gateway delete lets
			# the next run finish cleanly. Rollback before log_error.
			frappe.db.rollback()
			frappe.log_error(
				title="session_lifecycle: free-session row failed",
				message=f"conversation={row.name}\n{frappe.get_traceback()}",
			)
			summary["errors"] += 1
	return budget


def _reap_empty(sess, budget: int, summary: dict, deadline: float) -> int:
	"""Part 2: hard-delete the abandoned "New Chat" ghost - an Active,
	non-starred conversation with ZERO messages, idle past ``EMPTY_GRACE_DAYS``.
	Such a row has no messages / approvals / runs / voice notes hanging off it,
	so ``delete_doc(force)`` is a clean removal. A stray session is freed first,
	defensively. Returns the leftover retention budget (part 3 no longer runs on
	it - it has its own ORPHAN_BATCH_MAX).

	Two exclusions guard against destroying real data via ``delete_doc``'s
	cascade to attached Files (frappe ``remove_all`` on delete):
	- ``file_box = 0``: a File-Box drop (``filebox.drop_file``) creates the
	  conversation, attaches the uploaded File, and only THEN sends; a drop that
	  fails (usage cap, paused sub) leaves a 0-message file_box conversation the
	  user is meant to retry - reaping it would delete their uploaded file.
	- no attached File of any kind, as belt-and-suspenders for the same cascade.
	"""
	cutoff = frappe.utils.add_to_date(frappe.utils.now_datetime(), days=-EMPTY_GRACE_DAYS)
	legacy = (
		" AND COALESCE(c.collaboration_active,0)=0"
		if frappe.db.has_column(CONV, "collaboration_active")
		else ""
	)
	rows = frappe.db.sql(
		"""
		SELECT c.name, c.session_key
		FROM `tabJarvis Conversation` c
		WHERE c.status = 'Active'
		  AND c.starred = 0
		  AND c.file_box = 0
		  AND c.last_active_at IS NOT NULL AND c.last_active_at < %(cutoff)s
		  -- HARD DATA-LOSS GUARD: only a conversation with ZERO messages is ever
		  -- reapable. A conversation that holds ANY message - a user message, or
		  -- even an assistant row from a turn that FAILED (a terminal agent error
		  -- leaves an errored/empty assistant row; see turn_handler + the
		  -- agent_client failed_final mapping) - is real chat history and is
		  -- never auto-deleted. Do NOT loosen this to reap "conversations whose
		  -- turns all failed / produced no visible content": that would delete the
		  -- user's message. Empty ones may go; anything with a message stays.
		  AND NOT EXISTS (
			SELECT 1 FROM `tabJarvis Chat Message` m WHERE m.conversation = c.name
		  )
		  AND NOT EXISTS (
			SELECT 1 FROM `tabFile` f
			WHERE f.attached_to_doctype = 'Jarvis Conversation'
			  AND f.attached_to_name = c.name
		  )
		"""
		+ legacy
		+ """
		ORDER BY c.last_active_at ASC
		LIMIT %(limit)s
		""",
		{"cutoff": cutoff, "limit": budget},
		as_dict=True,
	)
	for row in rows:
		if budget <= 0:
			break
		budget -= 1
		try:
			# Re-check emptiness before the destructive delete: a user returning to
			# a just-past-grace empty could have inserted their first message
			# (committed by send_message) between the SELECT and here; deleting then
			# would orphan that fresh message and kill the live turn. commit() first
			# so this read opens a FRESH snapshot - under MariaDB's default
			# REPEATABLE READ a read inside the batch-SELECT's transaction would
			# still see the row as message-less. Nothing is pending to commit here
			# (the prior row committed or rolled back at the end of its iteration).
			frappe.db.commit()
			if frappe.db.exists(MSG, {"conversation": row.name}):
				continue
			# A 0-message chat almost never holds a session (session_key is set
			# on the first turn), but free one defensively so a hard delete never
			# strands gateway state. A gateway-delete failure leaves the row for
			# the next run rather than orphaning the session.
			if row.session_key:
				if not _delete_gateway_session(sess, row.session_key, summary, deadline):
					continue
				frappe.db.delete(CHAT_SESSION, {"session_key": row.session_key})
			frappe.delete_doc(CONV, row.name, force=True, ignore_permissions=True)
			frappe.db.commit()
			summary["empty_reaped"] += 1
		except _SweepStopped:
			raise
		except Exception:
			frappe.db.rollback()
			frappe.log_error(
				title="session_lifecycle: empty reap failed",
				message=f"conversation={row.name}\n{frappe.get_traceback()}",
			)
			summary["errors"] += 1
	return budget


def _grace_ms(entry: dict) -> int:
	"""How long this session must have been idle before it can be reaped.

	Known throwaway labels get THROWAWAY_GRACE_HOURS; everything else keeps the
	conservative ORPHAN_GRACE_HOURS. See _THROWAWAY_LABEL_PREFIXES for why the
	split is safe. An absent or non-string label falls through to the long
	grace."""
	if is_throwaway_label(entry.get("label")):
		return THROWAWAY_GRACE_HOURS * 3600 * 1000
	return ORPHAN_GRACE_HOURS * 3600 * 1000


def _reap_orphans(sess, budget: int, summary: dict, deadline: float) -> None:
	"""Part 3: chat-namespace gateway sessions no conversation references
	(title/prewarm/polish throwaways, deleted conversations), inactive past their
	grace window (per-session, see _grace_ms) and with no active run."""
	try:
		entries = sess.list_sessions()
	except Exception:
		frappe.log_error(
			title="session_lifecycle: sessions.list failed",
			message=frappe.get_traceback(),
		)
		summary["errors"] += 1
		return
	known = {
		k
		for (k,) in frappe.db.sql(
			"SELECT session_key FROM `tabJarvis Conversation` "
			"WHERE session_key IS NOT NULL AND session_key != ''"
		)
	}
	now_ms = int(time.time() * 1000)
	for entry in entries:
		if budget <= 0:
			return
		key = entry.get("key") or ""
		if _CHAT_NAMESPACE_MARKER not in key or key in known:
			continue
		from jarvis.chat.collaboration import is_collaborative_session

		if is_collaborative_session(key):
			continue
		if entry.get("hasActiveRun"):
			summary["skipped"] += 1
			continue
		updated = entry.get("updatedAt")
		if not isinstance(updated, (int, float)) or (now_ms - updated) < _grace_ms(entry):
			# No usable activity timestamp -> conservative skip; a fresh
			# throwaway or a just-created conversation session survives.
			summary["skipped"] += 1
			continue
		budget -= 1
		try:
			if _delete_gateway_session(sess, key, summary, deadline):
				# Deleted-conversation case: the lookup row may still exist.
				frappe.db.delete(CHAT_SESSION, {"session_key": key})
				frappe.db.commit()
				summary["orphans_reaped"] += 1
		except _SweepStopped:
			raise
		except Exception:
			frappe.log_error(
				title="session_lifecycle: orphan cleanup failed",
				message=f"session_key={key}\n{frappe.get_traceback()}",
			)
			summary["errors"] += 1


def _delete_gateway_session(sess, session_key: str, summary: dict, deadline: float | None = None) -> bool:
	"""Best-effort sessions.delete. False on failure so the caller leaves the bench
	pointers intact for a retry next run.

	- Already gone: success (self-heals a crash between delete and commit).
	- Timed out: counted, not logged per key; it usually finishes in the agent anyway.
	- The session changed while it was being deleted (the agent says "Retry"): counted,
	  not logged; the next run tries it again.
	- The agent cannot be reached at all: one Error Log, then the run stops, because
	  every other key would fail the same way.
	- Anything else (the refusal to delete the main session): one Error Log for the key.

	Raises ``_SweepStopped`` past the run's ``deadline`` (if given), before starting the delete."""
	from jarvis.chat.collaboration import is_collaborative_session

	if is_collaborative_session(session_key):
		return False
	if deadline is not None and time.monotonic() >= deadline:
		raise _SweepStopped("deadline")
	try:
		sess.delete_session(session_key, timeout_s=SWEEP_DELETE_TIMEOUT_S)
		return True
	except Exception as e:
		kind = _delete_failure_kind(str(e))
		if kind == "gone":
			return True
		if kind == "timeout":
			summary["timeouts"] += 1
			return False
		if kind == "busy":
			summary["busy"] = summary.get("busy", 0) + 1
			# Not an Error Log (it is retried next run), but never silent: a key the
			# agent refuses every hour while other keys are freed shows up here.
			frappe.logger("jarvis.session_lifecycle").info(
				"sessions.delete refused as busy, retried next run: session_key=%s", session_key
			)
			return False
		frappe.log_error(
			title="session_lifecycle: sessions.delete failed",
			message=f"session_key={session_key}\n{frappe.get_traceback()}",
		)
		summary["errors"] += 1
		if kind == "unreachable":
			raise _SweepStopped("agent unreachable") from e
		return False


# Failures that repeat for every key: the site cannot reach the agent's route, or the
# agent cannot reach its own gateway. A bare 401 is the route refusing this site's
# signature, a bare 404 or 405 a route the agent does not have. Any other refusal
# (a 403 gate block, a 5xx) may be about one key, so it never stops the run.
_UNREACHABLE_MARKERS = (
	"gateway connect failed",
	"connect timed out",
	"the agent route request failed",
	"the agent is not configured",
	"no plugin signing key",
)
_BARE_ROUTE_REFUSAL = re.compile(r"refused \(http (401|404|405)\)\.")


def _delete_failure_kind(message: str) -> str:
	"""Sort a sessions.delete failure: gone, busy, timeout, unreachable or other."""
	text = message.lower()
	if "not found" in text or "unknown session" in text:
		return "gone"
	# The agent refuses a delete when the session was written to after the sweep listed
	# it ("Session ... changed before deletion. Retry."). Nothing is wrong: the session
	# was just in use, and the next hourly run asks again.
	if "changed before deletion" in text:
		return "busy"
	if any(marker in text for marker in _UNREACHABLE_MARKERS) or _BARE_ROUTE_REFUSAL.search(text):
		return "unreachable"
	if "timed out" in text:
		return "timeout"
	return "other"


# --------------------------------------------------------------------------- #
# throwaway reclaim (called by the minters, not by the cron)
# --------------------------------------------------------------------------- #

# A throwaway one-shot used to call sessions.delete the instant its own turn
# returned. That is too early, and the gateway paid for it (issue #525):
#
# - stream_agent_turn returns on the run's lifecycle-end frame, but agent's
#   embedded run is still finalising the session file for a beat after that;
# - on EVERY error path stream_agent_turn RAISES while the run keeps going
#   server side (agent's run lane deliberately survives a client drop), and
#   the delete then ran from a finally with the run mid-flight;
# - prewarm's fire_agent never waits at all, so its session is by definition
#   still running when the next warm reclaims it.
#
# Deleting underneath a live run renames the session file out from under it.
# Observed on jarvis-pool-bf4097: an auto-title session deleted 194ms after its
# reply landed was RE-CREATED by the same run 113ms later (a fresh orphan the
# sweep then has to collect), and another died outright with
# "EmbeddedAttemptSessionTakeoverError: session file changed while embedded
# prompt lock was released". The failed run surfaces as a decision=surface_error
# ... next=none line that is indistinguishable in the log from a genuine
# failover failure, which is the expensive part of the bug.
#
# So ask the gateway before deleting. sessions.list -> hasActiveRun is the same
# signal _reap_orphans already trusts.
#
# PROBE FIRST, sleep only between retries. One of these callers
# (learning.polish, via learned_api's "Polish with AI" and follow-up-rephrase
# endpoints) runs INSIDE a synchronous whitelisted request, and title/polish
# hold one of only POOL_MAX_PER_GATEWAY=3 pooled connections while they do
# this. An unconditional settle would tax both on every call; a probe costs one
# sessions.list and only turns into a wait when the gateway actually says the
# run is live, which is precisely when waiting is the correct answer.
RECLAIM_PROBE_ATTEMPTS = 6
RECLAIM_PROBE_DELAY_S = 0.5

# ...but a probe alone cannot close the window, because agent ACCEPTS a run
# well before it STARTS one, and sessions.list reports "accepted, not started"
# exactly like "finished": hasActiveRun is false in both.
#
# Measured on jarvis-pool-bf4097, 269 sessions, as the gap between the session
# file's creation stamp (the sessions.create the bench issues immediately before
# it fires) and the run's own session.started trajectory event:
#
#     p50 0.67s   p90 2.90s   p95 4.84s   (86 over 1s, 25 over 3s)
#
# So for a median 670ms after a fire-and-forget the gateway will happily tell a
# reclaim "no run here", and the reclaim deletes the session out from under a
# run that is about to start. That is a check-then-act race, and no amount of
# probing fixes it: the probe is reading a signal that has not been written yet.
#
# What closes it is a caller that knows it never saw the run END. For those, a
# "no active run" answer is only believed once RUN_START_GRACE_S has passed
# since the fire, OR once a probe has actually caught the run active (positive
# evidence beats the clock - see `seen_active`). Callers that DID watch the run
# reach its terminal frame pass no fire time and keep the immediate reclaim.
#
# Sized just past the p95 above. We do not WAIT this out - waiting would tax
# polish's synchronous request for nothing - we simply decline to guess and let
# the orphan sweep collect it, which is the same trade the rest of this function
# already makes.
RUN_START_GRACE_S = 5.0


def reclaim_throwaway_session(
	sess,
	session_key: str,
	*,
	logger_name: str,
	fired_at: float | None = None,
) -> bool:
	"""Delete a throwaway session once the gateway stops reporting a run on it.

	Probes immediately, then re-checks after ``RECLAIM_PROBE_DELAY_S`` up to
	``RECLAIM_PROBE_ATTEMPTS`` times. Returns True when the session was deleted,
	False when it was left behind - still busy, not started yet, or the gateway
	would not answer.

	``fired_at`` is the wall-clock ``time.time()`` at which the run was fired,
	and MUST be passed by any caller that did not watch that run reach its
	terminal frame: prewarm (fire-and-forget by construction) and title/polish
	on the path where ``stream_agent_turn`` raised. It marks the answer
	"no active run" as untrustworthy until ``RUN_START_GRACE_S`` has elapsed,
	which is what keeps a not-yet-started run from being deleted. Callers that
	consumed the stream to its end pass nothing and reclaim immediately, as
	before - there is no unstarted run to protect.

	Leaving it behind is safe and deliberate: every throwaway label carries a
	``THROWAWAY_GRACE_HOURS`` grace and its own ``ORPHAN_BATCH_MAX`` budget in
	the hourly sweep above, so a skipped reclaim costs a delayed collection, not
	a leak. Killing a live run to hit the budget would be the worse trade - that
	is the whole defect this function exists to remove.

	RESIDUAL: ``hasActiveRun`` is the strongest finished-signal the gateway
	exposes, so a session agent has stopped counting as active but is still
	writing to would still be deleted underneath. Every case actually observed
	on jarvis-pool-bf4097 had the run's lane demonstrably still working when the
	delete landed (it re-created the session file afterwards), so the probe
	covers them; the sweep covers whatever it does not. On the start side, a run
	that takes longer than ``RUN_START_GRACE_S`` to appear is still exposed - 5%
	of the measured sample - and the sweep is the backstop there too.

	Never raises: every caller is a best-effort path whose real work is already
	done by the time it reclaims."""
	if not session_key or not isinstance(session_key, str):
		return False
	from jarvis.chat.collaboration import is_collaborative_session

	if is_collaborative_session(session_key):
		return False
	log = frappe.logger(logger_name)
	# Before this instant an idle answer only means "the run has not started
	# yet". 0.0 (no fire time given) => the caller saw the run end, trust at once.
	#
	# The isinstance check is not decoration: the arithmetic below sits OUTSIDE
	# the per-probe try, so a caller that ever handed over a non-numeric fire
	# time (a str from a cache round-trip, say) would raise straight through the
	# "never raises" contract every caller here relies on.
	trust_idle_after = (
		fired_at + RUN_START_GRACE_S if isinstance(fired_at, (int, float)) and fired_at else 0.0
	)
	seen_active = False
	for attempt in range(RECLAIM_PROBE_ATTEMPTS):
		try:
			if sess.is_run_active(session_key):
				# Positive evidence the run exists. Every later idle answer is now
				# a real finished-signal, so the grace above stops applying.
				seen_active = True
			elif seen_active or time.time() >= trust_idle_after:
				sess.delete_session(session_key)
				return True
		except Exception:
			# A gateway blip during probe or delete: hand it to the sweep
			# rather than retrying a delete whose outcome we cannot read.
			log.debug("throwaway session reclaim failed key=%s", session_key, exc_info=True)
			return False
		if attempt < RECLAIM_PROBE_ATTEMPTS - 1:
			time.sleep(RECLAIM_PROBE_DELAY_S)
	log.debug("throwaway session not confirmed finished, left for the sweep key=%s", session_key)
	return False


# --------------------------------------------------------------------------- #
# Stranded skill-autorun reaper (skill "Approve & run", design §3.4) — hourly cron
# --------------------------------------------------------------------------- #
#
# An approved skill run stamps ``Jarvis Conversation.skill_autorun=1`` and slides
# ``skill_autorun_at`` forward on each covered write. Every terminal chokepoint
# (``turn_message_binding.on_terminal_turn``) clears the flag when the run ends -
# UNLESS the worker dies mid-run: then no terminal fires, the sliding timestamp
# FREEZES, and the flag sits durably 1. That is safe (nothing auto-runs unless a
# NEW turn dispatches, and the gate's inline TTL check parks a covered write once
# the frozen timestamp is older than ``_SKILL_AUTORUN_IDLE_S``), but the flag is
# now dead weight the terminal clears will never collect. This reaper is the
# backstop that clears it - the durable equivalent of the macro reaper, for a
# chat that has no Jarvis Macro Run row to key on.

# The reaper acts only once the frozen (or absent) ``skill_autorun_at`` is older
# than THIS window, which MUST be >= the gate's ``_SKILL_AUTORUN_IDLE_S``: a flag
# already past that TTL cannot auto-run anyway (the gate parks the write instead,
# api.py), so clearing it strands nothing live. We use 2x the gate TTL for a full
# extra-TTL safety margin PAST that no-auto-run point, so the reaper never races a
# flag that has only just crossed the auto-run horizon. ``_SKILL_AUTORUN_IDLE_S`` is
# read lazily inside the sweep (api is a heavy module - no import-time coupling from
# this scheduler module).
_REAP_AUTORUN_TTL_MULTIPLE = 2

# Per-run cap so a backlog of stranded flags drains over a few hourly ticks rather
# than one long sweep. A stranded flag needs a worker death mid-run, so this is
# generous headroom, not a hot path.
_REAP_AUTORUN_BATCH_MAX = 200


def _skill_autorun_ttl_s() -> int:
	"""The gate's sliding-TTL horizon (``api._SKILL_AUTORUN_IDLE_S``), read lazily so
	this scheduler module never imports the heavy ``api`` module at load time. The reap
	window is a MULTIPLE of this (see ``_REAP_AUTORUN_TTL_MULTIPLE``), keeping the
	reaper's cutoff provably >= the point past which a flag can no longer auto-run."""
	from jarvis.api import _SKILL_AUTORUN_IDLE_S

	return _SKILL_AUTORUN_IDLE_S


def reap_stranded_skill_autorun() -> int:
	"""Hourly cron: clear a STRANDED ``skill_autorun`` flag - an approved skill run whose
	worker died mid-run, so no terminal clear (``on_terminal_turn``) ever fired and its
	sliding ``skill_autorun_at`` froze. Returns how many were cleared. Runs as the
	scheduler (Administrator); never raises out; best-effort per candidate (one bad row
	must not abort the sweep).

	Distinct from the macro reaper (``macros.reap_stale_macro_runs``): a skill chat has
	no ``Jarvis Macro Run`` row to key on, so this scans the conversation flag directly.
	It reuses that reaper's discipline - a cheap SQL scan, then a per-candidate re-read
	under a redis lock before acting.

	THREE discriminators, ALL required (any one alone would reap something LIVE):

	1. **No live turn** - the exact ``NOT EXISTS (Jarvis Chat Message streaming=1 OR
	   recovering=1)`` predicate ``_free_idle_sessions`` uses. A ``recovering=1`` turn
	   that legitimately resumes an approved run and keeps auto-executing is CORRECT,
	   not stranded (design §3.4 worker-death), and must be left alone.
	2. **Stale sliding timestamp** - ``skill_autorun_at`` older than the reap window
	   (>= the gate TTL, see ``_REAP_AUTORUN_TTL_MULTIPLE``) OR NULL. A NULL timestamp is
	   reapable by design: a flag with no timestamp is malformed and cannot auto-run
	   (the gate parks a covered write on a missing timestamp), so it is stranded.
	3. **No pending card** - a per-candidate Python re-check (the tokens live in redis,
	   not SQL-joinable). A run PAUSED on a parked destructive / ``create_custom_skill``
	   card is a legitimate pause that resumes on confirm, NOT a stranded run, so its
	   flag is KEPT (mirrors ``on_terminal_turn``'s predicate + the gate's strict-conv
	   filter, ``turn_message_binding._has_pending_card``).

	Each candidate is re-read UNDER a per-conversation redis lock and re-checked against
	ALL THREE discriminators (matching ``reap_stale_macro_runs`` re-read-under-lock), so a
	run that came back to life between the scan and here - a slide, a fresh turn, a new
	card - is left alone rather than cleared out from under itself."""
	reap_after_s = _REAP_AUTORUN_TTL_MULTIPLE * _skill_autorun_ttl_s()
	cutoff = frappe.utils.add_to_date(frappe.utils.now_datetime(), seconds=-reap_after_s)
	candidates = _stranded_autorun_candidates(cutoff)
	if not candidates:
		return 0
	from jarvis._redis_lock import redis_lock
	from jarvis.chat import turn_message_binding

	reaped = 0
	for conv in candidates:
		try:
			with redis_lock(f"jarvis_skill_autorun:{conv}", timeout_s=60, blocking_timeout_s=0.0) as acquired:
				if not acquired:
					# No writer ever takes this lock - the gate's slide/clear
					# (_skill_autorun_slide / _skill_autorun_clear) write straight through
					# without it. This is reaper-VS-reaper only: another sweep (e.g. an
					# overrunning previous run, or a manual bench execute) is already
					# working this conversation right now. Leave it for the next sweep;
					# the real correctness guards are the 2x-TTL cutoff, _has_live_turn,
					# and the FOR UPDATE re-read below.
					continue
				# REPEATABLE-READ discipline (matching reap_stale_macro_runs): commit to
				# close the scan snapshot so the FOR UPDATE read below sees the row as it
				# is NOW, not as this connection first saw it during the scan.
				frappe.db.commit()
				cur = frappe.db.get_value(
					CONV,
					conv,
					["skill_autorun", "skill_autorun_at", "owner"],
					as_dict=True,
					for_update=True,
				)
				# Re-check ALL THREE discriminators under the lock; if ANY no longer holds
				# the run came back to life since the scan - leave it, and commit to release
				# the row lock (the snapshot was stale).
				if (
					not cur
					or not cur.skill_autorun
					or not _autorun_is_stale(cur.skill_autorun_at, cutoff)
					or _has_live_turn(conv)
					or turn_message_binding._has_pending_card(cur.owner, conv)
				):
					frappe.db.commit()
					continue
				# clear_skill_autorun writes the row we hold FOR UPDATE and commits,
				# releasing the lock; it is idempotent (0->0 no-op) and never raises.
				turn_message_binding.clear_skill_autorun(conv)
				reaped += 1
		except Exception:
			# Roll back the open FOR UPDATE read explicitly so its row lock / any
			# half-applied state cannot ride to the NEXT candidate's commit.
			frappe.db.rollback()
			frappe.log_error(
				title="session_lifecycle: skill_autorun reaper row failed",
				message=f"conversation={conv}\n{frappe.get_traceback()}",
			)
	if reaped:
		frappe.logger("jarvis.skill_autorun").info(f"reaped {reaped} stranded skill_autorun flags")
	return reaped


def _stranded_autorun_candidates(cutoff) -> list[str]:
	"""Conversations whose approved-run flag looks stranded: ``skill_autorun=1``, a stale
	or NULL sliding timestamp, and NO live turn (the exact ``_free_idle_sessions``
	live-turn ``NOT EXISTS`` predicate). Its own function so the re-read-under-lock can be
	exercised against a deliberately stale candidate snapshot in tests (mirrors
	``macros._stale_run_candidates``)."""
	return frappe.db.sql_list(
		"""
		SELECT c.name
		FROM `tabJarvis Conversation` c
		WHERE c.skill_autorun = 1
		  AND (c.skill_autorun_at IS NULL OR c.skill_autorun_at < %(cutoff)s)
		  AND NOT EXISTS (
			SELECT 1 FROM `tabJarvis Chat Message` m
			WHERE m.conversation = c.name
			  AND (m.streaming = 1 OR m.recovering = 1)
		  )
		ORDER BY c.skill_autorun_at ASC
		LIMIT %(limit)s
		""",
		{"cutoff": cutoff, "limit": _REAP_AUTORUN_BATCH_MAX},
	)


def _autorun_is_stale(skill_autorun_at, cutoff) -> bool:
	"""True iff the approved-run flag is past the reap window. A NULL timestamp counts as
	stale by design: a flag with no sliding timestamp is malformed (nothing to auto-run
	from - the gate parks on a missing timestamp) and must be reapable."""
	if not skill_autorun_at:
		return True
	return frappe.utils.get_datetime(skill_autorun_at) < cutoff


def _has_live_turn(conversation: str) -> bool:
	"""True iff an in-flight turn is streaming or recovering for ``conversation`` - the
	exact predicate ``_free_idle_sessions`` NOT EXISTS uses, re-checked per candidate
	under the lock. A ``recovering=1`` turn that resumes an approved run and keeps
	auto-executing is CORRECT (design §3.4 worker-death), so its flag is never reaped."""
	return bool(
		frappe.db.sql(
			"""
			SELECT 1 FROM `tabJarvis Chat Message` m
			WHERE m.conversation = %(c)s AND (m.streaming = 1 OR m.recovering = 1)
			LIMIT 1
			""",
			{"c": conversation},
		)
	)


def _request_autorun_ttl_s() -> int:
	"""The gate's request-scoped sliding-TTL horizon (``api._REQUEST_AUTORUN_TTL_S``), read
	lazily so this scheduler module never imports the heavy ``api`` module at load time."""
	from jarvis.api import _REQUEST_AUTORUN_TTL_S

	return _REQUEST_AUTORUN_TTL_S


def reap_stranded_request_autorun() -> int:
	"""Hourly cron: clear a STRANDED ``request_autorun`` flag - a request-scoped "confirm
	all" run (design Layer B) whose worker died mid-request, so no reset fired and its
	sliding ``request_autorun_at`` froze. Returns how many were cleared. Runs as the
	scheduler (Administrator); never raises out; best-effort per candidate.

	The twin of :func:`reap_stranded_skill_autorun` for the request-scoped flag, with the
	SAME three discriminators (no live turn, stale/NULL timestamp, no pending card - a run
	PAUSED on a brake card is a legit pause, not stranded) and the same re-read-under-lock
	discipline. Distinct lock name so the two reapers never contend on one conversation."""
	reap_after_s = _REAP_AUTORUN_TTL_MULTIPLE * _request_autorun_ttl_s()
	cutoff = frappe.utils.add_to_date(frappe.utils.now_datetime(), seconds=-reap_after_s)
	candidates = _stranded_request_autorun_candidates(cutoff)
	if not candidates:
		return 0
	from jarvis import api
	from jarvis._redis_lock import redis_lock
	from jarvis.chat import turn_message_binding

	reaped = 0
	for conv in candidates:
		try:
			with redis_lock(
				f"jarvis_request_autorun:{conv}", timeout_s=60, blocking_timeout_s=0.0
			) as acquired:
				if not acquired:
					continue
				# Close the scan snapshot so the FOR UPDATE read sees the row as it is NOW.
				frappe.db.commit()
				cur = frappe.db.get_value(
					CONV,
					conv,
					["request_autorun", "request_autorun_at", "owner"],
					as_dict=True,
					for_update=True,
				)
				# Re-check ALL THREE discriminators under the lock; if any no longer holds the
				# run came back to life since the scan - leave it (commit to release the lock).
				if (
					not cur
					or not cur.request_autorun
					or not _autorun_is_stale(cur.request_autorun_at, cutoff)
					or _has_live_turn(conv)
					or turn_message_binding._has_pending_card(cur.owner, conv)
				):
					frappe.db.commit()
					continue
				# _request_autorun_clear writes the row we hold FOR UPDATE and commits, releasing
				# the lock; it is idempotent (0->0 no-op) and never raises.
				api._request_autorun_clear(conv)
				reaped += 1
		except Exception:
			frappe.db.rollback()
			frappe.log_error(
				title="session_lifecycle: request_autorun reaper row failed",
				message=f"conversation={conv}\n{frappe.get_traceback()}",
			)
	if reaped:
		frappe.logger("jarvis.request_autorun").info(f"reaped {reaped} stranded request_autorun flags")
	return reaped


def _stranded_request_autorun_candidates(cutoff) -> list[str]:
	"""Conversations whose request-scoped flag looks stranded: ``request_autorun=1``, a stale
	or NULL sliding timestamp, and NO live turn. Its own function so the re-read-under-lock
	can be exercised against a deliberately stale candidate snapshot in tests."""
	return frappe.db.sql_list(
		"""
		SELECT c.name
		FROM `tabJarvis Conversation` c
		WHERE c.request_autorun = 1
		  AND (c.request_autorun_at IS NULL OR c.request_autorun_at < %(cutoff)s)
		  AND NOT EXISTS (
			SELECT 1 FROM `tabJarvis Chat Message` m
			WHERE m.conversation = c.name
			  AND (m.streaming = 1 OR m.recovering = 1)
		  )
		ORDER BY c.request_autorun_at ASC
		LIMIT %(limit)s
		""",
		{"cutoff": cutoff, "limit": _REAP_AUTORUN_BATCH_MAX},
	)


# --------------------------------------------------------------------------- #
# Action-card DELIVERY health (AC-detect / plan-check B-8)
# --------------------------------------------------------------------------- #
# The invisible-submit-card bug slipped through because NOTHING measured whether a
# minted card actually reached the screen. These constants + reconcile_action_cards
# close that: a scheduled gauge of open + stranded cards, alerted past a threshold,
# plus the immediate per-event action_card_rescue signal from a user-driven re-check
# (jarvis.chat.actions_api.list_pending_confirmations source in pill/menu/recheck/typed).

# Grace past a card's own expires_at before a still-"pending" row counts as stranded
# (never race a just-expired card).
_STRANDED_BUFFER_S = 600
# Rolling window: only count rows that expired within this span, so "stranded" is a
# RATE over recent history, not a monotonic backlog of every card ever left unresolved
# (naturally-expired cards are never flipped server-side, so the pending population only
# grows - the window is what keeps this a rate).
_STRANDED_WINDOW_S = 7 * 86400
# Scan cap (bounds the RETURNED rows + the per-row peek count; NOT the rows examined -
# see the index patch v2_20_action_card_pending_index that makes the scan a range seek).
_RECONCILE_SCAN_MAX = 1000
# Alert threshold (tunable, and MEANT to be tuned per tenant). stranded: see the docstring
# - it CONFLATES real delivery failures with user-abandoned cards, so its baseline is
# tenant-specific; a spike above baseline is the signal, and the once-a-day-deduped alert
# is a coarse backstop to the hourly logged metric + the precise action_card_rescue signal.
# The open-card alert is AGE-based, not a total count (a busy bench is not a fault): the
# pending-action reconciler's ``cards_aged`` (jarvis.chat.pending_actions._reconcile).
_STRANDED_ALERT = 50
_ACTION_CARD_ALERT_TITLE = "action-card health threshold exceeded"
# Dedup the threshold alert to ~once a day (mirrors turn_recovery.recovery_rate_watch):
# a sustained over-threshold bench must not mint one Error Log (and email) every hour.
_ACTION_CARD_ALERT_DEDUPE_HOURS = 24


def reconcile_action_cards() -> dict:
	"""Hourly cron: MEASURE + alert on action-card delivery health (AC-detect). Two
	signals, both logged to the greppable jarvis.chat.latency channel:
	  * cards_open - the live count of open confirmation cards across both stores (logged,
	    never alerted on: the age-based alert is the pending-action reconciler's).
	  * stranded   - durable role="tool" tool_status="pending" action-rows whose Redis
	    token is already DEAD and that expired between _STRANDED_BUFFER_S and
	    _STRANDED_WINDOW_S ago. Such a row never reached a terminal (confirm/discard/
	    cancel all flip it OFF "pending"), so it CONFLATES two populations we cannot
	    tell apart from the DB: (a) a real delivery failure - the invisible-card bug,
	    the target signal - and (b) a card the user simply saw and ABANDONED until the
	    TTL lapsed (ordinary behaviour; never flipped server-side). So `stranded` is a
	    coarse health gauge, NOT a pure miss count - watch a SPIKE vs the bench's
	    baseline. The precise per-miss signal is action_card_rescue (a manual re-check
	    that surfaced a card). Client-side expiry (get_conversation) already renders
	    these rows correctly; this is only the measurement.
	Time-to-detect for a mass recurrence: <= the hourly cadence via the gauge; immediate
	via the (user-triggered) rescue signal. Runs as the scheduler (Administrator); never
	raises out. Its one write is ``_repair_orphaned_rows`` (pending-action rows only).
	A pending-action card never expires, so ``stranded`` measures legacy rows only."""
	from jarvis.chat import pending_confirm
	from jarvis.chat.latency import get_logger

	try:
		open_n = pending_confirm.cards_open_gauge()
	except Exception:
		open_n = 0
	try:
		repaired = _repair_orphaned_rows()
	except Exception:
		frappe.db.rollback()
		repaired = 0
		frappe.log_error(title="jarvis.action_cards.orphan_repair_failed", message=frappe.get_traceback())

	now = frappe.utils.now_datetime()
	old = frappe.utils.add_to_date(now, seconds=-_STRANDED_BUFFER_S)
	floor = frappe.utils.add_to_date(now, seconds=-_STRANDED_WINDOW_S)
	stranded = 0
	scan_ok = True
	try:
		candidates = frappe.db.sql(
			"""
			SELECT tool_call_id FROM `tabJarvis Chat Message`
			WHERE role = 'tool' AND tool_status = 'pending'
			  AND expires_at < %(old)s AND expires_at >= %(floor)s
			ORDER BY expires_at DESC LIMIT %(limit)s
			""",
			{"old": old, "floor": floor, "limit": _RECONCILE_SCAN_MAX},
			as_dict=True,
		)
		for row in candidates:
			token = row.get("tool_call_id")
			# A row whose token is still READABLE is a legit in-flight card (we raced its
			# expires_at), NOT stranded; only a DEAD (absent) token counts. strict=True is
			# load-bearing: the default swallowing peek returns None on a Redis OUTAGE too,
			# which would count every row as dead and fabricate a false alert during the
			# incident. strict=True raises instead, so `except` fails toward NOT counting.
			# (A malformed row with no token can't be a confirmable card, so it is skipped -
			# an accepted, mint-can't-produce edge, not a stranded miss.)
			try:
				dead = bool(token) and pending_confirm.peek(token, strict=True) is None
			except Exception:
				dead = False
			if dead:
				stranded += 1
	except Exception:
		scan_ok = False
		frappe.log_error(title="reconcile_action_cards scan", message=frappe.get_traceback())

	# Tail is best-effort: an isolated scheduled job (one per scheduler_events entry), so an
	# exception here fails only this tick, but wrap it so a logging/DB hiccup never raises out.
	try:
		# On a failed scan, log stranded="err" rather than a misleading "0" healthy reading.
		get_logger().info(
			"action_card_health cards_open=%d stranded=%s repaired=%d",
			open_n,
			stranded if scan_ok else "err",
			repaired,
		)
		# Only weigh stranded when the scan actually ran (a failed scan logged its own error).
		over = scan_ok and stranded > _STRANDED_ALERT
		if over and not _action_card_alert_deduped(now):
			frappe.log_error(
				title=_ACTION_CARD_ALERT_TITLE,
				message=(
					f"cards_open={open_n}; "
					f"stranded={stranded if scan_ok else 'err'} in the last "
					f"{_STRANDED_WINDOW_S // 86400}d (alert>{_STRANDED_ALERT}).\n"
					f"'stranded' = pending action-rows that never reached a terminal; it CONFLATES a "
					f"real delivery failure (the invisible-card bug) with cards a user simply abandoned "
					f"until expiry, so a chronic count is usually benign - investigate a SPIKE vs this "
					f"bench's baseline, and tune the thresholds per tenant.\n"
					f"Diagnose: grep the jarvis.chat.latency log for 'action_card_rescue' (the precise "
					f"delivery-miss signal, carrying the conversation) and 'action_card_health' (the "
					f"hourly trend). Thresholds live in jarvis/chat/session_lifecycle.py."
				),
			)
	except Exception:
		pass
	return {"cards_open": open_n, "stranded": stranded, "repaired": repaired}


def _repair_orphaned_rows() -> int:
	"""Flip a pending display row whose pending action is terminal, or gone, to its chip
	(never while it is Executing: its own final write settles it). The era is decided by
	pending-action existence (``tool_call_id`` = its name); a row with no pending action
	is one only when it carries no expiry, since legacy rows always do (the PR-3b patch
	owns those)."""
	from jarvis import api
	from jarvis.chat.pending_actions import outcome_for, settle
	from jarvis.chat.pending_actions._store import EXECUTED, table_ready

	if not table_ready():
		return 0
	rows = frappe.db.sql(
		"""SELECT m.conversation, m.tool_name, m.tool_call_id, pa.name AS pa, pa.status,
			pa.reason_code, pa.settled
		FROM `tabJarvis Chat Message` m
		LEFT JOIN `tabJarvis Pending Action` pa ON pa.name = m.tool_call_id AND pa.kind = 'chat'
		WHERE m.role = 'tool' AND m.tool_status = 'pending' AND IFNULL(m.tool_call_id, '') != ''
		  AND ((pa.name IS NOT NULL AND pa.status NOT IN ('Pending', 'Executing'))
		    OR (pa.name IS NULL AND m.expires_at IS NULL))
		LIMIT %(limit)s""",
		{"limit": _RECONCILE_SCAN_MAX},
		as_dict=True,
	)
	repaired = 0
	for r in rows:
		try:
			if r.pa and not r.settled:
				settle(r.pa)
				continue
			outcome = outcome_for(r.status, r.reason_code, r.tool_name) if r.pa else "unknown"
			api.persist_tool_receipt(
				r.conversation,
				r.tool_name or "",
				{},
				{"ok": True} if r.status == EXECUTED else None,
				action_outcome=outcome,
				flip_token=r.tool_call_id,
			)
			repaired += 1
		except Exception:
			frappe.db.rollback()
			frappe.log_error(title="jarvis.action_cards.row_repair_failed", message=frappe.get_traceback())
	return repaired


def _action_card_alert_deduped(now) -> bool:
	"""True when an action-card health alert was already raised within the dedup window,
	so the caller skips re-alerting. Mirrors turn_recovery.recovery_rate_watch: query the
	Error Log by title (stored in ``method``). Fails toward NOT deduping (i.e. toward
	alerting) if the lookup itself errors - an alarm should err on the side of firing."""
	try:
		since = frappe.utils.add_to_date(now, hours=-_ACTION_CARD_ALERT_DEDUPE_HOURS)
		existing = frappe.db.sql(
			"SELECT name FROM `tabError Log` WHERE method = %(t)s AND creation >= %(s)s LIMIT 1",
			{"t": _ACTION_CARD_ALERT_TITLE, "s": since},
		)
		return bool(existing)
	except Exception:
		return False
