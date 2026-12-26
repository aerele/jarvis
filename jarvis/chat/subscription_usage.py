"""Plan limits of the workspace's Claude and ChatGPT subscriptions, for Settings -> Usage.

The fleet agent reads the sign-in the tenant container already holds and asks the
provider how much of the 5-hour and weekly windows is used. That can take up to 20
seconds, so a page never waits for it: ``read_plan_usage`` answers from the cache and
queues ``refresh_plan_usage`` when something is missing or old.

Both provider endpoints are unofficial and may stop answering. The page then says the
limits are not available; the reason goes to the Error Log, at most once an hour, and the
failed read is cached for two minutes so page opens do not repeat it.

The answer is the same for every user of the workspace (one container, one sign-in),
so it is cached tenant-wide for a few minutes to keep page opens off the provider.
"""

from __future__ import annotations

import hashlib
import logging
import math
import re
import secrets
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timezone

import frappe

from jarvis._cache_latch import claim_once

_PY_LOG = logging.getLogger(__name__)


def _warn(msg: str) -> None:
	try:
		frappe.logger("jarvis.usage").warning(msg, exc_info=True)
	except Exception:
		_PY_LOG.warning(msg, exc_info=True)


# Providers whose plan limits the fleet agent can read.
PLAN_LIMIT_PROVIDERS = ("anthropic", "openai")
WINDOWS = ("five_hour", "weekly")
_WINDOW_KEY_RE = re.compile(r"^[a-z0-9_]{1,48}$")

_WINDOW_DEFAULTS: dict[str, dict] = {
	"five_hour": {"label": "5-hour limit", "duration_seconds": 18000, "scope": "account", "model": None},
	"daily": {"label": "Daily limit", "duration_seconds": 86400, "scope": "account", "model": None},
	"weekly": {"label": "Weekly limit", "duration_seconds": 604800, "scope": "account", "model": None},
	"monthly": {"label": "Monthly limit", "duration_seconds": 2592000, "scope": "account", "model": None},
	"seven_day_sonnet": {
		"label": "Sonnet weekly limit",
		"duration_seconds": 604800,
		"scope": "model",
		"model": "sonnet",
	},
	"seven_day_opus": {
		"label": "Opus weekly limit",
		"duration_seconds": 604800,
		"scope": "model",
		"model": "opus",
	},
}

CACHE_KEY = "jarvis:subscription-plan-usage"
CACHE_TTL_S = 300
# Maximum freshness period independent of reset timestamps (even if resets_at is absent or far ahead).
MAX_FRESHNESS_S = CACHE_TTL_S
# A failed read (or expired-window retry cooldown) is cached for less time.
FAILED_TTL_S = 120
FAILURE_LOG_EVERY_S = 3600


def _site_name() -> str:
	return str(getattr(frappe.local, "site", None) or "default")


def _clean_pct(value) -> float | None:
	if value is None or isinstance(value, bool):
		return None
	try:
		pct = float(value)
	except (TypeError, ValueError):
		return None
	if not math.isfinite(pct):
		return None
	return round(min(100.0, max(0.0, pct)), 1)


def _raw_pct(value) -> float | None:
	if value is None or isinstance(value, bool):
		return None
	try:
		pct = float(value)
	except (TypeError, ValueError):
		return None
	if not math.isfinite(pct):
		return None
	return min(100.0, max(0.0, pct))


def _remaining_pct(used_pct: float) -> float:
	rem = max(0.0, min(100.0, 100.0 - float(used_pct)))
	return round(rem, 1)


def _iso_utc(ts: float | None) -> str | None:
	if ts is None or ts <= 0:
		return None
	return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def _clean_duration(value) -> int | None:
	if value is None or isinstance(value, bool):
		return None
	try:
		secs = int(value)
	except (TypeError, ValueError):
		return None
	return secs if secs > 0 else None


def _clean_short_str(value, max_len: int = 48) -> str | None:
	if not isinstance(value, str):
		return None
	text = value.strip()
	return text[:max_len] if text else None


def _clean_reset(value) -> str | None:
	if not isinstance(value, str) or not value or len(value) > 40:
		return None
	try:
		datetime.fromisoformat(value.replace("Z", "+00:00"))
	except ValueError:
		return None
	return value


def _parse_reset_ts(value: str | None) -> float | None:
	if not isinstance(value, str) or not value:
		return None
	try:
		dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
	except ValueError:
		return None
	if dt.tzinfo is None:
		dt = dt.replace(tzinfo=timezone.utc)
	return dt.timestamp()


def _clean_plan(value) -> str | None:
	if not isinstance(value, str):
		return None
	plan = value.strip()
	return plan[:40] if plan else None


def clean_providers(payload) -> list[dict]:
	"""Keep only the core Phase 1 fields in a fixed shape. Anything malformed is dropped."""
	out: list[dict] = []
	seen: set[str] = set()
	rows = payload.get("providers") if isinstance(payload, dict) else None
	for row in rows if isinstance(rows, list) else []:
		if not isinstance(row, dict):
			continue
		provider = row.get("provider")
		if provider not in PLAN_LIMIT_PROVIDERS or provider in seen:
			continue
		windows_in = row.get("windows") if isinstance(row.get("windows"), dict) else {}
		windows = {}
		for key in WINDOWS:
			w = windows_in.get(key)
			pct = _clean_pct(w.get("used_pct")) if isinstance(w, dict) else None
			if pct is not None:
				windows[key] = {"used_pct": pct, "resets_at": _clean_reset(w.get("resets_at"))}
		if not windows:
			continue
		seen.add(provider)
		out.append({"provider": provider, "plan": _clean_plan(row.get("plan")), "windows": windows})
	return out


