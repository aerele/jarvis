"""API credit balances and key spending limits of the workspace's own API keys, for
Settings -> Usage.

``read_provider_balances`` only reads the cache. ``refresh_provider_balances`` is the
background job that decrypts the keys and asks the providers (see ``usage_limits_cache``).
Only providers with a documented endpoint are asked, always at their own fixed address.
Platform keys (such as the admin's voice-typing key) are never read.

Members get no balances: they are the workspace's money. Jarvis Admins and System Managers do.
"""

import json
import math
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from email.utils import parsedate_to_datetime
from urllib.parse import urlparse

from jarvis.chat import link_fetch
from jarvis.chat.provider_capabilities import canonical_provider, get_provider_capability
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

READING = "api-credit"
CACHE_TTL_S = 180
FAILED_TTL_S = 60
MAX_RETRY_AFTER_S = 3600
# Older amounts stay on the page, with their time, while newer ones are read.
KEEP_S = MAX_RETRY_AFTER_S
MAX_WORKERS = 4
REQUEST_TIMEOUT_S = 8
MAX_RESPONSE_BYTES = 262144
RETRYABLE = ("rate_limited", "temporarily_unavailable")
# What the user's own Retry asks again. A 429 says itself how long to wait.
FAILED = ("temporarily_unavailable", "unavailable")


def read_provider_balances(user: str, *, retry: bool = False) -> dict:
	"""The balances already in the cache, without reading a key or calling a provider.
	``refreshing`` is true when a job is reading newer ones: ask again shortly."""
	out = {
		"providers": [],
		"authorized": has_jarvis_admin_access(user),
		"hasBalanceProviders": False,
		"refreshing": False,
		"updatedAt": None,
		"cacheTtlSeconds": CACHE_TTL_S,
	}
	if not out["authorized"]:
		return out
	settings, key = settings_and_key(READING)
	if not _api_key_models(settings):
		return out
	reading, out["refreshing"] = read_or_queue(
		key, "jarvis.chat.provider_balances.refresh_provider_balances", retry=retry
	)
	out["providers"] = reading.get("rows", [])
	out["hasBalanceProviders"] = bool(out["providers"]) or not reading or reading["failed"]
	out["updatedAt"] = max((r["updatedAt"] for r in out["providers"]), default=None)
	return out


def refresh_provider_balances() -> None:
	"""Background job: ask for what is due and store the reading."""
	settings, key = settings_and_key(READING)
	old = cache_get(key) or {}
	try:
		reading = _new_reading(settings, old.get("answers", {}))
	except Exception:
		# Caught here because Frappe's own job log would list the local variables, keys included.
		log_failure(READING, "API credit could not be read")
		now = time.time()
		reading = {**old, "read_at": now, "due_at": now + FAILED_TTL_S, "failed": True}
	cache_set(key, reading, KEEP_S)


def _new_reading(settings, old: dict[str, dict]) -> dict:
	accounts = _accounts(settings)
	now = time.time()
	answers, due = {}, []
	for acc in accounts:
		for path in ENDPOINTS[acc["provider"]]:
			ref = acc["account_id"] + path
			answer = old.get(ref)
			# A failed answer is asked again; one with a time to wait (429) is not.
			if answer and answer["expires_at"] > now and answer["status"] not in FAILED:
				answers[ref] = answer
			else:
				due.append((ref, acc, path))
	if due:
		with ThreadPoolExecutor(max_workers=min(MAX_WORKERS, len(due))) as pool:
			for (ref, _acc, _path), answer in zip(
				due, pool.map(lambda d: _ask(d[1], d[2]), due), strict=True
			):
				answers[ref] = answer

	now = time.time()
	rows = [
		_row(acc, [answers[acc["account_id"] + p] for p in ENDPOINTS[acc["provider"]]]) for acc in accounts
	]
	return {
		"read_at": now,
		"due_at": min((a["expires_at"] for a in answers.values()), default=now + CACHE_TTL_S),
		"failed": any(a["status"] in FAILED for a in answers.values()),
		"answers": answers,
		"rows": _show_shared_credit_once(rows),
	}


# ---- The workspace's keys ---------------------------------------------------


def _api_key_models(settings) -> list[dict]:
	"""The enabled API-key models of providers whose credit can be read, from plain fields only."""
	rows = settings.get("models") or []
	if rows:
		models = [
			{"doc": m, "field": "api_key", "provider": m.provider, "base_url": m.base_url, "model": m.model}
			for m in rows
			if m.enabled and (m.credential_type or "api_key") == "api_key"
		]
	elif (settings.llm_auth_mode or "api_key") == "api_key":
		# The older single connection, used when no models are set up.
		models = [
			{
				"doc": settings,
				"field": "llm_api_key",
				"provider": settings.llm_provider,
				"base_url": settings.llm_base_url,
				"model": settings.llm_model,
			}
		]
	else:
		models = []
	return [m for m in models if canonical_provider(m["provider"]) in ENDPOINTS]


