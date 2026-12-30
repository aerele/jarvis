app_name = "jarvis"
app_title = "Jarvis"
app_publisher = "Aerele Technologies Pvt Ltd"
app_description = "The AI teammate inside ERPNext"
app_email = "jarvis@aerele.in"
app_license = "AGPL-3.0-only"


# ---------------------------------------------------------------------------
# Per-session bootinfo
# ---------------------------------------------------------------------------
# Frappe calls this once per page load. We use it to expose onboarding /
# access state (see jarvis/boot.py) so JS can branch on it without a
# round-trip back to the server.
boot_session = "jarvis.boot.set_jarvis_boot"
# Runs after Frappe reads the cached boot_session blob, on every Desk load: the holiday
# touch answer depends on the date, so it cannot live in the cached blob.
extend_bootinfo = [
	"jarvis.holiday_touch.boot.extend_bootinfo",
	"jarvis.boot.extend_support_bootinfo",
	# One cached flag, so invoice forms show "Send on WhatsApp" only when a number is connected.
	"jarvis.whatsapp.boot.extend_bootinfo",
]

# ---------------------------------------------------------------------------
# Deployment constants
# ---------------------------------------------------------------------------
# Default URL of the Jarvis Cloud control plane the customer bench targets
# for signup, billing, plan list, container connection, and account summary.
#
# Resolution order (highest precedence first):
#   1. ``jarvis_admin_url`` in site_config.json (or common_site_config.json) -
#      the deployment's source of truth (resolved in admin_client, not here)
#   2. ``Jarvis Settings.jarvis_admin_url`` per-customer override
#   3. this hardcoded fallback for fresh installs
# Site config outranks the doctype field so a stale value left in Jarvis
# Settings by a reinstall cannot mask a correctly-configured control plane.
#
# Rebranding the deployment? Set ``jarvis_admin_url`` in site config, or
# change this string + ship a new release.
# (``DEFAULT_ADMIN_URL`` is re-exported by ``jarvis.admin_client`` so existing
# imports keep working - resolved lazily via module __getattr__ below.)
_DEFAULT_ADMIN_URL_FALLBACK = "https://fleet.klerk.in"


def get_default_admin_url() -> str:
	"""Bench-wide default admin URL.

	Reads ``jarvis_admin_url`` from site config via ``frappe.conf``; falls
	back to the hardcoded default when the key is absent or empty. Resolve
	this lazily at call time - ``frappe.conf`` is only populated once a site
	is initialized, which is not guaranteed at hooks.py import time."""
	import frappe

	val = (frappe.conf.get("jarvis_admin_url") or "").strip()
	return val or _DEFAULT_ADMIN_URL_FALLBACK


def __getattr__(name: str):
	# Lazy resolution so ``jarvis.hooks.DEFAULT_ADMIN_URL`` reads site config
	# on access instead of being frozen at import time. Note: a bare
	# ``from jarvis.hooks import DEFAULT_ADMIN_URL`` still binds once at the
	# importer's import time, so prefer calling ``get_default_admin_url()``
	# directly where freshness matters.
	if name == "DEFAULT_ADMIN_URL":
		return get_default_admin_url()
	raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


# ---------------------------------------------------------------------------
# OAuth client IDs - one per supported chat-subscription provider
# ---------------------------------------------------------------------------
# These are agent's hardcoded CLI client IDs. We use them (not Aerele-owned
# PKCE clients) so the refresh tokens our device flow issues are compatible
# with pi-ai's refresh path inside the container - agent's codex provider
# refreshes against the same client_id we used to mint.
#
# Source:
#   OpenAI: upstream device-code implementation (see workspace integration reference)
#
# Google Gemini is deliberately absent - its consumer login-with-Google was
# discontinued by Google 2026-06-18 (subscription removed 2026-08-19); Gemini
# is available via API key only.
# Claude Pro/Max signs in through its own browser relay (oauth/api.py
# begin/complete_claude_cli_login) into the native Claude CLI runtime; it does
# not register a client in this generic OAuth map.
def _env_or_default(name: str, default: str) -> str:
	import os

	return (os.environ.get(name, "") or "").strip() or default


OAUTH_CLIENT_IDS = {
	"OpenAI": _env_or_default(
		"JARVIS_OPENAI_CODEX_OAUTH_CLIENT_ID",
		"app_EMoamEEZ73f0CkXaXp7hrann",
	),
	# xAI Grok — public/PKCE client id used by cli-proxy-api's --xai-login.
	"xAI Grok": _env_or_default(
		"JARVIS_XAI_OAUTH_CLIENT_ID",
		"b1a00492-073a-47ea-816f-4c329264a828",
	),
	# Kimi (Moonshot) — public device-flow client id used by --kimi-login.
	"Kimi (Moonshot)": _env_or_default(
		"JARVIS_KIMI_OAUTH_CLIENT_ID",
		"17e5f671-d194-4dfb-9706-5516cb48c098",
	),
}


def get_oauth_client_id(provider: str) -> str:
	"""Lookup helper for jarvis.oauth code paths."""
	if provider not in OAUTH_CLIENT_IDS:
		raise ValueError(f"No OAuth client registered for provider {provider!r}")
	return OAUTH_CLIENT_IDS[provider]


# OAuth client_secrets. Required for "confidential client" flows even when
# PKCE is in play. OpenAI's codex CLI flow is pure PKCE so the secret stays
# empty there. Treat these as public-by-design (distributed with the upstream
# CLI), not as real secrets. Operators override via env when upstream rotates.
OAUTH_CLIENT_SECRETS = {
	"OpenAI": _env_or_default("JARVIS_OPENAI_CODEX_OAUTH_CLIENT_SECRET", ""),
	# xAI (PKCE) + Kimi (device-flow) are public clients — no secret.
	"xAI Grok": _env_or_default("JARVIS_XAI_OAUTH_CLIENT_SECRET", ""),
	"Kimi (Moonshot)": _env_or_default("JARVIS_KIMI_OAUTH_CLIENT_SECRET", ""),
}


def get_oauth_client_secret(provider: str) -> str:
	"""Return the client_secret for confidential-client OAuth flows. Empty
	string for PKCE-only providers (OpenAI codex)."""
	return OAUTH_CLIENT_SECRETS.get(provider, "")


# Includes in <head>
# ------------------
# Brand styling for the Desk shell (loaded on every desk page).
app_include_css = ["/assets/jarvis/css/jarvis-brand.css"]

# Desk "Send on WhatsApp" button, on whatsapp.documents.DOCTYPES. The script reads the boot
# flag first, so a site without WhatsApp makes no extra request when a form opens.
doctype_js = {
	"Sales Invoice": "public/js/whatsapp_send.js",
	"Payment Request": "public/js/whatsapp_send.js",
	"Quotation": "public/js/whatsapp_send.js",
	"Sales Order": "public/js/whatsapp_send.js",
	"Delivery Note": "public/js/whatsapp_send.js",
	"Purchase Order": "public/js/whatsapp_send.js",
}
app_include_js = [
	"jarvis_immersive.bundle.js",
	"jarvis_widget.bundle.js",
	"jarvis_onboarding_llm.bundle.js",
	"jarvis_onboarding_banner.bundle.js",
	# Captures uncaught JS on the Desk Jarvis surfaces and exposes
	# window.jarvisReportError() for caught-and-shown errors (widget / onboarding).
	"jarvis_error_reporter.bundle.js",
	# Takes an answered Approval Board notice out of the desk's open bell (#3226).
	"jarvis_notices.bundle.js",
]

# Separate frappe-ui Vue SPA (apps/jarvis/frontend) served at /jarvis. The
# catch-all routes every /jarvis/* deep link to the www/jarvis page so the
# SPA's vue-router (history mode) can handle them.
#
# The mobile PWA (apps/jarvis/pwa) gets the same treatment at /jarvis-mobile.
# Both rules are needed: the bare route serves the shell, the catch-all keeps a
# refresh on a deep link (e.g. /jarvis-mobile/c/<id>) from 404ing. The page
# itself is www/jarvis_mobile.html — underscored, because a hyphen is not a
# legal Python module name and the page has a .py controller.
#
# /jarvis-no-access is the branded landing page www/jarvis.py + www/jarvis_mobile.py
# redirect an authenticated-but-unauthorized user to, instead of opening chat.
website_route_rules = [
	{"from_route": "/jarvis/<path:app_path>", "to_route": "jarvis"},
	{"from_route": "/jarvis-mobile", "to_route": "jarvis_mobile"},
	{"from_route": "/jarvis-mobile/<path:app_path>", "to_route": "jarvis_mobile"},
	{"from_route": "/jarvis-no-access", "to_route": "jarvis_no_access"},
	# Payment-gateway return landing. Hyphenated for the URL a gateway is
	# configured with; the page itself is www/jarvis_pay_return.py. See that
	# file for why the redirect cannot point at the wizard directly (SameSite).
	{"from_route": "/jarvis-pay-return", "to_route": "jarvis_pay_return"},
]

# Serves the PWA's service worker at the root-level /jarvis-mobile.sw.js, which
# is the only way it can claim a scope covering the app. See jarvis/pwa.py — the
# route is deliberately outside the /jarvis-mobile/ catch-all above.
# ManifestRenderer serves the per-tenant whitelabel manifest at the root-level
# /jarvis-mobile.webmanifest (same catch-all reasoning).
page_renderer = [
	"jarvis.pwa.ServiceWorkerRenderer",
	"jarvis.pwa.ManifestRenderer",
]