def _clean_window_entry(key: str, w: dict) -> dict | None:
	if not _WINDOW_KEY_RE.match(key) or not isinstance(w, dict):
		return None
	raw_val = (
		w.get("raw_used_pct")
		if "raw_used_pct" in w
		else (w.get("used_pct") if "used_pct" in w else w.get("usedPercent"))
	)
	raw = _raw_pct(raw_val)
	pct = _clean_pct(raw_val)
	if pct is None or raw is None:
		return None
	defaults = _WINDOW_DEFAULTS.get(key, {})
	resets_at = _clean_reset(w.get("resets_at") if "resets_at" in w else w.get("resetsAt"))
	duration = _clean_duration(
		w.get("duration_seconds")
		if "duration_seconds" in w
		else (w.get("durationSeconds") if "durationSeconds" in w else w.get("limit_window_seconds"))
	) or defaults.get("duration_seconds")
	label = (
		_clean_short_str(w.get("label"), 64) or defaults.get("label") or key.replace("_", " ").capitalize()
	)
	scope = _clean_short_str(w.get("scope"), 24) or defaults.get("scope") or "account"
	model = _clean_short_str(w.get("model"), 64) or defaults.get("model")
	entry = {
		"used_pct": pct,
		"raw_used_pct": raw,
		"remaining_pct": _remaining_pct(raw),
		"resets_at": resets_at,
		"label": label,
		"duration_seconds": duration,
		"scope": scope,
		"model": model,
	}
	return entry


def clean_subscription_providers(payload) -> list[dict]:
	"""Normalize Phase 2 subscription provider payloads, preserving extended windows and
	multi-account entries when upstream provides distinct account identifiers."""
	out: list[dict] = []
	seen: set[tuple[str, str]] = set()
	rows = payload.get("providers") if isinstance(payload, dict) else None
	for row in rows if isinstance(rows, list) else []:
		if not isinstance(row, dict):
			continue
		provider = row.get("provider")
		if provider not in PLAN_LIMIT_PROVIDERS:
			continue
		account_id = _clean_short_str(row.get("account_id") or row.get("accountId"), 64) or ""
		dedup_key = (provider, account_id)
		if dedup_key in seen:
			continue

		windows: dict[str, dict] = {}
		windows_in = row.get("windows") if isinstance(row.get("windows"), dict) else {}
		for key, w in windows_in.items():
			if not isinstance(key, str):
				continue
			cleaned_w = _clean_window_entry(key, w)
			if cleaned_w is not None:
				windows[key] = cleaned_w

		norm_in = row.get("normalizedWindows") if isinstance(row.get("normalizedWindows"), list) else []
		for item in norm_in:
			if not isinstance(item, dict):
				continue
			wid = item.get("id")
			if isinstance(wid, str) and wid not in windows:
				cleaned_w = _clean_window_entry(wid, item)
				if cleaned_w is not None:
					windows[wid] = cleaned_w

		if not windows:
			continue
		seen.add(dedup_key)
		entry = {
			"provider": provider,
			"plan": _clean_plan(row.get("plan")),
			"windows": windows,
		}
		if account_id:
			entry["account_id"] = account_id
		account_label = _clean_short_str(row.get("account_label") or row.get("accountLabel"), 64)
		if account_label:
			entry["account_label"] = account_label
		out.append(entry)
	return out


def _digest(value) -> str:
	raw = value or ""
	if not raw:
		return ""
	return hashlib.sha256(str(raw).encode("utf-8")).hexdigest()[:24]


def _field(obj, name: str, default=""):
	if hasattr(obj, "get"):
		val = obj.get(name)
		return default if val is None else val
	val = getattr(obj, name, default)
	return default if val is None else val


def _clear_local_settings_cache() -> None:
	"""Drop request-local cached Jarvis Settings so shared/DB updates remain visible."""
	try:
		doc_cache = getattr(frappe.local, "document_cache", None)
		if isinstance(doc_cache, dict):
			doc_cache.pop(("Jarvis Settings", "Jarvis Settings"), None)
		local_cache = getattr(frappe.local, "cache", None)
		get_doc_key = getattr(frappe, "get_document_cache_key", None)
		make_key = getattr(frappe.cache, "make_key", None) if frappe.cache is not None else None
		if isinstance(local_cache, dict) and callable(get_doc_key) and callable(make_key):
			local_cache.pop(make_key(get_doc_key("Jarvis Settings", "Jarvis Settings")), None)
	except Exception:
		pass


