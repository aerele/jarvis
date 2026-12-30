"""Whitelisted API for per-user chat settings, usage, and tenant-admin
management (design section 4).

House response shapes: ``{"ok": True, "data": ...}`` on success,
``{"ok": False, "reason": ...}`` on a soft failure. Every method is fully
type-annotated because ``hooks.py`` sets ``require_type_annotated_api_methods``.

Owner methods (``get_my_settings`` / ``update_my_settings``) are gated by
``require_jarvis_access`` and only ever touch the caller's own row. Admin
methods are gated by ``require_jarvis_admin`` (System Manager, Jarvis Admin,
or Administrator) and re-check server-side — the SPA's ``is_jarvis_admin``
boot flag is UX only.
"""

from __future__ import annotations

import json

import frappe
from frappe.utils import cint, sbool

from jarvis.chat import agent_session_pool, txn, usage
from jarvis.exceptions import AgentUnreachableError
from jarvis.notifications import trigger as notices
from jarvis.permissions import require_jarvis_access, require_jarvis_admin

# NOTE: `from __future__ import annotations` above turns every annotation in this
# module into a STRING, and frappe's transform_parameter_types skips string
# annotations - so the whitelist arg-type gate does NOT coerce or validate inputs
# here. Each endpoint must defensively coerce its own string args through _s()
# below; never rely on the declared parameter types for runtime safety.
USER_SETTINGS = "Jarvis User Settings"
# Which Approval Board notices this person wants (jarvis.notifications.sources).
_NOTICE_FIELDS = ("notify_my_chats", "notify_my_documents", "notify_reviews", "notify_manager_items")


def _s(x) -> str:
	"""Coerce a whitelisted string arg to trimmed text. The runtime type gate is
	off in this module (see the NOTE above), so a hostile list/dict must be forced
	to text before it reaches .strip() or a filter-shaped db call."""
	return str(x or "").strip()


def _month_tokens_effective(usage_month: str | None, month_tokens) -> int:
	"""Current-month token usage respecting rollover: a stale ``usage_month``
	(a prior month) reads as 0 used this month."""
	if usage_month != usage.current_month_key():
		return 0
	return int(month_tokens or 0)


def _period_fields(r) -> dict:
	"""The cap's window as the panes read it: which period, and the tokens used
	in the CURRENT window (0 for All time or a stale key), plus the lifetime total at
	the last reset, which an All time cap counts from. ``r`` is a settings
	doc or a get_value/get_all row; getattr keeps the migrate window (columns
	not yet on the meta) from 500ing the read paths."""
	period = getattr(r, "limit_period", None) or usage.LIMIT_PERIOD_ALL_TIME
	return {
		"limit_period": period,
		"period_tokens": usage.period_tokens_effective(
			period, getattr(r, "period_key", None), getattr(r, "period_tokens", 0)
		),
		usage.RESET_FIELD: cint(getattr(r, usage.RESET_FIELD, 0)),
	}


def _per_model_row_dict(r) -> dict:
	"""Shared row-shaping for a single ``Jarvis User Model Usage`` record (used
	by both the single-user and batched-admin paths, so the two never drift on
	the payload shape)."""
	mi = int(r.month_input_tokens or 0)
	mo = int(r.month_output_tokens or 0)
	return {
		"model": r.model,
		"month_input_tokens": mi,
		"month_output_tokens": mo,
		"month_tokens": mi + mo,
		"monthly_token_limit": int(r.monthly_token_limit or 0),
	}


