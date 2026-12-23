"""Scheduled auditor runs — the identity-safe agent scheduler.

A five-minute cron (``jarvis.hooks.scheduler_events``) calls
:func:`run_due_agent_audits`, which fires every enabled AUDITOR installation
whose ``next_run_at`` has passed. The sweep was hourly, so an audit set for 10:15
started at 11:00, the same defect the macro sweep had (jarvis#1568, admin-v2#675). A
slot whose launch FAILED is retried 55 minutes later, not on every sweep
(``_retry_later``); a retry that fails is retried again the same way, until the slot's
next natural time. One sweep dispatches at most ``SWEEP_MAX_PER_TICK`` installations. Modeled on
``jarvis.chat.macro_scheduler.run_due_macros`` but hardened per the adversarial
review:

* **S1 (THE HINGE):** the audit conversation + triggering message row are
  created INSIDE ``impersonate(installation.owner)``, which restores the
  user afterwards. Frappe scheduler jobs run as Administrator with no
  session; a ``jarvis__*`` call runs as the DB owner of the triggering message
  row, so binding it to Administrator would bypass every DocType permission,
  silently, unattended. A fail-closed guard REFUSES to bind a scheduled audit
  to Administrator / Guest / a disabled user.
* **O1/A14:** a monthly agent-run budget keyed PER INSTALLATION (with a per-tenant
  aggregate ceiling), read from ``Jarvis Settings.agent_run_budget_monthly``, that
  counts manual + scheduled runs together and EXCLUDES failed rows (skip + record
  ``failed`` + notify the owner when over budget), so scans can't drain the
  customer's own subscription. Keyed on the installation, not the owner, because
  ``run_as_user`` decouples the executing identity from the owner.
* **O3:** the turn is dispatched ``background=1`` (unattended), so it never
  jumps ahead of a human's queued question.
* **O4 (#672):** the slot is CLAIMED (``next_run_at`` advanced) under a
  per-installation lock BEFORE the enqueue, so a crash anywhere in the launch
  leaves the slot spent rather than due; a launch that provably created nothing
  schedules a retry of the slot 55 minutes out (again after each failed retry,
  never past the slot's next natural time), records a ``failed`` run and notifies
  the owner. The missed slot is NOT backfilled (``compute_next_run`` from
  *now* yields a single next future slot).
* **Run-as mapping re-check:** a run-as user other than the install owner is only
  honoured while whoever last set it is STILL Administrator or a System Manager
  (``run_as_mapping_refusal``); otherwise the run is refused. A mapping with no
  record of its setter is refused too, on both launch paths.
* **O7:** identical ``(owner, agent, cadence, time)`` due rows are deduped.

``_launch_audit`` is shared with ``agents_api.run_agent_now`` so a manual
trigger takes the EXACT same code path as the scheduler.
"""

import json
import re
import time
from datetime import timedelta

import frappe
from frappe import _
from frappe.utils import now_datetime
from rq.timeouts import JobTimeoutException

from jarvis._session import authenticated_user, impersonate
from jarvis.chat import agent_scope, derived_config, directive_filter
from jarvis.chat.agent_activity import ACTIVITY, log_activity
from jarvis.chat.macro_scheduler import compute_next_run
from jarvis.exceptions import InvalidArgumentError
from jarvis.permissions import is_system_manager, is_valid_unattended_owner
from jarvis.tools import _delegate_capability

INSTALLATION = "Jarvis Agent Installation"
LISTING = "Jarvis Agent Listing"
RUN = "Jarvis Agent Run"
CONV = "Jarvis Conversation"
_PAYROLL_DEPOSIT_AGENT = "statutory-payroll-deposit-status"

# A14: the per-INSTALLATION monthly run budget (manual + scheduled combined; failed
# runs excluded). Read from Jarvis Settings.agent_run_budget_monthly at run time; a
# floor of 31 (a full daily schedule) is enforced so a misconfigured 0 can never
# wedge every scheduled agent for a whole month. Default leaves headroom for a daily
# schedule PLUS ad-hoc manual runs.
DEFAULT_AGENT_RUN_BUDGET_MONTHLY = 62
MIN_AGENT_RUN_BUDGET_MONTHLY = 31

# A8/A15 reaper: a run genuinely stuck ``running`` past this is dead — the fleet
# run worker fails a run on exec/RPC death (A15) and record_agent_run finalizes a
# live one, so this is a pure BACKSTOP. Sits well above the max bundle
# ``timeout_s`` (manifest ceiling 5400s) so it can only ever catch orphans.
#
# It has a SECOND consumer since #672: ``_live_run`` treats a run older than this as
# not-in-flight, precisely because this is the age at which the reaper declares it
# dead. Keep the two answers to "is this run alive?" on one number, or a run becomes
# too old to count as live and too young to be reaped.
STALE_RUN_AFTER_SECONDS = 3 * 3600

# #1061 run poll (jarvis#1058). The reaper above is a 3h BACKSTOP; these are the
# cutoffs of the 5-minute sweep that asks the fleet what actually happened, so a run
# whose delegate died after dispatch is terminalized in minutes with its REAL error
# instead of three hours later as a duration timeout it never hit.
#
# POLL_GRACE_SECONDS — how long a fresh dispatch is left alone. Below this the fleet
# state is still ``queued``/``running`` in the normal case, so polling only costs an
# admin round trip per run per tick.
POLL_GRACE_SECONDS = 120
# WRITEBACK_GRACE_SECONDS — how long the bench waits, AFTER the delegate finished, for
# ``record_agent_run`` to land before calling the run finished-without-results. Measured
# from the FLEET's ``finished_at``, never from the run's own age: a two-hour scribe is
# already far past any grace the instant its fleet state flips to completed, and failing
# it with the writeback seconds in flight would mislabel a success.
WRITEBACK_GRACE_SECONDS = 600
# MISSING_RECORD_FALLBACK_SECONDS — a 404 from the fleet ("unknown agent run") means the
# host has NO record: either the run never landed, or its state file was pruned. Both are
# indistinguishable from here, so a young run is left alone (the state file may not be
# visible yet / the container may be mid-restart) and only an old one is failed.
MISSING_RECORD_FALLBACK_SECONDS = 1800
# The fleet-agent's own 404 text for a run it has no state file for
# (``jarvis_fleet_agent/main.py``: ``NotFoundError(f"unknown agent run {run_id}")``),
# relayed to the bench through admin as an Admin*Error message. Matched as a SUBSTRING,
# the same idiom as the "not an installed delegate" translation in ``_launch_audit`` —
# admin does not re-code this refusal, so the fleet's sentence is the only signal. A
# CROSS-REPO literal: renaming it fleet-side turns every lost run back into a 3h reap.
_FLEET_UNKNOWN_RUN = "unknown agent run"
# The fleet-agent's words for a run that ENDED CLEANLY on the host. Its dispatch worker
# stamps ``done`` when the container-side turn returns (fleet-agent ``main.py``,
# ``_dispatch_agent_run``); ``completed`` is accepted too so a relay or a future fleet
# that normalises the word cannot silently turn every clean exit back into "still in
# flight" (the mistake this constant replaces: the poll originally matched only
# ``completed`` and would never have seen a real ``done``).
_FLEET_FINISHED_STATUSES = ("done", "completed")
# Custom App Learning reads customer source. A fleet host deployed before its
# terminal-output projection can still return an old raw reply/error during a
# rolling upgrade. Project that response by the run's immutable marketplace slug
# before it reaches a Run error, activity row, log, or user-facing response.
_APP_LEARNING_AGENT_SLUG = "custom-app-learning"
_APP_LEARNING_SUCCESS_REPLY = "Custom App Learning finished. The server saved any verified wiki results."
_APP_LEARNING_ABORT_REPLY = "Custom App Learning ended before it completed."
_APP_LEARNING_FAILURE_MESSAGE = (
	"Custom App Learning did not complete. Retry the run or review its server status."
)
_APP_LEARNING_FLEET_STATUSES = frozenset({"missing", "queued", "running", "done", "completed", "failed"})
# Match the validated fleet ``AgentModelRef`` shape. The scheduler applies this
# again because it can read a state file from a fleet host that predates the
# fleet-side projection during a rolling deployment.
_APP_LEARNING_MODEL_PROVIDER_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")
_APP_LEARNING_MODEL_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@/-]{0,127}")
# Circuit breaker on the poll's outbound calls. The sweep is SEQUENTIAL and each admin
# call can block for admin_client.DEFAULT_TIMEOUT_S (150s), so with admin down three
# in-flight runs already outlast the 5-minute cron interval and sweeps start stacking.
# Two consecutive transport failures is enough evidence that the RELAY is down rather
# than any one run being odd, so the sweep abandons the rest of the tick.
MAX_CONSECUTIVE_POLL_FAILURES = 2

# #672: TTL on the per-installation DISPATCH lock, which is held across the slot
# claim AND the whole launch, including the admin call (admin_client.DEFAULT_TIMEOUT_S
# is 150s). Comfortably above that, because the TTL is a crash backstop and NOT a
# concurrency budget: expiring it while a launch is still in flight would hand the
# same installation to a second dispatcher, which is the thing this lock exists to
# prevent.
DISPATCH_LOCK_TTL_S = 300

# How long a slot whose launch failed waits before the sweep tries it again. The
# sweep runs every five minutes; handing the slot straight back (as the hourly sweep
# did) would record a failed run and notify the owner twelve times an hour instead of
# once. Written to ``next_run_at`` on the row, never held in the cache: pump.watchdog,
# on the same five-minute cron, ends each cycle with a full frappe.clear_cache() (see
# ``macro_scheduler._RETRY_AFTER_S``, which this mirrors). 55 minutes, not 60: until a
# site migrates, this code still runs on the old HOURLY job, and a retry exactly an
# hour out misses the next tick by seconds and waits two.
_RETRY_AFTER_S = 55 * 60

# The most installations one sweep dispatches, and how long it keeps starting new
# launches; the rest stay due and the next sweep, five minutes later, takes them, oldest
# slot first. The sweep is sequential and each launch makes an admin call: normally
# about a second, up to admin_client.DEFAULT_TIMEOUT_S (150 s) when admin is slow.
# The cron job runs on the default queue (300 s timeout on Frappe 15 and 16), and RQ
# enforces that by raising JobTimeoutException inside whatever is running. Raised
# during an admin call, it leaves it unknown whether admin got the request, so
# ``_launch_audit`` keeps that run in flight like any ambiguous dispatch. The time
# budget keeps a sweep from getting there: no launch starts after 120 s, so even one
# that waits the full admin timeout ends inside the queue's.
SWEEP_MAX_PER_TICK = 25
SWEEP_TIME_BUDGET_S = 120


# --------------------------------------------------------------------------- #
# five-minute cron
# --------------------------------------------------------------------------- #
def run_due_agent_audits() -> None:
	"""Run every enabled auditor installation whose next_run_at is due, at most
	``SWEEP_MAX_PER_TICK`` of them and none started after ``SWEEP_TIME_BUDGET_S``,
	oldest slot first. Runs as Administrator (the scheduler user); each audit executes
	as its own owner.

	Two sweeps never run at once in practice (Frappe does not enqueue a scheduled job
	that is still queued or running), and nothing here depends on that: a slot is
	claimed by a compare-and-set under the per-installation dispatch lock before it is
	launched (``_dispatch``), so an overlapping sweep reading the same due row finds it
	taken and leaves it alone."""
	now = now_datetime()
	due = frappe.get_all(
		INSTALLATION,
		filters={"enabled": 1, "schedule_enabled": 1, "next_run_at": ["<=", now]},
		fields=[
			"name",
			"owner",
			"run_as_user",
			"agent",
			"schedule_frequency",
			"schedule_time",
			"schedule_weekday",
			"schedule_day_of_month",
			"installable",
			"config",
			"source_apps_json",
			"activation_state",
			"next_run_at",
		],
		order_by="next_run_at asc, name asc",
		limit=SWEEP_MAX_PER_TICK + 1,  # one more, only to tell whether the cap was hit
	)
	if not due:
		return
	if len(due) > SWEEP_MAX_PER_TICK:
		due = due[:SWEEP_MAX_PER_TICK]
		_sweep_log(f"agent sweep: more than {SWEEP_MAX_PER_TICK} installations due; the rest wait a tick")

	seen: set = set()  # O7: dedupe identical (owner, agent, cadence, time)
	started = _sweep_clock()
	for i, row in enumerate(due):
		if _sweep_clock() - started > SWEEP_TIME_BUDGET_S:
			# The log, not an Error Log: those are forwarded to the control plane, and a
			# slow admin would add one every five minutes. The slots stay due.
			_sweep_log(f"agent sweep: time budget spent; {len(due) - i} due installations wait a tick")
			break
		# #648: fault-isolate each installation, the agent twin of #472's macro sweep.
		# The per-row try below covers only the DISPATCH; the dedupe, the schedule
		# arithmetic, the identity guards and every _record_failed / _notify_owner sat
		# OUTSIDE it, so anything they raised propagated out of the whole sweep and every
		# installation behind this one silently missed its slot, for good, since the next
		# hourly tick re-reads the same due set and dies on the same row again. The
		# concrete case was a schedule_time the arithmetic could not use, but the
		# guarantee wanted here is structural: no single poisoned row can starve a
		# tenant's agents. A failure never consumes the slot: if it raised before the
		# slot was claimed, the slot is retried about an hour later (not on every
		# five-minute sweep, which would write an Error Log twelve times an hour). If
		# it raised after the claim, the slot was taken and is not touched here.
		try:
			_sweep_one(row, now, seen)
		except Exception:
			frappe.db.rollback()
			frappe.log_error(
				title=f"jarvis scheduled agent sweep failed: {row.name}",
				message=frappe.get_traceback(),
			)
			_retry_later(row, now, expected=row.next_run_at)


def _sweep_clock() -> float:
	"""Seconds on a monotonic clock; its own function so a test can move it."""
	return time.monotonic()


def _sweep_log(message: str) -> None:
	frappe.logger("jarvis.agent_scheduler").info(message)