def _subscription_connection_state() -> dict[str, tuple]:
	"""Non-secret per-provider connection signature from Jarvis Settings.

	Used both to identify which subscription providers have active credentials
	and to fingerprint each provider's configuration (account refs, auth mode,
	model config, sync stamps, and sha256 digests of encrypted blobs) without
	ever placing raw tokens or secrets in cache keys or logs.
	"""
	from jarvis.chat.provider_capabilities import canonical_provider
	from jarvis.jarvis.pool_serialize import _get_password, _model_accounts

	by_provider: dict[str, list[tuple]] = {}
	_clear_local_settings_cache()
	try:
		settings = frappe.get_cached_doc("Jarvis Settings")
	except Exception:
		return {}

	models = settings.get("models") or []
	sync_stamp = (
		str(getattr(settings, "llm_pool_synced_at", None) or ""),
		str(getattr(settings, "llm_direct_synced_at", None) or ""),
		str(getattr(settings, "last_sync_status", None) or ""),
	)

	for m in models:
		if not _field(m, "enabled", 1):
			continue
		cred = str(_field(m, "credential_type", "api_key") or "api_key").strip()
		if cred != "subscription":
			continue
		accounts = _model_accounts(m)
		if not accounts:
			continue
		try:
			subs_raw = _get_password(m, "subscription_accounts")
		except Exception:
			subs_raw = ""
		subs_digest = _digest(subs_raw)
		model_name = str(_field(m, "model", "") or "").strip()
		rotation = str(_field(m, "rotation", "sticky") or "sticky").strip()
		row_prov = str(_field(m, "provider", "") or "").strip()
		for acc in accounts:
			upstream = str(_field(acc, "upstream", "") or row_prov).strip()
			prov = canonical_provider(upstream)
			if prov not in PLAN_LIMIT_PROVIDERS:
				continue
			acc_ref = str(_field(acc, "account_ref", "") or "").strip()
			label = str(_field(acc, "label", "") or "").strip()
			try:
				blob_raw = (
					_get_password(acc, "oauth_blob")
					if callable(getattr(acc, "get_password", None))
					else _field(acc, "oauth_blob", "")
				)
			except Exception:
				blob_raw = ""
			by_provider.setdefault(prov, []).append(
				(
					"pool",
					model_name,
					rotation,
					upstream.lower(),
					acc_ref,
					label,
					_digest(blob_raw),
					subs_digest,
					sync_stamp,
				)
			)

	if not models:
		auth_mode = str(getattr(settings, "llm_auth_mode", "") or "").strip()
		connected_at = getattr(settings, "llm_oauth_connected_at", None)
		if auth_mode in ("oauth", "subscription") and connected_at:
			prov = canonical_provider(getattr(settings, "llm_provider", ""))
			if prov in PLAN_LIMIT_PROVIDERS:
				by_provider.setdefault(prov, []).append(
					(
						"direct",
						auth_mode,
						str(getattr(settings, "llm_model", "") or "").strip(),
						str(connected_at),
						str(getattr(settings, "llm_oauth_account_email", "") or "").strip(),
						sync_stamp,
					)
				)

	return {prov: tuple(sorted(entries)) for prov, entries in by_provider.items() if entries}


def connected_plan_providers() -> list[str]:
	"""The plan-limit providers this workspace is signed in to with a subscription."""
	from jarvis.chat.provider_capabilities import settings_model_providers

	_clear_local_settings_cache()
	_, upstreams = settings_model_providers()
	return [p for p in PLAN_LIMIT_PROVIDERS if p in upstreams]


def _generation_key(site: str) -> str:
	return f"{CACHE_KEY}:gen:{site}"


def _cache_get(key: str):
	try:
		try:
			return frappe.cache.get_value(key, use_local_cache=False)
		except TypeError:
			return frappe.cache.get_value(key)
	except Exception:
		_warn("subscription usage cache read failed")
		return None


def _cache_set(key: str, value, expires_in_sec: int) -> None:
	try:
		frappe.cache.set_value(key, value, expires_in_sec=expires_in_sec)
	except Exception:
		_warn("subscription usage cache write failed")


def _cache_generation(site: str) -> str:
	gen = _cache_get(_generation_key(site))
	return str(gen) if gen else "0"


def invalidate_plan_usage_cache() -> None:
	"""Rotate the site-scoped cache generation so any prior cached plan usage is invalidated."""
	site = _site_name()
	try:
		frappe.cache.set_value(_generation_key(site), secrets.token_hex(8), expires_in_sec=86400 * 7)
		frappe.cache.delete_value(CACHE_KEY)
	except Exception:
		_warn("subscription usage cache invalidation failed")


def _subscription_account_counts() -> dict[str, int]:
	"""Number of distinct configured subscription accounts per provider in Jarvis Settings."""
	state = _subscription_connection_state()
	counts: dict[str, int] = {}
	for prov, entries in state.items():
		refs = set()
		for entry in entries:
			if entry and entry[0] == "pool":
				# (pool, model, rotation, upstream, acc_ref, label, blob_digest, subs_digest, sync_stamp)
				refs.add((entry[3], entry[4] or entry[6]))
			else:
				refs.add(("direct", entry[4] if len(entry) > 4 else ""))
		counts[prov] = max(1, len(refs))
	return counts


