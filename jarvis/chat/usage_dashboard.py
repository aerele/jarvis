"""Read model behind ``Settings -> Usage`` history.

One grouped query per page open, by (day, model, provider, sign-in type), so the database
does the adding and no turn is read on its own. It returns tokens and the cost the provider
reported, which is all the page shows. Costs are never estimated here.

Permissions:
- Ordinary members (``require_jarvis_access``) only ever read their OWN turns
  (``scope="me"``).
- Admins / System Managers (``has_jarvis_admin_access``) may additionally pass
  ``scope="workspace"`` to view tenant-wide usage across all users.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import frappe
from frappe.query_builder.functions import Coalesce, Count, Max, Sum
from pypika.functions import NullIf
from pypika.terms import Case

from jarvis.chat import usage
from jarvis.chat.provider_capabilities import (
	_PROVIDER_ALIASES,
	canonical_provider,
	get_provider_capability,
	is_numbered_pool_api_provider,
	settings_auth_context,
	settings_model_providers,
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


_SUBSCRIPTION_RUNTIME_PROVIDERS: frozenset[str] = frozenset(
	{"anthropic_cli", "claude-cli", "openai-codex", "cliproxy-subs"}
)


def _auth_mode(row: dict) -> str:
	"""``api_key``, ``subscription``, ``local`` or ``unknown``, from the row itself.

	Never guessed from the model, the provider's name or today's settings: a turn recorded
	before the sign-in type was stored stays ``unknown``. A runtime marker
	(``openai-codex``, ``openrouter-2``) is not a guess, it names the credential used."""
	recorded = str(row.get("recorded_auth_mode") or "").strip().lower()
	if recorded in ("subscription", "oauth"):
		return "subscription"
	if recorded in ("api_key", "local"):
		return recorded
	provider = str(row.get("recorded_provider") or "").strip().lower()
	if provider in _SUBSCRIPTION_RUNTIME_PROVIDERS:
		return "subscription"
	if is_numbered_pool_api_provider(provider):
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
		norm = canonical_provider(recorded_provider)
		if norm != "other":
			return norm
	# 2. Current active Jarvis Settings routing/provider mapping beats generic catalog developer
	#    (e.g. a Claude model routed via OpenRouter or a custom endpoint).
	if model_id in settings_providers:
		norm = canonical_provider(settings_providers[model_id])
		if norm != "other":
			return norm
	# 3. Admin model catalog attribution.
	if model_id in catalog_providers:
		norm = canonical_provider(catalog_providers[model_id])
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
	"""Limit a ``Jarvis Turn Usage`` query to the caller's own rows, or to the workspace's
	(every user's rows plus background work the workspace itself owns)."""
	if is_workspace:
		return q.where(
			(table.user != "")
			| (table.attribution_scope == "workspace")
			| (table.usage_kind == "auxiliary_workspace")
		)
	return q.where(
		(table.user == user)
		& (Coalesce(table.attribution_scope, "") != "workspace")
		& (Coalesce(table.usage_kind, "") != "auxiliary_workspace")
	)


def _turn_groups(*, user: str, is_workspace: bool, start_date, end_date) -> list[frappe._dict]:
	"""One row per (day, model, provider, sign-in type), which is all the page shows.

	Every column here is on the table once ``bench migrate`` has run, so nothing checks the
	schema per request."""
	tu = frappe.qb.DocType(TURN_USAGE)
	ct = frappe.qb.DocType(CHAT_TURN)
	am = frappe.qb.DocType(CHAT_MESSAGE)

	has_cost = (tu.provider_cost_reported == 1) & tu.provider_cost_usd.notnull()
	# Older rows have no provider of their own; the reply they belong to does.
	provider = Coalesce(NullIf(tu.recorded_provider, ""), NullIf(am.provider, ""), "")
	# A provider only reports a charge for an API key, so a cost settles the sign-in type.
	auth_mode = (
		Case()
		.when(Coalesce(tu.recorded_auth_mode, "") != "", tu.recorded_auth_mode)
		.when(has_cost, "api_key")
		.else_("")
	)
	is_background = (
		Coalesce(tu.profile_agent_id, "").like("aux:%")
		| (Coalesce(tu.profile_tier, "") == "auxiliary")
		| Coalesce(tu.usage_kind, "").isin(["auxiliary_user", "auxiliary_workspace"])
	)
	no_tokens = (
		(tu.tokens_in == 0)
		& (tu.tokens_out == 0)
		& ((tu.cache_reported == 0) | ((tu.cache_read == 0) & (tu.cache_write == 0)))
	)
	is_incomplete = tu.measurement_status.isin(["missing", "partial", "inconsistent", "invalid"]) | (
		(Coalesce(tu.measurement_status, "") == "") & no_tokens
	)

	def count_when(condition):
		return Sum(Case().when(condition, 1).else_(0))

	def sum_when(condition, value):
		return Sum(Case().when(condition, value).else_(0))

	q = (
		frappe.qb.from_(tu)
		.left_join(ct)
		.on(ct.name == NullIf(tu.run_id, ""))
		.left_join(am)
		.on(am.name == ct.assistant_message)
		.select(
			tu.day,
			tu.model,
			provider.as_("recorded_provider"),
			auth_mode.as_("recorded_auth_mode"),
			Count("*").as_("turns"),
			count_when(is_background).as_("background_turns"),
			Sum(tu.tokens_in).as_("tokens_in"),
			Sum(tu.tokens_out).as_("tokens_out"),
			Max(tu.cache_reported).as_("cache_reported"),
			sum_when(tu.cache_reported == 1, tu.cache_read).as_("cache_read"),
			sum_when(tu.cache_reported == 1, tu.cache_write).as_("cache_write"),
			# Reasoning the provider counts on top of output. The rest is already in tokens_out.
			sum_when(tu.reasoning_reported == 1, Coalesce(tu.additional_reasoning_tokens, 0)).as_(
				"additional_reasoning_tokens"
			),
			count_when(is_incomplete).as_("missing_turns"),
			Sum(tu.tokens_out_estimated).as_("estimated_turns"),
			count_when(has_cost).as_("provider_cost_count"),
			sum_when(has_cost, tu.provider_cost_usd).as_("provider_cost_usd"),
			Max(tu.creation).as_("last_at"),
		)
		.where((tu.day >= start_date) & (tu.day <= end_date))
	)
	q = _scoped(q, tu, user=user, is_workspace=is_workspace)
	return q.groupby(tu.day, tu.model, provider, auth_mode).run(as_dict=True)


def _has_any_turn(*, user: str, is_workspace: bool) -> bool:
	"""True when this scope has a recorded turn on any date. Stops at the first row."""
	tu = frappe.qb.DocType(TURN_USAGE)
	q = frappe.qb.from_(tu).select(tu.name).limit(1)
	return bool(_scoped(q, tu, user=user, is_workspace=is_workspace).run())


def _empty_bucket() -> dict:
	return {
		"uncachedInput": 0,
		"cachedInput": None,
		"cacheCreation": None,
		"output": 0,
		"additionalReasoningTokens": 0,
		"providerReportedCostUsd": None,
		"providerCostRecords": 0,
		"turns": 0,
		"auxiliaryOperations": 0,
		"missingUsageTurns": 0,
		"estimatedOutputTurns": 0,
	}


def _accumulate(bucket: dict, row: dict) -> None:
	"""Add one ``_turn_groups`` row to ``bucket``."""
	bucket["uncachedInput"] += int(row.tokens_in or 0)
	bucket["output"] += int(row.tokens_out or 0)
	bucket["additionalReasoningTokens"] += int(row.additional_reasoning_tokens or 0)
	if row.cache_reported:
		bucket["cachedInput"] = (bucket["cachedInput"] or 0) + int(row.cache_read or 0)
		bucket["cacheCreation"] = (bucket["cacheCreation"] or 0) + int(row.cache_write or 0)
	bucket["turns"] += int(row.turns or 0)
	bucket["auxiliaryOperations"] += int(row.background_turns or 0)
	bucket["missingUsageTurns"] += int(row.missing_turns or 0)
	bucket["estimatedOutputTurns"] += int(row.estimated_turns or 0)
	if row.provider_cost_count:
		bucket["providerCostRecords"] += int(row.provider_cost_count)
		cost = Decimal(str(row.provider_cost_usd or 0))
		bucket["providerReportedCostUsd"] = (bucket["providerReportedCostUsd"] or Decimal(0)) + cost


def _finalize_bucket(bucket: dict) -> dict:
	"""``displayedTokens`` is what the page calls tokens; ``processedTokens`` adds cache reads."""
	displayed = (
		bucket["uncachedInput"]
		+ (bucket["cacheCreation"] or 0)
		+ bucket["output"]
		+ bucket["additionalReasoningTokens"]
	)
	cost = bucket["providerReportedCostUsd"]
	return {
		**bucket,
		"displayedTokens": displayed,
		"processedTokens": displayed + (bucket["cachedInput"] or 0),
		"providerReportedCostUsd": round(float(cost), 6) if cost is not None else None,
	}


def _iso(value) -> str | None:
	if not value:
		return None
	return value.isoformat() if hasattr(value, "isoformat") else str(value)


class _Section:
	"""Totals of one group of turns, by day, by day and provider, and by model."""

	def __init__(self, days: list[str]):
		self.totals = _empty_bucket()
		self.daily = {d: _empty_bucket() for d in days}
		self.provider_daily: dict[tuple[str, str], dict] = {}
		self.models: dict[tuple[str, str], dict] = {}

	def add(self, row: dict, *, day: str, provider: str, model: str) -> None:
		for bucket in (
			self.totals,
			self.daily.setdefault(day, _empty_bucket()),
			self.provider_daily.setdefault((day, provider), _empty_bucket()),
			self.models.setdefault((provider, model), _empty_bucket()),
		):
			_accumulate(bucket, row)

	def payload(self) -> dict:
		models = [
			{**_finalize_bucket(b), "provider": provider, "model": model}
			for (provider, model), b in self.models.items()
		]
		return {
			"totals": _finalize_bucket(self.totals),
			"daily": [{**_finalize_bucket(b), "date": d} for d, b in sorted(self.daily.items())],
			"providerDaily": [
				{**_finalize_bucket(b), "date": d, "provider": provider}
				for (d, provider), b in sorted(self.provider_daily.items())
			],
			"models": sorted(models, key=lambda m: m["displayedTokens"], reverse=True),
		}


def _balance_providers(settings_providers: dict[str, str]) -> list[str]:
	"""Configured providers whose credit or key limit can be read."""
	out = set()
	for provider in settings_providers.values():
		cap = get_provider_capability(provider)
		if cap.supports_api_balance or cap.supports_key_limit:
			out.add(provider)
	return sorted(out)


def build_usage_dashboard(*, user: str, period: str = "30d", scope: str = "me") -> dict:
	"""Usage history for ``user``, or for the workspace when an admin asks for it.

	The top level covers every turn. ``apiKey`` and ``subscription`` cover the turns whose
	sign-in type is on record, and ``unknownAuthTokens`` counts the turns with none on
	record. A ``local`` model has no key and no plan, so it is in the top level only.

	Which providers the workspace has connected is for admins only: a member gets the
	providers of their own turns and nothing about the rest."""
	period_key = period if period in PERIOD_DAYS else "30d"
	can_workspace = has_jarvis_admin_access(user)
	is_workspace = scope == "workspace" and can_workspace

	today = frappe.utils.getdate(frappe.utils.today())
	start_date = today - timedelta(days=PERIOD_DAYS[period_key] - 1)
	days = [(start_date + timedelta(days=i)).isoformat() for i in range(PERIOD_DAYS[period_key])]

	groups = _turn_groups(user=user, is_workspace=is_workspace, start_date=start_date, end_date=today)
	catalog_providers, settings_providers, subscription_upstreams = _catalog_and_settings_context()
	connected = {}
	if can_workspace:
		_, _, api_key_providers = settings_auth_context()
		connected = {
			"subscriptionProviders": sorted(subscription_upstreams),
			"apiKeyProviders": sorted(api_key_providers),
			"apiBalanceProviders": _balance_providers(settings_providers),
		}

	everything = _Section(days)
	by_auth = {"api_key": _Section(days), "subscription": _Section(days)}
	unknown = _empty_bucket()
	for r in groups:
		model = (r.model or "").strip() or "unknown"
		provider = _infer_provider(
			model, catalog_providers, settings_providers, recorded_provider=r.recorded_provider
		)
		auth_mode = _auth_mode(r)
		where = {"day": _iso(r.day) or days[-1], "provider": provider, "model": model}
		everything.add(r, **where)
		if auth_mode in by_auth:
			by_auth[auth_mode].add(r, **where)
		elif auth_mode == "unknown":
			_accumulate(unknown, r)

	legacy_monthly = None
	if not groups and not _has_any_turn(user=user, is_workspace=is_workspace):
		legacy_monthly = _legacy_monthly_summary(user=user, is_workspace=is_workspace)

	return {
		"period": period_key,
		"scope": "workspace" if is_workspace else "me",
		"canWorkspaceScope": can_workspace,
		"startDate": days[0],
		"endDate": days[-1],
		"timeZone": frappe.utils.get_system_timezone() or "UTC",
		"updatedAt": _iso(max((r.last_at for r in groups if r.last_at), default=None)),
		**connected,
		**({"legacyMonthly": legacy_monthly} if legacy_monthly else {}),
		**everything.payload(),
		"apiKey": by_auth["api_key"].payload(),
		"subscription": by_auth["subscription"].payload(),
		"unknownAuthTokens": _finalize_bucket(unknown)["displayedTokens"],
	}