def _sweep_one(row, now, seen: set) -> None:
	"""Handle ONE due installation. Extracted from the loop so ``run_due_agent_audits``
	can wrap it whole (#648); every ``return`` here was a ``continue`` in the loop it
	came from. ``seen`` is the caller's dedupe set and is mutated in place."""
	from jarvis.chat.agent_closure import closed_agent_spec, retire_legacy_installation
	from jarvis.chat.agents_api import _mark_catalog_dirty, _user_allowed_for_agent

	if closed_agent_spec(row.agent):
		# A raw historic row can survive until migrate or a failed import repair.
		# Retire it without a run, dispatch, or another scheduler wake-up.
		retire_legacy_installation(row.name, row.agent)
		_mark_catalog_dirty()
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- retire closed legacy installation
		return

	key = (row.owner, row.agent, row.schedule_frequency, str(row.schedule_time))
	if key in seen:
		_advance(row, now)
		return
	seen.add(key)

	# R5-J8: never dispatch a scheduled run for a non-installable capability. A
	# reconcile marks an install installable=0 when a min_apps dependency
	# disappeared after install (the row is kept, not deleted); its run has no
	# data. Record why + consume the slot so the cadence does not busy-retry.
	if not frappe.utils.cint(row.installable):
		_record_failed(row, "scheduled audit skipped: capability not installable (app_absent_or_ineligible)")
		_advance(row, now)
		return

	# Only auditor + scribe agents run scheduled scans; an operator install
	# with a schedule set just consumes its slot (it drafts through the board,
	# not on a cron). A scribe's schedule is optional (manual run-now is the
	# primary path) but honoured here when set, so periodic re-learning works.
	listing = (
		frappe.db.get_value(LISTING, row.agent, ["nature", "status", "operator_visibility"], as_dict=True)
		or frappe._dict()
	)
	# Operator-visibility gate: a teaser/hidden (operator-withdrawn) agent's installs are
	# DISABLED and must not run. Advance ONLY the next slot (stamp_last_run=False -> no phantom
	# 'last run') so the cadence does not busy-retry; reversible (agent -> available resumes the
	# schedule, no stored state). Deliberately NOT recorded as a failed run (unlike the
	# installable / status skips below): withdrawal is a normal reversible operator decision the
	# owner cannot fix, surfaced as the "Unavailable" card + detail explanation, so a daily
	# failed-run row would be misleading spam. Mirrors run_agent_now's withdrawn gate.
	if (listing.get("operator_visibility") or "available") in ("teaser", "hidden"):
		_advance(row, now, stamp_last_run=False)
		return
	nature = listing.get("nature")
	if nature not in ("Auditor", "Scribe"):
		_advance(row, now)
		return

	# #457: an admin who deprecates a listing must stop its schedules. The push
	# already drops an unpublished agent from the roster, so the container has no
	# such delegate and a dispatched run can only fail three hours later as a
	# mislabelled timeout. ``_launch_audit`` is the authoritative gate, but refuse
	# HERE too and consume the slot: a throw out of _launch_audit lands in the
	# generic except below, which does NOT advance, so the slot would be retried
	# every 55 minutes with an Error Log each time, for a state only a human can fix.
	if (listing.get("status") or "") != "Published":
		_record_failed(
			row,
			"scheduled run skipped: this agent is no longer published "
			f"({listing.get('status') or 'unknown'}); uninstall it or ask an admin to republish it",
		)
		_advance(row, now)
		return

	# An old configuration can outlive the API save guard. Refuse it before the
	# per-installation claim and dispatch, record the reason, and consume the
	# slot. The bundled registry, not a mutable Listing row, is authoritative.
	if agent_scope.record_scope_requested(row.get("config")):
		from jarvis.chat.agent_catalog import registry_supports_record_scope

		if not registry_supports_record_scope(row.agent):
			_record_failed(
				row,
				"scheduled audit skipped: this agent does not support record-scoped runs; "
				"remove record_scope from its configuration",
			)
			_advance(row, now)
			return

	# CX5-5: a scribe writes the LIVE Org wiki with no confirmation gate, so there is
	# no such thing as a shadow scribe run — refuse it here exactly as the manual path
	# does, and consume the slot so the cadence does not busy-retry.
	if nature == "Scribe" and (row.get("activation_state") or "shadow") == "shadow":
		_record_failed(
			row,
			"scheduled run skipped: this agent writes the wiki directly; promote the "
			"installation to live to run it",
		)
		_advance(row, now)
		return

	# CX5-2: a Custom App Learning run may only read the apps an ADMIN authorized.
	# The cron has no human to ask, so it REUSES the durable selection the last
	# manual launch persisted on the installation (``source_apps_json``) — and when
	# there is none (or the selected apps have since been uninstalled) it SKIPS with
	# a recorded reason rather than launching a run that could read the whole bench.
	source_apps = None
	if _is_app_learning(row.agent):
		from jarvis.learning import app_source

		try:
			source_apps = app_source.validate_source_apps(row.get("source_apps_json") or [])
		except ValueError as e:
			_record_failed(
				row,
				f"scheduled app-learning skipped: no valid authorized app selection ({e})",
			)
			_advance(row, now)
			return

	# Phase 1 identity: the audit executes AS the install's run_as_user (its
	# jarvis__* reads are permission-bounded to that user).
	#
	# R1-F3: there is deliberately NO ``or row.owner`` fallback. A blank
	# run_as_user means the install is MISCONFIGURED, not that it should run as
	# the row owner: the owner is an identity ``_validate_run_as_escalation``
	# never litigated, so binding an unattended run to it would execute ERP
	# reads under rights nobody vetted. Refuse, record WHY, and CONSUME the slot
	# — retrying hourly would just relog the same failure 24x/day and can never
	# fix itself; a human has to set a run-as user or disable the install.
	run_as = (row.run_as_user or "").strip()
	if not run_as:
		_record_failed(
			row, "scheduled audit skipped: no run-as user on this install (set one, or disable it)"
		)
		_advance(row, now)
		return

	# S1 fail-closed identity guard — never bind a scheduled audit turn to
	# Administrator / Guest / a disabled RUN-AS user.
	if not _valid_owner(run_as):
		_record_failed(row, "scheduled audit skipped: invalid run-as user (fail-closed guard)")
		_advance(row, now)
		return

	# RBAC: the listing may have been restricted (or the run-as user's roles
	# revoked) AFTER install. Skip, record WHY, and consume the slot — never
	# dispatch a turn for a run-as identity the agent no longer permits
	# (gotcha #8 — the EXECUTING identity is gated, not the triggerer).
	if not _user_allowed_for_agent(row.agent, run_as):
		_record_failed(row, "run-as user's roles no longer permit this agent")
		_advance(row, now)
		return

	# A mapping to someone other than the owner is only honoured while whoever set it
	# is still a System Manager (or Administrator). Judged at EVERY run, so a revoked
	# setter takes the mapping down with their role. Consume the slot: only a System
	# Manager can fix it, and retrying would just relog the same failure.
	refusal = run_as_mapping_refusal(row.name, row.owner, run_as)
	if refusal:
		_record_failed(row, f"scheduled run skipped: {refusal}")
		_advance(row, now)
		return

	if row.agent == "fefo-expiry-compliance-auditor":
		# A direct DB edit can bypass both the SPA endpoint and the Installation
		# controller.  Check the FEFO policy and optional leaf before _dispatch can
		# claim a slot or create a failed run.  Return without advancing so the owner
		# can repair or disable the legacy schedule without generated side effects.
		try:
			from jarvis.chat.fefo_expiry_compliance import assert_schedule_configuration

			assert_schedule_configuration(row)
		except Exception:
			frappe.logger("jarvis.agent_scheduler").warning(
				{"event": "fefo_schedule_scope_refused", "installation": row.name}
			)
			return
	# A14 cost cap — per installation + per-tenant aggregate (the subscription is
	# the tenant's). Manual + scheduled counted together; failed rows excluded, so
	# the _record_failed row we write below can never self-perpetuate the cap.
	over, why = _over_run_budget(row.name)
	if over:
		_record_failed(row, why)
		_notify_owner(row.owner, row, reason=why)
		_advance(row, now)
		return

	# Enforced min-model: no eligible model left is a state only a human can fix, so
	# record why and consume the slot instead of retrying it.
	from jarvis.chat import agent_models

	model_gate = agent_models.gate_run(row.agent)
	if not model_gate["ok"]:
		_record_failed(row, f"scheduled run skipped: {model_gate['message']}")
		_advance(row, now)
		return

	# A selected Payroll Entry is a server-bound audit boundary. Check it as the
	# run-as user before a scheduled slot is claimed, so a stale, unreadable or
	# malformed setup produces one clear failed run instead of repeated dispatch
	# attempts or a generic fiscal-year fallback.
	from jarvis.chat.statutory_payroll_scope import configuration_issues, is_statutory_payroll

	if is_statutory_payroll(row.agent):
		with impersonate(run_as):
			issues = configuration_issues(row.config or "{}")
		if issues:
			_record_failed(
				row,
				"scheduled run skipped: select a readable submitted monthly Payroll Entry in Configure",
			)
			_advance(row, now)
			return

	from jarvis.chat.stock_variance_scope import configuration_issues as stock_issues
	from jarvis.chat.stock_variance_scope import is_stock_variance

	if is_stock_variance(row.agent):
		with impersonate(run_as):
			issues = stock_issues(row.config or "{}")
		if issues:
			_record_failed(
				row,
				"scheduled run skipped: complete the Stock Variance company, Warehouse scope and reviewer in Configure",
			)
			_advance(row, now)
			return

	_dispatch(row, now, run_as=run_as, source_apps=source_apps, model_gate=model_gate)


def _dispatch(
	row,
	now,
	*,
	run_as: str,
	source_apps: list[str] | None,
	model_gate: dict | None = None,
) -> None:
	"""Launch this installation's due audit exactly once (#672).

	Dispatch is the one step of the sweep that can be executed twice for a single
	slot, and the duplicate is unrecoverable: a second real audit, billed a second
	time against the A14 budget, for a customer whose only notification said the run
	could not be started. Three things close it and all three are load-bearing.

	1. **The lock.** Dispatch used to be an unlocked check-then-act shared with
	   ``agents_api.run_agent_now``: a manual Run Now landing in the same tick as the
	   cron had both pass their checks and both launch. Both paths now take this
	   per-installation lock, so the check and the act cannot interleave. NOT
	   acquiring it means another dispatcher owns this installation right now, so
	   this row is left EXACTLY as it is: the holder's decision is the authoritative
	   one, and advancing here as well could consume a slot the holder then declines
	   to run.
	2. **The claim.** ``_claim_slot`` writes the durable "this slot is spent" marker
	   BEFORE the launch, so a failed set_value, a killed RQ worker or an OOM leaves
	   the slot consumed rather than due. That is the safe direction: a lost slot
	   resumes at the next cadence, a duplicate audit cannot be taken back. Keying
	   idempotency on the RUN instead does not work: audits finish in minutes, so by a
	   later tick the run is ``completed`` and a liveness check sees nothing at all.
	3. **The live-run check**, which stops a SECOND CONCURRENT audit of one
	   installation rather than a second dispatch of one slot. It is bounded by run
	   freshness, never status alone (see ``_live_run``).

	The failure handling then splits on what the launch actually left behind, because
	"it raised" does not mean "nothing ran". ``_launch_audit`` commits its ``running``
	run before it dispatches, so a throw AFTER that commit that leaves the run alive is
	a failure of the bookkeeping, not of the audit, and handing the slot back there is
	exactly how the duplicate was reached. A throw from the dispatch call itself is the
	other case: ``_launch_audit`` has already stamped its own run ``failed``, nothing is
	running, and the slot is genuinely unspent, so a retry of it is scheduled 55 minutes
	out (``_retry_later``), and again after each failed retry until its next natural
	time. Reading the run rather than the exception is what tells
	the two apart.

	The fourth case, a dispatch that fails AMBIGUOUSLY (a timeout, a reset mid-flight, or
	the cron job's own RQ timeout firing during the call, where admin may already have
	started the turn), is #743. ``_launch_audit`` no longer
	records it ``failed``: it leaves the run ``running`` and re-raises AdminAmbiguousError,
	and the explicit branch below keeps the slot CLAIMED rather than retrying it. So no
	fresh run id is minted an hour later, the fleet's run-id idempotency is never bypassed,
	and the 3h stale-run reaper is the single arbiter of the still-running run. Leaving the
	customer with a ``running`` run after a timeout is the accepted cost of never billing a
	second audit for one slot.

	A Redis fault propagates out of the lock instead of dispatching, which is
	deliberate: without the lock there is no exclusivity to be had, and a slot left due
	is recoverable where a duplicate is not.
	"""
	from jarvis import admin_client
	from jarvis._redis_lock import redis_lock
	from jarvis.chat import agent_models, agent_scope

	with redis_lock(_dispatch_lock_name(row.name), timeout_s=DISPATCH_LOCK_TTL_S) as acquired:
		if not acquired:
			return
		if _live_run(row.name):
			# Already auditing: a manual Run Now, or an audit that is genuinely still
			# going. The slot's work is being done, so CONSUME it instead of queueing a
			# second concurrent audit of the same installation. Recorded like every other
			# skip in this sweep, so the customer is never left with a scheduled audit
			# that silently did not appear.
			_record_failed(row, "scheduled run skipped: an audit for this agent was already running")
			_advance(row, now)
			return
		claim = _claim_slot(row, now)
		if claim is None:
			return

		# S1 hinge: mint the run session + create conv/run INSIDE impersonate(run_as).
		# Row ownership is reassigned to the human owner inside _launch_audit; only
		# the ERP-read identity is the run-as user.
		try:
			with impersonate(run_as):
				inst = frappe.get_doc(INSTALLATION, row.name)
				# initiating_human=None is EXPLICIT (JF-021): a cron run is unattended, so
				# it has no initiating human: the scheduler user (Administrator) is not one.
				_launch_audit(
					inst,
					trigger="scheduled",
					source_apps=source_apps,
					initiating_human=None,
					model_gate=model_gate,
				)
		except admin_client.AdminAmbiguousError:
			# #743: the dispatch timed out and admin MAY be running this turn.
			# ``_launch_audit`` deliberately left the run ``running``, so the slot must
			# stay CLAIMED: do NOT _unclaim it, do NOT _record_failed, do NOT notify the
			# owner a run could not start (it may have). Keep the claim and let the 3h
			# reaper arbitrate the running run. This is the same net effect as the
			# generic ``_live_run`` branch below would reach for this row, made explicit
			# so the money decision is not read out of a liveness query.
			frappe.db.commit()  # nosemgrep: frappe-manual-commit -- claimed slot survives the sweep
			return
		except agent_models.ModelRunRefused as e:
			# The launch already failed its own run with the reason and logged the error.
			if e.token == "apply_in_progress":
				# The container was mid-apply, which clears by itself: retry the slot
				# later. Not on the next five-minute sweep: the launch already recorded
				# a failed run, and every sweep would add another.
				_retry_claimed_slot(row, now, claim)
			else:
				# Only a human or a platform upgrade fixes these: one notice, slot spent.
				_notify_owner(row.owner, row, reason=str(e))
				frappe.db.commit()  # nosemgrep: frappe-manual-commit -- spent slot survives the sweep
			return
		except agent_scope.InvalidFefoRecordScopeError:
			# A declared FEFO Warehouse root is a persistent configuration refusal,
			# not an infrastructure outage. It must never widen into company scope,
			# and retrying it every 55 minutes only creates Error Logs until an owner
			# corrects the declaration. Record a safe action for the owner and consume
			# this cadence slot. Do not include the Warehouse name: the scheduler runs
			# as Administrator and the row may not be visible to the installation owner.
			_record_failed(
				row,
				"scheduled FEFO audit skipped: update or remove the declared Warehouse scope in agent configuration",
			)
			return
		except Exception:
			frappe.log_error(
				title=f"jarvis scheduled audit failed: {row.name}",
				message=frappe.get_traceback(),
			)
			# Did the audit actually start? Only the launch itself can have written a
			# live run here (the lock is still held and there was none before the
			# claim), and ``_launch_audit`` is atomic up to its own commit, so this
			# answers honestly rather than guessing from the exception.
			if _live_run(row.name):
				# It is running. Recording a ``failed`` run, telling the owner nothing
				# started, and handing the slot back would each be untrue, and the last
				# one is the duplicate dispatch this whole path exists to prevent. Keep
				# the claim; the Error Log above is the operator's signal.
				frappe.db.commit()  # nosemgrep: frappe-manual-commit -- running claim survives the sweep
				return
			# Nothing durable was created, so this slot really is unspent: retry it about
			# an hour from now. The retry is scheduled FIRST: the record and the notice
			# after it can fail, and the claim would then stand with nothing to retry.
			# compute_next_run(from=now) means even a long outage yields ONE next slot,
			# never a backfill storm.
			retried = _retry_claimed_slot(row, now, claim)
			_record_failed(row, "scheduled audit enqueue failed; see Error Log")
			_notify_owner(row.owner, row, retry_scheduled=retried)


# --------------------------------------------------------------------------- #
# A8 stale-run reaper (backstop) — hooks cron
# --------------------------------------------------------------------------- #
def reap_stale_agent_runs() -> int:
	"""Terminalize agent runs stuck ``running`` past ``STALE_RUN_AFTER_SECONDS`` and
	tear down their orphaned per-run session rows (A8). Backstop only: a healthy run
	finalizes via ``record_agent_run`` and a dead delegate fails itself via the
	fleet worker (A15); this catches the crash that killed both. Returns the count
	terminalized. Runs as Administrator (scheduler); best-effort, never raises out.

	CA-4 (server-owned scribe completion): a Custom App Learning *scribe* delegate
	writes wiki pages via ``record_app_wiki`` (which stamps ``pages_written`` on the
	run) and is MEANT to call ``finish_app_learning_run`` to reach ``completed`` —
	but the model may simply forget. Completion must not depend on model behavior:
	a stuck scribe run whose durable page tally proves it SUCCEEDED is reconciled to
	``completed`` here (not mislabeled ``failed``). Everything else is a genuinely
	dead run and is failed as before.

	CA2-4 (finish-vs-sweep race): the cached status/tally from the bulk scan may be
	STALE — a concurrent ``record_app_wiki``/``finish`` can complete a run between the
	scan and its transition here. Each candidate is therefore re-read under a ROW LOCK
	and transitioned with a COMPARE-AND-SET on ``status='running'``: a row a concurrent
	finish already moved off running is LEFT ALONE, and the per-run session is torn down
	only AFTER the transition is won + committed. That whole locked transition lives in
	``_terminalize_stuck_run``, shared with the #1061 poll so the two sweeps cannot
	drift apart on it.

	It also purges the run rows an uninstall kept for last month's budget
	(``purge_kept_budget_rows``), riding on this hourly entry because a new scheduler
	entry only exists after a migrate."""
	_purge_kept_budget_rows_quietly()
	cutoff = now_datetime() - timedelta(seconds=STALE_RUN_AFTER_SECONDS)
	reaped = 0
	for r in _stale_candidates(cutoff):
		try:
			if _terminalize_stuck_run(
				r.name,
				error="run exceeded max duration; reaped by the stale-run sweep (A8 backstop)",
				detail="reaped: run exceeded max duration",
			):
				reaped += 1
		except Exception:
			frappe.log_error(
				title=f"jarvis agent: stale-run reap failed: {r.name}",
				message=frappe.get_traceback(),
			)
	return reaped


