"""Scheduled macro runs.

A five-minute cron (``jarvis.hooks.scheduler_events``) calls :func:`run_due_macros`,
which fires every enabled macro whose ``next_run_at`` has passed — running it as
the macro's owner (so the result conversation is theirs) and advancing
``next_run_at`` for the next occurrence. The sweep was hourly, so a macro set for
10:15 started at 11:00 and read as "never triggered" (admin-v2#675). A slot that
FAILED is retried 55 minutes later, not on every sweep (``_retry_later``). Modeled on
``jarvis.chat.stale_scan.scan_and_mark_errored``, hardened to match
``jarvis.chat.agent_scheduler``:

* **#469** — a fail-closed identity guard: an unattended turn never binds to
  ``Administrator``, ``Guest`` or a disabled user.
* **#471** — every outcome is DURABLE and honest. A slot that did not produce a
  run writes a ``failed`` ``Jarvis Macro Run`` the owner can see (and, when the
  owner can act on it, a Notification Log), instead of an Error Log only a System
  Manager can read; ``last_run_at`` is stamped only when the slot was actually
  consumed; and a dispatch that RAISED does not consume the slot: it is retried
  55 minutes later rather than looking like a success.
* **#472** — the sweep is per-macro fault-isolated, and ``compute_next_run`` is
  TOTAL: no ``schedule_time`` value, however malformed, can make it raise. Both
  limbs matter because the schedule arithmetic used to run OUTSIDE the per-macro
  try/except, so one bad row aborted the sweep for every other macro on the bench.
* **One-time schedules** (``schedule_frequency = "once"``, on ``schedule_date`` at
  ``schedule_time``): the claim takes the slot by moving ``next_run_at`` to a LEASE
  55 minutes out, not by switching the schedule off, so a worker that dies before
  the run starts leaves a slot that comes due again instead of a reminder lost
  with no trace. A run that started (or was refused for good) switches the
  schedule off. When the lease comes due, the claim first looks for the run the
  first attempt started: found, the schedule just switches off; not found, it is
  the one retry, and the schedule switches off as it is taken. The owner is told
  of every one-time slot that did not run, never promised a slot that will not
  come.

  ROLLBACK: code from before one-time schedules reads an unknown frequency as
  daily, so a reverted bench would run every pending one-time macro again every
  day. Before reverting, switch them off on each site::

      UPDATE `tabJarvis Macro` SET schedule_enabled=0, next_run_at=NULL
      WHERE schedule_frequency='once';
"""

import calendar
import datetime
import itertools
import re
from traceback import format_tb

import frappe
from croniter import croniter
from frappe import _
from frappe.utils import add_to_date, cint, get_datetime, now_datetime
from frappe.utils.user import get_users_with_role

from jarvis._session import impersonate
from jarvis.chat.macros import (
	BLOCK_DISPATCH_FAILED,
	BLOCK_MACRO_CHANGED_OWNER,
	BLOCK_MACRO_DELETED,
	BLOCK_MACRO_HELD,
	BLOCK_STEP_BUDGET,
)

MACRO = "Jarvis Macro"
RUN = "Jarvis Macro Run"
ONCE = "once"

_DEFAULT_SECONDS = 9 * 3600  # 09:00 when no schedule_time set
_MAX_SECONDS = 24 * 3600 - 1  # 23:59:59, the last representable time of day

# #471: the owner cannot act on any of these. Administrator and disabled users
# are refused by notify_owner anyway, and a role-less owner can no longer reach
# the SPA. So the OWNER is never notified, and the failed run row is their record:
# notifying them would only relog a dead end they cannot do anything about.
#
# That used to be the whole of it: the slot was consumed, the schedule stayed on, and
# the same dead end was recorded again on every slot for as long as the macro existed,
# with nobody told. A leaver's daily macro wrote a failed run a day, forever.
#
# Now the first sweep that meets such an owner records this ONE failed run and
# switches the schedule off on every scheduled macro that owner has
# (``_switch_off_leaver``), so there is no next slot to fail. The site's own admins
# get one Notification Log entry each. That reaches the Desk notification bell and
# nothing else: an Alert is never emailed, and neither the Jarvis app nor the phone
# app shows it. The signal is deliberately NOT an Error Log row: those are forwarded
# to the vendor's error rollup, which is the wrong audience and would carry a user's
# name off the site. What does go to the Error Log is a FAILURE of the switch-off or
# of a notice, and those entries name no user (``_where_it_failed``).
# The schedules do not come back by themselves if the user returns; the owner
# switches them on.
_BARRED_OWNER = (
	"Scheduled run skipped: this macro's owner may not run unattended work "
	"(Administrator, a disabled account or no Jarvis access)."
)
_DISPATCH_FAILED = "Scheduled run could not be started."
# Appended to a failure sentence once the outcome of scheduling the retry is KNOWN.
# The record and the notification used to promise a retry unconditionally, including
# when it could not be written or the owner had re-saved the schedule meanwhile.
_WILL_RETRY = " It will retry within the hour."
_NO_RETRY = " It will run again at its next scheduled time."
_ONCE_NO_RETRY = " It was a one-time schedule, so it will not run again: schedule it again from the macro."

# A one-time slot refused for a reason that does not clear within the hour: said
# without the recurring "runs resume ..." promise, which there is no slot to keep.
_ONCE_BLOCK_SENTENCE = {
	"usage_limit": "One-time run skipped: this user's monthly usage limit is reached.",
	"subscription_suspended": "One-time run skipped: the subscription does not currently include chat.",
	"llm_not_configured": "One-time run skipped: no AI model connection is configured.",
	BLOCK_STEP_BUDGET: "One-time run skipped: this month's budget for scheduled macro runs is used up.",
}
_ONCE_SKIPPED_OFF = "One-time run skipped: the macro was switched off at its time."
_ONCE_SKIPPED_HELD = "One-time run skipped: the macro was on hold by an admin at its time."

# admin-v2#675: how long a slot that should be retried waits before the sweep tries it
# again. The sweep runs every five minutes; retrying on every sweep would record a
# failed run and notify the owner twelve times an hour instead of once.
#
# The retry time is written to ``next_run_at`` ON THE ROW, never held in the cache.
# ``frappe.clear_cache()`` deletes every site cache key outside
# ``persistent_cache_keys``, and ``pump.watchdog`` triggers one every five minutes
# (see the note on ``persistent_cache_keys`` in hooks.py), so a cache-held retry time
# would not survive a single sweep.
#
# 55 minutes, not 60: until a site migrates, this code still runs on the old HOURLY
# job, and a retry exactly an hour out misses the next tick by seconds and waits two.
_RETRY_AFTER_S = 55 * 60