# The agents marketplace lives at the SPA route /jarvis/agents; keep the
# friendlier top-level /jarvis-agents spelling working as a redirect.
website_redirects = [
	{"source": "/jarvis-agents", "target": "/jarvis/agents"},
	# The retired /app/jarvis-account desk billing page. This is NOT only for
	# stale bookmarks: admin-v2 still mails renewal links built as
	# "{site}/app/jarvis-account?billing=1"
	# (jarvis_admin_v2/billing/notifications.py), so this URL is live traffic
	# from a repo that has not been changed.
	#
	# BOTH spellings are listed on purpose. Frappe core itself redirects
	# "/app/(.*)" to "/desk/\1" (frappe/hooks.py), and get_hooks returns frappe's
	# rules FIRST, so core wins the /app form and the request arrives here a
	# second time as /desk/jarvis-account - which is the entry that actually
	# fires today. The /app entry is the belt to that braces: if core ever stops
	# rewriting, this keeps working without another migration.
	#
	# No forward_query_parameters: the old "?billing=1" flag only told the desk
	# page to open on its billing tab, and the new route is billing already.
	{"source": "/app/jarvis-account", "target": "/jarvis/billing"},
	{"source": "/desk/jarvis-account", "target": "/jarvis/billing"},
]

# Session hooks
# --------------

# No prefix warm-up on login (removed in #548). It billed an upstream LLM
# request against the tenant's own quota for EVERY login to the site, including
# desk and API logins by users who never open chat, to buy a sub-second head
# start on a prefill the chat-surface load already begins. The chat-surface load
# (jarvis.chat.prewarm.enqueue_warm_if_due, from list_conversations) is now the
# only prewarm trigger. Do not add a login hook or a timer back without a
# measured warm-vs-cold first_delta_ms split - see jarvis/chat/prewarm.py.

# A fresh install runs THIS and never after_migrate, so anything a day-1 site
# needs that DocType sync does not produce has to be seeded here: the roles no
# DocType names ("Knowledge Wiki Manager", the two support roles) plus the
# Personalisation Settings defaults. See jarvis/install.py.
after_install = [
	"jarvis.legacy_compatibility.seed",
	"jarvis.install.after_install",
	"jarvis.lcv.setup_source_link",
]

before_migrate = "jarvis.legacy_compatibility.seed"

# A skipped close can leave fleet routing and historic confirmation credentials
# in different safety states. Stop migration instead of recording either patch
# as skipped when its retirement work fails.
never_skip_patches = [
	"jarvis.patches.v2_31_disable_reorder_replenishment_installations",
	"jarvis.patches.v2_31_disable_ticket_triage_installations",
]

# Tests run without an admin; seed the catalog snapshot from test fixtures.
before_tests = "jarvis.tests.catalog_seed.seed_catalog_snapshot"

# Keep the Agents Marketplace catalog (Jarvis Agent Listing) in lockstep with
# the BUNDLED jarvis/agents/registry.json on every migrate (never a runtime
# fetch — bundles are reviewed deploy artifacts, adversarial S2).
after_migrate = [
	"jarvis.lcv.setup_source_link",
	"jarvis.chat.runtime_profile.after_migrate",
	"jarvis.chat.agent_catalog.after_migrate",
	# Behavioural pattern learning: seed Jarvis Pattern Detector State rows
	# from the detector registry (best-effort; never blocks a migrate).
	"jarvis.learning.bootstrap.after_migrate",
	# Voice & Wiki: seed the Settings Check defaults (row-existence probe;
	# an unset Check reads 0 on v16, so defaults must be materialized).
	"jarvis.learning.voice_facts.after_migrate",
	# Wiki v2 + Skills-area roles and the Personalisation Settings defaults
	# (idempotent; best-effort). NOT reached by a fresh install: install_app
	# runs after_install, never after_migrate. The Jarvis* roles survive that
	# anyway because DocType sync auto-creates any role named in a permission
	# row, but "Knowledge Wiki Manager" is named in no DocType, so it appears
	# only once a migrate has run.
	"jarvis.learning.roles.after_migrate",
	# Customizations clause: installed apps only change via migrate.
	"jarvis.chat.customizations_clause.after_migrate",
	# Re-send installed_apps to admin when the app set changed (the fleet
	# gates skills/tool-denies off the admin-persisted list).
	"jarvis.installed_apps_sync.after_migrate",
	# Queue a pull of the admin model and preset catalogs into this site's
	# snapshot so a freshly deployed site has a last-known-good copy for outages.
	"jarvis.catalog_store.enqueue_refresh_all",
	# File "Home/Jarvis Exports", where finished background exports are kept. A fresh install
	# never reaches this hook; the first publish creates the folder then.
	"jarvis.tools._export.jobs.after_migrate",
	"jarvis.payment_calendar.lifecycle.enqueue_retained_export_revocations",
	# Holiday touch: rotate the cache generation so a release's matcher fixes apply at once
	# (migrate clears the cache but not the persistent jarvis:holiday: prefix). Never raises.
	"jarvis.holiday_touch.cache.on_after_migrate",
]

# Scheduled Tasks
# ---------------