def _terminalize_stuck_run(run_name: str, *, error: str, detail: str) -> bool:
	"""Terminalize ONE run that is still ``running`` when it should not be. Returns True
	iff this call is the one that transitioned it.

	Shared by both sweeps that terminalize from the outside — the 3h stale-run reaper
	(A8) and the 5-minute fleet poll (#1061). One copy on purpose: they differ only in
	WHEN they decide a run is stuck and in the sentence they record, never in how the
	transition is made, and two copies of a compare-and-set are two chances to drift.

	Re-reads under a ROW LOCK immediately before deciding. The row lock serializes
	against a concurrent ``record_app_wiki``/``finish`` (both write this row), so the
	status + tally acted on are current, not a possibly-stale scan snapshot; a row a
	concurrent finish already moved off ``running`` is LEFT ALONE (never overwrite a
	real outcome with failed), which is also what makes an operator's ``stopped`` win.

	CA-4 (server-owned scribe completion): a Custom App Learning *scribe* whose durable
	page tally proves it SUCCEEDED is reconciled to ``completed`` rather than mislabelled
	``failed`` — completion must not depend on the model remembering to call finish. This
	ruling belongs to the run's OWN durable evidence, not to the reason the caller decided
	the run was stuck, which is why EVERY outside-in terminalization comes through here:
	pages already written are pages already written, whether the sweep's trigger was the
	3h clock, a fleet-reported failure, or a lost fleet record."""
	from jarvis.chat import agent_runs
	from jarvis.tools.record_app_wiki import reconcile_run_pages

	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- fresh snapshot before locking read
	cur = frappe.db.get_value(
		RUN,
		run_name,
		["status", "pages_written", "agent", "session_key", "owner", "installation"],
		as_dict=True,
		for_update=True,
	)
	if not cur or cur.status != "running":
		# A concurrent finish / stop already moved it off running — leave it alone.
		# Release the lock and move on.
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- release row lock
		return False
	nature = (frappe.db.get_value(LISTING, cur.agent, "nature") or "").strip().title()
	pages = int(cur.pages_written or 0)
	pages_meta = None
	if nature == "Scribe" and pages == 0:
		# CA2-3 fallback: rebuild the tally from page provenance before failing a
		# scribe run whose stored tally reads zero, so real work is never lost.
		pages_meta = reconcile_run_pages(run_name)
		if pages_meta is None:
			# CA3-4: the provenance QUERY failed — the true page count is UNKNOWN.
			# Neither terminalization is safe (completing with 0 would drop real
			# pages; failing would mislabel a success), so leave the run running and
			# retry on the next sweep. Release the row lock and move on.
			frappe.db.commit()  # nosemgrep: frappe-manual-commit -- release row lock
			return False
		pages = pages_meta["count"]
	if nature == "Scribe" and pages > 0:
		# Server-owned terminalization: the pages are already durably written,
		# so this is an honest SUCCESS the model merely never finalized. Complete
		# it with its tally rather than failing real work.
		values = {"status": "completed", "finished_at": frappe.utils.now()}
		if pages_meta is not None:
			# CA3-4: the tally was rebuilt from provenance (the stored one read 0) —
			# PERSIST the reconciled ``pages_written`` + ``pages_json`` in the SAME
			# locked terminalization write, so a run completed off provenance shows
			# its real page count + list in the durable tally + the Runs UI, never 0.
			values["pages_written"] = pages
			values["pages_json"] = frappe.as_json(pages_meta["pages"])[:60000]
		frappe.db.set_value(RUN, run_name, values, update_modified=False)
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- persist before session teardown
		agent_runs.teardown_run_session(cur.session_key)
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- survive later deadlock
		log_activity(
			agent=cur.agent,
			agent_title=frappe.db.get_value(LISTING, cur.agent, "title"),
			installation=cur.installation,
			action="run_completed",
			run=run_name,
			detail=f"reconciled to completed: scribe wrote {pages} page(s); finish not called",
			owner=cur.owner,
		)
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- completion survives later runs
		return True
	# The row lock is already held and the compare-and-set above has already
	# established that the row is still ``running``, so this goes straight to
	# the shared terminalization tail.
	_terminalize_failed(
		run_name,
		agent=cur.agent,
		installation=cur.installation,
		session_key=cur.session_key,
		owner=cur.owner,
		error=error,
		detail=detail,
	)
	return True


def _stale_candidates(cutoff) -> list:
	"""Runs stuck ``running`` past ``cutoff`` — the candidate set of BOTH outside-in
	sweeps (the A8 reaper at 3h, the #1061 poll at 2 minutes; only the cutoff differs).
	Factored so the CA2-4 compare-and-set (re-read under a row lock before
	transitioning) can be exercised against a deliberately-stale snapshot in tests."""
	return frappe.get_all(
		RUN,
		filters={"status": "running", "started_at": ["<", cutoff]},
		fields=[
			"name",
			"session_key",
			"owner",
			"agent",
			"installation",
			"pages_written",
			"started_at",
		],
	)


def _terminalize_failed(
	run_name: str,
	*,
	agent: str | None,
	installation: str | None,
	session_key: str | None,
	owner: str | None,
	error: str,
	detail: str | None = None,
) -> None:
	"""Stamp a run ``failed`` + tear down its bearer + log the activity — the tail
	shared by every path that kills a RUNNING run.

	The caller must already have established that the row is still ``running``:
	the reaper holds the row lock from its compare-and-set, ``fail_run`` takes one.
	Ordering is load-bearing — the status write is committed (releasing the row
	lock) BEFORE the session teardown, so a teardown never runs under the lock."""
	from jarvis.chat import agent_runs

	frappe.db.set_value(
		RUN,
		run_name,
		{
			"status": "failed",
			"finished_at": frappe.utils.now(),
			"error": (error or "")[:140],
		},
		update_modified=False,
	)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- persist before session teardown
	# A8: the session bearer must not outlive the (now-failed) run.
	agent_runs.teardown_run_session(session_key)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- survive later deadlock
	log_activity(
		agent=agent,
		agent_title=frappe.db.get_value(LISTING, agent, "title") if agent else "",
		installation=installation,
		action="run_failed",
		run=run_name,
		detail=(detail or error or "")[:140],
		owner=owner,
	)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- failure survives later runs


def fail_locked_run(run, error: str, *, detail: str | None = None) -> bool:
	"""Fail a Run whose caller already holds its ``FOR UPDATE`` row lock.

	The status check and terminal write stay in one lock interval. This is for
	server paths which already proved a run identity and must not release it only
	to have :func:`fail_run` lock a newer state. The terminal tail commits before
	session teardown, as required by :func:`_terminalize_failed`.
	"""
	if not isinstance(run, dict) or run.get("status") != "running" or not run.get("name"):
		return False
	_terminalize_failed(
		run.name,
		agent=run.get("agent"),
		installation=run.get("installation"),
		session_key=run.get("session_key"),
		owner=run.get("owner"),
		error=error,
		detail=detail,
	)
	return True


def fail_run(run_name: str, error: str, *, detail: str | None = None) -> bool:
	"""Terminalize a RUNNING agent run as ``failed`` with ``error``. Returns True
	iff this call is the one that transitioned it.

	The honest-failure entry point for a run that is provably dead before it can
	finalize itself — today, a delegate whose capability contract authorises no
	tool at all (JF-017), which is refused on every call INCLUDING the
	``record_agent_run`` writeback. Without this the row would sit ``running``
	until the 3h stale-run sweep relabelled it "exceeded max duration", sending
	the customer after a timeout that never happened.

	Same discipline as the sweep: commit first so the ``FOR UPDATE`` opens the
	read view, compare-and-set on ``status='running'`` under the row lock so a
	concurrent finish is never overwritten with ``failed``. Best-effort — a
	failure to record the failure must never take down the caller's response."""
	if not run_name:
		return False
	try:
		frappe.db.commit()  # REPEATABLE-READ discipline: FOR UPDATE goes first
		cur = frappe.db.get_value(
			RUN,
			run_name,
			["name", "status", "agent", "installation", "session_key", "owner"],
			as_dict=True,
			for_update=True,
		)
		if not cur or cur.status != "running":
			frappe.db.commit()  # release the lock; a concurrent finish already won
			return False
		return fail_locked_run(cur, error, detail=detail)
	except Exception:
		frappe.log_error(
			title=f"jarvis agent: run failure stamp failed: {run_name}",
			message=frappe.get_traceback(),
		)
		return False


# --------------------------------------------------------------------------- #
# #1061 dispatched-run poll (jarvis#1058) — hooks cron, every 5 minutes
# --------------------------------------------------------------------------- #
def poll_dispatched_runs() -> int:
	"""Ask the fleet what actually happened to each run the bench still believes is
	``running``, and terminalize the ones that are over. Returns the count transitioned.
	Runs as Administrator (scheduler); best-effort, never raises out.

	The bench used to learn a run's outcome from exactly ONE source: the delegate's own
	``record_agent_run`` writeback. A delegate that died after dispatch — a container
	restart, a stale gateway roster (jarvis#1058), an exec failure the fleet recorded but
	nobody read — therefore left the row ``running`` for three hours, blocking every
	further run of that installation behind the #672 liveness guard, before the reaper
	relabelled it "exceeded max duration": a timeout it never hit, and a diagnosis that
	sent the customer looking in the wrong place.

	This closes that loop from the other side. It NEVER touches a row that is not still
	``running``: every terminal write goes through ``fail_run`` /
	``_terminalize_stuck_run``, which re-read under a row lock and compare-and-set on
	``status='running'``. So an operator's ``stop_agent_run``, a real writeback and this
	sweep can race freely — the first to win the lock decides, and a later fleet flip can
	never overwrite a stopped or completed run.

	The reaper stays: it is the backstop for everything this cannot see (admin down, the
	relay itself broken), which is why an unreachable admin here is a SKIP, never a
	failure verdict."""
	from jarvis import admin_client

	now = now_datetime()
	cutoff = now - timedelta(seconds=POLL_GRACE_SECONDS)
	candidates = _stale_candidates(cutoff)
	terminalized = 0
	unreachable = 0
	consecutive = 0
	abandoned = 0
	for i, r in enumerate(candidates):
		# Per-run fault isolation (the health_check 1020 lesson): one poisoned row must
		# never abort the sweep and starve every run behind it.
		try:
			try:
				state = _polled_state(admin_client.get_agent_run_status(r.name))
			except Exception as e:
				# Deliberately caught by MESSAGE, not by class. A relayed fleet 404 arrives
				# as an Admin*Error whose class is shared with genuine transport faults
				# (AdminRejectedError IS an AdminUnreachableError), so branching on the
				# class first would swallow every lost-record case forever.
				if _FLEET_UNKNOWN_RUN not in str(e).lower():
					# Transport / admin fault: skip this run, the reaper backstops it.
					unreachable += 1
					consecutive += 1
					if consecutive >= MAX_CONSECUTIVE_POLL_FAILURES:
						# CIRCUIT BREAKER. Each call can block for admin_client's full
						# DEFAULT_TIMEOUT_S (150s), and this sweep is sequential on a 5-minute
						# cron, so with admin down even three in-flight runs push one tick past
						# the next and the sweeps stack — an outage would spend the scheduler
						# on calls that are all going to time out anyway. Two consecutive
						# transport failures is enough evidence that the relay, not the run, is
						# the problem: abandon the rest of the sweep and let the next tick
						# retry from the top.
						abandoned = len(candidates) - (i + 1)
						break
					continue
				state = {"status": "missing"}
			consecutive = 0  # a readable answer (a relayed 404 included) closes the breaker
			if _reconcile_polled_run(r, state, now):
				terminalized += 1
		except Exception:
			frappe.log_error(
				title=f"jarvis agent: run poll failed: {r.name}",
				message=frappe.get_traceback(),
			)
	if not unreachable:
		try:
			_backfill_model_used(now)
		except Exception:
			frappe.log_error(title="jarvis agent: model_used backfill failed", message=frappe.get_traceback())
	if unreachable:
		# ONE line per sweep, not one per run: an admin outage would otherwise write an
		# Error Log row for every in-flight run every five minutes.
		frappe.log_error(
			title="jarvis agent: run poll could not reach admin",
			message=(
				f"{unreachable} dispatched run(s) failed to poll and {abandoned} more were "
				f"left unattempted (breaker opened after {MAX_CONSECUTIVE_POLL_FAILURES} "
				"consecutive transport failures). No run state was changed; the next tick "
				"retries and the stale-run reaper remains the backstop."
			),
		)
	return terminalized


# A run finished through its own writeback is never polled above, but the fleet
# reports ``model_used`` only once it is terminal: ask once more for pinned runs
# that finished recently (enforced min-model only, so flag-off admin traffic is
# unchanged).
MODEL_USED_BACKFILL_WINDOW_SECONDS = 1200
MODEL_USED_BACKFILL_MIN_AGE_SECONDS = 60
MODEL_USED_BACKFILL_BATCH = 20
# A run the fleet keeps answering for without model_used is asked this often, then
# skipped, so it cannot hold newer runs out of the batch for the whole window.
MODEL_USED_BACKFILL_ATTEMPTS = 2
MODEL_USED_BACKFILL_SCAN = 200


def _backfill_model_used(now) -> int:
	from jarvis import admin_client
	from jarvis.chat import agent_models

	if not agent_models.is_enforced():
		return 0
	rows = frappe.get_all(
		RUN,
		filters=[
			["status", "in", ["completed", "partial", "failed", "stopped"]],
			["model_source", "in", list(agent_models.PINNED_SOURCES)],
			["model_rendered", "is", "set"],
			["model_used", "is", "not set"],
			["finished_at", ">", now - timedelta(seconds=MODEL_USED_BACKFILL_WINDOW_SECONDS)],
			["finished_at", "<", now - timedelta(seconds=MODEL_USED_BACKFILL_MIN_AGE_SECONDS)],
		],
		fields=["name", "agent"],
		order_by="finished_at asc",
		limit=MODEL_USED_BACKFILL_SCAN,
		ignore_permissions=True,
	)
	cache = frappe.cache()
	stored = asked = 0
	pool = None
	for row in rows:
		name = row.name
		if asked >= MODEL_USED_BACKFILL_BATCH:
			break
		key = f"jarvis:model_used_backfill:{name}"
		tries = frappe.utils.cint(cache.get_value(key, expires=True))
		if tries >= MODEL_USED_BACKFILL_ATTEMPTS:
			continue
		asked += 1
		try:
			state = _safe_app_learning_fleet_state(
				row, _polled_state(admin_client.get_agent_run_status(name))
			)
		except Exception as e:
			if _FLEET_UNKNOWN_RUN not in str(e).lower() and not isinstance(
				e, admin_client.AdminValidationError
			):
				break  # relay trouble: the next tick retries inside the window
			state = {}  # this run only
		cache.set_value(key, tries + 1, expires_in_sec=MODEL_USED_BACKFILL_WINDOW_SECONDS)
		if state.get("model_used"):
			if pool is None:
				pool = agent_models.model_pool()
			agent_models.record_model_used(name, state, pool=pool)
			stored += 1
	if stored:
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- persist before external call
	return stored


def _polled_state(payload) -> dict:
	"""The fleet's run-state record out of whatever the relay returned.

	``admin_client._do_post`` already peels Frappe's ``message`` wrapper, but admin's OWN
	success envelope survives it: ``api.tenant.agent_run_status`` returns
	``{"ok": True, "data": {<run state>}}``, so the state sits one level further down than
	``admin_client.get_agent_run_status``'s docstring suggests. Reading only the envelope
	would be just as brittle in the other direction, so accept both shapes — a poll that
	misreads the wrapper sees a blank status and silently never terminalizes anything,
	which is the failure mode this whole sweep exists to remove."""
	if not isinstance(payload, dict):
		return {}
	data = payload.get("data")
	if isinstance(data, dict) and ("status" in data or "run_id" in data):
		return data
	return payload


def _safe_app_learning_fleet_state(row, state: dict) -> dict:
	"""Return a source-free fleet projection for Custom App Learning only.
	Fleet owns the primary projection. This is the mixed-version backstop: while
	fleet-first deployment reaches every host, an old terminal file can still be
	read through admin. The scheduler must not turn that old reply or error into a
	Jarvis Agent Run, activity record, error log, or user response.
	"""
	if not isinstance(state, dict) or getattr(row, "agent", None) != _APP_LEARNING_AGENT_SLUG:
		return state

	raw_status = state.get("status")
	status = raw_status.strip().lower() if isinstance(raw_status, str) else "failed"
	if status not in _APP_LEARNING_FLEET_STATUSES:
		status = "failed"
	raw_result = state.get("result")
	if not isinstance(raw_result, dict):
		raw_result = {}
	raw_gateway_status = raw_result.get("gateway_status")
	raw_summary = raw_result.get("summary")
	aborted = (
		isinstance(raw_gateway_status, str)
		and raw_gateway_status.strip().lower()
		in {"error", "failed", "rejected", "denied", "cancelled", "aborted", "timeout"}
	) or (isinstance(raw_summary, str) and raw_summary.strip().lower() == "aborted")
	finished_at = state.get("finished_at")
	return {
		"status": status,
		"finished_at": finished_at if isinstance(finished_at, (int, float)) else None,
		"model_used": _safe_app_learning_model_used(state.get("model_used")),
		"result": (
			{
				"reply": _APP_LEARNING_ABORT_REPLY if aborted else _APP_LEARNING_SUCCESS_REPLY,
				"canvas_ref": [],
				"gateway_status": "aborted" if aborted else "completed",
				"summary": "aborted" if aborted else "completed",
				"private_terminal": True,
			}
			if status in _FLEET_FINISHED_STATUSES
			else None
		),
		"error": (
			{"code": "run_failed", "message": _APP_LEARNING_FAILURE_MESSAGE} if status == "failed" else None
		),
	}