def _per_model_rows_by_user(users: list[str]) -> dict[str, list[dict]]:
	"""Current-month per-model usage + caps for every user in ``users``, in ONE
	query (``parent IN (...)``), bucketed in Python — the admin listing's
	batched counterpart to ``_per_model_rows`` (which stays single-query-per-
	user for the single-user settings/measured-usage paths). Empty dict when
	``users`` is empty; a user with no rows simply gets an empty list, same as
	``_per_model_rows`` would return for them."""
	if not users:
		return {}
	rows = frappe.get_all(
		usage.MODEL_USAGE,
		filters={
			"parent": ["in", users],
			"parenttype": USER_SETTINGS,
			"parentfield": usage.MODEL_USAGE_FIELD,
			"month_key": usage.current_month_key(),
		},
		fields=["parent", "model", "month_input_tokens", "month_output_tokens", "monthly_token_limit"],
		order_by="month_input_tokens desc",
	)
	out: dict[str, list[dict]] = {u: [] for u in users}
	for r in rows:
		out.setdefault(r.parent, []).append(_per_model_row_dict(r))
	return out


def _per_model_rows(user: str) -> list[dict]:
	"""Current-month per-model usage + caps for ``user`` (fleet spec §7). Empty
	list when no rows. Ordered by usage descending for a stable UI."""
	rows = frappe.get_all(
		usage.MODEL_USAGE,
		filters={
			"parent": user,
			"parenttype": USER_SETTINGS,
			"parentfield": usage.MODEL_USAGE_FIELD,
			"month_key": usage.current_month_key(),
		},
		fields=["model", "month_input_tokens", "month_output_tokens", "monthly_token_limit"],
		order_by="month_input_tokens desc",
	)
	return [_per_model_row_dict(r) for r in rows]


def _settings_payload(doc) -> dict:
	"""Owner-facing view of a settings doc: prefs + own usage + limit."""
	return {
		"user": doc.user,
		"notify_enabled": cint(doc.notify_enabled),
		"activity_detail": cint(doc.activity_detail),
		# getattr: same migrate-window guard as preferred_persona below (#581).
		"default_auto_mode": cint(getattr(doc, "default_auto_mode", 0)),
		"auto_mode_acknowledged": cint(getattr(doc, "auto_mode_acknowledged", 0)),
		# Default 1 (ON): same migrate-window getattr guard, and a missing column reads as the
		# column default. holiday_touch_shown is deliberately NOT in this payload.
		"show_holiday_touches": cint(getattr(doc, "show_holiday_touches", 1)),
		# Suggested follow-up replies under a finished reply (jarvis.chat.suggest_replies):
		# default 1 (ON), same migrate-window getattr guard.
		"suggest_replies": cint(getattr(doc, "suggest_replies", 1)),
		# Default 1 (ON), same migrate-window getattr guard.
		**{field: cint(getattr(doc, field, 1)) for field in _NOTICE_FIELDS},
		# getattr, not a bare read: in the migrate window before preferred_persona
		# syncs onto the doc's meta, doc.preferred_persona would AttributeError and
		# 500 get_my_settings / update_my_settings. Default to Jarvis like the rest.
		"preferred_persona": getattr(doc, "preferred_persona", None) or "Jarvis",
		# "" = ask every time (the New Ticket popup's default); "Yes"/"No" = the
		# user's own permanent "don't ask again" answer, per Jarvis User Settings'
		# migrate-window guard above (getattr, not a bare read).
		"support_context_copy_pref": getattr(doc, "support_context_copy_pref", None) or "",
		"monthly_token_limit": cint(doc.monthly_token_limit),
		**_period_fields(doc),
		"usage_month": doc.usage_month,
		"month_tokens": _month_tokens_effective(doc.usage_month, doc.month_tokens),
		"month_input_tokens": _month_tokens_effective(doc.usage_month, doc.month_input_tokens),
		"month_output_tokens": _month_tokens_effective(doc.usage_month, doc.month_output_tokens),
		"total_tokens": cint(doc.total_tokens),
		"last_usage_at": doc.last_usage_at,
		"last_synced_at": doc.last_synced_at,
		"sidebar_order": getattr(doc, "sidebar_order", "") or "",
		"per_model": _per_model_rows(doc.user),
	}