def _format_output_row(
	row: dict,
	*,
	fetched_at: float | None,
	account_count_configured: int = 1,
	window_fetched_at: dict[str, float] | None = None,
) -> dict:
	"""Attach normalized window metadata, remaining capacity, and scope without mutating cache."""
	windows_out: dict[str, dict] = {}
	normalized_windows: list[dict] = []
	fresh_until_stamps: list[float] = []
	for key, win in (row.get("windows") or {}).items():
		if not isinstance(win, dict):
			continue
		used_pct = win.get("used_pct")
		raw_used = win.get("raw_used_pct", used_pct)
		rem_pct = win.get("remaining_pct")
		if rem_pct is None and raw_used is not None:
			rem_pct = _remaining_pct(raw_used)
		resets_at = win.get("resets_at")
		defaults = _WINDOW_DEFAULTS.get(key, {})
		duration = win.get("duration_seconds") or defaults.get("duration_seconds")
		label = win.get("label") or defaults.get("label") or key.replace("_", " ").capitalize()
		w_scope = win.get("scope") or defaults.get("scope") or "account"
		model = win.get("model") if "model" in win else defaults.get("model")
		w_fetched = (
			window_fetched_at.get(key, fetched_at) if isinstance(window_fetched_at, dict) else fetched_at
		)
		w_fresh_until = (float(w_fetched) + MAX_FRESHNESS_S) if w_fetched and float(w_fetched) > 0 else None
		if w_fresh_until is not None:
			reset_ts = _parse_reset_ts(resets_at)
			if reset_ts is not None and reset_ts > 0:
				w_fresh_until = min(w_fresh_until, reset_ts)
			fresh_until_stamps.append(w_fresh_until)
		windows_out[key] = {
			"used_pct": used_pct,
			"remaining_pct": rem_pct,
			"resets_at": resets_at,
		}
		norm_entry = {
			"id": key,
			"label": label,
			"usedPercent": raw_used,
			"remainingPercent": rem_pct,
			"resetsAt": resets_at,
			"durationSeconds": duration,
			"scope": w_scope,
			"model": model,
		}
		if w_fetched and float(w_fetched) > 0:
			norm_entry["updatedAt"] = _iso_utc(float(w_fetched))
		if w_fresh_until is not None:
			norm_entry["freshUntil"] = _iso_utc(w_fresh_until)
		normalized_windows.append(norm_entry)

	account_id = row.get("account_id")
	account_label = row.get("account_label")
	if account_id:
		acc_scope = "account"
	elif account_count_configured > 1:
		acc_scope = "active_account"
	else:
		acc_scope = "workspace"

	out = {
		"provider": row["provider"],
		"plan": row.get("plan"),
		"windows": windows_out,
		"normalizedWindows": normalized_windows,
		"accountScope": acc_scope,
		"accountCountConfigured": account_count_configured,
		"updatedAt": _iso_utc(fetched_at),
		"freshUntil": _iso_utc(min(fresh_until_stamps)) if fresh_until_stamps else None,
		"cacheTtlSeconds": CACHE_TTL_S,
	}
	if account_id:
		out["accountId"] = account_id
	if account_label:
		out["accountLabel"] = account_label
	return out


def _provider_fingerprints(
	connected: list[str], *, scope: str = "workspace", user: str | None = None
) -> dict[str, str]:
	site = _site_name()
	gen = _cache_generation(site)
	conn_state = _subscription_connection_state()
	account_owner = user or "" if scope == "user" else ""
	out: dict[str, str] = {}
	for prov in connected:
		payload = repr((site, scope, account_owner, gen, prov, conn_state.get(prov, ())))
		out[prov] = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]
	return out


def _provider_cache_key(site: str, scope: str, provider: str, fingerprint: str) -> str:
	return f"{CACHE_KEY}:{site}:{scope}:{provider}:{fingerprint}"


def _is_window_valid(
	win: dict, now_ts: float, *, fetched_at: float | None = None, max_age_s: float = MAX_FRESHNESS_S
) -> bool:
	"""True when a single window is neither expired nor past its maximum freshness."""
	if not isinstance(win, dict):
		return False
	if fetched_at is not None:
		if fetched_at <= 0 or (now_ts - fetched_at) >= max_age_s:
			return False
	reset_ts = _parse_reset_ts(win.get("resets_at"))
	if reset_ts is not None:
		if reset_ts <= now_ts:
			return False
		if fetched_at is not None and reset_ts <= fetched_at:
			return False
	return True


def _drop_expired_windows(
	row: dict,
	now_ts: float,
	*,
	window_fetched_at: dict[str, float] | None = None,
	default_fetched_at: float | None = None,
	max_age_s: float = MAX_FRESHNESS_S,
) -> dict | None:
	"""Validate each window independently; strip expired/stale ones and preserve valid siblings."""
	valid_windows: dict[str, dict] = {}
	for key, win in (row.get("windows") or {}).items():
		w_fetched = (
			window_fetched_at.get(key, default_fetched_at)
			if isinstance(window_fetched_at, dict)
			else default_fetched_at
		)
		if w_fetched is not None:
			try:
				w_fetched = float(w_fetched)
			except (TypeError, ValueError):
				continue
		if not _is_window_valid(win, now_ts, fetched_at=w_fetched, max_age_s=max_age_s):
			continue
		valid_windows[key] = dict(win)
	if not valid_windows:
		return None
	return {**row, "windows": valid_windows}


