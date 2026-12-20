"""Provider-aware LLM pricing resolution and exact Decimal cost calculation.

Resolves API-equivalent and provider-specific token rates from:
1. Authoritative historical snapshots persisted on ``Jarvis Turn Usage``.
2. The Admin-owned model catalog (``catalog_store.MODELS.read()`` /
   ``admin_client.get_model_catalog()``), indexed by ``(provider, model_id)``
   so two providers exposing the same model identifier never overwrite each other.
3. Explicit custom model pricing or explicit free-tier markers (``:free``).
4. Unambiguous model-only catalog matches when provider is unknown and all
   matching catalog providers agree on price.
5. Boundary-safe fallback API-equivalent rates for known cloud model families
   (never applied to local runtimes like Ollama/vLLM or unpriced custom endpoints).

All monetary calculations use ``decimal.Decimal`` internally and round only at
final presentation boundaries.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

import frappe

from jarvis.chat.provider_capabilities import _PROVIDER_ALIASES, canonical_provider

_PRICE_MAP_ATTR = "_jarvis_model_price_map"
_INDEX_ATTR = "_jarvis_provider_price_index"
_MILLION = Decimal("1000000")

_LOCAL_OR_UNPRICED_PROVIDERS: frozenset[str] = frozenset({"ollama", "vllm", "pool"})
_FIRST_PARTY_FALLBACK_PROVIDERS: frozenset[str] = frozenset(
	{"anthropic", "openai", "google", "xai", "deepseek", "moonshot"}
)
# Providers whose published billing treats separately reported reasoning/thinking tokens
# at the normal completion output rate when no separate reasoning rate is specified.
_OUTPUT_RATE_REASONING_PROVIDERS: frozenset[str] = frozenset({"google", "google_vertex"})

# Boundary-safe fallback API-equivalent rates (USD per 1M input / output tokens).
# Ordered longest/most-specific first and matched strictly on exact or delimiter
# boundaries (never allowing e.g. "gpt-4" to match "gpt-4o" or "gpt-4o-mini").
_FALLBACK_RATES_PER_1M: tuple[tuple[str, tuple[str, str], str], ...] = (
	("claude-opus-4", ("15.0", "75.0"), "anthropic"),
	("claude-sonnet-4", ("3.0", "15.0"), "anthropic"),
	("claude-haiku-4", ("1.0", "5.0"), "anthropic"),
	("claude-3-7-sonnet", ("3.0", "15.0"), "anthropic"),
	("claude-3-5-sonnet", ("3.0", "15.0"), "anthropic"),
	("claude-3-5-haiku", ("0.8", "4.0"), "anthropic"),
	("claude-opus-5", ("15.0", "75.0"), "anthropic"),
	("claude-sonnet-5", ("3.0", "15.0"), "anthropic"),
	("claude-haiku-5", ("1.0", "5.0"), "anthropic"),
	("gpt-5.4-mini", ("0.4", "1.6"), "openai"),
	("gpt-5", ("2.5", "10.0"), "openai"),
	("gpt-4.1-mini", ("0.4", "1.6"), "openai"),
	("gpt-4.1-nano", ("0.1", "0.4"), "openai"),
	("gpt-4.1", ("2.0", "8.0"), "openai"),
	("gpt-4o-mini", ("0.15", "0.6"), "openai"),
	("gpt-4o", ("2.5", "10.0"), "openai"),
	("o4-mini", ("1.1", "4.4"), "openai"),
	("o3-mini", ("1.1", "4.4"), "openai"),
	("o3", ("2.0", "8.0"), "openai"),
	("gemini-2.5-flash", ("0.15", "0.6"), "google"),
	("gemini-2.5-pro", ("1.25", "10.0"), "google"),
	("gemini-3.8-flash", ("0.15", "0.6"), "google"),
	("gemini-3.6-flash", ("0.15", "0.6"), "google"),
	("gemini-3.5-flash-lite", ("0.1", "0.4"), "google"),
	("gemini-3.1-flash-lite", ("0.1", "0.4"), "google"),
	("gemini-3.1-pro-preview", ("1.25", "10.0"), "google"),
	("grok-3-mini", ("0.3", "0.5"), "xai"),
	("grok-4", ("3.0", "15.0"), "xai"),
	("deepseek-flash", ("0.27", "1.1"), "deepseek"),
	("deepseek-chat", ("0.27", "1.1"), "deepseek"),
	("deepseek-v4", ("0.27", "1.1"), "deepseek"),
	("deepseek-r1", ("0.55", "2.19"), "deepseek"),
)


def _to_dec(value) -> Decimal | None:
	if value is None or isinstance(value, bool):
		return None
	if isinstance(value, float) and not math.isfinite(value):
		return None
	try:
		d = Decimal(str(value).strip()) if isinstance(value, str) else Decimal(str(value))
	except (InvalidOperation, ValueError, TypeError):
		return None
	if not d.is_finite() or d < 0:
		return None
	return d


def _to_int(value) -> int:
	if value is None or isinstance(value, bool):
		return 0
	try:
		iv = int(value)
		return iv if iv > 0 else 0
	except (TypeError, ValueError):
		return 0


@dataclass(frozen=True)
class ModelRates:
	provider: str
	model_id: str
	input_per_1m: Decimal | None
	output_per_1m: Decimal | None
	cache_read_per_1m: Decimal | None = None
	cache_write_per_1m: Decimal | None = None
	reasoning_per_1m: Decimal | None = None
	currency: str = "USD"
	source: str = "unpriced"
	is_free: bool = False
	effective_at: str | None = None
	ambiguous: bool = False
	service_tier: str = ""
	service_tier_unpriced: bool = False
	has_long_context_tier: bool = False
	long_context_threshold: int = 0
	cache_ttl: str = ""

	@property
	def is_priced(self) -> bool:
		return (
			self.input_per_1m is not None
			or self.output_per_1m is not None
			or self.reasoning_per_1m is not None
		)

	@property
	def has_complete_base_rates(self) -> bool:
		return self.input_per_1m is not None and self.output_per_1m is not None


@dataclass(frozen=True)
class CostBreakdown:
	total_cost: Decimal | None
	currency: str
	cost_status: str  # complete | partial | unavailable | none
	source: str
	partial_component: bool = False
	is_free: bool = False
	missing_components: tuple[str, ...] = ()


def _match_boundary(model_lower: str, pattern: str) -> bool:
	if model_lower == pattern:
		return True
	if not model_lower.startswith(pattern):
		return False
	next_ch = model_lower[len(pattern)]
	# Allow separators like '-', '.', ':' (e.g. 'gpt-4o-2024-08-06', 'gpt-4o:latest'),
	# but never letters/digits that change the model family ('gpt-4' must NOT match 'gpt-4o').
	return next_ch in ("-", ".", ":", "@")


def _strip_date_suffix(model_id: str) -> str:
	return re.sub(r"-(?:20\d{2}-?\d{2}-?\d{2})$", "", model_id.strip())


def _apply_service_tier_rates(
	model_entry: dict,
	service_tier: str,
	entry_tier: str,
	pin: Decimal | None,
	pout: Decimal | None,
	cr: Decimal | None,
	cw: Decimal | None,
	rr: Decimal | None,
) -> tuple[Decimal | None, Decimal | None, Decimal | None, Decimal | None, Decimal | None, bool]:
	"""Resolve recorded service tier rates from catalog metadata when non-standard."""
	st = (service_tier or "").strip().lower()
	if not st or st in ("standard", "default", "api_key"):
		return pin, pout, cr, cw, rr, False
	if (entry_tier or "").strip().lower() == st:
		return pin, pout, cr, cw, rr, False
	tiers_map = model_entry.get("service_tiers") or model_entry.get("tier_prices")
	if isinstance(tiers_map, dict):
		tier_cfg = tiers_map.get(st)
		if isinstance(tier_cfg, dict):
			t_in = _to_dec(tier_cfg.get("input_price_per_1m_usd"))
			t_out = _to_dec(tier_cfg.get("output_price_per_1m_usd"))
			t_cr = _to_dec(tier_cfg.get("cache_read_price_per_1m_usd"))
			t_cw = _to_dec(tier_cfg.get("cache_write_price_per_1m_usd"))
			t_rr = _to_dec(tier_cfg.get("reasoning_price_per_1m_usd"))
			mult = _to_dec(tier_cfg.get("multiplier"))
			if mult is not None:
				return (
					pin * mult if (t_in is None and pin is not None) else (t_in if t_in is not None else pin),
					pout * mult
					if (t_out is None and pout is not None)
					else (t_out if t_out is not None else pout),
					cr * mult if (t_cr is None and cr is not None) else (t_cr if t_cr is not None else cr),
					cw * mult if (t_cw is None and cw is not None) else (t_cw if t_cw is not None else cw),
					rr * mult if (t_rr is None and rr is not None) else (t_rr if t_rr is not None else rr),
					False,
				)
			if t_in is not None or t_out is not None or t_rr is not None:
				return (
					t_in if t_in is not None else pin,
					t_out if t_out is not None else pout,
					t_cr if t_cr is not None else cr,
					t_cw if t_cw is not None else cw,
					t_rr if t_rr is not None else rr,
					False,
				)
	# Explicit non-standard service tier recorded without matching catalog tier pricing.
	return pin, pout, cr, cw, rr, True


def _catalog_entry_to_rates(
	provider: str,
	model_entry: dict,
	*,
	input_tokens: int = 0,
	service_tier: str = "",
	cache_ttl: str = "",
	source: str = "catalog",
	entry_tier: str = "api_key",
) -> ModelRates | None:
	model_id = str(model_entry.get("model_id") or "").strip()
	if not model_id:
		return None

	pin = _to_dec(model_entry.get("input_price_per_1m_usd"))
	pout = _to_dec(model_entry.get("output_price_per_1m_usd"))
	rr = _to_dec(model_entry.get("reasoning_price_per_1m_usd"))
	is_free = bool(model_entry.get("is_free")) or model_id.lower().endswith(":free")

	lc_threshold = _to_int(
		model_entry.get("long_context_threshold_tokens")
		if model_entry.get("long_context_threshold_tokens") is not None
		else model_entry.get("long_context_threshold")
	)
	lc_in = _to_dec(model_entry.get("long_context_input_price_per_1m_usd"))
	lc_out = _to_dec(model_entry.get("long_context_output_price_per_1m_usd"))
	has_lc_tier = lc_threshold > 0 and (lc_in is not None or lc_out is not None)
	if has_lc_tier and input_tokens > lc_threshold:
		if lc_in is not None:
			pin = lc_in
		if lc_out is not None:
			pout = lc_out

	if is_free and (pin is None or pin == 0) and (pout is None or pout == 0):
		zero = Decimal("0")
		return ModelRates(
			provider=provider,
			model_id=model_id,
			input_per_1m=zero,
			output_per_1m=zero,
			cache_read_per_1m=zero,
			cache_write_per_1m=zero,
			reasoning_per_1m=zero,
			currency=str(model_entry.get("currency") or "USD").strip().upper() or "USD",
			source="free",
			is_free=True,
			effective_at=model_entry.get("effective_at"),
			service_tier=service_tier,
			has_long_context_tier=has_lc_tier,
			long_context_threshold=lc_threshold,
			cache_ttl=cache_ttl,
		)

	# In Jarvis Admin catalog, 0 / 0 means "unpriced" unless explicitly marked is_free / :free.
	if (pin is None or pin == 0) and (pout is None or pout == 0) and rr is None:
		return None

	cr = _to_dec(model_entry.get("cache_read_price_per_1m_usd"))
	cw = _to_dec(model_entry.get("cache_write_price_per_1m_usd"))
	currency = str(model_entry.get("currency") or "USD").strip().upper() or "USD"

	if pin is not None:
		cr, cw = _apply_provider_cache_rules(provider, model_id, pin, cr, cw, cache_ttl=cache_ttl)

	pin, pout, cr, cw, rr, tier_unpriced = _apply_service_tier_rates(
		model_entry, service_tier, entry_tier, pin, pout, cr, cw, rr
	)

	return ModelRates(
		provider=provider,
		model_id=model_id,
		input_per_1m=pin,
		output_per_1m=pout,
		cache_read_per_1m=cr,
		cache_write_per_1m=cw,
		reasoning_per_1m=rr,
		currency=currency,
		source=source,
		is_free=False,
		effective_at=model_entry.get("effective_at"),
		service_tier=service_tier,
		service_tier_unpriced=tier_unpriced,
		has_long_context_tier=has_lc_tier,
		long_context_threshold=lc_threshold,
		cache_ttl=cache_ttl,
	)


def _apply_provider_cache_rules(
	provider: str,
	model_id: str,
	input_rate: Decimal,
	explicit_read: Decimal | None,
	explicit_write: Decimal | None,
	*,
	cache_ttl: str = "",
) -> tuple[Decimal | None, Decimal | None]:
	"""Use explicit cache pricing when available; otherwise apply only verified
	provider-specific cache pricing rules (never one universal multiplier for all)."""
	cr = explicit_read
	cw = explicit_write
	prov = canonical_provider(provider)
	low = (model_id or "").strip().lower()
	if "/" in low:
		low = low.split("/", 1)[1]

	if prov == "anthropic":
		if cr is None:
			cr = input_rate * Decimal("0.1")
		if cw is None:
			cw = input_rate * (Decimal("2.0") if cache_ttl == "1h" else Decimal("1.25"))
	elif prov == "openai":
		if cr is None:
			if _match_boundary(low, "gpt-4o") or _match_boundary(low, "o1"):
				cr = input_rate * Decimal("0.5")
			else:
				cr = input_rate * Decimal("0.1")
		if cw is None:
			cw = Decimal("0")
	elif prov == "google":
		if cr is None:
			if low.startswith(("gemini-1.", "gemini-2.0")):
				cr = input_rate * Decimal("0.25")
			else:
				cr = input_rate * Decimal("0.1")
		if cw is None:
			cw = Decimal("0")
	elif prov == "deepseek":
		if cr is None:
			cr = input_rate * Decimal("0.1")
		if cw is None:
			cw = Decimal("0")

	return cr, cw


def _build_catalog_index(catalog: list | None = None) -> dict[tuple[str, str], list[tuple[str, dict]]]:
	"""Index catalog models by ``(canonical_provider, model_id)`` preserving tiers."""
	if catalog is None:
		try:
			from jarvis import admin_client

			catalog = admin_client.get_model_catalog() or []
		except Exception:
			frappe.logger().warning("pricing: catalog load failed", exc_info=True)
			return {}

	index: dict[tuple[str, str], list[tuple[str, dict]]] = {}
	for prov_entry in catalog or []:
		if not isinstance(prov_entry, dict):
			continue
		raw_pid = prov_entry.get("provider_id") or prov_entry.get("catalog_id") or ""
		prov = canonical_provider(raw_pid)
		for m in prov_entry.get("models") or []:
			if not isinstance(m, dict):
				continue
			mid = str(m.get("model_id") or "").strip()
			if not mid:
				continue
			tier = str(m.get("tier") or "api_key").strip()
			index.setdefault((prov, mid), []).append((tier, m))
	return index


def _catalog_index(catalog: list | None = None) -> dict[tuple[str, str], list[tuple[str, dict]]]:
	if catalog is not None:
		return _build_catalog_index(catalog)
	cached = getattr(frappe.local, _INDEX_ATTR, None)
	if cached is not None:
		return cached
	idx = _build_catalog_index(None)
	setattr(frappe.local, _INDEX_ATTR, idx)
	return idx


def clear_pricing_cache() -> None:
	"""Clear request-local pricing caches (used by tests or after catalog updates)."""
	for attr in (_PRICE_MAP_ATTR, _INDEX_ATTR):
		if hasattr(frappe.local, attr):
			delattr(frappe.local, attr)


def _pick_tier_entry(
	entries: list[tuple[str, dict]], service_tier: str = ""
) -> tuple[str, dict] | tuple[None, None]:
	if not entries:
		return None, None
	st = (service_tier or "").strip().lower()
	if st and st not in ("standard", "default"):
		for tier, entry in entries:
			if tier.lower() == st:
				return tier, entry
	# Prefer api_key tier for API-equivalent pricing; fall back to first entry.
	for tier, entry in entries:
		if tier == "api_key":
			return tier, entry
	return entries[0][0], entries[0][1]


def resolve_model_pricing(
	model_id: str,
	*,
	provider: str | None = None,
	service_tier: str = "",
	cache_ttl: str = "",
	input_tokens: int = 0,
	catalog: list | None = None,
	custom_prices: dict | None = None,
	allow_fallback: bool = True,
) -> ModelRates:
	"""Resolve pricing for ``(provider, model_id)`` following strict trustworthiness precedence."""
	mid = (model_id or "").strip()
	prov = canonical_provider(provider)
	if not mid or mid == "unknown" or mid == "pool-auto":
		return ModelRates(provider=prov, model_id=mid, input_per_1m=None, output_per_1m=None)

	# Explicitly free variant
	if mid.lower().endswith(":free"):
		zero = Decimal("0")
		return ModelRates(
			provider=prov,
			model_id=mid,
			input_per_1m=zero,
			output_per_1m=zero,
			cache_read_per_1m=zero,
			cache_write_per_1m=zero,
			source="free",
			is_free=True,
		)

	# Explicit authorized custom pricing (checked by (provider, model_id) then model_id)
	if isinstance(custom_prices, dict):
		custom_entry = custom_prices.get((prov, mid)) or custom_prices.get(mid)
		if isinstance(custom_entry, dict):
			rates = _catalog_entry_to_rates(
				prov,
				{"model_id": mid, **custom_entry},
				input_tokens=input_tokens,
				service_tier=service_tier,
				source="custom",
			)
			if rates is not None:
				return rates

	# Provider-scoped catalog lookup
	index = _catalog_index(catalog)
	candidate_ids = [mid]
	if "/" in mid:
		prefix, rest = mid.split("/", 1)
		prefix_norm = canonical_provider(prefix)
		if prefix.strip().lower() in _PROVIDER_ALIASES and prefix_norm == prov and rest:
			candidate_ids.append(rest)
	stripped = _strip_date_suffix(mid)
	if stripped and stripped not in candidate_ids:
		candidate_ids.append(stripped)

	if prov != "other":
		for cid in candidate_ids:
			entry_tier, entry = _pick_tier_entry(index.get((prov, cid), []), service_tier=service_tier)
			if entry is not None:
				rates = _catalog_entry_to_rates(
					prov,
					entry,
					input_tokens=input_tokens,
					service_tier=service_tier,
					cache_ttl=cache_ttl,
					source="gateway" if prov == "openrouter" else "catalog",
					entry_tier=entry_tier or "api_key",
				)
				if rates is not None:
					return rates

	# Unambiguous model-only catalog match ONLY when provider is unknown and all matching
	# providers agree on the price (never pick last in iteration order on conflict).
	if prov == "other":
		matching_rates: list[ModelRates] = []
		for (cat_prov, cat_mid), entries in index.items():
			if cat_mid in candidate_ids:
				entry_tier, entry = _pick_tier_entry(entries, service_tier=service_tier)
				if entry is not None:
					r = _catalog_entry_to_rates(
						cat_prov,
						entry,
						input_tokens=input_tokens,
						service_tier=service_tier,
						cache_ttl=cache_ttl,
						source="catalog",
						entry_tier=entry_tier or "api_key",
					)
					if r is not None:
						matching_rates.append(r)
		if matching_rates:
			distinct_sigs = {
				(
					r.input_per_1m,
					r.output_per_1m,
					r.cache_read_per_1m,
					r.cache_write_per_1m,
					r.reasoning_per_1m,
					r.currency,
				)
				for r in matching_rates
			}
			if len(distinct_sigs) == 1:
				return matching_rates[0]
			# Conflicting catalog prices across providers when provider is unknown -> ambiguous/unpriced
			return ModelRates(
				provider=prov,
				model_id=mid,
				input_per_1m=None,
				output_per_1m=None,
				source="unpriced",
				ambiguous=True,
			)

	if prov in _LOCAL_OR_UNPRICED_PROVIDERS:
		return ModelRates(provider=prov, model_id=mid, input_per_1m=None, output_per_1m=None)

	# Fallback rates ONLY for matching first-party cloud providers (never applied across
	# unrelated custom endpoints or OpenRouter when its own catalog rate is absent).
	if allow_fallback and (prov in _FIRST_PARTY_FALLBACK_PROVIDERS or prov == "other"):
		low = mid.lower()
		if "/" in low:
			prefix, rest = low.split("/", 1)
			prefix_prov = canonical_provider(prefix)
			if prov != "other" and prefix_prov != prov:
				return ModelRates(provider=prov, model_id=mid, input_per_1m=None, output_per_1m=None)
			low = rest
		st_norm = (service_tier or "").strip().lower()
		tier_unpriced = bool(st_norm and st_norm not in ("standard", "default", "api_key"))
		for pat, (sin, sout), pat_prov in _FALLBACK_RATES_PER_1M:
			if prov not in ("other", pat_prov):
				continue
			if _match_boundary(low, pat):
				din = Decimal(sin)
				dout = Decimal(sout)
				eff_prov = pat_prov if prov == "other" else prov
				cr, cw = _apply_provider_cache_rules(eff_prov, mid, din, None, None, cache_ttl=cache_ttl)
				return ModelRates(
					provider=eff_prov,
					model_id=mid,
					input_per_1m=din,
					output_per_1m=dout,
					cache_read_per_1m=cr,
					cache_write_per_1m=cw,
					source="fallback",
					service_tier=service_tier,
					service_tier_unpriced=tier_unpriced,
					cache_ttl=cache_ttl,
				)

	return ModelRates(provider=prov, model_id=mid, input_per_1m=None, output_per_1m=None)


def calculate_cost_decimal(
	*,
	uncached_input: int,
	output: int,
	cache_read: int = 0,
	cache_write: int = 0,
	reasoning_tokens: int = 0,
	additional_reasoning_tokens: int | None = None,
	reasoning_included_in_output: bool | None = True,
	rates: ModelRates,
	provider_cost_usd: Decimal | None = None,
	provider_cost_reported: bool = False,
) -> CostBreakdown:
	"""Calculate cost using exact ``Decimal`` arithmetic without premature rounding.

	Missing individual rates (e.g. input known at $2/1M, output unavailable as ``None``)
	are never coerced to $0. Known components are accumulated and ``partial_component``
	is flagged so callers mark the estimate ``partial`` instead of ``complete``.

	Only ``additional_reasoning_tokens`` (reasoning not already embedded in ``output``)
	are ever billed independently; included reasoning is never billed twice.
	"""
	if provider_cost_reported and provider_cost_usd is not None:
		return CostBreakdown(
			total_cost=provider_cost_usd,
			currency=rates.currency or "USD",
			cost_status="complete",
			source="provider_reported",
			is_free=(provider_cost_usd == 0),
		)

	if not rates.is_priced:
		return CostBreakdown(
			total_cost=None,
			currency=rates.currency or "USD",
			cost_status="unavailable",
			source="unpriced",
		)

	if rates.is_free:
		return CostBreakdown(
			total_cost=Decimal("0"),
			currency=rates.currency or "USD",
			cost_status="complete",
			source="free",
			is_free=True,
		)

	u_in = max(0, int(uncached_input or 0))
	out_t = max(0, int(output or 0))
	cr_t = max(0, int(cache_read or 0))
	cw_t = max(0, int(cache_write or 0))
	r_t = max(0, int(reasoning_tokens or 0))
	ambiguous_reasoning = False
	if additional_reasoning_tokens is not None:
		billable_r = max(0, int(additional_reasoning_tokens or 0))
	elif reasoning_included_in_output is False:
		billable_r = r_t
	elif reasoning_included_in_output is None and r_t > 0:
		billable_r = 0
		ambiguous_reasoning = True
	else:
		billable_r = 0

	total = Decimal("0")
	any_priced_component = False
	missing_components: list[str] = []

	if u_in > 0:
		if rates.input_per_1m is not None:
			total += (Decimal(u_in) * rates.input_per_1m) / _MILLION
			any_priced_component = True
		else:
			missing_components.append("input")

	if out_t > 0:
		if rates.output_per_1m is not None:
			total += (Decimal(out_t) * rates.output_per_1m) / _MILLION
			any_priced_component = True
		else:
			missing_components.append("output")

	if billable_r > 0:
		if rates.reasoning_per_1m is not None:
			r_rate: Decimal | None = rates.reasoning_per_1m
		elif canonical_provider(rates.provider) in _OUTPUT_RATE_REASONING_PROVIDERS:
			r_rate = rates.output_per_1m
		else:
			r_rate = None
		if r_rate is not None:
			total += (Decimal(billable_r) * r_rate) / _MILLION
			any_priced_component = True
		else:
			missing_components.append("reasoning")
	elif ambiguous_reasoning:
		missing_components.append("reasoning")

	if cr_t > 0:
		if rates.cache_read_per_1m is not None:
			total += (Decimal(cr_t) * rates.cache_read_per_1m) / _MILLION
			any_priced_component = True
		else:
			missing_components.append("cache_read")

	if cw_t > 0:
		if rates.cache_write_per_1m is not None:
			total += (Decimal(cw_t) * rates.cache_write_per_1m) / _MILLION
			any_priced_component = True
		else:
			missing_components.append("cache_write")

	if rates.service_tier_unpriced:
		missing_components.append("service_tier")

	# Legitimate zero-token call on a priced model
	if u_in == 0 and out_t == 0 and cr_t == 0 and cw_t == 0 and billable_r == 0:
		partial = bool(missing_components)
		return CostBreakdown(
			total_cost=Decimal("0"),
			currency=rates.currency or "USD",
			cost_status="partial" if partial else "complete",
			source=rates.source,
			partial_component=partial,
			missing_components=tuple(missing_components),
		)

	if not any_priced_component:
		return CostBreakdown(
			total_cost=None,
			currency=rates.currency or "USD",
			cost_status="unavailable",
			source="unpriced",
			missing_components=tuple(missing_components),
		)

	partial_component = bool(missing_components)
	return CostBreakdown(
		total_cost=total,
		currency=rates.currency or "USD",
		cost_status="partial" if partial_component else "complete",
		source=rates.source,
		partial_component=partial_component,
		missing_components=tuple(missing_components),
	)


def price_for_model(model_id: str, *, provider: str | None = None) -> tuple[float, float]:
	"""Backward-compatible ``(input_per_1m_usd, output_per_1m_usd)`` for ``model_id``.

	When ``provider`` is omitted and multiple catalog providers disagree on the
	rate for ``model_id``, returns ``(0.0, 0.0)`` rather than silently picking
	whichever provider came last in catalog iteration order. Never raises.
	"""
	try:
		if provider:
			rates = resolve_model_pricing(model_id, provider=provider, allow_fallback=False)
			if rates.is_priced and rates.input_per_1m is not None and rates.output_per_1m is not None:
				return (float(rates.input_per_1m), float(rates.output_per_1m))
			return (0.0, 0.0)
		return _price_map().get(model_id, (0.0, 0.0))
	except Exception:
		frappe.logger().warning("price_for_model(%r) failed", model_id, exc_info=True)
		return (0.0, 0.0)


def _price_map() -> dict[str, tuple[float, float]]:
	cached = getattr(frappe.local, _PRICE_MAP_ATTR, None)
	if cached is not None:
		return cached
	price_map = _build_price_map()
	setattr(frappe.local, _PRICE_MAP_ATTR, price_map)
	return price_map


def _build_price_map() -> dict[str, tuple[float, float]]:
	"""Unambiguous model-only price map for legacy callers (``account._direct_llm_usage``).

	Models that appear under multiple providers with conflicting prices are omitted
	so catalog iteration order can never silently corrupt billing figures.
	"""
	from jarvis import admin_client

	grouped: dict[str, set[tuple[float, float]]] = {}
	try:
		for prov in admin_client.get_model_catalog() or []:
			for model in (prov or {}).get("models") or []:
				model_id = (model or {}).get("model_id")
				if not model_id:
					continue
				pair = (
					float(model.get("input_price_per_1m_usd") or 0.0),
					float(model.get("output_price_per_1m_usd") or 0.0),
				)
				if pair != (0.0, 0.0):
					grouped.setdefault(model_id, set()).add(pair)
	except Exception:
		frappe.logger().warning("price_for_model: catalog flatten failed", exc_info=True)
		return {}

	return {mid: next(iter(pairs)) for mid, pairs in grouped.items() if len(pairs) == 1}