def _safe_app_learning_model_used(value) -> dict | None:
	"""Return only a complete, bounded fleet model record.

	``model_used`` is observability, not model output. An old fleet state is
	untrusted here, so no partial record, extra key, or non-model-shaped text can
	pass through this rollout fallback.
	"""
	if not isinstance(value, dict) or set(value) != {"provider", "model"}:
		return None
	provider = value["provider"]
	model = value["model"]
	if (
		not isinstance(model, str)
		or not _APP_LEARNING_MODEL_ID_RE.fullmatch(model)
		or (
			provider is not None
			and (not isinstance(provider, str) or not _APP_LEARNING_MODEL_PROVIDER_RE.fullmatch(provider))
		)
	):
		return None
	return {"provider": provider, "model": model}


def _reconcile_polled_run(row, state: dict, now) -> bool:
	"""Decide what the fleet's run-state means for a bench row still ``running``, and
	transition it if it is over. Returns True iff this call terminalized it.

	``state`` is the fleet's run-state record relayed verbatim through admin
	(``{run_id, status: queued|running|completed|failed, error, finished_at, ...}``),
	plus the synthetic ``missing`` this module uses for a relayed 404."""
	state = _safe_app_learning_fleet_state(row, state)
	status = (state.get("status") or "").strip().lower()
	if state.get("model_used"):
		# Observability only: it must never stop the run from terminalizing below.
		try:
			from jarvis.chat.agent_models import record_model_used

			record_model_used(row.name, state)
		except Exception:
			frappe.log_error(
				title=f"jarvis agent: model_used record failed: {row.name}", message=frappe.get_traceback()
			)

	# Every terminal branch below goes through ``_terminalize_stuck_run``, never through
	# ``fail_run`` directly: the CA-4 scribe ruling is keyed on the run's OWN durable page
	# tally, not on why the sweep decided the run was over. Calling fail_run here stamped
	# ``failed`` on a scribe that had already written its pages, while the reaper
	# reconciled the identical row to ``completed`` — the same run reported two different
	# outcomes depending on which sweep reached it first.
	if status == "missing":
		# The host has NO record of this run. Either it never landed, or its state file
		# was pruned. Indistinguishable from here, so age is the only honest tiebreak:
		# a young run may simply not be visible yet (container mid-restart, a state
		# write not yet flushed) and is left alone.
		if _run_age_seconds(row, now) < MISSING_RECORD_FALLBACK_SECONDS:
			return False
		return _terminalize_stuck_run(
			row.name,
			error="the agent host has no record of this run; it never started or its state was lost",
			detail="polled: no run record on the host",
		)

	if status == "failed":
		# The delegate really failed and the fleet knows why. Surface THAT sentence, not
		# a generic one: this is the whole point of polling rather than waiting for the
		# reaper's "exceeded max duration".
		return _terminalize_stuck_run(
			row.name,
			error=_fleet_error_message(state, agent=row.agent),
			detail=(
				"polled: Ticket Triage host result was refused"
				if _is_ticket_triage_agent(row.agent)
				else "polled: the delegate reported a failure"
			),
		)

	if status not in _FLEET_FINISHED_STATUSES:
		# queued / running / anything unrecognised: still in flight as far as the host is
		# concerned. Leave it alone — an unknown state is never a verdict.
		return False

	# The host can report a clean ``done`` while its OWN result says the turn never
	# really finished - a gateway timeout/abort still writes a "done" run-state (the
	# process exited), with the honest verdict buried in ``result`` instead. Read
	# there BEFORE the writeback grace: waiting it out just delays the same "delegate
	# finished without recording results" non-answer by five more minutes, discarding
	# the real reason (``result.reply``) the gateway already handed us.
	result = state.get("result")
	if isinstance(result, dict):
		gateway_status = result.get("gateway_status")
		aborted = gateway_status not in ("ok", "completed", "", None) or result.get("summary") == "aborted"
		if aborted:
			return _terminalize_stuck_run(
				row.name,
				error=_gateway_abort_error_message(result, gateway_status, agent=row.agent),
				detail=(
					"polled: Ticket Triage gateway result was refused"
					if _is_ticket_triage_agent(row.agent)
					else f"polled: gateway reported {gateway_status}"
				),
			)

	# Finished on the host, still ``running`` on the bench: the writeback is either in
	# flight or it is never coming. Wait out the grace before deciding, measured from the
	# host's own finish time (see WRITEBACK_GRACE_SECONDS).
	if _writeback_grace_age(state, row, now) < WRITEBACK_GRACE_SECONDS:
		return False
	# Past the grace. A scribe whose durable page tally proves it wrote real pages is
	# COMPLETED, not failed — the shared helper owns that ruling, exactly as the reaper
	# gets it.
	return _terminalize_stuck_run(
		row.name,
		error="delegate finished without recording results",
		detail="polled: delegate finished without recording results",
	)


def _gateway_abort_error_message(result: dict, gateway_status, *, agent: str | None = None) -> str:
	"""The delegate's real abort sentence out of the fleet result's ``reply`` - its
	first line, trimmed to the same 140-char budget every polled error uses - falling
	back to a generic-but-honest sentence naming the gateway status when there is no
	reply to read."""
	if _is_ticket_triage_agent(agent):
		return "Ticket Triage stopped before it could safely complete."
	reply = result.get("reply")
	if isinstance(reply, str) and reply.strip():
		first_line = reply.strip().splitlines()[0].strip()
		if first_line:
			return first_line[:140]
	return f"the agent turn was aborted by the gateway ({gateway_status})"


def _fleet_error_message(state: dict, *, agent: str | None = None) -> str:
	"""The delegate's real failure sentence out of the fleet run-state ``error``
	(``{code, message}``), falling back to something honest rather than empty — an
	error field the customer reads as blank is worse than a generic sentence."""
	if _is_ticket_triage_agent(agent):
		return "Ticket Triage stopped before it could safely complete."
	err = state.get("error")
	if isinstance(err, dict):
		msg = (err.get("message") or "").strip() or (err.get("code") or "").strip()
		if msg:
			return msg[:140]
	elif isinstance(err, str) and err.strip():
		return err.strip()[:140]
	return "the agent host reported this run as failed"


def _run_age_seconds(row, now) -> float:
	"""Seconds since the bench dispatched this run. 0.0 when ``started_at`` is unreadable
	— which reads as "too young to judge", the fail-safe direction for every caller here."""
	try:
		return (now - frappe.utils.get_datetime(row.started_at)).total_seconds()
	except Exception:
		return 0.0


def _writeback_grace_age(state: dict, row, now) -> float:
	"""Seconds since the DELEGATE finished — what the writeback grace must be measured
	from. Anchoring it on the run's own age would fail any run longer than the grace the
	instant its fleet state flipped to completed, with the writeback still seconds in
	flight, which is precisely the long scribe run this sweep must not mislabel.

	The fleet stamps ``finished_at`` as a UNIX epoch float (fleet-agent
	``agent_run.new_run_state``). Falls back to the bench-side run age only when the
	relayed state carries none."""
	finished = state.get("finished_at")
	if finished is not None:
		try:
			delta = time.time() - float(finished)
		except (TypeError, ValueError):
			delta = -1.0
		if delta >= 0:
			return delta
	return _run_age_seconds(row, now)


# --------------------------------------------------------------------------- #
# shared launch (scheduler + manual run_agent_now take the SAME path)
# --------------------------------------------------------------------------- #
def _resolve_initiating_human(trigger: str, initiating_human: str | None) -> str | None:
	"""JF-021 — the validated human to stamp as a run's immutable ``initiating_human``.

	Provenance is PASSED IN, never read from ambient session state. By the time
	``_launch_audit`` runs, BOTH launch paths have already switched the session to the
	installation's ``run_as_user``, so ``frappe.session.user`` is the EXECUTING identity;
	stamping it misattributed every manual run whose triggerer != run-as user, forever
	(the field is immutable once inserted).

	Fail-closed rules:

	* **scheduled** — no human initiates a cron run, so the field stays empty. A caller
	  that supplies one is REFUSED rather than believed (attributing an unattended run
	  to a person is exactly the lie this field exists to prevent).
	* **manual** — the identity must equal the AUTHENTICATED session user of this
	  request (``jarvis._session.authenticated_user`` — the user as of BEFORE any
	  ``impersonate`` switch). A supplied value can therefore only ever CONFIRM what the
	  server already knows; it can never introduce a third identity, so nothing
	  client-reachable can forge attribution. Omitting it resolves to that same
	  authenticated user (the in-process callers that never impersonate).
	* the resolved identity must be a real ENABLED User and never Guest — an
	  unattributable "human" is refused, not stamped.
	"""
	if trigger != "manual":
		if initiating_human:
			frappe.throw(_("This scheduled run named a person as its starter, so it did not start."))
		return None

	# The pre-impersonation session user: the server's own answer to "who triggered
	# this", derived independently of whatever the caller passed.
	actual = (authenticated_user() or "").strip()
	human = (initiating_human or actual).strip()
	if human != actual:
		frappe.throw(
			_("The run did not start because it named another person as its starter."),
			frappe.PermissionError,
		)
	if human in ("", "Guest") or not frappe.db.get_value("User", human, "enabled"):
		frappe.throw(
			_(
				"The run did not start because your user account is not enabled. Ask your workspace admin to enable it."
			)
		)
	return human