def _read_single_entry_state(
	entry: dict, provider: str, now_ts: float
) -> tuple[bool, dict | None, dict[str, float], list[str], bool]:
	"""Validate one single-account cache record and return ``(hit, valid_row, wfa, known, needs_refresh)``."""
	if not isinstance(entry, dict):
		return False, None, {}, [], True

	try:
		fetched_at = float(entry.get("fetched_at") or 0.0)
	except (TypeError, ValueError):
		return False, None, {}, [], True

	cleaned = clean_subscription_providers({"providers": [entry.get("data")]})
	if not cleaned or cleaned[0]["provider"] != provider:
		return False, None, {}, [], True
	row = cleaned[0]
	row["_fetched_at"] = fetched_at

	raw_wfa = entry.get("window_fetched_at")
	wfa_map: dict[str, float] = {}
	for k in row["windows"]:
		val = raw_wfa.get(k, fetched_at) if isinstance(raw_wfa, dict) else fetched_at
		try:
			wfa_map[k] = float(val or 0.0)
		except (TypeError, ValueError):
			wfa_map[k] = 0.0

	valid_row = _drop_expired_windows(row, now_ts, window_fetched_at=wfa_map, default_fetched_at=fetched_at)
	known_raw = entry.get("known_windows")
	known_windows = (
		[k for k in known_raw if isinstance(k, str) and _WINDOW_KEY_RE.match(k)]
		if isinstance(known_raw, list) and known_raw
		else list(row["windows"].keys())
	)

	try:
		retry_after = float(entry.get("retry_after") or 0.0)
	except (TypeError, ValueError):
		retry_after = 0.0
	in_cooldown = retry_after > now_ts

	if valid_row is None:
		if in_cooldown:
			return True, None, {}, known_windows, False
		return False, None, {}, known_windows, True

	valid_wfa = {k: wfa_map[k] for k in valid_row["windows"]}
	valid_row["_window_fetched_at"] = dict(valid_wfa)
	missing_or_expired = any(k not in valid_row["windows"] for k in known_windows) or (
		len(valid_row["windows"]) < len(row["windows"])
	)
	if missing_or_expired and not in_cooldown:
		return False, valid_row, valid_wfa, known_windows, True
	return True, valid_row, valid_wfa, known_windows, False


def _read_cached_provider_accounts_state(
	key: str, provider: str, now_ts: float
) -> tuple[bool, dict[str, dict], dict[str, dict[str, float]], dict[str, list[str]], bool]:
	"""Inspect cached state for 1 or multiple accounts of ``provider``.

	Returns ``(hit, rows_by_acc, wfa_by_acc, known_by_acc, needs_refresh)``.
	"""
	cached = _cache_get(key)
	if not isinstance(cached, dict) or "ok" not in cached:
		return False, {}, {}, {}, True

	if not cached.get("ok"):
		try:
			fetched_at = float(cached.get("fetched_at") or 0.0)
		except (TypeError, ValueError):
			fetched_at = 0.0
		if fetched_at > 0 and (now_ts - fetched_at) < FAILED_TTL_S:
			return True, {}, {}, {}, False
		return False, {}, {}, {}, True

	raw_accounts = cached.get("accounts")
	if isinstance(raw_accounts, list):
		if not raw_accounts:
			return False, {}, {}, {}, True
		rows_by_acc: dict[str, dict] = {}
		wfa_by_acc: dict[str, dict[str, float]] = {}
		known_by_acc: dict[str, list[str]] = {}
		any_needs_refresh = False
		all_hit = True
		for entry in raw_accounts:
			hit, row, wfa, known, needs_refresh = _read_single_entry_state(entry, provider, now_ts)
			if not hit:
				all_hit = False
			if needs_refresh:
				any_needs_refresh = True
			raw_data = (
				entry.get("data") if isinstance(entry, dict) and isinstance(entry.get("data"), dict) else {}
			)
			acc_id = (
				(row.get("account_id") if row else None)
				or _clean_short_str(raw_data.get("account_id") or raw_data.get("accountId"), 64)
				or ""
			)
			if row is not None:
				rows_by_acc[acc_id] = row
				wfa_by_acc[acc_id] = wfa
			if known:
				known_by_acc[acc_id] = known
		return all_hit, rows_by_acc, wfa_by_acc, known_by_acc, any_needs_refresh

	hit, row, wfa, known, needs_refresh = _read_single_entry_state(cached, provider, now_ts)
	raw_data = cached.get("data") if isinstance(cached.get("data"), dict) else {}
	acc_id = (
		(row.get("account_id") if row else None)
		or _clean_short_str(raw_data.get("account_id") or raw_data.get("accountId"), 64)
		or ""
	)
	return (
		hit,
		({acc_id: row} if row is not None else {}),
		({acc_id: wfa} if row is not None else {}),
		({acc_id: known} if known else {}),
		needs_refresh,
	)


def _read_cached_provider_state(
	key: str, provider: str, now_ts: float
) -> tuple[bool, dict | None, dict[str, float], list[str], bool]:
	"""Backward-compatible single-row view of ``_read_cached_provider_accounts_state``."""
	hit, rows_by_acc, wfa_by_acc, known_by_acc, needs_refresh = _read_cached_provider_accounts_state(
		key, provider, now_ts
	)
	first_id = next(iter(rows_by_acc), next(iter(known_by_acc), ""))
	return (
		hit,
		rows_by_acc.get(first_id),
		wfa_by_acc.get(first_id, {}),
		known_by_acc.get(first_id, []),
		needs_refresh,
	)


def _read_cached_provider(key: str, provider: str, now_ts: float) -> tuple[bool, dict | None]:
	"""Return ``(hit, row_or_none)``. ``hit=False`` means missing, malformed, or needing refresh."""
	hit, row, _, _, needs_refresh = _read_cached_provider_state(key, provider, now_ts)
	if needs_refresh:
		return False, None
	return hit, row


