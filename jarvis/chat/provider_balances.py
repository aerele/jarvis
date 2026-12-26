"""Live API credit balances and key spending limits for supported providers.

Only queries providers with verified programmatic endpoints using the workspace's
authorized credentials in ``Jarvis Settings``. Platform-wide keys (such as Admin STT
OpenRouter keys) are never read or exposed here.

Permissions:
- Ordinary members do not receive workspace financial balances.
- Jarvis Admins and System Managers receive normalized, secret-free balance and
  key-limit data for authorized workspace accounts.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import secrets
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from email.utils import parsedate_to_datetime
from urllib.parse import urlparse

import frappe

from jarvis.chat import link_fetch
from jarvis.chat.provider_capabilities import (
	all_provider_capabilities,
	canonical_provider,
	get_provider_capability,
)
from jarvis.permissions import has_jarvis_admin_access

_PY_LOG = logging.getLogger(__name__)

CACHE_KEY = "jarvis:provider-balances"
CACHE_TTL_S = 180
FAILED_TTL_S = 60
MAX_WORKERS = 4
REQUEST_TIMEOUT_S = 8
MAX_RESPONSE_BYTES = 262144

_MOONSHOT_HOSTS = {
	"api.moonshot.ai": ("https://api.moonshot.ai", "USD"),
	"api.moonshot.cn": ("https://api.moonshot.cn", "CNY"),
}


def _warn(msg: str) -> None:
	try:
		frappe.logger("jarvis.usage").warning(msg, exc_info=True)
	except Exception:
		_PY_LOG.warning(msg, exc_info=True)


def _site_name() -> str:
	return str(getattr(frappe.local, "site", None) or "default")


def _digest(value: str) -> str:
	if not value:
		return ""
	return hashlib.sha256(value.encode("utf-8")).hexdigest()[:24]


def _iso_utc(ts: float | None) -> str | None:
	if ts is None or ts <= 0:
		return None
	return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def _dec(value) -> Decimal | None:
	"""Parse a finite Decimal from JSON scalar; reject booleans, NaN, Infinity, junk."""
	if value is None or isinstance(value, bool):
		return None
	if isinstance(value, float) and not math.isfinite(value):
		return None
	try:
		d = Decimal(str(value).strip()) if isinstance(value, str) else Decimal(str(value))
	except (InvalidOperation, ValueError, TypeError):
		return None
	if not d.is_finite():
		return None
	return d


def _dec_num(d: Decimal | None) -> float | None:
	if d is None or not d.is_finite():
		return None
	val = float(d)
	return 0.0 if val == 0 else val


def _parse_retry_after(
	headers: dict | None, default: int = FAILED_TTL_S, *, now_ts: float | None = None
) -> int:
	if not isinstance(headers, dict):
		return default
	raw = None
	for k, v in headers.items():
		if str(k).lower() == "retry-after":
			raw = v
			break
	if raw is None:
		return default
	text = str(raw).strip()
	if not text:
		return default
	try:
		secs = int(float(text))
		if math.isfinite(secs):
			return min(3600, max(5, secs))
	except (ValueError, TypeError, OverflowError):
		pass
	try:
		dt = parsedate_to_datetime(text)
		if dt is not None:
			if dt.tzinfo is None:
				dt = dt.replace(tzinfo=timezone.utc)
			ref = time.time() if now_ts is None else now_ts
			delta = int(math.ceil(dt.timestamp() - ref))
			return min(3600, max(5, delta))
	except (ValueError, TypeError, OverflowError):
		pass
	return default


_PROVIDER_BILLING_ACCOUNT_KEYS: dict[str, tuple[str, ...]] = {
	# Authoritative billing-account / organization identifiers per provider.
	# Key ownership fields (creator_id, owner_id, user_id) are deliberately excluded:
	# one user may create or manage multiple financially independent accounts.
	"openrouter": (
		"billing_account_id",
		"billingAccountId",
		"organization_id",
		"organizationId",
		"org_id",
		"orgId",
	),
	"deepseek": ("billing_account_id", "billingAccountId"),
	"moonshot": ("billing_account_id", "billingAccountId"),
}


def _extract_billing_account_id(acc: dict, *payloads: dict | None) -> str | None:
	"""Derive an opaque billing-account ID only from an authoritative provider-specific
	billing identifier. Never treats key-ownership IDs (creator_id, owner_id, user_id)
	or unverified settings references (account_ref) as shared billing identity."""
	raw_id: str | None = None
	cfg_ref = str(acc.get("billing_account_id") or "").strip()
	if cfg_ref:
		raw_id = cfg_ref

	if not raw_id:
		prov = str(acc.get("provider") or "").strip().lower()
		allowed_keys = _PROVIDER_BILLING_ACCOUNT_KEYS.get(prov, ("billing_account_id", "billingAccountId"))
		# Iterate keys in strict priority order across all payloads so an explicit
		# billing_account_id always takes precedence over a broader organization_id.
		for k in allowed_keys:
			for payload in payloads:
				if not isinstance(payload, dict):
					continue
				val = payload.get(k)
				if isinstance(val, bool) or val is None:
					continue
				text = str(val).strip()
				if not text or len(text) > 128:
					continue
				low = text.lower()
				if low.startswith(("sk-", "or-", "bearer ")) or "..." in text:
					continue
				raw_id = text
				break
			if raw_id:
				break

	if not raw_id:
		return None
	return _digest(f"{acc['provider']}:{acc['target_base']}:{raw_id}")[:16]


def _safe_label(raw: str | None, fallback: str) -> str:
	if not isinstance(raw, str):
		return fallback
	text = raw.strip()
	if not text or len(text) > 40:
		return fallback
	low = text.lower()
	if low.startswith(("sk-", "or-", "bearer ")) or "..." in text:
		return fallback
	return text


def _field(obj, name: str, default=""):
	if hasattr(obj, "get"):
		val = obj.get(name)
		return default if val is None else val
	val = getattr(obj, name, default)
	return default if val is None else val


def _clear_local_settings_cache() -> None:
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


def _trusted_target(provider: str, base_url: str) -> tuple[str, str]:
	"""Return ``(trusted_base_url, default_currency)`` controlled by the adapter."""
	if provider == "openrouter":
		return "https://openrouter.ai", "USD"
	if provider == "deepseek":
		return "https://api.deepseek.com", "USD"
	if provider == "moonshot":
		try:
			host = (urlparse((base_url or "").strip()).hostname or "").lower()
		except ValueError:
			host = ""
		if host in _MOONSHOT_HOSTS:
			return _MOONSHOT_HOSTS[host]
		return _MOONSHOT_HOSTS["api.moonshot.ai"]
	return "", ""


def _resolve_api_accounts() -> list[dict]:
	"""Resolve deduplicated workspace API-key accounts for balance-capable providers.

	Secret digests are kept internal for deduplication and cache keys and are never
	returned to callers.
	"""
	from jarvis.jarvis.pool_serialize import (
		_get_password,
		normalize_provider,
		stored_api_keys_by_provider,
	)

	_clear_local_settings_cache()
	try:
		settings = frappe.get_cached_doc("Jarvis Settings")
	except Exception:
		return []

	models = settings.get("models") or []
	grouped: dict[tuple[str, str, str], dict] = {}

	if models:
		fallback_keys = stored_api_keys_by_provider(models)
		for m in models:
			if not _field(m, "enabled", 1):
				continue
			cred = str(_field(m, "credential_type", "api_key") or "api_key").strip()
			if cred != "api_key":
				continue
			raw_prov = str(_field(m, "provider", "") or "").strip()
			prov = canonical_provider(raw_prov)
			cap = get_provider_capability(prov)
			if not (cap.supports_api_balance or cap.supports_key_limit):
				continue
			secret = _get_password(m, "api_key")
			if not secret:
				secret = fallback_keys.get(normalize_provider(raw_prov), "")
			if not secret:
				continue
			base_url = str(_field(m, "base_url", "") or "").strip()
			target_base, default_currency = _trusted_target(prov, base_url)
			if not target_base:
				continue
			# Do not treat unverified account_ref as a billing account identifier;
			# only explicit billing_account_id carries verified billing-account semantics.
			cfg_ref = str(_field(m, "billing_account_id", "") or "").strip()
			secret_digest = _digest(secret)
			dedup_key = (prov, target_base, secret_digest)
			model_name = str(_field(m, "model", "") or "").strip()
			if dedup_key not in grouped:
				grouped[dedup_key] = {
					"provider": prov,
					"display_name": cap.display_name,
					"target_base": target_base,
					"default_currency": default_currency,
					"secret": secret,
					"secret_digest": secret_digest,
					"billing_account_id": cfg_ref,
					"models": [],
				}
			elif cfg_ref and not grouped[dedup_key]["billing_account_id"]:
				grouped[dedup_key]["billing_account_id"] = cfg_ref
			if model_name and model_name not in grouped[dedup_key]["models"]:
				grouped[dedup_key]["models"].append(model_name)
	else:
		auth_mode = str(getattr(settings, "llm_auth_mode", "") or "api_key").strip() or "api_key"
		if auth_mode == "api_key":
			prov = canonical_provider(getattr(settings, "llm_provider", ""))
			cap = get_provider_capability(prov)
			if cap.supports_api_balance or cap.supports_key_limit:
				secret = _get_password(settings, "llm_api_key")
				if secret:
					base_url = str(getattr(settings, "llm_base_url", "") or "").strip()
					target_base, default_currency = _trusted_target(prov, base_url)
					if target_base:
						secret_digest = _digest(secret)
						dedup_key = (prov, target_base, secret_digest)
						model_name = str(getattr(settings, "llm_model", "") or "").strip()
						grouped[dedup_key] = {
							"provider": prov,
							"display_name": cap.display_name,
							"target_base": target_base,
							"default_currency": default_currency,
							"secret": secret,
							"secret_digest": secret_digest,
							"billing_account_id": "",
							"models": [model_name] if model_name else [],
						}

	site = _site_name()
	accounts = list(grouped.values())
	counts_by_prov: dict[str, int] = {}
	for acc in accounts:
		counts_by_prov[acc["provider"]] = counts_by_prov.get(acc["provider"], 0) + 1

	seen_ordinals: dict[str, int] = {}
	for acc in accounts:
		p = acc["provider"]
		idx = seen_ordinals.get(p, 0) + 1
		seen_ordinals[p] = idx
		# Stable opaque identifier bound to site, provider, host, and credential digest
		# so account replacement or sibling reordering never reuses an unrelated accountId.
		opaque = _digest(f"{site}:{p}:{acc['target_base']}:{acc['secret_digest']}")[:12]
		acc["account_id"] = f"{p}:{opaque}"
		acc["default_label"] = f"Workspace account {idx}" if counts_by_prov[p] > 1 else "Workspace account"
	return accounts


def _generation_key(site: str) -> str:
	return f"{CACHE_KEY}:gen:{site}"


def _cache_get(key: str):
	try:
		try:
			return frappe.cache.get_value(key, use_local_cache=False)
		except TypeError:
			return frappe.cache.get_value(key)
	except Exception:
		_warn("provider balances cache read failed")
		return None


def _cache_set(key: str, value, expires_in_sec: int) -> None:
	try:
		frappe.cache.set_value(key, value, expires_in_sec=expires_in_sec)
	except Exception:
		_warn("provider balances cache write failed")


def _cache_generation(site: str) -> str:
	gen = _cache_get(_generation_key(site))
	return str(gen) if gen else "0"


def invalidate_provider_balance_cache() -> None:
	"""Rotate the site-scoped cache generation so stale provider balances are dropped."""
	site = _site_name()
	try:
		frappe.cache.set_value(_generation_key(site), secrets.token_hex(8), expires_in_sec=86400 * 7)
	except Exception:
		_warn("provider balances cache invalidation failed")


def _account_fingerprint(site: str, gen: str, acc: dict) -> str:
	payload = repr(
		(
			site,
			gen,
			acc["provider"],
			acc["target_base"],
			acc["secret_digest"],
			acc.get("billing_account_id") or "",
		)
	)
	return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def _account_cache_key(site: str, provider: str, fingerprint: str) -> str:
	return f"{CACHE_KEY}:{site}:{provider}:{fingerprint}"


def _fetch_lock(site: str):
	@contextmanager
	def _cm():
		from jarvis._redis_lock import redis_lock

		cm = redis_lock(f"provider-balances:{site}", timeout_s=30, blocking_timeout_s=10.0)
		try:
			acquired = bool(cm.__enter__())
		except Exception:
			_warn("provider balances lock unavailable")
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


def _http_get_json(url: str, secret: str) -> tuple[int, dict, dict | None]:
	try:
		status, headers, raw = link_fetch.request_pinned(
			url,
			method="GET",
			headers={"Authorization": f"Bearer {secret}", "Accept": "application/json"},
			timeout=REQUEST_TIMEOUT_S,
			max_bytes=MAX_RESPONSE_BYTES,
		)
	except link_fetch.LinkFetchError:
		return 0, {}, None
	except Exception:
		return 0, {}, None
	try:
		parsed = json.loads(raw.decode("utf-8"))
	except (UnicodeDecodeError, ValueError, TypeError):
		return status, headers, None
	if not isinstance(parsed, dict):
		return status, headers, None
	return status, headers, parsed


def _parse_openrouter_key_data(data: dict) -> dict | None:
	"""Parse OpenRouter ``/api/v1/key`` data without inferring unlimited on missing fields
	or substituting lifetime usage into periodic limits."""
	has_limit_field = "limit" in data
	raw_limit = data.get("limit")
	limit = _dec(raw_limit)
	limit_remaining = _dec(data.get("limit_remaining"))

	limit_reset_raw = data.get("limit_reset")
	limit_reset_clean = limit_reset_raw.strip().lower() if isinstance(limit_reset_raw, str) else ""
	if limit_reset_raw is None or (isinstance(limit_reset_raw, str) and not limit_reset_clean):
		period: str | None = "all_time"
		used = _dec(data.get("usage"))
	elif limit_reset_clean in ("daily", "weekly", "monthly"):
		period = limit_reset_clean
		used = _dec(data.get(f"usage_{limit_reset_clean}"))
	else:
		# Unrecognized/invalid reset window: never substitute lifetime `usage`.
		period = None
		used = None

	if limit is not None and limit >= 0:
		if limit_remaining is None and used is not None:
			limit_remaining = limit - used
		return {
			"limit": _dec_num(limit),
			"used": _dec_num(used),
			"remaining": _dec_num(limit_remaining),
			"currency": "USD",
			"unit": "currency",
			"period": period,
			"unlimited": False,
			"resetsAt": None,
		}

	if has_limit_field and raw_limit is None:
		return {
			"limit": None,
			"used": _dec_num(used),
			"remaining": None,
			"currency": "USD",
			"unit": "currency",
			"period": period,
			"unlimited": True,
			"resetsAt": None,
		}

	if limit_remaining is not None or used is not None:
		return {
			"limit": None,
			"used": _dec_num(used),
			"remaining": _dec_num(limit_remaining),
			"currency": "USD",
			"unit": "currency",
			"period": period,
			"unlimited": False,
			"resetsAt": None,
		}

	return None


def _build_openrouter_row(acc: dict, key_state: dict, credits_state: dict) -> dict:
	key_status = key_state.get("status") or "unavailable"
	cred_status = credits_state.get("status") or "unavailable"
	balance = credits_state.get("balance")
	spending_limit = key_state.get("spendingLimit")
	label = _safe_label(key_state.get("label"), acc["default_label"])
	billing_acct_id = credits_state.get("_billing_account_id") or key_state.get("_billing_account_id")

	if key_status == "not_authorized" and balance is None:
		overall_status = "not_authorized"
	elif balance is not None or spending_limit is not None:
		if cred_status in ("temporarily_unavailable", "rate_limited") or key_status in (
			"temporarily_unavailable",
			"rate_limited",
		):
			overall_status = "partial"
		else:
			overall_status = "available"
	elif key_status == "rate_limited" or cred_status == "rate_limited":
		overall_status = "rate_limited"
	elif key_status == "temporarily_unavailable" or cred_status == "temporarily_unavailable":
		overall_status = "temporarily_unavailable"
	else:
		overall_status = "unavailable"

	fetched_stamps = [
		float(s)
		for s in (key_state.get("fetched_at"), credits_state.get("fetched_at"))
		if isinstance(s, (int, float)) and s > 0
	]
	retry_deadlines = [
		float(st["expires_at"])
		for st in (key_state, credits_state)
		if st.get("status") in ("temporarily_unavailable", "rate_limited")
		and isinstance(st.get("expires_at"), (int, float))
	]
	ref_now = time.time()
	retry_after_secs = max(5, math.ceil(min(retry_deadlines) - ref_now)) if retry_deadlines else None

	row = {
		"provider": "openrouter",
		"displayName": acc["display_name"],
		"accountId": acc["account_id"],
		"accountLabel": label,
		"scope": "workspace",
		"credentialType": "api_key",
		"models": list(acc["models"]),
		"status": overall_status,
		"balanceStatus": cred_status,
		"balance": balance,
		"balances": [balance] if balance is not None else [],
		"spendingLimit": spending_limit,
		"isFreeTier": key_state.get("isFreeTier"),
		"expiresAt": None,
		"updatedAt": _iso_utc(max(fetched_stamps)) if fetched_stamps else None,
		"retryable": bool(retry_deadlines),
		"retryAfterSeconds": retry_after_secs,
		"billingIdentityVerified": bool(billing_acct_id),
	}
	if billing_acct_id:
		row["_billing_account_id"] = billing_acct_id
	return row


def _fetch_openrouter(
	acc: dict, *, now_ts: float | None = None, cached_entry: dict | None = None
) -> tuple[dict, int, dict]:
	"""Query OpenRouter ``/api/v1/key`` and ``/api/v1/credits`` with independent rate-limit/cache state."""
	ref_ts = time.time() if now_ts is None else now_ts
	secret = acc["secret"]
	base = acc["target_base"]

	cached_key = cached_entry.get("key_state") if isinstance(cached_entry, dict) else None
	cached_credits = cached_entry.get("credits_state") if isinstance(cached_entry, dict) else None
	credits_state: dict | None = None

	if isinstance(cached_key, dict) and float(cached_key.get("expires_at") or 0.0) > ref_ts:
		key_state = dict(cached_key)
	else:
		key_status, key_headers, key_body = _http_get_json(f"{base}/api/v1/key", secret)
		after_key_ts = time.time()
		if key_status in (401, 403):
			key_state = {
				"status": "not_authorized",
				"expires_at": after_key_ts + CACHE_TTL_S,
				"label": None,
				"spendingLimit": None,
				"isFreeTier": None,
				"_billing_account_id": _extract_billing_account_id(acc),
				"fetched_at": after_key_ts,
			}
			credits_state = {
				"status": "not_authorized",
				"expires_at": after_key_ts + CACHE_TTL_S,
				"balance": None,
				"_billing_account_id": _extract_billing_account_id(acc),
				"fetched_at": after_key_ts,
			}
		elif key_status == 429:
			k_ttl = _parse_retry_after(key_headers, now_ts=after_key_ts)
			key_state = {
				"status": "rate_limited",
				"expires_at": after_key_ts + k_ttl,
				"label": None,
				"spendingLimit": None,
				"isFreeTier": None,
				"_billing_account_id": _extract_billing_account_id(acc),
				"fetched_at": after_key_ts,
			}
		elif 200 <= key_status < 300 and key_body is not None:
			data = key_body.get("data") if isinstance(key_body.get("data"), dict) else key_body
			if isinstance(data, dict):
				spending_limit = _parse_openrouter_key_data(data)
				billing_id = _extract_billing_account_id(acc, data, key_body)
				is_free = (
					bool(data.get("is_free_tier")) if isinstance(data.get("is_free_tier"), bool) else None
				)
				key_state = {
					"status": "available" if spending_limit is not None else "unavailable",
					"expires_at": after_key_ts + CACHE_TTL_S,
					"label": _safe_label(data.get("name"), None),
					"spendingLimit": spending_limit,
					"isFreeTier": is_free,
					"_billing_account_id": billing_id,
					"fetched_at": after_key_ts,
				}
			else:
				key_state = {
					"status": "temporarily_unavailable",
					"expires_at": after_key_ts + FAILED_TTL_S,
					"label": None,
					"spendingLimit": None,
					"isFreeTier": None,
					"_billing_account_id": _extract_billing_account_id(acc),
					"fetched_at": after_key_ts,
				}
		else:
			key_state = {
				"status": "temporarily_unavailable",
				"expires_at": after_key_ts + FAILED_TTL_S,
				"label": None,
				"spendingLimit": None,
				"isFreeTier": None,
				"_billing_account_id": _extract_billing_account_id(acc),
				"fetched_at": after_key_ts,
			}

	if credits_state is None:
		if isinstance(cached_credits, dict) and float(cached_credits.get("expires_at") or 0.0) > ref_ts:
			credits_state = dict(cached_credits)
		else:
			cred_status, cred_headers, cred_body = _http_get_json(f"{base}/api/v1/credits", secret)
			after_cred_ts = time.time()
			if cred_status in (401, 403):
				credits_state = {
					"status": "not_authorized",
					"expires_at": after_cred_ts + CACHE_TTL_S,
					"balance": None,
					"_billing_account_id": _extract_billing_account_id(acc),
					"fetched_at": after_cred_ts,
				}
			elif cred_status == 429:
				c_ttl = _parse_retry_after(cred_headers, now_ts=after_cred_ts)
				credits_state = {
					"status": "rate_limited",
					"expires_at": after_cred_ts + c_ttl,
					"balance": None,
					"_billing_account_id": _extract_billing_account_id(acc),
					"fetched_at": after_cred_ts,
				}
			elif 200 <= cred_status < 300 and isinstance(cred_body, dict):
				cdata = cred_body.get("data") if isinstance(cred_body.get("data"), dict) else cred_body
				balance = None
				if isinstance(cdata, dict):
					total_credits = _dec(cdata.get("total_credits"))
					total_usage = _dec(cdata.get("total_usage"))
					if total_credits is not None and total_usage is not None:
						balance = {
							"remaining": _dec_num(total_credits - total_usage),
							"totalCredits": _dec_num(total_credits),
							"totalUsage": _dec_num(total_usage),
							"currency": "USD",
							"unit": "currency",
							"type": "prepaid_credit",
						}
				billing_id = _extract_billing_account_id(
					acc, cdata if isinstance(cdata, dict) else None, cred_body
				)
				c_status = "available" if balance is not None else "unavailable"
				c_ttl = CACHE_TTL_S if balance is not None else FAILED_TTL_S
				credits_state = {
					"status": c_status,
					"expires_at": after_cred_ts + c_ttl,
					"balance": balance,
					"_billing_account_id": billing_id,
					"fetched_at": after_cred_ts,
				}
			else:
				credits_state = {
					"status": "temporarily_unavailable",
					"expires_at": after_cred_ts + FAILED_TTL_S,
					"balance": None,
					"_billing_account_id": _extract_billing_account_id(acc),
					"fetched_at": after_cred_ts,
				}

	row = _build_openrouter_row(acc, key_state, credits_state)
	done_ts = time.time()
	max_expires_at = max(float(key_state["expires_at"]), float(credits_state["expires_at"]))
	ttl = max(1, math.ceil(max_expires_at - done_ts))
	cache_payload = {
		"provider": "openrouter",
		"row": row,
		"key_state": key_state,
		"credits_state": credits_state,
		"expires_at": max_expires_at,
	}
	return row, ttl, cache_payload


def _fetch_deepseek(acc: dict) -> tuple[dict, int]:
	"""Query DeepSeek ``GET https://api.deepseek.com/user/balance``."""
	status, headers, body = _http_get_json(f"{acc['target_base']}/user/balance", acc["secret"])
	if status in (401, 403):
		return _status_row(acc, "not_authorized", retryable=False), CACHE_TTL_S
	if status == 429:
		retry_s = _parse_retry_after(headers)
		return _status_row(acc, "rate_limited", retryable=True, retry_after_s=retry_s), retry_s
	if status < 200 or status >= 300 or body is None:
		return _status_row(
			acc, "temporarily_unavailable", retryable=True, retry_after_s=FAILED_TTL_S
		), FAILED_TTL_S

	infos = body.get("balance_infos")
	if not isinstance(infos, list):
		return _status_row(acc, "unavailable", retryable=False), FAILED_TTL_S

	balances: list[dict] = []
	for item in infos:
		if not isinstance(item, dict):
			continue
		currency = str(item.get("currency") or "").strip().upper()
		if not currency or len(currency) > 10:
			continue
		total = _dec(item.get("total_balance"))
		if total is None:
			continue
		granted = _dec(item.get("granted_balance"))
		topped_up = _dec(item.get("topped_up_balance"))
		balances.append(
			{
				"remaining": _dec_num(total),
				"granted": _dec_num(granted),
				"toppedUp": _dec_num(topped_up),
				"currency": currency,
				"unit": "currency",
				"type": "prepaid_credit",
			}
		)

	if not balances:
		return _status_row(acc, "unavailable", retryable=False), FAILED_TTL_S

	primary = next((b for b in balances if b["currency"] == "USD"), balances[0])
	is_avail = body.get("is_available")
	billing_id = _extract_billing_account_id(acc, body)
	row = {
		"provider": "deepseek",
		"displayName": acc["display_name"],
		"accountId": acc["account_id"],
		"accountLabel": acc["default_label"],
		"scope": "workspace",
		"credentialType": "api_key",
		"models": list(acc["models"]),
		"status": "available",
		"balanceStatus": "available",
		"isAvailable": bool(is_avail) if isinstance(is_avail, bool) else None,
		"balance": primary,
		"balances": balances,
		"spendingLimit": None,
		"expiresAt": None,
		"retryable": False,
		"retryAfterSeconds": None,
		"billingIdentityVerified": bool(billing_id),
	}
	if billing_id:
		row["_billing_account_id"] = billing_id
	return row, CACHE_TTL_S