scheduler_events = {
	"cron": {
		"* * * * *": [
			# WhatsApp: pull delivery statuses, template changes and messages from admin, also those
			# whose nudge was lost. Does nothing until a number is connected.
			"jarvis.whatsapp.sync.pull_if_connected",
			# Shared delivery recovery also runs with rollout/admission off.
			# Never re-send an ambiguous model request or revive an owner session.
			"jarvis.chat.collaboration_recovery.sweep",
			# Re-queue trigger evaluations held back by an image-update hold once it lifts.
			"jarvis.triggers.llm_action.release_held",
		],
		"*/5 * * * *": [
			# Approval Board notices: close stale ones, raise missed ones (#3226).
			"jarvis.notifications.sweep.run",
			# WhatsApp: keep `connected` true to admin when the pane is closed, and settle
			# sends that never got an answer. Both do nothing on a site without WhatsApp.
			"jarvis.whatsapp.sync.refresh_status_if_due",
			"jarvis.whatsapp.recheck.settle_queued",
			# WhatsApp: send admin the list of allowed numbers again if it did not accept it.
			"jarvis.whatsapp.senders.push",
			# Document Intake: start Queued files whose job was lost or found no slot.
			"jarvis.intake.worker.pump",
			"jarvis.chat.stale_scan.scan_and_mark_errored",
			# Phase-0 admission backstop (chat concurrency, WP-0): reclaim lost
			# reservations, reconcile dispatching Turn rows against Message truth,
			# age-out stale queued turns, then re-promote. Cheap no-op when no
			# non-terminal Turn rows exist (so it costs one COUNT when the feature
			# is off or idle).
			"jarvis.chat.admission.sweep",
			# Relay Pump backstop (chat concurrency, WP-1c): the LAST-RESORT
			# recovery path for the one gap the sender-driven ensure_pump cannot
			# cover — a turn committed, the pump then died, and no new send arrives
			# to revive it. Scans ALL nonterminal Turn states per-shard (age-out,
			# prepare-deadline reclaim, deadline park, finalize re-enqueue) then
			# ensure_pump for any shard with live work. Cheap no-op (one DISTINCT)
			# when no non-terminal Turn rows exist.
			"jarvis.chat.pump.watchdog",
			# Onboarding convergence safety net (review P0-2): when an LLM
			# apply parked at "pending: admin applying config" (admin accepted
			# it and its reconcile is converging server-side), probe
			# get_connection once per tick and stamp llm_pool_synced_at the
			# moment chat_readiness reads Ready. Without this, a pending apply
			# that outlives the in-job 120s poll is a permanent dead-end.
			"jarvis.jarvis.doctype.jarvis_settings.jarvis_settings.reconcile_pending_llm_sync",
			# Workspace-reset convergence backstop: if the customer closed the tab
			# mid-reset, pull the new container's connection once admin reports
			# Ready (same shape as reconcile_pending_llm_sync above).
			"jarvis.onboarding.reconcile_pending_workspace_reset",
			# NO periodic prefix keep-warm here (removed in #548). Every tick
			# billed an upstream LLM request against the tenant's own quota,
			# and its activity gate was inverted: it fired only when chat
			# traffic had ALREADY warmed the provider cache for free, and
			# no-opped on the idle benches where a cold prefix is possible.
			# A timer cannot know a turn is coming, which is the premise of
			# warming, so it has no correct interval - not a shorter one.
			# Chat-concurrency CDX-19 backstop: re-attempt macro runs parked in
			# `waiting_capacity` (a step could not be admitted because the site's turn
			# queue was momentarily full). A deferred step dispatches no turn, so the
			# turn-end chaining hook never fires for it — this cron is its ONLY resume
			# path. Bounded per run (capacity_attempts), then the run fails honestly.
			# Cheap no-op (one indexed status query) when nothing is parked.
			"jarvis.chat.macros.resume_waiting_capacity_runs",
			# A macro run parked in `waiting_report` (its step started a prepared
			# report) is continued when the report is ready, or ended when it failed or
			# overran its deadline. The Prepared Report on_update hook wakes it at once;
			# this is the guarantee. Cheap no-op (one indexed status query) when nothing
			# is parked.
			"jarvis.chat.macro_report_wait.resume_report_waits",
			# A macro run moves when its step's turn end reaches the chaining hook, and
			# several ends never do (a turn that fails before it is sent, ages out of the
			# queue or is cancelled queued has no finalize job; a finalize job that died
			# three times in the hook is given up on; a hook that waited 10s for the run
			# lock returns). Such a run sat `running`, its chat armed, until the hourly
			# stale-run sweep three hours later. This reads the step's Turn row and the
			# finalize ledger and does what the hook would have. Self-gating: only where
			# the turn machine is on and the shard is in `pump` mode; off switch
			# `jarvis_macro_reconcile_disabled` in site config. The same tick settles a
			# macro summary stuck "summarizing" the same ways (Run is refused behind it).
			# Cheap no-op when nothing is stuck: one indexed status query for runs and one
			# small unindexed read of the macro table for summaries; it writes nothing
			# unless it acts.
			# Is it working: `macro_reconcile.stuck_runs` (empty when healthy), and the
			# stale-run sweep logs `jarvis.chat.macros.reaped_despite_check`.
			# The cron row outlives the code until the next migrate: if the module is
			# ever removed, keep this path importable as a no-op for a release.
			"jarvis.chat.macro_reconcile.reconcile_running_runs",
			# Forward tenant errors (UI + jarvis-only code-level exceptions) to the
			# admin control plane for the per-tenant Errors feed. Off the hot path,
			# self-gating (skips un-onboarded), never raises. Cheap
			# no-op when there is nothing new to push.
			"jarvis.error_push.push_error_rollup",
			# GAP 1 dead-man's-switch (Track B): UNCONDITIONAL bench-liveness heartbeat to
			# the backend every tick — its silence is how the backend detects a dead
			# scheduler (a live scheduler that fails to POST = the tenant went dark).
			# Self-gating (skips un-onboarded), never raises. Cheap: two indexed reads.
			"jarvis.chat.heartbeat.push_bench_heartbeat",
			# #1061: ask the fleet what actually happened to each run the bench still
			# believes is `running`, and terminalize the ones that are over with their
			# REAL error. Without it the only source of a run's outcome was the
			# delegate's own writeback, so a delegate that died after dispatch sat
			# `running` for three hours (blocking every further run of that
			# installation) before the reaper below mislabelled it a duration timeout.
			# Cheap no-op (one indexed status query) when nothing is in flight.
			"jarvis.chat.agent_scheduler.poll_dispatched_runs",
			# Jarvis Pending Action reconciler (§4.6): an Executing row past 10 min ->
			# Failed/interrupted (never re-run), lost settles re-delivered, held waiter
			# retries, disabled owners' cards cancelled, plus the cards_open gauge.
			# Cheap no-op (indexed status scans) while the table is empty.
			"jarvis.chat.pending_actions.reconcile",
			# Fire any scheduled macros whose next_run_at has passed. Identity-safe
			# (never binds an unattended turn to Administrator or a disabled owner),
			# entitlement- and budget-gated, and it advances the schedule only when
			# the slot was really consumed. See jarvis/chat/macro_scheduler.py.
			#
			# Every five minutes, NOT hourly (admin-v2#675): the schedule screen takes a
			# time to the minute and shows it as "Next run", so an hourly sweep started a
			# 10:15 macro at 11:00 and read as "scheduled macros never trigger". A slot
			# that FAILED is still retried only about hourly (macro_scheduler._retry_later
			# writes the retry time to the row), so the faster sweep does not multiply
			# failed runs or notifications.
			# Cheap no-op (one query) when nothing is due.
			"jarvis.chat.macro_scheduler.run_due_macros",
			# Fire any due scheduled auditor agents. Identity-safe (runs each audit
			# as its owner, never Administrator) and budget-capped; the slot is claimed
			# under a per-installation lock before the launch, so an overlapping sweep
			# cannot dispatch it twice. See jarvis/chat/agent_scheduler.py.
			#
			# Every five minutes, NOT hourly, for the same reason as the macro sweep
			# above: the schedule takes a time to the minute, and an hourly sweep started
			# a 10:15 audit at 11:00. The faster sweep does not run audits more often:
			# each slot still runs once. A slot whose launch FAILED is retried 55 minutes
			# later, and again after each failed retry until its next natural time
			# (agent_scheduler._retry_later writes the retry time to the row). One sweep
			# dispatches at most SWEEP_MAX_PER_TICK installations and starts none after
			# SWEEP_TIME_BUDGET_S.
			# Cheap no-op (one query on a small table) when nothing is due.
			"jarvis.chat.agent_scheduler.run_due_agent_audits",
			"jarvis.tools._export.jobs.reap",
			# Feedback outbox retry (admin-v2#715 F17): re-send stored feedback that
			# admin has not acknowledged yet, with backoff, at most 6 rows a run, and
			# stop at the first transient failure. Self-gating (skips a bench with no
			# admin URL or credentials),
			# never raises on an admin failure. Cheap no-op (one indexed query on a
			# small table) when nothing is due.
			"jarvis.chat.feedback_outbox.retry_due",
			# Payment Calendar v2: refresh active companies and recover stalled builds.
			"jarvis.payment_calendar.v2.schedule.pcal_tick",
			"jarvis.payment_calendar.v2.schedule.pcal_duck_turns",
		],
		"*/2 * * * *": [
			"jarvis.chat.turn_recovery.recover_pending_turns",
			# Slice B auto-tell: the CORRECTNESS GUARANTEE for import-completion
			# announcements (the after_job hook is only a latency shortcut and cannot
			# survive a worker/container death). Drains a bounded worklist of
			# un-announced Data Imports, posts each finished/blocked/stuck/dead one into
			# its chat, and self-gates cheaply (one COUNT) when nothing is pending.
			"jarvis.chat.import_announce.announce_finished_imports",
		],
		# Learn-from-custom-apps has been REPLACED by the Custom App Learning
		# *scribe* delegate agent (marketplace slug ``custom-app-learning``): it
		# reads custom-app source and writes the wiki in the container, on demand,
		# instead of the chat-batch pipeline. The engine
		# (``jarvis.learning.app_analysis``), its API and the ``Jarvis App Learning
		# Run`` doctype stay physically present (rollback safety + historical run
		# rows). Full removal is a tracked fast-follow.
		#
		# CA3-5 (rollback-operable): ``app_analysis.tick`` is registered but SELF-GATES
		# on ``_legacy_retired()`` — it returns immediately while the pipeline is retired
		# (the default), so this cron is a cheap no-op in production, and its only job is
		# to make the rollback path (conf ``jarvis_app_learning_reenable``) actually
		# operable: when re-enabled, this tick is the scheduler entry that starts due
		# Queued runs and drives stale-run recovery. ``schedule_app_learning`` is
		# likewise conditional (refuses while retired, schedules when re-enabled).
		"*/10 * * * *": [
			"jarvis.learning.app_analysis.tick",
			# Payment Calendar v2: delete expired exports and refresh viewed months.
			"jarvis.payment_calendar.v2.schedule.pcal_export_janitor",
			"jarvis.payment_calendar.v2.schedule.pcal_warm",
		],
		# Payment Calendar v2: clean up unused DuckDB files hourly.
		"7 * * * *": ["jarvis.payment_calendar.v2.schedule.pcal_duck_janitor"],
		# Payment Calendar v2: apply index retention, sweep orphan rows, and check due DuckDB parity.
		"17 1 * * *": [
			"jarvis.payment_calendar.v2.schedule.pcal_daily",
			"jarvis.payment_calendar.v2.schedule.pcal_parity_due",
		],
		"*/15 * * * *": [
			# Behavioural pattern learning tick. Hooks cron is app-static
			# (per-site rows are reset on migrate), so the window is
			# self-enforced: the tick bails on the site_config kill switch,
			# the enabled flag and outside-window times.
			"jarvis.learning.orchestrator.tick",
		],
	},
	"hourly": [
		"jarvis.chat.collaboration_tool_claims.reconcile",
		"jarvis.chat.collaboration_lifecycle.sweep",
		"jarvis.chat.collaboration_lifecycle.reclaim_sessions",
		# Admin model + preset catalogs into Redis and the site snapshot. Hot paths
		# only read (jarvis.catalog_store), so this bounds how stale a site can be.
		"jarvis.catalog_store.refresh_all",
		# Fleet sign-ins this site dropped but could not yet ask Fleet to release.
		"jarvis.connectors.fleet_release.retry_due",
		# Session lifecycle: free dormant conversations' agent sessions, reap
		# abandoned empty chats, and reap orphaned throwaway sessions
		# (title/prewarm/polish, deleted conversations). Batch-capped; bench
		# history untouched.
		#
		# Hourly, not daily: this sweep is the backstop for the throwaway session
		# kinds, and one pass a day capped at 25 could never keep up with a bench
		# minting them every few minutes. Parts 1 + 2 keep their own multi-day
		# grace windows and are cheap no-ops when nothing is due, so the extra
		# ticks cost one gateway connect.
		"jarvis.chat.session_lifecycle.rotate_dormant_sessions",
		# Sprint-3 (2026-06-16 review): bench has no way to know if the
		# container's OAuth profile silently went away (refresh-token
		# failure, operator clear, re-provision without re-push). Hourly
		# reconciliation keeps last_sync_status honest so the UI can
		# render a "reconnect" banner instead of "Connected" until the
		# user hits a ProviderAuthError mid-chat.
		"jarvis.oauth.cron.poll_oauth_refresh_status",
		# #471 backstop: fail macro runs stuck `running` with no forward progress.
		# A dispatch that raised leaves no turn behind, so the turn-end chaining
		# hook that terminalizes a run never fires for it. Deliberately parked
		# `waiting_capacity` runs are NOT candidates — they have their own bounded
		# resume cron (`resume_waiting_capacity_runs`, above).
		"jarvis.chat.macros.reap_stale_macro_runs",
		# Skill "Approve & run" backstop (design §3.4): clear a STRANDED skill_autorun
		# flag — an approved skill run whose worker died mid-run, so no terminal clear
		# fired and its sliding timestamp froze. A skill chat has no Jarvis Macro Run row
		# to key on (that is what reap_stale_macro_runs sweeps), so this scans the
		# conversation flag directly, past the sliding TTL, with the same no-live-turn +
		# no-pending-card discriminators the gate and on_terminal_turn use. Cheap no-op
		# (one indexed flag scan) when nothing is stranded.
		"jarvis.chat.session_lifecycle.reap_stranded_skill_autorun",
		# Request-scoped "confirm all" backstop (design Layer B): clear a STRANDED
		# request_autorun flag - a "confirm all" run whose worker died mid-request, so no
		# reset fired and its sliding timestamp froze. Same shape as the skill reaper (a
		# conversation-flag scan past the sliding TTL, with the no-live-turn + no-pending-
		# card discriminators). Cheap no-op (one indexed flag scan) when nothing is stranded.
		"jarvis.chat.session_lifecycle.reap_stranded_request_autorun",
		# Action-card DELIVERY health (AC-detect / plan-check B-8): the invisible-
		# submit-card bug slipped through because nothing measured whether a minted
		# card reached the screen. This tick gauges open cards + STRANDED pending
		# action-rows (a card minted but never resolved, dead token) over a rolling
		# window, logs both to the greppable latency channel, and alerts past a
		# threshold. Read-only (never flips a row); cheap (one bounded scan + peeks).
		"jarvis.chat.session_lifecycle.reconcile_action_cards",
		# A8 backstop: fail agent runs stuck `running` past the max duration and
		# tear down their orphaned per-run session bearers (a crashed delegate
		# would otherwise leave a live session credential forever).
		"jarvis.chat.agent_scheduler.reap_stale_agent_runs",
		# Recovery-completeness batch: spike alarm if the 24h recovered-turn
		# rate is high enough to suggest a sick gateway (deduped to roughly
		# once a day inside the function).
		"jarvis.chat.turn_recovery.recovery_rate_watch",
		# Alert on media block format drift or a spike in session refusals.
		"jarvis.chat.generated_media.media_refusal_watch",
		# Plan-05 D2 (review P0-04): revoke + erase expired, unsaved pending OAuth
		# captures so an abandoned chat-subscription sign-in never leaves a live
		# provider token at rest. Retries transient revoke failures under a bounded
		# attempt ceiling, then alerts.
		"jarvis.oauth.pending_capture.sweep_expired",
	],
	# Long queue: rolls the user-activity summary's closed days into Jarvis Activity Daily
	# (one grouped pass per day, up to a 240 s budget). Frappe's "Hourly Long" frequency
	# (0 * * * *) enqueues on the long queue (scheduled_job_type.get_queue_name).
	"hourly_long": [
		"jarvis.activity_rollup.rollup_days",
		"jarvis.chat.file_owner_fix.sweep",  # Remove in the chat File owner fix sunset release (OD-DF-7).
	],
	"daily": [
		# WhatsApp: delete incoming messages older than the retention days.
		"jarvis.whatsapp.inbound.purge_old",
		"jarvis.onboarding.scheduled_sync_connection",
		# Settled chat turns and their effects older than keep_finished_turns_days (default
		# 30), only when no reader can still need them; see jarvis.chat.turn_retention.
		"jarvis.chat.turn_retention.purge_old_turns",
		# Jarvis Pending Action purge (D3): settled terminal rows older than 7 days,
		# in committed batches; never Pending/Executing or a held row still resuming.
		"jarvis.chat.pending_actions.purge",
		# Write ledger (tool_write_ledger): rows older than 7 days. A poll only ever asks
		# about a call from the last few minutes.
		"jarvis.chat.tool_write_ledger.purge",
		# C2 (2026-06-16 review): nudge operators when the bench's
		# agent_token is approaching or past its configured max age.
		# Daily is plenty - the warning window is 7 days.
		"jarvis.oauth.cron.check_agent_token_age",
		# Daily voice-note sweep: mine New voice notes into learned-pattern
		# candidates + wiki updates (self-gating; see jarvis/learning/voice_facts.py).
		"jarvis.learning.voice_facts.process_daily",
		# Skills-area rework (DESIGN.md section 3): daily backstops for the
		# Personalise question bank. materialize_questions_daily mints questions
		# for Proposed learned-pattern findings that missed the immediate
		# lifecycle hook (per-user daily cap + dedupe; currently off, see
		# questions.LEARNING_QUESTIONS_SHOWN); materialize_rule_questions
		# fans admin-authored question rules out to in-scope users (uncapped).
		"jarvis.learning.questions.materialize_questions_daily",
		"jarvis.learning.questions.materialize_rule_questions",
		# Daily chat habit mining: collect presentation habits (report format,
		# answer length...) from recent chats as preference suggestions, offered
		# later as an in-chat card (self-gating; see jarvis/learning/chat_mining.py).
		"jarvis.learning.chat_mining.process_daily",
		# Settle in-chat preference cards left unanswered for a day.
		"jarvis.learning.preference_suggest.daily_housekeeping",
		# Close Behavioural Learning fills whose card was never confirmed.
		"jarvis.learning.draft_fills.daily_housekeeping",
		# Daily push of the User/Role/Org wiki-utilization graph to admin (the
		# DB-only scope/role tiers; admin overlays telemetry activity). Not on
		# every wiki save — too chatty for an analytics view.
		"jarvis.chat.wiki_graph.sync",
		# Daily append of org-wide graph totals to Jarvis Wiki Graph History (one
		# row/day) — the measured Knowledge-Evolution series for the Evolution tab.
		"jarvis.chat.wiki_graph.record_history_snapshot",
		# Architecture A (fleet usage spec §3/§5): best-effort daily push of the
		# bench's month-to-date per-user + per-model usage rollup to admin. Self-
		# gating (skips unconfigured / not-onboarded); never raises.
		"jarvis.chat.usage_push.push_usage_rollup",
		# JF-016 hygiene: revocation only flips `enabled`, so the mobile-device
		# table is append-only without this. Deletes DISABLED rows past the
		# 90-day retention window; live credentials are never touched.
		"jarvis.mobile.device_auth.prune_revoked_devices",
		# Errors hygiene: delete Jarvis Client Error rows already forwarded to
		# admin past the retention window (the durable record lives in the admin's
		# Jarvis Tenant Error). Keeps the local buffer small.
		"jarvis.error_push.prune_pushed_client_errors",
		# Feedback outbox hygiene (admin-v2#715 F17): delivered rows after 7 days,
		# undelivered after 30, then the oldest above a 5000-row ceiling. Admin
		# holds the durable copy of everything delivered.
		"jarvis.chat.feedback_outbox.prune",
		# Usage-dashboard Part A (task U1): Jarvis Turn Usage is an append-only
		# per-turn accounting row written on every completed turn (see
		# jarvis.chat.usage.record_turn_usage); without a sweep it grows
		# forever. 90-day retention, same shape as the two prune jobs above.
		"jarvis.chat.usage.prune_turn_usage",
		# Role-profile-config bench pull (task BJ1): daily pull of the
		# admin-owned skill-set/mapping/tool-tier config + the admin-decided
		# enabled flag, cached and mirrored onto Jarvis Settings. Kept
		# adjacent to the push entry below by convention only - ordering
		# between the two does not matter for correctness, since a
		# version-changing pull triggers its own forced re-push inline.
		"jarvis.chat.role_profiles.sync_role_profile_config",
		# Role-profile agents reconcile backstop: the User.on_update hook
		# enqueues a resync on every role change, but a debounced job can be
		# dropped (Redis down, a worker restart mid-run). Daily catches the
		# drift; short-circuits to a no-op push when the computed profile
		# set already matches what admin last received.
		"jarvis.chat.role_profiles.sync_role_profiles",
		# MCP connectors caching (spec 2026-07-28): re-list tools daily for every
		# enabled, previously-passed connector so a cache goes stale in the background
		# rather than mid-chat. Each row runs under its own credential context; see
		# jarvis.connectors.refresh.reprobe_all.
		"jarvis.connectors.refresh.reprobe_all",
	],
	"weekly": [
		# Wiki v2 health check: deterministic lint over Active pages
		# (contradictions, staleness, orphans, near-duplicate titles);
		# summary lands on the Jarvis Settings RO fields. Swallows errors.
		"jarvis.learning.wiki_lint.scheduled_lint",
	],
}