def _read_all_cached_accounts_state(
	connected: list[str], fps: dict[str, str], site: str, scope: str, now_ts: float
) -> tuple[
	dict[str, dict[str, dict]],
	dict[str, dict[str, dict[str, float]]],
	dict[str, dict[str, list[str]]],
	list[str],
]:
	results: dict[str, dict[str, dict]] = {}
	window_fetched_by_prov: dict[str, dict[str, dict[str, float]]] = {}
	known_by_prov: dict[str, dict[str, list[str]]] = {}
	missed: list[str] = []
	for prov in connected:
		key = _provider_cache_key(site, scope, prov, fps[prov])
		_hit, rows_by_acc, wfa_by_acc, known_by_acc, needs_refresh = _read_cached_provider_accounts_state(
			key, prov, now_ts
		)
		results[prov] = rows_by_acc
		window_fetched_by_prov[prov] = wfa_by_acc
		known_by_prov[prov] = known_by_acc
		if needs_refresh:
			missed.append(prov)
	return results, window_fetched_by_prov, known_by_prov, missed


def _read_all_cached_state(
	connected: list[str], fps: dict[str, str], site: str, scope: str, now_ts: float
) -> tuple[dict[str, dict | None], dict[str, dict[str, float]], dict[str, list[str]], list[str]]:
	acc_res, acc_wfa, acc_known, missed = _read_all_cached_accounts_state(connected, fps, site, scope, now_ts)
	results: dict[str, dict | None] = {}
	wfa_out: dict[str, dict[str, float]] = {}
	known_out: dict[str, list[str]] = {}
	for prov in connected:
		rmap = acc_res.get(prov) or {}
		first_id = next(iter(rmap), "")
		results[prov] = rmap.get(first_id)
		wfa_out[prov] = (acc_wfa.get(prov) or {}).get(first_id, {})
		known_out[prov] = (acc_known.get(prov) or {}).get(first_id, [])
	return results, wfa_out, known_out, missed


def _read_all_cached(
	connected: list[str], fps: dict[str, str], site: str, scope: str, now_ts: float
) -> tuple[dict[str, dict | None], list[str]]:
	results, _, _, missed = _read_all_cached_state(connected, fps, site, scope, now_ts)
	return results, missed


def _build_account_cache_record(
	row: dict | None,
	now_ts: float,
	*,
	window_fetched_at: dict[str, float] | None = None,
	known_windows: list[str] | None = None,
	retry_after: float | None = None,
) -> tuple[dict | None, int]:
	if row is None:
		return None, FAILED_TTL_S
	wfa = (
		{k: float(window_fetched_at.get(k, now_ts)) for k in (row.get("windows") or {})}
		if isinstance(window_fetched_at, dict)
		else {k: now_ts for k in (row.get("windows") or {})}
	)
	valid_row = _drop_expired_windows(row, now_ts, window_fetched_at=wfa, default_fetched_at=now_ts)
	if valid_row is None:
		return None, FAILED_TTL_S
	valid_wfa = {k: wfa[k] for k in valid_row["windows"]}
	# Keep the cache entry alive long enough for the longest-lived valid sibling window
	# (bounded by MAX_FRESHNESS_S) so an earlier window resetting never evicts valid siblings.
	remaining_ttls: list[float] = []
	for k, win in valid_row["windows"].items():
		rem = max(0.0, MAX_FRESHNESS_S - max(0.0, now_ts - valid_wfa[k]))
		reset_ts = _parse_reset_ts(win.get("resets_at"))
		if reset_ts is not None and reset_ts > now_ts:
			rem = min(rem, reset_ts - now_ts)
		remaining_ttls.append(rem)
	ttl = max(1, math.ceil(max(remaining_ttls))) if remaining_ttls else CACHE_TTL_S
	if retry_after and retry_after > now_ts:
		ttl = max(ttl, min(CACHE_TTL_S, math.ceil(retry_after - now_ts)))
	known = known_windows if known_windows else list(valid_row["windows"].keys())
	record = {
		"ok": True,
		"data": valid_row,
		"fetched_at": now_ts,
		"window_fetched_at": valid_wfa,
		"known_windows": list(dict.fromkeys(known)),
		"retry_after": retry_after,
	}
	return record, ttl


def _write_cached_provider(
	key: str,
	row: dict | None,
	now_ts: float,
	*,
	window_fetched_at: dict[str, float] | None = None,
	known_windows: list[str] | None = None,
	retry_after: float | None = None,
) -> None:
	record, ttl = _build_account_cache_record(
		row,
		now_ts,
		window_fetched_at=window_fetched_at,
		known_windows=known_windows,
		retry_after=retry_after,
	)
	if record is None:
		_cache_set(key, {"ok": False, "data": None, "fetched_at": now_ts}, FAILED_TTL_S)
		return
	_cache_set(key, record, ttl)