@frappe.whitelist(methods=["POST"])
def get_my_settings() -> dict:
	"""Lazy-create the caller's settings row and return prefs + own usage +
	limit."""
	require_jarvis_access()
	doc = usage.get_or_create_user_settings(frappe.session.user)
	return {"ok": True, "data": _settings_payload(doc)}


@frappe.whitelist(methods=["POST"])
def update_my_settings(
	notify_enabled: int | None = None,
	activity_detail: int | None = None,
	preferred_persona: str | None = None,
	support_context_copy_pref: str | None = None,
	default_auto_mode: int | None = None,
	auto_mode_acknowledged: int | None = None,
	show_holiday_touches: int | None = None,
	suggest_replies: int | None = None,
	notify_my_chats: int | None = None,
	notify_my_documents: int | None = None,
	notify_reviews: int | None = None,
	notify_manager_items: int | None = None,
) -> dict:
	"""Update the caller's own chat preferences only. The usage limit and
	counters (permlevel 1 / read-only) are never writable here."""
	require_jarvis_access()
	doc = usage.get_or_create_user_settings(frappe.session.user)
	if notify_enabled is not None:
		doc.notify_enabled = 1 if sbool(notify_enabled) else 0
	if activity_detail is not None:
		doc.activity_detail = 1 if sbool(activity_detail) else 0
	if default_auto_mode is not None:
		doc.default_auto_mode = 1 if sbool(default_auto_mode) else 0
	if auto_mode_acknowledged is not None:
		doc.auto_mode_acknowledged = 1 if sbool(auto_mode_acknowledged) else 0
	if show_holiday_touches is not None:
		doc.show_holiday_touches = 1 if sbool(show_holiday_touches) else 0
	if suggest_replies is not None:
		doc.suggest_replies = 1 if sbool(suggest_replies) else 0
	groups = (notify_my_chats, notify_my_documents, notify_reviews, notify_manager_items)
	for field, value in zip(_NOTICE_FIELDS, groups, strict=True):
		if value is not None:
			doc.set(field, 1 if sbool(value) else 0)
	# The default pre-arms every new chat with no dialog, so it can never be on while
	# the one-time warning is unacknowledged (the app confirms before it enables it).
	if cint(getattr(doc, "default_auto_mode", 0)):
		doc.auto_mode_acknowledged = 1
	if preferred_persona is not None:
		# Blank clears back to the default; otherwise it must be a known persona
		# (this value rides the trusted [Context:] line in turn_handler).
		# _s() coerces a hostile non-string before .strip() (see the module NOTE);
		# without it a list/dict would 500 the endpoint on AttributeError.
		persona = _s(preferred_persona) or "Jarvis"
		if persona not in ("Jarvis", "Jara"):
			# Fixed-enum message that reflects NOTHING back (house style for small
			# enums): naming the valid set is clearer than echoing the bad value,
			# and reflecting nothing removes the self-XSS vector entirely.
			frappe.throw(frappe._("Persona must be Jarvis or Jara."))
		doc.preferred_persona = persona
	if support_context_copy_pref is not None:
		pref = _s(support_context_copy_pref)
		if pref not in ("", "Yes", "No"):
			frappe.throw(frappe._("Choose Yes or No for copying support context, or leave it blank."))
		doc.support_context_copy_pref = pref
	# ignore_permissions: the row is owner-scoped by construction (we loaded the
	# caller's own row), and only permlevel-0 pref fields are touched here.
	doc.save(ignore_permissions=True)
	if any(value is not None for value in groups):
		notices.user_changed(doc.user)
	return {"ok": True, "data": _settings_payload(doc)}