# ---------------------------------------------------------------------------
# Per-device mobile credentials (JF-016)
# ---------------------------------------------------------------------------
# The Jarvis mobile app authenticates with a REVOCABLE per-device token
# (`Authorization: token jmd:<token_id>:<secret>`) instead of the user's
# account-wide Frappe api_key/api_secret. Core's api-key parser declines a
# three-segment token, so this hook — which Frappe runs right after it — is
# what resolves the token to a user. Cheap for every other request: one header
# read plus a prefix test. See jarvis/mobile/device_auth.py.
auth_hooks = ["jarvis.mobile.device_auth.authenticate_device_token"]

# Python type annotations on whitelisted endpoints
# ------------------------------------------------
# Auto-update controller files with type annotations + require all
# whitelisted methods to be type-annotated. Both are required by the
# Sprint-1 type-safety pass on the customer-facing endpoints.
export_python_type_annotations = True
require_type_annotated_api_methods = True

# ---------------------------------------------------------------------------
# Schema-cache invalidation
# ---------------------------------------------------------------------------
# get_schema caches each DocType's schema in Redis with a short TTL. Bust that
# cache the moment a schema-defining doc changes, so the agent never builds a
# write off a stale field list inside the TTL window (a Custom Field added via
# Customize Form must show up immediately, not 5 minutes later). Client Script is
# included because get_schema's `actions` hint is scraped from the DocType's form
# JS, which includes enabled Form Client Scripts - a newly-added button must
# surface without waiting out the TTL.
_CLEAR_SCHEMA_CACHE = "jarvis.tools.get_schema.clear_schema_cache"
# The customizations clause counts the same schema doctypes, so it rides
# the same events (Frappe runs every handler in a list value).
_CLEAR_CUSTOMIZATIONS_CLAUSE = "jarvis.chat.customizations_clause.clear_clause_cache"
doc_events = {
	dt: {
		"on_update": [_CLEAR_SCHEMA_CACHE, _CLEAR_CUSTOMIZATIONS_CLAUSE],
		"on_trash": [_CLEAR_SCHEMA_CACHE, _CLEAR_CUSTOMIZATIONS_CLAUSE],
	}
	for dt in ("DocType", "Custom Field", "Property Setter", "Workflow", "Client Script")
}

# Error capture (jarvis.api_errors): name the jarvis caller on an Error Log row
# written without a traceback, and buffer a jarvis API call that answered 4xx
# (Frappe writes no Error Log row for those). Both are no-ops for anything that
# isn't jarvis, and neither ever raises.
doc_events["Error Log"] = {"before_insert": "jarvis.api_errors.tag_error_log_origin"}
after_request = ["jarvis.api_errors.capture_failed_request"]

# Generic RPCs must use the same source gate as dedicated LCV tools. The
# handler is a no-op outside the scoped tool call, including ordinary Desk.
doc_events["Landed Cost Voucher"] = {
	"before_validate": "jarvis.tools._lcv_tool_writes.guard_tool_document",
	"before_submit": "jarvis.tools._lcv_tool_writes.guard_tool_document",
}