def _fetch_moonshot(acc: dict) -> tuple[dict, int]:
	"""Query Moonshot ``GET /v1/users/me/balance``."""
	status, headers, body = _http_get_json(f"{acc['target_base']}/v1/users/me/balance", acc["secret"])
	if status in (401, 403):
		return _status_row(acc, "not_authorized", retryable=False), CACHE_TTL_S
	if status == 429:
		retry_s = _parse_retry_after(headers, now_ts=time.time())
		return _status_row(acc, "rate_limited", retryable=True, retry_after_s=retry_s), retry_s
	if status < 200 or status >= 300 or body is None:
		return _status_row(
			acc, "temporarily_unavailable", retryable=True, retry_after_s=FAILED_TTL_S
		), FAILED_TTL_S

	code = body.get("code")
	if code is not None and not isinstance(code, bool) and code != 0:
		return _status_row(acc, "unavailable", retryable=False), FAILED_TTL_S

	data = body.get("data")
	if not isinstance(data, dict):
		return _status_row(acc, "unavailable", retryable=False), FAILED_TTL_S

	avail = _dec(data.get("available_balance"))
	if avail is None:
		return _status_row(acc, "unavailable", retryable=False), FAILED_TTL_S

	voucher = _dec(data.get("voucher_balance"))
	cash = _dec(data.get("cash_balance"))
	entry = {
		"remaining": _dec_num(avail),
		"granted": _dec_num(voucher),
		"toppedUp": _dec_num(cash),
		"currency": acc["default_currency"] or "USD",
		"unit": "currency",
		"type": "prepaid_credit",
	}
	billing_id = _extract_billing_account_id(acc, data, body)
	row = {
		"provider": "moonshot",
		"displayName": acc["display_name"],
		"accountId": acc["account_id"],
		"accountLabel": acc["default_label"],
		"scope": "workspace",
		"credentialType": "api_key",
		"models": list(acc["models"]),
		"status": "available",
		"balanceStatus": "available",
		"balance": entry,
		"balances": [entry],
		"spendingLimit": None,
		"expiresAt": None,
		"retryable": False,
		"retryAfterSeconds": None,
		"billingIdentityVerified": bool(billing_id),
	}
	if billing_id:
		row["_billing_account_id"] = billing_id
	return row, CACHE_TTL_S