def _launch_audit(
	inst,
	trigger: str,
	source_apps: list[str] | None = None,
	initiating_human: str | None = None,
	model_gate: dict | None = None,
) -> dict:
	"""Create the audit conversation + a ``running`` Jarvis Agent Run + enqueue
	the triggering turn. MUST run as the installation owner (the scheduler
	set_user's it; run_agent_now is already the owner). Returns
	``{run, conversation, session_key}``. Identity/budget guards + next_run_at
	advancement are the caller's job.

	``initiating_human`` (JF-021) is the human who triggered a MANUAL run, captured by
	the caller BEFORE it impersonated the run-as user and validated here by
	``_resolve_initiating_human``. The scheduler passes ``None`` — a cron run has no
	initiating human.

	``source_apps`` (CX5-2) is the Custom App Learning run's ADMIN-AUTHORIZED app
	selection, already validated by the caller (``app_source.validate_source_apps``).
	It is stamped SERVER-SIDE into the run's ``scope_json`` and is the ONLY thing
	that authorises the source-read/wiki tools to touch an app — the model can
	neither author nor widen it. Both launch paths (manual + cron) must supply it
	for that agent; ``None`` leaves the run with no authorized apps, i.e. the tools
	refuse everything."""
	from jarvis.chat.agent_closure import assert_launch_allowed

	assert_launch_allowed(inst.agent, inst)
	listing = frappe.get_doc(LISTING, inst.agent)
	owner = inst.owner
	from jarvis.chat import operator_review, reorder_review, ticket_triage

	review_backend = operator_review.backend(inst.agent)
	# Native Reorder and Ticket Triage keep distinct typed configuration. Neither
	# may fall through to the generic operator path or overwrite the other's stamp.
	if inst.agent == reorder_review.AGENT:
		review_config = reorder_review.configuration(inst)
	elif _is_ticket_triage_agent(inst.agent):
		review_config = ticket_triage.configuration(inst)
	else:
		review_config = review_backend.configuration(inst) if review_backend else None
	stock_variance_config = None
	if review_config and trigger != "manual":
		frappe.throw("Operator evidence review supports manual runs only.")
	deposit_launch = None
	if inst.agent == _PAYROLL_DEPOSIT_AGENT:
		# Capture this before the Run exists. The source tool later reads only this
		# immutable Run value, never the mutable installation row.
		from jarvis.chat import payroll_deposit_snapshot

		deposit_launch = payroll_deposit_snapshot.launch_config(inst)
	# Phase 1 identity: the run's ERP-read identity. The caller (scheduler /
	# run_agent_now) has already switched the session to this user, so
	# frappe.session.user == run_as_user here — scope + watermark below are
	# resolved AS the run-as user (permission-bounded).
	#
	# R1-F3: the LAST line of defence, and the reason no ``or owner`` fallback
	# survives anywhere on the run path. ``run_as_user`` is no longer ``reqd`` (a
	# legacy row carrying none must stay DISABLEABLE) and the controller check that
	# replaced it lives in ``validate()``, which frappe skips WHOLESALE under
	# ``flags.ignore_validate`` (``run_before_save_methods`` returns early;
	# ``_validate`` — the ``reqd`` enforcer — is what always runs). So a future
	# seeder/importer adopting that flag could persist an ENABLED install with no
	# executing identity. Refuse to dispatch it rather than falling back to the row
	# OWNER: that identity was never litigated by the escalation guard, so the
	# fallback amounts to a privilege grant nobody reviewed. Thrown BEFORE any row
	# is inserted, so a refused launch leaves no orphan conversation/run.
	run_as_user = (inst.run_as_user or "").strip()
	if not run_as_user:
		frappe.throw(
			_(
				"No user is chosen for this agent, so it could not start. Choose a user on the agent "
				"installation, or ask your workspace admin to choose one."
			)
		)

	# Reviewer invariant - the AUTHORITATIVE accountable-reviewer control (PP-4). An auditor's
	# findings must have a named accountable reviewer; the installation backfills one, but a row
	# created via ignore_validate (or a future path that bypasses validate) could be blank. The
	# bench holds this invariant HERE so the container evaluator never has to mirror it - a
	# delegate that mis-judges "no reviewer" can no longer self-block a properly configured run.
	# Thrown BEFORE any row is inserted, so a refused launch leaves no orphan conversation/run.
	if not (inst.reviewer or "").strip():
		frappe.throw(
			_(
				"This agent installation has no accountable reviewer, so its findings would "
				"have no owner. Set a reviewer on the installation, or disable it."
			)
		)

	# Statutory Payroll can run only over one exact, readable, completed monthly
	# Payroll Entry. This is checked before any conversation, Run or session row
	# exists. The installation controller checks normal saves too; this protects
	# legacy rows and every direct launch path.
	from jarvis.chat.statutory_payroll_scope import is_statutory_payroll, require_configuration

	if is_statutory_payroll(inst.agent):
		# Do not rely on callers to have already changed identity. A future direct
		# launch path must not validate a Payroll Entry as an elevated caller and
		# then create a session for a narrower run-as user.
		from jarvis._session import impersonate

		with impersonate(run_as_user):
			require_configuration(inst.config or "{}")

	from jarvis.chat.stock_variance_scope import is_stock_variance
	from jarvis.chat.stock_variance_scope import require_configuration as require_stock_configuration

	if is_stock_variance(inst.agent):
		from jarvis._session import impersonate

		with impersonate(run_as_user):
			validated_stock_config = require_stock_configuration(inst.config or "{}")
		stock_variance_config = _stock_variance_assessment_config(validated_stock_config)

	# The delegate's engagement settings are a launch-time fact, not a live view of
	# ``Installation.config``. Resolve only declared, non-scope values after the
	# statutory boundary has passed validation. A later settings save must never
	# alter an active run's evidence or make a model guess a gate value.
	engagement_config = (
		payroll_deposit_snapshot.prompt_config(deposit_launch)
		if deposit_launch
		else _sanitize_delegated_engagement_config(listing, _explicit_config(listing, inst))
	)
	engagement_config_json = frappe.as_json(engagement_config)

	# JF-021: validate the launch-time provenance identity BEFORE any row is inserted,
	# for the same reason as the run-as guard above — a refused launch must leave no
	# orphan conversation/run behind. Deliberately ORDERED BEFORE the capability
	# check below: an unauthorized triggerer must be answered with the authorization
	# refusal, never with a bundle-configuration diagnosis (merge ruling, 2026-07-26
	# composition review).
	initiating_human = _resolve_initiating_human(trigger, initiating_human)

	# #457: the listing must still be Published. This is the AUTHORITATIVE status
	# gate — both dispatch paths funnel through here, so no caller can dispatch a
	# delegate the push has stopped advertising. ``listing.status`` used to be
	# checked only at INSTALL time, so an admin flipping a live installed agent to
	# Deprecated changed nothing about its schedule: the next Apply reconciled the
	# roster without that slug, then every cadence dispatched to a container that
	# had no such delegate, the container rejected the unknown agent id, the bench
	# never learned (the completion writeback never fires because the delegate never
	# starts), and the run sat ``running`` for three hours until the stale-run sweep
	# terminalized it as a duration timeout it never hit. Refuse at launch instead,
	# with the real reason and no orphan conversation/run — same discipline as the
	# run-as guard above, and ORDERED AFTER the authorization check for the same
	# reason it precedes the bundle-configuration check below.
	if (listing.status or "") != "Published":
		# #1062 polish: one sentence, one action.
		frappe.throw(
			_(
				"This agent is no longer published ({0}); uninstall it or ask an admin to republish it."
			).format(listing.status or "unknown")
		)

	# A record boundary controls the evidence delivered to the private bundle.
	# Refuse a legacy or manually edited unsupported configuration before a
	# savepoint can create a conversation, run, session, activity, or dispatch.
	# The bundled registry is authoritative; a Listing row cannot opt in.
	record_scope_supported = False
	is_fefo = inst.agent == "fefo-expiry-compliance-auditor"
	if agent_scope.record_scope_requested(inst.config):
		from jarvis.chat.agent_catalog import registry_supports_record_scope

		record_scope_supported = registry_supports_record_scope(listing.agent_slug)
		agent_scope.assert_record_scope_supported(record_scope_supported, inst.config)

	pre_resolved_scope = None
	if is_fefo:
		try:
			# FEFO has a mandatory owner policy and an optional but binding leaf.
			# Do both checks before the savepoint can create any run state.
			from jarvis.chat.fefo_expiry_compliance import assert_configuration

			assert_configuration(inst)
			pre_resolved_scope = agent_scope.resolve_scope(inst, allow_record_scope=True)
		except Exception:
			frappe.log_error(
				title="jarvis agent: FEFO scope resolution refused launch",
				message=frappe.get_traceback(),
			)
			raise
	# The SLA queue auditor has one mandatory, permission-bounded record
	# boundary: an HD Team.  Validate it before the launch savepoint so a missing,
	# malformed, or unreadable team cannot spend budget or create an orphan run.
	# This runs under the eventual run-as identity on both manual and scheduled
	# paths; the generic scope resolver later stamps the same boundary verbatim.
	if listing.agent_slug == "sla-breach-ageing-auditor":
		from jarvis.chat.sla_breach_ageing import assert_configuration

		assert_configuration(inst)

	# JF-017: the run's CAPABILITY CONTRACT. Resolved HERE, before any row exists,
	# because an empty declared surface is not a runnable state: the bench would
	# refuse every call the delegate makes — record_agent_run included — so the run
	# could never finalize itself and would sit "running" until the 3h stale-run
	# sweep relabelled it a timeout it never hit. Refuse the LAUNCH instead, with
	# the real reason, and leave no orphan conversation/run behind (same discipline
	# as the run_as_user guard above). Imported inside the function so the bundled
	# registry stays the one seam tests inject a declared surface at.
	from jarvis.chat.agent_catalog import registry_tools_allow

	declared_tools = registry_tools_allow(listing.agent_slug)
	if not declared_tools:
		frappe.throw(
			_(
				"No actions are allowed for this agent, so it could not start. Nothing ran. "
				"Report this problem to support."
			)
		)

	# Enforced min-model backstop for a launch path that did not gate itself; the
	# manual and scheduled paths pass the verdict they already reached.
	from jarvis.chat import agent_models

	if model_gate is None:
		model_gate = agent_models.gate_run(inst.agent)
		if not model_gate["ok"]:
			frappe.throw(model_gate["message"], title=_("No AI model fits this agent"))

	# #672: everything from here to the commit below is ONE unit. It used to be a
	# sequence of pending inserts, so a throw anywhere in it (a rejected insert, a
	# duplicate session key, a DB blip) left a ``running`` Jarvis Agent Run PENDING in
	# the transaction, and the caller's own error handling (``_record_failed``, which
	# commits) flushed it. That phantom run counted against the A14 budget, made
	# every liveness check believe an audit was in flight, and was finally relabelled
	# by the 3h stale-run reaper as a duration timeout it never hit. With the
	# savepoint this function either commits a real ``running`` run or leaves nothing
	# at all, which is what lets the callers ask "did it actually start?" and get a
	# true answer. The commit is deliberately OUTSIDE the try: a savepoint does not
	# survive it, so rolling back to one after it could only ever fail.
	savepoint = "jv_launch_" + frappe.generate_hash(length=8)
	frappe.db.savepoint(savepoint)
	try:
		# Fresh conversation. ROW ownership is the human owner (reassigned below) so
		# if_owner visibility works; the ERP-read identity is the run-as user.
		# ignore_permissions matches the macro engine. agent_initiated: a scheduled
		# audit run log, not a chat session the user chose to start.
		conv = frappe.get_doc(
			{
				"doctype": CONV,
				"title": f"{listing.title} audit"[:140],
				"status": "Active",
				"agent_initiated": 1,
			}
		)
		conv.flags.ignore_permissions = True
		conv.insert()

		# PP-5: the run's IMMUTABLE launch-time provenance, stamped once at insert (the
		# controller's _IMMUTABLE_LAUNCH_FIELDS guard refuses any later ORM change):
		#   * bundle_version — a SNAPSHOT of the version this run actually executes, taken
		#     from the installation's installed_version (falling back to the listing) so it
		#     is fixed even though the listing/installation versions are mutable.
		#   * preparation_mode — a snapshot of the installation's activation_state
		#     (shadow|live) at launch, so a run made in shadow is forever attributable as
		#     such even after the install is later promoted.
		#   * initiating_human — the human who triggered a MANUAL run; None for a
		#     scheduled cron run (no human initiated it). Resolved above from the caller's
		#     EXPLICIT argument, never from frappe.session.user: the session here is the
		#     run-as user, which is a different person whenever the triggerer did not run
		#     their own self-mapped install (JF-021).
		bundle_version = inst.installed_version or listing.version or None
		preparation_mode = inst.activation_state or "shadow"

		# Stamped in the same insert and under the same immutability guard — the
		# declared ``tools_allow`` resolved above plus the listing's ``nature``/
		# ``writes`` as they stand RIGHT NOW. From here on the bench authorises this
		# run's tool calls against the snapshot, never against the mutable listing, so
		# neither a listing edit mid-run nor a compromised container can widen what an
		# in-flight run may do.
		capability = _delegate_capability.contract_for_launch(listing, declared_tools)

		run = frappe.get_doc(
			{
				"doctype": RUN,
				"agent": inst.agent,
				"installation": inst.name,
				"trigger": trigger,
				"status": "running",
				"conversation": conv.name,
				"started_at": frappe.utils.now(),
				"bundle_version": bundle_version,
				"preparation_mode": preparation_mode,
				"initiating_human": initiating_human,
				"model_source": model_gate.get("model_source"),
				"assessment_config_json": frappe.as_json(deposit_launch)
				if deposit_launch
				else frappe.as_json(review_config or stock_variance_config)
				if (review_config or stock_variance_config)
				else None,
				"engagement_config_json": engagement_config_json,
				**capability,
			}
		)
		run.flags.ignore_permissions = True
		run.insert()

		# Defensive: hand the row-owned rows to the intended HUMAN owner (mirrors
		# macros.run_macro). When run_as_user != owner the session user here is the
		# run-as user, so this reassignment is what keeps row ownership = owner.
		if owner != frappe.session.user:
			for dt, name in ((CONV, conv.name), (RUN, run.name)):
				frappe.db.set_value(dt, name, "owner", owner, update_modified=False)

		# Phase 1: mint a per-run Jarvis Chat Session bound to the RUN-AS user and
		# stamp it on the Run. This is the row the delegate's jarvis__* calls resolve
		# their identity from (api.py:44-141 → impersonate(run_as_user)). The dispatch
		# itself is stubbed until Phase 2; the session + scope + watermark are the
		# Phase-1 deliverable.
		slug = listing.agent_slug
		# agent session keys are `agent:<agent-id>:<key>` and the gateway resolves
		# the session under that agent-id. The delegate agent id is `agent-<slug>`
		# (fleet-agent compose.agent_delegates), so the id component MUST be the full
		# delegate id, not the bare slug — otherwise the gateway `agent` RPC's
		# agentId (`agent-<slug>`) and the session key's embedded id (`<slug>`)
		# disagree. The bench never parses this shape (it matches the Jarvis Chat
		# Session row verbatim), so aligning it is free on the bench side and correct
		# on the agent side.
		session_key = f"agent:agent-{slug}:{run.name}"
		_mint_run_session(session_key, run_as_user)
		frappe.db.set_value(RUN, run.name, "session_key", session_key, update_modified=False)

		# A6 explicit scope + A17 consistency watermark + A12 permission profile —
		# all best-effort (never abort the launch) and computed AS the run-as user.
		scope = _stamp_scope_and_watermark(
			run.name,
			inst,
			run_as_user,
			source_apps=source_apps,
			record_scope_supported=record_scope_supported,
			resolved_scope=pre_resolved_scope,
		)

	except Exception:
		# Undo every row this launch wrote, so a caller that later commits (and both
		# of them do, to record the failure) cannot flush a half-built run.
		frappe.db.rollback(save_point=savepoint)
		raise

	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- persist before activity log

	# Activity trail (best-effort, Link-free): row is owner-scoped like the run.
	log_activity(
		agent=inst.agent,
		agent_title=listing.title,
		installation=inst.name,
		action="run_started",
		run=run.name,
		detail=f"trigger: {trigger}",
	)

	# Dispatch: every agent is a DELEGATE — it runs server-side via admin -> fleet
	# -> the tenant's gateway, sharing every identity/scope guard above. The fleet
	# dispatches the turn DETACHED on the cron lane (A11 — never queues customer
	# chat) and returns 202; the Run stays "running" until the Phase-3
	# record_agent_run writeback (or a status poll) marks it done — the dispatch
	# does NOT block on the run finishing.
	from jarvis import admin_client
	from jarvis.chat.agent_catalog import registry_timeout_s

	try:
		prompt_config = None
		if deposit_launch:
			from jarvis.chat import payroll_deposit_snapshot

			prompt_config = payroll_deposit_snapshot.prompt_config(deposit_launch)
		started = admin_client.post_agent_run(
			run_id=run.name,
			agent_id=f"agent-{slug}",
			session_key=session_key,
			# F-Q8: the prompt holds tenant-set values (company, scope, explicit config).
			# A ``/model`` token in one must not reach the host's directive parser. A normal
			# prompt is byte-identical after the filter (test_directive_filter_assembly).
			message=directive_filter.clean_added(
				_audit_prompt(
					listing,
					inst,
					trigger,
					scope,
					engagement_config=engagement_config,
					record_scope_supported=record_scope_supported,
					explicit_config=prompt_config,
				)
			),
			timeout_s=registry_timeout_s(slug),
		)
	except admin_client.AdminAmbiguousError:
		# #743: the dispatch TIMED OUT (or the connection reset mid-flight) - admin
		# MAY already be running this turn. Terminalizing the run ``failed`` here is
		# exactly what let the slot be retried under a FRESH run id an hour later, so
		# the fleet's run-id idempotency never engaged and the customer paid for two
		# audits of one slot. So do the opposite of the confirmed-failure branch
		# below: leave the run ``running`` (it is already committed so), do NOT tear
		# down its session (a genuinely-live delegate resolves its identity and its
		# record_agent_run writeback through that row), and re-raise the SAME
		# ambiguous signal so the caller keeps the slot claimed instead of handing it
		# back. The 3h stale-run reaper is then the single arbiter: it completes a
		# run the writeback lands for and fails one that truly never started - it
		# never relabels a real outcome. The commit persists the Error Log before the
		# re-raise trips the request-level rollback on the manual path.
		frappe.log_error(
			title=f"jarvis agent-run dispatch ambiguous (left running): {run.name}",
			message=frappe.get_traceback(),
		)
		frappe.db.commit()
		raise
	except JobTimeoutException as e:
		# The cron job reached its queue's timeout during the dispatch. RQ raises this
		# inside the call, and it is an Exception, so the branch below would take it
		# for a confirmed failure and the slot would be retried under a new run id.
		# Admin may have the request, so it is ambiguous like a read timeout: the run
		# stays ``running`` with its session, and the caller keeps the claim.
		frappe.log_error(
			title=f"jarvis agent-run dispatch ambiguous (left running): {run.name}",
			message=frappe.get_traceback(),
		)
		frappe.db.commit()
		raise admin_client.AdminAmbiguousError(
			"the job timed out during the dispatch; the run may already be going"
		) from e
	except Exception as e:
		# The dispatch call itself failed, and CONFIRMEDLY: nothing was sent (a clean
		# refusal / connect timeout), a 4xx rejection, or an auth denial. Mark THIS
		# Run failed (mirror _record_failed's writeback onto the already-created
		# "running" row so it is never orphaned), then re-raise so the caller's
		# retry/notify path runs (scheduler: the slot is retried 55 minutes later;
		# run_agent_now: surfaces the error to the UI).
		#
		# One confirmed failure has a self-service fix, so translate it rather than
		# leaving a raw fleet 502: the fleet-agent's "agent_id '<x>' is not an
		# installed delegate on <container>" means the agent is ENABLED on the bench
		# but its skill was never pushed to the container. Enabling only flags the
		# catalog dirty; the skill reaches the container on APPLY. So the operator
		# skipped (or has a pending) "Apply catalog changes" -- tell them that
		# instead of a stack trace.
		#
		# jarvis#1062: "them" is not always someone who CAN apply it. The catalog
		# push needs a reviewer role (Jarvis Skill Reviewer / Jarvis Admin / System
		# Manager — is_skill_reviewer). Branch on the INSTALLATION OWNER, never
		# ``frappe.session.user``: by this point the session is impersonated as the
		# run-as user (Phase 1 identity, see above), which is deliberately decoupled
		# from the owner (R1-F3) and is not even always a human. The OWNER is who
		# actually reads this message back on the Runs board (the Run row's owner is
		# always the installation owner, never the run-as user), on both the manual
		# and the cron path (run_due_agent_audits sweeps by owner too).
		# Enforced min-model: the fleet's typed refusals name what it thinks of the
		# pushed model; each one updates the choice row and has its own sentence.
		model_token = agent_models.run_error_token(e)
		not_applied = not model_token and "not an installed delegate" in str(e)
		error_msg = "agent-run dispatch failed; see Error Log"
		if model_token:
			# Never let the row bookkeeping (a lock wait on the choice row) keep this
			# run from being failed and its session torn down below.
			try:
				error_msg = agent_models.handle_run_error(inst.agent, model_token)
			except Exception:
				model_token = None
				frappe.log_error(
					title=f"jarvis agent-run model error handling failed: {run.name}",
					message=frappe.get_traceback(),
				)
		elif not_applied:
			from jarvis.permissions import is_skill_reviewer

			if is_skill_reviewer(owner):
				error_msg = _(
					"Your workspace did not take this agent yet, so nothing ran. Open the Agents page, "
					'click "Apply catalog changes" to push it, then run it again.'
				)
			else:
				error_msg = _(
					"This agent is not ready on your workspace, so nothing ran. Ask your administrator "
					"to apply catalog changes."
				)
		frappe.db.set_value(
			RUN,
			run.name,
			{
				"status": "failed",
				"finished_at": frappe.utils.now(),
				"error": error_msg,
			},
			update_modified=False,
		)
		# A8: a run that never dispatched must not leave its session bearer.
		from jarvis.chat import agent_runs

		agent_runs.teardown_run_session(session_key)
		frappe.db.commit()
		frappe.log_error(
			title=f"jarvis agent-run dispatch failed: {run.name}",
			message=frappe.get_traceback(),
		)
		# Surface the actionable message straight to the SPA (a clean user error),
		# not the raw AdminUnreachableError 502/500 the fleet verb produced. The
		# failed Run + session teardown above are already committed, so this only
		# swaps which exception the caller re-raises.
		if not_applied:
			frappe.throw(error_msg, title=_("The agent was not applied"))
		if model_token:
			# Typed, so the scheduler can tell a retryable refusal from one a human fixes.
			frappe.throw(
				error_msg,
				exc=agent_models.ModelRunRefused(model_token),
				title=_("The workspace is busy")
				if model_token == "apply_in_progress"
				else _("Agent model unavailable"),
			)
		raise

	# The fleet's rendered model ref rides the 202; best-effort, the run is live.
	try:
		agent_models.on_run_started(run.name, inst.agent, started)
	except Exception:
		frappe.log_error(
			title=f"jarvis agent-run model stamp failed: {run.name}", message=frappe.get_traceback()
		)

	# STEP TIMELINE (#1062): the run's first step, and the only one the bench
	# writes before the delegate says anything. It is recorded only after the 202
	# above - both failure branches raise before reaching here - so "Dispatched to
	# the agent" on screen means the fleet really accepted the turn. Owner-pinned
	# like every other row of this launch (the session is the run-as user by now).
	from jarvis.chat.agent_run_steps import record_step

	record_step(
		run.name,
		kind="dispatched",
		label="Dispatched to the agent",
		detail=f"trigger: {trigger}",
		owner=owner,
	)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- launched run visible to worker
	return {"run": run.name, "conversation": conv.name, "session_key": session_key}