def _write_cached_provider_accounts(key: str, entries: list[dict], now_ts: float) -> None:
	"""Cache 1 or multiple account records for a provider under its connection key."""
	records: list[dict] = []
	ttls: list[int] = []
	for item in entries:
		rec, ttl = _build_account_cache_record(
			item.get("row"),
			now_ts,
			window_fetched_at=item.get("window_fetched_at"),
			known_windows=item.get("known_windows"),
			retry_after=item.get("retry_after"),
		)
		if rec is not None:
			records.append(rec)
			ttls.append(ttl)
	if not records:
		_cache_set(key, {"ok": False, "data": None, "fetched_at": now_ts}, FAILED_TTL_S)
	elif len(records) == 1:
		_cache_set(key, records[0], ttls[0])
	else:
		_cache_set(key, {"ok": True, "accounts": records}, max(ttls))


def _fetch_lock(site: str, scope: str):
	@contextmanager
	def _cm():
		from jarvis._redis_lock import redis_lock

		cm = redis_lock(f"subscription-plan-usage:{site}:{scope}", timeout_s=30, blocking_timeout_s=10.0)
		try:
			acquired = bool(cm.__enter__())
		except Exception:
			_warn("subscription usage lock unavailable")
			cm = None
			acquired = True
		if cm is None:
			yield True
			return
		exc_info = (None, None, None)
		try:
			yield acquired
		except BaseException:
			exc_info = sys.exc_info()
			raise
		finally:
			cm.__exit__(*exc_info)

	return _cm()


def _merge_provider_windows(
	*,
	fresh_row: dict | None,
	raw_had_expired: bool,
	cached_row: dict | None,
	cached_wfa: dict[str, float],
	known_windows: list[str],
	now_ts: float,
) -> tuple[dict | None, dict[str, float], list[str], float | None]:
	"""Merge fresh windows with valid cached sibling windows on partial/failed refresh."""
	valid_cached = (
		_drop_expired_windows(cached_row, now_ts, window_fetched_at=cached_wfa) if cached_row else None
	)
	merged_windows: dict[str, dict] = {}
	merged_wfa: dict[str, float] = {}
	all_known = list(dict.fromkeys([*(known_windows or [])]))

	if valid_cached:
		for k, win in valid_cached["windows"].items():
			merged_windows[k] = dict(win)
			merged_wfa[k] = cached_wfa.get(k, now_ts)
			if k not in all_known:
				all_known.append(k)

	if fresh_row:
		for k, win in fresh_row["windows"].items():
			merged_windows[k] = dict(win)
			merged_wfa[k] = now_ts
			if k not in all_known:
				all_known.append(k)

	if not merged_windows:
		return None, {}, all_known, now_ts + FAILED_TTL_S

	plan = (fresh_row or {}).get("plan") or (valid_cached or {}).get("plan")
	provider = (fresh_row or valid_cached or {})["provider"]
	merged_row = {"provider": provider, "plan": plan, "windows": merged_windows}
	for meta_key in ("account_id", "account_label"):
		meta_val = (fresh_row or {}).get(meta_key) or (valid_cached or {}).get(meta_key)
		if meta_val:
			merged_row[meta_key] = meta_val

	missing_expected = any(k not in (fresh_row or {}).get("windows", {}) for k in all_known)
	needs_cooldown = fresh_row is None or raw_had_expired or missing_expected
	retry_after = (now_ts + FAILED_TTL_S) if needs_cooldown else None
	return merged_row, merged_wfa, all_known, retry_after


def _format_provider_list(rows: list[dict], account_counts: dict[str, int]) -> list[dict]:
	out: list[dict] = []
	for r in rows:
		if not r:
			continue
		fetched_at = r.get("_fetched_at")
		wfa = r.get("_window_fetched_at")
		clean_r = {k: v for k, v in r.items() if k not in ("_fetched_at", "_window_fetched_at")}
		out.append(
			_format_output_row(
				clean_r,
				fetched_at=fetched_at,
				account_count_configured=account_counts.get(clean_r["provider"], 1),
				window_fetched_at=wfa if isinstance(wfa, dict) else None,
			)
		)
	return out


def _flatten_account_rows(prov_list: list[str], acc_map_by_prov: dict[str, dict[str, dict]]) -> list[dict]:
	out: list[dict] = []
	for p in prov_list:
		for row in (acc_map_by_prov.get(p) or {}).values():
			if row:
				out.append(row)
	return out


def _log_failed_read() -> None:
	"""The current exception in the Error Log, at most once per ``FAILURE_LOG_EVERY_S``."""
	try:
		if not claim_once(f"{CACHE_KEY}:failure-logged:{_site_name()}", FAILURE_LOG_EVERY_S):
			return
	except Exception:
		_warn("subscription usage failure throttle unavailable")
	# The plain traceback: the default one also lists local variables, request headers included.
	frappe.log_error(title="Subscription plan limits could not be read", message=frappe.get_traceback())


def _output(rows: list[dict], account_counts: dict[str, int]) -> dict:
	formatted = _format_provider_list(rows, account_counts)
	return {"providers": formatted, "cacheTtlSeconds": CACHE_TTL_S} if formatted else {"providers": []}


def read_plan_usage() -> dict:
	"""The plan limits already in the cache, without waiting for the provider.

	``refreshing`` is true when a limit is missing or old and a job was queued to read it,
	so the caller can ask again shortly."""
	connected = connected_plan_providers()
	if not connected:
		return {"providers": [], "refreshing": False}
	results, _, _, missed = _read_all_cached_accounts_state(
		connected, _provider_fingerprints(connected), _site_name(), "workspace", time.time()
	)
	if missed:
		frappe.enqueue(
			"jarvis.chat.subscription_usage.refresh_plan_usage",
			queue="short",
			job_id=f"jarvis_plan_usage:{_site_name()}",
			deduplicate=True,
		)
	out = _output(_flatten_account_rows(connected, results), _subscription_account_counts())
	return {**out, "refreshing": bool(missed)}