# User-activity report, direct SPA/PWA actions (jarvis.activity_actions). The pair is one
# feature: before_request snapshots the method name and the ORIGINAL form_dict (because
# frappe.set_user, which jarvis._session.impersonate calls on entry and exit, REPLACES
# local.form_dict, so after_request alone would lose `cmd` and the id parameter);
# record_request then writes the event. Appended AFTER capture_failed_request, which rolls
# back and commits its own row; both never raise.
before_request = ["jarvis.activity_actions.capture_request"]
after_request.append("jarvis.activity_actions.record_request")
after_request.append("jarvis.payment_calendar.v2.http.after_request")

# Org-scope wiki pages are mirrored as markdown into the tenant container
# workspace; every page write/delete enqueues a debounced mirror sync (the
# handler filters to Org scope itself and no-ops when the tenant is
# unreachable — it never raises into the save path).
_WIKI_MIRROR_SYNC = "jarvis.chat.wiki_mirror.on_wiki_page_change"
doc_events["Jarvis Wiki Page"] = {
	"after_insert": _WIKI_MIRROR_SYNC,
	"on_update": _WIKI_MIRROR_SYNC,
	"on_trash": _WIKI_MIRROR_SYNC,
}

# Skills-area rework (DESIGN.md section 3): an active Personalise question rule
# (re)materializes its questions to in-scope users on save, in addition to the
# daily sweep. The handler enqueues a deduped after-commit job (never blocks the
# save, inactive rules no-op).
doc_events["Jarvis Personalise Question Rule"] = {
	"on_update": "jarvis.learning.questions.on_rule_update",
}

# Role-profile agents (spec 2026-08-16-role-profile-agents): a role change on
# a User may change which role-based agent profile they resolve to, so
# debounce-enqueue a resync on every save. Thin and self-suppressing (never
# raises, never sprays RQ jobs under tests): see
# jarvis.chat.role_profiles.on_user_update / enqueue_sync.
doc_events["User"] = {
	"on_update": [
		"jarvis.chat.role_profiles.on_user_update",
		"jarvis.chat.sharing.on_user_update",
		"jarvis.chat.approval_reviewers.on_user_update",
		"jarvis.payment_calendar.lifecycle.on_user_update",
		"jarvis.notifications.events.on_user_change",
	],
	"on_trash": [
		"jarvis.chat.sharing.on_user_trash",
		"jarvis.chat.approval_reviewers.on_user_update",
		"jarvis.payment_calendar.lifecycle.on_user_trash",
		"jarvis.mobile.push.on_user_trash",
		"jarvis.whatsapp.senders.on_user_trash",
		"jarvis.notifications.events.on_user_change",
	],
}

doc_events["Contact"] = {
	"validate": "jarvis.whatsapp.consent.guard_contact",
}

doc_events["Jarvis Approval Request"] = {
	# Approval Board notices (#3226); on_update fires on insert too.
	"on_update": "jarvis.notifications.events.on_approval_change",
	"on_trash": [
		"jarvis.chat.approval_reviewers.on_approval_trash",
		"jarvis.notifications.events.on_approval_change",
	],
}

doc_events["User Permission"] = {
	"on_update": "jarvis.payment_calendar.lifecycle.on_permission_change",
	"on_trash": "jarvis.payment_calendar.lifecycle.on_permission_change",
}

# Phase-0 admission (chat concurrency, WP-0): a deleted conversation must not
# leave orphaned Jarvis Chat Turn rows behind (they would linger as ghost queued/
# dispatching rows in the admission shard). Cascade-delete them on trash.
doc_events["Jarvis Conversation"] = {
	"on_update": "jarvis.chat.sharing.on_conversation_update",
	"on_trash": [
		"jarvis.chat.collaboration_lifecycle.on_conversation_trash",
		# Drop preference evidence and card anchors that point at the chat, or
		# every later save of those suggestions fails the link check.
		"jarvis.learning.preference_suggest.on_conversation_trash",
		"jarvis.chat.admission.on_conversation_trash",
		"jarvis.whatsapp.assistant.chat.on_trash",
		# Slice B: delete the conversation's Jarvis Import Announcement rows so the
		# Link never blocks deletion (LinkExistsError) or orphans the poll.
		"jarvis.chat.import_announce.on_conversation_trash",
		"jarvis.tools._export.jobs.on_conversation_trash",
		# Pending actions: cancel + delete its chat cards (never an Executing one) and
		# drop it from held rows' waiters.
		"jarvis.chat.pending_actions.on_conversation_trash",
		"jarvis.chat.sharing.on_conversation_trash",
	],
}

# A saved report's background export waits for Frappe's prepared copy; the moment
# the run saves its Completed (or Error) state, the export dispatcher is woken so the
# file follows within seconds rather than at the next five-minute reap (#2102).
#
# A macro run parked while its step's report generates is woken by the same event, by a
# handler of its own: neither can fail the other or the save. The */5 cron
# (`resume_report_waits`) is the guarantee; this is the speed.
doc_events["Prepared Report"] = {
	"on_update": [
		"jarvis.tools._export.jobs.on_prepared_report_update",
		"jarvis.chat.macro_report_wait.on_prepared_report_update",
	],
}

# Holiday touches: a change to the data an occasion is read from rotates the
# cache generation once it is COMMITTED (never on a rollback). The handler only queues the
# rotation on frappe.db.after_commit (once per transaction, and for an Employee or a Company
# only when a field an occasion depends on changed) and never raises into the save. Holiday List Assignment
# exists on HRMS 16 only; on a site without it the entry is inert. setdefault + append so
# another app's or this file's handlers on the same doctype are kept.
_HOLIDAY_ROTATE = "jarvis.holiday_touch.cache.rotate_after_commit"
for _holiday_dt, _holiday_events in (
	("Holiday List", ("on_update", "on_trash")),
	("Holiday List Assignment", ("on_submit", "on_cancel")),
	("Company", ("on_update",)),
	("Employee", ("on_update", "on_trash")),
):
	for _holiday_event in _holiday_events:
		_holiday_handlers = doc_events.setdefault(_holiday_dt, {}).setdefault(_holiday_event, [])
		if isinstance(_holiday_handlers, str):
			_holiday_handlers = doc_events[_holiday_dt][_holiday_event] = [_holiday_handlers]
		_holiday_handlers.append(_HOLIDAY_ROTATE)

# Behavioural Learning draft fills: when Jarvis creates a document from a confirmed
# card or draft, compare it with the values it auto-filled (kept or changed; a
# change may silently forget the pattern). Every doctype ("*"): naming series fills
# any doctype. The handler returns at once unless Jarvis made the document.
# setdefault + append, like above.
_fill_handlers = doc_events.setdefault("*", {}).setdefault("after_insert", [])
if isinstance(_fill_handlers, str):
	_fill_handlers = doc_events["*"]["after_insert"] = [_fill_handlers]
_fill_handlers.append("jarvis.learning.draft_fills.on_document_created")

# A pending action never blocks deleting the conversation it points at; the
# on_trash hook above cleans it up instead.
# A skill promotion request never blocks deleting the skill it names, for its owner
# or an admin (jarvis-admin-v2#720, D3). Its ``skill`` Link may then dangle: that is
# expected, and the request's ``skill_name`` and content snapshots are the history.
# The decide path already tolerates a deleted skill (a reject goes through, an
# approve is refused). The hook is keyed on the doctype that HOLDS the Link, so a
# Role or User a request names is not blocked by it either.
ignore_links_on_delete = [
	# A retired binding is immutable audit; its delete hook first removes auth.
	"Jarvis Chat Binding",
	"Jarvis Pending Action",
	"Jarvis Skill Promotion Request",
	"Jarvis Conversation Share",
	# An intake log row links its draft, source file and approval request. It is history
	# reaped after 90 days, so it must never block deleting what it points at; every
	# reader (File Box, worker, review) tolerates the dangling link.
	"Jarvis Trigger Activity",
	# User-activity trail (plan D12): a deleted user's events stay until the 90-day
	# expiry instead of blocking the delete. `actor_name` keeps them attributable.
	"Jarvis Activity Event",
	"Jarvis Activity Daily",
	# A pattern-fill use row links the document it was saved as and the user. It is history
	# reaped after 90 days, so it must never block deleting either.
	"Jarvis Pattern Use",
	# A write-ledger row (tool_write_ledger) is a 7-day record of how an agent write ended;
	# it must never block deleting the chat it names.
	"Jarvis Tool Write",
	# An incoming WhatsApp message is kept only for the retention days, so it must never
	# block deleting the chat, the user or the number it names.
	"Jarvis WhatsApp Inbound",
]

# ---------------------------------------------------------------------------
# Jarvis Triggers (user-defined doc-event automations)
# ---------------------------------------------------------------------------
# One wildcard dispatcher for the eight supported events. Hot-path cost when a
# doctype has no triggers: one cached-map read + a dict lookup, no DB (see
# jarvis.triggers.engine.dispatch). Merged into any existing "*" entry so
# other wildcard handlers are preserved.
_TRIGGER_DISPATCH = "jarvis.triggers.engine.dispatch"
_star_doc_events = doc_events.setdefault("*", {})


def _merge_doc_event(events: dict, event: str, handler: str, first: bool = False) -> None:
	"""Add ``handler`` to ``events[event]`` (a doctype's doc_events dict), keeping whatever
	is already there: a missing entry, a single string or a list. ``first`` puts it in
	front, so it runs before the others."""
	existing = events.get(event)
	if existing is None:
		events[event] = [handler]
	elif isinstance(existing, str):
		events[event] = [handler, existing] if first else [existing, handler]
	elif first:
		existing.insert(0, handler)
	else:
		existing.append(handler)


for _trigger_event in (
	"validate",
	"before_submit",
	"after_insert",
	"on_update",
	"on_submit",
	"on_cancel",
	"on_trash",
	"on_update_after_submit",
):
	_merge_doc_event(_star_doc_events, _trigger_event, _TRIGGER_DISPATCH)

