"""Subscription / credits / rate-limit validation seam.

Called by jarvis.chat.api.send_message before enqueuing the agent worker.
It rejects empty users and Guest, and (design section 5) enforces the
per-user all-time token cap set via ``Jarvis User Settings``. Phase 3's
jarvis_admin app may layer real subscription gating on top by overriding
this module's contract.

Returns (True, None) on success or (False, reason: str) on rejection. The
reason is a machine code the SPA maps to a human toast: ``"usage_limit"`` for
enforcement, ``"site_is_copy"`` on a restored copy of another site,
``"subscription_suspended"`` for billing,
``"release_update_required"`` while a release rollout is blocking this
bench, and ``"maintenance"`` during an upgrade maintenance hold. Worker
health is never a gate here: RQ's worker registry can read zero
while every worker is alive (see ``jarvis.chat.pump._registry_is_stale``), and a
turn nobody picks up is owned elsewhere: under the Relay Pump by the pump's
watchdog (queue age-out; not every waiting state is bounded, see the notes in
``stale_scan``), and for a message that never got a Turn (legacy transport
included) by the orphan sweep (``stale_scan``).
"""

from __future__ import annotations

import frappe


def validate_can_send(user: str, model: str | None = None) -> tuple[bool, str | None]:
	if not user:
		return False, "no authenticated user"
	if user == "Guest":
		return False, "Guest users cannot use Jarvis chat"
	# A restored copy of another site never reaches the tenant's agent: refuse before
	# anything is persisted or enqueued (else the worker retries a connect that cannot succeed).
	if _site_is_copy():
		_note_copy_refusal(user)
		return False, "site_is_copy"
	# Aggregate all-time cap is the OUTER gate — checked first (fleet spec §7).
	if _over_total_limit(user):
		return False, "usage_limit"
	if _subscription_suspended():
		return False, "subscription_suspended"
	if _release_update_required():
		return False, "release_update_required"
	# Upgrade maintenance hold (operator- or roll-driven, resolved on the control plane).
	# Before _workspace_resetting so the "upgrading, back shortly" copy wins over the
	# generic "resetting" copy during a roll.
	if _maintenance_hold():
		return False, "maintenance"
	if _workspace_resetting():
		return False, "workspace_resetting"
	if _llm_not_configured():
		return False, "llm_not_configured"
	# Per-model cap: only when a concrete model is known. ``model`` is resolved
	# in chat.api (which knows the conversation) and passed in as a plain string,
	# so policy never imports turn_handler (no import cycle). Pool "Auto" resolves
	# to "" -> per-model gate skipped (accepted enforcement gap, spec §2).
	if model and _over_model_limit(user, model):
		return False, "usage_limit"
	return True, None


def _site_is_copy() -> bool:
	"""True only on an unambiguous pin mismatch. ``site_pin.status`` already fails
	OPEN on a read error; this guards the rest."""
	try:
		from jarvis.chat import site_pin

		return bool(site_pin.status()["blocked"])
	except Exception:
		return False


def _note_copy_refusal(user: str) -> None:
	"""One activity row per user per day: this check refuses the send before the connect
	that logs the block (``site_pin.assert_not_copy``) can run. Never raises."""
	try:
		from jarvis._cache_latch import claim_once
		from jarvis.chat import site_pin

		latch = f"jarvis:site_copy_refused:{user}"
		if claim_once(latch, 24 * 3600) and not site_pin.log_refusal(
			"Message refused: this site is a copy", "site_is_copy", actor=user
		):
			frappe.cache().delete_value(latch)  # nothing was written: the next message tries again
	except Exception:
		frappe.logger("jarvis.policy").warning("could not log a site-copy refusal", exc_info=True)


def _release_update_required() -> bool:
	"""True while a published release notice applies to this bench.

	The full-page gate only latches at boot, so without this an already-open tab
	chats straight through a rollout. Reads the locally mirrored notice (no admin
	round-trip) and reuses boot_payload's self-clear, so the send gate and the UI
	gate can never disagree. Fails OPEN."""
	try:
		from jarvis import release_notice

		return bool(release_notice.boot_payload().get("active"))
	except Exception:
		frappe.log_error(
			title="jarvis policy: release-notice check failed (allowing send)",
			message=frappe.get_traceback(),
		)
		return False