@frappe.whitelist(methods=["POST"])
def admin_list_user_usage() -> dict:
	"""Every enabled workspace user (plus any enabled user with settings), joined
	to usage counters (rollover-aware), limits, and last activity, sorted by spend.
	Admins only."""
	require_jarvis_admin()
	rows = frappe.get_all(
		USER_SETTINGS,
		fields=[
			"user",
			"monthly_token_limit",
			"usage_month",
			"month_tokens",
			"month_input_tokens",
			"month_output_tokens",
			"total_tokens",
			"last_usage_at",
			"last_synced_at",
			*usage.period_select_fields(),
		],
	)
	settings_by_user = {r.user: r for r in rows if r.user}

	system_users = frappe.get_all(
		"User",
		filters={"enabled": 1, "user_type": "System User", "name": ["!=", "Guest"]},
		fields=["name", "full_name"],
	)
	user_map: dict[str, str] = {u.name: u.full_name for u in system_users}

	missing_settings_users = [u for u in settings_by_user if u not in user_map]
	if missing_settings_users:
		for u in frappe.get_all(
			"User",
			filters={"name": ["in", missing_settings_users], "enabled": 1},
			fields=["name", "full_name"],
		):
			user_map[u.name] = u.full_name

	# One batched query for every listed user's current-month per-model rows,
	# bucketed in Python, instead of one _per_model_rows(user) call per row (N+1).
	per_model_by_user = _per_model_rows_by_user(list(settings_by_user.keys()))
	out = []
	for uid, full_name in user_map.items():
		r = settings_by_user.get(uid)
		if r is not None:
			month_tokens = _month_tokens_effective(r.usage_month, r.month_tokens)
			total_tokens = cint(r.total_tokens)
			entry = {
				"user": uid,
				"full_name": full_name or uid,
				"monthly_token_limit": cint(r.monthly_token_limit),
				**_period_fields(r),
				"usage_month": r.usage_month,
				"month_tokens": month_tokens,
				"month_input_tokens": _month_tokens_effective(r.usage_month, r.month_input_tokens),
				"month_output_tokens": _month_tokens_effective(r.usage_month, r.month_output_tokens),
				"total_tokens": total_tokens,
				"last_usage_at": r.last_usage_at,
				"last_synced_at": r.last_synced_at,
				"per_model": per_model_by_user.get(uid, []),
			}
		else:
			entry = {
				"user": uid,
				"full_name": full_name or uid,
				"monthly_token_limit": 0,
				"limit_period": usage.LIMIT_PERIOD_ALL_TIME,
				"period_tokens": 0,
				usage.RESET_FIELD: 0,
				"usage_month": None,
				"month_tokens": 0,
				"month_input_tokens": 0,
				"month_output_tokens": 0,
				"total_tokens": 0,
				"last_usage_at": None,
				"last_synced_at": None,
				"per_model": [],
			}
		out.append(entry)

	out.sort(
		key=lambda row: (
			-int(row.get("month_tokens") or 0),
			-int(row.get("total_tokens") or 0),
			-int(row.get("monthly_token_limit") or 0),
			str(row.get("full_name") or row.get("user") or "").lower(),
		)
	)
	return {"ok": True, "data": out}