# Document Intake: watch File uploads (folder rules on insert, record rules when a
# file gets attached to a saved record). No-op unless an Intake rule exists.
_intake_file_events = doc_events.setdefault("File", {})
for _intake_event, _intake_handler in (
	("after_insert", "jarvis.intake.capture.on_file_insert"),
	("on_update", "jarvis.intake.capture.on_file_update"),
):
	_merge_doc_event(_intake_file_events, _intake_event, _intake_handler)
# A Record rule also captures files Frappe bound through an Attach field (a plain DB write,
# so no File save fires): after the record saves, and after Frappe's own on_update binds them.
# One cached-map lookup for a doctype no Record rule watches.
_merge_doc_event(_star_doc_events, "on_update", "jarvis.intake.capture.on_record_save")
# "On Submit" Record rules read every attachment of the record once it is submitted.
_merge_doc_event(_star_doc_events, "on_submit", "jarvis.intake.capture.on_record_submit")

# Write-risk guard (round 2, jarvis.tools._write_risk): while a Jarvis tool call
# runs, a ROOT write of a structure / sensitive document is refused unless the card
# the user confirmed named it; saves a document's own controller makes pass, as from
# Desk. A no-op outside a tool call. before_validate, not before_save: before_save
# is skipped under flags.ignore_validate (create_custom_fields, CRM Settings set it);
# before_change is what db_set fires. Merged like the trigger dispatcher above.
# The brake (an uncarded write may not delete, cancel or discard a root document)
# is merged last so it runs first.
# The workflow lock (aerele/jarvis#2506): in a tool call, a root write of a workflow
# document is judged as Desk would allow it (edit only in a state the user may edit,
# no state move, submit or modelled cancel outside a transition). before_validate
# covers save and submit; Frappe runs none for an edit after submit or a cancel, and
# skips their before_* events under flags.ignore_validate, hence the on_* backstops;
# before_change is db_set (the state field only); on_trash judges a child row only;
# before_discard / before_rename: a locked draft is not discarded, renamed or merged.
_WRITE_GUARD = "jarvis.tools._write_risk.guard_doc_event"
_WRITE_BRAKE = "jarvis.tools._write_risk.brake_doc_event"
_WORKFLOW_LOCK = "jarvis.tools._workflow_edit.guard_doc_event"
for _guard_handler, _guard_events in (
	(
		_WORKFLOW_LOCK,
		(
			"before_validate",
			"before_update_after_submit",
			"on_update_after_submit",
			"before_cancel",
			"on_cancel",
			"before_change",
			"on_trash",
			"before_discard",
			"before_rename",
		),
	),
	(_WRITE_GUARD, ("before_validate", "before_change", "before_rename", "on_trash")),
	(_WRITE_BRAKE, ("before_cancel", "before_discard", "before_change", "on_trash")),
):
	for _guard_event in _guard_events:
		_merge_doc_event(_star_doc_events, _guard_event, _guard_handler, first=True)

# Jarvis Trigger Activity is an append-only log; frappe's standard Log
# Settings clearing reaps rows older than 90 days (the controller's
# clear_old_logs mirrors core's WebhookRequestLog).
default_log_clearing_doctypes = {
	"Jarvis Trigger Activity": 90,
	# Slice B: reap TERMINAL (announced=1) import-announcement rows after 30 days.
	# The controller's clear_old_logs filters announced=1 AND modified<cutoff, so a
	# still-live (announced=0) row is never swept.
	"Jarvis Import Announcement": 30,
	# Manager-facing audit trail of agent ERP writes (one metadata-only row per
	# executed/discarded write). Append-only, so retention is the only cleanup;
	# 90 days matches the other Jarvis logs. Its clear_old_logs prunes on the
	# indexed `at` column.
	"Jarvis Agent Write": 90,
	# Admin user-activity trail (reads, exports, app actions, refusals). Metadata
	# only; its clear_old_logs prunes on the indexed `at` column. 90 days (plan D8).
	"Jarvis Activity Event": 90,
	# Its pre-aggregated per-person daily totals. clear_old_logs prunes on `day`.
	"Jarvis Activity Daily": 90,
	# MCP connector call audit log — high-churn, every call, never deduped. 90
	# days matches Jarvis Trigger Activity's retention.
	"Jarvis Connector Log": 90,
}

# Slice B fast-path: runs in the `finally` of EVERY background job on the bench (Frappe
# calls it with no surrounding try/except), so the handler MUST stay import-safe on every
# version and MUST NEVER raise - see import_announce.on_after_job. When a Data Import job
# ends it enqueues a scoped completion-classify so a finished import pings in seconds.
# LATENCY-ONLY; the `*/2` poll (scheduler_events) is the correctness guarantee and must
# never be removed even though it looks redundant once the hook is working.
after_job = ["jarvis.chat.import_announce.on_after_job"]

# ---------------------------------------------------------------------------
# Wiki page scoping (wiki v2)
# ---------------------------------------------------------------------------
# Org/Role/User visibility for Jarvis Wiki Page, enforced at the ORM: list
# queries via permission_query_conditions, per-doc access via has_permission.
# Matrix + SQL fragments live in jarvis/chat/wiki_permissions.py.
permission_query_conditions = {
	"Jarvis Wiki Page": "jarvis.chat.wiki_permissions.wiki_page_query_conditions",
}
has_permission = {
	"Jarvis Wiki Page": "jarvis.chat.wiki_permissions.has_wiki_page_permission",
}

# ---------------------------------------------------------------------------
# Chat doctype ownership scoping (security review PART 1, TASK 7)
# ---------------------------------------------------------------------------
# Row-level owner scoping for the chat doctypes at the ORM, so generic REST
# (/api/resource, frappe.client.*, reportview) and every future endpoint
# inherit it automatically instead of relying on a hand-rolled owner check in
# each whitelisted function. Conversation/Voice scope by the row owner;
# Message/Turn/Approval scope by the LINKED conversation's owner (+ DocShare for
# Approval). Matrix + SQL fragments live in jarvis/chat/chat_permissions.py.
# The doctype permission rows carry role "Jarvis User" (not "All"), so the role
# is genuinely load-bearing: revoking it denies all four via REST. Jarvis Chat
# Turn is readable only by System Manager / Jarvis Admin, and the scoping below
# limits them to turns of their OWN conversations (a turn holds the prompt and
# the reply).
permission_query_conditions.update(
	{
		"Jarvis Conversation": "jarvis.chat.chat_permissions.conversation_query_conditions",
		"Jarvis Chat Message": "jarvis.chat.chat_permissions.message_query_conditions",
		"Jarvis Chat Turn": "jarvis.chat.chat_permissions.turn_query_conditions",
		"Jarvis Chat Session": "jarvis.chat.chat_permissions.session_query_conditions",
		# A pattern mined from someone's chats stays theirs until they answer (#18).
		"Jarvis Learned Pattern": "jarvis.learning.chat_pattern_privacy.pattern_query_conditions",
		"Jarvis Approval Request": "jarvis.chat.chat_permissions.approval_query_conditions",
		"Comment": "jarvis.chat.approval_reviewers.comment_query_conditions",
		"Jarvis Approval Reviewer": "jarvis.chat.approval_reviewers.grant_query_conditions",
		# Audit copies of a private Chat question: requester-only, like the question.
		"Version": "jarvis.chat.approval_reviewers.version_query_conditions",
		"Deleted Document": "jarvis.chat.approval_reviewers.deleted_document_query_conditions",
		"Jarvis Voice Note": "jarvis.chat.chat_permissions.voice_note_query_conditions",
		# A physical count is a private observation attached to one approved plan,
		# not a stock-wide desk record. Keep the fact on the same owner/reviewer/
		# approval-share visibility boundary as that plan.
		"Jarvis Physical Count": "jarvis.chat.cycle_count_permissions.physical_count_query_conditions",
		# Frappe does not apply a parent's list condition to a direct child-table
		# query. Scope count lines through their visible count header as well.
		"Jarvis Physical Count Item": "jarvis.chat.cycle_count_permissions.physical_count_item_query_conditions",
	}
)
has_permission.update(
	{
		"Jarvis Conversation": "jarvis.chat.chat_permissions.has_conversation_permission",
		"Jarvis Chat Message": "jarvis.chat.chat_permissions.has_message_permission",
		"Jarvis Chat Turn": "jarvis.chat.chat_permissions.has_turn_permission",
		"Jarvis Chat Session": "jarvis.chat.chat_permissions.has_session_permission",
		"Jarvis Learned Pattern": "jarvis.learning.chat_pattern_privacy.has_pattern_permission",
		"Jarvis Approval Request": "jarvis.chat.chat_permissions.has_approval_permission",
		"Jarvis Approval Reviewer": "jarvis.chat.approval_reviewers.has_grant_permission",
		"Comment": "jarvis.chat.approval_reviewers.has_comment_permission",
		"Version": "jarvis.chat.approval_reviewers.has_version_permission",
		"Deleted Document": "jarvis.chat.approval_reviewers.has_deleted_document_permission",
		"Jarvis Voice Note": "jarvis.chat.chat_permissions.has_voice_note_permission",
		"Jarvis Physical Count": "jarvis.chat.cycle_count_permissions.has_physical_count_permission",
	}
)