def _maintenance_hold() -> bool:
	"""True while an upgrade maintenance hold applies to this bench (operator- or
	roll-driven, resolved on the control plane, mirrored locally). Reads the local
	mirror (no admin round-trip) so the send gate and the UI banner agree. Fails OPEN."""
	try:
		from jarvis import maintenance_notice

		return bool(maintenance_notice.boot_payload().get("active"))
	except Exception:
		# See _workspace_resetting: don't let a logging failure defeat fail-open.
		try:
			frappe.log_error(
				title="jarvis policy: maintenance-hold check failed (allowing send)",
				message=frappe.get_traceback(),
			)
		except Exception:
			pass
		return False


def _workspace_resetting() -> bool:
	"""True while a self-serve workspace reset is rebuilding the container
	(transport cleared + resetting marker set). Without this a send throws a raw
	"agent is not configured" instead of a gated state. Fails OPEN."""
	try:
		from jarvis.onboarding import _RESETTING_STATUS

		s = frappe.get_single("Jarvis Settings")
		return not s.get("agent_url") and (s.get("last_sync_status") or "").startswith(_RESETTING_STATUS)
	except Exception:
		# See _over_model_limit: don't let a logging failure defeat fail-open.
		try:
			frappe.log_error(
				title="jarvis policy: workspace-reset check failed (allowing send)",
				message=frappe.get_traceback(),
			)
		except Exception:
			pass
		return False


def _llm_not_configured() -> bool:
	"""True when NO LLM connection is configured at all (never set up, or revoked
	via the workspace-reset "disconnect AI model connections" option). Mirrors
	account.is_ready_for_chat's local llm_credentials branch — without this gate a
	send queues against the container's stub key and hangs instead of telling the
	customer to connect a model. Fails OPEN.

	Skipped under test unless a test opts in via
	``frappe.flags.test_llm_configured_gate``: the CI site has no LLM configured,
	so this gate would otherwise reject every chat test's send."""
	try:
		if frappe.flags.in_test and not frappe.flags.test_llm_configured_gate:
			return False
		s = frappe.get_single("Jarvis Settings")
		if s.get("proxy_active"):
			return False  # a pool is configured; pool health is admin's concern
		mode = (s.get("llm_auth_mode") or "api_key").strip() or "api_key"
		if mode == "subscription":
			# Unified models[]-table subscription on the DIRECT leg (jarvis#715):
			# the credential lives in models[], not the flat oauth fields.
			# llm_oauth_connected_at belongs to the legacy flat-field flow and is
			# unconditionally cleared by save_llm_pool on every models[]-table
			# save, so gating on it here would block every send on a
			# fully-working direct-leg subscription tenant.
			#
			# Checks the row is ENABLED, subscription-typed, AND has a connected
			# account - not merely that the table is non-empty (jarvis#755
			# review): a bare-presence check let a send queue against a container
			# with no credential yet (mid-connect, before the OAuth handshake
			# lands) and hang. Shared with account.is_ready_for_chat's parallel
			# check and reconcile_pending_llm_sync's direct_leg_configured.
			from jarvis.jarvis.pool_serialize import has_configured_subscription_model

			return not has_configured_subscription_model(s)
		if mode == "oauth":
			return not s.get("llm_oauth_connected_at")
		key = s.get_password("llm_api_key", raise_exception=False) or ""
		provider = (s.get("llm_provider") or "").strip()
		model = (s.get("llm_model") or "").strip()
		return not (key and provider and model)
	except Exception:
		# See _over_model_limit: don't let a logging failure defeat fail-open.
		try:
			frappe.log_error(
				title="jarvis policy: llm-configured check failed (allowing send)",
				message=frappe.get_traceback(),
			)
		except Exception:
			pass
		return False


def _subscription_suspended() -> bool:
	"""True iff admin reports the subscription no longer entitles chat. Reuses
	_admin_chat_gate's cache; fails OPEN (a control-plane hiccup must never block
	a paying customer)."""
	try:
		from jarvis.account import _admin_chat_gate

		return _admin_chat_gate().get("reason") == "subscription_suspended"
	except Exception:
		frappe.log_error(
			title="jarvis policy: entitlement check failed (allowing send)",
			message=frappe.get_traceback(),
		)
		return False