# --------------------------------------------------------------------------- #
# Phase 1 identity helpers — per-run session, scope, watermark, perm-profile
# --------------------------------------------------------------------------- #
def _mint_run_session(session_key: str, user: str) -> None:
	"""Insert the per-run ``Jarvis Chat Session`` row that maps session_key →
	run-as user, mirroring ``chat/api._ensure_session_key``'s shape: snapshot the
	bench's current ``chat_device_id`` so a re-pair invalidates the row (the
	device-binding check at ``api.py:106-139``). ignore_permissions — this is
	trusted server infrastructure, and session_key is unique (run.name is a hash)."""
	device_id = (frappe.db.get_single_value("Jarvis Settings", "chat_device_id") or "").strip()
	frappe.get_doc(
		{
			"doctype": "Jarvis Chat Session",
			"session_key": session_key,
			"user": user,
			"chat_device_id": device_id,
		}
	).insert(ignore_permissions=True)


def _stamp_scope_and_watermark(
	run_name: str,
	inst,
	run_as_user: str,
	source_apps: list[str] | None = None,
	record_scope_supported: bool = False,
	resolved_scope: dict | None = None,
) -> dict | None:
	"""Resolve the explicit scope (A6), compute the GL consistency watermark
	(A17) and the run-as permission profile (A12), and stamp them on the Run.

	Most scope resolution is best-effort: a bench without a resolvable Company
	(e.g. no erpnext setup) degrades to an unscoped run (no watermark). Negative
	stock and FEFO are different: their declared Warehouse boundaries must resolve
	as the run-as user, or the launch must refuse before dispatch rather than
	widening or producing an unusable run. The watermark + scope are resolved AS
	the run-as user (this runs under that
	session). Returns the resolved scope dict (or None).
	A reviewed visibility policy also produces a compact server-only receipt;
	it is never added to scope_json or the delegate prompt.

	``source_apps`` (CX5-2) is folded into ``scope_json`` only as a prompt
	courtesy. The authorization itself is a server-signed immutable selection on
	the run row. A Custom App Learning run therefore fails launch if its
	permission profile or selection stamp cannot be created; it never falls back
	to an editable scope blob."""
	from jarvis.chat import agent_scope, operator_review, reorder_review, ticket_triage

	if inst.agent == reorder_review.AGENT:
		config = frappe.parse_json(frappe.db.get_value(RUN, run_name, "assessment_config_json"))
		scope = reorder_review.scope_from_config(config)
	elif _is_ticket_triage_agent(inst.agent):
		config = ticket_triage.configuration(
			frappe._dict(config=frappe.db.get_value(RUN, run_name, "assessment_config_json") or "")
		)
		scope = ticket_triage.scope_from_config(config)
	if inst.agent == reorder_review.AGENT or _is_ticket_triage_agent(inst.agent):
		frappe.db.set_value(
			RUN,
			run_name,
			{"scope_json": frappe.as_json(scope), "permission_profile": _permission_profile(run_as_user)},
			update_modified=False,
		)
		return scope

	review_backend = operator_review.backend(inst.agent)
	if review_backend:
		config = frappe.parse_json(frappe.db.get_value(RUN, run_name, "assessment_config_json"))
		scope = review_backend.scope_from_config(config)
		permission_profile = _permission_profile_or_none(run_name, run_as_user)
		visibility_receipt = _visibility_receipt(permission_profile, inst)
		if visibility_receipt is not None and isinstance(scope, dict):
			# Keep a reviewed receipt wholly server-side on every scheduler path,
			# including the operator-review backend path.
			scope = {k: v for k, v in scope.items() if k != "scoped_visibility"}
		values = {"scope_json": frappe.as_json(scope)}
		if permission_profile is not None:
			values["permission_profile"] = permission_profile
		if visibility_receipt is not None:
			values["visibility_receipt_json"] = frappe.as_json(visibility_receipt)
		frappe.db.set_value(
			RUN,
			run_name,
			values,
			update_modified=False,
		)
		return scope

	values: dict = {}
	if source_apps is not None:
		# Bind the selection and visibility to the same cache-independent profile.
		# Failure must stop Custom App Learning before any source can be served.
		from jarvis.learning import app_source_receipts

		permission_profile = app_source_receipts.permission_profile_for_user(run_as_user)
		profile_digest = app_source_receipts.permission_profile_digest(permission_profile)
		values["source_selection_json"] = app_source_receipts.encode_selection(
			run_name, list(source_apps), profile_digest
		)
	else:
		permission_profile = _permission_profile_or_none(run_name, run_as_user)
	if permission_profile is not None:
		values["permission_profile"] = permission_profile
	visibility_receipt = _visibility_receipt(permission_profile, inst)
	if visibility_receipt is not None:
		values["visibility_receipt_json"] = frappe.as_json(visibility_receipt)
	scope = resolved_scope if isinstance(resolved_scope, dict) else None
	from jarvis.chat.statutory_payroll_scope import is_statutory_payroll

	deposit_launch = None
	if inst.get("agent") == _PAYROLL_DEPOSIT_AGENT:
		from jarvis.chat import payroll_deposit_snapshot

		deposit_launch = payroll_deposit_snapshot.load_launch_config(
			frappe.db.get_value(RUN, run_name, "assessment_config_json")
		)
	try:
		if is_statutory_payroll(inst.agent):
			# Recheck the batch as its execution user immediately before stamping.
			from jarvis._session import impersonate

			with impersonate(run_as_user):
				scope = agent_scope.resolve_scope(inst)
		elif deposit_launch:
			scope = agent_scope.resolve_scope(
				inst,
				allow_record_scope=record_scope_supported,
				config=payroll_deposit_snapshot.scope_config(deposit_launch),
			)
		elif scope is None:
			scope = agent_scope.resolve_scope(inst, allow_record_scope=record_scope_supported)
	except agent_scope.InvalidFefoRecordScopeError:
		# The scheduler reports invalid saved declarations to the owner. Keep
		# transient verification errors on the separate logged retry path.
		raise
	except Exception:
		if inst.get("agent") == _PAYROLL_DEPOSIT_AGENT:
			raise
		try:
			config = frappe.parse_json(inst.get("config") or "{}")
		except (TypeError, ValueError):
			config = {}
		# An explicit batch or record boundary must never fall back to wider scope.
		if (
			agent_scope.requires_bound_scope(inst)
			or is_statutory_payroll(inst.agent)
			or agent_scope.record_scope_requested(inst.get("config"))
			or (
				isinstance(config, dict)
				and any(config.get(k) for k in ("prior_period_from", "prior_period_to"))
			)
		):
			frappe.log_error(
				title="jarvis agent: explicit record scope resolution failed",
				message=frappe.get_traceback(),
			)
			raise
		frappe.log_error(
			title="jarvis agent: scope resolution failed (unscoped run)",
			message=frappe.get_traceback(),
		)
	if source_apps is not None:
		scope = dict(scope or {})
		scope["source_apps"] = list(source_apps)
	if scope is not None:
		scope = dict(scope)
		if visibility_receipt is not None:
			# The reviewed receipt is a server-only proof.  Do not mirror either its
			# state or a legacy visibility bit into delegate-readable scope.
			scope.pop("scoped_visibility", None)
		else:
			# This value is bench-derived from the launch-time permission snapshot. It
			# is scope metadata, not user configuration, so a delegate cannot turn a
			# record-sliced read into a whole-workforce conclusion. Payroll leaves an
			# unknown snapshot absent so its typed bundle fails closed.
			scoped_visibility = _scope_has_scoped_visibility(permission_profile, inst)
			if type(scoped_visibility) is bool:
				scope["scoped_visibility"] = scoped_visibility
			else:
				scope.pop("scoped_visibility", None)
		values["scope_json"] = frappe.as_json(scope)
		if deposit_launch:
			# This receipt holds only launch scope/config digests. It is stamped
			# before dispatch and prevents a later installation edit from changing
			# the source plan or a writeback scope.
			payroll_deposit_snapshot.stamp_launch(run_name, deposit_launch, scope)
	if inst.agent == agent_scope.FEFO_AGENT:
		# Resolve the opaque visibility proof again immediately before dispatch.  The
		# early FEFO preflight prevents row creation for a bad policy; this second
		# proof catches a permission/hook change between preflight and the stamp.
		# It stays in a hidden Run field and is never included in scope_json or the
		# delegate prompt.
		if not scope:
			raise InvalidArgumentError("FEFO native visibility could not be verified")
		values["fefo_visibility_proof_json"] = frappe.as_json(agent_scope.fefo_visibility_proof(scope))

	if scope and scope.get("company") and scope.get("to_date"):
		# A17: row-count + max(modified) over the scope's GL as-of window. The old
		# engine ran the whole pack in one snapshot; the chunked container run
		# spans minutes, so a mid-run backdated JV (endemic at Indian year-end)
		# is caught by recomputing this at writeback (Phase 3) and comparing.
		try:
			wm = frappe.db.sql(
				"""select count(*) n, max(modified) m from `tabGL Entry`
				   where company = %(company)s and posting_date <= %(to_date)s""",
				{"company": scope["company"], "to_date": scope["to_date"]},
				as_dict=True,
			)[0]
			values["wm_row_count"] = int(wm.n or 0)
			values["wm_gl_max_modified"] = wm.m
		except Exception:
			frappe.log_error(
				title="jarvis agent: GL watermark computation failed",
				message=frappe.get_traceback(),
			)

	if values:
		frappe.db.set_value(RUN, run_name, values, update_modified=False)
	return scope


def _permission_profile(user: str) -> str:
	"""A compact JSON summary + sha256 of the run-as user's roles + user-permission
	keys, so a drift between mapping-time and run-time perms is detectable (A12)."""
	import hashlib
	import json

	from frappe.permissions import get_user_permissions

	roles = sorted(frappe.get_roles(user))
	perms = get_user_permissions(user) or {}
	up_keys: dict = {}
	for dt, entries in perms.items():
		vals = sorted({(e.get("doc") if isinstance(e, dict) else str(e)) for e in (entries or [])})
		up_keys[dt] = [v for v in vals if v]
	summary = {"roles": roles, "user_permissions": up_keys}
	digest = hashlib.sha256(json.dumps(summary, sort_keys=True).encode()).hexdigest()
	return json.dumps({"hash": digest, **summary})


def _permission_profile_or_none(run_name: str, user: str) -> str | None:
	"""Capture a profile without manufacturing an empty permission snapshot."""
	try:
		return _permission_profile(user)
	except Exception:
		frappe.log_error(
			title=f"jarvis agent: permission profile failed: {run_name}",
			message=frappe.get_traceback(),
		)
		return None


def _scope_has_scoped_visibility(permission_profile, inst) -> bool | None:
	"""Use a fresh profile; payroll does not fall back from an unknown snapshot."""
	from jarvis.chat.agent_catalog import registry_domain
	from jarvis.chat.agent_visibility import is_payroll_domain, profile_scoped_visibility

	domain = registry_domain(inst.get("agent"))
	profile_state = profile_scoped_visibility(permission_profile, domain)
	if is_payroll_domain(domain):
		return profile_state
	if profile_state is True:
		return True
	# Preserve the legacy non-payroll installation fallback exactly.
	return bool(inst.get("scoped_visibility"))


def _visibility_receipt(permission_profile, inst) -> dict | None:
	"""Build a reviewed visibility receipt without exposing it to the delegate.

	A missing selector retains the legacy policy.  An explicitly malformed
	selector returns an ``unknown`` receipt so the terminal writeback fails closed.
	"""
	from jarvis.chat.agent_catalog import registry_visibility_domain
	from jarvis.chat.agent_visibility import make_visibility_receipt

	domain = registry_visibility_domain(inst.get("agent"))
	if domain is None:
		return None
	return make_visibility_receipt(permission_profile, domain)


def _explicit_config(listing, inst) -> dict:
	"""The tenant's declared ``config_keys`` values, filtered to the TOP-LEVEL namespaces the
	listing declares (e.g. config_keys ``['ageing.stale_floor_days', ...]`` -> the ``ageing``
	object), so ONLY declared tunables are handed to the delegate - never the whole config, and
	never a non-declared key a user typed into the advanced-JSON box. Empty when the agent
	declares no config_keys or the installation has no config. Bench-derived keys (see
	``derived_config``) are merged in when declared."""
	keys = listing.get("config_keys")
	try:
		keys = frappe.parse_json(keys) if isinstance(keys, str) else (keys or [])
	except Exception:
		keys = []
	namespaces = {str(k).split(".", 1)[0] for k in keys if k}
	# ``payroll_entry`` is an installation selector, not engagement evidence. For
	# Statutory Payroll the server validates it as the run-as user and sends only
	# the resulting immutable ``record_scope`` plus derived dates. Keeping the raw
	# config value out of the prompt and Run snapshot prevents a later setting save
	# or a forged auxiliary scope from changing what the evaluator believes it read.
	from jarvis.chat.statutory_payroll_scope import is_statutory_payroll

	if is_statutory_payroll(listing.get("agent_slug") or listing.get("name")):
		namespaces.discard("payroll_entry")
	if not namespaces:
		return {}
	full = {}
	if inst.get("config"):
		try:
			full = frappe.parse_json(inst.config) or {}
		except Exception:
			full = {}
		if not isinstance(full, dict):
			full = {}
	explicit = {k: full[k] for k in namespaces if k in full and derived_config.customer_may_set(k)}
	return {**explicit, **derived_config.derive(namespaces, inst, explicit)}


def _stock_variance_assessment_config(validated_config: dict) -> dict:
	"""The immutable evaluator namespace for a Stock Variance launch.

	Company and Warehouse data belong in the separately stamped run scope. This
	prevents a later installation edit from widening an already launched review.
	require_configuration validates the input before this helper is called.
	"""
	return {"stock_variance": validated_config["stock_variance"]}


def _sanitize_delegated_engagement_config(listing, engagement_config: dict | None) -> dict:
	"""Return the safe immutable config snapshot for a delegate run.

	The negative-stock and FEFO Warehouse roots are owner declarations, not
	evaluator configuration. The server validates each into ``scope_json`` and
	must never store or hand the unvalidated declaration to the delegate. Keep an
	empty namespace after removal so the prompt carries an explicit safe object
	rather than directing the delegate to a mutable installation fallback.
	"""
	if not isinstance(engagement_config, dict):
		return {}
	safe = dict(engagement_config)
	agent_slug = listing.get("agent_slug") or listing.get("name")
	namespace_name = {
		"negative-stock-valuation-auditor": "negative_stock",
		"fefo-expiry-compliance-auditor": "fefo",
	}.get(agent_slug)
	if not namespace_name:
		return safe
	namespace = safe.get(namespace_name)
	if not isinstance(namespace, dict) or "record_scope" not in namespace:
		return safe
	safe[namespace_name] = {key: value for key, value in namespace.items() if key != "record_scope"}
	return safe