@frappe.whitelist(methods=["POST"])
def admin_get_user_usage_report(user: str, period: str = "30d") -> dict:
	"""Complete day-by-day and model-by-model usage report for a single user.

	Strictly gated to Jarvis Admins via ``require_jarvis_admin()``. Returns
	window summary totals, per-model totals, and per-(day, provider, model) rows
	alongside the user's configured limits.
	"""
	require_jarvis_admin()
	user = _s(user)
	if not user or not frappe.db.exists("User", user):
		return {"ok": False, "reason": "unknown_user"}

	from datetime import timedelta

	from jarvis.chat import usage_dashboard

	period_key = period if period in usage_dashboard.PERIOD_DAYS else "30d"
	days_count = usage_dashboard.PERIOD_DAYS[period_key]
	today_dt = frappe.utils.getdate(frappe.utils.today())
	start_date = today_dt - timedelta(days=days_count - 1)

	user_info = frappe.db.get_value("User", user, ["name", "full_name"], as_dict=True) or {}
	settings_row = frappe.db.get_value(
		USER_SETTINGS,
		{"user": user},
		[
			"monthly_token_limit",
			"usage_month",
			"month_tokens",
			"month_input_tokens",
			"month_output_tokens",
			"total_tokens",
			"last_usage_at",
			*usage.period_select_fields(),
		],
		as_dict=True,
	)

	groups = usage_dashboard._turn_groups(
		user=user, is_workspace=False, start_date=start_date, end_date=today_dt
	)
	catalog_providers, settings_providers, _ = usage_dashboard._catalog_and_settings_context()

	summary_bucket = usage_dashboard._empty_bucket()
	model_buckets: dict[tuple[str, str], dict] = {}
	daily_model_buckets: dict[tuple[str, str, str], dict] = {}
	for r in groups:
		day = usage_dashboard._iso(r.day) or today_dt.isoformat()
		model_id = (r.model or "").strip() or "unknown"
		provider = usage_dashboard._infer_provider(
			model_id, catalog_providers, settings_providers, recorded_provider=r.recorded_provider
		)
		for bucket in (
			summary_bucket,
			model_buckets.setdefault((provider, model_id), usage_dashboard._empty_bucket()),
			daily_model_buckets.setdefault((day, provider, model_id), usage_dashboard._empty_bucket()),
		):
			usage_dashboard._accumulate(bucket, r)

	summary = usage_dashboard._finalize_bucket(summary_bucket)
	models = [
		{**usage_dashboard._finalize_bucket(b), "provider": provider, "model": model_id}
		for (provider, model_id), b in model_buckets.items()
	]
	models.sort(key=lambda x: (x["displayedTokens"], x["turns"]), reverse=True)
	daily_models = [
		{**usage_dashboard._finalize_bucket(b), "date": day, "provider": provider, "model": model_id}
		for (day, provider, model_id), b in daily_model_buckets.items()
	]
	daily_models.sort(key=lambda x: (x["date"], x["displayedTokens"], x["turns"]), reverse=True)

	user_cap = {
		"user": user,
		"full_name": user_info.get("full_name") or user,
		"monthly_token_limit": cint(settings_row.get("monthly_token_limit")) if settings_row else 0,
		**(
			_period_fields(settings_row)
			if settings_row
			else {"limit_period": usage.LIMIT_PERIOD_ALL_TIME, "period_tokens": 0, usage.RESET_FIELD: 0}
		),
		"month_tokens": (
			_month_tokens_effective(settings_row.get("usage_month"), settings_row.get("month_tokens"))
			if settings_row
			else 0
		),
		"total_tokens": cint(settings_row.get("total_tokens")) if settings_row else 0,
		"last_usage_at": settings_row.get("last_usage_at") if settings_row else None,
		"per_model": _per_model_rows(user) if settings_row else [],
	}
	return {
		"ok": True,
		"data": {
			"period": period_key,
			"startDate": start_date.isoformat(),
			"endDate": today_dt.isoformat(),
			"user": user_cap,
			"summary": summary,
			"models": models,
			"dailyModels": daily_models,
		},
	}