def _status_row(
	acc: dict,
	status: str,
	*,
	retryable: bool | None = None,
	retry_after_s: int | None = None,
) -> dict:
	if retryable is None:
		retryable = status in ("temporarily_unavailable", "rate_limited")
	return {
		"provider": acc["provider"],
		"displayName": acc["display_name"],
		"accountId": acc["account_id"],
		"accountLabel": acc["default_label"],
		"scope": "workspace",
		"credentialType": "api_key",
		"models": list(acc["models"]),
		"status": status,
		"balanceStatus": status,
		"balance": None,
		"balances": [],
		"spendingLimit": None,
		"expiresAt": None,
		"retryable": bool(retryable),
		"retryAfterSeconds": retry_after_s if retryable else None,
		"billingIdentityVerified": bool(acc.get("billing_account_id")),
	}


def _fetch_one(
	acc: dict, *, now_ts: float | None = None, cached_entry: dict | None = None
) -> tuple[dict, int, dict | None]:
	prov = acc["provider"]
	if prov == "openrouter":
		return _fetch_openrouter(acc, now_ts=now_ts, cached_entry=cached_entry)
	if prov == "deepseek":
		row, ttl = _fetch_deepseek(acc)
		return row, ttl, None
	if prov == "moonshot":
		row, ttl = _fetch_moonshot(acc)
		return row, ttl, None
	return _status_row(acc, "unsupported"), CACHE_TTL_S, None