def _over_model_limit(user: str, model: str) -> bool:
	"""True iff ``user`` has a positive per-model cap for ``model`` this month and
	this month's per-model usage has reached it. Rollover-aware: the lookup is
	scoped to the current month_key, so a stale row reads as no cap. Fails open on
	any error — an accounting lookup bug must never block a legitimate send (G2).

	SUMs across all matching rows rather than reading one via
	``frappe.db.get_value`` — a write-side race in
	``jarvis.chat.usage._upsert_model_usage`` (closed by an atomic upsert +
	unique index, but pre-existing duplicates or any future anomaly must
	still be tolerated here) could otherwise leave two child rows for the
	same (user, model, month); reading one arbitrary row could silently
	under-count usage and let a per-model cap be exceeded."""
	try:
		if not model:
			return False
		from jarvis.chat.usage import (
			MODEL_USAGE,
			MODEL_USAGE_FIELD,
			current_month_key,
		)

		row = frappe.db.sql(
			"""
			SELECT MAX(monthly_token_limit) AS limit_,
				   SUM(month_input_tokens) AS in_,
				   SUM(month_output_tokens) AS out_
			FROM `tabJarvis User Model Usage`
			WHERE parent = %(user)s AND parenttype = %(ptype)s
			  AND parentfield = %(pfield)s AND model = %(model)s
			  AND month_key = %(month)s
			""",
			{
				"user": user,
				"ptype": "Jarvis User Settings",
				"pfield": MODEL_USAGE_FIELD,
				"model": model,
				"month": current_month_key(),
			},
			as_dict=True,
		)
		# MAX()/SUM() over zero matching rows returns one row of NULLs, not an
		# empty result set — a NULL limit means "no row" (no cap).
		if not row or row[0].limit_ is None:
			return False
		limit = int(row[0].limit_ or 0)
		if limit <= 0:
			return False
		used = int(row[0].in_ or 0) + int(row[0].out_ or 0)
		return used >= limit
	except Exception:
		# The logging call itself touches the DB (Error Log controller
		# resolution) - if the triggering failure is DB-wide, log_error can
		# raise too. Never let a logging failure defeat fail-open (G2).
		try:
			frappe.log_error(
				title="jarvis usage: per-model limit check failed (allowing send)",
				message=frappe.get_traceback(),
			)
		except Exception:
			pass
		return False


def _over_total_limit(user: str) -> bool:
	"""True iff ``user`` has a positive token cap and the usage it applies to has
	reached it: ``total_tokens`` since the last admin reset for an All-time
	``limit_period``, else the current day/week/month window (``period_tokens``,
	read as 0 when its key is stale - the window restarts on the next send).
	Dependency-light: one ``db.get_value`` on the settings row, no lazy create (a
	missing row = no limit). Fails open on any error — an accounting lookup bug
	must never block a legitimate send.

	NOTE: the field is still named ``monthly_token_limit`` (kept to avoid a
	migration for ~15 existing references / the wire contract); the period it
	covers is ``limit_period``."""
	try:
		row = _cap_row(user)
		if not row:
			return False
		limit = int(row.monthly_token_limit or 0)
		if limit <= 0:
			return False
		return _tokens_counted_against_cap(row) >= limit
	except Exception:
		# See _over_model_limit: don't let a logging failure defeat fail-open.
		try:
			frappe.log_error(
				title="jarvis usage: limit check failed (allowing send)",
				message=frappe.get_traceback(),
			)
		except Exception:
			pass
		return False


def blocking_limit_period(user: str) -> str | None:
	"""The day/week/month window whose cap is refusing ``user``'s sends, or
	None: no cap, cap not reached, or an All-time cap. One settings read; the
	send-rejection envelope uses it so the toast can name the reset without
	re-running the gate. Never raises (a rejection must still go out)."""
	try:
		row = _cap_row(user)
		if not row:
			return None
		limit = int(row.monthly_token_limit or 0)
		if limit <= 0 or _tokens_counted_against_cap(row) < limit:
			return None
		period = row.limit_period or _all_time()
		return None if period == _all_time() else period
	except Exception:
		return None


def _cap_row(user: str):
	"""The settings columns the cap reads. The window columns are added only
	once they exist (see usage.period_select_fields)."""
	from jarvis.chat.usage import period_select_fields

	return frappe.db.get_value(
		"Jarvis User Settings",
		{"user": user},
		["monthly_token_limit", "total_tokens", *period_select_fields()],
		as_dict=True,
	)


def _tokens_counted_against_cap(row) -> int:
	from jarvis.chat.usage import all_time_tokens_counted, period_tokens_effective

	if (row.limit_period or _all_time()) == _all_time():
		return all_time_tokens_counted(row.total_tokens, row.total_tokens_at_reset)
	return period_tokens_effective(row.limit_period, row.period_key, row.period_tokens)


def _all_time() -> str:
	from jarvis.chat.usage import LIMIT_PERIOD_ALL_TIME

	return LIMIT_PERIOD_ALL_TIME