# ---------------------------------------------------------------------------
# Skills / Personalise scoping (security review PART 2)
# ---------------------------------------------------------------------------
# TASK 13: Jarvis Custom Skill visibility (owner OR scope=Org OR scope=Role
# role-match OR shared-with) at the ORM, so the four hand-rolled read surfaces
# (generic REST, SPA list/get, plugin find/get) can never disagree. Matrix +
# SQL fragment live in jarvis/chat/skill_permissions.py (reuses the controller's
# user_can_use_skill rule).
# TASK 17: Jarvis Personalise Question scoped on the `user` field (not `owner`)
# so generic REST matches the API's user-based scoping and survives drift.
permission_query_conditions.update(
	{
		"Jarvis Custom Skill": "jarvis.chat.skill_permissions.skill_query_conditions",
		# Uploaders read their own Intake rows only; Script/LLM rows stay managers-only.
		"Jarvis Trigger Activity": "jarvis.triggers.activity_permissions.activity_query_conditions",
		"Jarvis Personalise Question": "jarvis.chat.personalise_permissions.personalise_question_query_conditions",
		# Personal preferences + in-chat suggestions: own rows only, keyed on `user`.
		"Jarvis User Preference": "jarvis.chat.preference_permissions.preference_query_conditions",
		"Jarvis Preference Suggestion": "jarvis.chat.preference_permissions.suggestion_query_conditions",
	}
)
has_permission.update(
	{
		"Jarvis Custom Skill": "jarvis.chat.skill_permissions.has_skill_permission",
		"Jarvis Trigger Activity": "jarvis.triggers.activity_permissions.has_activity_permission",
		"Jarvis Personalise Question": "jarvis.chat.personalise_permissions.has_personalise_question_permission",
		"Jarvis User Preference": "jarvis.chat.preference_permissions.has_preference_permission",
		"Jarvis Preference Suggestion": "jarvis.chat.preference_permissions.has_suggestion_permission",
	}
)

# ---------------------------------------------------------------------------
# File Box / Macros / Agents scoping (security review PART 3)
# ---------------------------------------------------------------------------
# TASK 22: File is a GLOBAL doctype. Core already registers a permissive
# permission_query_conditions["File"]; Frappe ANDs the hooks, so the Jarvis
# fragment ONLY restricts rows attached to Jarvis Conversation (owner / linked-
# conversation-owner) and Jarvis Chat Message (linked-conversation-owner only, no
# File.owner arm) and lets every non-Jarvis file (avatars, print formats, other
# doctypes' attachments) through. NO has_permission["File"] hook: the private
# download route calls core's File.has_permission directly and skips app hooks, and
# core returns True for the File's OWNER before it checks the attached document. So
# the bytes are protected by writing chat Files as the conversation owner
# (turn_handler.persist_rich_outputs), not by a hook; a second hook could only break
# the per-doc deferral.
# TASK 23/24: Jarvis Macro / Macro Run scoped by the row owner at the ORM (Run's
# owner is the macro owner by construction); the create arm of the Macro Run hook
# also blocks attaching a run to another user's macro/conversation.
# TASK 29: the four owner/installer-scoped agent doctypes (Installation, Run,
# Finding, Activity). The Listing catalog stays All-readable (no owner hook); its
# skill_bundle IP is permlevel-guarded (TASK 33) instead.
permission_query_conditions.update(
	{
		"File": "jarvis.chat.file_permissions.file_query_conditions",
		"Jarvis Macro": "jarvis.chat.macro_permissions.macro_query_conditions",
		"Jarvis Macro Run": "jarvis.chat.macro_permissions.macro_run_query_conditions",
		"Jarvis Agent Installation": "jarvis.chat.agent_permissions.installation_query_conditions",
		"Jarvis Agent Run": "jarvis.chat.agent_permissions.run_query_conditions",
		"Jarvis Agent Finding": "jarvis.chat.agent_permissions.finding_query_conditions",
		"Jarvis Agent Activity": "jarvis.chat.agent_permissions.activity_query_conditions",
		# Catalogue-visibility boundary: a non-admin never LISTS a teaser/hidden
		# agent it hasn't installed via generic REST/Desk (the SPA masks; the raw
		# row would leak the real name).
		"Jarvis Agent Listing": "jarvis.chat.agent_permissions.listing_query_conditions",
	}
)
has_permission.update(
	{
		"Jarvis Macro": "jarvis.chat.macro_permissions.has_macro_permission",
		"Jarvis Macro Run": "jarvis.chat.macro_permissions.has_macro_run_permission",
		"Jarvis Agent Installation": "jarvis.chat.agent_permissions.has_installation_permission",
		"Jarvis Agent Run": "jarvis.chat.agent_permissions.has_run_permission",
		"Jarvis Agent Finding": "jarvis.chat.agent_permissions.has_finding_permission",
		"Jarvis Agent Activity": "jarvis.chat.agent_permissions.has_activity_permission",
		# Catalogue-visibility boundary: deny a non-admin READ of a teaser/hidden
		# listing it hasn't installed (raw REST get / get_doc).
		"Jarvis Agent Listing": "jarvis.chat.agent_permissions.has_listing_permission",
	}
)

# ---------------------------------------------------------------------------
# Per-user settings / usage scoping (security review PART 4 REVISED, TASK 52)
# ---------------------------------------------------------------------------
# Jarvis User Settings (#278) was role:"All" + if_owner with no ORM hook — the
# anti-pattern Parts 1-3 eliminated. The doctype rows are now "Jarvis User"
# (role load-bearing, no portal-user reach), and this hook keys row scoping on
# the `user` field (matching the API's user-based scoping, surviving owner/user
# drift). The admin tier (SM / Jarvis Admin / Administrator) is unrestricted so
# generic REST (frappe.get_list / /api/resource) of Jarvis User Settings returns
# every row for an admin. (The admin usage board's admin_list_user_usage uses
# frappe.get_all, which hardcodes ignore_permissions=True and therefore sees all
# rows regardless of this hook — the admin bypass here matters for the
# permission-checked frappe.get_list / generic-REST surface, not for that fn.)
permission_query_conditions.update(
	{
		"Jarvis User Settings": "jarvis.chat.user_settings_permissions.user_settings_query_conditions",
	}
)
has_permission.update(
	{
		"Jarvis User Settings": "jarvis.chat.user_settings_permissions.has_user_settings_permission",
	}
)

# ---------------------------------------------------------------------------
# Jarvis Trigger scoping
# ---------------------------------------------------------------------------
# Read is org-wide for jarvis users (the doctype rows grant Jarvis User read;
# no row scoping), but write/create/delete are denied at the ORM for everyone
# below System Manager / Jarvis Admin. Jarvis Trigger Activity has no doc_events:
# its doctype perms are SM-only (plus the uploader's own Intake rows, see
# jarvis.triggers.activity_permissions) and
# jarvis.chat.triggers_api.list_activity_page serves visibility-filtered rows
# (read access on the target doc) to everyone else.
permission_query_conditions.update(
	{
		"Jarvis Trigger": "jarvis.chat.trigger_permissions.trigger_query_conditions",
	}
)
has_permission.update(
	{
		"Jarvis Trigger": "jarvis.chat.trigger_permissions.has_trigger_permission",
	}
)

# ---------------------------------------------------------------------------
# Jarvis Dashboard scoping
# ---------------------------------------------------------------------------
# The doctype rows grant Jarvis User r/w/c/d broadly; these hooks scope reads
# to the dashboard's audience (Org / Role / User / owner — blank scope is
# PRIVATE) and deny writes/deletes to everyone but the owner and the admin
# tier. The create-time scope-widening gate (plain users may not create
# Org/Role dashboards) lives in the DocType controller — "create" reaches the
# hook without a doc.
permission_query_conditions.update(
	{
		"Jarvis Dashboard": "jarvis.chat.dashboard_permissions.dashboard_query_conditions",
	}
)
has_permission.update(
	{
		"Jarvis Dashboard": "jarvis.chat.dashboard_permissions.has_dashboard_permission",
	}
)

# ---------------------------------------------------------------------------
# Jarvis Pending Action (sealed executable cards)
# ---------------------------------------------------------------------------
# No DocPerm rows and a deny-all at the ORM: no REST/Desk/tool path reads or
# writes a row (sealed args, open_key). Every read goes through whitelisted
# endpoints with explicit authz.
_PA_CONTROLLER = "jarvis.jarvis.doctype.jarvis_pending_action.jarvis_pending_action"
permission_query_conditions.update(
	{
		"Jarvis Pending Action": f"{_PA_CONTROLLER}.get_permission_query_conditions",
		"Jarvis Pending Action Waiter": f"{_PA_CONTROLLER}.get_permission_query_conditions",
	}
)

# Per-user agent memory: one row per user, and every list/report read is scoped to
# the caller's own row (the remember/recall tools additionally key on
# frappe.session.user in code). One user of a tenant can never enumerate a colleague's
# memory even via a raw ORM list.
permission_query_conditions.update(
	{
		"Jarvis User Memory": "jarvis.jarvis.doctype.jarvis_user_memory.jarvis_user_memory.get_permission_query_conditions",
	}
)
has_permission.update(
	{
		"Jarvis Pending Action": f"{_PA_CONTROLLER}.has_permission",
		"Jarvis Pending Action Waiter": f"{_PA_CONTROLLER}.has_permission",
	}
)