def _sync_account_meta(row: dict, acc: dict) -> dict:
	out = dict(row)
	out["accountId"] = acc["account_id"]
	out["models"] = list(acc["models"])
	label = out.get("accountLabel") or ""
	if label in ("Workspace account", "") or label.startswith("Workspace account "):
		out["accountLabel"] = acc["default_label"]
	return out


def _read_cached_entries(
	accounts: list[dict], site: str, gen: str, now_ts: float
) -> tuple[dict[str, dict], list[dict], dict[str, dict]]:
	cached_by_fp: dict[str, dict] = {}
	missed: list[dict] = []
	partial_by_fp: dict[str, dict] = {}

	for acc in accounts:
		fp = _account_fingerprint(site, gen, acc)
		key = _account_cache_key(site, acc["provider"], fp)
		cached = _cache_get(key)
		if not isinstance(cached, dict):
			missed.append(acc)
			continue

		if (
			acc["provider"] == "openrouter"
			and isinstance(cached.get("key_state"), dict)
			and isinstance(cached.get("credits_state"), dict)
		):
			ks = cached["key_state"]
			cs = cached["credits_state"]
			key_fresh = float(ks.get("expires_at") or 0.0) > now_ts
			cred_fresh = float(cs.get("expires_at") or 0.0) > now_ts
			if key_fresh and cred_fresh and isinstance(cached.get("row"), dict):
				cached_by_fp[fp] = _sync_account_meta(cached["row"], acc)
			else:
				partial_by_fp[fp] = cached
				missed.append(acc)
			continue

		if (
			isinstance(cached.get("row"), dict)
			and isinstance(cached.get("expires_at"), (int, float))
			and float(cached["expires_at"]) > now_ts
		):
			cached_by_fp[fp] = _sync_account_meta(cached["row"], acc)
		else:
			missed.append(acc)

	return cached_by_fp, missed, partial_by_fp