def _accounts(settings) -> list[dict]:
	"""One entry per distinct key, with the key itself. Only the job calls this."""
	from jarvis.jarvis.pool_serialize import _get_password, normalize_provider, stored_api_keys_by_provider

	stored = stored_api_keys_by_provider(settings.get("models"))
	found: dict[str, dict] = {}
	for m in _api_key_models(settings):
		# A row without its own key uses the one stored for its provider.
		secret = _get_password(m["doc"], m["field"]) or stored.get(normalize_provider(m["provider"]))
		if not secret:
			continue
		provider = canonical_provider(m["provider"])
		base, currency = _trusted_target(provider, m["base_url"])
		account_id = f"{provider}:{digest(f'{base}:{secret}')[:12]}"
		acc = found.setdefault(
			account_id,
			{
				"account_id": account_id,
				"provider": provider,
				"base": base,
				"currency": currency,
				"secret": secret,
				"models": [],
			},
		)
		if m["model"] and m["model"] not in acc["models"]:
			acc["models"].append(m["model"])
	for provider in {acc["provider"] for acc in found.values()}:
		same = [acc for acc in found.values() if acc["provider"] == provider]
		for i, acc in enumerate(same, 1):
			acc["label"] = f"Workspace account {i}" if len(same) > 1 else "Workspace account"
	return list(found.values())


def _trusted_target(provider: str, base_url: str | None) -> tuple[str, str]:
	"""``(address, currency)``: fixed here, so a key is never sent to an address from Settings."""
	if provider == "openrouter":
		return "https://openrouter.ai", "USD"
	if provider == "deepseek":
		return "https://api.deepseek.com", "USD"
	try:
		host = (urlparse((base_url or "").strip()).hostname or "").lower()
	except ValueError:
		host = ""
	if host == "api.moonshot.cn":
		return "https://api.moonshot.cn", "CNY"
	return "https://api.moonshot.ai", "USD"


# ---- Asking a provider ------------------------------------------------------


def _ask(acc: dict, path: str) -> dict:
	"""One endpoint's answer: ``status``, the row fields it gives, and how long it holds."""
	status, headers, body = _http_get_json(f"{acc['base']}{path}", acc["secret"])
	fields, now = {}, time.time()
	if status in (401, 403):
		state, ttl = "not_authorized", CACHE_TTL_S
	elif status == 429:
		state, ttl = "rate_limited", _retry_after(headers, now)
	elif not 200 <= status < 300 or body is None:
		state, ttl = "temporarily_unavailable", FAILED_TTL_S
	else:
		fields = ENDPOINTS[acc["provider"]][path](body, acc["currency"])
		state, ttl = ("available", CACHE_TTL_S) if fields else ("unavailable", FAILED_TTL_S)
	return {"status": state, "fields": fields, "read_at": now, "expires_at": now + ttl}


def _http_get_json(url: str, secret: str) -> tuple[int, dict, dict | None]:
	try:
		status, headers, raw = link_fetch.request_pinned(
			url,
			method="GET",
			headers={"Authorization": f"Bearer {secret}", "Accept": "application/json"},
			timeout=REQUEST_TIMEOUT_S,
			max_bytes=MAX_RESPONSE_BYTES,
		)
	except Exception:
		return 0, {}, None
	try:
		body = json.loads(raw.decode("utf-8"))
	except (UnicodeDecodeError, ValueError):
		body = None
	return status, headers or {}, body if isinstance(body, dict) else None


def _retry_after(headers: dict, now: float) -> int:
	"""Seconds to wait from a ``Retry-After`` header (a number or a date), within limits."""
	text = next((str(v).strip() for k, v in headers.items() if str(k).lower() == "retry-after"), "")
	try:
		wait = float(text)
	except ValueError:
		try:
			at = parsedate_to_datetime(text)
		except (TypeError, ValueError):
			return FAILED_TTL_S
		wait = (at if at.tzinfo else at.replace(tzinfo=timezone.utc)).timestamp() - now
	if math.isnan(wait):
		return FAILED_TTL_S
	return math.ceil(min(MAX_RETRY_AFTER_S, max(5, wait)))


# ---- Reading the answers ----------------------------------------------------


def _dec(value) -> Decimal | None:
	"""A finite amount from a JSON number or string; None for anything else."""
	if isinstance(value, bool) or not isinstance(value, int | float | str):
		return None
	try:
		amount = Decimal(str(value).strip())
	except InvalidOperation:
		return None
	return amount if amount.is_finite() else None


def _num(amount: Decimal | None) -> float | None:
	return None if amount is None else float(amount) or 0.0