def _audit_prompt(
	listing,
	inst,
	trigger: str,
	scope: dict | None = None,
	engagement_config: dict | None = None,
	record_scope_supported: bool = False,
	explicit_config: dict | None = None,
) -> str:
	"""The GENERIC, non-leaky run message handed to the delegate (A2/A6).

	It names NO rule, tool, threshold, engagement step, or domain — the delegate's
	bundled SKILL.md (sourced admin-side from the PRIVATE bundle store, never the
	bench) carries the actual "how". The bench injects only:
	  * the launch-stamped engagement-config snapshot (only when non-empty), and
	  * the EXPLICIT resolved SCOPE verbatim (A6), so the bundle NEVER infers "the
	    current period" (a UTC container clock vs an IST site picks the wrong FY for
	    ~5.5h/day, catastrophic at Mar-31/Apr-1). Prior-FY selection stays versioned
	    bench code, injected — never LLM prose.
	Kept short: the delegate resolves the run/installation linkage for its Phase-3
	writeback from the session_key the bench minted, not from this text."""
	if (listing.get("agent_slug") or listing.get("name")) == "reorder-replenishment-operator":
		return "Run the bundled native Reorder Review workflow. Call jarvis__prepare_reorder_review with no arguments, then stop. The server owns evidence, quantities, review and completion."
	if _is_ticket_triage_agent(listing.get("agent_slug") or listing.get("name")):
		# The Ticket bundle receives ticket text only from its sealed local file.
		# Do not point it at installation/get_doc, generic tools, or a conversation.
		return (
			"[Manual Ticket Triage run] Follow the bundled typed workflow. Use only the named private "
			"Ticket Triage source and typed staging tools. Do not send ticket text, write a message, "
			"change status, team, assignment, or any field other than a reviewer-confirmed type/priority. "
			"The server owns scope, evidence, approval, and completion."
		)

	scope_block = ""
	from jarvis.chat.statutory_payroll_scope import is_statutory_payroll

	statutory_payroll = is_statutory_payroll(listing.get("agent_slug") or listing.get("name"))
	# CX5-2: name the admin-authorized apps explicitly. The bench ENFORCES the same
	# list on every source-read/wiki call, so this is a courtesy so the delegate does
	# not waste the run discovering that everything else is refused.
	if scope and scope.get("source_apps"):
		apps = ", ".join(str(a) for a in scope["source_apps"])
		scope_block += f"\n\nAUTHORIZED APPS (the ONLY apps you may read source from or write about): {apps}."
	if statutory_payroll and scope:
		# This is JSON rather than the generic quoted key/value sentence: fiscal_year
		# is intentionally null for a Payroll Entry batch, and the delegate must not
		# turn Python's ``None`` display value into the string "None" in scope.json.
		payroll_scope = {
			key: scope.get(key)
			for key in (
				"company",
				"fiscal_year",
				"from_date",
				"to_date",
				"prior_period_from",
				"prior_period_to",
				"report_date",
				"record_scope",
			)
		}
		# Only the server-stamped Boolean may reach the delegate. An absent or
		# malformed value stays absent so the bundle degrades to partial coverage.
		if type(scope.get("scoped_visibility")) is bool:
			payroll_scope["scoped_visibility"] = scope["scoped_visibility"]
		scope_block += "\n\nSERVER-BOUND PAYROLL SCOPE (copy this JSON unchanged): " + json.dumps(
			payroll_scope, sort_keys=True
		)
	elif scope and scope.get("company"):
		fefo_contract = ""
		if (
			listing.get("agent_slug") or listing.get("name")
		) == "fefo-expiry-compliance-auditor" and scope.get("fefo_scope_contract"):
			# FEFO's private evaluator requires this server-owned replacement
			# marker. It is launch data, not mutable owner configuration.
			fefo_contract = f', fefo_scope_contract="{scope.get("fefo_scope_contract")}"'
		clock_block = (
			f'report_datetime="{scope["report_datetime"]}" (site time zone, no offset), '
			if scope.get("report_datetime")
			else ""
		)
		record_scope = scope.get("record_scope")
		bounded_record_scope = (
			{"doctype": "Account", "name": record_scope.get("name")}
			if isinstance(record_scope, dict)
			and record_scope.get("doctype") == "Account"
			and isinstance(record_scope.get("name"), str)
			and record_scope["name"].strip()
			else None
		)
		record_scope_text = (
			f", record_scope={json.dumps(bounded_record_scope, sort_keys=True)}"
			if bounded_record_scope
			else ""
		)
		scope_block += (
			"\n\nEXPLICIT SCOPE (use these EXACT values; never infer the period or the current date): "
			f'company="{scope.get("company")}", '
			f'fiscal_year="{scope.get("fiscal_year")}", '
			f'from_date="{scope.get("from_date")}", '
			f'to_date="{scope.get("to_date")}", '
			f'report_date="{scope.get("report_date")}", '
			f"{clock_block}"
			+ (f'execution_user="{scope["execution_user"]}", ' if scope.get("execution_user") else "")
			+ f'prior_fy_start="{scope.get("prior_fy_start")}", '
			f'prior_fy_end="{scope.get("prior_fy_end")}"{fefo_contract}{record_scope_text}.'
		)
	agent_slug = listing.get("agent_slug") or listing.get("name")
	# Some agents use a server-bound scope narrower than the generic accounting
	# window. Send these values only after the bench has resolved them. Do not copy
	# arbitrary installation config keys here: this is the sole path by which a
	# delegate receives a record boundary or a preceding monthly period.
	if scope and not statutory_payroll:
		additional_scope = {
			key: scope[key]
			for key in ("record_scope", "prior_period_from", "prior_period_to")
			if key in scope
			and (
				key != "record_scope"
				or record_scope_supported
				or agent_slug == agent_scope.NEGATIVE_STOCK_AGENT
			)
		}
		from jarvis.chat.agent_visibility import exact_bool

		scoped_visibility = exact_bool(scope.get("scoped_visibility"))
		if scoped_visibility is not None:
			additional_scope["scoped_visibility"] = scoped_visibility
		if additional_scope:
			scope_block += "\n\nADDITIONAL SCOPE (copy these values unchanged): " + json.dumps(
				additional_scope, sort_keys=True
			)
	# EXPLICIT CONFIG: ``_launch_audit`` resolves declared/derived values ONCE and
	# stamps them on the Run before dispatch.  This function receives that exact
	# snapshot; it deliberately does not re-read the mutable installation here.
	# The delegate merges this JSON into config.json verbatim.  The run message is
	# the direct bench-to-container channel, while jarvis__get_engagement_config
	# returns the same stored snapshot to an active run when the object is empty.
	if explicit_config is None:
		explicit_config = _sanitize_delegated_engagement_config(listing, engagement_config)
	if explicit_config:
		# ADDITIVE, never a replacement: config.json legitimately carries fields the delegate
		# fetches or derives at run time (e.g. balances, or a run-as permission set used to
		# degrade a class to not_evaluable). So these declared tunables must be MERGED into the
		# config.json the skill builds, not made its whole contents - "do not re-read your
		# installation" is scoped to THESE values only, so a delegate can't drop the rest.
		scope_block += (
			"\n\nEXPLICIT CONFIG (your tenant's engagement tunables, authoritative): INCLUDE these "
			"values in the config.json you build for your evaluator and USE them exactly - you need "
			"not read your installation to obtain THESE values. Keep every other field your skill "
			f"builds into config.json. {json.dumps(explicit_config, sort_keys=True)}"
		)
	# Config pointer, preference order:
	#  1) explicit_config declared -> hand the immutable launch snapshot inline.
	#  2) the agent's tools_allow includes jarvis__get_engagement_config -> use the
	#     zero-arg tool, which reads that same server-stamped Run snapshot.
	#  3) no stamped values and no tool -> preserve the missing state.  A launched
	#     run must never fall back to the mutable Installation.config record.
	try:
		from jarvis.chat.agent_catalog import registry_tools_allow

		_has_config_tool = bool(agent_slug) and "jarvis__get_engagement_config" in (
			registry_tools_allow(agent_slug) or []
		)
	except Exception:
		# Never blocks prompt-build; fail closed with the branch-3 missing-state
		# instruction. The dominant failure (missing/corrupt registry) already aborts
		# the launch upstream, so a fault reaching here is genuinely unexpected - log it
		# rather than swallow silently.
		frappe.log_error(
			title="jarvis _audit_prompt: config-tool lookup failed", message=frappe.get_traceback()
		)
		_has_config_tool = False
	if explicit_config:
		config_pointer = (
			"Your tenant's engagement tunables are the immutable launch snapshot handed below "
			"(authoritative) - use them exactly and build the rest of your config.json as your skill directs."
		)
	elif _has_config_tool:
		config_pointer = (
			"Read your immutable launch-time engagement configuration by calling "
			"jarvis__get_engagement_config - it takes NO arguments and returns only this run's "
			"server-stamped snapshot. If it is unavailable or empty, preserve that missing state for "
			"the evaluator; NEVER read mutable installation configuration as a fallback."
		)
	else:
		config_pointer = (
			"No declared engagement settings were stamped for this run. Preserve that missing "
			"state for the evaluator. NEVER read mutable installation configuration as a fallback."
		)
	return (
		f"[Automated {trigger} run] Run your bundled playbook for this trigger now over "
		f"the scope below. {config_pointer} Follow your skill exactly and do only what it "
		f"authorises."
		f"{scope_block}"
	)


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def _is_app_learning(agent: str) -> bool:
	"""True iff this listing is the Custom App Learning capability — the one agent
	whose launch REQUIRES an explicit admin app selection (CX5-2)."""
	from jarvis.tools import _app_learning_ctx

	return _app_learning_ctx.is_app_learning_agent(agent)


def _is_ticket_triage_agent(agent: str | None) -> bool:
	"""Exact slug check used by the private Ticket Triage egress gate."""
	return (agent or "").strip() == "ticket-triage-operator"


def _valid_owner(owner: str) -> bool:
	"""S1 fail-closed identity guard. The rule itself now lives in
	``jarvis.permissions.is_valid_unattended_owner`` so the macro scheduler shares
	one definition with this one instead of re-deriving it (jarvis #469); this
	wrapper keeps the local name every call site here already uses."""
	return is_valid_unattended_owner(owner)


_RUN_AS_AUDIT_DETAIL = re.compile(r"^run as (?P<target>\S+) \(set by (?P<setter>[^)\s]+)\)")


def _run_as_setter(installation: str, run_as: str) -> str | None:
	"""The user who set the CURRENT run-as mapping, or None when no record says.

	Primary record: the ``Version`` rows that changed ``run_as_user`` (the DocType
	tracks changes; a row's owner is the session user who saved it). The setter is
	the owner of the change that set the value in force now and that no later change
	moved away from. "Later" follows the old -> new chain, with ``creation`` only as
	a tie-break, so equal or out-of-order timestamps (a frozen clock) cannot hide a
	genuine change. A value no recorded change set (a later raw ``set_value``) leaves
	the mapping unattributed. Fallback for a mapping made at insert, which writes no
	Version: the cross-user ``run_as_changed`` activity row the controller logs. A
	self-map is never audited; the caller handles it (setter == run_as_user).
	System-side read of audit rows, no data is returned to the user."""
	version = frappe.qb.DocType("Version")
	rows = (
		frappe.qb.from_(version)
		.select(version.owner, version.data, version.creation)
		.where(version.ref_doctype == INSTALLATION)
		.where(version.docname == installation)
		.where(version.data.like('%"run_as_user"%'))
		.orderby(version.creation, order=frappe.qb.desc)
		.limit(25)
		.run(as_dict=True)
	)
	changes = []  # (old, new, setter, creation) of every recorded run_as_user change
	for r in rows:
		try:
			changed = json.loads(r.data).get("changed") or []
		except (TypeError, ValueError, AttributeError):
			continue
		for item in changed:
			if isinstance(item, list) and len(item) >= 3 and item[0] == "run_as_user":
				changes.append(((item[1] or "").strip(), (item[2] or "").strip(), r.owner, r.creation))
	if changes:
		# A change is superseded when a later-or-equal one moves the value away again.
		current = [
			c
			for c in changes
			if c[1] == run_as and not any(d is not c and d[0] == c[1] and d[3] >= c[3] for d in changes)
		]
		return current[0][2] if len(current) == 1 and current[0][2] else None

	# Match the exact "run as <target> (set by <setter>)" text in Python: a LIKE
	# pattern built from an email would treat its "_" and "%" as wildcards.
	activity = frappe.qb.DocType(ACTIVITY)
	details = (
		frappe.qb.from_(activity)
		.select(activity.detail)
		.where(activity.installation == installation)
		.where(activity.action == "run_as_changed")
		.orderby(activity.creation, order=frappe.qb.desc)
		.limit(25)
		.run(pluck="detail")
	)
	for detail in details:
		m = _RUN_AS_AUDIT_DETAIL.match(detail or "")
		if m and m.group("target") == run_as:
			return m.group("setter")
	return None


def run_as_mapping_refusal(installation: str, owner: str, run_as: str) -> str | None:
	"""Run-time form of the set-time rule (``_validate_run_as_escalation``): None
	when the run may go ahead, else the reason to refuse it.

	A run-as user equal to the install owner is the ordinary self-map and needs no
	check. Otherwise the user who last set the mapping must be that run-as user
	(a self-map) or be Administrator or a System Manager NOW, so a setter whose role
	was revoked (or who was disabled) no longer vouches for it. No record of the
	setter fails closed."""
	run_as = (run_as or "").strip()
	if not run_as or run_as == owner:
		return None
	setter = _run_as_setter(installation, run_as)
	if not setter:
		return "nothing records who set the run-as user; ask a System Manager to set it again"
	if setter == run_as:
		return None
	if setter != "Administrator" and not frappe.db.get_value("User", setter, "enabled"):
		return f"{setter} set the run-as user and is disabled; ask a System Manager to set it again"
	if not is_system_manager(setter):
		# Short on purpose: the scheduler stores the reason in a 140-character field.
		return f"{setter} set the run-as user and is no longer a System Manager; ask one to set it again"
	return None


def _agent_run_budget_monthly() -> int:
	"""A14: the per-INSTALLATION monthly run budget from Jarvis Settings, floored at
	MIN_AGENT_RUN_BUDGET_MONTHLY (a full daily schedule) so a misconfigured 0/blank
	never wedges every scheduled agent for a month. Read at run time (not a constant)
	so a bench admin can raise it without a code change."""
	try:
		v = frappe.utils.cint(frappe.db.get_single_value("Jarvis Settings", "agent_run_budget_monthly"))
	except Exception:
		v = 0
	return v if v >= MIN_AGENT_RUN_BUDGET_MONTHLY else DEFAULT_AGENT_RUN_BUDGET_MONTHLY


def _expected_monthly_runs(frequency: str) -> int:
	"""Upper-bound runs/month a schedule frequency generates (daily ~31, weekly 5,
	monthly 1). Used at install/validate to warn when a schedule can't fit its
	budget."""
	return {"daily": 31, "weekly": 5, "monthly": 1}.get((frequency or "").strip().lower(), 31)


def _runs_this_month(*, installation: str | None = None) -> int:
	"""This month's NON-FAILED agent runs — for ONE installation (the per-install
	budget) or the whole tenant (the aggregate ceiling). Failed rows are EXCLUDED
	(A14): every skip path writes a ``failed`` row, so counting them would make the
	cap self-perpetuating once hit. Manual + scheduled are counted together.

	The run rows an uninstall kept (``keep_budget_rows_of_uninstalled``) count too:
	the tenant figure needs nothing for that (it never filters on the installation),
	and an installation is also charged with the kept rows of the same agent and the
	same owner. That pair is unique among installations, so it is exactly "this agent,
	installed again by the person who uninstalled it"; another owner's install of the
	agent has its own budget and is not charged."""
	since = _budget_month_start()
	if not installation:
		return frappe.db.count(RUN, {"creation": [">=", since], "status": ["!=", "failed"]})
	inst = frappe.db.get_value(INSTALLATION, installation, ["agent", "owner"], as_dict=True) or frappe._dict()
	row = frappe.db.sql(
		"""SELECT COUNT(*) FROM `tabJarvis Agent Run`
		    WHERE creation >= %(since)s AND IFNULL(status, '') != 'failed'
		      AND (installation = %(installation)s
		           OR (IFNULL(installation, '') = '' AND agent = %(agent)s AND owner = %(owner)s))""",
		{"since": since, "installation": installation, "agent": inst.agent, "owner": inst.owner},
	)
	return int(row[0][0] or 0) if row else 0


def _budget_month_start():
	"""The first day of the budget month. One definition: the count above, what an
	uninstall keeps and what the purge removes must agree on where a month starts."""
	return frappe.utils.get_first_day(frappe.utils.today())


# The run rows an uninstall keeps: ended, and counted by the budget (A14 excludes
# ``failed``). A row still ``running`` is deleted with the installation, as every row was
# before: kept, it would be a live run the poll and the reaper act on with no installation.
_KEPT_ROW_STATUSES = ("completed", "partial", "stopped")

# What a kept row still holds: what the budget counts it by (agent, status, creation,
# and the owner, a standard column) and when it ran. Every other field is cleared,
# read from the doctype so a field added later is cleared too: what the run produced
# (output, counts, coverage, digests, the model it used) went with the row when it was
# deleted, and under PP-4 a shadow run belongs to its reviewer while the kept row is
# handed to the installer. Links that would refuse a later delete of their target (a
# saved dashboard) or resolve the row from a session key go too. ``conversation``
# stays: pattern learning reads it to leave the audit chat out as machine-made
# (``learning.chat_mining``), as it did while the row existed. Readers hide a kept row
# from everyone but an admin (``agent_permissions.run_query_conditions``).
_KEPT_ROW_FIELDS = frozenset({"agent", "status", "trigger", "started_at", "finished_at", "conversation"})
_ZERO_FIELDTYPES = frozenset({"Int", "Check", "Float", "Currency", "Percent"})


def _kept_row_clear_values() -> dict:
	"""What clears a kept row: NULL, or 0 for a number column (those are NOT NULL).
	``installation`` is cleared by the caller."""
	from frappe.model import no_value_fields, table_fields

	values = {}
	for df in frappe.get_meta(RUN).fields:
		if df.fieldname in _KEPT_ROW_FIELDS or df.fieldname == "installation":
			continue
		if df.fieldtype in no_value_fields or df.fieldtype in table_fields or df.get("is_virtual"):
			continue
		values[df.fieldname] = 0 if df.fieldtype in _ZERO_FIELDTYPES else None
	return values