@frappe.whitelist(methods=["POST"])
def admin_set_user_limit(user: str, monthly_token_limit: int = 0, limit_period: str | None = None) -> dict:
	"""Set a user's token cap (0 = unlimited) and, when given, the window it
	applies to (All time / Daily / Weekly / Monthly), creating the settings row
	if absent. Switching the period restarts the window at this moment: the
	counter is zeroed and keyed to the current bucket, so earlier usage never
	counts against the new window. Omitting ``limit_period`` leaves it as is.
	Admins only. NOTE: arg/field name ``monthly_token_limit`` is legacy (kept as
	the wire contract); the period is ``limit_period``."""
	require_jarvis_admin()
	# Coerce before the db calls: a dict `user` would turn the identity check into
	# a filter match (see the module NOTE / N10).
	user = _s(user)
	if not user or not frappe.db.exists("User", user):
		return {"ok": False, "reason": "unknown_user"}
	if limit_period is not None:
		limit_period = _s(limit_period)
		if limit_period not in usage.LIMIT_PERIODS:
			return {"ok": False, "reason": "invalid_period"}
	limit = max(0, cint(monthly_token_limit))
	doc = usage.get_or_create_user_settings(user)
	# permlevel-1 fields; written directly (admin-gated above).
	values = {"monthly_token_limit": limit}
	current_period = getattr(doc, "limit_period", None) or usage.LIMIT_PERIOD_ALL_TIME
	if limit_period is not None and limit_period != current_period:
		values.update(
			{
				"limit_period": limit_period,
				"period_key": usage.current_period_key(limit_period),
				"period_tokens": 0,
			}
		)
	frappe.db.set_value(USER_SETTINGS, doc.name, values, update_modified=False)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- GET request writes
	return {
		"ok": True,
		"data": {
			"user": user,
			"monthly_token_limit": limit,
			"limit_period": values.get("limit_period", current_period),
		},
	}


@frappe.whitelist(methods=["POST"])
def admin_set_user_model_limit(user: str, model: str, monthly_token_limit: int = 0) -> dict:
	"""Set a user's PER-MODEL monthly token cap (0 = unlimited), creating the
	settings row + current-month child row if absent. Mirrors admin_set_user_limit.
	Admins only (server re-checks; the SPA gate is UX)."""
	require_jarvis_admin()
	# Coerce before the db calls: a dict `user` would otherwise turn the identity
	# check into a filter match, and a non-string `model` would crash the per-model
	# lookup - a list reaches frappe.db.get_value as filters and unpacks wrong (N10).
	user = _s(user)
	if not user or not frappe.db.exists("User", user):
		return {"ok": False, "reason": "unknown_user"}
	model = _s(model)
	if not model:
		return {"ok": False, "reason": "invalid_model"}
	limit = max(0, cint(monthly_token_limit))
	usage.get_or_create_user_settings(user)
	usage.set_model_limit(user, model, limit)
	return {"ok": True, "data": {"user": user, "model": model, "monthly_token_limit": limit}}


def _reset_counters(name: str, month: str, model: str) -> None:
	"""Clear the counters of settings row ``name`` (see ``admin_reset_user_tokens``).

	Takes its locks in the order turn recording does, settings row then model row, so a
	turn that ends now is counted either wholly before or wholly after the reset."""
	columns = usage.period_select_fields()
	row = frappe.db.get_value(
		USER_SETTINGS,
		name,
		["usage_month", "month_input_tokens", "month_output_tokens", "total_tokens", *columns],
		as_dict=True,
		for_update=True,
	)
	month_rows = {
		"parent": name,
		"parenttype": USER_SETTINGS,
		"parentfield": usage.MODEL_USAGE_FIELD,
		"month_key": month,
	}
	if not model:
		values = {
			"period_tokens": 0,
			"period_key": usage.current_period_key(row.limit_period or usage.LIMIT_PERIOD_ALL_TIME),
			"usage_month": month,
			"month_input_tokens": 0,
			"month_output_tokens": 0,
			"month_tokens": 0,
		}
		if usage.RESET_FIELD in columns:
			values[usage.RESET_FIELD] = cint(row.total_tokens)
	else:
		month_rows["model"] = model
		cleared = frappe.db.get_value(
			usage.MODEL_USAGE,
			month_rows,
			["month_input_tokens", "month_output_tokens"],
			as_dict=True,
			for_update=True,
		)
		if not cleared:
			return
		values = {}
		if row.usage_month == month:
			tokens_in = max(0, cint(row.month_input_tokens) - cint(cleared.month_input_tokens))
			tokens_out = max(0, cint(row.month_output_tokens) - cint(cleared.month_output_tokens))
			values = {
				"month_input_tokens": tokens_in,
				"month_output_tokens": tokens_out,
				"month_tokens": tokens_in + tokens_out,
			}
	if values:
		frappe.db.set_value(USER_SETTINGS, name, values, update_modified=False)
	frappe.db.set_value(usage.MODEL_USAGE, month_rows, {"month_input_tokens": 0, "month_output_tokens": 0})