def _data(body: dict) -> dict:
	return body["data"] if isinstance(body.get("data"), dict) else {}


def _balance(currency: str, remaining: Decimal, **parts) -> dict:
	return {
		"remaining": _num(remaining),
		"currency": currency,
		**{k: _num(_dec(v)) for k, v in parts.items()},
	}


def _openrouter_key(body: dict, currency: str) -> dict:
	"""``/api/v1/key``: the key's own spending limit, and the organization it belongs to."""
	data = _data(body)
	limit, remaining = _dec(data.get("limit")), _dec(data.get("limit_remaining"))
	reset = data.get("limit_reset")
	if not reset:
		period, used = "all_time", _dec(data.get("usage"))
	elif reset in ("daily", "weekly", "monthly"):
		period, used = reset, _dec(data.get(f"usage_{reset}"))
	else:  # never show the lifetime spend as if it were this window's
		period, used = None, None
	if limit is not None and limit < 0:
		limit = None
	if limit is not None and remaining is None and used is not None:
		remaining = limit - used
	# Only an explicit null means no limit; a missing field means we do not know.
	unlimited = "limit" in data and data["limit"] is None
	if limit is None and remaining is None and used is None and not unlimited:
		return {}
	return {
		"spendingLimit": {
			"limit": _num(limit),
			"used": _num(used),
			"remaining": None if unlimited else _num(remaining),
			"currency": currency,
			"period": period,
			"unlimited": unlimited,
		},
		"organization": digest(data.get("organization_id")),
	}


def _openrouter_credits(body: dict, currency: str) -> dict:
	data = _data(body)
	bought, used = _dec(data.get("total_credits")), _dec(data.get("total_usage"))
	return {"balances": [_balance(currency, bought - used)]} if None not in (bought, used) else {}


def _deepseek_balance(body: dict, currency: str) -> dict:
	infos = body.get("balance_infos")
	balances = [
		_balance(i["currency"], total, granted=i.get("granted_balance"), toppedUp=i.get("topped_up_balance"))
		for i in (infos if isinstance(infos, list) else [])
		if isinstance(i, dict)
		and i.get("currency") in ("USD", "CNY")
		and (total := _dec(i.get("total_balance"))) is not None
	]
	return {"balances": sorted(balances, key=lambda b: b["currency"] != "USD")} if balances else {}


def _moonshot_balance(body: dict, currency: str) -> dict:
	data = _data(body)
	available = _dec(data.get("available_balance"))
	if body.get("code") or available is None:
		return {}
	parts = {"granted": data.get("voucher_balance"), "toppedUp": data.get("cash_balance")}
	return {"balances": [_balance(currency, available, **parts)]}


# The balance endpoint is the last one of each provider.
ENDPOINTS = {
	"openrouter": {"/api/v1/key": _openrouter_key, "/api/v1/credits": _openrouter_credits},
	"deepseek": {"/user/balance": _deepseek_balance},
	"moonshot": {"/v1/users/me/balance": _moonshot_balance},
}


def _row(acc: dict, answers: list[dict]) -> dict:
	"""What the page shows for one key. Nothing in it is secret."""
	fields = {k: v for a in answers for k, v in a["fields"].items()}
	statuses = [a["status"] for a in answers]
	waiting = [a for a in answers if a["status"] in RETRYABLE]
	if fields:
		status = "partial" if waiting else "available"
	elif statuses[0] == "not_authorized":
		status = "not_authorized"
	else:
		status = next((s for s in RETRYABLE if s in statuses), "unavailable")
	read_at = max(a["read_at"] for a in answers)
	balances = fields.get("balances", [])
	return {
		"provider": acc["provider"],
		"displayName": get_provider_capability(acc["provider"]).display_name,
		"accountId": acc["account_id"],
		"accountLabel": acc["label"],
		"models": acc["models"],
		"status": status,
		"balanceStatus": statuses[-1],
		"balance": balances[0] if balances else None,
		"balances": balances,
		"spendingLimit": fields.get("spendingLimit"),
		"organization": fields.get("organization"),
		"updatedAt": iso_utc(read_at),
		"retryable": bool(waiting),
		"retryAfterSeconds": max(5, math.ceil(min(a["expires_at"] for a in waiting) - read_at))
		if waiting
		else None,
	}


def _show_shared_credit_once(rows: list[dict]) -> list[dict]:
	"""Keys of one OpenRouter organization share its credit: show it on the first key only, so
	it does not look like twice the money. Each key keeps its own spending limit."""
	seen = set()
	for row in rows:
		organization = row.pop("organization")
		if not organization or not row["balances"]:
			continue
		if organization in seen:
			row.update(balance=None, balances=[], balanceDeduplicated=True)
		seen.add(organization)
	return rows