def _deduplicate_account_balances(rows: list[dict]) -> list[dict]:
	"""Deduplicate shared account-level credit balances ONLY when two keys share an
	authoritative billing-account identity, while keeping every individual key's
	spendingLimit separate. Keys without a verified billing identity are preserved
	independently without deduplication."""
	seen_accounts: dict[tuple[str, str], str] = {}
	out: list[dict] = []
	for raw in rows:
		row = dict(raw)
		billing_id = row.pop("_billing_account_id", None)
		has_balance = row.get("balance") is not None or bool(row.get("balances"))
		verified = bool(billing_id and isinstance(billing_id, str))
		row["billingIdentityVerified"] = verified
		if verified:
			bkey = (row.get("provider") or "", billing_id)
			if bkey in seen_accounts:
				if has_balance:
					row["balance"] = None
					row["balances"] = []
					row["balanceDeduplicated"] = True
					row["sharedAccountId"] = seen_accounts[bkey]
					if row.get("spendingLimit") is None and row.get("status") == "available":
						row["status"] = "deduplicated"
			elif has_balance:
				seen_accounts[bkey] = row.get("accountId") or ""
		out.append(row)
	return out


def _balance_response(
	*,
	providers: list[dict],
	authorized: bool,
	caps: dict,
	accounts: list[dict] | None = None,
) -> dict:
	configured = sorted({acc["provider"] for acc in (accounts or [])}) if authorized else []
	return {
		"providers": providers,
		"authorized": authorized,
		"capabilities": caps,
		"configuredProviders": configured,
		"hasBalanceProviders": bool(configured),
		"updatedAt": _latest_updated_at(providers),
		"cacheTtlSeconds": CACHE_TTL_S,
	}


