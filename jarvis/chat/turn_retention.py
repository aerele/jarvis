"""Daily cleanup of old, settled Jarvis Chat Turn rows and their Jarvis Turn Effect rows.

Every reply leaves one Turn row and about 11 Effect rows, and nothing removed them, so the
pump's working tables grew without end. Messages and Conversations are the permanent chat
record and are never touched here.

A Turn is deleted only when nothing can still read it (audit of every reader, 2026-12-22):
- settled as done or cancelled; errored turns stay (support reports quote their run id)
- finished more than ``keep_finished_turns_days`` ago (Jarvis Settings, 0 = keep forever)
- not a shared-chat turn (collaboration reads, usage gates and retire checks use them)
- its chat has a newer turn (retry, macro summary and file-box read the newest one)
- its reply is not streaming or recovering (the sidebar uses the owning turn to hide a
  stale streaming flag) and is not a failed reply, nor the turn seeded by the user message
  just before a failed reply (retry reads that turn's stored payload)
- no macro run is live in its chat
- every Effect row of it is done
"""

import frappe

TURN = "Jarvis Chat Turn"
EFFECT = "Jarvis Turn Effect"
DEFAULT_KEEP_DAYS = 30
MIN_KEEP_DAYS = 7
BATCH_SIZE = 2000
MAX_BATCHES_PER_RUN = 25
LIVE_MACRO_STATES = ("queued", "running", "waiting_capacity", "waiting_report")


def purge_old_turns() -> int:
	"""Daily scheduler job. Deletes at most BATCH_SIZE * MAX_BATCHES_PER_RUN turns per run, so
	a big backlog drains over several days. Returns the number of turns deleted."""
	days = keep_days()
	if not days:
		return 0
	cutoff = frappe.utils.add_days(frappe.utils.now_datetime(), -days)
	deleted = 0
	for _ in range(MAX_BATCHES_PER_RUN):
		names = _deletable_turns(cutoff, BATCH_SIZE)
		if not names:
			break
		_delete_batch(names)
		deleted += len(names)
		if len(names) < BATCH_SIZE:
			break
	return deleted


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
	return max(days, MIN_KEEP_DAYS)


def _delete_batch(names: list[str]) -> None:
	"""Effects first, then their turns, by primary key, as one committed unit.

	Commit per batch (a batch repair): one transaction over the whole run would hold row
	locks on the pump's hot tables for minutes. A failed batch rolls back whole, so no turn
	is left without the effects it had, and the next run retries it."""
	try:
		frappe.db.delete(EFFECT, {"turn": ["in", names]})
		frappe.db.delete(TURN, {"name": ["in", names]})
		frappe.db.commit()  # batch repair: release the locks before the next batch
	except Exception:
		frappe.db.rollback()
		raise


def _deletable_turns(cutoff, limit: int) -> list[str]:
	# Raw SQL: correlated NOT EXISTS checks against five tables; frappe.qb cannot express
	# the "user message just before a failed reply" lookup.
	return frappe.db.sql_list(
		"""
		SELECT t.name FROM `tabJarvis Chat Turn` t
		WHERE t.state IN ('done', 'cancelled')
		  AND COALESCE(t.done_at, t.modified) < %(cutoff)s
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
		  AND NOT EXISTS (
				SELECT 1 FROM `tabJarvis Turn Effect` e
				WHERE e.turn = t.name AND e.status != 'done'
		  )
		LIMIT %(limit)s
		""",
		{"cutoff": cutoff, "limit": limit, "live_macro": LIVE_MACRO_STATES},
	)