# #468: what the owner is told when the entitlement / budget gate refused the run.
# Keyed on the machine codes `policy.validate_can_send` and `macros.entitlement_block`
# report, so the macro and the chat composer never disagree about why a send is barred.
_BLOCK_SENTENCE = {
	"usage_limit": (
		"Scheduled run skipped: this user's monthly usage limit is reached. Runs resume "
		"when the limit resets, or when an admin raises it."
	),
	"subscription_suspended": (
		"Scheduled run skipped: the subscription does not currently include chat. Runs "
		"resume once billing is settled."
	),
	"llm_not_configured": (
		"Scheduled run skipped: no AI model connection is configured. Connect a model and "
		"runs resume on the next scheduled slot."
	),
	"release_update_required": ("Scheduled run deferred: a Jarvis update is rolling out on this workspace."),
	"workspace_resetting": ("Scheduled run deferred: the workspace is being rebuilt."),
	"maintenance": ("Scheduled run deferred: this workspace is being upgraded."),
	BLOCK_STEP_BUDGET: (
		"Scheduled run skipped: this month's budget for scheduled macro runs is used up. "
		"Runs resume next month, or ask an admin to raise the budget in Jarvis Settings."
	),
	BLOCK_DISPATCH_FAILED: ("Scheduled run could not be started: the agent turn was not dispatched."),
}

# #468: a refusal that CLEARS ON ITS OWN within minutes does not consume the slot: it
# is retried 55 minutes later (the sibling's O4 shape). Everything else is an
# entitlement decision that cannot clear inside the hour — consume the slot, or the
# cadence relogs the same dead end 24 times a day.
_TRANSIENT_BLOCKS = {
	"release_update_required",
	"workspace_resetting",
	"maintenance",
	BLOCK_DISPATCH_FAILED,
}


def run_due_macros() -> None:
	"""Run every enabled macro whose next_run_at is due. Runs as Administrator
	(the scheduler user); each macro executes as its own owner."""
	from jarvis.jarvis.doctype.jarvis_macro.jarvis_macro import HOLD_FIELD, hold_fields_exist

	now = now_datetime()
	due = frappe.get_all(
		MACRO,
		filters={"schedule_enabled": 1, "next_run_at": ["<=", now]},
		fields=[
			"name",
			"macro_name",
			"owner",
			"enabled",
			"schedule_frequency",
			"schedule_time",
			"schedule_weekday",
			"schedule_day_of_month",
			"next_run_at",
			# One-time schedules: the day (with the time, the slot the owner chose).
			*(["schedule_date"] if once_ready() else []),
			# Cron schedules: what decides the next slot when it is set.
			*(["schedule_cron"] if cron_ready() else []),
			# Before the migrate the column is not there: nothing is held.
			*([HOLD_FIELD] if hold_fields_exist() else []),
		],
	)
	if not due:
		return

	# Owners this pass found barred. `due` was read before their schedules were
	# switched off, so it can still hold more of their macros: those are skipped.
	barred_owners: set = set()
	for m in due:
		# #472: fault-isolate each macro. The per-macro try below covers only the
		# DISPATCH; the schedule arithmetic, the identity guard and the bookkeeping all
		# sat outside it, so anything they raised propagated out of the whole sweep and
		# every macro after this one silently missed its slot. The concrete case was a
		# `schedule_time` the arithmetic could not use, but the guarantee wanted here is
		# structural and not specific to that value: no single row can take the sweep
		# down. A failure never CONSUMES the slot (#471): if this one blew up before the
		# slot was claimed, it is retried 55 minutes later, with a failed run the
		# owner can see. If it blew up after the claim, the macro was already
		# dispatched and the schedule has moved on, so there is nothing to retry.
		try:
			_sweep_one(m, now, barred_owners)
		except Exception:
			frappe.db.rollback()
			frappe.log_error(
				title=f"jarvis scheduled macro sweep failed: {m.name}",
				message=frappe.get_traceback(),
			)
			_report_failure_before_claim(m, now)


def _sweep_one(m, now, barred_owners: set) -> None:
	"""Handle ONE due macro. Extracted from the loop so ``run_due_macros`` can wrap it
	whole (#472); every ``return`` here was a ``continue`` in the loop it came from.

	``barred_owners`` is the sweep's memory of the owners it has already found barred
	in this pass (see the note above ``_BARRED_OWNER``)."""
	from jarvis.chat import macros
	from jarvis.permissions import has_jarvis_access, is_valid_unattended_owner

	# Ahead of everything else, the switched-off-macro branch below included: this
	# owner's schedules were switched off a moment ago, and moving a slot on now would
	# write a "Next run" back onto a macro whose schedule is off.
	if m.owner in barred_owners:
		return

	# #471: a macro its owner switched OFF is not a failure, it is the state
	# they asked for. run_macro's own `enabled` early return was never inspected
	# here, so the slot was consumed AND last_run_at stamped — leaving the UI
	# reading "last run: today" for a macro that has not run in months. Move the
	# schedule on so it does not busy re-fire, write no failed row, and leave
	# last_run_at alone: nothing ran.
	#
	# A macro an admin put on hold the same way. The due list asks for
	# `schedule_enabled=1` and the hold clears it in the same write, so a row read as
	# held here is one held while still scheduled, which only a raw write makes. A hold
	# that lands after the list was read is not seen here (the row says 0): the slot
	# claim finds `next_run_at` cleared and skips, and a hold after the claim is
	# `run_macro`'s quiet BLOCK_MACRO_HELD, settled like a disabled macro.
	if not cint(m.enabled) or cint(m.get("admin_hold")):
		if is_once(m):
			# A one-time slot has nothing later to move to: it ends here, and the owner
			# is told, or the reminder would vanish without a word.
			_end_once(m, expected=m.next_run_at)
			_tell_once_skipped(m, _ONCE_SKIPPED_HELD if cint(m.get("admin_hold")) else _ONCE_SKIPPED_OFF)
			return
		_consume_slot(m, now, stamp_last_run=False)
		return

	# MAC-1 (security review PART 3, TASK 23): never run a macro whose owner
	# has lost Jarvis access (demoted System User, or a Website/portal owner) —
	# the scheduled turn would otherwise execute jarvis__* tools as an identity
	# categorically barred from Jarvis.
	#
	# #469: has_jarvis_access alone is NOT that guarantee. It returns True for
	# Administrator before any other check, and NOTHING in permissions.py (nor
	# frappe.get_roles) reads User.enabled — so on its own it admitted an
	# unattended, fully perm-bypassing Administrator turn, and kept an
	# offboarded employee's macros firing with live ERP access forever. Add the
	# fail-closed identity guard the sibling agent scheduler has always applied
	# (agent_scheduler._valid_owner). Both checks are required: this one refuses
	# Administrator/Guest/disabled, has_jarvis_access refuses portal users and
	# role-less System Users.
	#
	# Skip the run, and switch the owner's schedules off so it does not re-fire.
	if not is_valid_unattended_owner(m.owner) or not has_jarvis_access(m.owner):
		barred_owners.add(m.owner)
		_switch_off_leaver(m, now)
		return
	claimed = _claim_slot(m, now)
	if not claimed:
		return
	try:
		with impersonate(m.owner):
			out = macros.run_macro(m.name, trigger="scheduled") or {}
	except Exception:
		traceback = frappe.get_traceback()
		# #471: do NOT consume the slot, and record the failure where the OWNER can
		# see it. Previously the schedule advanced regardless, so a run that never
		# happened was indistinguishable from one that did. The retry is scheduled
		# FIRST, ahead of even the Error Log: everything after it can fail, and if it
		# did so first the claim would stand and nothing would retry.
		sentence = _DISPATCH_FAILED + _retry_clause(_retry_later(m, now, expected=claimed), m)
		frappe.log_error(title=f"jarvis scheduled macro failed: {m.name}", message=traceback)
		_record_failed(m, sentence)
		_notify_owner(m, sentence)
		return
	_settle(m, now, out, claimed)