def get_provider_balances(*, user: str | None = None) -> dict:
	"""Return authorized live API credit balances and key spending limits."""
	caller = user or frappe.session.user
	caps = all_provider_capabilities()
	if not has_jarvis_admin_access(caller):
		return _balance_response(providers=[], authorized=False, caps=caps)

	accounts = _resolve_api_accounts()
	if not accounts:
		return _balance_response(providers=[], authorized=True, caps=caps, accounts=[])

	site = _site_name()
	gen = _cache_generation(site)
	now_ts = time.time()
	cached_by_fp, missed, _ = _read_cached_entries(accounts, site, gen, now_ts)

	if not missed:
		rows = _deduplicate_account_balances(
			[
				cached_by_fp[fp]
				for acc in accounts
				if (fp := _account_fingerprint(site, gen, acc)) in cached_by_fp
			]
		)
		return _balance_response(providers=rows, authorized=True, caps=caps, accounts=accounts)

	with _fetch_lock(site) as acquired:
		now_ts = time.time()
		accounts = _resolve_api_accounts()
		if not accounts:
			return _balance_response(providers=[], authorized=True, caps=caps, accounts=[])
		gen = _cache_generation(site)
		cached_by_fp, missed, partial_by_fp = _read_cached_entries(accounts, site, gen, now_ts)
		if not missed or not acquired:
			rows = _deduplicate_account_balances(
				[
					cached_by_fp[fp]
					for acc in accounts
					if (fp := _account_fingerprint(site, gen, acc)) in cached_by_fp
				]
			)
			return _balance_response(providers=rows, authorized=True, caps=caps, accounts=accounts)

		missed_with_fp = [(acc, _account_fingerprint(site, gen, acc)) for acc in missed]
		fetched_by_fp: dict[str, tuple[dict, int, dict | None]] = {}
		if len(missed_with_fp) == 1:
			acc, fp = missed_with_fp[0]
			fetched_by_fp[fp] = _fetch_one(acc, now_ts=now_ts, cached_entry=partial_by_fp.get(fp))
		else:
			with ThreadPoolExecutor(max_workers=min(MAX_WORKERS, len(missed_with_fp))) as pool:
				futures = {
					fp: (acc, pool.submit(_fetch_one, acc, now_ts=now_ts, cached_entry=partial_by_fp.get(fp)))
					for acc, fp in missed_with_fp
				}
				for fp, (acc, fut) in futures.items():
					try:
						fetched_by_fp[fp] = fut.result()
					except Exception:
						fetched_by_fp[fp] = (
							_status_row(
								acc, "temporarily_unavailable", retryable=True, retry_after_s=FAILED_TTL_S
							),
							FAILED_TTL_S,
							None,
						)

		after_ts = time.time()
		after_accounts = _resolve_api_accounts()
		after_gen = _cache_generation(site)

		final_rows: list[dict] = []
		for acc in after_accounts:
			fp = _account_fingerprint(site, after_gen, acc)
			if fp in cached_by_fp:
				final_rows.append(_sync_account_meta(cached_by_fp[fp], acc))
				continue

			if fp in fetched_by_fp:
				row, ttl, custom_cache = fetched_by_fp[fp]
				row = _sync_account_meta(row, acc)
				if not row.get("updatedAt"):
					row["updatedAt"] = _iso_utc(after_ts)
				key = _account_cache_key(site, acc["provider"], fp)
				if isinstance(custom_cache, dict):
					cache_doc = dict(custom_cache)
					cache_doc["row"] = row
					_cache_set(key, cache_doc, ttl)
				else:
					_cache_set(key, {"row": row, "expires_at": after_ts + ttl}, ttl)
				final_rows.append(row)
			else:
				# Account changed while in flight: check if new account already has a cache hit.
				hit_map, _, _ = _read_cached_entries([acc], site, after_gen, after_ts)
				if fp in hit_map:
					final_rows.append(hit_map[fp])

		deduped = _deduplicate_account_balances(final_rows)
		return _balance_response(providers=deduped, authorized=True, caps=caps, accounts=after_accounts)


def _latest_updated_at(rows: list[dict]) -> str | None:
	stamps = [r.get("updatedAt") for r in rows if isinstance(r, dict) and r.get("updatedAt")]
	return max(stamps) if stamps else None