def keep_budget_rows_of_uninstalled(
	installation: str, owner: str, *, exclude: set[str] | None = None
) -> list[str]:
	"""Keep the run rows of an installation being uninstalled that this month's budget
	counts, and return their names; the caller deletes the rest.

	Uninstall used to delete every run row, so uninstalling and installing the agent
	again handed the month's budget back, and the tenant-wide ceiling dropped with it.
	A kept row has its installation cleared (the installation can then be deleted, and
	the row is nobody's run history: every screen that lists runs leaves it out, and the
	document API shows it to an admin only), everything but ``_KEPT_ROW_FIELDS``
	cleared, and its owner set to the installation's owner. Under PP-4 a shadow installation's runs are
	owned by its reviewer, and the owner is what ``_runs_this_month`` matches a
	reinstall on. ``purge_kept_budget_rows`` removes a kept row once its month is over.

	Raw writes: the run controller refuses an ORM save that changes a launch field. Does
	not commit; the caller commits with the rest of the uninstall."""
	since = _budget_month_start()
	exclude = set(exclude or ())
	where_exclude = " AND name NOT IN %(exclude)s" if exclude else ""
	kept = frappe.db.sql(
		"""SELECT name FROM `tabJarvis Agent Run`
		    WHERE installation = %(installation)s AND creation >= %(since)s AND status IN %(statuses)s"""
		+ where_exclude,
		{
			"installation": installation,
			"since": since,
			"statuses": _KEPT_ROW_STATUSES,
			**({"exclude": tuple(exclude)} if exclude else {}),
		},
		pluck=True,
	)
	if not kept:
		return []
	# Notes left on the run (docmeta_api): the delete removed them with the row.
	frappe.db.delete("Comment", {"reference_doctype": RUN, "reference_name": ["in", kept]})
	run = frappe.qb.DocType(RUN)
	query = frappe.qb.update(run).set(run.installation, None).set(run.owner, owner)
	for fieldname, value in _kept_row_clear_values().items():
		query = query.set(run[fieldname], value)
	query.where(run.name.isin(kept)).run()
	return kept


# How many kept rows one pass of the purge removes. The hourly job comes back for the
# rest; a site would need this many uninstalled-agent runs in one month to notice.
_KEPT_ROW_PURGE_BATCH = 5000


def purge_kept_budget_rows(owner: str | None = None) -> int:
	"""Delete the run rows an uninstall kept for the budget once their month is over;
	returns how many. They count toward nothing from then on and are shown nowhere.

	One bounded batch, oldest rows first, and the same rows match again if it is
	repeated or cut short. A run of an installed agent always has its installation, so
	it is never touched, and neither is a row that has not ended. Does not commit.

	Set-based, not ``delete_doc`` per row, so the rows ``delete_doc`` would also remove
	are removed here for the same names: the Version rows (the doctype tracks changes)
	and any comment, assignment, share or attachment someone added in Desk. Attachments
	go through ``delete_doc`` so their files go too; a run has none in practice.

	``owner`` narrows it to one user's rows. The hourly job passes none; the tests do,
	because they share a site and must not delete rows they did not make."""
	names = frappe.db.sql(
		"""SELECT name FROM `tabJarvis Agent Run`
		    WHERE IFNULL(installation, '') = '' AND status IN %(statuses)s AND creation < %(since)s
		      AND (%(owner)s IS NULL OR owner = %(owner)s)
		    ORDER BY creation LIMIT %(batch)s""",
		{
			"statuses": _KEPT_ROW_STATUSES,
			"since": _budget_month_start(),
			"owner": owner,
			"batch": _KEPT_ROW_PURGE_BATCH,
		},
		pluck=True,
	)
	if not names:
		return 0
	run_rows = frappe.get_all(
		RUN,
		filters={"name": ["in", names]},
		fields=["name", "agent"],
		ignore_permissions=True,
	)
	from jarvis.chat.dashboard_permissions import (
		DEPOSIT_AGENT,
		delete_deposit_dashboard_for_retention,
	)
	from jarvis.jarvis.doctype.jarvis_agent_run.jarvis_agent_run import trusted_deposit_run_removal

	deposit_names = [row.name for row in run_rows if row.agent == DEPOSIT_AGENT]
	for file in frappe.get_all(
		"File", filters={"attached_to_doctype": RUN, "attached_to_name": ["in", names]}, pluck="name"
	):
		frappe.delete_doc("File", file, ignore_permissions=True, force=True)
	for doctype, dt_field, name_field in _KEPT_ROW_TRACES:
		frappe.db.delete(doctype, {dt_field: RUN, name_field: ["in", names]})
	for name in deposit_names:
		delete_deposit_dashboard_for_retention(name)
		with trusted_deposit_run_removal(None):
			frappe.delete_doc(RUN, name, ignore_permissions=True, force=True)
	generic_names = list(set(names) - set(deposit_names))
	if generic_names:
		frappe.db.delete(RUN, {"name": ["in", generic_names]})
	return len(names)


# Rows elsewhere that point at a run by (doctype, name) and that ``delete_doc`` removes
# with it.
_KEPT_ROW_TRACES = (
	("Version", "ref_doctype", "docname"),
	("Comment", "reference_doctype", "reference_name"),
	("ToDo", "reference_type", "reference_name"),
	("DocShare", "share_doctype", "share_name"),
)


def _purge_kept_budget_rows_quietly() -> None:
	"""The purge as a step of the hourly reaper. Committed here, and a failure is logged
	and goes no further, so the stale-run sweep after it runs either way."""
	try:
		purge_kept_budget_rows()
		frappe.db.commit()
	except Exception:
		frappe.db.rollback()
		frappe.log_error(title="jarvis agent kept-row purge failed", message=frappe.get_traceback())


def _over_run_budget(installation: str) -> tuple[bool, str]:
	"""A14 gate for BOTH the scheduler and the manual run_agent_now path. Returns
	``(over, reason)`` when THIS installation's next run would breach either:
	  * the per-installation monthly budget, OR
	  * the per-tenant aggregate ceiling (budget × enabled installs) — a backstop so
	    N installs can't multiply the drain even if per-install accounting is bypassed
	    by a burst.
	Keyed on the installation + tenant, NEVER the owner (run_as_user decouples the
	executing identity from the owner, so a per-owner count both mis- and
	under-counts).

	The ceiling also holds one budget per agent uninstalled this month whose kept runs
	still count (``_uninstalled_this_month``): the tenant figure keeps those runs, so
	without it uninstalling a heavily used agent would refuse the tenant's other agents
	until the month ends."""
	budget = _agent_run_budget_monthly()
	if _runs_this_month(installation=installation) >= budget:
		return True, "monthly run budget exceeded for this agent"
	enabled = (frappe.db.count(INSTALLATION, {"enabled": 1}) + _uninstalled_this_month()) or 1
	if _runs_this_month() >= budget * enabled:
		return True, "tenant-wide monthly agent run budget exceeded"
	return False, ""


def _uninstalled_this_month() -> int:
	"""How many (agent, owner) pairs hold kept runs this month and have no installation.
	A pair installed again is left out: its installation is already in the enabled count
	(or, disabled, is out of it like any disabled install), so it is never counted twice."""
	row = frappe.db.sql(
		"""SELECT COUNT(*) FROM (
		      SELECT DISTINCT r.agent, r.owner FROM `tabJarvis Agent Run` r
		      WHERE IFNULL(r.installation, '') = '' AND r.creation >= %(since)s
		        AND IFNULL(r.status, '') != 'failed'
		        AND NOT EXISTS (
		          SELECT 1 FROM `tabJarvis Agent Installation` i WHERE i.agent = r.agent AND i.owner = r.owner)
		    ) pairs""",
		{"since": _budget_month_start()},
	)
	return int(row[0][0] or 0) if row else 0


def _dispatch_lock_name(installation: str) -> str:
	"""The per-installation dispatch lock, shared by the cron sweep and the manual
	``run_agent_now``. One name in one place: two spellings would serialize each path
	against itself and neither against the other, which is the race (#672)."""
	return f"jarvis_agent_dispatch:{installation}"


def _live_run(installation: str) -> str | None:
	"""The name of an IN-FLIGHT run for this installation, or None (#672).

	Liveness is status PLUS freshness, never status alone. A row still ``running``
	past ``STALE_RUN_AFTER_SECONDS`` is precisely what ``reap_stale_agent_runs``
	exists to terminalize, so believing it here would let one wedged run suppress
	every dispatch (and every manual run) until the reaper caught up, silently
	skipping real slots for up to three hours. The two contracts are deliberately
	keyed to the SAME cutoff: nothing the reaper would kill counts as in flight, so
	there is no window where a row is too old to be live and too young to be reaped.
	The reaper's own behaviour is unchanged.

	``ignore_permissions`` because this is a server-side concurrency guard: runs are
	owner-scoped by an ``if_owner`` query condition, so a System Manager triggering
	someone else's install would otherwise be told there is no live run when there
	is one."""
	if not installation:
		return None
	fresh = now_datetime() - timedelta(seconds=STALE_RUN_AFTER_SECONDS)
	rows = frappe.get_all(
		RUN,
		filters={"installation": installation, "status": "running", "started_at": [">", fresh]},
		pluck="name",
		limit=1,
		ignore_permissions=True,
	)
	return rows[0] if rows else None


def _claim_slot(row, now) -> dict | None:
	"""Consume this slot durably BEFORE dispatching it. Returns what the row held
	(``next_run_at``, ``last_run_at``) and the slot it now holds (``claimed``), so a
	launch that provably created nothing can schedule a retry (``_retry_claimed_slot``).
	None means another dispatcher already claimed it.

	Compare-and-set under a ROW LOCK: the sweep's ``frappe.get_all`` does not lock, so
	two dispatchers can read the same due row; re-reading ``next_run_at`` for update
	and confirming it is still due is what makes exactly one of them the dispatcher.
	``compute_next_run`` returns a time strictly after ``now``, so a slot another
	dispatcher has claimed reads as not-due here even within the same second."""
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- release row lock
	cur = frappe.db.get_value(
		INSTALLATION, row.name, ["next_run_at", "last_run_at"], as_dict=True, for_update=True
	)
	if not cur or not cur.next_run_at or frappe.utils.get_datetime(cur.next_run_at) > now:
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- release row lock
		return None
	claimed = _advance(row, now)  # commits, releasing the row lock
	return {"next_run_at": cur.next_run_at, "last_run_at": cur.last_run_at, "claimed": claimed}


def _retry_claimed_slot(row, now, claim: dict) -> bool:
	"""Schedule a retry of a slot this sweep claimed and whose launch created
	nothing, and put back the ``last_run_at`` the claim stamped: nothing ran. Only ever
	called with the dispatch lock held and with a launch that left no live run.

	This used to hand the slot straight back (``next_run_at`` restored, still due), so
	the next sweep retried it. With the sweep every five minutes that is a failed run
	and an owner notice every five minutes; the retry now waits ``_RETRY_AFTER_S``.

	When the retry is not written (the owner saved a new schedule during the launch),
	``last_run_at`` is still put back, by its own compare-and-set on the claim's stamp."""
	landed = _retry_later(row, now, expected=claim["claimed"], last_run_at=claim["last_run_at"])
	if not landed:
		_unstamp_last_run(row, now, claim["last_run_at"])
	return landed


def _unstamp_last_run(row, stamped, previous) -> None:
	"""Put back the ``last_run_at`` a claim stamped, if the row still holds that stamp.
	Never raises, like ``_retry_later``."""
	try:
		frappe.db.sql(
			"""UPDATE `tabJarvis Agent Installation` SET last_run_at=%(previous)s
			    WHERE name=%(name)s AND last_run_at=%(stamped)s""",
			{"previous": previous, "name": row.name, "stamped": stamped},
		)
		frappe.db.commit()
	except Exception:
		frappe.db.rollback()
		frappe.log_error(
			title=f"jarvis agent scheduler: could not restore last run: {row.name}",
			message=frappe.get_traceback(),
		)


_KEEP = object()


def _retry_later(row, now, *, expected, last_run_at=_KEEP) -> bool:
	"""Move this installation's ``next_run_at`` to ``_RETRY_AFTER_S`` from now, never
	later than the schedule's own next occurrence. True only if this call moved it.

	Compare-and-set in ONE UPDATE: the write lands only while the row still holds
	``expected`` (the value this sweep last knew it to hold), so a schedule the owner
	saved in the meantime is never overwritten, and a slot another dispatcher claimed
	is never re-armed. The answer is the UPDATE's own row count (see
	``macro_scheduler._retry_later``, which this mirrors).

	``last_run_at`` is written in the same statement when given.

	Never raises: it runs on failure paths, and failing to schedule a retry must not
	abort the sweep for the installations behind this one. False then, and logged."""
	try:
		retry_at = min(
			now + timedelta(seconds=_RETRY_AFTER_S),
			compute_next_run(
				row.schedule_frequency,
				row.schedule_time,
				from_dt=now,
				weekday=row.get("schedule_weekday"),
				day_of_month=row.get("schedule_day_of_month"),
			),
		)
		inst = frappe.qb.DocType(INSTALLATION)
		query = frappe.qb.update(inst).set(inst.next_run_at, retry_at)
		if last_run_at is not _KEEP:
			query = query.set(inst.last_run_at, last_run_at)
		query.where((inst.name == row.name) & (inst.next_run_at == expected)).run()
		cursor = getattr(frappe.db, "_cursor", None)
		landed = bool(cursor and cursor.rowcount == 1)  # read BEFORE commit resets it
		frappe.db.commit()
		return landed
	except Exception:
		frappe.db.rollback()
		frappe.log_error(
			title=f"jarvis agent scheduler: could not schedule a retry: {row.name}",
			message=frappe.get_traceback(),
		)
		return False


def _advance(row, now, stamp_last_run: bool = True):
	"""Advance the schedule with a raw set_value (no re-validate), and return the new
	``next_run_at``. ``last_run_at`` is stamped
	whether the slot produced a real, failed, or skipped run — the slot was consumed either way.

	``stamp_last_run=False`` advances ONLY the next slot without stamping ``last_run_at``: used
	for the operator-withdrawn skip, a normal reversible state where no run occurred and no
	failed-run row is recorded, so a phantom 'last run' timestamp would mislead the owner."""
	vals = {
		"next_run_at": compute_next_run(
			row.schedule_frequency,
			row.schedule_time,
			from_dt=now,
			weekday=row.schedule_weekday,
			day_of_month=row.schedule_day_of_month,
		),
	}
	if stamp_last_run:
		vals["last_run_at"] = now
	frappe.db.set_value(INSTALLATION, row.name, vals, update_modified=False)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- release row lock
	return vals["next_run_at"]


def _record_failed(row, reason: str) -> None:
	"""Write a ``failed`` Jarvis Agent Run row (owned by the installation owner)
	so the customer sees WHY a scheduled slot did not run."""
	run = frappe.get_doc(
		{
			"doctype": RUN,
			"agent": row.agent,
			"installation": row.name,
			"trigger": "scheduled",
			"status": "failed",
			"started_at": frappe.utils.now(),
			"finished_at": frappe.utils.now(),
			"error": (reason or "")[:140],
		}
	)
	run.flags.ignore_permissions = True
	run.insert()
	if row.owner and row.owner != frappe.session.user:
		frappe.db.set_value(RUN, run.name, "owner", row.owner, update_modified=False)
	# Activity trail (best-effort, Link-free) — every other run outcome logs
	# one; the explicit owner keeps the feed row owner-scoped even though the
	# scheduler runs as Administrator.
	log_activity(
		agent=row.agent,
		agent_title=frappe.db.get_value(LISTING, row.agent, "title"),
		installation=row.name,
		action="run_failed",
		run=run.name,
		detail=(reason or "")[:140],
		owner=row.owner,
	)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- per-slot outcome survives the sweep


def _notify_owner(owner: str, row, reason: str | None = None, *, retry_scheduled: bool = True) -> None:
	"""Best-effort owner notification on enqueue failure OR budget exhaustion (A14),
	never raises. A budget message says the cap is hit + resets next month (it will
	NOT simply retry later), so the owner is not left waiting on a run that can't
	start until the budget rolls over or an admin raises it. ``retry_scheduled`` says
	whether an enqueue failure's retry was actually written (``_retry_later``), so the
	notice never promises a retry that is not there."""
	if not _valid_owner(owner):
		return
	is_budget = bool(reason) and "budget" in reason.lower()
	try:
		frappe.get_doc(
			{
				"doctype": "Notification Log",
				"for_user": owner,
				"type": "Alert",
				"subject": (
					f"Agent run budget reached: {row.agent}"
					if is_budget
					else f"Scheduled audit could not start: {row.agent}"
				),
				"email_content": (
					(
						f"A scheduled agent run was skipped: {reason}. Runs resume next "
						"month, or ask an admin to raise the monthly agent-run budget in "
						"Jarvis Settings."
					)
					if is_budget
					else f"A scheduled agent audit could not be started: {reason}"
					if reason
					else (
						"A scheduled agent audit could not be started. It will retry within the hour."
						if retry_scheduled
						else "A scheduled agent audit could not be started. It will run again at "
						"its next scheduled time."
					)
				),
			}
		).insert(ignore_permissions=True)
		frappe.db.commit()
	except Exception:
		pass
