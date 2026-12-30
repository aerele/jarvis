"""Plan limits of each connected chat subscription account, for Settings -> Usage.

The fleet agent reads the sign-ins the tenant container already holds and asks each
provider how much of the 5-hour and weekly windows is used. That can take up to 20
seconds, so a page never waits for it: ``read_plan_usage`` answers from the cache and
queues ``refresh_plan_usage`` when needed (see ``usage_limits_cache``).

The provider endpoints are unofficial and may stop answering. The page then says the
limits are not available; the reason goes to the Error Log, at most once an hour, and the
failed read is kept for two minutes so page opens do not repeat it.

The accounts belong to the workspace, so only admins see them.
"""

import math
import time
from datetime import datetime, timezone
from itertools import groupby

from jarvis import subscription_health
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
PLAN_LIMIT_PROVIDERS = ("anthropic", "openai", "moonshot", "xai")
WINDOWS = ("five_hour", "weekly")

READING = "account-limits"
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
	for account in reading.get("accounts", []):
		row = reading["rows"].get(account["key"])
		windows = _live_windows(row, now) if row and now - row["read_at"] < CACHE_TTL_S else {}
		out["providers"].append(
			{
				"provider": account["provider"],
				"accountKey": account["key"],
				"accountName": account["name"],
				"plan": row["plan"] if windows else None,
				"windows": {
					k: {**w, "remaining_pct": round(100 - w["used_pct"], 1)} for k, w in windows.items()
				},
				"updatedAt": iso_utc(row["read_at"]) if windows else None,
				"signInExpired": account["expired"],
			}
		)
	return out


def refresh_plan_usage() -> None:
	"""Background job: ask for the limits and store the reading."""
	settings, key = settings_and_key(READING)
	old = cache_get(key) or {}
	accounts, fresh, failed = [], {}, False
	try:
		accounts = _connected_accounts(settings)
		if accounts:
			from jarvis import admin_client

			accounts, fresh = _match(accounts, _clean(admin_client.post_subscription_usage()))
	except Exception:
		failed = True  # also a saved sign-in that cannot be read
		log_failure(READING, "Subscription plan limits could not be read")
		# The key is of this connection, so the accounts of its last reading are still right.
		accounts = old.get("accounts") or accounts

	old_rows = old.get("rows", {})
	now = time.time()
	rows, due_at = {}, now + (FAILED_TTL_S if failed else CACHE_TTL_S)
	for account in accounts:
		row = fresh.get(account["key"], {"windows": {}})
		live = _live_windows(row, now)
		if live:
			rows[account["key"]] = {**row, "windows": live, "read_at": now}
		elif account["key"] in old_rows:  # what is left of the last good read
			rows[account["key"]] = old_rows[account["key"]]
		# Asking again soon does not help an expired sign-in: a new one starts a new reading.
		unread = not live and not account["expired"]
		failed = failed or unread
		if unread or len(live) < len(row["windows"]):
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


def _connected_accounts(settings) -> list[dict]:
	"""``{"key", "provider", "name", "refs", "expired"}`` of each connected account. Decrypts the
	sign-ins, so only the job calls it. A ChatGPT account connected again for another model has a
	second ``account_ref``: its account id and email tell that it is the same one. A Claude
	sign-in has only an email to tell. Grok and Kimi give no account id, so there it is listed
	twice."""
	from jarvis.jarvis.pool_serialize import _model_accounts, _safe_json_loads

	health = subscription_health.current_health()
	expired = {ref.lower() for ref, entry in health.items() if entry.get("state") == "expired"}
	models = settings.get("models") or []
	if not models:
		provider = _direct_provider(settings)
		name = settings.llm_oauth_account_email or ""
		direct = {"key": provider, "provider": provider, "name": name, "refs": []}
		return [{**direct, "expired": f"direct:{provider}" in expired}] if provider else []
	found: dict[tuple, dict] = {}
	for m in models:
		if not m.enabled or m.credential_type != "subscription":
			continue
		for account in _model_accounts(m):
			provider = canonical_provider(account.get("upstream") or m.provider)
			if provider not in PLAN_LIMIT_PROVIDERS:
				continue
			ref = (account.get("account_ref") or digest(account.get("oauth_blob"))).lower()
			blob = _safe_json_loads(account.get("oauth_blob"))[0] or {}
			account_id, email = blob.get("accountId"), blob.get("email")
			claude_email = blob.get("account_email") if provider == "anthropic" else None
			if account_id and email:
				same = (provider, account_id, email)
			else:
				same = (provider, (claude_email or ref).lower())
			row = found.setdefault(
				same,
				{
					"key": f"{provider}:{ref}",
					"provider": provider,
					"name": _account_name(account, ref),
					"refs": [],
				},
			)
			row["refs"].append(ref)
	for row in found.values():
		row["expired"] = expired.issuperset(row["refs"])
	return sorted(found.values(), key=lambda a: PLAN_LIMIT_PROVIDERS.index(a["provider"]))


def _account_name(account: dict, ref: str) -> str:
	"""What the AI models page calls it: never the internal ``SUB_`` ref."""
	label = account.get("label") or ""
	if label.lower().startswith("sub_"):
		label = ""
	return label or account.get("account_email") or f"Account {ref[-6:]}"


def _match(accounts: list[dict], answer: dict[str, dict]) -> tuple[list[dict], dict[str, dict]]:
	"""The accounts to show, and ``{key: limits}`` of those that were read."""
	shown, rows = [], {}
	for provider, of_provider in groupby(accounts, key=lambda a: a["provider"]):
		of_provider = list(of_provider)
		row = answer.get(provider)
		unnamed = row and not row["accounts"] and len(of_provider) > 1
		if unnamed and provider == "anthropic":
			# A container has one Claude login and does not say whose: list them, do not guess.
			row = None
		elif unnamed:
			# An agent before contract 1.75 reads one of them and does not say which.
			name = f"1 of {len(of_provider)} accounts"
			one = {"key": provider, "provider": provider, "name": name, "refs": [], "expired": False}
			of_provider = [one]
		for account in of_provider:
			shown.append(account)
			by_ref = row["accounts"] if row else {}
			if read := next((by_ref[ref] for ref in account["refs"] if ref in by_ref), None):
				rows[account["key"]] = read
			elif row and (not by_ref or not account["refs"]):
				rows[account["key"]] = {"plan": row["plan"], "windows": row["windows"]}
	return shown, rows


def _clean(payload) -> dict[str, dict]:
	"""``{provider: {"plan", "windows", "accounts": {ref: {"plan", "windows"}}}}`` with only the
	fields shown. Anything else is dropped."""
	out = {}
	rows = payload.get("providers") if isinstance(payload, dict) else None
	for row in rows if isinstance(rows, list) else []:
		limits = _clean_limits(row)
		provider = canonical_provider(row.get("provider")) if limits else None
		if provider not in PLAN_LIMIT_PROVIDERS:
			continue
		accounts = row.get("accounts") if isinstance(row.get("accounts"), list) else []
		out[provider] = {
			**limits,
			"accounts": {
				a["account_ref"]: read
				for a in accounts
				if (read := _clean_limits(a)) and isinstance(a.get("account_ref"), str)
			},
		}
	return out


def _clean_limits(row) -> dict | None:
	windows_in = row.get("windows") if isinstance(row, dict) else None
	if not isinstance(windows_in, dict):
		return None
	windows = {k: w for k in WINDOWS if (w := _clean_window(windows_in.get(k)))}
	plan = row.get("plan")
	plan = plan.strip()[:40] or None if isinstance(plan, str) else None
	return {"plan": plan, "windows": windows} if windows else None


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
