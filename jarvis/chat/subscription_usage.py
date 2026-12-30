"""Plan limits of the workspace's Claude and ChatGPT subscriptions, for Settings -> Usage.

The fleet agent reads the sign-in the tenant container already holds and asks the
provider how much of the 5-hour and weekly windows is used. That can take up to 20
seconds, so a page never waits for it: ``read_plan_usage`` answers from the cache and
queues ``refresh_plan_usage`` when needed (see ``usage_limits_cache``).

Both provider endpoints are unofficial and may stop answering. The page then says the
limits are not available; the reason goes to the Error Log, at most once an hour, and the
failed read is kept for two minutes so page opens do not repeat it.

The plan belongs to the workspace (one container, one sign-in), so only admins see it.
"""

import math
import time
from datetime import datetime, timezone

from jarvis.chat.provider_capabilities import canonical_provider
from jarvis.chat.usage_limits_cache import (
	cache_get,
	cache_set,
	digest,
	iso_utc,
	log_failure,
	read_or_queue,
	settings_and_key,
)
from jarvis.permissions import has_jarvis_admin_access

# What the fleet agent can read, and the admin passes on.
PLAN_LIMIT_PROVIDERS = ("anthropic", "openai")
WINDOWS = ("five_hour", "weekly")

READING = "plan-limits"
CACHE_TTL_S = 300
FAILED_TTL_S = 120


def read_plan_usage(user: str, *, retry: bool = False) -> dict:
	"""The plan limits already in the cache, without waiting for the provider or reading a
	sign-in. ``refreshing`` is true when a job is reading newer ones: ask again shortly."""
	out = {
		"providers": [],
		"authorized": has_jarvis_admin_access(user),
		"refreshing": False,
		"cacheTtlSeconds": CACHE_TTL_S,
	}
	if not out["authorized"]:
		return out
	settings, key = settings_and_key(READING)
	if not _may_have_subscription(settings):
		return out
	reading, out["refreshing"] = read_or_queue(
		key, "jarvis.chat.subscription_usage.refresh_plan_usage", retry=retry
	)
	now = time.time()
	for provider, row in reading.get("rows", {}).items():
		windows = _live_windows(row, now) if now - row["read_at"] < CACHE_TTL_S else {}
		if windows:
			out["providers"].append(
				{
					"provider": provider,
					"plan": row["plan"],
					"windows": {
						k: {**w, "remaining_pct": round(100 - w["used_pct"], 1)} for k, w in windows.items()
					},
					"accountCountConfigured": reading["accounts"][provider],
					"updatedAt": iso_utc(row["read_at"]),
				}
			)
	return out


def refresh_plan_usage() -> None:
	"""Background job: ask for the limits and store the reading."""
	settings, key = settings_and_key(READING)
	accounts, fresh, failed = {}, {}, False
	try:
		accounts = _connected_accounts(settings)
		if accounts:
			from jarvis import admin_client

			fresh = _clean(admin_client.post_subscription_usage())
	except Exception:
		failed = True  # also a saved sign-in that cannot be read
		log_failure(READING, "Subscription plan limits could not be read")

	old = (cache_get(key) or {}).get("rows", {})
	now = time.time()
	rows, due_at = {}, now + (FAILED_TTL_S if failed else CACHE_TTL_S)
	for provider in accounts:
		row = fresh.get(provider, {"windows": {}})
		live = _live_windows(row, now)
		if live:
			rows[provider] = {**row, "windows": live, "read_at": now}
		else:
			failed = True
			if provider in old:  # what is left of the last good read
				rows[provider] = old[provider]
		if not live or len(live) < len(row["windows"]):
			due_at = min(due_at, now + FAILED_TTL_S)
		# A window that resets is read again right away.
		resets = [_timestamp(w["resets_at"]) for w in live.values() if w["resets_at"]]
		due_at = min([due_at, *resets])
	cache_set(
		key,
		{"read_at": now, "due_at": due_at, "failed": failed, "accounts": accounts, "rows": rows},
		CACHE_TTL_S,
	)


def _may_have_subscription(settings) -> bool:
	"""From plain fields only: which accounts are signed in is encrypted, and is the job's work."""
	models = settings.get("models") or []
	if models:
		return any(m.enabled and m.credential_type == "subscription" for m in models)
	return _direct_provider(settings) is not None


def _direct_provider(settings) -> str | None:
	"""The provider of the older single sign-in, used when no models are set up."""
	if settings.llm_auth_mode in ("oauth", "subscription") and settings.llm_oauth_connected_at:
		provider = canonical_provider(settings.llm_provider)
		return provider if provider in PLAN_LIMIT_PROVIDERS else None
	return None


def _connected_accounts(settings) -> dict[str, int]:
	"""``{provider: signed-in accounts}``. Decrypts the sign-ins, so only the job calls it."""
	from jarvis.jarvis.pool_serialize import _model_accounts

	models = settings.get("models") or []
	if not models:
		provider = _direct_provider(settings)
		return {provider: 1} if provider else {}
	found: dict[str, set] = {}
	for m in models:
		if not m.enabled or m.credential_type != "subscription":
			continue
		for account in _model_accounts(m):
			provider = canonical_provider(account.get("upstream") or m.provider)
			if provider in PLAN_LIMIT_PROVIDERS:
				ref = account.get("account_ref") or digest(account.get("oauth_blob"))
				found.setdefault(provider, set()).add(ref)
	return {p: len(found[p]) for p in PLAN_LIMIT_PROVIDERS if p in found}


def _clean(payload) -> dict[str, dict]:
	"""``{provider: {"plan", "windows"}}`` with only the fields shown. Anything else is dropped."""
	out = {}
	rows = payload.get("providers") if isinstance(payload, dict) else None
	for row in rows if isinstance(rows, list) else []:
		if not isinstance(row, dict) or row.get("provider") not in PLAN_LIMIT_PROVIDERS:
			continue
		windows_in = row.get("windows") if isinstance(row.get("windows"), dict) else {}
		windows = {k: w for k in WINDOWS if (w := _clean_window(windows_in.get(k)))}
		plan = row.get("plan")
		if windows:
			out[row["provider"]] = {
				"plan": plan.strip()[:40] or None if isinstance(plan, str) else None,
				"windows": windows,
			}
	return out


def _clean_window(value) -> dict | None:
	used = value.get("used_pct") if isinstance(value, dict) else None
	if isinstance(used, bool) or not isinstance(used, int | float) or not math.isfinite(used):
		return None
	resets_at = value.get("resets_at")
	return {
		"used_pct": round(min(100.0, max(0.0, float(used))), 1),
		"resets_at": resets_at if _timestamp(resets_at) else None,
	}


def _timestamp(value) -> float | None:
	try:
		at = datetime.fromisoformat(value.replace("Z", "+00:00"))
	except (AttributeError, ValueError):
		return None
	return (at if at.tzinfo else at.replace(tzinfo=timezone.utc)).timestamp()


def _live_windows(row: dict, now: float) -> dict[str, dict]:
	"""The windows that have not reset since they were read."""
	return {k: w for k, w in row["windows"].items() if not w["resets_at"] or _timestamp(w["resets_at"]) > now}
