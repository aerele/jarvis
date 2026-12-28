"""Daily cleanup of old, settled Jarvis Chat Turn rows and their Jarvis Turn Effect rows.

Every reply leaves one Turn row and about 11 Effect rows, and nothing removed them, so the
pump's working tables grew without end. Messages and Conversations are the permanent chat
record and are never touched here.

A Turn is deleted only when nothing can still read it (audit of every reader, 2026-12-23):
- settled as done or cancelled; errored turns stay (support reports quote their run id)
- finished (``done_at``) more than ``keep_finished_turns_days`` ago (Jarvis Settings, 0 =
  keep forever); a turn without ``done_at`` is kept
- not a shared-chat turn (collaboration reads, usage gates and retire checks use them)
- its chat has a newer turn (retry, macro summary and file-box read the newest one)
- its reply is not streaming or recovering (the sidebar uses the owning turn to hide a
  stale streaming flag) and is not a failed reply, nor the turn seeded by the user message
  just before a failed reply (retry reads that turn's stored payload)
- no macro run is live in its chat
- every Effect row of it is done
"""

import time

import frappe

TURN = "Jarvis Chat Turn"
EFFECT = "Jarvis Turn Effect"
DEFAULT_KEEP_DAYS = 30
MIN_KEEP_DAYS = 7
MAX_KEEP_DAYS = 36500  # a bigger number makes the cutoff date invalid
BATCH_SIZE = 2000
MAX_BATCHES_PER_RUN = 25
# Daily jobs go to the default queue. On a small site the worker that takes it also
# serves chat jobs: stop early rather than hold it. A backlog drains over the next days.
MAX_RUN_SECONDS = 60


def purge_old_turns() -> int:
	"""Daily scheduler job. Deletes at most BATCH_SIZE * MAX_BATCHES_PER_RUN turns, and stops
	after MAX_RUN_SECONDS, so a big backlog drains over several days. Returns the count."""
	days = keep_days()
	if not days:
		return 0
	cutoff = frappe.utils.add_days(frappe.utils.now_datetime(), -days)
	deadline = time.monotonic() + MAX_RUN_SECONDS
	deleted, stopped = 0, "failed"
	try:
		for _ in range(MAX_BATCHES_PER_RUN):
			names = _deletable_turns(cutoff, BATCH_SIZE)
			if names:
				_delete_batch(names)
				deleted += len(names)
			if len(names) < BATCH_SIZE:
				stopped = "nothing_left"
				break
			if time.monotonic() > deadline:
				stopped = "time_limit"
				break
		else:
			stopped = "batch_limit"
	finally:
		_log_run(days, deleted, stopped)
	return deleted


def _log_run(days: int, deleted: int, stopped: str) -> None:
	"""One line per run in the chat latency log (always at INFO): deleted rows cannot be
	restored, so each run records how many went and why it stopped."""
	try:
		from jarvis.chat.latency import get_logger

		get_logger().info(
			"turn_retention purge keep_days=%s deleted=%s stopped=%s", days, deleted, stopped
		)
	except Exception:
		pass


def keep_days() -> int:
	"""Days to keep settled turns. 0 = keep forever.

	Reads the raw tabSingles value, like ``session_lifecycle._retention_days``: a Single
	default is not backfilled on migrate, and ``get_single_value`` turns an unset Int into
	0, which would read as "off". Unset means the default."""
	rows = frappe.db.sql(
		"SELECT value FROM `tabSingles` WHERE doctype = 'Jarvis Settings' AND field = 'keep_finished_turns_days'"
	)
	raw = rows[0][0] if rows else None
	if raw is None or raw == "":
		return DEFAULT_KEEP_DAYS
	days = frappe.utils.cint(raw)
	if days <= 0:
		return 0
	return min(max(days, MIN_KEEP_DAYS), MAX_KEEP_DAYS)


def _delete_batch(names: list[str]) -> None:
	"""Effects first, then their turns, by primary key, as one committed unit.

	Commit per batch (a batch repair): one transaction over the whole run would hold row
	locks on the pump's hot tables for minutes. A failed batch rolls back whole, so no turn
	is left without the effects it had, and the next run retries it."""
	try:
		frappe.db.delete(EFFECT, {"turn": ["in", names]})
		frappe.db.delete(TURN, {"name": ["in", names]})
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- batch repair: free locks per batch
	except Exception:
		frappe.db.rollback()
		raise


def _live_macro_states() -> tuple[str, ...]:
	"""The macro engine's own list, plus ``queued``: a queued run is not live for the
	engine yet, but it will read its chat's turns."""
	from jarvis.chat import macros  # late: macros loads most of the chat package

	return ("queued", *macros._LIVE_RUN_STATUSES)


def _deletable_turns(cutoff, limit: int) -> list[str]:
	# Raw SQL, because the plan depends on the exact form of these correlated checks. The
	# effect check is a correlated NOT IN on purpose: MariaDB 12 plans the same NOT EXISTS
	# as a full scan of the effect table (11 s per batch at 10M rows), while NOT IN uses the
	# ``turn`` index (0.02 s). IFNULL: an effect with no status counts as not done.
	return frappe.db.sql_list(
		"""
		SELECT t.name FROM `tabJarvis Chat Turn` t
		WHERE t.state IN ('done', 'cancelled')
		  AND t.done_at < %(cutoff)s
		  AND IFNULL(t.collaboration_binding, '') = ''
		  AND EXISTS (
				SELECT 1 FROM `tabJarvis Chat Turn` n
				WHERE n.conversation = t.conversation AND n.creation > t.creation
		  )
		  AND NOT EXISTS (
				SELECT 1 FROM `tabJarvis Chat Message` a
				WHERE a.name = t.assistant_message
				  AND (a.streaming = 1 OR a.recovering = 1 OR IFNULL(a.error, '') != '')
		  )
		  AND NOT EXISTS (
				SELECT 1 FROM `tabJarvis Chat Message` f
				WHERE f.conversation = t.conversation AND f.role = 'assistant'
				  AND IFNULL(f.error, '') != ''
				  AND t.seed_message = (
						SELECT u.name FROM `tabJarvis Chat Message` u
						WHERE u.conversation = f.conversation AND u.role = 'user' AND u.seq < f.seq
						ORDER BY u.seq DESC LIMIT 1
				  )
		  )
		  AND NOT EXISTS (
				SELECT 1 FROM `tabJarvis Macro Run` r
				WHERE r.conversation = t.conversation AND r.status IN %(live_macro)s
		  )
		  AND t.name NOT IN (
				SELECT e.turn FROM `tabJarvis Turn Effect` e
				WHERE e.turn = t.name AND IFNULL(e.status, '') != 'done'
		  )
		LIMIT %(limit)s
		""",
		{"cutoff": cutoff, "limit": limit, "live_macro": _live_macro_states()},
	)