@frappe.whitelist(methods=["POST"])
def admin_reset_user_tokens(user: str, model: str | None = None) -> dict:
	"""Set a user's current-window and current-month counters back to 0. Admins only.

	``total_tokens`` is the lifetime record and is never touched. An "All time" cap counts
	from the total noted at the reset, so the user gets the whole cap again. ``Jarvis Turn
	Usage`` history is not touched either.

	With ``model``, the cap keeps what it has counted: only that model's current-month row is cleared, and its tokens come off
	the user's month totals so the totals still match the rows."""
	require_jarvis_admin()
	user = _s(user)
	if not user or not frappe.db.exists("User", user):
		return {"ok": False, "reason": "unknown_user"}
	model = _s(model)
	name = usage.get_or_create_user_settings(user).name
	month = usage.current_month_key()

	txn.replay_on_conflict(lambda: _reset_counters(name, month, model), label="usage.admin_reset")

	after = frappe.db.get_value(
		USER_SETTINGS,
		name,
		["usage_month", "month_tokens", "total_tokens", *usage.period_select_fields()],
		as_dict=True,
	)
	return {
		"ok": True,
		"data": {
			"user": user,
			"model": model,
			"month_tokens": _month_tokens_effective(after.usage_month, after.month_tokens),
			"total_tokens": cint(after.total_tokens),
			**_period_fields(after),
			"per_model": _per_model_rows(user),
		},
	}


@frappe.whitelist(methods=["POST"])
def admin_sync_usage() -> dict:
	"""Sweep ``sessions.list`` over the pooled gateway connection and refresh
	per-session snapshot fields + ``last_synced_at`` (no counter accumulation).
	Returns a per-user summary. A failure answers ``ok: False`` with a ``reason``:
	``agent_not_set`` (no assistant address saved), ``gateway_unreachable`` (the
	connection failed) or ``sync_failed`` (any other error, logged). Admins only."""
	require_jarvis_admin()

	settings = frappe.get_single("Jarvis Settings")
	gateway_url = (settings.agent_url or "").replace("http://", "ws://").replace("https://", "wss://")
	if not gateway_url:
		return {"ok": False, "reason": "agent_not_set"}

	try:
		with agent_session_pool.checkout(gateway_url) as sess:
			rows = sess.list_sessions()
	except AgentUnreachableError:
		return {"ok": False, "reason": "gateway_unreachable"}
	except Exception:
		frappe.log_error(
			title="jarvis usage: admin_sync_usage failed",
			message=frappe.get_traceback(),
		)
		return {"ok": False, "reason": "sync_failed"}

	summary = usage.refresh_session_snapshots(rows)
	# synced_sessions counts rows that actually mapped to a known chat session
	# (prewarm/throwaway gateway sessions don't); the admin pane renders these
	# two counters verbatim.
	return {
		"ok": True,
		"data": {
			"synced_sessions": sum(b.get("sessions", 0) for b in summary.values()),
			"users_updated": len(summary),
			"users": summary,
		},
	}


# SPA theme choice maps to Frappe's native User.desk_theme so it roams per-user.
_THEME_TO_DESK = {"light": "Light", "dark": "Dark", "system": "Automatic"}


@frappe.whitelist(methods=["POST"])
def set_user_theme(theme: str) -> dict:
	"""Persist the caller's theme choice on their own User.desk_theme
	(Light/Dark/Automatic). ``theme`` is the SPA vocabulary light|dark|system."""
	require_jarvis_access()
	desk = _THEME_TO_DESK.get(str(theme or "").strip().lower())
	if not desk:
		return {"ok": False, "reason": "invalid_theme"}
	frappe.db.set_value("User", frappe.session.user, "desk_theme", desk, update_modified=False)
	return {"ok": True, "data": {"theme": theme, "desk_theme": desk}}