# ---------------------------------------------------------------------------
# llm_switch (jarvis#1425 follow-up)
# ---------------------------------------------------------------------------
# frappe.cache_manager.clear_cache()'s "everything" branch deletes every
# site-prefixed redis key except one matched (as a PREFIX) by an entry here -
# without this, any frappe.clear_cache() (e.g. pump.py's watchdog stamping a
# __default via frappe.db.set_default, which frappe.defaults._clear_cache
# turns into a full clear_cache()) wipes the active switch record mid-hold or
# mid-apply: the banner clears, the poller sees no switch, and a still-running
# handover/pool job's own finish() then hits a record that is simply gone
# (live e2e2, 2026-09-27 - the record vanished at 18:26:04 and 18:42:07,
# once before its job was ever released and once while the job was still
# running). Redis locks (jarvis._redis_lock) are unaffected: they use
# cache.lock() with a raw, unprefixed key, never this site-prefixed cache.
#
# jarvis:macro_reconcile (2026-10-03): the same wipe, every five minutes, took the
# macro reconcile check's "skip this run for an hour" and "this run was logged"
# markers with it, so a run that raised in the check was looked at and logged again
# on every tick until the stale-run sweep (about 36 Error Log rows a run). Every key
# of that module starts with ``macro_reconcile.CACHE_PREFIX``; their TTLs still apply.
#
# jarvis:macro_snapshot_unreadable: the "this run's unreadable steps snapshot was
# reported" marker (``macros._report_unreadable_snapshot``); without it a run with a
# broken snapshot queued a report job every five minutes.
#
# jarvis:heartbeat_macro_health_log_hour: the once-an-hour log marker for a fault in the
# heartbeat's scheduled-macro counts (``heartbeat._scheduled_macro_health_safe``); without
# it a persistent fault would log every five minutes.
#
# jarvis:subscription_ (2026-10-06): the pending chat-subscription signals queue
# (``subscription_health.SIGNAL_KEY``) and its log marker. Without it the same watchdog
# clear would drop a dead-sign-in signal before the next heartbeat could carry it to admin.
#
# jarvis.oauth.codex_signin (2026-10-08): the hash of pending chat-subscription sign-ins
# (``oauth.api._CACHE_KEY``: PKCE verifier, state, user binding). Without it a sign-in that
# spanned a watchdog tick failed with "Your sign-in session was lost" (unknown_nonce). The
# hash has no key TTL; each entry carries its own 10-minute expiry, and the sweep on every
# begin (``oauth.api._gc_expired_nonces``) drops expired ones, so the hash stays bounded.
#
# jarvis:mcp_oauth_state: and jarvis:mcp_oauth_signin_error: (2026-10-08): a connector
# sign-in's in-flight state and its parked callback error (``connectors.mcp_oauth_store``).
# Without them the same tick sent a sign-in back to an unknown state. Both keys keep their
# 10-minute TTL.
#
# jarvis:memory_seen: (#715 F09): the memory version each chat session was last shown
# (``tools._user_memory.SEEN_PREFIX``), the base a memory save without ``base_version`` is
# checked against. Without it every tick wiped every chat's base, and each chat's next
# save came back as a conflict it had to re-read and merge. One-week TTL.
#
# jarvis:holiday: (2026-10-28): the holiday touch's cached occasions, the placeholder
# birth-date sets, the random generation token (``jarvis:holiday:gen``) (``holiday_touch.cache``)
# and the per-kind hourly log markers (``jarvis:holiday:log_hour:<kind>``,
# ``holiday_touch.report``). Without it the pump's tick, and ERPNext's ``Employee.on_update``,
# wiped them: the cache never held, and an error logged on every tick instead of once an hour. The cache is invalidated by rotating ``gen``
# (``after_migrate`` and ``doc_events`` after commit), never by deleting keys (``delete_keys``
# is a ``KEYS`` scan); answers expire by TTL (2 h at most, 10 min for an error).
#
# jarvis:admin_oauth_grant_refused (2026-11-06): ``admin_client``'s "the admin refused the
# password grant, use api_key:api_secret for an hour" marker. Without it the watchdog tick
# wiped the marker, so on a Frappe 16.35+ control plane every */5 admin call
# (``reconcile_pending_llm_sync``) re-sent the doomed grant and logged an
# "oauth token request rejected" Error Log row every five minutes. Its one-hour TTL still applies.
#
# jarvis:activity_rollup (2026-11-13): the claim that keeps two runs of
# ``activity_rollup.rollup_days`` from interleaving (``_redis_lock.claim``). Unlike
# ``redis_lock`` it takes a SITE-prefixed key (``cache.make_key``), so a full clear would
# drop it mid-run and let a second run start on the same day. 10-minute TTL.
#
# jarvis:activity_flood: and jarvis:activity_seen: (2026-11-17, user-activity report): the
# direct-action hook's flood control (``activity_actions._flood_allows``: identical-call dedupe,
# per-person per-minute cap) and the hourly counters behind ``logging_health.app_warn``. Without
# them the watchdog's 5-minute full clear resets the dedupe window mid-flood and wipes the 24 h
# health counters, so the warning could never fire. All keys carry their own TTL (<= 26 h).
#
# jarvis:history_hint: and jarvis:history_compacted: (2026-12-07, chat history recall): what the
# one-line history hint already told a chat's session. Without them every watchdog clear would
# make the next turn repeat the line. 30-day TTL.
persistent_cache_keys = [
	# WhatsApp assistant: the give-up counter of a request, the hourly limit, a failure status that
	# came before its message id, which message carried the buttons, and the one-bell claim. A
	# full clear restarted the counter, made a rejected reply read as Sent and rang twice.
	"jarvis:whatsapp:",
	"whatsapp_waiting:",
	"jarvis:connection_heal:",  # The one-heal-a-minute latch, the no-progress backoff and the health notes.
	"jarvis:pairing_proof:",  # One-time site-proof nonces: 600 s TTL must survive watchdog clears.
	"jarvis:key_resync:",  # The 10-minute stale-key self-heal throttle must survive the 5-minute clear.
	"jarvis:pcal:",  # kept: batch-permission breaker, errlog, site day counters and srcdefs keys live under this prefix
	"jarvis:pcal_chain_stopped:",  # chain-stop markers (jobs.disabled key and maintenance mode) must survive a clear
	"jarvis:pcal2:site:export-",  # Export queue state (status, wait list, slots, user key) must survive a clear: a yielded export waits for the deploy.
	"jarvis:query:",  # Saved result IDs retain their own 24-hour TTL across cache clears.
	"jarvis:llm_switch",
	"jarvis:macro_reconcile",
	"jarvis:macro_snapshot_unreadable",
	"jarvis:heartbeat_macro_health_log_hour",
	"jarvis:subscription_",
	"jarvis.oauth.codex_signin",
	"jarvis:mcp_oauth_state:",
	"jarvis:mcp_oauth_signin_error:",
	"jarvis:memory_seen:",
	"jarvis:holiday:",
	"jarvis:session_claim:",  # Claims must outlive the 5-minute watchdog cache clear.
	"jarvis:site_copy_refused:",  # The once-a-day log latch per user must survive the 5-minute clear.
	"jarvis:foreign_session:",  # Once-a-day throttles must survive the 5-minute watchdog cache clear.
	"jarvis:admin_oauth_grant_refused",  # The password-grant refusal must hold for its hour.
	"jarvis:activity_rollup",  # The rollup's run claim (600 s TTL) must survive any full cache clear.
	"jarvis:history_hint:",  # Per-chat "already hinted this session" mark (30-day TTL).
	"jarvis:history_compacted:",  # Per-chat last hinted compaction id (30-day TTL).
	"jarvis:activity_flood:",  # App-action dedupe (5 min) and per-person cap (1 min) must survive the clear.
	"jarvis:activity_seen:",  # The 24 h app-action health counters (activity_actions) must survive it too.
	"jarvis:report_snapshot",  # Report snapshot rows, meta, index, reload lock and rate survive the 5-minute full cache clear.
]

# Incoming WhatsApp messages are private to the user their number is linked to. The rows are
# written by a background job, so they are scoped by `user`, not by owner.
_WA_INBOUND = "jarvis.jarvis.doctype.jarvis_whatsapp_inbound.jarvis_whatsapp_inbound"
permission_query_conditions["Jarvis WhatsApp Inbound"] = f"{_WA_INBOUND}.get_permission_query_conditions"
has_permission["Jarvis WhatsApp Inbound"] = f"{_WA_INBOUND}.has_permission"

# Durable background export state is owner-scoped, including direct REST reads.
permission_query_conditions["Jarvis Export Job"] = (
	"jarvis.jarvis.doctype.jarvis_export_job.jarvis_export_job.get_permission_query_conditions"
)
has_permission["Jarvis Export Job"] = (
	"jarvis.jarvis.doctype.jarvis_export_job.jarvis_export_job.has_permission"
)

# ---------------------------------------------------------------------------
# Jarvis Connector scoping (MCP connectors, P0 data model)
# ---------------------------------------------------------------------------
# The doctype rows grant Jarvis User / Jarvis Admin / System Manager r/w/c/d
# broadly (no if_owner — Shared rows must be readable by non-owners); these
# hooks scope reads to Shared-for-everyone + Personal-for-its-owner, and deny
# writes to everyone but the admin tier (Shared) or the owner (Personal —
# deliberately NOT widened to the admin tier, matching Jarvis Conversation).
# The Shared-scope create/widen gate lives in the DocType controller —
# "create" reaches has_permission without a doc.
permission_query_conditions.update(
	{
		"Jarvis Connector": "jarvis.chat.connector_permissions.connector_query_conditions",
	}
)
has_permission.update(
	{
		"Jarvis Connector": "jarvis.chat.connector_permissions.has_connector_permission",
	}
)

# Keep the seven derived Payment Calendar v2 index tables (five, plus Open Candidate and Build Summary) closed
# to direct access.
_PCAL_INDEX_DOCTYPES = (
	"Jarvis Payment Calendar Open Item",
	"Jarvis Payment Calendar Open Day",
	"Jarvis Payment Calendar Outlier Term",
	"Jarvis Payment Calendar Index State",
	"Jarvis Payment Calendar Book Month",
	"Jarvis Payment Calendar Open Candidate",
	"Jarvis Payment Calendar Build Summary",
)
for _index_doctype in _PCAL_INDEX_DOCTYPES:
	has_permission[_index_doctype] = "jarvis.permissions.deny_cache_table_permission"
	permission_query_conditions[_index_doctype] = "jarvis.permissions.deny_cache_table_query_conditions"

# Purge the index when a Company or its transactions are deleted or renamed.
_PCAL_LIFECYCLE = "jarvis.payment_calendar.lifecycle"
_merge_doc_event(doc_events.setdefault("Company", {}), "on_trash", f"{_PCAL_LIFECYCLE}.on_company_trash")
_merge_doc_event(doc_events.setdefault("Company", {}), "after_rename", f"{_PCAL_LIFECYCLE}.on_company_rename")
for _tdr_event in ("on_submit", "on_change"):
	_merge_doc_event(
		doc_events.setdefault("Transaction Deletion Record", {}),
		_tdr_event,
		f"{_PCAL_LIFECYCLE}.on_deletion_record",
	)

after_uninstall = ["jarvis.payment_calendar.duck.files.remove_all_after_uninstall"]
