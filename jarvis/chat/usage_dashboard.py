"""Aggregated usage analytics dashboard read model.

Adds up per-turn token, cache, cost-estimate, provider, model, agent-profile,
daily, and skill breakdowns for ``Settings -> Usage``. The database does the
adding: one grouped query per (day, model, agent, provider), never a read of
every turn.

Permissions:
- Ordinary members (``require_jarvis_access``) only ever read their OWN turns
  and conversations (``scope="me"``).
- Admins / System Managers (``has_jarvis_admin_access``) may additionally pass
  ``scope="workspace"`` to view tenant-wide usage across all users.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation

import frappe
from frappe.query_builder import Order
from frappe.query_builder.functions import Coalesce, Count, Max, Min, Sum
from pypika.functions import Date as SqlDate
from pypika.functions import NullIf
from pypika.terms import Case

from jarvis.chat import pricing, usage
from jarvis.chat.provider_capabilities import (
	_PROVIDER_ALIASES,
	canonical_provider,
	get_provider_capability,
	is_numbered_pool_api_provider,
)
from jarvis.permissions import has_jarvis_admin_access

# 90 days is the longest window: every page open aggregates the whole window.
PERIOD_DAYS: dict[str, int] = {
	"7d": 7,
	"30d": 30,
	"90d": 90,
}

TURN_USAGE = "Jarvis Turn Usage"
CHAT_TURN = "Jarvis Chat Turn"
CHAT_MESSAGE = "Jarvis Chat Message"
CONVERSATION = "Jarvis Conversation"

_UNPRICED_SELF_HOSTED_PROVIDERS: frozenset[str] = frozenset({"ollama", "vllm"})

# Fallback API rates (USD per 1M input / output tokens) used ONLY when the
# admin model catalog carries no price (e.g. subscription-tier models in
# test/default catalogs) so API-equivalent cost estimates work.
_FALLBACK_RATES_PER_1M: tuple[tuple[str, tuple[float, float]], ...] = (
	("claude-opus-4", (15.0, 75.0)),
	("claude-sonnet-4", (3.0, 15.0)),
	("claude-3-7-sonnet", (3.0, 15.0)),
	("claude-3-5-sonnet", (3.0, 15.0)),
	("claude-3-5-haiku", (0.8, 4.0)),
	("claude-haiku-4", (1.0, 5.0)),
	("claude-", (3.0, 15.0)),
	("gpt-5.4-mini", (0.4, 1.6)),
	("gpt-5", (2.5, 10.0)),
	("gpt-4.1-mini", (0.4, 1.6)),
	("gpt-4.1", (2.0, 8.0)),
	("gpt-4o-mini", (0.15, 0.6)),
	("gpt-4o", (2.5, 10.0)),
	("o4-mini", (1.1, 4.4)),
	("o3-mini", (1.1, 4.4)),
	("o3", (2.0, 8.0)),
	("gemini-2.5-flash", (0.15, 0.6)),
	("gemini-2.5-pro", (1.25, 10.0)),
	("gemini-", (1.25, 5.0)),
	("grok-3-mini", (0.3, 0.5)),
	("grok-", (3.0, 15.0)),
	("deepseek-", (0.27, 1.1)),
)


def _normalize_provider(raw: str | None) -> str:
	return canonical_provider(raw)


_SUBSCRIPTION_RUNTIME_PROVIDERS: frozenset[str] = frozenset(
	{"anthropic_cli", "claude-cli", "openai-codex", "cliproxy-subs"}
)
_API_KEY_ONLY_PROVIDERS: frozenset[str] = frozenset(
	{
		"openrouter",
		"google",
		"deepseek",
		"mistral",
		"groq",
		"together",
		"zai",
		"fireworks",
		"cohere",
		"perplexity",
		"azure_openai",
		"aws_bedrock",
		"google_vertex",
	}
)


def _infer_auth_mode(
	row: dict,
	*,
	provider_cost_count: int = 0,
	provider_cost_usd=None,
) -> str:
	"""Determine execution credential mode from historical row fields only.

	Never infers authentication mode from model names or current settings so
	historical cost attribution remains immutable when configuration changes.
	"""
	rec_auth = str(row.get("recorded_auth_mode") or "").strip().lower()
	if rec_auth in ("subscription", "oauth"):
		return "subscription"
	if rec_auth == "api_key":
		return "api_key"
	if rec_auth == "local":
		return "local"

	raw_rec_prov = str(row.get("recorded_provider") or "").strip().lower()
	if raw_rec_prov in _SUBSCRIPTION_RUNTIME_PROVIDERS:
		return "subscription"
	if is_numbered_pool_api_provider(raw_rec_prov):
		return "api_key"
	if provider_cost_count > 0 and provider_cost_usd is not None:
		return "api_key"
	if raw_rec_prov:
		canon = _normalize_provider(raw_rec_prov)
		if canon in _API_KEY_ONLY_PROVIDERS:
			return "api_key"
	return "unknown"


def _infer_provider(
	model_id: str,
	catalog_providers: dict[str, str],
	settings_providers: dict[str, str],
	*,
	recorded_provider: str | None = None,
) -> str:
	if not model_id or model_id == usage.POOL_VIRTUAL_MODEL:
		return "pool"
	# 1. Historical per-turn provider recorded on the assistant message takes precedence
	#    over current configuration and catalog defaults so routing changes never rewrite history.
	if recorded_provider and recorded_provider.strip():
		norm = _normalize_provider(recorded_provider)
		if norm != "other":
			return norm
	# 2. Current active Jarvis Settings routing/provider mapping beats generic catalog developer
	#    (e.g. a Claude model routed via OpenRouter or a custom endpoint).
	if model_id in settings_providers:
		norm = _normalize_provider(settings_providers[model_id])
		if norm != "other":
			return norm
	# 3. Admin model catalog attribution.
	if model_id in catalog_providers:
		norm = _normalize_provider(catalog_providers[model_id])
		if norm != "other":
			return norm
	# 4. Explicit "<provider>/<model>" slug prefix when the prefix is a known provider.
	if "/" in model_id:
		prefix, _ = model_id.split("/", 1)
		pl = prefix.strip().lower()
		if pl in _PROVIDER_ALIASES:
			return _PROVIDER_ALIASES[pl]
	# 5. Model-family fallback for unattributed historical rows.
	low = model_id.lower()
	if "claude" in low:
		return "anthropic"
	if low.startswith(("gpt-", "o1", "o3", "o4")):
		return "openai"
	if "gemini" in low:
		return "google"
	if "grok" in low:
		return "xai"
	if "deepseek" in low:
		return "deepseek"
	if "kimi" in low or "moonshot" in low:
		return "moonshot"
	if "mistral" in low or "mixtral" in low:
		return "mistral"
	return "other"


def _catalog_and_settings_context() -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
	"""Best-effort metadata from model catalog & Jarvis Settings:
	- catalog_providers: {model_id: provider_id}
	- settings_providers: {model_id: provider}
	- subscription_upstreams: {provider_key: upstream} for connected subscriptions
	"""
	catalog_providers: dict[str, str] = {}
	try:
		from jarvis import admin_client

		for prov in admin_client.get_model_catalog() or []:
			pid = (prov or {}).get("provider_id") or ""
			for m in (prov or {}).get("models") or []:
				mid = (m or {}).get("model_id")
				if mid and pid and mid not in catalog_providers:
					catalog_providers[mid] = pid
	except Exception:
		frappe.logger("jarvis.usage").warning("usage dashboard catalog lookup failed", exc_info=True)

	settings_providers, subscription_upstreams = settings_model_providers()
	return catalog_providers, settings_providers, subscription_upstreams


def _settings_auth_context() -> tuple[dict[str, str], dict[str, str], set[str]]:
	"""From enabled models (or legacy direct OAuth/API key) in Jarvis Settings, best-effort:
	- ``{model_id: provider}``
	- ``{provider_key: upstream}`` for subscriptions with connected credentials
	- ``set`` of canonical providers with configured API-key entries
	"""
	settings_providers: dict[str, str] = {}
	subscription_upstreams: dict[str, str] = {}
	api_key_providers: set[str] = set()
	try:
		from jarvis.jarvis.pool_serialize import _model_accounts

		settings = frappe.get_cached_doc("Jarvis Settings")
		models = settings.get("models") or []
		for m in models:
			if not getattr(m, "enabled", 1):
				continue
			mid = (getattr(m, "model", "") or "").strip()
			cred = (getattr(m, "credential_type", "api_key") or "api_key").strip()
			if cred == "subscription":
				accounts = _model_accounts(m)
				if not accounts:
					continue
				for acc in accounts:
					upstream = (
						acc.get("upstream") if hasattr(acc, "get") else getattr(acc, "upstream", "")
					) or ""
					prov = _normalize_provider(upstream or getattr(m, "provider", ""))
					if mid and prov != "other" and mid not in settings_providers:
						settings_providers[mid] = prov
					if prov != "other":
						subscription_upstreams.setdefault(prov, upstream or prov)
			else:
				prov = _normalize_provider(getattr(m, "provider", ""))
				if prov != "other":
					api_key_providers.add(prov)
				if mid and prov != "other":
					settings_providers.setdefault(mid, prov)

		if not models:
			auth_mode = (getattr(settings, "llm_auth_mode", "") or "").strip()
			mid = (getattr(settings, "llm_model", "") or "").strip()
			prov = _normalize_provider(getattr(settings, "llm_provider", ""))
			if auth_mode in ("oauth", "subscription") and getattr(settings, "llm_oauth_connected_at", None):
				if prov != "other":
					subscription_upstreams.setdefault(prov, getattr(settings, "llm_provider", "") or prov)
					if mid:
						settings_providers.setdefault(mid, prov)
			elif auth_mode == "api_key" and mid and prov != "other":
				api_key_providers.add(prov)
				settings_providers.setdefault(mid, prov)
	except Exception:
		frappe.logger("jarvis.usage").warning("usage dashboard settings lookup failed", exc_info=True)
	return settings_providers, subscription_upstreams, api_key_providers


def settings_model_providers() -> tuple[dict[str, str], dict[str, str]]:
	"""From enabled models (or legacy direct OAuth) in Jarvis Settings, best-effort:
	- ``{model_id: provider}``
	- ``{provider_key: upstream}`` for subscriptions with connected credentials
	"""
	settings_providers, subscription_upstreams, _ = _settings_auth_context()
	return settings_providers, subscription_upstreams


def _openrouter_references(catalog: list) -> dict[str, dict]:
	"""Dashboard-only reference prices for unpriced OpenAI subscription models.

	Match exact SKUs in the tenant catalog. Never infer a price from a sibling
	variant or make these estimates available to billing or snapshot writers.
	"""
	subscriptions = set()
	references = {}
	for provider in catalog:
		if not isinstance(provider, dict) or not provider.get("enabled", True):
			continue
		pid = provider.get("provider_id")
		if pid not in ("openai", "openrouter"):
			continue
		for entry in provider.get("models") or []:
			if not isinstance(entry, dict) or not entry.get("enabled", True):
				continue
			mid = entry.get("model_id")
			if not isinstance(mid, str) or not mid or entry.get("is_free"):
				continue
			if pid == "openai":
				if entry.get("tier") == "subscription":
					subscriptions.add(mid)
				continue
			if not mid.startswith("openai/") or entry.get("tier", "api_key") != "api_key":
				continue
			if str(entry.get("currency") or "USD").upper() != "USD":
				continue
			prices = (entry.get("input_price_per_1m_usd"), entry.get("output_price_per_1m_usd"))
			if any(isinstance(v, bool) for v in prices):
				continue
			try:
				rates = [Decimal(str(v)) for v in prices]
			except InvalidOperation:
				continue
			if all(v.is_finite() and v > 0 for v in rates):
				references[mid.removeprefix("openai/")] = entry
	return {mid: entry for mid, entry in references.items() if mid in subscriptions}


def _rates_for_model(model_id: str, *, provider: str = "other") -> tuple[tuple[float, float] | None, bool]:
	"""Return ``(rates, is_free)`` where ``rates`` is ``(input_per_1m, output_per_1m)`` or ``None``."""
	if not model_id or model_id == usage.POOL_VIRTUAL_MODEL:
		return None, False
	resolved = pricing.resolve_model_pricing(
		model_id,
		provider=provider,
	)
	if not resolved.is_priced:
		return None, False
	return (float(resolved.input_per_1m or 0), float(resolved.output_per_1m or 0)), resolved.is_free


def _estimate_turn_cost(
	model_id: str,
	tokens_in: int,
	tokens_out: int,
	cache_read: int,
	cache_write: int,
	*,
	provider: str = "other",
) -> float | None:
	rates = pricing.resolve_model_pricing(
		model_id,
		provider=provider,
		input_tokens=int(tokens_in or 0) + int(cache_read or 0) + int(cache_write or 0),
	)
	bd = pricing.calculate_cost_decimal(
		uncached_input=int(tokens_in or 0),
		output=int(tokens_out or 0),
		cache_read=int(cache_read or 0),
		cache_write=int(cache_write or 0),
		rates=rates,
	)
	return float(bd.total_cost) if bd.total_cost is not None else None


def _agent_label(agent_id: str) -> str:
	raw = (agent_id or "").strip()
	if not raw or raw == "full":
		return "Main Assistant"
	if raw == "background":
		return "Background AI"
	if raw.startswith("role-"):
		parts = [
			p.upper() if p.lower() in ("hr", "crm", "erp", "ap", "ar") else p.capitalize()
			for p in raw[5:].replace("+", "_").split("_")
			if p
		]
		return " + ".join(parts) if parts else raw
	return raw


def _canonical_agent_id(raw: str | None, *, profile_tier: str = "", usage_kind: str = "") -> str:
	val = (raw or "").strip()
	kind = (usage_kind or "").strip().lower()
	tier = (profile_tier or "").strip().lower()
	if kind in ("auxiliary_user", "auxiliary_workspace") or tier == "auxiliary" or val.startswith("aux:"):
		return "background"
	if not val or val in ("full", "main"):
		return "full"
	return val


def _parse_agent_filter(agent_id: str | None) -> str:
	raw = (agent_id or "").strip()
	if not raw or raw == "all":
		return ""
	if raw.lower() in ("background", "auxiliary"):
		return "background"
	if raw.startswith("aux:"):
		return raw
	return _canonical_agent_id(raw)


def _grouped_row(*, day: str, model: str, tokens_in: int, tokens_out: int) -> frappe._dict:
	"""Deprecated helper shape retained only for backwards compatibility in tests."""
	return frappe._dict(
		{
			"day": day,
			"model": model,
			"profile_agent_id": "",
			"recorded_provider": "",
			"turns": 1,
			"tokens_in": tokens_in,
			"tokens_out": tokens_out,
			"cache_read": 0,
			"cache_write": 0,
			"cache_reported": 0,
			"missing_turns": 0 if (tokens_in or tokens_out) else 1,
			"estimated_turns": 0,
			"first_at": None,
			"last_at": None,
		}
	)


def _fallback_model_usage_rows(*, user: str, is_workspace: bool, fallback_day: str) -> list[dict]:
	"""Legacy monthly rows are NEVER injected into daily/historical series."""
	return []


def _legacy_monthly_summary(*, user: str, is_workspace: bool) -> dict | None:
	"""Read current-month aggregate counters from ``Jarvis User Model Usage`` separately
	from historical turn-level analytics (never mapped onto fake dates or turns)."""
	month_key = usage.current_month_key()
	try:
		if is_workspace:
			rows = usage.tenant_wide_per_model_tokens(month_key)
			pairs = [(r.get("model"), r.get("in_"), r.get("out_")) for r in rows]
		else:
			from jarvis.chat import user_settings_api

			rows = user_settings_api._per_model_rows(user)
			pairs = [
				(r.get("model"), r.get("month_input_tokens"), r.get("month_output_tokens")) for r in rows
			]
	except Exception:
		frappe.logger("jarvis.usage").warning("legacy monthly usage read failed", exc_info=True)
		return None

	models: list[dict] = []
	total_in = 0
	total_out = 0
	for model, t_in, t_out in pairs:
		mi = int(t_in or 0)
		mo = int(t_out or 0)
		if mi + mo > 0:
			total_in += mi
			total_out += mo
			models.append(
				{
					"model": (model or "").strip() or "unknown",
					"inputTokens": mi,
					"outputTokens": mo,
					"totalTokens": mi + mo,
				}
			)
	if total_in + total_out <= 0:
		return None
	return {
		"month": month_key,
		"scope": "workspace" if is_workspace else "me",
		"inputTokens": total_in,
		"outputTokens": total_out,
		"totalTokens": total_in + total_out,
		"models": sorted(models, key=lambda r: r["totalTokens"], reverse=True),
		"note": "Monthly counters only; daily, cost, and agent breakdowns require turn-level records.",
	}


def _scoped(q, table, *, user: str, is_workspace: bool):
	"""Limit a ``Jarvis Turn Usage`` query to the caller's own rows, or authorized
	workspace rows (verified user-owned + explicitly workspace-owned auxiliary)."""
	has_scope = _tu_has_col("attribution_scope")
	has_kind = _tu_has_col("usage_kind")
	if is_workspace:
		cond = table.user != ""
		if has_scope and has_kind:
			cond = (
				cond | (table.attribution_scope == "workspace") | (table.usage_kind == "auxiliary_workspace")
			)
		elif has_scope:
			cond = cond | (table.attribution_scope == "workspace")
		elif has_kind:
			cond = cond | (table.usage_kind == "auxiliary_workspace")
		return q.where(cond)

	cond = table.user == user
	if has_scope:
		cond = cond & (Coalesce(table.attribution_scope, "") != "workspace")
	if has_kind:
		cond = cond & (Coalesce(table.usage_kind, "") != "auxiliary_workspace")
	return q.where(cond)


def _aux_table_condition(table):
	# NOT(NULL OR FALSE) is NULL. Normalize optional legacy fields before
	# negating this predicate for interactive agent filters.
	cond = Coalesce(table.profile_agent_id, "").like("aux:%")
	if _tu_has_col("profile_tier"):
		cond = cond | (Coalesce(table.profile_tier, "") == "auxiliary")
	if _tu_has_col("usage_kind"):
		cond = cond | Coalesce(table.usage_kind, "").isin(["auxiliary_user", "auxiliary_workspace"])
	return cond


def _agent_condition(table, agent_filter: str):
	is_aux = _aux_table_condition(table)
	if agent_filter == "background":
		return is_aux
	if agent_filter == "full":
		return (~is_aux) & (
			(table.profile_agent_id == "")
			| table.profile_agent_id.isnull()
			| table.profile_agent_id.isin(["full", "main"])
		)
	if agent_filter.startswith("aux:"):
		if _tu_has_col("auxiliary_feature"):
			return (table.profile_agent_id == agent_filter) | (table.auxiliary_feature == agent_filter[4:])
		return table.profile_agent_id == agent_filter
	return (~is_aux) & (table.profile_agent_id == agent_filter)


def _tu_has_col(col: str) -> bool:
	try:
		return bool(frappe.db.has_column(TURN_USAGE, col))
	except Exception:
		return False


def _turn_groups(
	*, user: str, is_workspace: bool, start_date, end_date, agent_filter: str
) -> list[frappe._dict]:
	"""Per (day, model, agent, recorded_provider, pricing_snapshot...) sums.

	Cost is linear within identical pricing/provider/tier groups, so aggregating
	in SQL by rate signature preserves exact historical per-request pricing
	without loading raw turns into Python."""
	tu = frappe.qb.DocType(TURN_USAGE)
	reported = tu.cache_reported == 1
	has_msg_provider = False
	try:
		has_msg_provider = bool(frappe.db.has_column(CHAT_MESSAGE, "provider"))
	except Exception:
		has_msg_provider = False

	has_tu_provider = _tu_has_col("recorded_provider")
	has_tu_auth_mode = _tu_has_col("recorded_auth_mode")
	has_reasoning = _tu_has_col("reasoning_tokens") and _tu_has_col("reasoning_reported")
	has_reasoning_inc = _tu_has_col("reasoning_included_in_output")
	has_add_reasoning = _tu_has_col("additional_reasoning_tokens")
	has_reasoning_mode = _tu_has_col("reasoning_inclusion_mode")
	has_usage_kind = _tu_has_col("usage_kind")
	has_profile_tier = _tu_has_col("profile_tier")
	has_tool_calls = _tu_has_col("tool_calls")
	has_measurement = _tu_has_col("measurement_status")
	has_pricing_snap = (
		_tu_has_col("pricing_recorded")
		and _tu_has_col("input_price_per_1m")
		and _tu_has_col("output_price_per_1m")
		and _tu_has_col("price_source")
		and _tu_has_col("price_currency")
	)
	has_cache_snap = _tu_has_col("cache_read_price_per_1m") and _tu_has_col("cache_write_price_per_1m")
	has_reason_snap = _tu_has_col("reasoning_price_per_1m")
	has_rate_flags = _tu_has_col("has_input_price") and _tu_has_col("has_output_price")
	has_cache_rate_flags = _tu_has_col("has_cache_read_price") and _tu_has_col("has_cache_write_price")
	has_reason_rate_flag = _tu_has_col("has_reasoning_price")
	has_cache_ttl = _tu_has_col("cache_ttl")
	has_tier_priced = _tu_has_col("service_tier_priced")
	has_provider_cost = _tu_has_col("provider_cost_reported") and _tu_has_col("provider_cost_usd")
	has_service_tier = _tu_has_col("service_tier")

	if has_measurement:
		missing_expr = (
			Case()
			.when(
				tu.measurement_status.isin(["missing", "partial", "inconsistent", "invalid"])
				| (
					(Coalesce(tu.measurement_status, "") == "")
					& (tu.tokens_in == 0)
					& (tu.tokens_out == 0)
					& ((tu.cache_reported == 0) | ((tu.cache_read == 0) & (tu.cache_write == 0)))
				),
				1,
			)
			.else_(0)
		)
	else:
		missing_expr = (
			Case()
			.when(
				(tu.tokens_in == 0)
				& (tu.tokens_out == 0)
				& ((tu.cache_reported == 0) | ((tu.cache_read == 0) & (tu.cache_write == 0))),
				1,
			)
			.else_(0)
		)

	is_aux_expr = _aux_table_condition(tu)
	select_cols = [
		tu.day,
		tu.model,
		tu.profile_agent_id,
		Count("*").as_("turns"),
		Sum(Case().when(is_aux_expr, 1).else_(0)).as_("auxiliary_turns"),
		Sum(Case().when(is_aux_expr, 0).else_(1)).as_("interactive_turns"),
		Sum(tu.tokens_in).as_("tokens_in"),
		Sum(tu.tokens_out).as_("tokens_out"),
		Sum(Case().when(reported, tu.cache_read).else_(0)).as_("cache_read"),
		Sum(Case().when(reported, tu.cache_write).else_(0)).as_("cache_write"),
		Max(tu.cache_reported).as_("cache_reported"),
		Sum(missing_expr).as_("missing_turns"),
		Sum(tu.tokens_out_estimated).as_("estimated_turns"),
		Min(tu.creation).as_("first_at"),
		Max(tu.creation).as_("last_at"),
	]
	if has_tool_calls:
		select_cols.append(
			Sum(Case().when(is_aux_expr, 0).else_(Coalesce(tu.tool_calls, 0))).as_("tool_calls")
		)

	q = frappe.qb.from_(tu)
	group_cols = [tu.day, tu.model, tu.profile_agent_id]
	if has_profile_tier:
		pt_expr = Coalesce(tu.profile_tier, "")
		select_cols.append(pt_expr.as_("profile_tier"))
		group_cols.append(pt_expr)
	if has_usage_kind:
		uk_expr = Coalesce(tu.usage_kind, "")
		select_cols.append(uk_expr.as_("usage_kind"))
		group_cols.append(uk_expr)

	if has_msg_provider:
		ct = frappe.qb.DocType(CHAT_TURN)
		am = frappe.qb.DocType(CHAT_MESSAGE)
		q = (
			q.left_join(ct)
			.on(ct.name == NullIf(tu.run_id, ""))
			.left_join(am)
			.on(am.name == ct.assistant_message)
		)
		if has_tu_provider:
			provider_expr = Coalesce(NullIf(tu.recorded_provider, ""), NullIf(am.provider, ""), "")
		else:
			provider_expr = Coalesce(am.provider, "")
		select_cols.append(provider_expr.as_("recorded_provider"))
		group_cols.append(provider_expr)
	elif has_tu_provider:
		provider_expr = Coalesce(tu.recorded_provider, "")
		select_cols.append(provider_expr.as_("recorded_provider"))
		group_cols.append(provider_expr)

	if has_tu_auth_mode:
		am_expr = Coalesce(tu.recorded_auth_mode, "")
		select_cols.append(am_expr.as_("recorded_auth_mode"))
		group_cols.append(am_expr)

	if has_reasoning:
		r_rep = tu.reasoning_reported == 1
		select_cols.append(Sum(Case().when(r_rep, tu.reasoning_tokens).else_(0)).as_("reasoning_tokens"))
		select_cols.append(Max(tu.reasoning_reported).as_("reasoning_reported"))
		if has_add_reasoning:
			if has_reasoning_mode and has_reasoning_inc:
				add_r_val = (
					Case()
					.when(
						(Coalesce(tu.reasoning_inclusion_mode, "") == "")
						& (Coalesce(tu.reasoning_included_in_output, 1) == 0)
						& (Coalesce(tu.additional_reasoning_tokens, 0) == 0),
						tu.reasoning_tokens,
					)
					.else_(Coalesce(tu.additional_reasoning_tokens, 0))
				)
			elif has_reasoning_inc:
				add_r_val = (
					Case()
					.when(
						(Coalesce(tu.reasoning_included_in_output, 1) == 0)
						& (Coalesce(tu.additional_reasoning_tokens, 0) == 0),
						tu.reasoning_tokens,
					)
					.else_(Coalesce(tu.additional_reasoning_tokens, 0))
				)
			else:
				add_r_val = Coalesce(tu.additional_reasoning_tokens, 0)
			select_cols.append(Sum(Case().when(r_rep, add_r_val).else_(0)).as_("additional_reasoning_tokens"))
		if has_reasoning_inc:
			select_cols.append(
				Coalesce(tu.reasoning_included_in_output, 1).as_("reasoning_included_in_output")
			)
			group_cols.append(Coalesce(tu.reasoning_included_in_output, 1))
		if has_reasoning_mode:
			rm_expr = Coalesce(tu.reasoning_inclusion_mode, "")
			select_cols.append(rm_expr.as_("reasoning_inclusion_mode"))
			group_cols.append(rm_expr)

	if has_service_tier:
		st_expr = Coalesce(tu.service_tier, "")
		select_cols.append(st_expr.as_("service_tier"))
		group_cols.append(st_expr)

	if has_pricing_snap:
		pr_expr = Coalesce(tu.pricing_recorded, 0)
		ps_expr = Coalesce(tu.price_source, "")
		pc_expr = Coalesce(NullIf(tu.price_currency, ""), "USD")
		pi_expr = tu.input_price_per_1m
		po_expr = tu.output_price_per_1m
		select_cols.extend(
			[
				pr_expr.as_("pricing_recorded"),
				ps_expr.as_("price_source"),
				pc_expr.as_("price_currency"),
				pi_expr.as_("input_price_per_1m"),
				po_expr.as_("output_price_per_1m"),
			]
		)
		group_cols.extend([pr_expr, ps_expr, pc_expr, pi_expr, po_expr])
		if has_cache_snap:
			select_cols.extend(
				[
					tu.cache_read_price_per_1m.as_("cache_read_price_per_1m"),
					tu.cache_write_price_per_1m.as_("cache_write_price_per_1m"),
				]
			)
			group_cols.extend([tu.cache_read_price_per_1m, tu.cache_write_price_per_1m])
		if has_reason_snap:
			select_cols.append(tu.reasoning_price_per_1m.as_("reasoning_price_per_1m"))
			group_cols.append(tu.reasoning_price_per_1m)
		if has_rate_flags:
			select_cols.extend(
				[
					tu.has_input_price.as_("has_input_price"),
					tu.has_output_price.as_("has_output_price"),
				]
			)
			group_cols.extend([tu.has_input_price, tu.has_output_price])
		if has_cache_rate_flags:
			select_cols.extend(
				[
					tu.has_cache_read_price.as_("has_cache_read_price"),
					tu.has_cache_write_price.as_("has_cache_write_price"),
				]
			)
			group_cols.extend([tu.has_cache_read_price, tu.has_cache_write_price])
		if has_reason_rate_flag:
			select_cols.append(tu.has_reasoning_price.as_("has_reasoning_price"))
			group_cols.append(tu.has_reasoning_price)
		if has_cache_ttl:
			cttl_expr = Coalesce(tu.cache_ttl, "")
			select_cols.append(cttl_expr.as_("cache_ttl"))
			group_cols.append(cttl_expr)
		if has_tier_priced:
			tp_expr = Coalesce(tu.service_tier_priced, 1)
			select_cols.append(tp_expr.as_("service_tier_priced"))
			group_cols.append(tp_expr)

	if has_provider_cost:
		pcr = (tu.provider_cost_reported == 1) & tu.provider_cost_usd.notnull()
		pcr_flag = Case().when(pcr, 1).else_(0)
		select_cols.append(pcr_flag.as_("has_provider_cost"))
		select_cols.append(Sum(pcr_flag).as_("provider_cost_count"))
		select_cols.append(Sum(Case().when(pcr, tu.provider_cost_usd).else_(0)).as_("provider_cost_usd"))
		group_cols.append(pcr_flag)

	q = q.select(*select_cols).where((tu.day >= start_date) & (tu.day <= end_date))
	q = _scoped(q, tu, user=user, is_workspace=is_workspace)
	if agent_filter:
		q = q.where(_agent_condition(tu, agent_filter))
	return q.groupby(*group_cols).run(as_dict=True)


def _available_agents(*, user: str, is_workspace: bool, start_date, end_date) -> list[dict]:
	"""Agents with usage in this window and scope (ignores the agent filter), for the dropdown."""
	tu = frappe.qb.DocType(TURN_USAGE)
	select_cols = [tu.profile_agent_id]
	if _tu_has_col("profile_tier"):
		select_cols.append(tu.profile_tier)
	if _tu_has_col("usage_kind"):
		select_cols.append(tu.usage_kind)
	q = (
		frappe.qb.from_(tu)
		.select(*select_cols)
		.distinct()
		.where((tu.day >= start_date) & (tu.day <= end_date))
	)
	ids = {
		_canonical_agent_id(
			r.profile_agent_id,
			profile_tier=r.get("profile_tier") or "",
			usage_kind=r.get("usage_kind") or "",
		)
		for r in _scoped(q, tu, user=user, is_workspace=is_workspace).run(as_dict=True)
	}
	return _sort_agents(ids)


def _sort_agents(ids: set[str]) -> list[dict]:
	agents = [{"id": aid, "label": _agent_label(aid)} for aid in ids]
	agents.sort(key=lambda a: (0 if a["id"] == "full" else (2 if a["id"] == "background" else 1), a["label"]))
	return agents


def _collection_bounds(*, user: str, is_workspace: bool):
	"""First and last recorded turn in this scope, for coverage metadata when the window is empty."""
	tu = frappe.qb.DocType(TURN_USAGE)
	q = frappe.qb.from_(tu).select(Min(tu.creation).as_("started"), Max(tu.creation).as_("updated"))
	rows = _scoped(q, tu, user=user, is_workspace=is_workspace).run(as_dict=True)
	return (rows[0].started, rows[0].updated) if rows else (None, None)


def _has_message_actor_column() -> bool:
	try:
		return bool(frappe.db.has_column(CHAT_MESSAGE, "actor"))
	except Exception:
		return False


def _has_message_col(col: str) -> bool:
	try:
		return bool(frappe.db.has_column(CHAT_MESSAGE, col))
	except Exception:
		return False


def _messages_by_day(
	*, user: str, is_workspace: bool, start_dt: str, end_dt: str
) -> tuple[dict[str, int], dict[str, int]]:
	"""Count user messages and delivered assistant replies with one grouped scan."""
	m = frappe.qb.DocType(CHAT_MESSAGE)
	day = SqlDate(m.creation)
	q = (
		frappe.qb.from_(m)
		.select(day.as_("day"), m.role, Count("*").as_("cnt"))
		.where(m.role.isin(["user", "assistant"]) & (m.creation >= start_dt) & (m.creation < end_dt))
	)
	if _has_message_col("hidden"):
		q = q.where(Coalesce(m.hidden, 0) == 0)

	asst_valid = m.role == "assistant"
	if _has_message_col("streaming"):
		asst_valid = asst_valid & (Coalesce(m.streaming, 0) == 0)
	if _has_message_col("recovering"):
		asst_valid = asst_valid & (Coalesce(m.recovering, 0) == 0)
	if _has_message_col("stopped"):
		asst_valid = asst_valid & (Coalesce(m.stopped, 0) == 0)
	if _has_message_col("error"):
		asst_valid = asst_valid & (Coalesce(m.error, "") == "")
	q = q.where((m.role == "user") | asst_valid)

	if not is_workspace:
		c = frappe.qb.DocType(CONVERSATION)
		q = q.join(c).on(c.name == m.conversation)
		if _has_message_actor_column():
			q = q.where((m.actor == user) | ((Coalesce(m.actor, "") == "") & (c.owner == user)))
		else:
			q = q.where(c.owner == user)

	user_out: dict[str, int] = {}
	asst_out: dict[str, int] = {}
	for r in q.groupby(day, m.role).run(as_dict=True):
		d_str = r.day.isoformat() if hasattr(r.day, "isoformat") else str(r.day)
		cnt = int(r.cnt or 0)
		if r.role == "user":
			user_out[d_str] = cnt
		elif r.role == "assistant":
			asst_out[d_str] = cnt
	return user_out, asst_out


def _row_reasoning_split(r: dict) -> tuple[int, int, int, bool | None]:
	"""Return ``(total_reasoning, included_reasoning, additional_reasoning, inclusion_arg)``."""
	if not r.get("reasoning_reported"):
		return 0, 0, 0, True
	r_tok = int(r.get("reasoning_tokens") or 0)
	mode = str(r.get("reasoning_inclusion_mode") or "").strip().lower()
	if "additional_reasoning_tokens" in r and r.get("additional_reasoning_tokens") is not None:
		add_r = int(r.get("additional_reasoning_tokens") or 0)
		inc_r = max(0, r_tok - add_r)
		if mode in ("mixed", "ambiguous"):
			return r_tok, inc_r, add_r, None
		return r_tok, inc_r, add_r, (add_r == 0)
	r_inc_val = r.get("reasoning_included_in_output", 1)
	if r_inc_val == 0 or mode == "additional":
		return r_tok, 0, r_tok, False
	if r_inc_val is None or mode in ("mixed", "ambiguous"):
		return r_tok, r_tok, 0, None
	return r_tok, r_tok, 0, True


def _empty_bucket() -> dict:
	return {
		"uncachedInput": 0,
		"cachedInput": 0,
		"cacheCreation": 0,
		"output": 0,
		"reasoningTokens": 0,
		"includedReasoningTokens": 0,
		"additionalReasoningTokens": 0,
		"hasCache": False,
		"hasReasoning": False,
		"estimatedCostUsd": None,
		"providerReportedCostUsd": None,
		"providerCostRecords": 0,
		"turns": 0,
		"apiKeyTurns": 0,
		"apiEstimatedTurns": 0,
		"subscriptionTurns": 0,
		"interactiveTurns": 0,
		"auxiliaryOperations": 0,
		"toolCalls": 0,
		"missingUsageTurns": 0,
		"estimatedOutputTurns": 0,
		"unpricedRecords": 0,
		"partialCostRecords": 0,
	}


def _accumulate(
	bucket: dict,
	row: dict,
	cost: Decimal | float | None,
	*,
	partial_component: bool = False,
	provider_cost: Decimal | float | None = None,
	provider_cost_turns: int = 0,
	auth_mode: str = "unknown",
	eligible_for_estimate: bool = False,
) -> None:
	"""Add one (day, model, agent, provider, rate) group to ``bucket`` using exact Decimal sums."""
	turns = int(row.get("turns") or 0)
	is_aux_row = (
		str(row.get("usage_kind") or "").strip().lower() in ("auxiliary_user", "auxiliary_workspace")
		or str(row.get("profile_tier") or "").strip().lower() == "auxiliary"
		or str(row.get("profile_agent_id") or "").strip().startswith("aux:")
	)
	if "auxiliary_turns" in row and "interactive_turns" in row:
		aux_turns = int(row.get("auxiliary_turns") or 0)
		inter_turns = int(row.get("interactive_turns") or 0)
	else:
		aux_turns = turns if is_aux_row else 0
		inter_turns = 0 if is_aux_row else turns

	bucket["uncachedInput"] += int(row.get("tokens_in") or 0)
	bucket["output"] += int(row.get("tokens_out") or 0)
	if row.get("cache_reported"):
		bucket["hasCache"] = True
		bucket["cachedInput"] += int(row.get("cache_read") or 0)
		bucket["cacheCreation"] += int(row.get("cache_write") or 0)
	if row.get("reasoning_reported"):
		bucket["hasReasoning"] = True
		r_tok, inc_r, add_r, _ = _row_reasoning_split(row)
		bucket["reasoningTokens"] += r_tok
		bucket["includedReasoningTokens"] += inc_r
		bucket["additionalReasoningTokens"] += add_r
	bucket["turns"] += turns
	if auth_mode == "api_key":
		bucket["apiKeyTurns"] += turns
	elif auth_mode == "subscription":
		bucket["subscriptionTurns"] += turns
	bucket["interactiveTurns"] += inter_turns
	bucket["auxiliaryOperations"] += aux_turns
	bucket["toolCalls"] += int(row.get("tool_calls") or 0)
	bucket["missingUsageTurns"] += int(row.get("missing_turns") or 0)
	bucket["estimatedOutputTurns"] += int(row.get("estimated_turns") or 0)
	if eligible_for_estimate:
		bucket["apiEstimatedTurns"] += turns
		if cost is not None:
			cost_dec = cost if isinstance(cost, Decimal) else Decimal(str(cost))
			prev = bucket["estimatedCostUsd"]
			bucket["estimatedCostUsd"] = cost_dec if prev is None else (prev + cost_dec)
			if partial_component:
				bucket["partialCostRecords"] += turns
		else:
			bucket["unpricedRecords"] += turns
	if provider_cost is not None:
		pc_dec = provider_cost if isinstance(provider_cost, Decimal) else Decimal(str(provider_cost))
		prev_pc = bucket["providerReportedCostUsd"]
		bucket["providerReportedCostUsd"] = pc_dec if prev_pc is None else (prev_pc + pc_dec)
		bucket["providerCostRecords"] += provider_cost_turns or turns


def _finalize_bucket(
	bucket: dict,
	*,
	user_messages: int | None = 0,
	assistant_messages: int | None = None,
) -> dict:
	has_cache = bucket["hasCache"]
	has_reasoning = bucket["hasReasoning"]
	uncached = bucket["uncachedInput"]
	cached = bucket["cachedInput"] if has_cache else None
	cache_creation = bucket["cacheCreation"] if has_cache else None
	output = bucket["output"]
	included_reasoning = bucket["includedReasoningTokens"]
	additional_reasoning = bucket["additionalReasoningTokens"]
	reasoning = (included_reasoning + additional_reasoning) if has_reasoning else None
	if not has_reasoning:
		reasoning_inc: bool | None = True
	elif additional_reasoning == 0:
		reasoning_inc = True
	elif included_reasoning == 0:
		reasoning_inc = False
	else:
		reasoning_inc = None  # mixed included & separately billed reasoning records
	displayed = uncached + (cache_creation or 0) + output + (additional_reasoning if has_reasoning else 0)
	processed = displayed + (cached or 0)
	est_cost_dec = bucket["estimatedCostUsd"]
	est_cost = round(float(est_cost_dec), 6) if est_cost_dec is not None else None
	prov_cost_dec = bucket["providerReportedCostUsd"]
	prov_cost = round(float(prov_cost_dec), 6) if prov_cost_dec is not None else None
	turns = bucket["turns"]
	api_est_turns = bucket["apiEstimatedTurns"]
	unpriced = bucket["unpricedRecords"]
	partial_comp = bucket["partialCostRecords"]
	priced = max(0, api_est_turns - unpriced)
	if api_est_turns == 0:
		cost_status = "none"
	elif est_cost is None:
		cost_status = "unavailable"
	elif unpriced > 0 or partial_comp > 0:
		cost_status = "partial"
	else:
		cost_status = "complete"
	input_den = uncached + (cached or 0) + (cache_creation or 0)
	cache_reuse_rate = (cached / input_den) if (has_cache and input_den > 0 and cached is not None) else None
	return {
		"uncachedInput": uncached,
		"cachedInput": cached,
		"cacheCreation": cache_creation,
		"output": output,
		"reasoningTokens": reasoning,
		"includedReasoningTokens": included_reasoning if has_reasoning else None,
		"additionalReasoningTokens": additional_reasoning if has_reasoning else None,
		"reasoningIncludedInOutput": reasoning_inc,
		"displayedTokens": displayed,
		"processedTokens": processed,
		"cacheReuseRate": round(cache_reuse_rate, 4) if cache_reuse_rate is not None else None,
		"estimatedCostUsd": est_cost,
		"providerReportedCostUsd": prov_cost,
		"providerCostRecords": bucket["providerCostRecords"],
		"apiKeyTurns": bucket["apiKeyTurns"],
		"apiEstimatedTurns": api_est_turns,
		"subscriptionTurns": bucket["subscriptionTurns"],
		"costStatus": cost_status,
		"userMessages": user_messages,
		"assistantMessages": assistant_messages,
		"interactiveTurns": bucket["interactiveTurns"],
		"auxiliaryOperations": bucket["auxiliaryOperations"],
		"toolCalls": bucket["toolCalls"],
		"turns": turns,
		"missingUsageTurns": bucket["missingUsageTurns"],
		"estimatedOutputTurns": bucket["estimatedOutputTurns"],
		"pricedRecords": priced,
		"unpricedRecords": unpriced,
	}


def _iso(value) -> str | None:
	if not value:
		return None
	return value.isoformat() if hasattr(value, "isoformat") else str(value)


def build_usage_dashboard(
	*,
	user: str,
	period: str = "30d",
	agent_id: str | None = None,
	scope: str = "me",
) -> dict:
	"""Build the usage analytics payload for ``user`` (or workspace)."""
	period_key = period if period in PERIOD_DAYS else "30d"
	days_count = PERIOD_DAYS[period_key]
	can_workspace = has_jarvis_admin_access(user)
	is_workspace = scope == "workspace" and can_workspace

	today = frappe.utils.getdate(frappe.utils.today())
	start_date = today - timedelta(days=days_count - 1)
	start_str = start_date.isoformat()
	end_str = today.isoformat()
	start_dt = f"{start_str} 00:00:00"
	end_dt = f"{(today + timedelta(days=1)).isoformat()} 00:00:00"

	try:
		tz = frappe.utils.get_system_timezone() or "UTC"
	except Exception:
		tz = "UTC"

	agent_filter = _parse_agent_filter(agent_id)

	window = {"user": user, "is_workspace": is_workspace, "start_date": start_date, "end_date": today}
	groups = _turn_groups(**window, agent_filter=agent_filter)
	if agent_filter:
		available_agents = _available_agents(**window)
	else:
		available_agents = _sort_agents(
			{
				_canonical_agent_id(
					r.profile_agent_id,
					profile_tier=r.get("profile_tier") or "",
					usage_kind=r.get("usage_kind") or "",
				)
				for r in groups
			}
		)

	# Only query messages & skills when no agent filter is active, because Jarvis Chat Message
	# does not carry profile_agent_id (and a conversation can span multiple agents).
	if agent_filter:
		if agent_filter == "background" or agent_filter.startswith("aux:"):
			user_msgs_by_day = {}
			assistant_msgs_by_day = {}
			metric_scopes = {
				"userMessages": "filtered",
				"assistantMessages": "filtered",
				"skills": "unavailable_for_agent_filter",
			}
		else:
			user_msgs_by_day = None
			assistant_msgs_by_day = None
			metric_scopes = {
				"userMessages": "unavailable_for_agent_filter",
				"assistantMessages": "unavailable_for_agent_filter",
				"skills": "unavailable_for_agent_filter",
			}
		skills: list[dict] = []
		skills_meta: dict | None = None
	else:
		user_msgs_by_day, assistant_msgs_by_day = _messages_by_day(
			user=user, is_workspace=is_workspace, start_dt=start_dt, end_dt=end_dt
		)
		skills, skills_meta = _skill_breakdown(
			user=user, is_workspace=is_workspace, start_dt=start_dt, end_dt=end_dt
		)
		metric_scopes = {
			"userMessages": "filtered",
			"assistantMessages": "filtered",
			"skills": "filtered",
		}

	catalog_providers, settings_providers, subscription_upstreams = _catalog_and_settings_context()
	_, _, api_key_providers = _settings_auth_context()
	try:
		from jarvis import admin_client

		catalog_list = admin_client.get_model_catalog() or []
	except Exception:
		catalog_list = []

	totals_bucket = _empty_bucket()
	daily_buckets = {(start_date + timedelta(days=i)).isoformat(): _empty_bucket() for i in range(days_count)}
	provider_daily_buckets: dict[tuple[str, str], dict] = {}
	model_buckets: dict[tuple[str, str], dict] = {}
	agent_buckets: dict[str, dict] = {}

	api_totals_bucket = _empty_bucket()
	api_daily_buckets = {
		(start_date + timedelta(days=i)).isoformat(): _empty_bucket() for i in range(days_count)
	}
	api_provider_daily_buckets: dict[tuple[str, str], dict] = {}
	api_model_buckets: dict[tuple[str, str], dict] = {}
	first_at: datetime | None = None
	last_at: datetime | None = None

	has_historical_rates = False
	has_fallback_rates = False
	has_reference_rates = False
	has_current_rate_estimates = False
	has_provider_reported_cost = False
	has_approximate_long_context = False
	has_unpriced_service_tiers = False
	unpriced_model_keys: set[tuple[str, str]] = set()
	non_usd_currencies: set[str] = set()

	for r in groups:
		d_str = _iso(r.day) or end_str
		model_id = (r.model or "").strip() or "unknown"
		recorded_provider = (
			getattr(r, "recorded_provider", None) or r.get("recorded_provider") or ""
		).strip()
		provider = _infer_provider(
			model_id,
			catalog_providers,
			settings_providers,
			recorded_provider=recorded_provider,
		)
		aid = _canonical_agent_id(
			r.profile_agent_id,
			profile_tier=r.get("profile_tier") or "",
			usage_kind=r.get("usage_kind") or "",
		)
		cache_on = bool(r.cache_reported)
		t_in = int(r.tokens_in or 0)
		t_out = int(r.tokens_out or 0)
		c_read = int(r.cache_read or 0) if cache_on else 0
		c_write = int(r.cache_write or 0) if cache_on else 0
		r_tok, _inc_r, add_r, r_inc_arg = _row_reasoning_split(r)
		turns_in_group = int(r.get("turns") or 0)
		cache_ttl = str(r.get("cache_ttl") or "").strip()[:16]

		# Keep provider-reported USD cost completely separate from API-equivalent estimates.
		# Estimate API cost ONLY for API-key executions where trusted provider-reported cost
		# is unavailable. Subscription usage must never show estimated API costs.
		provider_cost_count = int(r.get("provider_cost_count") or 0)
		provider_cost_dec: Decimal | None = None
		provider_cost_turns = 0
		if provider_cost_count > 0 and r.get("provider_cost_usd") is not None:
			provider_cost_dec = Decimal(str(r.get("provider_cost_usd")))
			provider_cost_turns = provider_cost_count
			has_provider_reported_cost = True

		auth_mode = _infer_auth_mode(
			r,
			provider_cost_count=provider_cost_count,
			provider_cost_usd=provider_cost_dec,
		)
		eligible_for_estimate = auth_mode == "api_key" and provider_cost_dec is None

		cost_dec: Decimal | None = None
		partial_comp = False
		if eligible_for_estimate:
			snap_currency = str(r.get("price_currency") or "USD").strip().upper() or "USD"
			approx_lc = False
			# Reconciliation retains the original source/rates for audit but clears
			# pricing_recorded when the corrected request no longer fits those rates.
			repriced = not r.get("pricing_recorded") and r.get("price_source") in (
				"catalog",
				"gateway",
				"custom",
				"free",
			)
			single_turn_in = (t_in + c_read + c_write) if turns_in_group <= 1 else 0
			if r.get("pricing_recorded"):
				has_in = r.get("has_input_price")
				has_out = r.get("has_output_price")
				has_cr = r.get("has_cache_read_price")
				has_cw = r.get("has_cache_write_price")
				has_rr = r.get("has_reasoning_price")
				snap_in = None if has_in == 0 else pricing._to_dec(r.get("input_price_per_1m"))
				snap_out = None if has_out == 0 else pricing._to_dec(r.get("output_price_per_1m"))
				snap_cr = None if has_cr == 0 else pricing._to_dec(r.get("cache_read_price_per_1m"))
				snap_cw = None if has_cw == 0 else pricing._to_dec(r.get("cache_write_price_per_1m"))
				snap_rr = None if has_rr == 0 else pricing._to_dec(r.get("reasoning_price_per_1m"))
				snap_src = str(r.get("price_source") or "snapshot").strip() or "snapshot"
				tier_unpriced = r.get("service_tier_priced") == 0
				is_free_snap = snap_src == "free"
				if snap_in is not None or snap_out is not None or snap_rr is not None:
					if snap_in is not None:
						snap_cr, snap_cw = pricing._apply_provider_cache_rules(
							provider, model_id, snap_in, snap_cr, snap_cw, cache_ttl=cache_ttl
						)
					rates = pricing.ModelRates(
						provider=provider,
						model_id=model_id,
						input_per_1m=snap_in,
						output_per_1m=snap_out,
						cache_read_per_1m=snap_cr,
						cache_write_per_1m=snap_cw,
						reasoning_per_1m=snap_rr,
						currency=snap_currency,
						source=snap_src,
						is_free=is_free_snap,
						service_tier=str(r.get("service_tier") or ""),
						service_tier_unpriced=tier_unpriced,
						cache_ttl=cache_ttl,
					)
					has_historical_rates = True
				else:
					rates = pricing.ModelRates(
						provider=provider, model_id=model_id, input_per_1m=None, output_per_1m=None
					)
			else:
				# Single-turn legacy rows know exact per-request input; multi-turn un-snapshotted
				# groups must NOT average across a long-context boundary (e.g. 20k + 160k != 2x90k).
				rates = pricing.resolve_model_pricing(
					model_id,
					provider=provider,
					service_tier=str(r.get("service_tier") or ""),
					cache_ttl=cache_ttl,
					input_tokens=single_turn_in,
					catalog=catalog_list,
				)
				if rates.is_priced:
					if rates.source == "fallback":
						has_fallback_rates = True
					elif rates.source in ("catalog", "gateway", "custom"):
						has_current_rate_estimates = True

			if (
				rates.has_long_context_tier
				and turns_in_group > 1
				and (t_in + c_read + c_write) > rates.long_context_threshold
			):
				approx_lc = True
				has_approximate_long_context = True

			if rates.service_tier_unpriced:
				has_unpriced_service_tiers = True

			if rates.is_priced and rates.currency != "USD":
				non_usd_currencies.add(rates.currency)
				cost_dec = None
				partial_comp = False
			else:
				bd = pricing.calculate_cost_decimal(
					uncached_input=t_in,
					output=t_out,
					cache_read=c_read,
					cache_write=c_write,
					reasoning_tokens=r_tok,
					additional_reasoning_tokens=add_r if r.get("reasoning_reported") else 0,
					reasoning_included_in_output=r_inc_arg,
					rates=rates,
				)
				cost_dec = bd.total_cost
				partial_comp = bd.partial_component or approx_lc or repriced

			if cost_dec is None and model_id != usage.POOL_VIRTUAL_MODEL:
				unpriced_model_keys.add((provider, model_id))

		for bucket in (
			totals_bucket,
			daily_buckets.setdefault(d_str, _empty_bucket()),
			provider_daily_buckets.setdefault((d_str, provider), _empty_bucket()),
			model_buckets.setdefault((provider, model_id), _empty_bucket()),
			agent_buckets.setdefault(aid, _empty_bucket()),
		):
			_accumulate(
				bucket,
				r,
				cost_dec,
				partial_component=partial_comp,
				provider_cost=provider_cost_dec,
				provider_cost_turns=provider_cost_turns,
				auth_mode=auth_mode,
				eligible_for_estimate=eligible_for_estimate,
			)
		if auth_mode == "api_key":
			for api_bucket in (
				api_totals_bucket,
				api_daily_buckets.setdefault(d_str, _empty_bucket()),
				api_provider_daily_buckets.setdefault((d_str, provider), _empty_bucket()),
				api_model_buckets.setdefault((provider, model_id), _empty_bucket()),
			):
				_accumulate(
					api_bucket,
					r,
					cost_dec,
					partial_component=partial_comp,
					provider_cost=provider_cost_dec,
					provider_cost_turns=provider_cost_turns,
					auth_mode=auth_mode,
					eligible_for_estimate=eligible_for_estimate,
				)
		if r.first_at:
			first = frappe.utils.get_datetime(r.first_at)
			first_at = first if first_at is None or first < first_at else first_at
		if r.last_at:
			last = frappe.utils.get_datetime(r.last_at)
			last_at = last if last_at is None or last > last_at else last_at

	started, updated = (
		(first_at, last_at)
		if (first_at is not None and last_at is not None)
		else _collection_bounds(user=user, is_workspace=is_workspace)
	)
	if first_at is None:
		first_at = started
	if last_at is None:
		last_at = updated

	legacy_monthly = None
	if not groups and not agent_filter and started is None:
		legacy_monthly = _legacy_monthly_summary(user=user, is_workspace=is_workspace)

	if groups:
		instrumentation_state = "recorded"
	elif started is not None:
		instrumentation_state = "empty_in_window"
	elif legacy_monthly is not None:
		instrumentation_state = "legacy_only"
	else:
		instrumentation_state = "no_activity"

	total_user_msgs = sum(user_msgs_by_day.values()) if user_msgs_by_day is not None else None
	total_asst_msgs = sum(assistant_msgs_by_day.values()) if assistant_msgs_by_day is not None else None
	totals = _finalize_bucket(
		totals_bucket,
		user_messages=total_user_msgs,
		assistant_messages=total_asst_msgs,
	)

	# Shares must never mix cost-based and token-based values within one distribution.
	# Use cost shares when every turn in the distribution has pricing; otherwise use token shares.
	total_cost = totals["estimatedCostUsd"]
	total_non_cache = max(0, totals["processedTokens"] - (totals["cachedInput"] or 0))
	all_priced = (
		totals["subscriptionTurns"] == 0
		and totals["providerCostRecords"] == 0
		and totals["apiEstimatedTurns"] > 0
		and totals["apiEstimatedTurns"] == totals["turns"]
		and totals["unpricedRecords"] == 0
		and totals["costStatus"] == "complete"
		and total_cost is not None
		and total_cost > 0
	)

	def _token_share(row: dict) -> float:
		row_tokens = max(0, row["processedTokens"] - (row["cachedInput"] or 0))
		return min(1.0, max(0.0, row_tokens / total_non_cache)) if total_non_cache > 0 else 0.0

	def _cost_share(row: dict) -> float | None:
		if row["estimatedCostUsd"] is None or not total_cost or total_cost <= 0:
			return None
		return min(1.0, max(0.0, row["estimatedCostUsd"] / total_cost))

	def _share(row: dict) -> float:
		if all_priced:
			cs = _cost_share(row)
			return cs if cs is not None else 0.0
		return _token_share(row)

	daily = []
	for d_iso in sorted(daily_buckets):
		day_msgs = user_msgs_by_day.get(d_iso, 0) if user_msgs_by_day is not None else None
		day_asst = assistant_msgs_by_day.get(d_iso, 0) if assistant_msgs_by_day is not None else None
		fin = _finalize_bucket(daily_buckets[d_iso], user_messages=day_msgs, assistant_messages=day_asst)
		fin["date"] = d_iso
		daily.append(fin)

	provider_daily = []
	for (d_iso, provider), b in sorted(provider_daily_buckets.items()):
		fin = _finalize_bucket(b)
		provider_daily.append(
			{
				"date": d_iso,
				"provider": provider,
				"processedTokens": fin["processedTokens"],
				"displayedTokens": fin["displayedTokens"],
				"cachedInput": fin["cachedInput"],
				"cacheCreation": fin["cacheCreation"],
				"estimatedCostUsd": fin["estimatedCostUsd"],
				"providerReportedCostUsd": fin["providerReportedCostUsd"],
				"providerCostRecords": fin["providerCostRecords"],
				"apiKeyTurns": fin["apiKeyTurns"],
				"apiEstimatedTurns": fin["apiEstimatedTurns"],
				"subscriptionTurns": fin["subscriptionTurns"],
				"costStatus": fin["costStatus"],
				"unpricedRecords": fin["unpricedRecords"],
			}
		)

	def _ranked(items: list[dict]) -> list[dict]:
		return sorted(
			items,
			key=lambda x: (
				x["estimatedCostUsd"] is not None,
				x["estimatedCostUsd"] or 0.0,
				max(0, x["processedTokens"] - (x["cachedInput"] or 0)),
			),
			reverse=True,
		)

	models = []
	for (provider, model_id), b in model_buckets.items():
		fin = _finalize_bucket(b)
		fin.update(provider=provider, model=model_id)
		fin["tokenShare"] = _token_share(fin)
		fin["costShare"] = _cost_share(fin)
		fin["share"] = _share(fin)
		models.append(fin)

	agents = []
	for aid, b in agent_buckets.items():
		fin = _finalize_bucket(b)
		fin.update(agentId=aid, agentName=_agent_label(aid))
		fin["tokenShare"] = _token_share(fin)
		fin["costShare"] = _cost_share(fin)
		fin["share"] = _share(fin)
		agents.append(fin)

	api_totals = _finalize_bucket(api_totals_bucket, user_messages=None, assistant_messages=None)
	api_daily = []
	for d_iso in sorted(api_daily_buckets):
		fin = _finalize_bucket(api_daily_buckets[d_iso], user_messages=None, assistant_messages=None)
		fin["date"] = d_iso
		api_daily.append(fin)

	api_provider_daily = []
	for (d_iso, provider), b in sorted(api_provider_daily_buckets.items()):
		fin = _finalize_bucket(b)
		api_provider_daily.append(
			{
				"date": d_iso,
				"provider": provider,
				"processedTokens": fin["processedTokens"],
				"displayedTokens": fin["displayedTokens"],
				"cachedInput": fin["cachedInput"],
				"cacheCreation": fin["cacheCreation"],
				"estimatedCostUsd": fin["estimatedCostUsd"],
				"providerReportedCostUsd": fin["providerReportedCostUsd"],
				"providerCostRecords": fin["providerCostRecords"],
				"apiKeyTurns": fin["apiKeyTurns"],
				"apiEstimatedTurns": fin["apiEstimatedTurns"],
				"subscriptionTurns": fin["subscriptionTurns"],
				"costStatus": fin["costStatus"],
				"unpricedRecords": fin["unpricedRecords"],
			}
		)

	api_models = []
	for (provider, model_id), b in api_model_buckets.items():
		fin = _finalize_bucket(b)
		fin.update(provider=provider, model=model_id)
		api_models.append(fin)

	api_section = {
		"totals": api_totals,
		"daily": api_daily,
		"providerDaily": api_provider_daily,
		"models": _ranked(api_models),
		"providers": sorted({p for (_, p) in api_provider_daily_buckets}),
		"hasReportedCost": api_totals["providerReportedCostUsd"] is not None,
	}

	# Echo the agent filter only when it names an agent this scope actually has: never the
	# raw request value.
	known_agent_ids = {a["id"] for a in available_agents}
	resolved_agent_id = agent_filter if agent_filter in known_agent_ids else None
	agent_unavailable = bool(agent_filter and agent_filter not in known_agent_ids)

	api_balance_providers: list[str] = []
	if can_workspace:
		for mid, prov_key in settings_providers.items():
			cap = get_provider_capability(prov_key)
			if (cap.supports_api_balance or cap.supports_key_limit) and prov_key not in api_balance_providers:
				api_balance_providers.append(prov_key)
		api_balance_providers.sort()

	measurement = {
		"tokenDefinition": "displayed_tokens = uncached_input + cache_creation + output + additional_reasoning; processed_tokens = displayed_tokens + cached_input",
		"hasIncompleteUsage": totals["missingUsageTurns"] > 0 or totals["estimatedOutputTurns"] > 0,
		"hasEstimatedOutput": totals["estimatedOutputTurns"] > 0,
		"hasPartialPricing": totals["costStatus"] == "partial",
		"hasReasoning": totals["reasoningTokens"] is not None,
		"hasMixedReasoning": totals["reasoningTokens"] is not None
		and totals["reasoningIncludedInOutput"] is None,
		"hasAuxiliaryOperations": totals["auxiliaryOperations"] > 0,
		"hasCache": totals["cachedInput"] is not None,
	}
	pricing_meta = {
		"basis": "api_key_only",
		"currency": "USD",
		"hasHistoricalRates": has_historical_rates,
		"hasFallbackRates": has_fallback_rates,
		"hasOpenRouterReferenceRates": has_reference_rates,
		"hasCurrentRateEstimates": has_current_rate_estimates,
		"hasProviderReportedCost": has_provider_reported_cost,
		"providerReportedCostUsd": totals["providerReportedCostUsd"],
		"hasApproximateLongContext": has_approximate_long_context,
		"hasUnpricedServiceTiers": has_unpriced_service_tiers,
		"unpricedModelCount": len(unpriced_model_keys),
		"nonUsdCurrencies": sorted(non_usd_currencies),
		"pricedRecords": totals["pricedRecords"],
		"unpricedRecords": totals["unpricedRecords"],
		"apiKeyTurns": totals["apiKeyTurns"],
		"apiEstimatedTurns": totals["apiEstimatedTurns"],
		"subscriptionTurns": totals["subscriptionTurns"],
		"hasMixedAuthModes": totals["apiKeyTurns"] > 0 and totals["subscriptionTurns"] > 0,
		"coverage": round(totals["pricedRecords"] / totals["apiEstimatedTurns"], 4)
		if totals["apiEstimatedTurns"] > 0
		else None,
	}

	return {
		"period": period_key,
		"scope": "workspace" if is_workspace else "me",
		"canWorkspaceScope": can_workspace,
		"agentId": resolved_agent_id,
		"agentUnavailable": agent_unavailable,
		"availableAgents": available_agents,
		"subscriptionProviders": sorted(subscription_upstreams),
		"apiKeyProviders": sorted(api_key_providers),
		**({"apiBalanceProviders": api_balance_providers} if can_workspace else {}),
		"startDate": start_str,
		"endDate": end_str,
		"timeZone": tz,
		"collectionStartedAt": _iso(first_at),
		"updatedAt": _iso(last_at),
		"instrumentationState": instrumentation_state,
		"metricScopes": metric_scopes,
		"measurement": measurement,
		"pricing": pricing_meta,
		**({"legacyMonthly": legacy_monthly} if legacy_monthly is not None else {}),
		"totals": totals,
		"daily": daily,
		"providerDaily": provider_daily,
		"models": _ranked(models),
		"agents": _ranked(agents),
		"apiKey": api_section,
		**({"skills": skills} if skills else {}),
		**({"skillsMeta": skills_meta} if skills_meta else {}),
	}


def _skill_breakdown(
	*, user: str, is_workspace: bool, start_dt: str, end_dt: str
) -> tuple[list[dict], dict | None]:
	"""Autorun tool calls recorded under ``Jarvis Chat Message.armed_by_skill``."""
	try:
		if not frappe.db.has_column(CHAT_MESSAGE, "armed_by_skill"):
			return [], None
	except Exception:
		return [], None

	try:
		m = frappe.qb.DocType(CHAT_MESSAGE)
		c = frappe.qb.DocType(CONVERSATION)
		has_actor = _has_message_actor_column()
		user_expr = Case().when(Coalesce(m.actor, "") != "", m.actor).else_(c.owner) if has_actor else c.owner

		base_where = (
			(m.role == "tool")
			& m.armed_by_skill.notnull()
			& (m.armed_by_skill != "")
			& (m.creation >= start_dt)
			& (m.creation < end_dt)
		)

		def _apply_scope(query):
			if is_workspace:
				return query
			if has_actor:
				return query.where((m.actor == user) | ((Coalesce(m.actor, "") == "") & (c.owner == user)))
			return query.where(c.owner == user)

		pop_q = (
			frappe.qb.from_(m)
			.join(c)
			.on(c.name == m.conversation)
			.select(
				Count("*").as_("total_calls"),
				Count(m.armed_by_skill).distinct().as_("distinct_skills"),
			)
			.where(base_where)
		)
		pop_rows = _apply_scope(pop_q).run(as_dict=True)
		total_calls = int((pop_rows[0].total_calls if pop_rows else 0) or 0)
		distinct_skills = int((pop_rows[0].distinct_skills if pop_rows else 0) or 0)
		if total_calls <= 0:
			return [], None

		loads = Count("*").as_("loads")
		q = (
			frappe.qb.from_(m)
			.join(c)
			.on(c.name == m.conversation)
			.select(m.armed_by_skill.as_("skill"), loads, Count(user_expr).distinct().as_("users"))
			.where(base_where)
		)
		rows = (
			_apply_scope(q)
			.groupby(m.armed_by_skill)
			.orderby(loads, order=Order.desc)
			.limit(50)
			.run(as_dict=True)
		)
		if not rows:
			return [], None

		skill_titles = {
			s.name: (s.title or s.skill_name or s.name)
			for s in frappe.get_all(
				"Jarvis Custom Skill",
				filters={"name": ["in", [r.skill for r in rows]]},
				fields=["name", "title", "skill_name"],
			)
		}
		items = [
			{
				"skillId": r.skill,
				"skillName": skill_titles.get(r.skill, r.skill),
				"skill": skill_titles.get(r.skill, r.skill),
				"toolCalls": int(r.loads or 0),
				"loads": int(r.loads or 0),
				"users": int(r.users or 0),
				"share": int(r.loads or 0) / total_calls,
				"tokens": None,
				"estimatedCostUsd": None,
			}
			for r in rows
		]
		meta = {
			"totalToolCalls": total_calls,
			"totalSkills": distinct_skills,
			"truncated": distinct_skills > len(rows),
			"metric": "autorun_tool_calls",
		}
		return items, meta
	except Exception:
		frappe.logger("jarvis.usage").warning("skill breakdown query failed", exc_info=True)
		return [], None