def _settle(m, now, out: dict, claimed) -> None:
	"""Apply the outcome ``run_macro`` reported. A refusal it returns rather than
	raises (``{"ok": False, "reason": ...}``) used to be dropped on the floor here,
	so the slot was consumed and stamped as if the macro had run.

	The claim already moved ``next_run_at`` on. What is left to decide is whether the
	slot counts as run (stamp ``last_run_at``) or must be retried (``_retry_later``)."""
	if out.get("ok"):
		if is_once(m):
			_end_once(m, expected=claimed)
		_stamp_last_run(m, now)
		return
	reason = str(out.get("reason") or "").strip()
	if reason in ("macro disabled", BLOCK_MACRO_DELETED, BLOCK_MACRO_HELD, BLOCK_MACRO_CHANGED_OWNER):
		# Raced: disabled, deleted, put on hold or handed to someone else, between the
		# due query and the dispatch. Same handling as the pre-dispatch branch: no failure, nothing ran,
		# nothing stamped.
		if is_once(m):
			_end_once(m, expected=claimed)
			if reason in ("macro disabled", BLOCK_MACRO_HELD):
				_tell_once_skipped(m, _ONCE_SKIPPED_HELD if reason == BLOCK_MACRO_HELD else _ONCE_SKIPPED_OFF)
		return
	sentence = _BLOCK_SENTENCE.get(reason) or f"Scheduled run was refused: {reason or 'unknown'}."
	if reason == BLOCK_DISPATCH_FAILED:
		# run_macro already terminalized the run row it had created — the one that
		# carries the conversation link — so recording a second one here would show the
		# customer two failures for one missed slot. Schedule the retry, and notify.
		_notify_owner(m, sentence + _retry_clause(_retry_later(m, now, expected=claimed), m))
		return
	if reason in _TRANSIENT_BLOCKS:
		sentence += _retry_clause(_retry_later(m, now, expected=claimed), m)
		_record_failed(m, sentence)
		_notify_owner(m, sentence)
		return
	if is_once(m):
		# Refused for good: the one-time schedule ends, nothing is stamped as run (the
		# page would read "Ran once"), and the owner is told it will not run again.
		_end_once(m, expected=claimed)
		_tell_once_skipped(
			m, _ONCE_BLOCK_SENTENCE.get(reason) or f"One-time run was refused: {reason or 'unknown'}."
		)
		return
	_record_failed(m, sentence)
	_notify_owner(m, sentence)
	_stamp_last_run(m, now)


def _claim_slot(m, now):
	"""Take this slot BEFORE dispatching it, by moving ``next_run_at`` on to the next
	occurrence. Returns that occurrence, or None when the slot is no longer ours to run.

	The sweep used to dispatch first and move the schedule on afterwards. A worker
	killed in between left the slot due with a run already executing, so the next
	sweep ran the macro again: duplicate ERP writes when it is armed. Claiming first
	trades that for a missed run if the worker dies before the dispatch, which is the
	safe side, and is what ``agent_scheduler._claim_slot`` already does (#672).

	Compare-and-set under a ROW LOCK: the sweep's ``get_all`` does not lock, so the
	row in hand can be stale. Re-reading ``next_run_at`` for update and confirming it
	is still due is what makes exactly one dispatcher run a slot, and stops a sweep
	overwriting a schedule the owner saved a moment ago."""
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- fresh snapshot before locking read
	current = frappe.db.get_value(MACRO, m.name, "next_run_at", for_update=True)
	if not current or get_datetime(current) > now:
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- release row lock
		return None
	if is_once(m):
		claimed = _claim_once(m, now, get_datetime(current))
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- release row lock
		return claimed
	claimed = _next_occurrence(m, now)
	frappe.db.set_value(MACRO, m.name, "next_run_at", claimed, update_modified=False)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- release row lock
	return claimed


def _retry_later(m, now, *, expected) -> bool:
	"""Schedule ONE retry of this slot, ``_RETRY_AFTER_S`` from now. True only if this
	call moved the schedule.

	Compare-and-set on ``next_run_at``, in ONE UPDATE: the write lands only while the
	row still holds ``expected`` (the value this sweep last knew it to hold), so a
	schedule the owner saved in the meantime is never overwritten, and a slot that was
	already claimed and dispatched is never re-armed. The answer is the UPDATE's own
	row count. Re-reading the row and comparing it to the retry time is wrong when the
	retry is capped to the next natural slot: the claim already wrote that same value,
	so a write that matched nothing read back as a success.

	Never later than the next natural occurrence, so a retry cannot push a run past
	its own next slot.

	Never raises: it runs on failure paths, and failing to schedule a retry must not
	abort the sweep for the macros behind this one. False then; it is logged, and the
	caller tells the owner the truth (``_retry_clause``)."""
	try:
		if is_once(m):
			return _retry_once_later(m, now, expected=expected)
		retry_at = min(add_to_date(now, seconds=_RETRY_AFTER_S), _next_occurrence(m, now))
		frappe.db.sql(
			"UPDATE `tabJarvis Macro` SET next_run_at=%(retry_at)s WHERE name=%(name)s AND next_run_at=%(expected)s",
			{"retry_at": retry_at, "name": m.name, "expected": expected},
		)
		cursor = getattr(frappe.db, "_cursor", None)
		landed = bool(cursor and cursor.rowcount == 1)  # read BEFORE commit resets it
		frappe.db.commit()
		return landed
	except Exception:
		frappe.db.rollback()
		frappe.log_error(
			title=f"jarvis macro scheduler: could not schedule a retry: {m.name}",
			message=frappe.get_traceback(),
		)
		return False


def _first_once_attempt(m) -> bool:
	"""Whether the due ``next_run_at`` is the slot the owner chose, not the lease a
	first attempt left (which is the one retry)."""
	return get_datetime(m.get("next_run_at")) == once_slot(m.get("schedule_date"), m.get("schedule_time"))


def _claim_once(m, now, current):
	"""Take a one-time slot under the claim's row lock (no commit; the caller does).

	The owner's slot: lease it, moving ``next_run_at`` ``_RETRY_AFTER_S`` out and
	leaving the schedule on. Whatever happens next, the slot is not lost: a run
	that starts or is refused for good ends the schedule (``_end_once``), a
	failure to start leaves the lease as the one retry, and a worker that dies in
	between leaves the lease to come due.

	The lease, come due: look for a run the first attempt started, a scheduled run
	of this macro since the slot that sent its first step (``_run_started``). A run
	row that never sent one does not count: the
	failed rows the sweep records itself, one ``run_macro`` ended as not
	dispatched, one the reconciler ended as never started. Found, the worker died
	after starting it: the schedule ends without running it twice, and None says
	there is nothing to dispatch. Not found, this is the one retry: the schedule
	ends as it is taken."""
	slot = once_slot(m.get("schedule_date"), m.get("schedule_time"))
	if current == slot:
		lease = add_to_date(now, seconds=_RETRY_AFTER_S)
		frappe.db.set_value(MACRO, m.name, "next_run_at", lease, update_modified=False)
		return lease
	values = {"next_run_at": None, "schedule_enabled": 0}
	started = next(
		(
			run.creation
			for run in frappe.get_all(
				RUN,
				filters={"macro": m.name, "trigger": "scheduled", "creation": [">=", slot]},
				fields=["name", "creation", "current_step", "status", "conversation"],
				order_by="creation asc",
			)
			if _run_started(run)
		),
		None,
	)
	if started:
		values["last_run_at"] = started
	frappe.db.set_value(MACRO, m.name, values, update_modified=False)
	return None if started else now