@frappe.whitelist(methods=["POST"])
def set_sidebar_order(order: str) -> dict:
	"""Persist the caller's sidebar nav order. ``order`` is JSON
	``{"top": [labels], "more": [labels]}`` where labels are the SPA's nav-link
	labels; the client reconciles unknown/missing ones against its own defaults,
	so a stale label here can never hide or dead-link a nav item."""
	require_jarvis_access()

	def _clean(v) -> list:
		if not isinstance(v, list):
			return []
		return [str(x)[:60] for x in v if isinstance(x, str)][:20]

	try:
		parsed = json.loads(order or "{}")
		if not isinstance(parsed, dict):
			raise ValueError
	except Exception:
		return {"ok": False, "reason": "invalid_order"}
	clean = {"top": _clean(parsed.get("top")), "more": _clean(parsed.get("more"))}
	doc = usage.get_or_create_user_settings(frappe.session.user)
	doc.db_set("sidebar_order", json.dumps(clean), update_modified=False)
	return {"ok": True, "data": {"sidebar_order": clean}}


@frappe.whitelist(methods=["POST"])
def get_prompt_suggestions() -> dict:
	"""New-chat prompt suggestions for the calling user, synthesised from their own
	recent chat titles (see ``jarvis.chat.suggestions``).

	Returns the CACHE and, if it is stale and the user has chatted since it was
	written, queues a background refresh. It never generates inline: the empty chat
	screen must paint instantly, and a suggestion strip is not worth a model call in
	the request path. A user with no history yet simply gets an empty list, which
	the SPA renders as no strip at all.
	"""
	require_jarvis_access()
	user = frappe.session.user
	from jarvis.chat import suggestions

	try:
		suggestions.enqueue_refresh(user)
	except Exception:
		# Decoration must never break the page - a queue hiccup just means the
		# cache stays as it is until the next visit.
		frappe.logger("jarvis.chat.suggestions").debug("refresh enqueue failed", exc_info=True)
	return {"ok": True, "data": {"suggestions": suggestions.read(user)}}


@frappe.whitelist(methods=["POST"])
def get_capability_catalog() -> dict:
	"""Curated "What can I ask Jarvis?" task cards for the empty-chat catalog.

	Static content (``jarvis._task_card_catalog``) with a SAFETY BADGE derived
	live from ``jarvis.api._gating_badge`` at serve time - never stored - so the
	badge can never disagree with the default gate. The internal tool mapping is
	NOT sent to the client. Site-wide and cheap (a few set lookups); no cache.
	"""
	require_jarvis_access()
	from jarvis import _task_card_catalog
	from jarvis.api import _gating_badge  # function-local: api.py must not import chat/ at load

	cards = [
		{
			"group": c["group"],
			"title": c["title"],
			"prompt": c["prompt"],
			"badge": _gating_badge(c["tools"][0]),
		}
		for c in _task_card_catalog.TASK_CARDS
	]
	frappe.logger("jarvis.capability_catalog").info({"event": "opened", "user": frappe.session.user})
	return {"ok": True, "data": {"cards": cards}}


@frappe.whitelist(methods=["POST"])
def log_capability_pick(title: str) -> dict:
	"""Telemetry: a capability card was tapped. Logs only (no DB write) so we can
	tell whether the catalog drives real usage. ``title`` is coerced defensively -
	``from __future__ import annotations`` disables the whitelist arg-type gate.
	"""
	require_jarvis_access()
	frappe.logger("jarvis.capability_catalog").info(
		{"event": "picked", "title": str(title or "")[:120], "user": frappe.session.user}
	)
	return {"ok": True}