def refresh_plan_usage() -> None:
	"""Background job: ask the providers for whatever the cache lacks and store it."""
	get_plan_usage()


def get_plan_usage(*, scope: str = "workspace", user: str | None = None) -> dict:
	"""``{"providers": [...]}``; an empty list whenever the limits cannot be read.
	Calls the providers for anything not in the cache, so only a job should use it."""
	connected = connected_plan_providers()
	if not connected:
		return {"providers": []}

	site = _site_name()
	now_ts = time.time()
	account_counts = _subscription_account_counts()
	initial_fps = _provider_fingerprints(connected, scope=scope, user=user)
	results_by_prov, _, _, missed = _read_all_cached_accounts_state(
		connected, initial_fps, site, scope, now_ts
	)

	if not missed:
		return _output(_flatten_account_rows(connected, results_by_prov), account_counts)

	with _fetch_lock(site, scope) as acquired:
		now_ts = time.time()
		connected = connected_plan_providers()
		if not connected:
			return {"providers": []}
		account_counts = _subscription_account_counts()
		initial_fps = _provider_fingerprints(connected, scope=scope, user=user)
		results_by_prov, wfa_by_prov, known_by_prov, missed = _read_all_cached_accounts_state(
			connected, initial_fps, site, scope, now_ts
		)
		if not missed or not acquired:
			return _output(_flatten_account_rows(connected, results_by_prov), account_counts)

		try:
			from jarvis import admin_client

			rows = clean_subscription_providers(admin_client.post_subscription_usage())
		except Exception:
			_log_failed_read()
			rows = []

		after_ts = time.time()
		after_connected = connected_plan_providers()
		after_counts = _subscription_account_counts()
		after_fps = _provider_fingerprints(after_connected, scope=scope, user=user)
		raw_rows_by_provider: dict[str, list[dict]] = {}
		for r in rows:
			raw_rows_by_provider.setdefault(r["provider"], []).append(r)

		final_providers: list[dict] = []
		for prov in after_connected:
			# Revalidate connection fingerprint for EVERY provider (both cached and newly
			# fetched) before caching or returning to prevent stale account leakage.
			if after_fps.get(prov) != initial_fps.get(prov):
				new_key = _provider_cache_key(site, scope, prov, after_fps[prov])
				_hit, new_acc_rows, _, _, _ = _read_cached_provider_accounts_state(new_key, prov, after_ts)
				final_providers.extend(new_acc_rows.values())
				continue

			cached_acc_map = results_by_prov.get(prov) or {}
			cached_wfa_map = wfa_by_prov.get(prov) or {}
			cached_known_map = known_by_prov.get(prov) or {}

			if prov not in missed:
				for acc_id, cached_row in cached_acc_map.items():
					valid_cached = _drop_expired_windows(
						cached_row, after_ts, window_fetched_at=cached_wfa_map.get(acc_id, {})
					)
					if valid_cached is not None:
						valid_cached["_window_fetched_at"] = dict(cached_wfa_map.get(acc_id, {}))
						final_providers.append(valid_cached)
				continue

			prov_raw_rows = raw_rows_by_provider.get(prov, [])
			raw_by_acc = {(r.get("account_id") or ""): r for r in prov_raw_rows}
			all_named_upstream = bool(raw_by_acc) and "" not in raw_by_acc
			candidate_ids = [
				aid
				for aid in dict.fromkeys(
					[*cached_acc_map.keys(), *cached_known_map.keys(), *raw_by_acc.keys()]
				)
				if not (aid == "" and all_named_upstream)
			]
			if not candidate_ids:
				candidate_ids = [""]

			key = _provider_cache_key(site, scope, prov, after_fps[prov])
			cache_entries: list[dict] = []
			for acc_id in candidate_ids:
				raw_row = raw_by_acc.get(acc_id)
				fresh_row = _drop_expired_windows(raw_row, after_ts) if raw_row is not None else None
				raw_had_expired = bool(
					raw_row is not None
					and (fresh_row is None or len(fresh_row["windows"]) < len(raw_row.get("windows") or {}))
				)
				merged_row, merged_wfa, all_known, retry_after = _merge_provider_windows(
					fresh_row=fresh_row,
					raw_had_expired=raw_had_expired,
					cached_row=cached_acc_map.get(acc_id),
					cached_wfa=cached_wfa_map.get(acc_id, {}),
					known_windows=cached_known_map.get(acc_id, []),
					now_ts=after_ts,
				)
				if merged_row is None:
					continue
				cache_entries.append(
					{
						"row": merged_row,
						"window_fetched_at": merged_wfa,
						"known_windows": all_known,
						"retry_after": retry_after,
					}
				)
				merged_row["_fetched_at"] = (
					after_ts if fresh_row else max(merged_wfa.values(), default=after_ts)
				)
				merged_row["_window_fetched_at"] = dict(merged_wfa)
				final_providers.append(merged_row)

			_write_cached_provider_accounts(key, cache_entries, after_ts)

		return _output(final_providers, after_counts)