def _run_started(run) -> bool:
	"""Whether a scheduled run got as far as sending its first step: its cursor
	moved, it is parked for capacity (the resume sends it later) or for a report, or its first
	step's turn exists (a worker killed between that turn's commit and the cursor's
	leaves the cursor at 0)."""
	from jarvis.chat import macros

	if cint(run.current_step) >= 1 or run.status in ("waiting_capacity", "waiting_report"):
		return True
	return bool(run.conversation) and macros._step_is_out(run, 0)


def _retry_once_later(m, now, *, expected) -> bool:
	"""``_retry_later`` for a one-time schedule: ONE retry, ``_RETRY_AFTER_S`` from
	now. Raises like the body it is called from; that caller logs.

	After a first attempt's claim (``expected`` is the lease it wrote, not the due
	slot) the lease already is the retry: nothing to write. Before a claim the slot
	moves to the same distance, the compare-and-set a recurring macro uses. The
	attempt after that is the last: no retry."""
	if not _first_once_attempt(m):
		return False
	if get_datetime(expected) != get_datetime(m.get("next_run_at")):
		return True
	frappe.db.sql(
		"UPDATE `tabJarvis Macro` SET next_run_at=%(retry_at)s WHERE name=%(name)s AND next_run_at=%(expected)s",
		{"retry_at": add_to_date(now, seconds=_RETRY_AFTER_S), "name": m.name, "expected": expected},
	)
	cursor = getattr(frappe.db, "_cursor", None)
	landed = bool(cursor and cursor.rowcount == 1)  # read BEFORE commit resets it
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- persist the retry slot
	return landed


def _end_once(m, *, expected) -> bool:
	"""Switch a one-time schedule off, only while ``next_run_at`` still holds
	``expected`` (the lease this sweep wrote, or the due slot): a schedule the
	owner saved meanwhile is theirs. A final attempt's claim already switched it
	off, so then nothing matches, which is right. True when this call ended it."""
	frappe.db.sql(
		"UPDATE `tabJarvis Macro` SET next_run_at=NULL, schedule_enabled=0"
		" WHERE name=%(name)s AND next_run_at=%(expected)s",
		{"name": m.name, "expected": expected},
	)
	cursor = getattr(frappe.db, "_cursor", None)
	ended = bool(cursor and cursor.rowcount == 1)  # read BEFORE commit resets it
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- persist the end of the schedule
	return ended


def _tell_once_skipped(m, sentence: str) -> None:
	"""A one-time slot that will not run: a failed run the owner can see, and a
	notification saying it will not run again."""
	sentence += _ONCE_NO_RETRY
	_record_failed(m, sentence)
	_notify_owner(m, sentence)


def _retry_clause(retry_scheduled: bool, m) -> str:
	if retry_scheduled:
		return _WILL_RETRY
	return _ONCE_NO_RETRY if is_once(m) else _NO_RETRY


def _report_failure_before_claim(m, now) -> None:
	"""A macro's handling raised. Tell the owner only if it raised BEFORE the slot was
	claimed, i.e. nothing was dispatched: then the slot is retried later and a failed
	run is recorded, instead of the Error Log being the only trace.

	The compare-and-set in ``_retry_later`` is what tells the two apart. It matches the
	row only while the slot still holds the due value the sweep read. After a claim the
	row holds the next occurrence, so nothing matches: the macro WAS dispatched, the
	schedule has already moved on, and reporting a failed run would be false."""
	if not _retry_later(m, now, expected=m.next_run_at):
		if is_once(m) and not _first_once_attempt(m) and _end_once(m, expected=m.next_run_at):
			# The one retry raised before its claim: the schedule ends here, said,
			# rather than coming due on every sweep with nobody told. (Raised after
			# its claim, the claim already ended it and the run went its way.)
			_tell_once_skipped(m, _DISPATCH_FAILED.rstrip("."))
		return
	sentence = _DISPATCH_FAILED + _WILL_RETRY
	_record_failed(m, sentence)
	_notify_owner(m, sentence)


def is_once(m) -> bool:
	"""Whether ``m`` (a row or a document) is on a one-time schedule."""
	return str(m.get("schedule_frequency") or "").strip().lower() == ONCE


def once_ready() -> bool:
	"""``schedule_date`` exists: the code can be served ahead of the migrate that adds
	it, and a sweep reading a missing column would fail for every macro. Read from
	the DocType meta, like ``jarvis_macro.hold_fields_exist``: ``db.has_column``
	asks information_schema by table name only, which on a MariaDB server shared by
	several sites answers for whichever site migrated first."""
	return bool(frappe.get_meta(MACRO).has_field("schedule_date"))


def is_retry_pending(row, now=None) -> bool:
	"""True when ``next_run_at`` is a retry of a failed run rather than the schedule's
	own next slot, so the screens can say so. A retry is written to ``next_run_at``, and
	without this the owner sees a "Next run" at a time they never chose.

	Derived, not stored, from two things only a retry has. It is at most
	``_RETRY_AFTER_S`` away, and it sits off the schedule's own minute: a slot is always
	HH:MM:00 exactly, a retry is the failing sweep's clock plus the wait.

	Not "earlier than ``compute_next_run`` from now". A weekly or monthly macro saved
	without a day (every one from before #653) has no fixed slot to compare with: that
	answer moves with the day you ask, so a healthy macro read as a failed one every
	afternoon."""
	if not cint(row.get("schedule_enabled")) or not row.get("next_run_at"):
		return False
	now = now or now_datetime()
	next_run_at = get_datetime(row.get("next_run_at"))
	if not now < next_run_at <= add_to_date(now, seconds=_RETRY_AFTER_S):
		return False
	if uses_cron(row):
		return not cron_matches(cron_lines(row.get("schedule_cron")), next_run_at)
	secs = _time_to_seconds(row.get("schedule_time"))
	return next_run_at.time() != datetime.time(secs // 3600, (secs % 3600) // 60)


def _stamp_last_run(m, now) -> None:
	"""Record that this slot was consumed. ``next_run_at`` is left alone: the claim
	already moved it, and writing it again here would overwrite a schedule the owner
	saved while the macro was dispatching."""
	frappe.db.set_value(MACRO, m.name, "last_run_at", now, update_modified=False)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- persist slot claim


def _next_occurrence(m, now) -> datetime.datetime:
	"""The next slot strictly after ``now``. Taken from *now*, not from the slot being
	handled, so even a long outage yields ONE next slot rather than a backfill storm."""
	return macro_next_run(m, now)


def _consume_slot(m, now, *, stamp_last_run: bool = True) -> None:
	"""Consume a slot that is NOT being dispatched (a macro switched off, or a barred
	owner whose schedules could not be switched off): move the schedule on with a raw
	set_value (no re-validate, which would otherwise recompute ``next_run_at``
	itself). A slot that IS dispatched goes through ``_claim_slot`` instead.

	The write lands only while the schedule is still ON. The row in hand can be stale:
	an overlapping sweep may have switched this owner's schedules off since it was
	read, and moving the slot on then would write a "Next run" back onto a macro whose
	schedule is off.

	``stamp_last_run=False`` moves the schedule on WITHOUT claiming a run happened:
	``last_run_at`` is what the SPA renders as "last run", so stamping it for a slot
	nothing executed is the #471 "the UI reports success" limb."""
	# A one-time slot has nothing to move on to: consuming it ends the schedule.
	values = (
		{"next_run_at": None, "schedule_enabled": 0}
		if is_once(m)
		else {"next_run_at": _next_occurrence(m, now)}
	)
	if stamp_last_run:
		values["last_run_at"] = now
	frappe.db.set_value(MACRO, {"name": m.name, "schedule_enabled": 1}, values, update_modified=False)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- persist slot claim


# The marker on every macro the sweep switched off. A row switched off here is
# otherwise identical to one its owner switched off, so this Comment text is the only
# way to list them afterwards.
_SWITCHED_OFF_COMMENT = "Schedule switched off: "

_NOTICE_SAVEPOINT = "jarvis_macro_leaver_notice"


def _switch_off_leaver(m, now) -> None:
	"""The owner of this due macro may no longer run it. Switch the schedule off on
	every scheduled macro they own, record the one failed run and tell the site's
	admins, all as one unit (``_switch_off_and_record``).

	If the unit fails, none of it has landed. Fall back to what the sweep did before
	it existed: one failed run and the slot moved on. The next sweep that meets this
	owner tries again."""
	try:
		switched, untold = _switch_off_and_record(m, now)
	except Exception as e:
		frappe.db.rollback()
		frappe.log_error(
			title=f"jarvis macro scheduler: could not switch off a barred owner's schedules: {m.name}",
			message=_where_it_failed(e),
		)
		_consume_barred_slot(m, now)
		return
	if switched and untold:
		# Written after the unit has committed, so a log entry that cannot be written
		# takes nothing with it.
		frappe.log_error(
			title="jarvis macro scheduler: schedules were switched off and not every admin was told",
			message=untold,
		)
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- log row survives later slots


def _consume_barred_slot(m, now) -> None:
	"""The fallback when the switch-off failed: one failed run, and the slot moved on.

	Only while the schedule is still on. What failed may have been this sweep waiting
	on another one that was switching the same owner off (a lock wait that timed out):
	that one has recorded the failed run and told the admins, and there is no slot
	left to move on."""
	if not cint(frappe.db.get_value(MACRO, m.name, "schedule_enabled")):
		return
	_record_failed(m, _BARRED_OWNER)
	_consume_slot(m, now)


def _switch_off_and_record(m, now) -> tuple[list[str], str]:
	"""In ONE transaction: switch the schedule off on every scheduled macro ``m.owner``
	has, with a Comment on each saying why; record the one failed run; write the
	admins' notices. Then commit once.

	Returns the macros' names, and what to log when the admins could not all be told
	(empty when they were). No names means there was nothing left to switch off, which
	is how a second sweep running at the same moment learns the first one already did
	all of this: it writes nothing.

	One transaction because once the schedules are off these macros are never due
	again, so nothing would ever come back to write a failed run or a notice that was
	lost. With separate commits a worker killed between them left the schedules off
	and nobody told, for good. Now a kill at any point before the commit leaves the
	macro due and untouched, and the next sweep does all of it.

	A notice that cannot be written is the one part allowed to fail on its own
	(``_insert_admin_notices``). Anything else that raises leaves the transaction to
	the caller to roll back, and the schedules stay on.

	Raw writes, like every other write this module makes: the engine never saves a
	macro document. Each row is left as the form leaves it when a user switches the
	schedule off (``JarvisMacro._recompute_next_run``): ``schedule_enabled`` 0 and no
	``next_run_at``. The frequency, time and day are kept, so switching it back on is
	one click. ``enabled`` and ``modified`` are not touched. ``last_run_at`` is stamped
	only on the macro whose slot this was, as consuming that slot always did.

	The rows are read FOR UPDATE so that two sweeps cannot both find them: the second
	waits for the first to commit and then reads none. That is all the lock is for. It
	does not stop a Desk form that was opened before the switch-off from saving the
	schedule back on afterwards (``modified`` is not touched, so that save is not
	refused as stale); the next due slot then switches it off again."""
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- fresh snapshot before locking read
	names = frappe.db.get_values(
		MACRO, {"owner": m.owner, "schedule_enabled": 1}, "name", for_update=True, pluck=True
	)
	if not names:
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- release locking read transaction
		return [], ""
	comment = _SWITCHED_OFF_COMMENT + _barred_phrase(m.owner)
	for name in names:
		values = {"schedule_enabled": 0, "next_run_at": None}
		if name == m.name:
			values["last_run_at"] = now
		frappe.db.set_value(MACRO, name, values, update_modified=False)
		# What ``Document.add_comment`` inserts, without loading each macro to call it.
		frappe.get_doc(
			{
				"doctype": "Comment",
				"comment_type": "Info",
				"comment_email": frappe.session.user,
				"reference_doctype": MACRO,
				"reference_name": name,
				"content": comment,
			}
		).insert(ignore_permissions=True)
	_insert_failed_run(m, _BARRED_OWNER)
	untold = _insert_admin_notices(m.owner, len(names))
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- release row lock
	return names, untold


def _barred_phrase(owner: str) -> str:
	"""Why this owner's schedules went off, for the Comment and the admins' notice.
	Administrator and Guest never had Jarvis access to lose (the SPA's save gate
	refuses their schedules; only a row from before it, or one saved in Desk, gets
	here), so they are not described as someone who left."""
	if owner in ("Administrator", "Guest"):
		return f"{owner} may not run scheduled macros"
	return f"{owner} can no longer use Jarvis"


def _admins_to_tell(owner: str) -> list[str]:
	"""Enabled holders of the Jarvis Admin role, or enabled System Managers when there
	is nobody in that role to tell. The owner is taken out BEFORE that is decided, so
	an owner who is the only Jarvis Admin does not stop the System Managers being told.

	``get_users_with_role`` returns enabled users only, and never Administrator."""
	from jarvis.permissions import JARVIS_ADMIN_ROLE

	for role in (JARVIS_ADMIN_ROLE, "System Manager"):
		users = [u for u in get_users_with_role(role) if u != owner]
		if users:
			return users
	return []


def _insert_admin_notices(owner: str, count: int) -> str:
	"""Write one Notification Log per admin (``_admins_to_tell``) saying ``count``
	schedules of ``owner`` were switched off, INSIDE the caller's transaction, so the
	notices land with the switch-off or not at all. The row is the one
	``macros.notify_owner`` writes (an Alert that names no document), without that
	function's own commit.

	Never raises for a notice that cannot be written. Each one sits behind a
	savepoint: a failure undoes that notice alone, and the switch-off and the other
	notices still commit. Returns what to put in the Error Log about it, or "" when
	every admin was told; that text names no user, because Error Logs leave the site.

	If the database has thrown the whole transaction away (a deadlock), the savepoint
	is gone with it and rolling back to it raises. That is left to raise: the caller
	then treats the whole unit as failed, which it has."""
	frappe.db.savepoint(_NOTICE_SAVEPOINT)
	try:
		recipients = _admins_to_tell(owner)
	except Exception as e:
		frappe.db.rollback(save_point=_NOTICE_SAVEPOINT)
		return f"The admins could not be looked up, so nobody was told.\n\n{_where_it_failed(e)}"
	if not recipients:
		return (
			"Nobody was told: no enabled user other than the macros' owner holds the "
			"Jarvis Admin or the System Manager role."
		)
	phrase = _barred_phrase(owner)
	what = "1 macro schedule was" if count == 1 else f"{count} macro schedules were"
	failures = []
	for user in recipients:
		frappe.db.savepoint(_NOTICE_SAVEPOINT)
		try:
			frappe.get_doc(
				{
					"doctype": "Notification Log",
					"for_user": user,
					"type": "Alert",
					"subject": f"Macro schedules switched off: {phrase}"[:140],
					"email_content": (
						f"{what} switched off because {phrase}. The macros themselves are kept. "
						"The schedules do not come back by themselves: the owner switches them on "
						"again from each macro."
					),
				}
			).insert(ignore_permissions=True)
		except Exception as e:
			frappe.db.rollback(save_point=_NOTICE_SAVEPOINT)
			failures.append(e)
	if not failures:
		return ""
	return (
		f"{len(failures)} of {len(recipients)} notices could not be written. The first failure:\n\n"
		f"{_where_it_failed(failures[0])}"
	)


def _where_it_failed(exc: BaseException) -> str:
	"""The exception's type and the code path it took, WITHOUT its message. Error
	Logs are forwarded to the vendor's error rollup, and the message of a failed
	insert can quote the row it was writing, which here names a user."""
	return f"{type(exc).__name__}\n\n" + "".join(format_tb(exc.__traceback__))


def _record_failed(m, reason: str) -> None:
	"""Write a ``failed`` Jarvis Macro Run owned by the macro's owner, so a slot
	that did not run is VISIBLE — in the run-history list and the dashboard tiles —
	rather than only in an Error Log the owner cannot read (#471). Mirrors
	``agent_scheduler._record_failed``.

	Never raises: a bookkeeping failure must not abort the sweep for every other
	due macro."""
	try:
		_insert_failed_run(m, reason)
		frappe.db.commit()
	except Exception:
		frappe.db.rollback()
		frappe.log_error(
			title="jarvis macro scheduler: could not record a failed run",
			message=frappe.get_traceback(),
		)


def _insert_failed_run(m, reason: str) -> None:
	"""The row ``_record_failed`` writes, with no commit and no rollback of its own,
	for a caller that owns the transaction (``_switch_off_and_record``). Raises."""
	run = frappe.get_doc(
		{
			"doctype": RUN,
			"macro": m.name,
			"status": "failed",
			"trigger": "scheduled",
			"current_step": 0,
			"total_steps": 0,
			"started_at": frappe.utils.now(),
			"finished_at": frappe.utils.now(),
			"error": (reason or "")[:500],
		}
	)
	run.flags.ignore_permissions = True
	run.insert()
	if m.owner and m.owner != frappe.session.user:
		frappe.db.set_value(RUN, run.name, "owner", m.owner, update_modified=False)


def _notify_owner(m, reason: str) -> None:
	"""Tell the owner their scheduled macro did not run. A 03:00 failure reaches
	nobody through the realtime channel (no socket is open), which is why #471 calls
	the current behaviour silent."""
	from jarvis.chat import macros

	macros.notify_owner(
		m.owner,
		# The desk bell renders a subject as HTML.
		subject=f"Scheduled macro did not run: {frappe.utils.escape_html(m.get('macro_name') or m.name)}",
		body=reason,
	)


_WEEKDAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def compute_next_run(
	frequency: str,
	schedule_time,
	from_dt=None,
	weekday: str | int | None = None,
	day_of_month: int | None = None,
	schedule_date=None,
) -> datetime.datetime | None:
	"""Next fire time strictly after ``from_dt`` (default now) at ``schedule_time``
	on the given ``frequency`` (daily/weekly/monthly/once).

	``once`` fires on ``schedule_date`` at ``schedule_time``: that moment while it is
	still after ``from_dt``, else None (it has passed, or the date is missing or not
	a date). The only frequency that can answer None.

	``weekday`` (weekly) and ``day_of_month`` (monthly) are optional anchors
	(#653): when given, the next occurrence lands ON that weekday / day of month
	rather than simply +7 days / +1 month from ``from_dt``. Omitted or invalid
	entirely (either argument), the function falls back to the original plain
	advance - every existing caller that does not pass them keeps its old
	behaviour verbatim.

	TOTAL by construction (#472, extended by #653 to the two new anchors):
	``_time_to_seconds`` can only return a real time of day, and
	``_normalize_weekday``/``_normalize_day_of_month`` can only return a valid
	index or ``None`` - never raise - so a garbage anchor is treated the same as
	an absent one. That matters because the function is called from the cron's
	bookkeeping, where a raise skipped every macro/install after the offending
	one."""
	base = get_datetime(from_dt) if from_dt else now_datetime()
	freq = str(frequency or "daily").strip().lower()
	if freq == ONCE:
		slot = once_slot(schedule_date, schedule_time)
		return slot if slot and slot > base else None
	secs = _time_to_seconds(schedule_time)
	hour, minute = secs // 3600, (secs % 3600) // 60
	weekday_idx = _normalize_weekday(weekday) if freq == "weekly" else None
	day = _normalize_day_of_month(day_of_month) if freq == "monthly" else None

	if weekday_idx is not None:
		cand = _weekly_candidate(base, hour, minute, weekday_idx)
		while cand <= base:
			cand = _weekly_candidate(cand + datetime.timedelta(days=1), hour, minute, weekday_idx)
		return cand

	if day is not None:
		cand = _monthly_candidate(base, hour, minute, day)
		while cand <= base:
			anchor = add_to_date(cand.replace(day=1), months=1)
			cand = _monthly_candidate(anchor, hour, minute, day)
		return cand

	cand = base.replace(hour=hour, minute=minute, second=0, microsecond=0)
	while cand <= base:
		cand = _advance(cand, freq)
	return cand


def once_slot(schedule_date, schedule_time) -> datetime.datetime | None:
	"""The moment a one-time schedule fires: ``schedule_date`` at ``schedule_time``
	(09:00 when unset), or None when the date is missing or not a date. Never raises,
	like ``compute_next_run``."""
	if not schedule_date:
		return None
	try:
		day = frappe.utils.getdate(schedule_date)
	except Exception:
		return None
	secs = _time_to_seconds(schedule_time)
	return datetime.datetime.combine(day, datetime.time(secs // 3600, (secs % 3600) // 60))


# Frequencies that only a cron schedule can say. Daily, weekly and monthly may carry
# one too (several times a day, several days); without one they keep the old fields.
CRON_FREQUENCIES = ("hourly", "custom")
# One line per distinct minute of the form's times, and the form allows six times.
MAX_CRON_LINES = 6
# The sweep in hooks.py looks for due macros every 5 minutes, so two runs closer than
# that would merge into one. Keep it equal to the sweep's interval.
MIN_GAP_MINUTES = 5
# One element of a cron part, read the way the form's parser reads it
# (frontend/src/lib/macroCron.js parseField): ``*`` or ``low`` or ``low-high``, then an
# optional ``/step``. croniter also takes a sixth (seconds) part, "@daily" nicknames,
# ``L``, reversed ranges and "n-n" ranges: none is a schedule the form can show, so all are refused.
_CRON_ELEMENT = re.compile(r"^(?:\*|([0-9a-z]+)(?:-([0-9a-z]+))?)(?:/\d+)?$", re.I)
_CRON_NAMES = {
	name: number for number, name in enumerate(("sun", "mon", "tue", "wed", "thu", "fri", "sat"))
} | {
	name: number
	for number, name in enumerate(
		("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1
	)
}


def cron_ready() -> bool:
	"""``schedule_cron`` exists (see ``once_ready``: code can be served before the migrate)."""
	return bool(frappe.get_meta(MACRO).has_field("schedule_cron"))


def cron_lines(value) -> list[str]:
	"""The cron expressions a ``schedule_cron`` value holds, one per line, each with its
	parts single-spaced. Blank lines are dropped."""
	return [" ".join(line.split()) for line in str(value or "").splitlines() if line.strip()]


def uses_cron(m) -> bool:
	"""Whether ``m`` (a row or a document) is timed by its cron schedule. A one-time
	schedule never is: it runs on its date."""
	return not is_once(m) and bool(cron_lines(m.get("schedule_cron")))


def next_cron_run(lines: list[str], from_dt=None) -> datetime.datetime | None:
	"""The earliest slot strictly after ``from_dt`` (default now) over all ``lines``, or
	None when none of them ever comes round. Never raises, like ``compute_next_run``:
	a line croniter cannot read is skipped."""
	base = get_datetime(from_dt) if from_dt else now_datetime()
	best = None
	for line in lines:
		try:
			cand = croniter(line, base).get_next(datetime.datetime)
		except Exception:
			continue
		if best is None or cand < best:
			best = cand
	return best


def cron_matches(lines: list[str], moment) -> bool:
	"""Whether ``moment`` is a slot of any of ``lines``. Never raises."""
	moment = get_datetime(moment)
	for line in lines:
		try:
			if croniter.match(line, moment):
				return True
		except Exception:
			continue
	return False


def macro_next_run(m, from_dt=None) -> datetime.datetime | None:
	"""The next slot of macro ``m`` strictly after ``from_dt``: from its cron schedule
	when it has one, else from the daily/weekly/monthly/once fields as before."""
	if uses_cron(m):
		return next_cron_run(cron_lines(m.get("schedule_cron")), from_dt)
	return compute_next_run(
		m.get("schedule_frequency"),
		m.get("schedule_time"),
		from_dt=from_dt,
		weekday=m.get("schedule_weekday"),
		day_of_month=m.get("schedule_day_of_month"),
		schedule_date=m.get("schedule_date"),
	)


def _cron_part_ok(part: str) -> bool:
	"""Whether one cron part is spelled the way the form can read it: digits or a
	3-letter name, an optional range, an optional step. croniter checks the bounds."""
	for element in part.split(","):
		found = _CRON_ELEMENT.match(element)
		if not found:
			return False
		ends = [end.lower() for end in found.groups() if end]
		if any(not end.isdigit() and end not in _CRON_NAMES for end in ends):
			return False
		values = [int(end) if end.isdigit() else _CRON_NAMES[end] for end in ends]
		# Reversed is refused; so is "n-n", which croniter reads as "*" (3-3 would run every minute).
		if len(values) == 2 and values[0] >= values[1]:
			return False
	return True


def shortest_gap_minutes(lines: list[str]) -> int:
	"""The fewest minutes between two runs of valid ``lines``. Days are ignored, so
	this errs on the side of refusing: 09:00 on Mondays and 09:02 on Tuesdays count as
	2 apart. One run a day gives 1440."""
	slots = set()
	for line in lines:
		minutes, hours = croniter(line).expanded[:2]
		slots.update(
			hour * 60 + minute
			for hour in (range(24) if hours == ["*"] else hours)
			for minute in (range(60) if minutes == ["*"] else minutes)
		)
	ordered = sorted(slots)
	gaps = [b - a for a, b in itertools.pairwise(ordered)]
	return min([*gaps, ordered[0] + 1440 - ordered[-1]])


def cron_problem(value) -> str:
	"""Why ``value`` cannot be saved as a cron schedule, or "" when it can."""
	lines = cron_lines(value)
	if not lines:
		return _("Add a cron schedule for this frequency.")
	if len(lines) > MAX_CRON_LINES:
		return _("A schedule can have at most {0} cron lines.").format(MAX_CRON_LINES)
	for line in lines:
		parts = line.split(" ")
		if len(parts) != 5 or not all(_cron_part_ok(p) for p in parts) or not croniter.is_valid(line):
			return _(
				"“{0}” is not a cron schedule. It needs 5 parts: minute, hour, day, month and weekday."
			).format(line)
	if next_cron_run(lines) is None:
		return _("This schedule never comes round. Check its day and month.")
	return _gap_problem(lines)


def _gap_problem(lines: list[str]) -> str:
	gap = shortest_gap_minutes(lines)
	if gap >= MIN_GAP_MINUTES:
		return ""
	problem = _(
		"Two runs of this schedule can be {0} minute(s) apart. Macros are checked every {1} minutes, "
		"so leave at least {1} minutes between runs."
	).format(gap, MIN_GAP_MINUTES)
	if any(line.split(" ")[0] == "*" for line in lines):
		problem += " " + _("A “*” in the first part means every minute: for 9:00 each day write “0 9 * * *”.")
	return problem


def validate_cron_or_throw(value) -> None:
	problem = cron_problem(value)
	if problem:
		frappe.throw(problem, title=_("That schedule is not accepted"))


def _advance(dt: datetime.datetime, frequency: str) -> datetime.datetime:
	if frequency == "weekly":
		return add_to_date(dt, days=7)
	if frequency == "monthly":
		return add_to_date(dt, months=1)
	return add_to_date(dt, days=1)


def _weekly_candidate(
	base_date: datetime.datetime, hour: int, minute: int, weekday_idx: int
) -> datetime.datetime:
	"""The occurrence of ``weekday_idx`` (0=Monday..6=Sunday, ``datetime.weekday()``
	convention) at ``hour``:``minute`` in the week containing ``base_date`` - which
	may fall BEFORE ``base_date`` itself; the caller's ``while cand <= base`` loop
	is what pushes it into the following week when that happens."""
	delta = (weekday_idx - base_date.weekday()) % 7
	day = base_date + datetime.timedelta(days=delta)
	return day.replace(hour=hour, minute=minute, second=0, microsecond=0)


def _monthly_candidate(base_date: datetime.datetime, hour: int, minute: int, day: int) -> datetime.datetime:
	"""The occurrence of day-of-month ``day`` (1-31) at ``hour``:``minute`` in
	``base_date``'s own month, clamped to that month's last day (#653: day 31 in
	February lands on the 28th/29th)."""
	last_day = calendar.monthrange(base_date.year, base_date.month)[1]
	return base_date.replace(day=min(day, last_day), hour=hour, minute=minute, second=0, microsecond=0)


def _normalize_weekday(value) -> int | None:
	"""Weekday index (0=Monday..6=Sunday) from a weekday name (case-insensitive,
	matching the Select field's options) or an ISO weekday int (1=Monday..7=Sunday).
	``None`` for anything else - a missing, blank, or garbage value included - so
	the caller falls back to the plain +7-days advance (#653, extending #472's
	TOTAL guarantee to this anchor)."""
	if value is None or value == "":
		return None
	if isinstance(value, str):
		name = value.strip().capitalize()
		if name in _WEEKDAY_NAMES:
			return _WEEKDAY_NAMES.index(name)
		try:
			value = int(value)
		except ValueError:
			return None
	try:
		n = int(value)
	except (TypeError, ValueError):
		return None
	return n - 1 if 1 <= n <= 7 else None


def _normalize_day_of_month(value) -> int | None:
	"""1-31, or ``None`` for anything else - including the ``0`` an unset Int
	field reads as (Frappe coerces a blank Int to 0, not ``None``) and any
	garbage that reached the row before validation existed (#653, same TOTAL
	shape as ``_normalize_weekday``)."""
	try:
		n = int(value)
	except (TypeError, ValueError):
		return None
	return n if 1 <= n <= 31 else None


def parse_schedule_seconds(t) -> int | None:
	"""Seconds since midnight for a ``schedule_time``, or None when it is not a real
	time of day (#472).

	STRICT on purpose: this is the reader ``JarvisMacro.validate`` uses to REFUSE a
	bad value at save with a field error. It has to be strict because Frappe's own
	Time-field validation runs AFTER the controller (``Document.insert`` calls
	``run_before_save_methods`` and only then ``_validate``), so by the time the
	framework would object the controller has already fed the value to the schedule
	arithmetic.

	MariaDB's TIME column accepts up to 838:59:59, which is why an out-of-range value
	could be persisted at all: the storage layer is not the guard here.

	A trailing fractional-seconds component ("HH:MM:SS.ffffff") IS a real time of day
	and is accepted (the fraction is dropped): on Frappe 15 ``create_new`` stamps EVERY
	Time field of a new doc with ``nowtime()`` unconditionally, and this version formats
	it with microseconds ("%H:%M:%S.%f"), so a freshly inserted Jarvis Agent Installation
	/ Jarvis Macro reaches ``validate`` with a microsecond ``schedule_time`` the caller
	never set. Frappe 16 injects that default only for ``default = "now"`` fields, so the
	value is ``None`` there and this path is Frappe-15-only in practice -- which is also
	why CI (Frappe 16) never caught the install/macro-create break. The ``datetime.time``
	and ``timedelta`` branches already drop sub-second precision; this keeps the string
	branch consistent with them. The out-of-range guards below are unchanged.

	``compute_next_run`` is shared with the AGENT scheduler (``agent_scheduler._advance``,
	``agents_api.set_schedule``, ``agent_runs``), which has the same unguarded shape: the
	agent sweep calls ``_advance`` from ten sites and only one of them sits inside a try.
	Making the arithmetic total therefore closes that cron-wide abort too. The trade is
	that ``agents_api.set_schedule`` no longer 500s on a hand-crafted out-of-range value,
	it saves it and schedules 09:00; the durable fix there is this same check applied in
	the Jarvis Agent Installation controller, which is out of scope for #472.
	"""
	if t is None or t == "":
		return None
	if isinstance(t, datetime.timedelta):
		secs = int(t.total_seconds())
	elif isinstance(t, datetime.time):
		secs = t.hour * 3600 + t.minute * 60 + t.second
	else:
		parts = str(t).strip().split(":")
		if len(parts) > 3:
			return None
		# Tolerate a fractional-seconds component on the SECONDS part only (see
		# docstring): "SS.ffffff" -> "SS". The fraction must be digits, or the whole
		# value is garbage and stays rejected. A fractional part anywhere else
		# (e.g. "12.5:00") still fails the int() below.
		if len(parts) == 3 and "." in parts[2]:
			whole, _, frac = parts[2].partition(".")
			if not frac.isdigit():
				return None
			parts[2] = whole
		try:
			nums = [int(p) for p in parts]
		except ValueError:
			return None
		nums += [0] * (3 - len(nums))
		h, m, s = nums
		if not (0 <= m <= 59 and 0 <= s <= 59):
			return None
		secs = h * 3600 + m * 60 + s
	return secs if 0 <= secs <= _MAX_SECONDS else None


def validate_schedule_time_or_throw(value) -> None:
	"""Refuse a ``schedule_time`` that is not a time of day, with the field error the
	SPA renders.

	ONE definition of the rule, called by ``JarvisMacro`` (#472) and
	``JarvisAgentInstallation`` (#648). Both controllers previously carried their own
	copy, so a change to the range, the message or the empty-value exemption had to be
	made twice, and missing one would let the two DocTypes accept different values,
	which is the drift #472 and #648 were both filed to close.

	An empty value is exempt on purpose: ``schedule_time`` is optional and the
	schedulers already treat an unset time as the 09:00 default."""
	if value in (None, ""):
		return
	if parse_schedule_seconds(value) is None:
		frappe.throw(
			frappe._("Enter a schedule time between 00:00:00 and 23:59:59, then save."),
			title=frappe._("That schedule is not accepted"),
		)


def validate_schedule_day_of_month_or_throw(value) -> None:
	"""Refuse a ``schedule_day_of_month`` that is not 1-31, with the field error the
	SPA renders. Companion to ``validate_schedule_time_or_throw`` - same ONE-definition
	reasoning, called by both ``JarvisMacro`` and ``JarvisAgentInstallation`` (#653).

	``0`` is exempt alongside ``None``/``""``: Frappe coerces a blank Int field to
	``0`` rather than ``None``, so an unset value reaches here as ``0`` on every
	normal save path - that is "not set", not "the 0th day"."""
	if value in (None, "", 0):
		return
	if _normalize_day_of_month(value) is None:
		frappe.throw(
			frappe._("Day of month must be between 1 and 31. Enter the day again, then save."),
			title=frappe._("That schedule is not accepted"),
		)


def _time_to_seconds(t) -> int:
	"""TOLERANT reader, for the cron. A value the strict parser rejects has already
	been persisted, so refusing it here would only take the schedule arithmetic down
	with it; fall back to the same 09:00 an unset time gets and let the sweep finish."""
	secs = parse_schedule_seconds(t)
	return _DEFAULT_SECONDS if secs is None else secs
